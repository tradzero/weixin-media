"""Offline tests for albums, display-only audio metadata and motion video delivery."""

import asyncio
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

import httpx

from routes import route
from service import Queue, Service
from sources import DY, XHS, Post, Problem, douyin_item, music_summary, resolve
from test_bot import Capture, DY_URL, X_URL
from common import Unconfirmed

SLIDES = "https://www.iesdouyin.com/share/slides/123/"
IMAGE = "https://img.douyinpic.com/demo.jpg"
TRACK = "https://img.douyinstatic.com/song.mp3"
VIDEO = "https://v26-default.365yg.com/track.mp4?token=mock"
MUSIC = {
    "title": "示例",
    "author": "甲",
    "duration": 81,
    "play_url": {"url_list": [TRACK]},
}
ALBUM = {
    "aweme_id": "123",
    "images": [
        {"url_list": [IMAGE]},
        {"url_list": [IMAGE], "video": {"play_addr": {"url_list": [VIDEO]}}},
    ],
    "music": MUSIC,
    "video": {"play_addr": {"url_list": [TRACK]}},
}


class Parsing(unittest.IsolatedAsyncioTestCase):
    async def test_slides_landing_metadata_only(self):
        calls = []

        def handler(req):
            self.assertNotIn("cookie", req.headers)
            calls.append(req.url.path)
            if str(req.url) == DY_URL:
                return httpx.Response(
                    302, headers={"Location": SLIDES, "Set-Cookie": "hidden=1"}
                )
            if str(req.url) == SLIDES:
                return httpx.Response(200, text="<title>抖音</title>")
            self.assertEqual(req.url.path, "/web/api/v2/aweme/slidesinfo/")
            self.assertEqual(req.url.params["aweme_ids"], "[123]")
            return httpx.Response(
                200,
                json={"status_code": 0, "aweme_details": [{"aweme_id": "124"}, ALBUM]},
            )

        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            post = await resolve(client, DY_URL)
        self.assertEqual(len(calls), 3)
        self.assertEqual(post.audio, "《示例》 · 甲 · 1:21")
        self.assertEqual(post.urls, [[IMAGE], [IMAGE]])
        self.assertEqual(post.live, {2: [VIDEO]})
        self.assertNotIn("token", repr(post))
        self.assertNotIn(TRACK, repr(post))
        self.assertFalse(post.video)

    async def test_slides_wrong_id_or_incomplete(self):
        for row in [
            {"aweme_id": "111"},
            dict(ALBUM, images=[]),
            dict(ALBUM, clip_paging={"has_more": True}),
        ]:

            def handler(req):
                if str(req.url) == SLIDES:
                    return httpx.Response(200, text="slides")
                return httpx.Response(
                    200, json={"status_code": 0, "aweme_details": [row]}
                )

            async with httpx.AsyncClient(
                transport=httpx.MockTransport(handler)
            ) as client:
                with self.assertRaises(Problem):
                    await resolve(client, SLIDES)

    async def test_note_discovers_live_or_retains_stills(self):
        item = dict(ALBUM, images=[{"url_list": [IMAGE]}] * 2)
        for unavailable in [False, True]:

            def handler(req):
                if str(req.url) == DY_URL:
                    data = {
                        "loaderData": {"post": {"noteInfoRes": {"item_list": [item]}}}
                    }
                    return httpx.Response(
                        200, text="window._ROUTER_DATA=" + json.dumps(data)
                    )
                if unavailable:
                    raise httpx.ReadTimeout("test")
                return httpx.Response(
                    200, json={"status_code": 0, "aweme_details": [ALBUM]}
                )

            async with httpx.AsyncClient(
                transport=httpx.MockTransport(handler)
            ) as client:
                post = await resolve(client, DY_URL)
            self.assertEqual(post.live, {} if unavailable else {2: [VIDEO]})
            self.assertEqual(post.urls, [[IMAGE], [IMAGE]])

    async def test_xhs_partial_streams_preserve_positions(self):
        still = {
            "urlDefault": "https://sns.xhscdn.com/cover.jpg",
            "width": 24,
            "height": 24,
        }
        clip = "https://sns.xhscdn.com/motion.mp4"
        images = [
            still,
            dict(still, livePhoto=True),
            dict(still, livePhoto=True, stream={"h264": [{"masterUrl": clip}]}),
        ]
        note = {"type": "normal", "title": "demo", "desc": "test", "imageList": images}
        data = {"noteData": {"data": {"noteData": note}}}
        html = "<script>window.__INITIAL_STATE__=" + json.dumps(data) + "</script>"
        async with httpx.AsyncClient(
            transport=httpx.MockTransport(lambda req: httpx.Response(200, text=html))
        ) as client:
            post = await resolve(client, X_URL)
        self.assertEqual(post.platform, XHS)
        self.assertEqual(len(post.urls), 3)
        self.assertEqual(post.live, {3: [clip]})
        self.assertNotIn(clip, str(post.urls))

    async def test_no_audio_body(self):
        fake_photo = {"url_list": [IMAGE], "video": ALBUM["video"]}
        self.assertFalse(douyin_item(dict(ALBUM, images=[fake_photo])).live)
        with self.assertRaises(Problem):
            douyin_item(dict(ALBUM, images=[]))
        self.assertFalse(music_summary({"title": TRACK, "author": "token=mock"}))
        self.assertFalse(douyin_item(dict(ALBUM, images=[{"url_list": [IMAGE]}])).live)

    async def test_direct_routing(self):
        agent = AsyncMock()
        for text, action, num in [
            ("音频", "audio", None),
            (" 实况 ", "live", None),
            ("LIVE 13", "live", 13),
            ("实况2", "live", 2),
            ("音频 " + DY_URL, "parse", None),
        ]:
            intent = await route(text, agent)
            self.assertEqual((intent.action, intent.photo), (action, num))
        agent.classify.assert_not_called()


class Delivery(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.t = tempfile.TemporaryDirectory()
        self.root = Path(self.t.name)
        self.q = Queue(self.root, "owner")
        self.service = Service(self.q)

    def tearDown(self):
        self.q.close()
        self.t.cleanup()

    async def album(self, url, folder):
        files = [folder / f"{i:03}.jpg" for i in range(1, 11)]
        for i, path in enumerate(files, 1):
            path.write_bytes(bytes([i]))
        return files, Post(
            DY,
            False,
            [],
            audio=music_summary(MUSIC),
            live={n: [VIDEO] for n in (2, 5, 7, 10)},
        )

    async def clip(self, site, urls, dest):
        self.assertEqual((site, urls), (DY, [VIDEO]))
        dest.write_bytes(dest.name.encode())
        return True

    async def load(self, text=DY_URL):
        out = Capture()
        with (
            patch("service.prepare", self.album),
            patch("service.live_video") as download,
        ):
            await self.service.handle(text, out)
            download.assert_not_called()
        self.assertEqual([k for k, _ in out.calls], ["text"] + ["image"] * 7 + ["text"])
        self.assertIn("实况", out.calls[-1][1])
        for file in self.root.rglob("*"):
            if file.is_file():
                self.assertNotIn(b"token=mock", file.read_bytes())

    async def test_two_cursors_and_zip(self):
        await self.load()
        out = Capture()
        await self.service.handle("音频", out)
        self.assertIn("《示例》 · 甲 · 1:21", out.calls[0][1])
        with patch("service.live_video", self.clip):
            await self.service.handle("实况", out)
            self.assertEqual(self.q.live_pos, 3)
            self.assertEqual(self.q.current()[2], 7)
            await self.service.handle("继续", out)
            await self.service.handle("live", out)
        self.assertEqual(
            [v for k, v in out.calls if k == "video"],
            [f"live-{n:03}.mp4".encode() for n in (2, 5, 7, 10)],
        )
        self.assertEqual(
            [v for k, v in out.calls if k == "image"],
            [bytes([8]), bytes([9]), bytes([10])],
        )
        self.assertFalse(list(self.root.rglob("*.mp4")))
        await self.service.handle("打包", out)
        self.assertEqual(out.calls[-1][0], "file")
        await self.service.handle("取消", out)
        self.assertIsNone(self.q.live)
        await self.service.handle("音频", out)
        self.assertNotIn("示例", out.calls[-1][1])

    async def test_selected_image_across_two_links(self):
        await self.load(DY_URL + " " + X_URL)
        out = Capture()
        with patch("service.live_video", self.clip):
            await self.service.handle("实况 11", out)
            await self.service.handle("Live 12", out)
        self.assertIn("没有", out.calls[0][1])
        self.assertEqual(out.calls[1], ("video", b"live-012.mp4"))
        self.assertEqual((self.q.live_pos, self.q.current()[2]), (0, 7))
        await self.service.handle("音频", out)
        self.assertIn("第 2 条", out.calls[-1][1])

    async def test_motion_retry_and_expiry(self):
        await self.load()
        with patch("service.live_video", self.clip):
            with self.assertRaises(Unconfirmed):
                await self.service.handle("实况", Capture(stop=1))
            self.assertEqual(self.q.live_pos, 1)
            out = Capture()
            await self.service.handle("实况", out)
            self.assertEqual(out.calls[0], ("video", b"live-005.mp4"))
        with patch("service.time.time", return_value=10**11):
            await self.service.handle("实况", out)
        self.assertIsNone(self.q.live)
        self.assertIsNone(self.q.current())

    async def test_motion_fetch_failure_isolated(self):
        await self.load()
        out = Capture()
        with patch("service.live_video", side_effect=asyncio.TimeoutError):
            await self.service.handle("实况", out)
        self.assertIn("2、5、7", out.calls[-1][1])
        self.assertEqual(self.q.current()[2], 7)
        self.assertFalse(list(self.root.rglob("*.mp4")))
        with patch("service.live_video", self.clip):
            await self.service.handle("实况 5", out)
        self.assertEqual(out.calls[-1][0], "video")

    async def test_restart_keeps_audio_not_signed_urls(self):
        await self.load()
        self.q.close()
        self.q = Queue(self.root, "owner")
        self.service = Service(self.q)
        out = Capture()
        await self.service.handle("音频", out)
        self.assertIn("示例", out.calls[-1][1])
        await self.service.handle("实况", out)
        self.assertIn("重新发送", out.calls[-1][1])
        self.assertEqual(self.q.current()[2], 7)
