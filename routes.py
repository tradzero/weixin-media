"""Text-only routing. A future Codex adapter can only produce a validated intent."""

import re
from dataclasses import dataclass, field
from typing import Protocol
from urllib.parse import urlsplit, urlunsplit

from platforms import platform

HOSTS = {
    "douyin.com",
    "v.douyin.com",
    "www.douyin.com",
    "www.iesdouyin.com",
    "iesdouyin.com",
    "xiaohongshu.com",
    "www.xiaohongshu.com",
    "xhslink.com",
    "xhslink.cn",
    "www.xhslink.com",
}
URL = re.compile(r"https?://[a-z0-9._~:%/?#=+&@!$*;-]+", re.I)
COMMANDS = {
    "平台": "platforms",
    "/platforms": "platforms",
    "帮助": "help",
    "测试": "help",
    "/help": "help",
    "/start": "help",
    "打包": "zip",
    "音频": "audio",
    "继续": "next",
    "取消": "cancel",
}


def extract(text):
    text = re.sub(r"(?i)(https?)\\+://", r"\1://", text)
    found = []
    for m in URL.finditer(text):
        raw = m.group().rstrip(".!?;,")
        u = urlsplit(raw)
        if (
            len(raw) > 8192
            or not u.path.strip("/")
            or (u.netloc.lower() not in HOSTS and not platform(raw))
        ):
            continue
        link = urlunsplit(("https", u.netloc.lower(), u.path, u.query, ""))
        if link not in found:
            found.append(link)
    return found


@dataclass(frozen=True)
class Intent:
    action: str
    links: tuple[str, ...] = field(default=(), repr=False)
    photo: int | None = None


class CodexAdapter(Protocol):
    async def classify(self, text: str) -> str: ...


async def route(text: str, agent: CodexAdapter | None = None):
    text = text.strip()
    if text in COMMANDS:
        return Intent(COMMANDS[text])
    live = re.fullmatch(r"(?:实况|live)(?:\s*([0-9]{1,3}))?", text, re.I)
    if live:
        return Intent("live", photo=int(live[1]) if live[1] else None)
    links = extract(text)
    if links:
        return Intent("parse" if len(links) <= 5 else "too_many", tuple(links))
    # Never pass a link, a share token, or arbitrary text to the optional agent by default.
    if (
        agent
        and text.startswith("/ai ")
        and "://" not in text
        and "token" not in text.lower()
    ):
        choice = await agent.classify(text[4:])
        if choice in {"help", "next", "zip"}:
            return Intent(choice)
    return Intent("unknown")
