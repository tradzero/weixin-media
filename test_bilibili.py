"""Offline Bilibili metadata fallback and alternate HTTPS edge tests."""

import asyncio
import json
import subprocess
import unittest
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

import httpx

from sources import DY, Problem, fetch, resolve
from test_public_net import V4, V6, records, stream
from public_net import public_client

BV = "BV123456789A"
VIDEO = "https://www.bilibili.com/video/" + BV + "/"
DETAIL = {"bvid": BV, "pages": [{"page": 1, "cid": 13}, {"page": 2, "cid": 27}]}
FIRST = "https://video.example.org:4483/v"
BACKUP = "https://edge.example.org/video"
TRACK = "https://audio.example.org:8082/a"
PLAY = {
    "dash": {
        "video": [{"codecs": "avc1", "baseUrl": FIRST, "backupUrl": [BACKUP]}],
        "audio": [
            {
                "codecs": "mp4a",
                "baseUrl": TRACK,
                "backupUrl": ["https://edge.example.org:4483/a"],
            }
        ],
    }
}


class BiliMetadata(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.dns = self.enterContext(
            patch.object(
                asyncio.get_running_loop(), "getaddrinfo", return_value=records(V4, V6)
            )
        )
        self.enterContext(patch("public_net.local_addresses", return_value=set()))
        self.run_curl = self.enterContext(patch("aggregate.subprocess.run"))

    async def test_once_per_api_only_after_412(self):
        for blocked in ("view", "playurl"):
            requests = []

            def primary(req):
                name = req.url.path.split("/")[-1]
                requests.append(name)
                if name == blocked:
                    return httpx.Response(412)
                return httpx.Response(200, json={"code": 0, "data": DETAIL})

            def alternate(cmd, **kwargs):
                self.assertEqual(cmd[:3], ["curl", "-q", "-4"])
                self.assertEqual(kwargs["env"], {})
                self.assertIn(f"api.bilibili.com:443:{V4}", cmd)
                self.assertIn(VIDEO, cmd)
                self.assertNotIn("--location", cmd)
                self.assertNotIn("-L", cmd)
                self.assertNotIn("secret", " ".join(cmd))
                self.assertNotIn("cookie", " ".join(cmd).lower())
                url = urlsplit(cmd[-1])
                self.assertEqual(
                    (url.scheme, url.netloc), ("https", "api.bilibili.com")
                )
                if url.path == "/x/web-interface/view":
                    data = DETAIL
                else:
                    self.assertEqual(url.path, "/x/player/playurl")
                    self.assertEqual(parse_qs(url.query)["cid"], ["27"])
                    data = PLAY
                body = json.dumps({"code": 0, "data": data}).encode()
                return subprocess.CompletedProcess(cmd, 0, body + b"\n200")

            self.run_curl.reset_mock()
            self.run_curl.side_effect = alternate
            async with httpx.AsyncClient(
                transport=httpx.MockTransport(primary)
            ) as client:
                post = await resolve(client, VIDEO + "?p=2&share=secret")
            self.assertEqual(
                requests, ["view"] if blocked == "view" else ["view", "playurl"]
            )
            self.assertEqual(self.run_curl.call_count, 2 if blocked == "view" else 1)
            self.assertEqual(post.urls, [[BACKUP, FIRST]])
            self.assertEqual(
                post.audio_streams, [TRACK, "https://edge.example.org:4483/a"]
            )

    async def test_no_fallback_for_other_http_errors_posts_or_media(self):
        for status, url, media in [
            (403, VIDEO, False),
            (412, "https://t.bilibili.com/123456789012345678", False),
            (412, FIRST, True),
        ]:
            async with httpx.AsyncClient(
                transport=httpx.MockTransport(lambda r: httpx.Response(status))
            ) as c:
                with self.assertRaises(Problem):
                    if media:
                        async with fetch(c, url, "bilibili", media=True):
                            self.fail()
                    else:
                        await resolve(c, url)
        self.run_curl.assert_not_called()

    async def test_fallback_stops_on_denial_redirect_or_missing_curl(self):
        for result, msg in [
            (subprocess.CompletedProcess([], 0, b"secret\n412"), "作品详情.*412"),
            (subprocess.CompletedProcess([], 0, b"secret\n302"), "作品详情.*302"),
            (FileNotFoundError(), "缺少 curl"),
            (subprocess.TimeoutExpired("curl", 14), "备用请求失败"),
        ]:
            self.run_curl.reset_mock()
            self.run_curl.side_effect = [result]
            async with httpx.AsyncClient(
                transport=httpx.MockTransport(lambda r: httpx.Response(412))
            ) as c:
                with self.assertRaisesRegex(Problem, msg) as error:
                    await resolve(c, VIDEO)
                self.assertNotIn("secret", str(error.exception))
                self.run_curl.assert_called_once()

    async def test_fallback_rechecks_all_addresses(self):
        self.dns.return_value = records(V4, "169.254.169.254")
        async with httpx.AsyncClient(
            transport=httpx.MockTransport(lambda r: httpx.Response(412))
        ) as c:
            with self.assertRaisesRegex(Problem, "非公网"):
                await resolve(c, VIDEO)
        self.run_curl.assert_not_called()

    async def test_ports_only_on_bili_https_media(self):
        with patch("httpcore.AnyIOBackend.connect_tcp") as connect:
            c = await self.enterAsyncContext(public_client(timeout=3))
            connect.side_effect = [stream(TRACK), stream()]
            async with fetch(c, FIRST, "bilibili", media=True) as r:
                self.assertEqual(str(r.url), TRACK)
            self.assertEqual(
                [v.args[:2] for v in connect.await_args_list], [(V4, 4483), (V4, 8082)]
            )
            for site, url, media in [
                (DY, FIRST, True),
                ("twitter", TRACK, True),
                ("bilibili", "https://www.bilibili.com:4483/video/" + BV, False),
                ("bilibili", FIRST.replace("https:", "http:"), True),
                ("bilibili", FIRST.replace("4483", "8443"), True),
                ("bilibili", "https://user@edge.example.org:8082/a", True),
                ("bilibili", "https://169.254.169.254:4483/v", True),
            ]:
                with self.subTest(url=url), self.assertRaises(Problem):
                    async with fetch(c, url, site, media=media):
                        self.fail()
            self.dns.return_value = records("10.0.0.2")
            with self.assertRaisesRegex(Problem, "非公网"):
                async with fetch(c, FIRST, "bilibili", media=True):
                    self.fail()
            self.assertEqual(connect.await_count, 2)
