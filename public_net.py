"""HTTPS downloads with public-only DNS results pinned at TCP connect time."""

import asyncio
import os
import re
import socket
from ipaddress import IPv6Address, ip_address, ip_network

import httpcore
import httpx
import ifaddr


class Problem(Exception):
    """Only explicitly authored messages are safe to show in chat."""


BLOCKED = "已拦截非公网或本机地址。"
LABEL = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?")
GLOBAL_V6 = ip_network("2000::/3")
AZURE_PLATFORM = ip_address("168.63.129.16")


def address(value):
    ip = ip_address(value)
    if isinstance(ip, IPv6Address) and ip.ipv4_mapped:
        return ip.ipv4_mapped
    return ip


def require_public(ip):
    # Restrict IPv6 to global unicast, excluding transition mechanisms that
    # can encapsulate a non-public IPv4 destination (including NAT64).
    if not ip.is_global or ip.is_multicast or ip == AZURE_PLATFORM:
        raise Problem(BLOCKED)
    if isinstance(ip, IPv6Address) and (
        ip not in GLOBAL_V6 or ip.sixtofour or ip.teredo or ip.scope_id
    ):
        raise Problem(BLOCKED)


def validate_host(host):
    """Reject malformed authorities, local names and literal IPs before DNS."""
    host = host.lower().removesuffix(".")
    if "%" in host:
        raise Problem(BLOCKED)
    try:
        ip = address(host)
    except ValueError:
        # A numeric last label may be a legacy IPv4 spelling such as 127.1.
        labels = host.split(".")
        if (
            len(labels) < 2
            or len(host) > 253
            or not all(LABEL.fullmatch(label) for label in labels)
            or re.fullmatch(r"(?:[0-9]+|0x[0-9a-f]+)", labels[-1])
            or labels[-1] in {"localhost", "local", "internal", "localdomain", "lan"}
            or host.endswith(".home.arpa")
            or host == "metadata.goog"
        ):
            raise Problem("跳转地址不在支持范围内。")
    else:
        require_public(ip)


def local_addresses():
    # A cloud NAT or container host may have public IPs invisible to getifaddrs.
    try:
        local = {address(item) for item in os.getenv("BOT_LOCAL_IPS", "").split()}
        for adapter in ifaddr.get_adapters():
            for entry in adapter.ips:
                value = entry.ip
                local.add(address(value[0] if isinstance(value, tuple) else value))
        return local
    except (ValueError, OSError) as exc:
        raise Problem("无法确认本机地址，请检查网络配置。") from exc


async def public_addresses(host, port):
    """Reject the entire DNS answer before allowing any connection to an IP."""
    validate_host(host)
    records = await asyncio.get_running_loop().getaddrinfo(
        host, port, type=socket.SOCK_STREAM
    )
    ips = list(dict.fromkeys(address(record[4][0]) for record in records))
    if not ips:
        raise socket.gaierror("No address found")
    local = local_addresses()
    for ip in ips:
        require_public(ip)
        if ip in local:
            raise Problem(BLOCKED)
    return ips


class PublicBackend(httpcore.AnyIOBackend):
    async def connect_tcp(
        self, host, port, timeout=None, local_address=None, socket_options=None
    ):
        try:
            async with asyncio.timeout(timeout) as deadline:
                loop = asyncio.get_running_loop()
                ips = await public_addresses(host, port)
                for i, ip in enumerate(ips):
                    remaining = len(ips) - i
                    budget = (
                        None
                        if deadline.when() is None
                        else (deadline.when() - loop.time()) / remaining
                    )
                    try:
                        # Only TCP sees the numeric IP. HTTP Host, TLS SNI, certificate
                        # verification and pool keys all retain the original hostname.
                        return await super().connect_tcp(
                            str(ip), port, budget, local_address, socket_options
                        )
                    except (httpcore.ConnectError, httpcore.ConnectTimeout):
                        if remaining == 1:
                            raise
        except TimeoutError as exc:
            raise httpcore.ConnectTimeout() from exc
        except OSError as exc:
            raise httpcore.ConnectError("Address resolution failed") from exc


class PublicTransport(httpx.AsyncHTTPTransport):
    def __init__(self):
        # HTTPX 0.29 does not expose httpcore's network_backend constructor option.
        self._pool = httpcore.AsyncConnectionPool(
            ssl_context=httpx.create_ssl_context(trust_env=False),
            network_backend=PublicBackend(),
            keepalive_expiry=5,
        )


def check_transport(client, url):
    # A stock HTTPX transport (including proxy mounts) would resolve the host
    # again outside the guarded backend. Check each hop, including redirects.
    transport = client._transport_for_url(url)
    if isinstance(transport, httpx.AsyncHTTPTransport) and not isinstance(
        transport, PublicTransport
    ):
        raise Problem("媒体下载客户端未启用公网地址校验。")


def public_client(*, timeout):
    return httpx.AsyncClient(
        transport=PublicTransport(), timeout=timeout, trust_env=False
    )
