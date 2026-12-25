"""Public share pages only. ParseHub is pinned because the HTML extractor is internal."""

import asyncio
import json
import os
import re
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import parse_qs, urlencode, urljoin, urlsplit

import httpx
from parsehub.provider_api.xhs import MOBILE_HEADERS, XHSAPI, XHSMediaType, XHSPostType

from parsehub.utils.helpers import UA
from routes import HOSTS
from platforms import SITES as EXTRA, platform

MIB = 1024**2
DY = "抖音"
XHS = "小红书"
DNS_LABEL = r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?"
DY_OVERSEAS_CDN = re.compile(rf"{DNS_LABEL}\.zjcdn\.com")
DY_PLAYWM = re.compile(
    r"^(https?://aweme\.snssdk\.com/aweme/v1/)playwm(?=/?(?:[?#]|$))"
)
SITES = {
    DY: ("douyin.com", "iesdouyin.com"),
    XHS: ("xiaohongshu.com", "xhslink.com", "xhslink.cn", "rednote.com"),
}
MEDIA = {
    DY: (
        "douyinvod.com",
        # Some Douyin edges redirect through a nested host under free-lbv3.
        re.compile(rf"(?:{DNS_LABEL}\.)+idouyinvod\.com"),
        "365yg.com",
        "douyinpic.com",
        "byteimg.com",
        "snssdk.com",
        "douyin.com",
        "iesdouyin.com",
        "bytecdn.cn",
        "pstatp.com",
        "douyinstatic.com",
        "douyinvideo.net",
    ),
    XHS: ("xhscdn.com", "xhscdn.net", "xiaohongshu.com"),
}
REFERER = {DY: "https://www.iesdouyin.com/", XHS: "https://www.xiaohongshu.com/"}


for key, site_config in EXTRA.items():
    if site_config.media:
        SITES[key] = site_config.domains
        MEDIA[key] = tuple(site_config.media.split())
        REFERER[key] = site_config.origin
SITES["bilibili"] += ("api.bilibili.com",)


class Problem(Exception):
    """Only explicitly authored messages are safe to show in chat."""


@dataclass
class Post:
    platform: str
    video: bool
    urls: list[list[str]] = field(repr=False)
    audio: str = ""
    live: dict[int, list[str]] = field(default_factory=dict, repr=False)
    # Positions are 1-based in source order. A Live Photo uses the photo ordinal.
    video_positions: set[int] = field(default_factory=set)
    video_stream: bool = False
    audio_streams: list[str] = field(default_factory=list, repr=False)
    silent_videos: set[int] = field(default_factory=set)
    missing_clips: list[int] = field(default_factory=list)

    @property
    def label(self):
        return EXTRA[self.platform].name if self.platform in EXTRA else self.platform


def safe(url, domains):
    if not isinstance(url, str) or len(url) > 8192 or re.search(r"[\x00-\x20\\]", url):
        raise Problem("链接格式无效。")
    try:
        u = urlsplit(url)
        host = (u.hostname or "").lower()
        if (
            u.scheme not in ("https", "http")
            or u.netloc.lower() != host
            or not any(
                (host == d or host.endswith("." + d))
                if isinstance(d, str)
                else d.fullmatch(host)
                for d in domains
            )
        ):
            raise Problem("跳转地址不在支持范围内。")
    except ValueError:
        raise Problem("链接格式无效。") from None
    return u._replace(scheme="https", fragment="").geturl()


def headers_for(site, url, media):
    if media:
        headers = {"Referer": REFERER[site], "Accept-Encoding": "identity"}
        if site in EXTRA:
            headers["User-Agent"] = UA
        return headers
    headers = dict(MOBILE_HEADERS)
    if site in EXTRA:
        if site in {"bilibili", "youtube"}:
            headers["User-Agent"] = UA
        headers["Referer"] = REFERER[site]
        return headers
    path = os.getenv("DOUYIN_COOKIE_FILE" if site == DY else "XHS_COOKIE_FILE")
    if path and urlsplit(url).hostname in (
        ("www.iesdouyin.com", "www.douyin.com")
        if site == DY
        else ("www.xiaohongshu.com",)
    ):
        value = Path(path).read_text().strip()
        if not value or not value.isascii() or "\r" in value or "\n" in value:
            raise Problem("平台登录配置无效。")
        headers["Cookie"] = value
    return headers


@asynccontextmanager
async def fetch(
    client, url, site, *, media=False, method="GET", byte_range=None, ranges=None
):
    label = EXTRA[site].name if site in EXTRA else site
    domains = (MEDIA if media else SITES)[site]
    hop_domains = domains
    for _ in range(6):
        url = safe(url, hop_domains)
        if site in EXTRA and not media and urlsplit(url).hostname not in domains:
            if site == "weibo" and "passport" in (urlsplit(url).hostname or ""):
                raise Problem("微博要求访客验证，未取得公开内容。")
            raise Problem("分享链接跳转到了未支持的网站。")
        path = urlsplit(url).path
        if not media:
            if path.startswith(
                (
                    "/404/sec",
                    "/captcha",
                    "/verify",
                    "/login",
                    "/website-login",
                    "/passport",
                )
            ):
                raise Problem(
                    f"{label}限制了本次访问，未取得作品。请从 App 重新复制完整分享链接。"
                )
            if path.startswith("/404"):
                raise Problem(f"{label}作品不可用或链接已失效。")
        headers = headers_for(site, url, media)
        if byte_range:
            headers.update(Range=f"bytes={byte_range[0]}-{byte_range[1]}")
        elif ranges:
            headers["Range"] = "bytes=" + ",".join(
                f"{a}-{a + n - 1}" for a, n in ranges
            )
        request = client.build_request(method, url, headers=headers)
        if "Cookie" not in headers:
            request.headers.pop("cookie", None)
        # Some CDN connections close during TLS negotiation. Only repeat safe
        # requests before a response, never a rejected HTTP response or a send.
        for attempt in range(5):
            try:
                r = await client.send(request, stream=True, follow_redirects=False)
                break
            except (
                httpx.ConnectError,
                httpx.ReadError,
                httpx.RemoteProtocolError,
            ) as error:
                if not media or method not in ("GET", "HEAD"):
                    raise
                if attempt == 4:
                    raise Problem(
                        f"连接{label}媒体服务器失败，已重试，请稍后重发。"
                    ) from error
                await asyncio.sleep(0.25 * (attempt + 1))
        try:
            if r.is_redirect:
                url = urljoin(str(r.url), r.headers["location"])
                # Only the immediate redirect from Douyin's play host may use this CDN.
                hop_domains = domains
                if media and site == DY and r.url.host == "aweme.snssdk.com":
                    target = urlsplit(url)
                    host = target.hostname or ""
                    if target.scheme == "https" and DY_OVERSEAS_CDN.fullmatch(host):
                        hop_domains = (host,)
                continue
            if r.status_code not in (200, 206):
                raise Problem(
                    f"{label}{'媒体' if media else '页面'}请求失败（HTTP {r.status_code}）。"
                )
            if byte_range:
                start, end = byte_range
                if r.status_code != 206 or not r.headers.get(
                    "content-range", ""
                ).startswith(f"bytes {start}-{end}/"):
                    raise Problem("来源不支持单独读取画面，已停止。")
            elif ranges:
                mime = (
                    r.headers.get("content-type", "").split(";", 1)[0].strip().lower()
                )
                if r.status_code != 206 or mime != "multipart/byteranges":
                    raise Problem("来源不支持分批读取长视频画面。")
            elif r.status_code == 206:
                raise Problem("意外收到不完整内容。")
            yield r
            return
        finally:
            await r.aclose()
    raise Problem("链接跳转次数过多。")


async def read_limited(r, cap, target=None):
    length = int(r.headers.get("content-length") or 0)
    if length > cap:
        raise Problem("文件超出本机处理上限。")
    data = bytearray()
    total = 0
    async for chunk in r.aiter_bytes(128 * 1024):
        total += len(chunk)
        if total > cap:
            raise Problem("文件超出本机处理上限。")
        if target is None:
            data.extend(chunk)
        else:
            target.write(chunk)
    if not total or (
        length
        and r.headers.get("content-encoding", "identity") == "identity"
        and total != length
    ):
        raise Problem("下载不完整，请重新发送。")
    return bytes(data)


def music_summary(music):
    """Only keep display metadata. No playback addresses, identifiers or lyrics."""
    if not isinstance(music, dict):
        return ""

    def label(key):
        value = music.get(key)
        if not isinstance(value, str) or re.search(
            r"(?i)://|www\.|token=|[\ud800-\udfff]", value
        ):
            return ""
        return " ".join(value.split())[:96]

    title, artist = label("title"), label("author")
    if not title and not artist:
        return ""
    parts = [f"《{title}》" if title else "未标注标题", artist]
    seconds = music.get("duration")
    if type(seconds) is int and 0 < seconds < 86400:
        parts.append(f"{seconds // 60}:{seconds % 60:02d}")
    return " · ".join(part for part in parts if part)


def _douyin_video_urls(urls, audio_urls):
    """Prefer Douyin's play endpoint without rewriting signed query values."""
    preferred, originals = [], []
    for url in urls:
        if not isinstance(url, str) or not url or url in audio_urls:
            continue
        candidate = DY_PLAYWM.sub(r"\1play", url)
        if candidate != url and url not in originals:
            originals.append(url)
        if candidate not in preferred and candidate not in audio_urls:
            preferred.append(candidate)
        if len(preferred) == 3 or len(originals) == 3:
            break
    # download() tries three addresses. Reserve a slot for the original stream.
    if originals:
        return (preferred[:2] + originals)[:3]
    return preferred[:3]


def douyin_item(item, *, album_only=False):
    music = item.get("music")
    audio = music_summary(music)
    track = music.get("play_url") if isinstance(music, dict) else None
    audio_urls = (track.get("url_list") or []) if isinstance(track, dict) else []
    images = item.get("images") or (item.get("image_post_info") or {}).get("images")
    if images:
        if (item.get("clip_paging") or {}).get("has_more"):
            raise Problem("抖音只返回了部分图集，未发送残缺图集。")
        groups, live = [], {}
        for no, image in enumerate(images, 1):
            choices = (image.get("display_image") or image).get("url_list")
            if not choices:
                raise Problem("抖音图集有缺失，未发送残缺图集。")
            groups.append(choices)
            # On slides, the top-level video may be the album's soundtrack.
            video = image.get("video")
            if not isinstance(video, dict):
                continue
            addresses = []
            for key in ("play_addr_h264", "play_addr"):
                address = video.get(key)
                if isinstance(address, dict) and isinstance(
                    address.get("url_list"), list
                ):
                    addresses.extend(
                        u
                        for u in address["url_list"]
                        if isinstance(u, str) and u and u not in audio_urls
                    )
            if addresses:
                live[no] = list(dict.fromkeys(addresses))[:3]
        return Post(DY, False, groups, audio=audio, live=live)
    if not album_only:
        urls = ((item.get("video") or {}).get("play_addr") or {}).get("url_list")
        if isinstance(urls, list):
            choices = _douyin_video_urls(urls, audio_urls)
            if choices:
                return Post(DY, True, [choices], audio=audio)
    raise Problem("抖音未返回可访问的媒体。")


def douyin(html):
    m = re.search(r"window\._ROUTER_DATA\s*=\s*", html)
    if not m:
        raise Problem("抖音没有返回公开作品信息。")
    tree = json.JSONDecoder().raw_decode(html[m.end() :])[0]["loaderData"]
    for v in tree.values():
        if not isinstance(v, dict):
            continue
        for name in ("videoInfoRes", "noteInfoRes"):
            items = (v.get(name) or {}).get("item_list") or []
            if not items:
                continue
            return douyin_item(items[0]), str(items[0].get("aweme_id", ""))
    raise Problem("抖音未返回可访问的媒体。")


async def slides(client, ident):
    query = urlencode({"aweme_ids": f"[{ident}]", "request_source": "200"})
    url = "https://www.iesdouyin.com/web/api/v2/aweme/slidesinfo/?" + query
    async with fetch(client, url, DY) as response:
        data = json.loads(await read_limited(response, 6 * MIB))
    if data.get("status_code") == 0:
        for item in data.get("aweme_details") or []:
            if str(item.get("aweme_id")) == ident:
                return douyin_item(item, album_only=True)
    raise Problem("抖音未返回此图集，请重新分享公开作品。")


async def redbook(html):
    api = XHSAPI()
    data = await api._XHSAPI__extract_data(html)
    # ParseHub skips live photos with no stream, which would shift later numbers.
    pc = data.get("note") or {}
    raw = (
        ((data.get("noteData") or {}).get("data") or {}).get("noteData")
        or ((pc.get("noteDetailMap") or {}).get(pc.get("firstNoteId")) or {}).get(
            "note"
        )
        or {}
    )
    if raw.get("type") == "normal":
        for image in raw.get("imageList") or []:
            streams = image.get("stream") or {}
            if image.get("livePhoto"):
                image["stream"] = {
                    key: [
                        s
                        for s in streams.get(key) or []
                        if isinstance(s, dict) and s.get("masterUrl")
                    ]
                    for key in ("h264", "av1", "h265", "h266")
                }
                image["livePhoto"] = any(image["stream"].values())
            else:
                image["livePhoto"] = False
    note = api._XHSAPI__parse(data)
    if note.type == XHSPostType.VIDEO and note.media:
        return Post(XHS, True, [[note.media[0].url]])
    if note.type == XHSPostType.IMAGE and note.media:
        groups, live = [], {}
        for no, i in enumerate(note.media, 1):
            if i.type == XHSMediaType.LIVE_PHOTO and i.url:
                live[no] = [i.url]
            urls = (
                [i.thumb_url]
                if i.type == XHSMediaType.LIVE_PHOTO
                else [i.url, i.thumb_url]
            )
            groups.append(list(dict.fromkeys(u for u in urls if u)))
        return Post(XHS, False, groups, live=live)
    raise Problem("小红书没有返回可访问的图片或视频。")


async def resolve(client, url):
    u = urlsplit(url)
    if u.hostname not in HOSTS:
        key = platform(url)
        if not key:
            raise Problem("不支持此分享链接。")
        from aggregate import public_post

        return await public_post(client, key, safe(url, EXTRA[key].domains))
    site = DY if u.hostname.endswith("douyin.com") else XHS
    if site == DY and u.hostname in ("douyin.com", "www.douyin.com"):
        match = re.search(r"^/(video|note|slides)/(\d+)", u.path)
        ident = (parse_qs(u.query).get("modal_id") or [""])[0]
        if match:
            url = f"https://www.iesdouyin.com/share/{match[1]}/{match[2]}/"
        elif ident.isdigit():
            url = f"https://www.iesdouyin.com/share/video/{ident}/"
    async with fetch(client, url, site) as r:
        slide = re.fullmatch(r"/share/slides/([0-9]{1,20})/?", r.url.path)
        html = (await read_limited(r, 6 * MIB)).decode("utf-8", "replace")
    try:
        if site == XHS:
            return await redbook(html)
        if slide:
            return await slides(client, slide[1])
        post, ident = douyin(html)
        if not post.video and not post.live and re.fullmatch(r"[0-9]{1,20}", ident):
            # The static note page often omits every per-photo motion track.
            try:
                async with asyncio.timeout(8):
                    extra = await slides(client, ident)
                if len(extra.urls) == len(post.urls):
                    if extra.live:
                        extra.audio = extra.audio or post.audio
                        return extra
                    post.audio = post.audio or extra.audio
            except (
                Problem,
                httpx.HTTPError,
                TimeoutError,
                ValueError,
                TypeError,
                AttributeError,
                KeyError,
            ):
                pass  # Optional live data must not break a usable static album.
        return post
    except Problem:
        raise
    except Exception:
        raise Problem(
            f"{site}未返回可解析的公开内容，可能需要登录或链接已失效。"
        ) from None
