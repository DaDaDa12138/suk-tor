"""Read-only subscription preflight.

One bounded request, explicit URL/IP validation on every hop, no DB writes,
no qBittorrent calls, no title or URL echoed back. Used by the source wizard
and the "test" action so an unverified feed can be inspected before saving.
"""

from __future__ import annotations

import asyncio
import hashlib
import ipaddress
import json
import socket
import time
from typing import Any
from urllib.parse import urljoin, urlsplit, urlunsplit

import httpx

from . import feedparse, redact, safefetch, settings_store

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


def validate_url(url: str) -> tuple[str, str, int, str, str]:
    """Synchronous validation helper (kept for callers/tests). Async transport
    re-resolves ALL addresses per hop via safefetch before access."""
    allowed = _allow_hosts()
    try:
        value = (url or "").strip()
        parts = urlsplit(value)
        host = (parts.hostname or "").strip().lower()
        port = parts.port or (443 if parts.scheme == "https" else 80)
        infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM) if host else []
        ips = list(dict.fromkeys(str(info[4][0]).split("%", 1)[0] for info in infos))
        return safefetch.validate(url, allowed, ips)
    except safefetch.SafeFetchError as exc:
        raise PreflightError(exc.code, exc.message, status=exc.status,
                             retry_after=exc.retry_after) from exc
    except (OSError, ValueError) as exc:
        raise PreflightError("dns_error", "域名解析失败") from exc


async def _fetch_bounded(url: str) -> tuple[bytes, str, str]:
    """Shared safe transport: pin validated IP, validate every redirect first."""
    try:
        return await safefetch.fetch(
            url, settings_getter=settings_store.get,
            user_agent="SukTor-preflight/1.0",
        )
    except safefetch.SafeFetchError as exc:
        raise PreflightError(exc.code, exc.message, status=exc.status,
                             retry_after=exc.retry_after) from exc


def _classify(result: feedparse.ParseResult) -> tuple[str, bool, bool]:
    """Return (status, readable, has_candidates) without touching stored data.

    has_candidates is TRUE only when the SAME entry carries a valid hash, a
    magnet whose BTIH matches that hash, a trusted declared payload size in
    [1 GiB, 10 GiB), and a recognized work code. Fields from different entries
    are never combined. Enclosure lengths/free text are not payload sizes.
    """
    if result.kind in ("parse_error", "html", "unsupported_format"):
        return "format_error", False, False
    if result.entries == 0:
        return "empty", True, False
    if result.kind == "metadata_only":
        return "metadata_only", True, False
    has_candidates = False
    try:
        from .numbering import parse_code
    except Exception:  # noqa: BLE001
        parse_code = None
    for item in result.items:
        h = str(item.get("infohash") or "").lower()
        if not (len(h) == 40 and all(c in "0123456789abcdef" for c in h)):
            continue
        magnet = str(item.get("magnet") or "")
        if not magnet.startswith("magnet:"):
            continue
        if feedparse._hash_from_magnet(magnet) != h:
            continue
        size = int(item.get("size_bytes") or 0)
        if not (1024 ** 3 <= size < 10 * 1024 ** 3):
            continue
        title = str(item.get("title") or "")
        if parse_code is None or not parse_code(title):
            continue
        has_candidates = True
        break
    valid_hash = sum(1 for i in result.items if str(i.get("infohash") or ""))
    if result.kind == "partial":
        return "partial", True, has_candidates
    if valid_hash == 0:
        return "metadata_only", True, False
    if not has_candidates:
        return "partial", True, False
    return "readable", True, True


def config_revision(payload: dict[str, Any]) -> str:
    """Stable fingerprint of the non-secret preflight inputs.

    URL normalization ignores scheme/host casing, default ports and fragments;
    params are limited to primitive values. Credentials never enter the hash.
    Any URL, protocol, scope or eligibility parameter change invalidates an old
    preflight result.
    """
    raw_url = str(payload.get("url") or "").strip()
    try:
        parts = urlsplit(raw_url)
        scheme = parts.scheme.lower()
        host = (parts.hostname or "").lower()
        port = parts.port
        if (scheme == "http" and port == 80) or (scheme == "https" and port == 443):
            port = None
        netloc = host + (f":{port}" if port else "")
        norm_url = urlunsplit((scheme, netloc, parts.path or "/", parts.query, ""))
    except ValueError:
        norm_url = raw_url
    raw_params = payload.get("params") if isinstance(payload.get("params"), dict) else {}
    params = {
        str(k): v for k, v in raw_params.items()
        if isinstance(v, (str, int, float, bool)) and str(k).lower() not in {"cookie", "token", "password", "authorization", "api_key"}
    }
    doc = {
        "url": norm_url,
        "kind": str(payload.get("kind") or "rss").strip().lower(),
        "params": params,
    }
    blob = json.dumps(doc, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()[:20]


async def preflight(payload: dict[str, Any], *, source_id: int | None = None) -> dict[str, Any]:
    """Inspect a generic RSS/Atom/Torznab source without saving or fetching business data."""
    kind = str(payload.get("kind") or "rss").strip()
    url = str(payload.get("url") or "").strip()
    if kind not in ("rss", "nyaa"):
        return {
            "ok": False, "status": "unsupported", "code": "unsupported_kind",
            "error": "该来源类型使用专用接口，不支持只读订阅预检；后台抓取逻辑未变，请在保存后由正式采集流程验证。",
            "readable": False, "has_candidates": False,
            "config_revision": config_revision(payload),
            "counts": {"entries": 0, "valid_hash": 0, "legal_magnet": 0, "trusted_size": 0, "code": 0},
        }
    try:
        original, host, _port, _ip, _path = validate_url(url)
    except PreflightError as exc:
        return {"ok": False, "status": "rejected", "code": exc.code, "error": exc.message,
                "readable": False, "has_candidates": False,
                "config_revision": config_revision(payload)}
    now = time.time()
    async with _HOST_LOCK:
        until = _COOLDOWN.get(host, 0.0)
        if until > now:
            return {"ok": False, "status": "rate_limited", "code": "cooldown",
                    "error": "同一来源刚刚检查过，请稍后再试", "retry_after": int(until - now) + 1,
                    "readable": False, "has_candidates": False,
                    "config_revision": config_revision(payload)}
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
                "retry_after": int(exc.retry_after or 0), "readable": False, "has_candidates": False,
                "config_revision": config_revision(payload)}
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
        "config_revision": config_revision(payload),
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
