"""One private, resumable delivery queue per owner. No share URLs are stored."""

import asyncio
import hashlib
import json
import logging
from logging.handlers import RotatingFileHandler
import shutil
import sqlite3
import sys
import tempfile
import time
from pathlib import Path

import httpx
from weixin_ilink_client.errors import ApiError
from weixin_ilink_client.types import MediaKind

from media import LIMIT, Problem, live_video, make_zip, prepare
from routes import route
from platforms import platform_help

TTL = 1800
MAX_REPLIES = 9
PAGE = MAX_REPLIES - 1
LIVE_PAGE = 3
HELP = (
    "粘贴含网址的分享文案，最多 5 个链接。发「平台」查看支持范围。\n"
    "「继续」接收下一批或从中断处重试\n「打包」获取本次所有图片 ZIP\n"
    "「音频」查询本批抖音的配乐信息\n"
    "「实况」每次取 3 段视频，或发「实况 2」取第 2 张的动态画面\n"
    "「取消」清除待发内容\n新任务会替换上一份缓存，缓存保留 30 分钟。"
)


logger = logging.getLogger("weixin-media")


def setup_background_log(path):
    handler = RotatingFileHandler(
        path, maxBytes=1024**2, backupCount=2, encoding="utf-8"
    )
    handler.setFormatter(
        logging.Formatter("%(asctime)s %(message)s", "%Y-%m-%d %H:%M:%S")
    )
    logger.addHandler(handler)
    logger.setLevel(logging.INFO)
    logger.propagate = False


def log(*values):
    if logger.handlers:
        logger.info(" ".join(map(str, values)))
    else:
        print(time.strftime("%H:%M:%S"), *values, flush=True)


class Queue:
    def __init__(self, root, owner):
        self.owner = hashlib.sha256(owner.encode()).hexdigest()
        # Signed clip URLs never enter SQLite or the spool.
        self.live: dict[int, tuple[str, list[str]]] | None = None
        self.live_pos = 0
        self.live_folder = None
        self.base = root / "spool"
        self.base.mkdir(mode=0o700, exist_ok=True)
        self.db = sqlite3.connect(root / "queue.sqlite")
        self.db.execute(
            "CREATE TABLE IF NOT EXISTS queue (owner TEXT PRIMARY KEY, folder TEXT, items TEXT, pos INTEGER, expiry REAL)"
        )
        self.cleanup()

    def remove(self, folder):
        if folder and Path(folder).name == folder and folder.startswith("job-"):
            shutil.rmtree(self.base / folder, ignore_errors=True)

    def cleanup(self):
        with self.db:
            self.db.execute("DELETE FROM queue WHERE expiry<=?", (time.time(),))
        active = {row[0] for row in self.db.execute("SELECT folder FROM queue")}
        if self.live_folder not in active:
            self.live = None
            self.live_pos = 0
            self.live_folder = None
        for folder in self.base.glob("job-*"):
            if folder.name not in active:
                self.remove(folder.name)

    def current(self):
        row = self.db.execute(
            "SELECT folder,items,pos FROM queue WHERE owner=? AND expiry>?",
            (self.owner, time.time()),
        ).fetchone()
        if not row:
            return None
        return self.base / row[0], json.loads(row[1]), row[2]

    def save(self, folder, items, live=None):
        with self.db:
            self.db.execute(
                "INSERT OR REPLACE INTO queue VALUES(?,?,?,?,?)",
                (
                    self.owner,
                    folder.name,
                    json.dumps(items, ensure_ascii=False),
                    0,
                    time.time() + TTL,
                ),
            )
        self.live_folder, self.live, self.live_pos = folder.name, live, 0
        self.cleanup()

    def advance(self, pos):
        with self.db:
            self.db.execute("UPDATE queue SET pos=? WHERE owner=?", (pos, self.owner))

    def clear(self):
        with self.db:
            self.db.execute("DELETE FROM queue WHERE owner=?", (self.owner,))
        self.cleanup()

    def close(self):
        self.db.close()


def message(text):
    return ("text", text)


class MacWarnings:
    """One alert per minute for a single-owner bot. Never pass chat content."""

    def __init__(self):
        self.helper = (
            Path.home()
            / "Library/Application Support/WeixinMedia/微信媒体助手.app/Contents/MacOS/Notify"
        )
        self.next_allowed = 0.0

    async def notify(self, event, recovery):
        log("delivery-paused", event, recovery)
        if sys.platform != "darwin" or time.monotonic() < self.next_allowed:
            return
        self.next_allowed = time.monotonic() + 60
        try:
            proc = await asyncio.create_subprocess_exec(
                str(self.helper),
                event,
                recovery,
                stdin=asyncio.subprocess.DEVNULL,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.DEVNULL,
            )
            try:
                out, _ = await asyncio.wait_for(proc.communicate(), 12)
            finally:
                if proc.returncode is None:
                    try:
                        proc.kill()
                    except ProcessLookupError:
                        pass
                    await proc.wait()
            result = out.strip()
            if result in {b"delivered", b"submitted", b"notifications-off"}:
                log("mac-alert", result.decode("ascii"))
            else:
                log("mac-alert", "failed", proc.returncode)
        except (OSError, TimeoutError) as e:
            log("mac-alert", type(e).__name__)


mac_warnings = MacWarnings()


class Sender:
    def __init__(self, client, owner, ctx):
        self.client = client
        self.owner = owner
        self.ctx = ctx
        self.count = 0
        self.recovery = "retry"

    async def send(self, kind, value):
        if self.count >= MAX_REPLIES:
            await mac_warnings.notify("budget", self.recovery)
            raise RuntimeError("response budget exceeded")
        try:
            await self._send(kind, value)
        except ApiError as error:
            if error.operation == "sendmessage" and error.code == -2:
                await mac_warnings.notify("refused", self.recovery)
            raise

    async def _send(self, kind, value):
        started = time.monotonic()
        if kind == "text":
            await self.client.send_text(self.owner, value, context_token=self.ctx)
            size = len(value)
        else:
            size = value.stat().st_size
            if size > LIMIT:
                raise Problem("文件超过单次发送限制。")
            await self.client.send_media(
                self.owner,
                value.read_bytes(),
                kind=MediaKind(kind),
                file_name=value.name,
                context_token=self.ctx,
            )
        self.count += 1
        log("ack", kind, size, "elapsed", round(time.monotonic() - started, 2))


class Service:
    def __init__(self, queue, agent=None):
        self.queue = queue
        self.agent = agent

    async def collect(self, links):
        q = self.queue
        folder = Path(tempfile.mkdtemp(dir=q.base, prefix="job-"))
        items = []
        audio, live = [], {}
        image_count = 0
        try:
            for i, link in enumerate(links, 1):
                sub = folder / str(i)
                sub.mkdir()
                try:
                    files, post = await prepare(link, sub)
                    log(
                        "prepared",
                        i,
                        "count",
                        len(files),
                        "bytes",
                        sum(p.stat().st_size for p in files),
                    )
                    if post.audio:
                        prefix = f"第 {i} 条 " if len(links) > 1 else ""
                        audio.append(prefix + post.audio)
                    if not post.video:
                        for number, urls in post.live.items():
                            live[image_count + number] = (post.platform, urls)
                        image_count += sum(p.suffix != ".mp4" for p in files)
                    if post.missing_clips:
                        missing = "、".join(map(str, post.missing_clips))
                        items.append(
                            message(
                                f"{post.label}第 {missing} 项视频无法获取，已保留其余内容。"
                            )
                        )
                    if post.silent_videos and any(p.suffix == ".mp4" for p in files):
                        numbers = "、".join(map(str, sorted(post.silent_videos)))
                        items.append(
                            message(
                                f"{post.label}第 {numbers} 项视频未包含音轨，仅返回画面。"
                            )
                        )
                    if post.video and len(files) > 1 and files[0].suffix == ".mp4":
                        items.append(message(f"视频已按顺序分为 {len(files)} 段。"))
                    for p in files:
                        items.append(
                            (
                                "video" if p.suffix == ".mp4" else "image",
                                str(p.relative_to(folder)),
                            )
                        )
                except Exception as e:
                    shutil.rmtree(sub, ignore_errors=True)
                    # Exception strings can include signed URLs. Only log categories.
                    log(
                        "source-failed",
                        i,
                        type(e).__name__,
                        "cause",
                        type(e.__cause__).__name__ if e.__cause__ else "-",
                    )
                    if isinstance(e, Problem):
                        failure = str(e)
                    elif isinstance(e, (httpx.HTTPError, TimeoutError)):
                        failure = "网络异常或下载超时，请稍后重试。"
                    else:
                        failure = "媒体处理失败，请检查文件格式或本地环境。"
                    items.append(
                        message((f"第 {i} 条：" if len(links) > 1 else "") + failure)
                    )
            # A failed lookup shouldn't discard a previously resumable album.
            if not any(k in ("image", "video") for k, _ in items):
                q.remove(folder.name)
                return [v for _, v in items]
            if audio:
                (folder / "audio.txt").write_text("\n".join(audio), encoding="utf-8")
            q.save(folder, items, live)
            return []
        except BaseException:
            q.remove(folder.name)
            raise

    async def page(self, sender, *, announced=False):
        state = self.queue.current()
        if not state:
            return await sender.send("text", "暂无待发送的内容，或缓存已过期。")
        folder, items, pos = state
        if pos == len(items):
            hint = (
                "可回复「打包」获取图片。"
                if any(k == "image" for k, _ in items)
                else ""
            )
            return await sender.send("text", "本批内容已发完。" + hint)
        # The first reply already spent one slot. Reserve one more only when
        # there will be a pagination or Live Photo hint after this page.
        slots = MAX_REPLIES - int(announced)
        needs_hint = len(items) - pos > slots or (pos == 0 and bool(self.queue.live))
        end = min(pos + min(PAGE, slots - int(needs_hint)), len(items))
        sender.recovery = "next"
        for j in range(pos, end):
            kind, value = items[j]
            if kind != "text":
                value = folder / value
                if not value.is_file():
                    raise Problem("缓存文件已丢失，请重新发送链接。")
            await sender.send(kind, value)
            self.queue.advance(j + 1)
        hints = []
        if end < len(items):
            hint = (
                "，也可回复「打包」获取全部图片"
                if any(k == "image" for k, _ in items)
                else ""
            )
            hints.append(f"已发 {end}/{len(items)} 项。回复「继续」接收下一批{hint}。")
        if pos == 0 and self.queue.live:
            first = next(iter(self.queue.live))
            hints.append(
                f"有 {len(self.queue.live)} 张实况。回复「实况」取视频，或发「实况 {first}」只取第 {first} 张。"
            )
        if hints:
            await sender.send("text", "\n".join(hints))

    async def audio_info(self, sender):
        state = self.queue.current()
        if not state:
            return await sender.send("text", "请先发送含链接的抖音分享文案。")
        path = state[0] / "audio.txt"
        info = path.read_text(encoding="utf-8") if path.is_file() else ""
        sender.recovery = "audio"
        await sender.send(
            "text",
            "抖音配乐信息\n" + info if info else "本批没有可查询的抖音配乐信息。",
        )

    async def motion(self, sender, number):
        q = self.queue
        state = q.current()
        if not state or q.live is None:
            return await sender.send("text", "暂无实况缓存，请重新发送图集链接。")
        if not q.live:
            return await sender.send("text", "本批未找到可单独获取的实况视频。")
        if number is not None and number not in q.live:
            return await sender.send("text", f"本批第 {number} 张没有可用的实况视频。")
        batch = (
            list(q.live)[q.live_pos : q.live_pos + LIVE_PAGE]
            if number is None
            else [number]
        )
        if not batch:
            first = next(iter(q.live))
            return await sender.send(
                "text",
                f"实况已处理完。可发「实况 {first}」重取第 {first} 张的动态画面。",
            )
        failed = []
        silent = []
        sender.recovery = "live" if number is None else "retry"
        for no in batch:
            platform, urls = q.live[no]
            with tempfile.TemporaryDirectory(dir=state[0]) as tmp:
                dest = Path(tmp) / f"live-{no:03}.mp4"
                try:
                    has_audio = await live_video(platform, urls, dest)
                except (Problem, TimeoutError, OSError):
                    failed.append(str(no))
                else:
                    if not has_audio:
                        silent.append(str(no))
                    # An unconfirmed send must not advance the motion cursor.
                    await sender.send("video", dest)
            if number is None:
                q.live_pos += 1
        hints = []
        if silent:
            hints.append(f"第 {'、'.join(silent)} 张实况来源没有音轨，已发送无声画面。")
        if failed:
            hints.append(
                f"第 {'、'.join(failed)} 张实况获取失败。可重发链接或用「实况 {failed[0]}」重试。"
            )
        if number is None and q.live_pos < len(q.live):
            hints.append(
                f"实况已处理 {q.live_pos}/{len(q.live)}。回复「实况」取下一批，「继续」仍用于原图文。"
            )
        if hints:
            await sender.send("text", "\n".join(hints))

    async def archive(self, sender):
        state = self.queue.current()
        if not state:
            return await sender.send("text", "暂无可打包的图集。")
        folder, items, _ = state
        imgs = [folder / v for k, v in items if k == "image"]
        if not imgs:
            return await sender.send("text", "最近一批没有图片。")
        dest = folder / "images.zip"
        sender.recovery = "zip"
        try:
            await asyncio.to_thread(make_zip, imgs, dest)
            await sender.send("file", dest)
        finally:
            dest.unlink(missing_ok=True)

    async def handle(self, text, sender):
        self.queue.cleanup()
        intent = await route(text, self.agent)
        try:
            if intent.action == "parse":
                await sender.send("text", "解析中…")
                failures = await self.collect(intent.links)
                if failures:
                    return await sender.send("text", "\n".join(failures))
                return await self.page(sender, announced=True)
            if intent.action == "platforms":
                return await sender.send("text", platform_help())
            if intent.action == "next":
                return await self.page(sender)
            if intent.action == "zip":
                return await self.archive(sender)
            if intent.action == "audio":
                return await self.audio_info(sender)
            if intent.action == "live":
                return await self.motion(sender, intent.photo)
            if intent.action == "cancel":
                self.queue.clear()
                return await sender.send("text", "已清除本批缓存。")
            if intent.action == "too_many":
                return await sender.send("text", "一次最多处理 5 个链接，请分开发送。")
            await sender.send(
                "text",
                HELP
                if intent.action == "help"
                else "请粘贴支持平台的作品链接，发送「平台」查看范围，或发送「帮助」。",
            )
        except Problem as e:
            await sender.send("text", str(e))
