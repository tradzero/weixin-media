"""Public post adapters. No browser profile, default provider credentials or generic downloader."""

import asyncio
import json
import re
import subprocess
from urllib.parse import urlsplit, parse_qs, urlencode
import httpx
from bs4 import BeautifulSoup
from parsehub import ParseHub
from parsehub.utils.helpers import UA
from parsehub.types import ImageRef, VideoRef, LivePhotoRef, AniRef
from parsehub.provider_api.kuaishou import KuaishouParser
from parsehub.provider_api.weixin import WX
from parsehub.provider_api.pipix import Pipix
from parsehub.provider_api.weibo import WeiboContent, MediaType
from parsehub.provider_api.tiktok import TikTokWebCrawler
from parsehub.parsers.parser.tiktok import TikTokApiResult
from parsehub.provider_api.instagram import InstagramAPI

from platforms import SITES, platform
from xvideo import XReader
from public_net import public_addresses
from sources import BiliAPIBlocked, MIB, Post, Problem, fetch, read_limited, safe

# Invoke only the reviewed metadata readers on canonical posts. Never call
# ParseHub.download, generic yt-dlp, or an automatic URL resolver on user input.
READERS = {
    p.__platform__.id: p
    for p in ParseHub().parsers
    if p.__platform__.id
    in {
        "bangumi",
        "jandan",
        "douban",
        "medium",
        "coolapk",
        "threads",
        "toutiao",
        "zuiyou",
    }
}


READERS["twitter"] = XReader


def choices(key, raw):
    urls = []
    for u in raw:
        if not isinstance(u, str):
            continue
        try:
            u = safe("https:" + u if u.startswith("//") else u, media_site=key)
        except Problem:
            continue
        if u not in urls:
            urls.append(u)
    if key == "bilibili":
        # Keep ordinary HTTPS first when both direct and alternate edges exist.
        urls.sort(key=lambda url: urlsplit(url).port is not None)
    return urls[:3]


def normalize(key, refs, *, video_stream=False, audio_streams=None):
    """Mixed posts keep source order, independent of the photo-only ZIP numbering."""
    groups, videos, live = [], set(), {}
    for ref in refs if isinstance(refs, (tuple, list)) else [refs]:
        if not isinstance(ref, (ImageRef, VideoRef, LivePhotoRef, AniRef)):
            continue
        addresses = choices(key, [ref.url, *(ref.backup_urls or [])])
        if not addresses:
            raise Problem(
                f"{SITES[key].name}返回了暂不支持的媒体地址，未发送残缺作品。"
            )
        groups.append(addresses)
        if isinstance(ref, VideoRef) or (
            isinstance(ref, AniRef) and ref.ext in {"mp4", "mov"}
        ):
            videos.add(len(groups))
        elif isinstance(ref, LivePhotoRef) and (clips := choices(key, [ref.video_url])):
            live[len(groups) - len(videos)] = clips
    if not groups:
        raise Problem(f"{SITES[key].name}没有返回可用的公开图片或视频。")
    single_video = len(groups) == 1 and bool(videos)
    return Post(
        key,
        single_video,
        groups,
        live=live,
        video_positions=videos,
        video_stream=video_stream,
        audio_streams=list(audio_streams or ()) if single_video else [],
    )


def canonical(key, url):
    u = urlsplit(url)
    args = parse_qs(u.query)
    query = urlencode(
        {name: args[name][0] for name in SITES[key].query.split() if name in args}
    )
    return u._replace(query=query, fragment="").geturl()


async def page(client, key, url):
    async with fetch(client, url, key) as r:
        return (await read_limited(r, 8 * MIB)).decode("utf-8", "replace")


def bili_video_link(url):
    return platform(url) == "bilibili" and urlsplit(url).path.startswith("/video/")


async def landing(client, key, url):
    u = urlsplit(url)
    if (
        u.hostname in SITES[key].short.split()
        or (key == "toutiao" and u.path.startswith("/is/"))
        or (key == "instagram" and u.path.startswith("/share/"))
    ):
        # A b23 redirect already gives us the video ID. A separate HTML request
        # can be rejected even when the metadata API works.
        stop = bili_video_link if key == "bilibili" else None
        async with fetch(client, url, key, stop_before=stop) as r:
            dest = str(r.next_request.url if r.is_redirect else r.url)
        if platform(dest) != key or urlsplit(dest).hostname in SITES[key].short.split():
            raise Problem("短链接未指向支持的作品，请复制完整作品链接。")
        url = canonical(key, dest)
    return url


BILI_VIDEO_APIS = {"web-interface/view": "作品详情", "player/playurl": "播放信息"}


async def bili_curl(path, args, ident):
    """Read only public video metadata. Never pass a supplied URL to curl."""
    stage = BILI_VIDEO_APIS[path]
    host = "api.bilibili.com"
    cap = 8 * MIB
    try:
        async with asyncio.timeout(12):
            addresses = await public_addresses(host, 443)
        ipv4 = ",".join(str(ip) for ip in addresses if ip.version == 4)
        if not ipv4:
            raise Problem(f"B站{stage}请求被拒绝（HTTP 412），无可用公网 IPv4。")
        # Disable curlrc, proxy environment, URL globbing and redirects. Keep the
        # API hostname for certificate verification, pin TCP to the checked IPs.
        result = await asyncio.to_thread(
            subprocess.run,
            [
                "curl",
                "-q",
                "-4",
                "-sS",
                "--globoff",
                "--noproxy",
                "*",
                "--max-time",
                "12",
                "--max-filesize",
                str(cap),
                "--resolve",
                f"{host}:443:{ipv4}",
                "-A",
                UA,
                "-e",
                f"https://www.bilibili.com/video/{ident}/",
                "-H",
                "Accept: application/json, text/plain, */*",
                "-H",
                "Origin: https://www.bilibili.com",
                "--write-out",
                "\n%{response_code}",
                f"https://{host}/x/{path}?{urlencode(args)}",
            ],
            env={},
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            timeout=14,
        )
    except FileNotFoundError as exc:
        raise Problem(f"B站{stage}请求被拒绝（HTTP 412），本机缺少 curl。") from exc
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise Problem(f"B站{stage}备用请求失败，请稍后重试。") from exc
    body, _, status = result.stdout.rpartition(b"\n")
    if result.returncode or len(body) > cap or not re.fullmatch(rb"[1-5]\d\d", status):
        raise Problem(f"B站{stage}备用请求失败，请稍后重试。")
    if status != b"200":
        raise Problem(f"B站{stage}请求失败（HTTP {int(status)}），请稍后重试。")
    return body


async def bilibili(client, url):
    u = urlsplit(url)
    ident = u.path.rstrip("/").split("/")[-1]
    use_curl = False

    async def api(path, **args):
        nonlocal use_curl
        if not use_curl:
            try:
                raw = await page(
                    client,
                    "bilibili",
                    "https://api.bilibili.com/x/" + path + "?" + urlencode(args),
                )
            except BiliAPIBlocked:
                if path not in BILI_VIDEO_APIS:
                    raise
                use_curl = True
        if use_curl:
            raw = await bili_curl(path, args, ident)
        result = json.loads(raw)
        if result.get("code") != 0 or not result.get("data"):
            raise Problem("B站未返回公开作品数据，可能需要登录或作品已失效。")
        return result["data"]

    if not u.path.startswith("/video/"):
        data = await api(
            "polymer/web-dynamic/v1/detail", id=ident, features="itemOpusStyle"
        )
        major = data["item"]["modules"]["module_dynamic"]["major"]
        photos = (
            (major.get("opus") or {}).get("pics")
            or (major.get("draw") or {}).get("items")
            or []
        )
        return normalize(
            "bilibili", [ImageRef(url=p.get("url") or p.get("src")) for p in photos]
        )
    video = await api(
        "web-interface/view",
        **({"bvid": ident} if ident.startswith("BV") else {"aid": ident[2:]}),
    )
    p = parse_qs(u.query).get("p", ["1"])[0]
    part = next((v for v in video["pages"] if str(v["page"]) == p), None)
    if not part:
        raise Problem("B站分P不存在，请检查链接中的 p 参数。")
    streams = await api(
        "player/playurl", bvid=video["bvid"], cid=part["cid"], fnval=16, qn=64
    )
    videos = [
        v
        for v in (streams.get("dash") or {}).get("video", [])
        if v.get("codecs", "").startswith("avc1")
        and not v.get("drm_tech_type")
        and not v.get("drm")
        and v.get("baseUrl")
    ]
    if not videos:
        raise Problem("B站没有提供公开的独立 H.264 画面流。")
    v = max(videos, key=lambda v: v.get("height", 0))
    audios = [
        a
        for a in (streams.get("dash") or {}).get("audio", [])
        if a.get("codecs", "").startswith("mp4a")
        and not a.get("drm_tech_type")
        and not a.get("drm")
        and a.get("baseUrl")
    ]
    audio_streams = []
    if audios:
        a = max(audios, key=lambda a: a.get("bandwidth", 0))
        audio_streams = choices("bilibili", [a["baseUrl"], *(a.get("backupUrl") or [])])
    return normalize(
        "bilibili",
        VideoRef(url=v["baseUrl"], backup_urls=v.get("backupUrl") or []),
        video_stream=True,
        audio_streams=audio_streams,
    )


async def youtube(client, url):
    u = urlsplit(url)
    ident = (
        parse_qs(u.query)["v"][0]
        if u.path.rstrip("/") == "/watch"
        else u.path.rstrip("/").split("/")[-1]
    )
    html = await page(client, "youtube", "https://www.youtube.com/watch?v=" + ident)
    match = re.search(r"\bytInitialPlayerResponse\s*=\s*(?=\{)", html)
    data = json.JSONDecoder().raw_decode(html[match.end() :])[0] if match else {}
    if (data.get("playabilityStatus") or {}).get("status") == "OK" and (
        data.get("videoDetails") or {}
    ).get("videoId") == ident:
        formats = (data.get("streamingData") or {}).get("adaptiveFormats") or []
        videos = [
            f
            for f in formats
            if f.get("mimeType", "").startswith('video/mp4; codecs="avc1')
            and f.get("url")
            and not any(
                k in f
                for k in (
                    "audioQuality",
                    "audioChannels",
                    "drmFamilies",
                    "signatureCipher",
                    "cipher",
                )
            )
        ]
        if videos:
            v = max(videos, key=lambda f: f.get("height", 0))
            return normalize("youtube", VideoRef(url=v["url"]), video_stream=True)
    raise Problem("YouTube 未提供可直接访问的独立画面流，暂不支持此链接。")


def from_page(key, url, html):
    if key == "kuaishou":
        p = KuaishouParser(url)
        p.html_content = html
        p.page_type, p.structured_data = p._identify_and_parse_data()
        p.client = (
            p.structured_data.get("defaultClient", {})
            if p.page_type == "VIDEO"
            else p.structured_data
        )
        if images := p.get_image_list():
            return [ImageRef(url=img.url) for img in images]
        if v := p.get_real_video_url():
            return VideoRef(url=v.url)
    if key == "weixin":
        article = WX._parse_data(html)
        return [ImageRef(url=u) for u in dict.fromkeys(article.imgs or article.photos)]
    if key == "pipix":
        post = Pipix._parse_data(html)
        return (
            VideoRef(url=post.video_url)
            if post.video_url
            else [ImageRef(url=u) for u in post.img_url or []]
        )
    if key == "tiktok":
        # Only use embedded public page data. Stop at verification or login.
        scope = TikTokWebCrawler._search_universal_data(html)
        post = TikTokApiResult.parse(TikTokWebCrawler._extract_web_item(scope))
        return post.image_list or post.video
    if key == "tieba":
        root = BeautifulSoup(html, "lxml").select_one(
            ".j_d_post_content, .d_post_content"
        )
        if root:
            return [
                ImageRef(url=img.get("data-original") or img.get("src"))
                for img in root.select("img.BDE_Image")
            ]
    return []


def weibo_media(data):
    item = WeiboContent.parse(data).data
    item = item.retweeted_status or item
    media = (item.mix_media_info and item.mix_media_info.items) or item.pic_infos or []
    if not media and item.page_info and item.page_info.media_url:
        return [VideoRef(url=item.page_info.media_url)]
    refs = []
    for ref in media:
        if ref.type == MediaType.LIVE_PHOTO:
            refs.append(
                LivePhotoRef(
                    url=ref.largest.url if ref.largest else ref.thumb_url,
                    video_url=ref.media_url,
                )
            )
        elif ref.type in (MediaType.VIDEO, MediaType.GIF):
            refs.append(VideoRef(url=ref.media_url))
        else:
            refs.append(ImageRef(url=ref.media_url))
    return refs


async def resolve_extra(client, key, url):
    url = await landing(client, key, canonical(key, url))
    if key == "bilibili":
        return await bilibili(client, url)
    if key == "youtube":
        return await youtube(client, url)
    if key in {"kuaishou", "weixin", "pipix", "tiktok", "tieba"}:
        html = await page(client, key, url)
        refs = await asyncio.to_thread(from_page, key, url, html)
    elif key == "weibo":
        ident = urlsplit(url).path.split("/")[2]
        data = await page(
            client,
            key,
            "https://weibo.com/ajax/statuses/show?id=" + ident + "&isGetLongText=true",
        )
        refs = weibo_media(json.loads(data))
    elif key == "instagram":
        path = urlsplit(url).path.rstrip("/")
        if path.startswith("/share/"):
            raise Problem("请从 Instagram 复制原帖地址。")
        post = await InstagramAPI(timeout=18).get_post(path.split("/")[-1])
        refs = [
            VideoRef(url=x.video_url) if x.is_video else ImageRef(url=x.display_url)
            for x in post.media
        ]
    elif key in READERS:
        if key == "threads":
            url = "https://www.threads.com" + urlsplit(url).path
        parsed = await READERS[key]()._do_parse(url)
        refs = parsed.media
        if key == "jandan":
            refs = [
                x
                for x in refs or []
                if not urlsplit(x.url).path.startswith("/static/load")
            ]
    else:
        raise Problem("未启用此平台。")
    return normalize(key, refs)


async def public_post(client, key, url):
    name = SITES[key].name
    if not SITES[key].enabled:
        raise Problem(f"{name}的解析器要求登录，目前未启用。")
    try:
        async with asyncio.timeout(45):
            return await resolve_extra(client, key, url)
    except Problem:
        raise
    except (TimeoutError, httpx.TimeoutException) as e:
        raise Problem(f"{name}访问超时，请稍后重发。") from e
    except Exception as e:
        # Never copy the provider's exception string (may contain signed URLs).
        raise Problem(
            f"{name}未返回可解析的公开内容，可能需要登录或链接已失效。"
        ) from e
