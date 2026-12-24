"""Single-owner long polling worker. No desktop automation or public webhook."""

import asyncio
import contextlib
import os
import signal
import sys

from weixin_ilink_client.client import AsyncWeixinIlinkClient, ClientOptions
from weixin_ilink_client.errors import (
    ApiError,
    HttpError,
    SessionPausedError,
    TransportError,
)
from weixin_ilink_client.state import JsonStateStore
from weixin_ilink_client.types import MessageItemType

from common import (
    CheckedTransport,
    Unconfirmed,
    allowed,
    explain,
    lock,
    root,
    session_busy,
    store,
)
from media import LIMIT
from service import Queue, Sender, Service, log, setup_background_log


def binding_error(error):
    return (isinstance(error, ApiError) and error.code == -14) or (
        isinstance(error, HttpError)
        and error.status_code in (401, 403)
        and error.operation in ("getupdates", "sendmessage", "getuploadurl")
    )


def accepted(m, owner):
    return (
        m.from_user_id == owner
        and bool(m.context_token)
        and m.raw.get("message_type") in (None, 1, "1")
        and len(m.items) == 1
        and m.items[0].type == MessageItemType.TEXT
        and bool(m.text.strip())
    )


async def handle(client, service, state, m):
    account = client.credentials.account_id
    owner = client.credentials.user_id
    if not accepted(m, owner):
        return
    key = m.deduplication_key
    if await state.has_seen(account, key):
        return
    # Reserve before network effects. In-flight items are never auto-replayed after a crash.
    await state.mark_seen(account, key)
    log("request")
    try:
        await service.handle(m.text, Sender(client, owner, m.context_token))
    except Unconfirmed:
        log("unconfirmed", "missing message ID")
    except Exception as e:
        log("stopped-batch", explain(e))
        if binding_error(e):
            raise


async def poll(creds):
    allowed(creds.base_url)
    state = JsonStateStore(root() / "cursor.json")
    transport = CheckedTransport(bot_agent="LocalMedia/1.0", api_timeout_seconds=180)
    client = AsyncWeixinIlinkClient(
        creds,
        transport=transport,
        state_store=state,
        options=ClientOptions(media_max_bytes=LIMIT),
    )
    queue = Queue(root(), creds.user_id)
    service = Service(queue)
    failures = 0
    confirmed = False
    try:
        await client.start()
        log("LISTEN", "仅响应绑定本人，发送「帮助」查看用法")
        while True:
            queue.cleanup()
            try:
                batch = await client.poll_updates()
                failures = 0
                if not confirmed and transport.received_updates_response:
                    log("POLL_OK", "微信长轮询已返回有效响应")
                    confirmed = True
            except SessionPausedError:
                raise
            except (TransportError, HttpError, ApiError) as e:
                if binding_error(e):
                    raise
                failures += 1
                log("poll-error", explain(e))
                if failures >= 6:
                    raise
                await asyncio.sleep(min(60, 2**failures))
                continue
            for m in batch.messages:
                await handle(client, service, state, m)
            if batch.next_cursor != batch.previous_cursor:
                await client.commit_update_batch(batch)
            if not batch.messages:
                await asyncio.sleep(0.6)
    finally:
        queue.close()
        with contextlib.suppress(Exception):
            await asyncio.wait_for(client.aclose(), 6)
        log("STOP")


async def main():
    os.umask(0o077)
    if "--launchd" in sys.argv:
        setup_background_log(root() / "service.log")
    if "--login" in sys.argv:
        from login import main as login

        await login()
        return
    if "--status" in sys.argv:
        print("凭据已保存" if await store().get("self") else "未绑定")
        print("本机已有进程持有会话锁" if session_busy() else "空闲")
        return
    try:
        guard = lock()
    except BlockingIOError:
        log("已有微信进程使用此绑定，未重复启动。")
        return
    try:
        creds = await store().get("self")
        if not creds:
            log("需要先运行 python bot.py --login")
            if "--launchd" in sys.argv:
                return
            raise SystemExit(2)
        task = asyncio.create_task(poll(creds))
        loop = asyncio.get_running_loop()
        loop.add_signal_handler(signal.SIGTERM, task.cancel)
        with contextlib.suppress(asyncio.CancelledError):
            if "--trial" in sys.argv:
                try:
                    await asyncio.wait_for(task, 3600)
                except TimeoutError:
                    pass
            else:
                await task
    finally:
        guard.close()


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        pass
    except Exception as e:
        log("HALT", explain(e))
        # launchd restarts non-zero exits. Don't loop on a rejected binding.
        if "--launchd" in sys.argv and binding_error(e):
            sys.exit(0)
        sys.exit(1)
