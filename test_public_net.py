"""Exercise the real HTTPX pool offline with fake DNS and TCP streams."""

import asyncio
import os
import socket
import ssl
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import httpcore
import httpx

from public_net import public_client
from sources import DY, Problem, fetch, safe

EDGE = "https://new.cdn.example.org/content?signature=secret"
V4 = "93.184.216.34"
V6 = "2606:4700:4700::1111"


def records(*addresses):
    return [
        (
            socket.AF_INET6 if ":" in ip else socket.AF_INET,
            socket.SOCK_STREAM,
            6,
            "",
            (ip, 443),
        )
        for ip in addresses
    ]


def stream(location=None):
    status = f"302 Found\r\nLocation: {location}" if location else "200 OK"
    response = f"HTTP/1.1 {status}\r\nContent-Length: 0\r\nConnection: close\r\n\r\n"
    tcp = AsyncMock(spec=httpcore.AsyncNetworkStream)
    tcp.get_extra_info.return_value = None
    tcp.start_tls.return_value = tcp
    tcp.read.side_effect = [response.encode(), b""]
    return tcp


class PublicDownloads(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.dns = self.enterContext(
            patch.object(asyncio.get_running_loop(), "getaddrinfo")
        )
        self.tcp = self.enterContext(patch.object(httpcore.AnyIOBackend, "connect_tcp"))
        self.adapters = self.enterContext(patch("ifaddr.get_adapters", return_value=[]))
        self.enterContext(patch.dict(os.environ, BOT_LOCAL_IPS=""))
        self.client = await self.enterAsyncContext(public_client(timeout=5))

    async def test_unsafe_literals_and_local_names_rejected_before_dns(self):
        for host in (
            "localhost",
            "foo.localhost.",
            "metadata.google.internal",
            "metadata.goog",
            "127.0.0.1",
            "127.1",
            "0x7f000001",
            "2130706433",
            "0177.0.0.1",
            "0.0.0.0",
            "10.5.1.2",
            "172.31.1.2",
            "192.168.1.5",
            "224.0.0.1",
            "169.254.169.254",
            "169.254.170.2",
            "100.100.100.200",
            "168.63.129.16",
            "[::]",
            "[::1]",
            "[::ffff:127.0.0.1]",
            "[fd00:ec2::254]",
            "[fe80::1%25en0]",
            "[ff02::1]",
            "[64:ff9b::a9fe:a9fe]",
            "[2002:7f00:1::1]",
            "[2001:db8::1]",
        ):
            with self.subTest(host=host), self.assertRaises(Problem):
                async with fetch(self.client, f"https://{host}/clip", DY, media=True):
                    self.fail()
        self.dns.assert_not_called()
        self.tcp.assert_not_called()
        self.assertEqual(safe("http://[" + V6 + "]/a#x"), "https://[" + V6 + "]/a")

    async def test_reject_entire_answer_including_local_public_interfaces(self):
        ips = [SimpleNamespace(ip=V4), SimpleNamespace(ip=(V6, 0, 0))]
        self.adapters.return_value = [SimpleNamespace(ips=ips)]
        os.environ["BOT_LOCAL_IPS"] = "1.1.1.1 8.8.4.4"
        for blocked in (
            V4,
            V6,
            "1.1.1.1",
            "8.8.4.4",
            "::ffff:10.0.0.1",
            "fd00:ec2::254",
            "169.254.169.254",
            "198.18.0.1",
        ):
            with self.subTest(ip=blocked), self.assertRaisesRegex(Problem, "非公网"):
                self.dns.return_value = records("8.8.8.8", blocked)
                async with fetch(self.client, EDGE, DY, media=True):
                    self.fail()
        self.tcp.assert_not_called()

    async def test_public_addresses_pinned_with_original_tls_and_host(self):
        self.dns.return_value = records(V6, V6, V4)
        response = stream()
        self.tcp.side_effect = [httpcore.ConnectError(), response]
        async with fetch(self.client, EDGE, DY, media=True) as result:
            self.assertEqual(result.status_code, 200)
        self.dns.assert_awaited_once_with(
            "new.cdn.example.org", 443, type=socket.SOCK_STREAM
        )
        self.assertEqual(
            [c.args[:2] for c in self.tcp.await_args_list], [(V6, 443), (V4, 443)]
        )
        tls = response.start_tls.await_args.kwargs
        self.assertEqual(tls["server_hostname"], "new.cdn.example.org")
        self.assertTrue(tls["ssl_context"].check_hostname)
        self.assertEqual(tls["ssl_context"].verify_mode, ssl.CERT_REQUIRED)
        request = response.write.await_args_list[0].args[0]
        self.assertIn(b"Host: new.cdn.example.org\r\n", request)
        self.assertIn(b"GET /content?signature=secret HTTP/1.1", request)

    async def test_revalidate_redirect_and_same_host_reconnect(self):
        for target in ("https://fresh.example.net/part", "/part"):
            with self.subTest(target=target):
                self.dns.side_effect = [records(V4), records("169.254.169.254")]
                self.tcp.reset_mock()
                self.tcp.return_value = stream(target)
                with self.assertRaisesRegex(Problem, "非公网"):
                    async with fetch(self.client, EDGE, DY, media=True):
                        self.fail()
                self.tcp.assert_awaited_once()
                self.assertEqual(self.tcp.await_args.args[0], V4)

    async def test_retry_checks_new_dns_answers(self):
        self.dns.side_effect = [records(V4), records("127.0.0.1")]
        self.tcp.side_effect = httpcore.ConnectError()
        with patch("sources.asyncio.sleep", AsyncMock()), self.assertRaises(Problem):
            async with fetch(self.client, EDGE, DY, media=True):
                self.fail()
        self.assertEqual(self.dns.await_count, 2)
        self.tcp.assert_awaited_once()

    async def test_unprotected_default_transport_cannot_download_media(self):
        async with httpx.AsyncClient(trust_env=False) as client:
            with self.assertRaisesRegex(Problem, "未启用公网地址校验"):
                async with fetch(client, EDGE, DY, media=True):
                    self.fail()
        self.dns.assert_not_called()
        self.tcp.assert_not_called()

    async def test_dns_errors_preserve_httpx_exception_types(self):
        for failure, expected in (
            (socket.gaierror(), httpx.ConnectError),
            (TimeoutError(), httpx.ConnectTimeout),
        ):
            with self.subTest(error=expected), self.assertRaises(expected):
                self.dns.side_effect = failure
                await self.client.get(EDGE)
        self.tcp.assert_not_called()
