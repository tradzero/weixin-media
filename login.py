"""Display only the official QR locally. No PINs, QR values or credentials in logs."""

import asyncio
import base64
import io
import os
import re
import secrets
import time
from pathlib import Path

import qrcode
from aiohttp import web
from weixin_ilink_client.auth import QrLoginManager
from weixin_ilink_client.errors import AuthenticationError, TransportError
from weixin_ilink_client.types import QrStatus

from common import CheckedTransport, allowed, explain, lock, store


class Panel:
    def __init__(self):
        self.key = secrets.token_urlsafe(24)
        self.status = "ready"
        self.detail = ""
        self.png = ""
        self.task = None
        self.pin = asyncio.Queue(maxsize=1)
        self.stop = asyncio.Event()
        self.host = ""

    def show(self, state, detail=""):
        if (self.status, self.detail) != (state, detail):
            print("LOGIN", state, detail, flush=True)
        self.status, self.detail = state, detail

    async def login(self):
        self.show("loading")
        self.pin = asyncio.Queue(maxsize=1)
        qr = QrLoginManager(transport=CheckedTransport(bot_agent="LocalMediaTest/0.1"))
        try:
            session = await qr.start()
            buf = io.BytesIO()
            qrcode.make(session.qrcode_url, box_size=8, border=4).save(
                buf, format="PNG"
            )
            self.png = base64.b64encode(buf.getvalue()).decode()
            self.show("wait")
            errors = 0
            while time.time() - session.created_at < 295:
                try:
                    result = await qr.poll(session)
                    errors = 0
                except TransportError:
                    errors += 1
                    if errors > 2:
                        raise
                    await asyncio.sleep(2)
                    continue
                if result.credentials:
                    allowed(result.credentials.base_url)
                    await store().save("self", result.credentials)
                    self.show("saved")
                    return
                if result.already_connected:
                    self.show("bound")
                    return
                if result.status in (QrStatus.EXPIRED, QrStatus.VERIFY_CODE_BLOCKED):
                    self.show(
                        "expired" if result.status == QrStatus.EXPIRED else "blocked"
                    )
                    return
                if result.status == QrStatus.NEED_VERIFY_CODE:
                    self.show(
                        "pin",
                        "请核对数字后重新输入" if session.pending_verify_code else "",
                    )
                    code = await asyncio.wait_for(
                        self.pin.get(), max(1, 295 - (time.time() - session.created_at))
                    )
                    qr.submit_verify_code(session, code)
                    self.show("scanned")
                    continue
                if result.status in (QrStatus.SCANNED, QrStatus.SCANNED_REDIRECT):
                    self.show("scanned")
                await asyncio.sleep(1)
            self.show("expired")
        except (AuthenticationError, TimeoutError):
            self.show("expired")
        except Exception as e:
            self.show("error", explain(e))
        finally:
            self.png = ""
            await qr.aclose()

    async def handle(self, r):
        if (
            r.host != self.host
            or r.headers.get("Origin", "http://" + self.host) != "http://" + self.host
        ):
            raise web.HTTPForbidden()
        if r.method == "GET" and r.path == "/":
            out = web.Response(
                text=Path(__file__).with_name("login.html").read_text(),
                content_type="text/html",
            )
        else:
            if not secrets.compare_digest(r.headers.get("X-Local-Key", ""), self.key):
                raise web.HTTPForbidden()
            if (
                r.path == "/start"
                and r.method == "POST"
                and self.status in ("ready", "expired", "error")
            ):
                if self.task is None or self.task.done():
                    self.show("loading")
                    self.task = asyncio.create_task(self.login())
            elif r.path == "/pin" and r.method == "POST" and self.status == "pin":
                code = (await r.text()).strip()
                if not re.fullmatch("[0-9]{1,12}", code) or self.pin.full():
                    raise web.HTTPBadRequest()
                self.pin.put_nowait(code)
            elif r.path == "/cancel" and r.method == "POST":
                self.show("cancelled")
                self.stop.set()
            elif r.method != "GET" or r.path != "/status":
                raise web.HTTPNotFound()
            out = web.json_response(
                dict(
                    state=self.status,
                    detail=self.detail,
                    qr=self.png if self.status == "wait" else "",
                )
            )
        out.headers.update(
            {
                "Cache-Control": "no-store",
                "Referrer-Policy": "no-referrer",
                "X-Frame-Options": "DENY",
                "Content-Security-Policy": "default-src 'none'; base-uri 'none'; frame-ancestors 'none'; img-src data:; connect-src 'self'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; form-action 'none'",
            }
        )
        return out


async def main():
    os.umask(0o077)
    guard = lock()
    if await store().get("self"):
        print("LOGIN saved", flush=True)
        return
    panel = Panel()
    app = web.Application(client_max_size=64)
    app.router.add_route("*", "/{tail:.*}", panel.handle)
    runner = web.AppRunner(app, access_log=None)
    await runner.setup()
    site = web.TCPSite(runner, "127.0.0.1", 0)
    await site.start()
    panel.host = f"127.0.0.1:{runner.addresses[0][1]}"
    print("http://" + panel.host + "/#" + panel.key, flush=True)
    try:
        async with asyncio.timeout(1800):
            while not panel.stop.is_set() and panel.status not in (
                "saved",
                "bound",
                "blocked",
            ):
                await asyncio.sleep(0.5)
            await asyncio.sleep(4)
    except TimeoutError:
        pass
    finally:
        if panel.task:
            panel.task.cancel()
            await asyncio.gather(panel.task, return_exceptions=True)
        await runner.cleanup()
        guard.close()


if __name__ == "__main__":
    asyncio.run(main())
