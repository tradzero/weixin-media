"""Offline tests. All credentials, hosts and messages here are synthetic."""

import asyncio
import io
import json
import os
import subprocess
import tempfile
import unittest
import zipfile
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import httpx
from PIL import Image
from weixin_ilink_client.errors import ApiError, HttpError, TransportError
from weixin_ilink_client.state import MemoryStateStore
from weixin_ilink_client.types import InboundMessage, WeixinCredentials

from bot import binding_error, handle
from common import CheckedTransport, Unconfirmed, lock, session_busy
from media import Problem, download, probe, split
from routes import extract, route
from service import Queue, Service
from sources import DY, XHS, Post, fetch, headers_for, read_limited, resolve

DY_URL = "https://v.douyin.com/Example/"
X_URL = "https://www.xiaohongshu.com/explore/abc?xsec_token=mock=&xsec_source=app_share"


class Capture:
    def __init__(self, stop=None):
        self.calls = []
        self.stop = stop

    async def send(self, kind, val):
        if self.stop is not None and len(self.calls) == self.stop:
            raise Unconfirmed("missing id")
        self.calls.append((kind, val if kind == "text" else val.read_bytes()))


class Checks(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.t = tempfile.TemporaryDirectory()
        self.root = Path(self.t.name)
        self.q = Queue(self.root, "me")
        self.service = Service(self.q)

    def tearDown(self):
        self.q.close()
        self.t.cleanup()

    def test_read_only_session_status_and_exclusive_owner(self):
        with patch.dict(os.environ, {"BOT_STATE_DIR": str(self.root)}):
            self.assertFalse(session_busy())
            self.assertFalse((self.root / "session.lock").exists())
            with lock():
                self.assertTrue(session_busy())
                with self.assertRaises(BlockingIOError):
                    lock()
            self.assertFalse(session_busy())

    def test_launchd_auth_failure_vs_transient_failure(self):
        self.assertTrue(binding_error(ApiError(-14, "getupdates")))
        self.assertTrue(binding_error(HttpError(401, "getupdates", "")))
        self.assertFalse(binding_error(TransportError("network")))
        self.assertFalse(binding_error(ApiError(-2, "sendmessage")))
        self.assertFalse(binding_error(HttpError(403, "cdn", "")))

    async def test_extract(self):
        self.assertEqual(
            extract(r"1.00 分享 https\://v.douyin.com/Example/ WzG:/ :7pm G@V.Lj"),
            [DY_URL],
        )
        self.assertEqual(extract(f"[{X_URL}]({X_URL})，{DY_URL}。"), [X_URL, DY_URL])
        self.assertEqual(
            extract("http://xhslink.cn/o/ABC 复制"), ["https://xhslink.cn/o/ABC"]
        )
        self.assertEqual(
            extract(
                "https://v.douyin.com@evil.invalid/abc https://v.douyin.com.evil.invalid/xyz"
            ),
            [],
        )
        self.assertNotIn("xsec_token", repr(await route(X_URL)))
        self.assertEqual(
            (await route(" ".join(DY_URL + str(i) for i in range(6)))).action,
            "too_many",
        )

    async def test_codex_is_opt_in(self):
        agent = AsyncMock()
        for s in (DY_URL, "继续", "打包", "测试", X_URL, "hello"):
            await route(s, agent)
        agent.classify.assert_not_called()
        agent.classify.return_value = "next"
        self.assertEqual((await route("/ai 下一批", agent)).action, "next")
        agent.classify.return_value = "exec"
        self.assertEqual((await route("/ai 非法", agent)).action, "unknown")

    async def test_restrict_redirects(self):
        calls = []

        def handler(req):
            calls.append(req.url.host)
            return httpx.Response(
                302, headers={"Location": "https://127.0.0.1/private"}
            )

        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as c:
            with self.assertRaises(Problem):
                await resolve(c, DY_URL)
        self.assertEqual(calls, ["v.douyin.com"])

    async def test_no_cookie_on_media(self):
        cookie = self.root / "test"
        cookie.write_text("session=test")
        with patch.dict(os.environ, {"XHS_COOKIE_FILE": str(cookie)}):
            self.assertEqual(headers_for(XHS, X_URL, False)["Cookie"], "session=test")
            self.assertNotIn(
                "Cookie", headers_for(XHS, "https://sns.xhscdn.com/x", True)
            )
            self.assertNotIn(
                "Cookie", headers_for(XHS, "https://xhslink.com/o/mock", False)
            )

    async def test_blocked_note(self):
        async with httpx.AsyncClient(
            transport=httpx.MockTransport(
                lambda req: httpx.Response(302, headers={"Location": "/404/sec_abc"})
            )
        ) as c:
            with self.assertRaisesRegex(Problem, "限制"):
                await resolve(c, X_URL)

    async def test_download_limit(self):
        async with httpx.AsyncClient(
            transport=httpx.MockTransport(
                lambda req: httpx.Response(200, content=b"12345")
            )
        ) as c:
            async with fetch(c, DY_URL, DY) as r:
                with self.assertRaises(Problem):
                    await read_limited(r, 4)

    async def test_real_parser_simulated_album(self):
        img = io.BytesIO()
        Image.new("RGB", (32, 32)).save(img, format="JPEG")
        urls = ["https://img.douyinpic.com/" + str(i) for i in range(12)]
        item = {"images": [{"url_list": [u]} for u in urls]}
        payload = {"loaderData": {"page": {"noteInfoRes": {"item_list": [item]}}}}

        def handler(req):
            if str(req.url) == DY_URL:
                return httpx.Response(
                    200, text="window._ROUTER_DATA = " + json.dumps(payload)
                )
            return httpx.Response(
                200, content=img.getvalue(), headers={"Content-Type": "image/jpeg"}
            )

        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as c:
            post = await resolve(c, DY_URL)
            self.assertEqual(post.urls, [[u] for u in urls])
            files = await download(c, post, self.root)
            self.assertEqual(
                [p.name for p in files], [f"{i:03}.jpg" for i in range(1, 13)]
            )

    async def test_xhs_album(self):
        note = {
            "type": "normal",
            "title": "demo",
            "desc": "test",
            "imageList": [
                {
                    "livePhoto": False,
                    "width": 32,
                    "height": 32,
                    "urlDefault": "https://sns.xhscdn.com/demo.jpg",
                }
            ],
        }
        payload = {"noteData": {"data": {"noteData": note}}}
        html = "<script>window.__INITIAL_STATE__=" + json.dumps(payload) + "</script>"
        async with httpx.AsyncClient(
            transport=httpx.MockTransport(lambda req: httpx.Response(200, text=html))
        ) as c:
            post = await resolve(c, X_URL)
            self.assertFalse(post.video)
            self.assertEqual(len(post.urls), 1)
            self.assertIn("https://sns.xhscdn.com/demo.jpg", post.urls[0])

    async def mock_album(self, url, folder):
        files = [folder / f"{i:03}.jpg" for i in range(1, 13)]
        for i, p in enumerate(files):
            p.write_bytes(bytes([i]))
        return files, Post(DY, False, [])

    async def test_paging_restart_zip_and_cancel(self):
        out = Capture()
        with patch("service.prepare", self.mock_album):
            await self.service.handle(DY_URL, out)
        self.assertEqual(len(out.calls), 9)
        self.assertEqual(out.calls[0], ("text", "解析中…"))
        self.assertIn("7/12", out.calls[-1][1])
        self.q.close()
        self.q = Queue(self.root, "me")
        self.service = Service(self.q)
        await self.service.handle("继续", out)
        self.assertEqual(
            [v for k, v in out.calls if k == "image"], [bytes([i]) for i in range(12)]
        )
        await self.service.handle("打包", out)
        with zipfile.ZipFile(io.BytesIO(out.calls[-1][1])) as z:
            self.assertEqual(len(z.namelist()), 12)
            self.assertEqual(z.read("012.jpg"), b"\x0b")
        await self.service.handle("取消", out)
        self.assertIsNone(self.q.current())
        self.assertFalse(list(self.q.base.iterdir()))

    async def test_repeat_after_failure(self):
        with patch("service.prepare", self.mock_album):
            with self.assertRaises(Unconfirmed):
                await self.service.handle(DY_URL, Capture(stop=4))
        self.assertEqual(self.q.current()[2], 3)
        out = Capture()
        await self.service.handle("继续", out)
        self.assertEqual(out.calls[0][1], bytes([3]))
        with patch("service.time.time", return_value=10**11):
            self.q.cleanup()
            self.assertIsNone(self.q.current())
            self.assertFalse(list(self.q.base.iterdir()))

    async def test_owner_only_and_dedup(self):
        state = MemoryStateStore()
        client = SimpleNamespace(
            credentials=WeixinCredentials(
                "bot", "fake", "https://ilinkai.weixin.qq.com", "me"
            ),
            send_text=AsyncMock(),
        )
        for owner in ("other", "me", "me"):
            m = InboundMessage.from_mapping(
                "bot",
                {
                    "message_id": 123,
                    "context_token": "mock",
                    "from_user_id": owner,
                    "item_list": [{"type": 1, "text_item": {"text": "帮助"}}],
                },
            )
            await handle(client, self.service, state, m)
        self.assertEqual(client.send_text.await_count, 1)
        self.assertEqual(client.send_text.call_args.args[0], "me")

    async def test_no_unconfirmed_ack(self):
        for val, err in [
            ({"ret": 0}, Unconfirmed),
            ({"ret": -2}, ApiError),
            ({"ret": 0, "errcode": 11}, ApiError),
        ]:
            async with httpx.AsyncClient(
                transport=httpx.MockTransport(lambda req: httpx.Response(200, json=val))
            ) as c:
                t = CheckedTransport(http_client=c)
                with self.assertRaises(err):
                    await t.send_message(
                        WeixinCredentials(
                            "bot", "fake", "https://ilinkai.weixin.qq.com", "me"
                        ),
                        {},
                    )

    async def test_video_download_keeps_audio_and_split(self):
        src = self.root / "local.mp4"
        await asyncio.to_thread(
            subprocess.run,
            [
                "ffmpeg",
                "-v",
                "error",
                "-f",
                "lavfi",
                "-i",
                "testsrc2=s=320x240:r=12:d=5",
                "-f",
                "lavfi",
                "-i",
                "sine=frequency=440:duration=5",
                "-g",
                "12",
                "-c:v",
                "libx264",
                "-c:a",
                "aac",
                "-shortest",
                "-movflags",
                "+faststart",
                str(src),
            ],
            check=True,
        )
        data = src.read_bytes()

        def handler(req):
            self.assertEqual(req.method, "GET")
            return httpx.Response(
                200,
                headers={"content-type": "video/mp4"},
                content=data,
            )

        post = Post(DY, True, [["https://v.douyinvod.com/v.mp4"]])
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as c:
            files = await download(c, post, self.root)
        self.assertAlmostEqual((await probe(files[0]))[0], 5, delta=0.2)
        _, streams = await probe(files[0])
        self.assertIn("audio", [s["codec_type"] for s in streams])
        self.assertFalse(post.silent_videos)
        cap = int(files[0].stat().st_size * 0.55)
        parts = await split(files[0], cap)
        self.assertGreaterEqual(len(parts), 2)
        self.assertTrue(all(0 < p.stat().st_size <= cap for p in parts))
        for part in parts:
            _, streams = await probe(part)
            self.assertIn("audio", [s["codec_type"] for s in streams])

    async def test_separate_audio_is_muxed(self):
        video = self.root / "source-video.mp4"
        audio = self.root / "source-audio.mp4"
        await asyncio.to_thread(
            subprocess.run,
            [
                "ffmpeg",
                "-v",
                "error",
                "-f",
                "lavfi",
                "-i",
                "testsrc2=s=160x120:r=12:d=3",
                "-an",
                "-c:v",
                "libx264",
                "-movflags",
                "+faststart",
                str(video),
            ],
            check=True,
        )
        await asyncio.to_thread(
            subprocess.run,
            [
                "ffmpeg",
                "-v",
                "error",
                "-f",
                "lavfi",
                "-i",
                "sine=frequency=660:duration=3",
                "-vn",
                "-c:a",
                "aac",
                "-movflags",
                "+faststart",
                str(audio),
            ],
            check=True,
        )
        video_data, audio_data = video.read_bytes(), audio.read_bytes()

        def handler(req):
            if req.url.path.endswith("audio.mp4"):
                return httpx.Response(
                    200,
                    headers={"content-type": "audio/mp4"},
                    content=audio_data,
                )
            return httpx.Response(
                200, headers={"content-type": "video/mp4"}, content=video_data
            )

        post = Post(
            "bilibili",
            True,
            [["https://cdn.bilivideo.com/video.mp4"]],
            video_stream=True,
            audio_streams=["https://cdn.bilivideo.com/audio.mp4"],
        )
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as c:
            files = await download(c, post, self.root)
        duration, streams = await probe(files[0])
        self.assertAlmostEqual(duration, 3, delta=0.2)
        self.assertIn("audio", [s["codec_type"] for s in streams])
        self.assertFalse(post.silent_videos)

    async def test_silent_source_is_marked(self):
        video = self.root / "silent.mp4"
        await asyncio.to_thread(
            subprocess.run,
            [
                "ffmpeg",
                "-v",
                "error",
                "-f",
                "lavfi",
                "-i",
                "testsrc2=s=160x120:r=12:d=2",
                "-an",
                "-c:v",
                "libx264",
                "-movflags",
                "+faststart",
                str(video),
            ],
            check=True,
        )
        data = video.read_bytes()
        post = Post(DY, True, [["https://v.douyinvod.com/silent.mp4"]])
        async with httpx.AsyncClient(
            transport=httpx.MockTransport(
                lambda req: httpx.Response(
                    200,
                    headers={"content-type": "video/mp4"},
                    content=data,
                )
            )
        ) as c:
            files = await download(c, post, self.root)
        _, streams = await probe(files[0])
        self.assertNotIn("audio", [s["codec_type"] for s in streams])
        self.assertEqual(post.silent_videos, {1})

    async def test_total_cap_retry_keeps_state_clean(self):
        calls = {"split": 0}

        async def split(path):
            calls["split"] += 1
            if calls["split"] == 1:
                one = path.with_name("part-001.mp4")
                two = path.with_name("part-002.mp4")
                one.write_bytes(b"a" * 600)
                two.write_bytes(b"b" * 600)
                path.unlink()
                return [one, two]
            return [path]

        async def probe(path):
            if path.name.startswith("part-"):
                return 1, [{"codec_type": "video"}]
            return 1, [{"codec_type": "video"}, {"codec_type": "audio"}]

        post = Post(
            DY,
            True,
            [["https://v.douyinvod.com/a.mp4", "https://v.douyinvod.com/b.mp4"]],
        )
        async with httpx.AsyncClient(
            transport=httpx.MockTransport(
                lambda req: httpx.Response(
                    200,
                    headers={"content-type": "video/mp4"},
                    content=b"video",
                )
            )
        ) as c:
            with (
                patch("media.MAX_SOURCE", 1000),
                patch("media.split", split),
                patch("media.probe", probe),
            ):
                files = await download(c, post, self.root)
        self.assertEqual([f.name for f in files], ["video.mp4"])
        self.assertFalse(post.silent_videos)
        self.assertFalse((self.root / "part-001.mp4").exists())
        self.assertFalse((self.root / "part-002.mp4").exists())

    async def test_silent_video_is_reported(self):
        async def prepare(url, folder):
            path = folder / "v.mp4"
            path.write_bytes(b"video")
            return [path], Post(DY, True, [["mock"]], silent_videos={1})

        out = Capture()
        with patch("service.prepare", prepare):
            await self.service.handle(DY_URL, out)
        self.assertEqual(out.calls[0], ("text", "解析中…"))
        self.assertIn("未包含音轨", out.calls[1][1])
        self.assertEqual(out.calls[2], ("video", b"video"))

    async def test_preserve_pending_if_new_url_is_blocked(self):
        with patch("service.prepare", self.mock_album):
            await self.service.handle(DY_URL, Capture())
        error = Capture()
        with patch("service.prepare", side_effect=Problem("访问受限")):
            await self.service.handle(X_URL, error)
        self.assertEqual(error.calls, [("text", "解析中…"), ("text", "访问受限")])
        out = Capture()
        await self.service.handle("继续", out)
        self.assertEqual(
            [val for _, val in out.calls], [bytes([i]) for i in range(7, 12)]
        )

    async def test_inbound_to_outbound(self):
        client = SimpleNamespace(
            credentials=WeixinCredentials(
                "bot", "fake", "https://ilinkai.weixin.qq.com", "me"
            ),
            send_media=AsyncMock(),
            send_text=AsyncMock(),
        )
        m = InboundMessage.from_mapping(
            "bot",
            {
                "message_id": 247,
                "context_token": "ctx",
                "from_user_id": "me",
                "item_list": [
                    {
                        "type": 1,
                        "text_item": {"text": "复制打开抖音 " + DY_URL + "，分享"},
                    }
                ],
            },
        )
        with patch("service.prepare", self.mock_album):
            await handle(client, self.service, MemoryStateStore(), m)
        self.assertEqual(client.send_media.await_count, 7)
        self.assertEqual(client.send_text.await_count, 2)
        self.assertEqual(client.send_text.await_args_list[0].args, ("me", "解析中…"))
        self.assertTrue(
            all(
                call.args[0] == "me" and call.kwargs["context_token"] == "ctx"
                for call in client.send_media.await_args_list
            )
        )

    async def test_populated_sources_no_leak(self):
        def denied(req):
            self.assertNotIn("Cookie", req.headers)
            return httpx.Response(403)

        async with httpx.AsyncClient(transport=httpx.MockTransport(denied)) as c:
            c.cookies.set("ignored", "fake")
            with self.assertRaises(Problem) as error:
                await resolve(c, X_URL)
        self.assertNotIn("mock", str(error.exception))

    async def test_multiple_links_in_one_batch(self):
        async def fake(url, folder):
            if url == X_URL:
                raise Problem("访问受限")
            return await self.mock_album(url, folder)

        out = Capture()
        with patch("service.prepare", fake):
            await self.service.handle(X_URL + " " + DY_URL, out)
        self.assertEqual(len(out.calls), 9)
        self.assertEqual(out.calls[0], ("text", "解析中…"))
        self.assertIn("访问受限", out.calls[1][1])
        self.assertEqual(out.calls[2], ("image", bytes([0])))
        self.assertIn("继续", out.calls[-1][1])
