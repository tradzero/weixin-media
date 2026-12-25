"""Offline coverage for Douyin playback selection and media redirects."""

import tempfile
import unittest
from pathlib import Path

import httpx

from media import command, download
from routes import extract
from sources import DY, XHS, Problem, douyin_item, fetch

QUERY = "?video_id=mock&ratio=720p&sign=playwm%2Fdata%2B1"
ORIGINAL = "https://aweme.snssdk.com/aweme/v1/playwm/" + QUERY
PREFERRED = "https://aweme.snssdk.com/aweme/v1/play/" + QUERY
EDGE = "https://v3-cold1.douyinvod.com/clip"
VOD = "https://edge.free-lbv3.idouyinvod.com/clip?sign=mock%2Fdata"


def video(*urls):
    return douyin_item({"video": {"play_addr": {"url_list": list(urls)}}})


class DouyinPlayback(unittest.IsolatedAsyncioTestCase):
    def test_priority_deduplication_and_original_fallback(self):
        self.assertEqual(video(ORIGINAL).urls, [[PREFERRED, ORIGINAL]])
        self.assertEqual(
            video(PREFERRED, ORIGINAL, ORIGINAL).urls, [[PREFERRED, ORIGINAL]]
        )
        post = video(ORIGINAL, ORIGINAL + "2", ORIGINAL + "3")
        self.assertEqual(post.urls[0][:3], [PREFERRED, PREFERRED + "2", ORIGINAL])

    def test_only_rewrite_the_playback_path_of_regular_videos(self):
        for url in (
            PREFERRED,
            "https://v3.douyinvod.com/aweme/v1/playwm/",
            "https://aweme.snssdk.com/aweme/v1/playwm/other",
            "https://aweme.snssdk.com/other?next=/aweme/v1/playwm/",
        ):
            self.assertEqual(video(url).urls, [[url]])
        item = {"video": {"play_addr": {"url_list": [ORIGINAL]}}}
        album = douyin_item({"images": [{"url_list": ["still"], **item}]})
        self.assertEqual(album.live, {1: [ORIGINAL]})
        item["music"] = {"play_url": {"url_list": [PREFERRED]}}
        self.assertEqual(douyin_item(item).urls, [[ORIGINAL]])

    async def test_vod_subdomains_are_only_media_destinations(self):
        calls = []

        def handler(req):
            self.assertNotIn("cookie", req.headers)
            calls.append(str(req.url))
            return httpx.Response(200)

        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            for site, url in (
                (DY, VOD),
                (DY, "https://edge.idouyinvod.com/clip"),
                (DY, "https://idouyinvod.com/clip"),
                (XHS, VOD),
                (XHS, "https://new.cdn.example.org/clip"),
            ):
                async with fetch(client, url, site, media=True, method="HEAD"):
                    pass
            for site, media, url in (
                (DY, False, VOD),
                (XHS, False, VOD),
                (DY, True, "https://localhost/clip"),
                (DY, True, "https://a..idouyinvod.com/clip"),
                (DY, True, "https://user@edge.idouyinvod.com/clip"),
                (DY, True, "https://edge.idouyinvod.com:8443/clip"),
            ):
                with self.subTest(url=url, site=site, media=media):
                    with self.assertRaises(Problem):
                        async with fetch(client, url, site, media=media):
                            self.fail()
            self.assertEqual(len(calls), 5)
        self.assertEqual(extract(VOD), [])

    async def test_download_uses_preferred_stream_or_falls_back_after_failure(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            fixture = root / "fixture.mp4"
            await command(
                "ffmpeg",
                "-v",
                "error",
                "-nostdin",
                "-f",
                "lavfi",
                "-i",
                "color=s=64x64:d=0.2",
                "-c:v",
                "libx264",
                fixture,
            )
            data = fixture.read_bytes()
            for result in ("ok", "denied", "bad_video", "unsafe_redirect"):
                calls = []

                def handler(req):
                    self.assertNotIn("cookie", req.headers)
                    url = str(req.url)
                    calls.append(url)
                    if url == PREFERRED:
                        return httpx.Response(302, headers={"location": EDGE})
                    if url == EDGE:
                        return httpx.Response(302, headers={"location": VOD})
                    if url == VOD:
                        if result == "denied":
                            return httpx.Response(403)
                        if result == "bad_video":
                            return httpx.Response(200, content=b"invalid mp4")
                        if result == "unsafe_redirect":
                            return httpx.Response(
                                302, headers={"location": "https://127.0.0.1/private"}
                            )
                    else:
                        self.assertEqual(url, ORIGINAL)
                    return httpx.Response(
                        200, content=data, headers={"content-type": "video/mp4"}
                    )

                with self.subTest(result=result):
                    async with httpx.AsyncClient(
                        transport=httpx.MockTransport(handler),
                        cookies={"session": "mock"},
                    ) as client:
                        files = await download(client, video(ORIGINAL), root)
                    self.assertEqual(
                        calls,
                        [PREFERRED, EDGE, VOD] + ([] if result == "ok" else [ORIGINAL]),
                    )
                    self.assertEqual(files[0].read_bytes(), data)
