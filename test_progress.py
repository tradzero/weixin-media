"""Offline coverage for immediate replies, bounded retry and transient network recovery."""

import tempfile
import unittest
from itertools import product
from pathlib import Path
from unittest.mock import AsyncMock, patch

import httpx

from service import MAX_REPLIES, Queue, Service
from sources import DY, Problem, Post, fetch
from test_bot import Capture, DY_URL, X_URL
from common import Unconfirmed

CDN = "https://cdn.douyinvod.com/mock.mp4?token=secret"


class Requests(unittest.IsolatedAsyncioTestCase):
    async def test_douyin_overseas_play_redirect(self):
        play = "https://aweme.snssdk.com/aweme/v1/play/"
        hosts = (
            "v5-dy-ov-experiment.zjcdn.com",
            "v3-dy-o.zjcdn.com",
            "other.zjcdn.com",
        )
        for method, host in product(("HEAD", "GET"), hosts):
            target = f"https://{host}/clip?signature=mock%2Fvalue"
            calls = []

            def request(req):
                calls.append(str(req.url))
                self.assertEqual(req.method, method)
                self.assertNotIn("cookie", req.headers)
                if len(calls) == 1:
                    return httpx.Response(302, headers={"location": target})
                return httpx.Response(200, headers={"content-type": "video/mp4"})

            async with httpx.AsyncClient(
                transport=httpx.MockTransport(request), cookies={"session": "mock"}
            ) as c:
                async with fetch(c, play, DY, media=True, method=method) as r:
                    self.assertEqual(r.status_code, 200)
            self.assertEqual(calls, [play, target])

    async def test_douyin_overseas_host_is_only_allowed_for_one_play_redirect(self):
        play = "https://aweme.snssdk.com/aweme/v1/play/"
        host = "v5-dy-ov-experiment.zjcdn.com"
        target = f"https://{host}/clip"
        for start, media, redirects in [
            (target, True, []),
            (DY_URL, False, [target]),
            (CDN, True, [target]),
            (play, True, ["https://zjcdn.com/clip"]),
            (play, True, ["https://notzjcdn.com/clip"]),
            (play, True, ["https://-invalid.zjcdn.com/clip"]),
            (play, True, ["https://" + "a" * 64 + ".zjcdn.com/clip"]),
            (play, True, [f"https://sub.{host}/clip"]),
            (play, True, [f"https://{host}.invalid/clip"]),
            (play, True, [f"https://user@{host}/clip"]),
            (play, True, [f"https://{host}:8443/clip"]),
            (play, True, [f"http://{host}/clip"]),
            (play, True, [target, target]),
            (play, True, [target, "https://v3-dy-o.zjcdn.com/clip"]),
            (play, True, [target, "https://127.0.0.1/private"]),
        ]:
            calls = []

            def request(req):
                self.assertLess(len(calls), len(redirects))
                calls.append(str(req.url))
                return httpx.Response(
                    302, headers={"location": redirects[len(calls) - 1]}
                )

            with self.subTest(start=start, redirects=redirects):
                async with httpx.AsyncClient(
                    transport=httpx.MockTransport(request)
                ) as c:
                    with self.assertRaisesRegex(Problem, "跳转地址"):
                        async with fetch(c, start, DY, media=media):
                            self.fail()
                self.assertEqual(len(calls), len(redirects))

    async def test_rejects_combined_or_ignored_ranges(self):
        for code in [200, 206]:

            def request(req):
                self.assertEqual(req.headers["range"], "bytes=3-4,10-13")
                return httpx.Response(
                    code, content=b"invalid", headers={"content-type": "video/mp4"}
                )

            async with httpx.AsyncClient(transport=httpx.MockTransport(request)) as c:
                with self.assertRaisesRegex(Problem, "分批读取"):
                    async with fetch(c, CDN, DY, media=True, ranges=[(3, 2), (10, 4)]):
                        self.fail("body must not be read")

    async def test_transient_connection_recovers_and_limit_is_bounded(self):
        for success in (True, False):
            n = 0

            def request(req):
                nonlocal n
                n += 1
                if n == 5 and success:
                    return httpx.Response(200, content=b"ok")
                raise httpx.ConnectError(CDN)

            async with httpx.AsyncClient(transport=httpx.MockTransport(request)) as c:
                with patch("sources.asyncio.sleep", new=AsyncMock()):
                    if success:
                        async with fetch(c, CDN, DY, media=True) as r:
                            self.assertEqual(r.status_code, 200)
                    else:
                        with self.assertRaisesRegex(
                            Problem, "连接抖音媒体服务器失败"
                        ) as exc:
                            async with fetch(c, CDN, DY, media=True):
                                pass
                        self.assertNotIn("secret", str(exc.exception))
                        self.assertIsInstance(
                            exc.exception.__cause__, httpx.ConnectError
                        )
            self.assertEqual(n, 5)

    async def test_no_retry_on_denial(self):
        n = 0

        def request(req):
            nonlocal n
            n += 1
            return httpx.Response(403)

        async with httpx.AsyncClient(transport=httpx.MockTransport(request)) as c:
            with self.assertRaisesRegex(Problem, "403"):
                async with fetch(c, CDN, DY, media=True):
                    pass
        self.assertEqual(n, 1)


class Progress(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.t = tempfile.TemporaryDirectory()
        self.addCleanup(self.t.cleanup)
        self.q = Queue(Path(self.t.name), "owner")
        self.addCleanup(self.q.close)
        self.service = Service(self.q)

    async def test_progress_once_before_any_network_io(self):
        capture = Capture()

        async def failed(url, folder):
            self.assertEqual(capture.calls, [("text", "解析中…")])
            raise Problem("解析失败")

        with patch("service.prepare", failed):
            await self.service.handle(DY_URL + " " + X_URL, capture)
        self.assertEqual(len(capture.calls), 2)
        self.assertIn("第 2 条", capture.calls[-1][1])

    async def test_failed_ack_does_not_spend_or_destroy_previous_queue(self):
        with patch("service.prepare", new_callable=AsyncMock) as prepare:
            with self.assertRaises(Unconfirmed):
                await self.service.handle(DY_URL, Capture(stop=0))
            prepare.assert_not_awaited()

    async def test_no_progress_for_commands_or_invalid(self):
        for text in (
            "测试",
            "音频",
            "继续",
            "实况",
            "帮助",
            "无链接",
            " ".join(f"{DY_URL}{i}" for i in range(6)),
        ):
            capture = Capture()
            await self.service.handle(text, capture)
            self.assertEqual(len(capture.calls), 1)
            self.assertNotIn("解析中", capture.calls[0][1])

    async def test_boundary_and_resume(self):
        for total, live, first in [
            (1, False, 1),
            (7, True, 7),
            (8, False, 8),
            (8, True, 7),
            (9, False, 7),
            (10, False, 7),
            (16, True, 7),
            (27, True, 7),
        ]:

            async def gallery(url, folder):
                files = [folder / f"{k}.jpg" for k in range(total)]
                for k, p in enumerate(files):
                    p.write_bytes(bytes([k]))
                return files, Post(DY, False, [], live={1: [CDN]} if live else {})

            capture = Capture()
            with patch("service.prepare", gallery):
                await self.service.handle(DY_URL, capture)
            self.assertEqual(capture.calls[0], ("text", "解析中…"))
            self.assertEqual(self.q.current()[2], first)
            self.assertLessEqual(len(capture.calls), MAX_REPLIES)
            while self.q.current()[2] < total:
                before = len(capture.calls)
                await self.service.handle("继续", capture)
                self.assertLessEqual(len(capture.calls) - before, MAX_REPLIES)
            self.assertEqual(
                [v[0] for k, v in capture.calls if k == "image"], list(range(total))
            )
            self.assertEqual(capture.calls.count(("text", "解析中…")), 1)
