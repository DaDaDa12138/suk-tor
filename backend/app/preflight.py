"""Read-only subscription preflight.

One bounded request, explicit URL/IP validation on every hop, no DB writes,
no qBittorrent calls, no title or URL echoed back. Used by the source wizard
and the "test" action so an unverified feed can be inspected before saving.
"""

from __future__ import annotations

import asyncio
import ipaddress
import json
import socket
import time
from typing import Any
from urllib.parse import urljoin, urlsplit, urlunsplit

import httpx

from . import feedparse, redact, settings_store

MAX_BYTES = 2 * 1024 * 1024
MAX_REDIRECTS = 3
TIMEOUT = 10.0
_COOLDOWN: dict[str, float] = {}
_HOST_LOCK = asyncio.Lock()
_CODE_RE = None


class PreflightError(RuntimeError):
    def __init__(self, code: str, message: str, *, status: int | None = None,
                 retry_after: int = 0) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.status = status
        self.retry_after = retry_after


def _allow_hosts() -> set[str]:
    raw = settings_store.get("feed.allow_hosts") or []
    if isinstance(raw, str):
        raw = raw.split(",")
    return {str(h).strip().lower() for h in raw if str(h).strip()}


def _check_ip(ip: str, host: str) -> None:
    addr = ipaddress.ip_address(ip)
    if getattr(addr, "ipv4_mapped", None):
        addr = addr.ipv4_mapped
    if (addr.is_private or addr.is_loopback or addr.is_link_local or addr.is_multicast
            or addr.is_reserved or addr.is_unspecified):
        if host.lower() not in _allow_hosts():
            raise PreflightError("blocked_address", "目标地址指向内网、回环、链路本地或保留地址，已拒绝访问")


def validate_url(url: str) -> tuple[str, str, int, str, str]:
    """Validate scheme/host/port and resolve once. Returns (url, host, port, ip, path)."""
    value = (url or "").strip()
    if not value or len(value) > 2048:
        raise PreflightError("invalid_url", "订阅地址为空或过长")
    try:
        parts = urlsplit(value)
    except ValueError as exc:
        raise PreflightError("invalid_url", "订阅地址格式无法解析") from exc
    if parts.scheme not in ("http", "https"):
        raise PreflightError("invalid_scheme", "只支持 http:// 或 https:// 订阅地址")
    if parts.username or parts.password:
        raise PreflightError("credentials_in_url", "订阅地址不能内嵌用户名或密码")
    host = (parts.hostname or "").strip().lower()
    if not host:
        raise PreflightError("invalid_url", "订阅地址缺少主机名")
    try:
        ipaddress.ip_address(host)
    except ValueError:
        if ":" in host:
            raise PreflightError("invalid_url", "订阅地址主机名格式异常")
    try:
        port = parts.port or (443 if parts.scheme == "https" else 80)
    except ValueError as exc:
        raise PreflightError("invalid_port", "订阅地址端口无效") from exc
    if port not in (80, 443) and host not in _allow_hosts():
        raise PreflightError("blocked_port", "只允许 80/443 端口；自建服务需先加入允许列表")
    if host in ("localhost", "localhost.localdomain"):
        if host not in _allow_hosts():
            raise PreflightError("blocked_address", "不允许访问本机地址")
    try:
        infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    except OSError as exc:
        raise PreflightError("dns_error", "域名解析失败") from exc
    ips = list(dict.fromkeys(str(info[4][0]) for info in infos))
    if not ips:
        raise PreflightError("dns_error", "域名解析失败")
    for ip in ips:
        _check_ip(ip, host)
    path = parts.path or "/"
    if parts.query:
        path += "?" + parts.query
    return value, host, port, ips[0], path


def _connect_url(scheme: str, ip: str, port: int, path: str) -> str:
    host_part = f"[{ip}]" if ":" in ip else ip
    default = 443 if scheme == "https" else 80
    netloc = host_part if port == default else f"{host_part}:{port}"
    return f"{scheme}://{netloc}{path}"


async def _fetch_bounded(url: str) -> tuple[bytes, str, str]:
    """One bounded GET. Redirects are followed only after validating each hop.

    The connection is made to the already-validated IP, with Host and TLS SNI
    set to the original hostname, so a second DNS answer cannot swap targets.
    """
    current = url
    redirects = 0
    for _ in range(MAX_REDIRECTS + 1):
        original, host, port, ip, path = validate_url(current)
        scheme = urlsplit(original).scheme
        headers = {"Host": host if port in (80, 443) else f"{host}:{port}",
                   "User-Agent": "SukTor-preflight/1.0", "Accept": "application/rss+xml, application/atom+xml, application/xml, text/xml;q=0.9, */*;q=0.1"}
        extensions = {"sni_hostname": host} if scheme == "https" else {}
        try:
            async with httpx.AsyncClient(timeout=TIMEOUT, follow_redirects=False, trust_env=False) as client:
                async with client.stream("GET", _connect_url(scheme, ip, port, path), headers=headers,
                                         extensions=extensions) as resp:
                    status = resp.status_code
                    if status in (301, 302, 303, 307, 308):
                        location = resp.headers.get("location") or ""
                        if not location:
                            raise PreflightError("redirect_invalid", "来源返回了没有目标地址的重定向")
                        if redirects >= MAX_REDIRECTS:
                            raise PreflightError("redirect_limit", "重定向次数超过上限")
                        redirects += 1
                        current = urljoin(original, location)
                        # Validate before any network access to the next hop.
                        validate_url(current)
                        continue
                    if status in (401, 403):
                        raise PreflightError("access_restricted", "来源要求登录或拒绝访问，未绕过访问限制", status=status, retry_after=300)
                    if status == 429:
                        retry = 60
                        try:
                            retry = max(1, min(3600, int(resp.headers.get("retry-after") or 60)))
                        except ValueError:
                            pass
                        raise PreflightError("rate_limited", "来源限流，请稍后再试", status=429, retry_after=retry)
                    if status == 451:
                        raise PreflightError("access_restricted", "来源因地区或政策限制不可访问", status=451, retry_after=3600)
                    if status >= 400:
                        raise PreflightError("http_error", f"来源返回 HTTP {status}", status=status)
                    length = resp.headers.get("content-length")
                    if length and length.isdigit() and int(length) > MAX_BYTES:
                        raise PreflightError("too_large", "订阅响应超过 2 MiB 上限")
                    chunks: list[bytes] = []
                    size = 0
                    async for chunk in resp.aiter_bytes():
                        size += len(chunk)
                        if size > MAX_BYTES:
                            raise PreflightError("too_large", "订阅响应超过 2 MiB 上限")
                        chunks.append(chunk)
                    return b"".join(chunks), resp.headers.get("content-type") or "", original
        except PreflightError:
            raise
        except httpx.TimeoutException as exc:
            raise PreflightError("timeout", "请求超时") from exc
        except httpx.HTTPError as exc:
            raise PreflightError("network_error", "连接失败") from exc
    raise PreflightError("redirect_limit", "重定向次数超过上限")


def _classify(result: feedparse.ParseResult) -> tuple[str, bool, bool]:
    """Return (status, readable, has_candidates) without touching stored data."""
    if result.kind in ("parse_error", "html", "unsupported_format"):
        return "format_error", False, False
    valid_hash = sum(1 for i in result.items if str(i.get("infohash") or ""))
    legal_magnet = sum(1 for i in result.items if str(i.get("magnet") or "").startswith("magnet:"))
    size_known = sum(1 for i in result.items if int(i.get("size_bytes") or 0) > 0)
    has_candidates = bool(result.items) and valid_hash > 0 and (size_known > 0 or legal_magnet > 0)
    if result.entries == 0:
        return "empty", True, False
    if result.kind == "metadata_only" or (valid_hash == 0 and legal_magnet == 0):
        return "metadata_only", True, False
    if result.kind == "partial" or (valid_hash > 0 and size_known < valid_hash):
        return "partial", True, has_candidates
    return "readable", True, has_candidates


async def preflight(payload: dict[str, Any], *, source_id: int | None = None) -> dict[str, Any]:
    """Inspect a generic RSS/Atom/Torznab source without saving or fetching business data."""
    kind = str(payload.get("kind") or "rss").strip()
    url = str(payload.get("url") or "").strip()
    if kind not in ("rss", "nyaa"):
        return {
            "ok": False, "status": "unsupported", "code": "unsupported_kind",
            "error": "该来源类型使用专用接口，不支持只读订阅预检；后台抓取逻辑未变，请在保存后由正式采集流程验证。",
            "readable": False, "has_candidates": False,
            "counts": {"entries": 0, "valid_hash": 0, "legal_magnet": 0, "trusted_size": 0, "code": 0},
        }
    try:
        original, host, _port, _ip, _path = validate_url(url)
    except PreflightError as exc:
        return {"ok": False, "status": "rejected", "code": exc.code, "error": exc.message,
                "readable": False, "has_candidates": False}
    now = time.time()
    async with _HOST_LOCK:
        until = _COOLDOWN.get(host, 0.0)
        if until > now:
            return {"ok": False, "status": "rate_limited", "code": "cooldown",
                    "error": "同一来源刚刚检查过，请稍后再试", "retry_after": int(until - now) + 1,
                    "readable": False, "has_candidates": False}
        _COOLDOWN[host] = now + 5.0
    try:
        body, ctype, _final = await _fetch_bounded(url)
    except PreflightError as exc:
        if exc.code in ("rate_limited", "access_restricted"):
            async with _HOST_LOCK:
                _COOLDOWN[host] = time.time() + max(5, min(exc.retry_after or 60, 3600))
        return {"ok": False, "status": "rate_limited" if exc.code == "rate_limited" else
                ("access_restricted" if exc.code == "access_restricted" else "failed"),
                "code": exc.code, "error": redact.sanitize_error(exc.message, 200),
                "retry_after": int(exc.retry_after or 0), "readable": False, "has_candidates": False}
    result = feedparse.parse_feed(body, ctype)
    status, readable, has_candidates = _classify(result)
    items = result.items
    valid_hash = sum(1 for i in items if str(i.get("infohash") or ""))
    legal_magnet = sum(1 for i in items if str(i.get("magnet") or "").startswith("magnet:"))
    size_known = sum(1 for i in items if int(i.get("size_bytes") or 0) > 0)
    code_known = 0
    try:
        from .numbering import parse_code
        for item in items:
            if parse_code(str(item.get("title") or "")):
                code_known += 1
    except Exception:  # noqa: BLE001 - capability counting only
        pass
    time_trusted = sum(1 for i in items if str(i.get("time_kind") or "") == "source_published")
    return {
        "ok": status in ("readable", "partial", "metadata_only", "empty"),
        "status": status,
        "readable": readable,
        "has_candidates": has_candidates,
        "root": result.root, "version": result.version, "encoding": result.encoding,
        "truncated": bool(result.truncated),
        "counts": {
            "entries": result.entries,
            "parsed_items": len(items),
            "valid_hash": valid_hash,
            "legal_magnet": legal_magnet,
            "trusted_size": size_known,
            "code": code_known,
            "seeders_known": sum(1 for i in items if int(i.get("seeders") or 0) > 0),
            "publish_time_trusted": time_trusted,
        },
        "missing_fields": {k: int(v) for k, v in (result.missing_fields or {}).items()},
        "conflicts": {k: int(v) for k, v in (result.conflicts or {}).items()},
        "message": redact.sanitize_error(result.message, 160) if result.message else "",
    }
