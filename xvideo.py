"""X public VOD only. Select video and matching audio renditions separately."""

import asyncio
import re
from urllib.parse import urljoin, urlsplit

from parsehub.parsers.parser.twitter import TwitterParser
from parsehub.provider_api.twitter import Twitter
from parsehub.types import VideoRef

from sources import MIB, Problem, fetch, read_limited, safe


class XVariants(Twitter):
    """Collect the HLS playlist for each MP4 variant ParseHub selects."""

    def parse(self, result):
        tweet = super().parse(result)
        self.playlists = {}
        item = result["data"]["tweetResult"]["result"]
        legacy = (item.get("tweet") or item).get("legacy") or {}
        for entry in (legacy.get("entities") or {}).get("media") or []:
            variants = (entry.get("video_info") or {}).get("variants") or []
            if entry.get("type") != "video" or not variants:
                continue
            for variant in variants:
                address = variant.get("url") or ""
                if is_playlist(address):
                    self.playlists[variants[-1].get("url")] = address
                    break
        return tweet


class XReader(TwitterParser, register=False):
    async def _do_parse(self, raw_url):
        provider = XVariants()
        result = await self.media_parse(await provider.fetch_tweet(raw_url))
        for ref in result.media or []:
            if isinstance(ref, VideoRef) and (
                master := provider.playlists.get(ref.url)
            ):
                if master != ref.url:
                    # Keep the v1.2.1 HLS path; the progressive MP4 is fallback.
                    if ref.url and ref.url not in ref.backup_urls:
                        ref.backup_urls.insert(0, ref.url)
                    ref.url = master
        return result


def is_playlist(url):
    return urlsplit(url).path.endswith(".m3u8")


def checked(base, path, suffix, *, audio=False):
    addr = safe(urljoin(base, path), ("video.twimg.com",))
    u = urlsplit(addr)
    if (
        u.hostname != "video.twimg.com"
        or not u.path.endswith(suffix)
        or ("/mp4a/" in u.path) != audio
    ):
        raise Problem("X 媒体分片地址不受支持。")
    return addr


def attrs(line):
    return {
        k: v.strip('"')
        for k, v in re.findall(
            r'(?:^|,)([A-Z0-9-]+)=("[^"]*"|[^,]+)', line.partition(":")[2]
        )
    }


def variants(lines):
    groups = {}
    for line in lines:
        if line.startswith("#EXT-X-MEDIA:"):
            a = attrs(line)
            if a.get("TYPE") == "AUDIO" and a.get("GROUP-ID"):
                groups.setdefault(a["GROUP-ID"], []).append(a.get("URI") or "")
    options = []
    for line, uri in zip(lines, lines[1:]):
        if not line.startswith("#EXT-X-STREAM-INF:") or uri.startswith("#"):
            continue
        a = attrs(line)
        codecs = a.get("CODECS", "").lower().split(",")
        dims = re.fullmatch(r"(\d{1,5})x(\d{1,5})", a.get("RESOLUTION", ""))
        if not dims or not any(c.startswith("avc1.") for c in codecs):
            continue
        audio = None
        if "AUDIO" in a or len(codecs) > 1:
            group = groups.get(a.get("AUDIO"))
            if not group or not all(group):
                continue
            audio = group[0]
        options.append((int(dims[1]) * int(dims[2]), uri, audio))
    if not options:
        raise Problem("X 未提供独立的 H.264 画面流。")
    return options


def selected(lines):
    return max(variants(lines), key=lambda option: option[0])


def select_variant(lines, base):
    return checked(base, selected(lines)[1], ".m3u8")


def select_audio(lines, base):
    audio = selected(lines)[2]
    return checked(base, audio, ".m3u8", audio=True) if audio else None


def segments(lines, base, *, audio=False):
    if lines[-1] != "#EXT-X-ENDLIST" or any(
        line.startswith(
            ("#EXT-X-DISCONTINUITY", "#EXT-X-GAP", "#EXT-X-BYTERANGE", "#EXT-X-PART")
        )
        for line in lines
    ):
        raise Problem("暂不支持此 X 媒体的分片格式或直播。")
    maps = [attrs(line) for line in lines if line.startswith("#EXT-X-MAP:")]
    if len(maps) != 1 or set(maps[0]) != {"URI"}:
        raise Problem("X 媒体缺少独立索引。")
    init = checked(base, maps[0]["URI"], ".mp4", audio=audio)
    chunks = []
    duration = 0
    for prev, line in zip(lines, lines[1:]):
        if line.startswith("#"):
            continue
        if not prev.startswith("#EXTINF:") or len(chunks) >= 1200:
            raise Problem("X 媒体分片数量或顺序异常。")
        value = prev.partition(":")[2].split(",")[0]
        if (
            not re.fullmatch(r"[0-9]{1,3}(?:\.[0-9]+)?", value)
            or not 0 < float(value) <= 60
        ):
            raise Problem("X 媒体分片时长异常。")
        duration += float(value)
        chunks.append(checked(base, line, ".m4s", audio=audio))
    if not chunks or len(chunks) != sum(line.startswith("#EXTINF:") for line in lines):
        raise Problem("X 媒体分片清单不完整。")
    return init, chunks, duration


async def playlist(client, url, *, audio=False):
    async with fetch(
        client, checked(url, url, ".m3u8", audio=audio), "twitter", media=True
    ) as r:
        base = checked(str(r.url), str(r.url), ".m3u8", audio=audio)
        raw = await read_limited(r, MIB)
    try:
        lines = [
            line.strip()
            for line in raw.decode("utf-8-sig").splitlines()
            if line.strip()
        ]
    except UnicodeError:
        raise Problem("X 媒体清单无效。") from None
    if (
        not lines
        or lines[0] != "#EXTM3U"
        or any(
            line.startswith(("#EXT-X-KEY:", "#EXT-X-SESSION-KEY:")) for line in lines
        )
    ):
        raise Problem("X 媒体清单无效或内容受保护。")
    return lines, base


async def assemble(client, master, path, cap, check_init, check_audio=None):
    """Validate each init before requesting its media. Only local files reach FFmpeg."""
    lines, base = await playlist(client, master)
    option = selected(lines)
    init, chunks, duration = segments(
        *await playlist(client, checked(base, option[1], ".m3u8"))
    )
    audio = None
    if option[2]:
        audio = segments(
            *await playlist(
                client, checked(base, option[2], ".m3u8", audio=True), audio=True
            ),
            audio=True,
        )

    async def load(url, limit, *, audio=False):
        if limit <= 0:
            raise Problem("X 媒体超过本机处理上限。")
        async with fetch(client, url, "twitter", media=True) as r:
            mime = r.headers.get("content-type", "").lower()
            if (
                urlsplit(str(r.url)).hostname != "video.twimg.com"
                or mime.startswith("text/")
                or (not audio and mime.startswith("audio/"))
            ):
                raise Problem("X 未返回有效的媒体分片。")
            return await read_limited(r, limit)

    async def track(init_url, chunk_list, out, remaining, checker, *, audio):
        data = await load(init_url, min(remaining, 2 * MIB), audio=audio)
        if b"moov" not in data or any(
            k in data for k in (b"pssh", b"encv", b"enca", b"mdat")
        ):
            raise Problem("X 媒体索引无效或内容受保护。")
        if audio:
            if b"soun" not in data or b"vide" in data:
                raise Problem("X 未提供有效的音频索引。")
        elif b"soun" in data:
            raise Problem("X 未提供无声的公开画面索引。")
        out.write_bytes(data)
        if audio:
            if check_audio is not None:
                await check_audio(out)
        else:
            await checker(out)
        left = remaining - len(data)
        with out.open("ab") as f:
            for i in range(0, len(chunk_list), 3):
                batch = await asyncio.gather(
                    *(
                        load(u, min(left, 16 * MIB), audio=audio)
                        for u in chunk_list[i : i + 3]
                    ),
                    return_exceptions=True,
                )
                for chunk in batch:
                    if isinstance(chunk, BaseException):
                        raise chunk
                    if (
                        len(chunk) > left
                        or b"moof" not in chunk
                        or b"mdat" not in chunk
                    ):
                        raise Problem("X 媒体分片无效或超过本机处理上限。")
                    f.write(chunk)
                    left -= len(chunk)
        return left

    video_path = path.with_name(path.name + ".video")
    audio_path = path.with_name(path.name + ".audio")
    try:
        left = await track(init, chunks, video_path, cap, check_init, audio=False)
        if audio is not None:
            await track(audio[0], audio[1], audio_path, left, None, audio=True)
            from media import command, local

            await command(
                "ffmpeg",
                "-v",
                "error",
                "-nostdin",
                "-y",
                *local(video_path),
                *local(audio_path),
                "-map",
                "0:v:0",
                "-map",
                "1:a:0",
                "-c",
                "copy",
                "-movflags",
                "+faststart",
                path,
            )
        else:
            video_path.replace(path)
    finally:
        video_path.unlink(missing_ok=True)
        audio_path.unlink(missing_ok=True)
    return duration
