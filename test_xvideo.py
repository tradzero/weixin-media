"""Reproduce X video selection and assembly offline with a silent H.264 fixture."""

import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch
import httpx
from parsehub.types import VideoRef
from aggregate import normalize
from media import command, download, probe, local, check_x_init
from sources import Problem, resolve
from xvideo import XVariants, select_audio, select_variant, segments, assemble

MASTER = "https://video.twimg.com/demo/main.m3u8"
MP4 = "https://video.twimg.com/demo/clip.mp4"
INDEX = """#EXTM3U
#EXT-X-MEDIA:TYPE=AUDIO,GROUP-ID="music",URI="mp4a/sound.m3u8"
#EXT-X-STREAM-INF:RESOLUTION=640x360,CODECS="avc1.42",BANDWIDTH=100000
low.m3u8
#EXT-X-STREAM-INF:RESOLUTION=1280x720,CODECS="mp4a.40.2,avc1.64001F",AUDIO="music"
high.m3u8
"""
CHILD = """#EXTM3U
#EXT-X-MAP:URI="init.mp4"
#EXTINF:1.000,
one.m4s
#EXTINF:1.000,
two.m4s
#EXT-X-ENDLIST
"""
PLAIN = """#EXTM3U
#EXT-X-STREAM-INF:RESOLUTION=640x360,CODECS="avc1.42",BANDWIDTH=100000
high.m3u8
"""
AUDIO = """#EXTM3U
#EXT-X-MEDIA:TYPE=AUDIO,GROUP-ID="music",URI="mp4a/audio.m3u8"
#EXT-X-STREAM-INF:RESOLUTION=1280x720,CODECS="mp4a.40.2,avc1.64001F",AUDIO="music"
high.m3u8
"""


class XVideo(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.base = Path(self.tmp.name)

    async def test_provider_preserves_order_and_mp4(self):
        async def fake(api, url):
            photo = {"type": "photo", "media_url_https": "https://pbs.twimg.com/a"}

            def clip(n):
                return {
                    "type": "video",
                    "video_info": {
                        "variants": [
                            {"url": MASTER + f"?k={n}"},
                            {"url": MP4 + f"?k={n}"},
                        ]
                    },
                    "media_url_https": "https://pbs.twimg.com/b",
                }

            data = {
                "rest_id": "1",
                "legacy": {"entities": {"media": [clip(1), photo, clip(2)]}},
            }
            return api.parse({"data": {"tweetResult": {"result": {"tweet": data}}}})

        with patch.object(XVariants, "fetch_tweet", fake):
            post = await resolve(None, "https://x.com/example/status/1234")
        self.assertEqual(post.video_positions, {1, 3})
        self.assertEqual(post.urls[0], [MASTER + "?k=1", MP4 + "?k=1"])
        self.assertEqual(post.urls[1], ["https://pbs.twimg.com/a?name=orig"])
        self.assertEqual(post.urls[2], [MASTER + "?k=2", MP4 + "?k=2"])

    def test_cross_cdn_playlists_keep_format_and_address_checks(self):
        self.assertTrue(
            select_variant(INDEX.splitlines(), MASTER).endswith("/high.m3u8")
        )
        self.assertTrue(
            select_variant(
                INDEX.replace(',URI="mp4a/sound.m3u8"', "").splitlines(), MASTER
            ).endswith("/low.m3u8")
        )
        self.assertTrue(
            select_audio(INDEX.splitlines(), MASTER).endswith("/mp4a/sound.m3u8")
        )
        self.assertIsNone(
            select_audio(
                INDEX.replace(',URI="mp4a/sound.m3u8"', "").splitlines(), MASTER
            )
        )
        edge = "https://other.edge.example.org/v.m3u8"
        self.assertEqual(
            select_variant(INDEX.replace("high.m3u8", edge).splitlines(), MASTER), edge
        )
        part = "https://stream.example.net/part.m4s"
        self.assertEqual(
            segments(CHILD.replace("two.m4s", part).splitlines(), MASTER)[1][-1], part
        )
        for uri in (
            "https://192.168.0.1/v.m3u8",
            "https://video.twimg.com@127.0.0.1/v.m3u8",
            "mp4a/sound.m3u8",
        ):
            with self.assertRaises(Problem):
                select_variant(INDEX.replace("high.m3u8", uri).splitlines(), MASTER)
        for bad in (
            "#EXT-X-GAP",
            "https://127.0.0.1/a.m4s",
            "clip.ts",
            "mp4a/piece.m4s",
            "",
        ):
            with self.assertRaises(Problem):
                segments(CHILD.replace("two.m4s", bad).splitlines(), MASTER)
        with self.assertRaises(Problem):
            segments(CHILD.splitlines()[:-1], MASTER)

    async def test_protected_or_mixed_init_stops_before_segments(self):
        for invalid in (
            b"moov-soun",
            b"moov-pssh",
            b"moov-encv",
            b"moov-enca",
            b"moov-mdat",
        ):

            def serve(req):
                return httpx.Response(
                    200,
                    content={
                        MASTER: PLAIN.encode(),
                        MASTER.replace("main", "high"): CHILD.encode(),
                        "https://video.twimg.com/demo/init.mp4": invalid,
                    }[str(req.url)],
                )

            async with httpx.AsyncClient(transport=httpx.MockTransport(serve)) as c:
                with self.assertRaisesRegex(Problem, "索引"):
                    await assemble(
                        c, MASTER, self.base / "clip.mp4", 10000, check_x_init
                    )

        def reject(req):
            self.assertEqual(str(req.url), MASTER)
            return httpx.Response(
                200, text=PLAIN + "#EXT-X-SESSION-KEY:METHOD=SAMPLE-AES\n"
            )

        async with httpx.AsyncClient(transport=httpx.MockTransport(reject)) as c:
            with self.assertRaisesRegex(Problem, "受保护"):
                await assemble(c, MASTER, self.base / "clip.mp4", 10000, check_x_init)

    async def test_missing_fragment_cannot_emit_partial(self):
        def serve(req):
            data = {
                "main.m3u8": PLAIN.encode(),
                "high.m3u8": CHILD.encode(),
                "init.mp4": b"moov",
                "one.m4s": b"moof mdat",
            }.get(Path(req.url.path).name)
            return httpx.Response(200, content=data) if data else httpx.Response(404)

        async with httpx.AsyncClient(transport=httpx.MockTransport(serve)) as c:
            with (
                patch("media.check_x_init", AsyncMock()),
                self.assertRaisesRegex(Problem, "404"),
            ):
                await download(c, normalize("twitter", VideoRef(url=MASTER)), self.base)
        self.assertFalse((self.base / "video.mp4").exists())

    async def test_mp4_fallback_downloads_full_file(self):
        def serve(req):
            if str(req.url) == MASTER:
                return httpx.Response(404)
            self.assertEqual(str(req.url), MP4)
            return httpx.Response(
                200, headers={"content-type": "video/mp4"}, content=b"mp4-data"
            )

        async def parts(path):
            return [path]

        post = normalize("twitter", VideoRef(url=MASTER, backup_urls=[MP4]))
        async with httpx.AsyncClient(transport=httpx.MockTransport(serve)) as c:
            with (
                patch("media.split", parts),
                patch(
                    "media.probe",
                    AsyncMock(return_value=(1, [{"codec_type": "video"}])),
                ),
            ):
                got = await download(c, post, self.base)
        self.assertEqual(got[0].read_bytes(), b"mp4-data")

    async def test_fragmented_video_with_audio_and_real_ffmpeg(self):
        fixture = self.base / "data"
        fixture.mkdir()
        audio_dir = fixture / "mp4a"
        audio_dir.mkdir()
        await command(
            "ffmpeg",
            "-v",
            "error",
            "-nostdin",
            "-f",
            "lavfi",
            "-i",
            "testsrc2=s=128x96:r=15:d=3",
            "-an",
            "-g",
            "15",
            "-c:v",
            "libx264",
            "-f",
            "hls",
            "-hls_time",
            "1",
            "-hls_segment_type",
            "fmp4",
            "-hls_playlist_type",
            "vod",
            "-hls_fmp4_init_filename",
            "video_init.mp4",
            "-hls_segment_filename",
            fixture / "high%d.m4s",
            fixture / "high.m3u8",
        )
        await command(
            "ffmpeg",
            "-v",
            "error",
            "-nostdin",
            "-f",
            "lavfi",
            "-i",
            "sine=frequency=440:duration=3",
            "-vn",
            "-c:a",
            "aac",
            "-f",
            "hls",
            "-hls_time",
            "1",
            "-hls_segment_type",
            "fmp4",
            "-hls_playlist_type",
            "vod",
            "-hls_fmp4_init_filename",
            "audio_init.mp4",
            "-hls_segment_filename",
            audio_dir / "audio%d.m4s",
            audio_dir / "audio.m3u8",
        )
        requested = []

        def serve(req):
            self.assertEqual(req.url.host, "video.twimg.com")
            self.assertNotIn("range", req.headers)
            rel = req.url.path.split("/demo/", 1)[1]
            requested.append(rel)
            content = (
                AUDIO.encode() if rel == "main.m3u8" else (fixture / rel).read_bytes()
            )
            return httpx.Response(
                200, headers={"content-type": "video/mp4"}, content=content
            )

        async with httpx.AsyncClient(transport=httpx.MockTransport(serve)) as c:
            files = await download(
                c, normalize("twitter", VideoRef(url=MASTER)), self.base
            )
        self.assertEqual(
            requested[:8],
            [
                "main.m3u8",
                "high.m3u8",
                "mp4a/audio.m3u8",
                "video_init.mp4",
                "high0.m4s",
                "high1.m4s",
                "high2.m4s",
                "mp4a/audio_init.mp4",
            ],
        )
        self.assertGreaterEqual(len(requested), 11)
        self.assertTrue(
            all(
                name.startswith("mp4a/audio") and name.endswith(".m4s")
                for name in requested[8:]
            )
        )
        duration, streams = await probe(files[0])
        self.assertAlmostEqual(duration, 3, delta=0.2)
        self.assertEqual([s["codec_type"] for s in streams], ["video", "audio"])
        await command(
            "ffmpeg", "-v", "error", "-xerror", *local(files[0]), "-f", "null", "-"
        )
