"""Private account state and checked Weixin server responses."""

import fcntl
import hashlib
import os
import tempfile
from pathlib import Path
from urllib.parse import urlsplit

from weixin_ilink_client.errors import ApiError, HttpError, ProtocolError
from weixin_ilink_client.protocol import IlinkTransport
from weixin_ilink_client.state import JsonCredentialStore


def root():
    configured = os.getenv("BOT_STATE_DIR")
    if configured:
        d = Path(configured).expanduser()
    else:
        # The same local owner credentials, cursor and exclusive lock as the PoC.
        anchor = Path(__file__).resolve().parent.parent / "weixin-poc"
        tag = hashlib.sha256(str(anchor).encode()).hexdigest()[:16]
        d = Path(tempfile.gettempdir()) / f"weixin-poc-{os.getuid()}-{tag}"
    d.mkdir(mode=0o700, parents=True, exist_ok=True)
    if d.is_symlink() or d.stat().st_uid != os.getuid() or d.stat().st_mode & 0o077:
        raise PermissionError("BOT_STATE_DIR must be owned by you with mode 0700")
    return d


def lock():
    f = (root() / "session.lock").open("a")
    try:
        fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        f.close()
        raise
    return f


def session_busy():
    try:
        with (root() / "session.lock").open("rb") as guard:
            fcntl.flock(guard, fcntl.LOCK_SH | fcntl.LOCK_NB)
    except FileNotFoundError:
        return False
    except BlockingIOError:
        return True
    return False


def store():
    return JsonCredentialStore(root() / "credentials.json")


def allowed(url, *, cdn=False):
    u = urlsplit(url)
    host = u.hostname or ""
    zones = ("weixin.qq.com", "weixin.qq.com.cn", "wechat.com")
    if (
        u.scheme != "https"
        or u.port not in (443, None)
        or u.username is not None
        or not any(host.endswith("." + zone) or host == zone for zone in zones)
        or (not cdn and (u.path not in ("", "/") or u.query or u.fragment))
    ):
        raise ProtocolError("Unexpected endpoint")


def explain(e):
    if isinstance(e, ApiError):
        return f"{e.operation} ret={e.code}"
    if isinstance(e, HttpError):
        return f"{e.operation} HTTP {e.status_code}"
    return type(e).__name__


class CheckedTransport(IlinkTransport):
    received_updates_response = False

    async def _request_json(self, method, base_url, endpoint, **kw):
        allowed(base_url)
        data = await super()._request_json(method, base_url, endpoint, **kw)
        op = kw["operation"]
        for name in ("ret", "errcode"):
            code = data.get(name, 0)
            if str(code) != "0":
                if not str(code).lstrip("-").isdigit():
                    raise ProtocolError("Malformed result")
                raise ApiError(int(code), op, "")
        if (
            op == "get_qrcode_status"
            and data.get("status") == "confirmed_but_need_verifycode"
        ):
            data["status"] = "need_verifycode"
        if op == "sendmessage":
            mid = data.get("message_id") or data.get("msg_id")
            if not mid or str(mid).strip() in {"", "0"}:
                raise Unconfirmed("No server message ID")
        if op == "getupdates":
            self.received_updates_response = True
        return data

    async def upload_cdn(self, url, ciphertext):
        allowed(url, cdn=True)
        return await super().upload_cdn(url, ciphertext)


class Unconfirmed(ProtocolError):
    pass
