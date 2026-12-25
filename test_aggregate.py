"""Offline regression tests. No user URLs, account or network required."""

import io
import json
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch, AsyncMock
import httpx
from PIL import Image
from parsehub.types import ImageRef, VideoRef, LivePhotoRef, MusicRef, AniRef
from aggregate import normalize, canonical, READERS
from platforms import platform, SITES
from sources import Problem, Post, resolve, fetch
from routes import route, extract
from service import Service, Queue
from media import download
from test_bot import Capture, DY_URL

BV = "BV123456789A"
B = "https://www.bilibili.com/video/" + BV
KS = "https://v.kuaishou.com/test"
Z = "https://share.xiaochuankeji.cn/hybrid/share/post?pid=123"
X = "https://x.com/example/status/1234"
PIC = "https://pbs.twimg.com/test"
VID = "https://video.twimg.com/test"
EXAMPLES = {
    "bilibili": B,
    "kuaishou": KS,
    "weixin": "https://mp.weixin.qq.com/s/test",
    "toutiao": "https://m.toutiao.com/is/test/",
    "zuiyou": Z,
    "pipix": "https://h5.pipix.com/s/test",
    "weibo": "https://m.weibo.cn/123/123456789",
    "tieba": "https://tieba.baidu.com/p/1234",
    "douban": "https://www.douban.com/group/topic/123",
    "coolapk": "https://www.coolapk.com/feed/123",
    "jandan": "https://jandan.net/t/123",
    "bangumi": "https://bgm.tv/group/topic/12",
    "medium": "https://medium.com/@demo/story-0123456789ab",
    "twitter": X,
    "instagram": "https://www.instagram.com/reel/abc/",
    "threads": "https://www.threads.com/@test/post/id",
    "tiktok": "https://www.tiktok.com/@test/video/123",
    "youtube": "https://youtu.be/1234567890a",
    "channels": "https://weixin.qq.com/sph/test",
    "zhihu": "https://www.zhihu.com/question/12/answer/34",
}


def jpeg():
    target = io.BytesIO()
    Image.new("RGB", (3, 3), "orange").save(target, format="JPEG")
    return target.getvalue()


class Platforms(unittest.IsolatedAsyncioTestCase):
    def test_examples_match_all(self):
        self.assertEqual(EXAMPLES.keys(), SITES.keys())
        for key, link in EXAMPLES.items():
            with self.subTest(site=key):
                self.assertEqual(platform(link), key)
                self.assertEqual(extract(f"复制 [{link}]({link})。"), [link])
        self.assertEqual(
            set(READERS),
            {
                "zuiyou",
                "toutiao",
                "twitter",
                "threads",
                "coolapk",
                "douban",
                "medium",
                "jandan",
                "bangumi",
            },
        )

    async def test_share_order_and_cap(self):
        self.assertEqual(
            extract(DY_URL + " " + KS + " " + X + " " + r"https\://b23.tv/abc"),
            [DY_URL, KS, X, "https://b23.tv/abc"],
        )
        self.assertEqual(
            (await route(" ".join(list(EXAMPLES.values())[:6]))).action, "too_many"
        )
        self.assertEqual((await route("平台")).action, "platforms")
        self.assertNotIn("pid", repr(await route(Z)))

    def test_unknown_links_stay_off_network(self):
        for link in [
            "https://b23.tv.evil.invalid/foo",
            "https://user@b23.tv/abc",
            "https://b23.tv:444/abc",
            "https://127.0.0.1/",
            "https://m.weibo.cn/login",
            "https://v.kuaishou.com/../private",
            "https://mp.weixin.qq.com/s?x=a",
            "https://www.youtube.com/watch?list=123",
            "https://www.bilibili.com/audio/au123",
            "https://share.xiaochuankeji.cn/hybrid/share/post?pid=../123",
            "https://x.com/example",
        ]:
            self.assertEqual(extract(link), [], link)

    def test_clean_params(self):
        self.assertEqual(canonical("zuiyou", Z + "&shareKey=private"), Z)
        self.assertEqual(canonical("bilibili", B + "?p=2&spm=123"), B + "?p=2")
        self.assertEqual(canonical("twitter", X + "?s=95"), X)

    async def test_deny_cross_site_redirect_and_no_cookie(self):
        calls = []

        def req(r):
            calls.append(r)
            self.assertNotIn("cookie", r.headers)
            return httpx.Response(302, headers={"location": "http://127.0.0.1/exfil"})

        async with httpx.AsyncClient(
            transport=httpx.MockTransport(req), cookies={"x": "secret"}
        ) as client:
            with self.assertRaises(Problem):
                await resolve(client, KS)
            with self.assertRaises(Problem):
                async with fetch(client, PIC, "twitter", media=True):
                    self.fail()
        self.assertEqual(len(calls), 2)

    async def test_login_sites_never_contacted(self):
        async with httpx.AsyncClient(
            transport=httpx.MockTransport(lambda r: self.fail())
        ) as client:
            for key in ["channels", "zhihu"]:
                with self.assertRaisesRegex(Problem, "登录"):
                    await resolve(client, EXAMPLES[key])

    async def test_bili_short_selects_page_and_visual_dash_only(self):
        def req(r):
            self.assertNotIn("cookie", r.headers)
            if r.url.host == "b23.tv":
                return httpx.Response(302, headers={"location": B + "?p=2&spm=123"})
            if r.url.host == "www.bilibili.com":
                self.fail("A video redirect already supplies the BV and part number")
            self.assertEqual(r.url.host, "api.bilibili.com")
            if r.url.path.endswith("view"):
                return httpx.Response(
                    200,
                    json={
                        "code": 0,
                        "data": {
                            "bvid": BV,
                            "pages": [{"page": 1, "cid": 1}, {"page": 2, "cid": 2}],
                        },
                    },
                )
            self.assertEqual(r.url.params.get("cid"), "2")
            videos = [
                {
                    "codecs": "avc1",
                    "height": h,
                    "baseUrl": f"https://cdn.bilivideo.com/{h}",
                }
                for h in (360, 480)
            ]
            return httpx.Response(
                200,
                json={
                    "code": 0,
                    "data": {
                        "dash": {
                            "audio": [
                                {
                                    "codecs": "mp4a.40.2",
                                    "baseUrl": "https://cdn.bilivideo.com/audio",
                                }
                            ],
                            "video": videos,
                        }
                    },
                },
            )

        async with httpx.AsyncClient(transport=httpx.MockTransport(req)) as c:
            post = await resolve(c, "https://b23.tv/demo")
        self.assertTrue(post.video_stream)
        self.assertEqual(post.urls, [["https://cdn.bilivideo.com/480"]])
        self.assertEqual(post.audio_streams, ["https://cdn.bilivideo.com/audio"])

    async def test_youtube_no_direct_visual_track(self):
        def req(r):
            return httpx.Response(
                200,
                text='var ytInitialPlayerResponse = {"playabilityStatus":{"status":"OK"},"videoDetails":{"videoId":"1234567890a"},"streamingData":{"adaptiveFormats":[{"mimeType":"audio/mp4","url":"https://foo.googlevideo.com/audio"}]}};',
            )

        async with httpx.AsyncClient(transport=httpx.MockTransport(req)) as c:
            with self.assertRaisesRegex(Problem, "独立画面"):
                await resolve(c, EXAMPLES["youtube"])

    async def test_null_youtube_state_does_not_hide_later_valid_data(self):
        def req(r):
            body = {
                "playabilityStatus": {"status": "OK"},
                "videoDetails": {"videoId": "1234567890a"},
                "streamingData": {
                    "adaptiveFormats": [
                        {
                            "mimeType": 'video/mp4; codecs="avc1.420"',
                            "url": "https://cdn.googlevideo.com/visual",
                            "height": 360,
                        }
                    ]
                },
            }
            return httpx.Response(
                200,
                text="ytInitialPlayerResponse=null;ytInitialPlayerResponse="
                + json.dumps(body),
            )

        async with httpx.AsyncClient(transport=httpx.MockTransport(req)) as c:
            post = await resolve(c, EXAMPLES["youtube"])
        self.assertEqual(post.urls, [["https://cdn.googlevideo.com/visual"]])
        self.assertTrue(post.video_stream)

    async def test_visitor_page_is_not_followed(self):
        calls = []

        def req(r):
            calls.append(r.url.host)
            return httpx.Response(
                302,
                headers={
                    "location": "https://visitor.passport.weibo.cn/visitor/visitor"
                },
            )

        async with httpx.AsyncClient(transport=httpx.MockTransport(req)) as c:
            with self.assertRaisesRegex(Problem, "访客验证"):
                await resolve(c, EXAMPLES["weibo"])
        self.assertEqual(calls, ["weibo.com"])

    def test_media_filter_and_motion_ordinals(self):
        post = normalize(
            "twitter",
            [
                VideoRef(url=VID),
                ImageRef(url=PIC),
                AniRef(url=VID, ext="mp4"),
                LivePhotoRef(url=PIC, video_url=VID),
                MusicRef(url=VID),
            ],
        )
        self.assertEqual(post.video_positions, {1, 3})
        self.assertEqual(post.live, {2: [VID]})
        self.assertEqual(len(post.urls), 4)
        self.assertFalse(post.video)
        for key, site in SITES.items():
            if site.enabled:
                with self.subTest(key=key):
                    image = "https://new.edge.example.org/image"
                    self.assertEqual(
                        normalize(key, ImageRef(url=image)).urls, [[image]]
                    )
        with self.assertRaises(Problem):
            normalize("twitter", ImageRef(url="https://10.0.0.1/image"))
        with self.assertRaises(Problem):
            normalize("twitter", MusicRef(url=VID))
        self.assertEqual(
            normalize(
                "twitter", ImageRef(url="http://localhost/img", backup_urls=[PIC])
            ).urls,
            [[PIC]],
        )

    async def test_bad_clip_keeps_photos_but_failed_album_does_not_skip_images(self):
        def req(r):
            return (
                httpx.Response(200, content=jpeg())
                if str(r.url) == PIC
                else httpx.Response(403)
            )

        with tempfile.TemporaryDirectory() as folder:
            async with httpx.AsyncClient(transport=httpx.MockTransport(req)) as c:
                post = normalize("twitter", [VideoRef(url=VID), ImageRef(url=PIC)])
                files = await download(c, post, Path(folder))
                self.assertEqual(post.missing_clips, [1])
                self.assertEqual([f.read_bytes() for f in files], [jpeg()])
                post = normalize(
                    "twitter", [ImageRef(url=PIC), ImageRef(url=PIC + "/bad")]
                )
                with self.assertRaises(Problem):
                    await download(c, post, Path(folder))

    async def test_mixed_videos_preserve_order_no_overwrite(self):
        async def split(path):
            return [path]

        def serve(req):
            if req.url.host == "video.twimg.com":
                return httpx.Response(
                    200,
                    headers={"content-type": "video/mp4"},
                    content=str(req.url).encode(),
                )
            return httpx.Response(200, content=jpeg())

        with tempfile.TemporaryDirectory() as folder:
            async with httpx.AsyncClient(transport=httpx.MockTransport(serve)) as c:
                post = normalize(
                    "twitter",
                    [VideoRef(url=VID), ImageRef(url=PIC), VideoRef(url=VID + "/2")],
                )
                with (
                    patch("media.split", split),
                    patch(
                        "media.probe",
                        AsyncMock(return_value=(1, [{"codec_type": "video"}])),
                    ),
                ):
                    files = await download(c, post, Path(folder))
                self.assertEqual(
                    [f.read_bytes() for f in files],
                    [VID.encode(), jpeg(), (VID + "/2").encode()],
                )

    async def test_reader_error_redacted(self):
        with patch.object(
            READERS["twitter"],
            "_do_parse",
            AsyncMock(side_effect=RuntimeError("hidden-url-secret")),
        ):
            with self.assertRaises(Problem) as err:
                await resolve(None, X)
            self.assertNotIn("hidden-url-secret", str(err.exception))


class Chat(unittest.IsolatedAsyncioTestCase):
    async def test_real_queue_mixed_batch(self):
        with tempfile.TemporaryDirectory() as folder:
            q = Queue(Path(folder), "synthetic")
            try:
                s = Service(q)

                async def prepare(url, base):
                    if url == KS:
                        raise Problem("快手未提供此作品。")
                    if url == DY_URL:
                        p = base / "x.jpg"
                        p.write_bytes(b"second")
                        return [p], Post("抖音", False, [["mock"]], live={1: ["mock"]})
                    a, b = base / "a.mp4", base / "b.jpg"
                    a.write_bytes(b"clip")
                    b.write_bytes(b"first")
                    return [a, b], normalize(
                        "twitter", [VideoRef(url=VID), ImageRef(url=PIC)]
                    )

                out = Capture()
                with patch("service.prepare", prepare):
                    await s.handle(" ".join([X, KS, DY_URL]), out)
                self.assertEqual(out.calls[0], ("text", "解析中…"))
                self.assertEqual(
                    [k for k, v in out.calls],
                    ["text", "video", "image", "text", "image", "text"],
                )
                self.assertNotIn("分为", str(out.calls))
                self.assertEqual(q.live, {2: ("抖音", ["mock"])})
                out = Capture()
                await s.handle("打包", out)
                with zipfile.ZipFile(io.BytesIO(out.calls[0][1])) as z:
                    self.assertEqual(
                        [z.read(k) for k in z.namelist()], [b"first", b"second"]
                    )
                state = q.current()
                out = Capture()
                await s.handle("平台", out)
                self.assertIn("B站", out.calls[0][1])
                self.assertEqual(q.current(), state)
            finally:
                q.close()
