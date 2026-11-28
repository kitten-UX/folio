"""Local-only FastAPI server for the forum.

Security model:
* binds to 127.0.0.1 (uvicorn is started with that host, never 0.0.0.0)
* every /api call needs a random access token (header, never a cookie);
  the browser receives it from the URL printed at startup
* state-changing calls additionally need a per-session CSRF token and pass
  an Origin/Sec-Fetch-Site check
* private keys stay in the core Vault; the API never returns seeds or
  mnemonics except the one-time creation response
"""

from __future__ import annotations

import hmac
import logging
import os
import re
import secrets
import time
from contextlib import asynccontextmanager
from pathlib import Path
from urllib.parse import urlparse

from fastapi import APIRouter, Depends, FastAPI, Header, HTTPException, Request, Response
from fastapi.responses import FileResponse, JSONResponse
from pydantic import BaseModel, Field

from core.config import Paths
from core.errors import ForumError, IdentityExistsError, LockedError, ValidationError
from core.identity import fingerprint, identicon_svg, pubkey_from_address
from core.keystore import read_keystore_meta
from core.node import ForumNode

log = logging.getLogger("forum.server")
ROOT = Path(__file__).resolve().parents[1]
WEB_DIR = ROOT / "web"
MAX_BODY_BYTES = 120_000
MAX_SESSIONS = 32
LOOPBACK = {"127.0.0.1", "localhost", "::1"}
ERROR_MESSAGES = {
    "bad_password": "密码错误或 keystore 损坏",
    "no_identity": "尚未创建身份",
    "too_large": "内容长度超过限制",
    "bad_parent": "内嵌父帖无效或缺失",
    "not_author": "只能删除自己的内容",
    "bad_address": "地址格式不正确",
    "bad_checksum": "助记词校验失败",
    "unknown_word": "助记词包含未知词",
    "bad_word_count": "助记词必须是 12 或 24 词（或 24/48 个双字汉字）",
    "weak_password": "密码至少 8 位",
    "timeout": "没有在限定时间内找到靓号，请换短一点的后缀",
    "not_found": "本地没有该事件",
    "parent_missing": "父帖尚未同步到本地",
    "parent_deleted": "父帖已被删除",
    "empty": "内容不能为空",
}
SECURITY_HEADERS = {
    "Content-Security-Policy": (
        "default-src 'self'; img-src 'self' data:; style-src 'self' 'unsafe-inline'; "
        "script-src 'self'; connect-src 'self'; base-uri 'none'; form-action 'none'; "
        "frame-ancestors 'none'"
    ),
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
    "X-Frame-Options": "DENY",
}


def load_token(paths: Paths) -> str:
    env = os.environ.get("FORUM_TOKEN", "").strip()
    if env:
        if len(env) < 16:
            raise RuntimeError("FORUM_TOKEN must be at least 16 characters")
        return env
    if paths.token.exists():
        token = paths.token.read_text("utf-8").strip()
        if len(token) >= 16:
            return token
    token = secrets.token_urlsafe(32)
    fd = os.open(paths.token, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        fh.write(token)
    os.chmod(paths.token, 0o600)
    return token


def _is_loopback_origin(origin: str | None) -> bool:
    if not origin:
        return True
    host = urlparse(origin).hostname
    return host in LOOPBACK


class CreateIdentityIn(BaseModel):
    password: str = Field(default="", max_length=200)
    words: int = Field(default=12, ge=12, le=24)
    fmt: str = Field(default="words", pattern="^(words|pair)$")
    vanity_suffix: str = Field(default="", max_length=6)
    max_seconds: int = Field(default=30, ge=5, le=600)


class ImportIdentityIn(BaseModel):
    mnemonic: str = Field(min_length=12, max_length=1000)
    password: str = Field(default="", max_length=200)


class PasswordIn(BaseModel):
    password: str = Field(default="", max_length=200)


class ContentIn(BaseModel):
    title: str = Field(default="", max_length=30)
    content: str = Field(min_length=0, max_length=20000)


class ReplyIn(BaseModel):
    parent_id: str = Field(min_length=64, max_length=64)
    content: str = Field(min_length=0, max_length=20000)


class IdIn(BaseModel):
    id: str = Field(min_length=64, max_length=64)


class PinIn(BaseModel):
    id: str = Field(min_length=64, max_length=64)
    pinned: bool = True


class LimitIn(BaseModel):
    limit: int = Field(default=20, ge=1, le=100)


class AccountIn(BaseModel):
    name: str = Field(min_length=1, max_length=24)


class FeatureIn(BaseModel):
    id: str = Field(min_length=64, max_length=64)
    featured: bool = True


class NoteIn(BaseModel):
    address: str = Field(min_length=52, max_length=52)
    note: str = Field(default="", max_length=500)


class ProtectIn(BaseModel):
    id: str = Field(min_length=64, max_length=64)
    host: str = Field(default="", max_length=200)
    port: int = Field(default=7700, ge=1, le=65535)
    key: str = Field(default="", max_length=500)


class SettingsIn(BaseModel):
    model_config = {"extra": "forbid"}
    max_content_chars: int | None = None
    cache_max_events: int | None = None
    cache_max_mb: int | None = None
    relay_urls: list[str] | None = None
    follow: list[str] | None = None
    blacklist: list[str] | None = None
    keywords: list[str] | None = None
    vault_timeout: int | None = None
    rebroadcast_per_sec: float | None = None
    ai_filter_enabled: bool | None = None
    ai_filter_endpoint: str | None = None
    ai_filter_model: str | None = None
    ai_filter_api_key: str | None = None
    node_name: str | None = None
    protect_servers: list[dict] | None = None
    auto_protect_enabled: bool | None = None
    auto_protect_interval_minutes: int | None = None


class ReportIn(BaseModel):
    target_id: str = Field(min_length=64, max_length=64)
    reason: str = Field(min_length=1, max_length=500)


def create_app(home: Path | str | None = None, token: str | None = None) -> FastAPI:
    paths = Paths(home).ensure()
    accounts_dir = paths.home / "accounts"
    accounts_dir.mkdir(exist_ok=True)
    node = ForumNode(home=paths.home)
    access_token = token or load_token(paths)
    sessions: dict[str, dict] = {}

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        yield
        node.close()

    app = FastAPI(title="forum", docs_url=None, redoc_url=None, openapi_url=None, lifespan=lifespan)
    app.state.node = node
    app.state.token = access_token
    app.state.paths = paths
    app.state.sessions = sessions

    # ------------------------------------------------------------- middleware
    @app.middleware("http")
    async def guard(request: Request, call_next):
        if request.method in {"POST", "PUT", "PATCH", "DELETE"}:
            length = request.headers.get("content-length")
            if length:
                try:
                    if int(length) > MAX_BODY_BYTES:
                        return JSONResponse({"detail": "请求体过大"}, status_code=413)
                except ValueError:
                    pass
        response = await call_next(request)
        for key, value in SECURITY_HEADERS.items():
            response.headers.setdefault(key, value)
        if request.url.path.startswith("/api/"):
            response.headers["Cache-Control"] = "no-store"
        return response

    # ------------------------------------------------------------------ auth
    def require_token(request: Request, x_forum_token: str = Header(default="")) -> None:
        supplied = x_forum_token or ""
        if not hmac.compare_digest(supplied, request.app.state.token):
            raise HTTPException(status_code=401, detail="访问令牌无效")

    def require_csrf(
        request: Request,
        _: None = Depends(require_token),
        x_csrf_token: str = Header(default=""),
    ) -> None:
        if not _is_loopback_origin(request.headers.get("origin")):
            raise HTTPException(status_code=403, detail="来源不被允许")
        if request.headers.get("sec-fetch-site") == "cross-site":
            raise HTTPException(status_code=403, detail="跨站请求被拒绝")
        sid = request.cookies.get("forum_sid", "")
        session = request.app.state.sessions.get(sid)
        if not session or not hmac.compare_digest(x_csrf_token or "", session["csrf"]):
            raise HTTPException(status_code=403, detail="CSRF 校验失败")
        if time.time() - session["created"] > 12 * 3600:
            request.app.state.sessions.pop(sid, None)
            raise HTTPException(status_code=403, detail="会话已过期，请刷新页面")

    api = APIRouter(prefix="/api", dependencies=[Depends(require_token)])

    # ------------------------------------------------------------- exceptions
    @app.exception_handler(LockedError)
    async def _locked(_request: Request, _exc: LockedError):
        return JSONResponse({"detail": "身份已锁定，请先解锁", "code": "locked"}, status_code=423)

    @app.exception_handler(ValidationError)
    async def _invalid(_request: Request, exc: ValidationError):
        status = 401 if exc.code == "bad_password" else 400
        # timeout 的原始消息带尝试次数/速率，比通用文案更有诊断价值。
        detail = str(exc) if exc.code == "timeout" else ERROR_MESSAGES.get(exc.code, str(exc))
        return JSONResponse(
            {"detail": detail, "code": exc.code},
            status_code=status,
        )

    @app.exception_handler(IdentityExistsError)
    async def _exists(_request: Request, exc: IdentityExistsError):
        return JSONResponse({"detail": str(exc), "code": "identity_exists"}, status_code=409)

    @app.exception_handler(ForumError)
    async def _forum_error(_request: Request, exc: ForumError):
        return JSONResponse({"detail": str(exc)}, status_code=400)

    # ------------------------------------------------------------------ core
    @api.post("/session")
    def create_session(request: Request, response: Response):
        now = int(time.time())
        for sid, session in list(request.app.state.sessions.items()):
            if now - session["created"] > 12 * 3600:
                request.app.state.sessions.pop(sid, None)
        if len(request.app.state.sessions) > MAX_SESSIONS:
            request.app.state.sessions.clear()
        sid = secrets.token_hex(16)
        csrf = secrets.token_hex(24)
        request.app.state.sessions[sid] = {"csrf": csrf, "created": now}
        response.set_cookie(
            "forum_sid", sid, httponly=True, samesite="strict", path="/", max_age=12 * 3600
        )
        return {"csrf": csrf}

    @api.get("/status")
    def status():
        return node.status()

    def _account_home(name: str) -> Path:
        if name == "default":
            return paths.home
        if not re.fullmatch(r"[A-Za-z0-9_-]{1,24}", name):
            raise HTTPException(status_code=400, detail="账号名只能使用字母、数字、_、-")
        return accounts_dir / name

    def _account_info(name: str, home: Path) -> dict:
        info = {
            "name": name,
            "current": home.resolve() == node.paths.home.resolve(),
            "has_identity": False,
            "address": "",
            "fingerprint": "",
            "identicon": "",
        }
        try:
            meta = read_keystore_meta(home / "keystore.json")
            info.update(
                {
                    "has_identity": True,
                    "address": meta["address"],
                    "fingerprint": fingerprint(meta["address"]),
                    "identicon": identicon_svg(meta["pubkey"]),
                }
            )
        except Exception:
            pass
        return info

    @api.get("/accounts")
    def accounts():
        items = [_account_info("default", paths.home)]
        if accounts_dir.is_dir():
            for child in sorted(accounts_dir.iterdir()):
                if child.is_dir() and re.fullmatch(r"[A-Za-z0-9_-]{1,24}", child.name):
                    items.append(_account_info(child.name, child))
        return {"accounts": items}

    @api.post("/accounts/switch", dependencies=[Depends(require_csrf)])
    def switch_account(payload: AccountIn):
        nonlocal node
        target = _account_home(payload.name)
        target.mkdir(parents=True, exist_ok=True)
        try:
            os.chmod(target, 0o700)
        except OSError:
            pass
        if target.resolve() == node.paths.home.resolve():
            return {"name": payload.name, "status": node.status()}
        node.close()
        node = ForumNode(home=target)
        app.state.node = node
        return {"name": payload.name, "status": node.status()}

    @api.post("/identity", dependencies=[Depends(require_csrf)])
    def create_identity(payload: CreateIdentityIn):
        if node.identity():
            raise HTTPException(status_code=409, detail="已存在身份")
        if payload.words not in (12, 24):
            raise HTTPException(status_code=400, detail="助记词只能是 12 或 24 词")
        result = node.create_identity(
            payload.password,
            words=payload.words,
            vanity_suffix=payload.vanity_suffix,
            max_seconds=payload.max_seconds,
            fmt=payload.fmt,
        )
        return result

    @api.post("/identity/import", dependencies=[Depends(require_csrf)])
    def import_identity(payload: ImportIdentityIn):
        if node.identity():
            raise HTTPException(status_code=409, detail="已存在身份")
        return node.import_identity(payload.mnemonic, payload.password)

    @api.post("/unlock", dependencies=[Depends(require_csrf)])
    def unlock(payload: PasswordIn):
        meta = node.unlock(payload.password)
        return {
            **meta,
            "fingerprint": fingerprint(meta["address"]),
        }

    @api.post("/lock", dependencies=[Depends(require_csrf)])
    def lock():
        node.lock()
        return {"locked": True}

    @api.get("/feed")
    def feed(limit: int = 50, offset: int = 0):
        limit = max(1, min(100, limit))
        offset = max(0, min(5000, offset))
        return {"events": node.feed(limit, offset), "stats": node.store.stats()}

    @api.get("/pinned")
    def pinned():
        return {"events": node.pinned_events()}

    @api.get("/thread/{event_id}")
    def thread(event_id: str):
        if len(event_id) != 64:
            raise HTTPException(status_code=400, detail="无效的事件 id")
        data = node.thread(event_id)
        if data is None:
            raise HTTPException(status_code=404, detail="本地没有该事件")
        return data

    @api.post("/post", dependencies=[Depends(require_csrf)])
    def post(payload: ContentIn):
        if not payload.content.strip():
            raise HTTPException(status_code=400, detail="内容不能为空")
        return node.post(payload.content, payload.title)

    @api.post("/reply", dependencies=[Depends(require_csrf)])
    def reply(payload: ReplyIn):
        if not payload.content.strip():
            raise HTTPException(status_code=400, detail="内容不能为空")
        return node.reply(payload.parent_id, payload.content)

    @api.post("/delete", dependencies=[Depends(require_csrf)])
    def delete(payload: IdIn):
        return node.delete(payload.id)

    @api.post("/pin", dependencies=[Depends(require_csrf)])
    def pin(payload: PinIn):
        if payload.pinned:
            ok = node.pin(payload.id)
        else:
            ok = node.unpin(payload.id)
        if not ok:
            raise HTTPException(status_code=404, detail="本地没有该事件")
        return {"pinned": payload.pinned}

    @api.get("/me")
    def me():
        meta = node.identity()
        if not meta:
            raise HTTPException(status_code=404, detail="尚未创建身份")
        return node.profile(meta["address"])

    @api.get("/profile/{address}")
    def profile(address: str):
        return node.profile(address)

    @api.post("/feature", dependencies=[Depends(require_csrf)])
    def feature(payload: FeatureIn):
        return node.feature_event(payload.id, unfeature=not payload.featured)

    @api.post("/note", dependencies=[Depends(require_csrf)])
    def note(payload: NoteIn):
        return node.set_note(payload.address, payload.note)

    @api.post("/protect", dependencies=[Depends(require_csrf)])
    def protect(payload: ProtectIn):
        server = {
            "host": payload.host or "56.10.14.116",
            "port": payload.port,
            "key": payload.key,
        }
        return node.protect_event(payload.id, server)

    @api.post("/protect/local", dependencies=[Depends(require_csrf)])
    def protect_local():
        return node.protect_local(100)

    @api.post("/pull", dependencies=[Depends(require_csrf)])
    def pull(payload: LimitIn):
        return node.pull(payload.limit)

    @api.post("/refresh", dependencies=[Depends(require_csrf)])
    def refresh(payload: LimitIn):
        return node.refresh(payload.limit)

    @api.get("/keepalive")
    def keepalive(ids: str = ""):
        wanted = [item for item in ids.split(",") if item][:50]
        return node.keepalive(wanted or None)

    @api.get("/network")
    def network():
        return node.network_status()

    @api.post("/relays/discover", dependencies=[Depends(require_csrf)])
    def discover_relays():
        return {"relays": node.discover_relays()}

    @api.get("/vanity/benchmark")
    def vanity_benchmark(suffix: str = ""):
        """本机搜索速率 + 按后缀估算期望尝试次数与耗时。"""
        from core.errors import ValidationError as _VE
        from core.vanity import benchmark, normalize_suffix

        per_attempt = benchmark(128)
        result = {"attempts_per_sec": round(1 / per_attempt, 1)}
        if suffix.strip():
            try:
                wanted = normalize_suffix(suffix)
            except _VE:
                return result
            result["expected_attempts"] = 2 * 32 ** (len(wanted) - 1)
            result["estimated_seconds"] = round(
                result["expected_attempts"] / result["attempts_per_sec"], 1
            )
        return result

    @api.post("/report", dependencies=[Depends(require_csrf)])
    def report(payload: ReportIn):
        return node.report(payload.target_id, payload.reason)

    @api.get("/settings")
    def get_settings():
        return node.public_settings()

    @api.post("/settings", dependencies=[Depends(require_csrf)])
    def set_settings(payload: SettingsIn):
        patch = payload.model_dump(exclude_none=True)
        if patch.get("ai_filter_api_key") == "***":
            patch.pop("ai_filter_api_key")
        for key in ("follow", "blacklist"):
            if key in patch:
                normalized = []
                for value in patch[key][:200]:
                    if not isinstance(value, str):
                        continue
                    value = value.strip()
                    if len(value) == 52:
                        normalized.append(pubkey_from_address(value).hex())
                    elif len(value) == 64 and all(ch in "0123456789abcdef" for ch in value):
                        normalized.append(value)
                    else:
                        raise HTTPException(status_code=400, detail=f"{key} 中有无效地址")
                patch[key] = normalized
        return node.update_settings(patch)

    @api.post("/filter-list", dependencies=[Depends(require_csrf)])
    def install_filter_list(payload: dict):
        if not isinstance(payload, dict):
            raise HTTPException(status_code=400, detail="过滤列表必须是 JSON 对象")
        return node.install_filter_list(payload)

    # ------------------------------------------------------------------ static
    @app.get("/")
    def index():
        target = WEB_DIR / "index.html"
        if not target.exists():
            raise HTTPException(status_code=500, detail="web/index.html 缺失")
        return FileResponse(target, headers={"Cache-Control": "no-store"})

    @app.get("/assets/{path:path}")
    def assets(path: str):
        base = (WEB_DIR / "assets").resolve()
        target = (base / path).resolve()
        if base != target and base not in target.parents:
            raise HTTPException(status_code=404)
        if not target.is_file():
            raise HTTPException(status_code=404)
        return FileResponse(target, headers={"Cache-Control": "no-cache"})

    @app.get("/favicon.ico")
    def favicon():
        return Response(status_code=204)

    app.include_router(api)
    return app
