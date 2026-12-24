"""Bounded downloads, audio-preserving video selection and keyframe splitting."""

import asyncio
import contextlib
import json
import math
import shutil
import zipfile

import httpx
from PIL import Image

from sources import MIB, Problem, fetch, read_limited, resolve

LIMIT = 120 * MIB
MAX_SOURCE = 550 * MIB
MAX_IMAGES = 50


async def command(*args, timeout=150):
    proc = await asyncio.create_subprocess_exec(
        *map(str, args),
        stdin=asyncio.subprocess.DEVNULL,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.DEVNULL,
    )
    try:
        out, _ = await asyncio.wait_for(proc.communicate(), timeout)
        if proc.returncode:
            raise Problem("媒体格式不支持或文件损坏。")
        return out
    finally:
        if proc.returncode is None:
            with contextlib.suppress(ProcessLookupError):
                proc.kill()
            await proc.wait()


def local(path):
    return ["-protocol_whitelist", "file", "-f", "mov", "-i", str(path.resolve())]


async def probe(path):
    out = await command(
        "ffprobe",
        "-v",
        "error",
        "-show_entries",
        "stream=codec_type,codec_name,width,height:format=duration",
        "-of",
        "json",
        *local(path),
    )
    data = json.loads(out)
    if not any(
        s.get("codec_type") == "video" and s.get("width")
        for s in data.get("streams", [])
    ):
        raise Problem("未取得有效视频。")
    duration = float(data.get("format", {}).get("duration", 0))
    if not math.isfinite(duration) or not 0 < duration < 86400:
        raise Problem("视频时长无效。")
    return duration, data["streams"]


async def probe_audio(path):
    out = await command(
        "ffprobe",
        "-v",
        "error",
        "-show_entries",
        "stream=codec_type,codec_name,channels:format=duration",
        "-of",
        "json",
        *local(path),
    )
    data = json.loads(out)
    streams = [s for s in data.get("streams", []) if s.get("codec_type") == "audio"]
    if not streams:
        raise Problem("未取得有效音轨。")
    duration = float(data.get("format", {}).get("duration", 0))
    if not math.isfinite(duration) or not 0 < duration < 86400:
        raise Problem("音轨时长无效。")
    return duration, streams


async def split(path, limit=LIMIT):
    duration, _ = await probe(path)
    size = path.stat().st_size
    if size <= limit:
        return [path]
    count = math.ceil(size / (limit * 0.92))
    for _ in range(4):
        if count > 48:
            break
        await command(
            "ffmpeg",
            "-v",
            "error",
            "-nostdin",
            "-y",
            *local(path),
            "-map",
            "0:v:0",
            "-map",
            "0:a:0?",
            "-c",
            "copy",
            "-f",
            "segment",
            "-segment_time",
            f"{duration / count:.6f}",
            "-reset_timestamps",
            "1",
            "-segment_start_number",
            "1",
            "-segment_format",
            "mp4",
            "-segment_format_options",
            "movflags=+faststart",
            path.parent / "part-%03d.mp4",
        )
        parts = sorted(path.parent.glob("part-*.mp4"))
        if parts and all(0 < p.stat().st_size <= limit for p in parts):
            for p in parts:
                await probe(p)
            path.unlink()
            return parts
        for p in parts:
            p.unlink()
        count *= 2
    raise Problem("无法按关键帧分成足够小的视频，未发送残缺文件。")


def image_file(path):
    with Image.open(path) as im:
        fmt = im.format
        if (
            fmt not in ("JPEG", "PNG", "WEBP", "GIF")
            or im.width * im.height > 40_000_000
        ):
            raise Problem("图片尺寸或格式不受支持。")
        im.verify()
    if fmt in ("JPEG", "PNG"):
        return path.rename(path.with_suffix(".jpg" if fmt == "JPEG" else ".png"))
    target = path.with_suffix(".jpg")
    with Image.open(path) as im:
        im.convert("RGB").save(target, quality=94)
    path.unlink()
    return target


async def check_x_init(path):
    out = await command(
        "ffprobe",
        "-v",
        "error",
        "-show_entries",
        "stream=codec_type,codec_name",
        "-of",
        "json",
        *local(path),
        timeout=10,
    )
    streams = json.loads(out).get("streams", [])
    if (
        len(streams) != 1
        or streams[0].get("codec_type") != "video"
        or streams[0].get("codec_name") != "h264"
    ):
        raise Problem("X 视频不是独立的 H.264 画面流。")


async def check_x_audio_init(path):
    out = await command(
        "ffprobe",
        "-v",
        "error",
        "-show_entries",
        "stream=codec_type,codec_name",
        "-of",
        "json",
        *local(path),
        timeout=10,
    )
    streams = json.loads(out).get("streams", [])
    if (
        len(streams) != 1
        or streams[0].get("codec_type") != "audio"
        or streams[0].get("codec_name") != "aac"
    ):
        raise Problem("X 音轨不是独立的 AAC 音轨。")


async def attach_audio(client, post, path, cap):
    audio = path.parent / "audio.tmp"
    target = path.parent / "muxed.mp4"
    failure = Problem("没有可用的音轨地址。")
    for addr in post.audio_streams[:3]:
        try:
            async with fetch(client, addr, post.platform, media=True) as r:
                mime = r.headers.get("content-type", "").split(";")[0].lower()
                if not mime.startswith(("audio/", "video/")):
                    raise Problem("来源没有返回正确的音轨。")
                with audio.open("wb") as f:
                    await read_limited(r, cap, f)
            await probe_audio(audio)
            await command(
                "ffmpeg",
                "-v",
                "error",
                "-nostdin",
                "-y",
                *local(path),
                *local(audio),
                "-map",
                "0:v:0",
                "-map",
                "1:a:0",
                "-c",
                "copy",
                "-movflags",
                "+faststart",
                target,
            )
            target.replace(path)
            audio.unlink(missing_ok=True)
            return
        except (httpx.HTTPError, Problem, OSError) as e:
            audio.unlink(missing_ok=True)
            target.unlink(missing_ok=True)
            if isinstance(e, Problem):
                failure = e
            elif isinstance(e, httpx.TimeoutException):
                failure = Problem(f"下载{post.label}音轨超时，请稍后重发。")
            elif isinstance(e, httpx.HTTPError):
                failure = Problem(f"{post.label}音轨传输中断，请稍后重发。")
            elif isinstance(e, FileNotFoundError):
                failure = Problem("本机缺少媒体处理工具或文件。")
            else:
                failure = Problem("本机文件读写失败。")
            if failure is not e:
                failure.__cause__ = e
    raise failure


async def download(client, post, folder):
    if post.platform == "twitter":
        from xvideo import assemble, is_playlist
    if not post.urls or len(post.urls) > MAX_IMAGES:
        raise Problem(f"单个作品支持 1–{MAX_IMAGES} 个媒体。")
    files = []
    total = 0
    for i, choices in enumerate(post.urls, 1):
        video = post.video or i in post.video_positions
        target = folder
        if video and len(post.urls) > 1:
            target = folder / f"clip-{i:03d}"
            target.mkdir()
        path = target / ("video.mp4" if video else f"{i:03d}.tmp")
        cap = min(MAX_SOURCE - total, MAX_SOURCE if video else 25 * MIB)
        if cap <= 0:
            raise Problem("整个作品超过本机处理上限。")
        failure = Problem("没有可用的下载地址。")
        for addr in choices[:3]:
            try:
                expected_duration = None
                has_audio = True
                if video and post.platform == "twitter" and is_playlist(addr):
                    expected_duration = await assemble(
                        client,
                        addr,
                        path,
                        cap,
                        check_x_init,
                        check_x_audio_init,
                    )
                else:
                    async with fetch(client, addr, post.platform, media=True) as r:
                        mime = r.headers.get("content-type", "").split(";")[0].lower()
                        if mime.startswith(("text/", "application/json", "audio/")):
                            raise Problem("来源没有返回正确的媒体。")
                        with path.open("wb") as f:
                            await read_limited(r, cap, f)
                if video:
                    if post.video_stream or expected_duration is not None:
                        duration, streams = await probe(path)
                        if (
                            expected_duration is not None
                            and abs(duration - expected_duration) > 0.5
                        ):
                            raise Problem("X 视频时长不完整，未发送。")
                        if post.video_stream and any(
                            s["codec_type"] != "video" for s in streams
                        ):
                            raise Problem("来源未提供独立画面流。")
                        if post.audio_streams:
                            audio_cap = cap - path.stat().st_size
                            if audio_cap <= 0:
                                raise Problem("整个作品超过本机处理上限。")
                            await attach_audio(client, post, path, audio_cap)
                        # Convert fragmented HLS or DASH into a normal, seekable MP4.
                        remux = target / "remux.mp4"
                        await command(
                            "ffmpeg",
                            "-v",
                            "error",
                            "-nostdin",
                            "-y",
                            *local(path),
                            "-map",
                            "0:v:0",
                            "-map",
                            "0:a:0?",
                            "-c",
                            "copy",
                            "-movflags",
                            "+faststart",
                            remux,
                        )
                        remux.replace(path)
                    parts = await split(path)
                    _, streams = await probe(parts[0])
                    has_audio = any(s["codec_type"] == "audio" for s in streams)
                else:
                    parts = [await asyncio.to_thread(image_file, path)]
                part_total = sum(p.stat().st_size for p in parts)
                if total + part_total > MAX_SOURCE:
                    for p in parts:
                        p.unlink(missing_ok=True)
                    raise Problem("整个作品超过本机处理上限。")
                total += part_total
                if video and not has_audio:
                    post.silent_videos.add(i)
                files.extend(parts)
                break
            except (httpx.HTTPError, Problem, OSError) as e:
                path.unlink(missing_ok=True)
                if isinstance(e, Problem):
                    failure = e
                elif isinstance(e, httpx.TimeoutException):
                    failure = Problem(f"下载{post.label}媒体超时，请稍后重发。")
                elif isinstance(e, httpx.HTTPError):
                    failure = Problem(f"{post.label}媒体传输中断，请稍后重发。")
                elif isinstance(e, FileNotFoundError):
                    failure = Problem("本机缺少媒体处理工具或文件。")
                else:
                    failure = Problem("本机文件读写或图片解码失败。")
                if failure is not e:
                    failure.__cause__ = e
        else:
            # An unavailable clip should not discard the photos in a mixed post.
            # Keep albums atomic so photo and Live Photo ordinals stay aligned.
            if video and 0 < len(post.video_positions) < len(post.urls):
                post.missing_clips.append(i)
                shutil.rmtree(target, ignore_errors=True)
                continue
            raise failure
    return files


async def prepare(link, folder):
    if shutil.disk_usage(folder).free < 1300 * MIB:
        raise Problem("本机可用空间不足，请稍后再试。")
    async with asyncio.timeout(480):
        async with httpx.AsyncClient(
            timeout=httpx.Timeout(35, connect=12), trust_env=False
        ) as client:
            post = await resolve(client, link)
            files = await download(client, post, folder)
            return files, post


async def live_video(site, choices, dest):
    """Fetch one motion track on demand. Returns whether the source has sound."""
    if shutil.disk_usage(dest.parent).free < 3 * LIMIT:
        raise Problem("本机空间不足。")
    async with asyncio.timeout(90):
        async with httpx.AsyncClient(timeout=20, trust_env=False) as client:
            for addr in choices[:3]:
                try:
                    async with fetch(client, addr, site, media=True) as r:
                        mime = r.headers.get("content-type", "").split(";")[0].lower()
                        if mime.startswith(("text/", "application/json", "audio/")):
                            raise Problem("来源没有返回正确的媒体。")
                        with dest.open("wb") as f:
                            await read_limited(r, LIMIT, f)
                    _, streams = await probe(dest)
                    if dest.stat().st_size <= LIMIT:
                        return any(s["codec_type"] == "audio" for s in streams)
                except (Problem, httpx.HTTPError, OSError, ValueError):
                    dest.unlink(missing_ok=True)
                    continue
    raise Problem("未能取得可播放的实况画面。")


def make_zip(images, target):
    if sum(p.stat().st_size for p in images) > LIMIT:
        raise Problem("图片合计超过 120 MiB，请用「继续」分批接收。")
    with zipfile.ZipFile(target, "w", compression=zipfile.ZIP_STORED) as z:
        for i, path in enumerate(images, 1):
            z.write(path, f"{i:03d}{path.suffix}")
    if target.stat().st_size > LIMIT:
        raise Problem("压缩包超过 120 MiB，请分批接收。")
