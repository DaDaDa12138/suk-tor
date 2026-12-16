"""登录 / 会话。

公网部署后必须挡住陌生人：首次启动会创建默认账号 ``admin`` / ``adminadmin``，
并在 settings 里持久化 ``auth.setup_required=True``；登录后必须先通过
``POST /api/auth/setup`` 设置新的用户名和密码才能访问其他接口（改密会递增
``auth.session_epoch``，旧 cookie 立刻失效）。旧安装如果已经改过密码，
升级时不会被强制改密，避免锁死存量用户。

会话本身是无状态签名串（``base64(payload).hmac``），不落库、不占内存；签名密钥
由 ``data/secret.key`` 派生，所以备份/迁移时只要这个文件跟着走，登录态就还在。

为什么还留着 ``auth.token``：脚本/监控想直接打 API 时，塞一个固定口令比走登录
流程方便；只接受 ``X-Suk-Token`` 请求头或 ``Authorization: Bearer``，不接受
URL 查询参数，避免口令落进访问日志/Referer。
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import ipaddress
import json
import logging
import secrets
import time
from typing import Any

from fastapi import Request
from fastapi.responses import JSONResponse

from . import config, settings_store

logger = logging.getLogger(__name__)

SESSION_COOKIE = "suk_session"
SESSION_TTL = 30 * 86400
PBKDF2_ROUNDS = 200_000
DEFAULT_USERNAME = "admin"
DEFAULT_PASSWORD = "adminadmin"

# 健康检查必须免鉴权：容器 HEALTHCHECK / systemd / 探活脚本都不会带 cookie
PUBLIC_PATHS = {
    "/api/health",
    "/api/auth",
    "/api/auth/login",
    "/api/auth/logout",
    # 首屏合并请求：里面本来就带着 auth 状态，未登录时 settings 返回空对象。
    # 它必须免鉴权，否则前端连「要不要登录」都问不出来。
    "/api/bootstrap",
}

# 登录爆破保护：同一 IP 10 分钟内错 5 次，锁 60 秒
MAX_FAILS = 5
FAIL_WINDOW = 600
LOCK_SECONDS = 60
_fails: dict[str, list[float]] = {}


# ---------------------------------------------------------------- 口令哈希


def hash_password(password: str, *, rounds: int = PBKDF2_ROUNDS) -> str:
    salt = secrets.token_hex(16)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), bytes.fromhex(salt), rounds)
    return f"pbkdf2_sha256${rounds}${salt}${digest.hex()}"


def verify_password(password: str, stored: str) -> bool:
    try:
        algo, rounds, salt, digest = (stored or "").split("$", 3)
        if algo != "pbkdf2_sha256":
            return False
        calc = hashlib.pbkdf2_hmac(
            "sha256", password.encode("utf-8"), bytes.fromhex(salt), int(rounds)
        )
    except (ValueError, TypeError):
        return False
    return hmac.compare_digest(calc.hex(), digest)


def ensure_defaults() -> None:
    """首次启动写入默认账号，并持久化「是否必须完成首次安全设置」。

    迁移规则（``auth.setup_required`` 不存在时按存量密码判断）：
    - 本次新建默认密码，或密码哈希缺失 → 必须改；
    - 旧安装仍在使用默认密码 → 必须改；
    - 旧安装已经改过密码 → 不强制（升级后不会锁死存量用户）。
    已有 ``auth.setup_required`` 时原样保留，重启/备份恢复后状态一致。
    """
    data = settings_store.get_all()
    patch: dict[str, Any] = {}
    if not str(data.get("auth.username") or "").strip():
        patch["auth.username"] = DEFAULT_USERNAME
    password_hash = str(data.get("auth.password_hash") or "").strip()
    fresh_default = False
    if not password_hash:
        password_hash = hash_password(DEFAULT_PASSWORD)
        patch["auth.password_hash"] = password_hash
        fresh_default = True
    if "auth.enabled" not in data:
        patch["auth.enabled"] = True
    if fresh_default:
        # 没有可用密码哈希时必须强制设置，即使旧标记被写成 False
        patch["auth.setup_required"] = True
    elif "auth.setup_required" not in data:
        patch["auth.setup_required"] = bool(verify_password(DEFAULT_PASSWORD, password_hash))
    if patch:
        settings_store.set_many(patch)
    if fresh_default:
        # 只提示账号名，绝不把默认口令写进日志
        logger.warning(
            "auth: 已创建默认账号 %s，首次登录必须设置新用户名和密码", DEFAULT_USERNAME
        )


# ---------------------------------------------------------------- 会话


_SIGN_CACHE: tuple[tuple[int, int], bytes] | None = None


def _sign_key() -> bytes:
    global _SIGN_CACHE
    path = config.SECRET_PATH
    try:
        stat = path.stat()
        stamp = (stat.st_mtime_ns, stat.st_size)
    except FileNotFoundError:
        stamp = (-1, -1)
    if _SIGN_CACHE is not None and _SIGN_CACHE[0] == stamp:
        return _SIGN_CACHE[1]
    raw = path.read_bytes() if path.exists() else b"suk"
    key = hashlib.sha256(raw + b"suk.session.v1").digest()
    _SIGN_CACHE = (stamp, key)
    return key


def _b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).decode("ascii").rstrip("=")


def _unb64(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def issue_session(username: str) -> str:
    payload = {
        "u": username,
        "e": int(settings_store.get("auth.session_epoch", 0) or 0),
        "x": int(time.time()) + SESSION_TTL,
    }
    body = _b64(json.dumps(payload, separators=(",", ":")).encode())
    sig = hmac.new(_sign_key(), body.encode(), hashlib.sha256).hexdigest()[:40]
    return f"{body}.{sig}"


def session_username(token: str) -> str | None:
    if not token or "." not in token:
        return None
    body, _, sig = token.partition(".")
    expect = hmac.new(_sign_key(), body.encode(), hashlib.sha256).hexdigest()[:40]
    if not hmac.compare_digest(sig, expect):
        return None
    try:
        payload = json.loads(_unb64(body))
    except (ValueError, json.JSONDecodeError):
        return None
    if int(payload.get("x") or 0) < time.time():
        return None
    if int(payload.get("e") or 0) != int(settings_store.get("auth.session_epoch", 0) or 0):
        return None  # 改过密码：所有旧会话作废
    return str(payload.get("u") or "") or None


def configured_token() -> str:
    return str(settings_store.get("auth.token") or "").strip()


def required() -> bool:
    return bool(settings_store.get("auth.enabled", True))


def _truthy(value: Any) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return bool(value)
    return str(value or "").strip().lower() in ("1", "true", "yes", "on")


def setup_required() -> bool:
    """是否必须先完成首次安全设置；关闭登录时不强制。"""
    if not required():
        return False
    return _truthy(settings_store.get("auth.setup_required", False))


def _presented_token(request: Request) -> str:
    header = request.headers.get("x-suk-token")
    if header:
        return header.strip()
    auth = request.headers.get("authorization") or ""
    if auth.lower().startswith("bearer "):
        return auth[7:].strip()
    # 不再读取 ?token=：URL 会进访问日志/Referer，脚本请改用请求头
    return ""


def current_user(request: Request) -> str | None:
    """cookie 登录态优先；再退到固定口令（脚本用）。"""
    name = session_username(request.cookies.get(SESSION_COOKIE, ""))
    if name:
        return name
    token = _presented_token(request)
    expected = configured_token()
    if token and expected and hmac.compare_digest(token, expected):
        return "token"
    return None


def authenticated(request: Request) -> bool:
    if not required():
        return True
    return current_user(request) is not None


def check(request: Request) -> bool:
    return authenticated(request)


# ---------------------------------------------------------------- 登录限速


def _peer_host(request: Request) -> str:
    return request.client.host if request.client else ""


def _trust_proxy(request: Request) -> bool:
    """是否信任这个对端发来的 X-Forwarded-*。

    auto 只信任 loopback/私网：生产容器的对端是 OpenResty（172.x），成立；
    如果 8787 直接被公网访问，对端是公网 IP，伪造的 XFF 不会进限速键。
    """
    mode = str(settings_store.get("auth.trust_proxy", "auto") or "auto")
    if mode == "always":
        return True
    if mode == "never":
        return False
    host = _peer_host(request)
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        return host in ("localhost",)
    return ip.is_loopback or ip.is_private


def https_request(request: Request) -> bool:
    """给 set_cookie 用：反代后面的 HTTPS 也要判成安全连接。"""
    mode = str(settings_store.get("auth.cookie_secure", "auto") or "auto")
    if mode == "always":
        return True
    if mode == "never":
        return False
    if request.url.scheme == "https":
        return True
    if _trust_proxy(request):
        proto = (request.headers.get("x-forwarded-proto") or "").split(",")[0].strip().lower()
        if proto == "https":
            return True
    return False


def _client_key(request: Request) -> str:
    if _trust_proxy(request):
        forwarded = (request.headers.get("x-forwarded-for") or "").split(",")[0].strip()
        if forwarded:
            return forwarded
    return _peer_host(request) or "unknown"


def locked_for(request: Request) -> int:
    key = _client_key(request)
    now = time.time()
    hits = [t for t in _fails.get(key, []) if now - t < FAIL_WINDOW]
    _fails[key] = hits
    if len(hits) >= MAX_FAILS and now - hits[-1] < LOCK_SECONDS:
        return int(LOCK_SECONDS - (now - hits[-1])) + 1
    return 0


def note_failure(request: Request) -> None:
    key = _client_key(request)
    _fails.setdefault(key, []).append(time.time())


def note_success(request: Request) -> None:
    _fails.pop(_client_key(request), None)


def reset_limits() -> None:
    _fails.clear()


# ---------------------------------------------------------------- 中间件


# 首次安全设置完成前只放行这些接口：登录、登出、状态、首屏、健康检查和 setup 本身
SETUP_ALLOWED_PATHS = PUBLIC_PATHS | {"/api/auth/setup"}


async def guard(request: Request, call_next):
    path = request.url.path
    if not path.startswith("/api/"):
        return await call_next(request)
    if path in PUBLIC_PATHS:
        return await call_next(request)
    if not authenticated(request):
        return JSONResponse(
            status_code=401,
            content={"detail": "需要登录", "auth_required": True},
            headers={"WWW-Authenticate": "Cookie"},
        )
    if setup_required() and path not in SETUP_ALLOWED_PATHS:
        return JSONResponse(
            status_code=403,
            content={"detail": "请先完成首次安全设置", "setup_required": True},
        )
    return await call_next(request)
