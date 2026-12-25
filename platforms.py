"""Only registered share hosts and post paths may enter a provider."""

import re
from dataclasses import dataclass
from urllib.parse import urlsplit, parse_qs


@dataclass(frozen=True)
class Site:
    name: str
    hosts: str
    paths: str
    query: str = ""
    short: str = ""
    enabled: bool = True

    @property
    def domains(self):
        return tuple(self.hosts.split())

    @property
    def origin(self):
        return "https://" + self.domains[0] + "/"


# These regular expressions apply to the complete path, never the full message.
SITES = {
    "bilibili": Site(
        "B站",
        "www.bilibili.com bilibili.com m.bilibili.com t.bilibili.com b23.tv bili2233.cn",
        r"/(?:video/(?:BV[\w]{10}|av\d+)|(?:opus/)?\d{16,20})",
        "p",
        "b23.tv bili2233.cn",
    ),
    "kuaishou": Site(
        "快手",
        "www.kuaishou.com v.kuaishou.com v.m.kuaishou.com v.m.chenzhongtech.com www.chenzhongtech.com",
        r"/(?:fw/photo|short-video|photo|f|s)/[\w-]+",
        "shareToken shareId shareObjectId photoId",
    ),
    "weixin": Site(
        "微信公众号",
        "mp.weixin.qq.com",
        r"/s(?:/[\w-]+)?",
        "__biz mid idx sn chksm",
    ),
    "toutiao": Site(
        "今日头条",
        "www.toutiao.com m.toutiao.com v.toutiao.com",
        r"/(?:(?:(?:video|article|w|group|item)/|[ai])\d+|is/[\w-]+)",
        short="v.toutiao.com",
    ),
    "zuiyou": Site(
        "最右",
        "share.xiaochuankeji.cn s.izuiyou.com",
        r"/hybrid/share/post",
        "pid",
        "s.izuiyou.com",
    ),
    "pipix": Site(
        "皮皮虾",
        "h5.pipix.com",
        r"/(?:s/[\w-]+|ppx/item/\d+)",
    ),
    "weibo": Site(
        "微博",
        "weibo.com www.weibo.com m.weibo.cn m.weibo.com weibo.cn",
        r"/(?:status|detail|\d+)/[a-zA-Z0-9]{8,22}(?:/\w+)?",
    ),
    "tieba": Site(
        "百度贴吧",
        "tieba.baidu.com",
        r"/p/\d+",
    ),
    "douban": Site(
        "豆瓣小组",
        "www.douban.com m.douban.com douban.com douc.cc",
        r"/(?:group/)?topic/\d+",
        short="douc.cc",
    ),
    "coolapk": Site(
        "酷安",
        "www.coolapk.com",
        r"/(?:feed|picture)/\d+",
        "shareKey s",
    ),
    "jandan": Site("煎蛋", "jandan.net", r"/[tp]/\d+"),
    "bangumi": Site(
        "Bangumi",
        "bgm.tv bangumi.tv chii.in www.bgm.tv www.bangumi.tv",
        r"/(?:(?:subject|group)/topic|rakuen/topic/(?:subject|group)|blog)/\d+",
    ),
    "medium": Site(
        "Medium",
        "medium.com www.medium.com",
        r"/(?:[\w@.-]+/)?(?:[\w-]+-)?[0-9a-f]{8,12}",
    ),
    "twitter": Site(
        "X",
        "x.com www.x.com twitter.com www.twitter.com mobile.twitter.com",
        r"/\w+/(?:status|article)/\d+(?:/(?:photo|video)/\d+)?",
    ),
    "instagram": Site(
        "Instagram",
        "www.instagram.com instagram.com",
        r"/(?:[\w.]+/)?(?:p|reels?|share)/[\w-]+",
    ),
    "threads": Site(
        "Threads",
        "www.threads.com threads.com threads.net www.threads.net",
        r"/@[\w.]+/post/[\w-]+",
    ),
    "tiktok": Site(
        "TikTok",
        "www.tiktok.com tiktok.com m.tiktok.com vm.tiktok.com vt.tiktok.com",
        r"/(?:@[\w.]+/(?:photo|video)/\d+|t/[\w-]+)",
        short="vm.tiktok.com vt.tiktok.com",
    ),
    "youtube": Site(
        "YouTube",
        "www.youtube.com youtube.com m.youtube.com youtu.be",
        r"/(?:watch|shorts/[\w-]{11})",
        "v",
    ),
    "channels": Site(
        "微信视频号",
        "weixin.qq.com channels.weixin.qq.com",
        r"/(?:sph/\w+|finder-preview/pages/sph)",
        enabled=False,
    ),
    "zhihu": Site(
        "知乎",
        "www.zhihu.com zhuanlan.zhihu.com daily.zhihu.com",
        r"/(?:pin|question|answer|p|story|appview/p)/\d+(?:/answer/\d+)?",
        enabled=False,
    ),
}
HOST_KEYS = {h: k for k, s in SITES.items() for h in s.domains}


def platform(link):
    u = urlsplit(link)
    host = u.netloc.lower()
    key = HOST_KEYS.get(host)
    if not key or u.scheme not in {"http", "https"}:
        return None
    site = SITES[key]
    path = u.path.rstrip("/")
    if host in site.short.split() or host == "v.kuaishou.com":
        pattern = r"/(?:s/)?[\w-]{2,128}"
    elif host == "youtu.be":
        pattern = r"/[\w-]{11}"
    else:
        pattern = site.paths
    if not re.fullmatch(pattern, path, re.ASCII):
        return None
    args = parse_qs(u.query)
    if (
        key == "zuiyou"
        and path == "/hybrid/share/post"
        and not re.fullmatch(r"[0-9]{1,22}", args.get("pid", [""])[0])
    ):
        return None
    if path == "/watch" and not re.fullmatch(
        r"[a-zA-Z0-9_-]{11}", args.get("v", [""])[0]
    ):
        return None
    if path == "/s" and not {"__biz", "mid", "idx", "sn"} <= args.keys():
        return None
    return key


# One or more public fixtures produced media on this Mac. This is not a site-wide guarantee.
VERIFIED = {
    "kuaishou",
    "bilibili",
    "weixin",
    "zuiyou",
    "twitter",
    "douban",
    "coolapk",
    "jandan",
}


def platform_help():
    tested = "、".join(s.name for k, s in SITES.items() if k in VERIFIED)
    trial = "、".join(
        s.name for k, s in SITES.items() if k not in VERIFIED and s.enabled
    )
    return (
        "已取回过样本的有抖音、小红书、" + tested + "。\n"
        "可试用" + trial + "，部分链接会受限。\n"
        "暂未启用视频号和知乎，解析器需要登录。\n"
        "新增平台的视频会保留来源音轨，文章只取配图。每次最多 5 个链接。发「帮助」查看指令。"
    )
