"""Shared bounded, pinned-IP HTTP transport for feeds and read-only preflight.

Every request hop is validated (scheme/host/port, ALL resolved addresses) before
network access. Redirects are validated before following. No credentials from a
previous origin are forwarded. DNS lookups are bounded and run off-loop.
"""
from __future__ import annotations

import asyncio
import ipaddress
import socket
import time
from typing import Any
from urllib.parse import urljoin, urlsplit

import httpx

MAX_BYTES = 2 * 1024 * 1024
MAX_REDIRECTS = 3
TIMEOUT = 10.0
DNS_TIMEOUT = 4.0


class SafeFetchError(RuntimeError):
    def __init__(self, code: str, message: str, *, status: int | None = None,
                 retry_after: int = 0) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.status = status
        self.retry_after = retry_after


def allow_hosts(settings_getter: Any) -> set[str]:
    raw = settings_getter("feed.allow_hosts") or []
    if isinstance(raw, str):
        raw = raw.split(",")
    return {str(h).strip().lower() for h in raw if str(h).strip()}


def _check_ip(ip: str, host: str, allowed: set[str]) -> None:
    try:
        addr = ipaddress.ip_address(ip.split("%", 1)[0])
    except ValueError as exc:
        raise SafeFetchError("dns_error", "域名解析结果无效") from exc
    if getattr(addr, "ipv4_mapped", None):
        addr = addr.ipv4_mapped
    if (addr.is_private or addr.is_loopback or addr.is_link_local or addr.is_multicast
            or addr.is_reserved or addr.is_unspecified):
        if host.lower() not in allowed:
            raise SafeFetchError("blocked_address", "目标地址指向内网、回环、链路本地或保留地址，已拒绝访问")


def validate(url: str, allowed: set[str], ips: list[str] | None = None, *, https_only: bool = False) -> tuple[str, str, int, str, str]:
    value = (url or "").strip()
    if not value or len(value) > 2048:
        raise SafeFetchError("invalid_url", "订阅地址为空或过长")
    try:
        parts = urlsplit(value)
    except ValueError as exc:
        raise SafeFetchError("invalid_url", "订阅地址格式无法解析") from exc
    if parts.scheme not in ("http", "https"):
        raise SafeFetchError("invalid_scheme", "只支持 http:// 或 https:// 订阅地址")
    if https_only and parts.scheme != "https":
        raise SafeFetchError("invalid_scheme", "外部 API 只允许 HTTPS")
    if parts.username or parts.password:
        raise SafeFetchError("credentials_in_url", "订阅地址不能内嵌用户名或密码")
    host = (parts.hostname or "").strip().lower()
    if not host:
        raise SafeFetchError("invalid_url", "订阅地址缺少主机名")
    try:
        ipaddress.ip_address(host)
    except ValueError:
        if ":" in host:
            raise SafeFetchError("invalid_url", "订阅地址主机名格式异常")
    try:
        port = parts.port or (443 if parts.scheme == "https" else 80)
    except ValueError as exc:
        raise SafeFetchError("invalid_port", "订阅地址端口无效") from exc
    if port not in (80, 443):
        raise SafeFetchError("blocked_port", "只允许 80/443 端口")
    if https_only and port != 443:
        raise SafeFetchError("blocked_port", "外部 API 只允许 443 端口")
    if host in ("localhost", "localhost.localdomain") and host not in allowed:
        raise SafeFetchError("blocked_address", "不允许访问本机地址")
    resolved = ips if ips is not None else [host]
    if not resolved:
        raise SafeFetchError("dns_error", "域名解析失败")
    for ip in resolved:
        _check_ip(ip, host, allowed)
    path = parts.path or "/"
    if parts.query:
        path += "?" + parts.query
    return value, host, port, resolved[0], path


async def resolve(host: str, port: int) -> list[str]:
    try:
        infos = await asyncio.wait_for(
            asyncio.to_thread(socket.getaddrinfo, host, port, type=socket.SOCK_STREAM),
            timeout=DNS_TIMEOUT,
        )
    except Exception as exc:  # noqa: BLE001
        raise SafeFetchError("dns_error", "域名解析失败") from exc
    ips = list(dict.fromkeys(str(info[4][0]).split("%", 1)[0] for info in infos))
    if not ips:
        raise SafeFetchError("dns_error", "域名解析失败")
    return ips


def connect_url(scheme: str, ip: str, port: int, path: str) -> str:
    host_part = f"[{ip}]" if ":" in ip else ip
    default = 443 if scheme == "https" else 80
    netloc = host_part if port == default else f"{host_part}:{port}"
    return f"{scheme}://{netloc}{path}"


async def fetch(url: str, *, settings_getter: Any, headers: dict[str, str] | None = None,
                max_bytes: int = MAX_BYTES, timeout: float = TIMEOUT,
                user_agent: str = "SukTor/1.0", on_dns: Any = None,
                allow_redirects: bool = True, accept: str | None = None,
                https_only: bool = False) -> tuple[bytes, str, str]:
    """Bounded GET with per-hop validation and pinned connection IP.

    Returns (body, content_type, original_final_url). The URL fragment is never
    sent. Only the supplied safe headers are emitted; no caller cookies are
    forwarded across an origin change (this function never adds any).
    """
    allowed = allow_hosts(settings_getter)
    current = url
    redirects = 0
    for _ in range(MAX_REDIRECTS + 1):
        try:
            parts = urlsplit(current.strip())
            port0 = parts.port or (443 if parts.scheme == "https" else 80)
            host0 = (parts.hostname or "").strip().lower()
        except ValueError as exc:
            raise SafeFetchError("invalid_url", "订阅地址格式无法解析") from exc
        ips = await resolve(host0, port0) if host0 else []
        original, host, port, ip, path = validate(current, allowed, ips, https_only=https_only)
        scheme = urlsplit(original).scheme
        h = {"Host": host if port in (80, 443) else f"{host}:{port}",
             "User-Agent": user_agent,
             "Accept": accept or "application/rss+xml, application/atom+xml, application/xml, text/xml;q=0.9, */*;q=0.1"}
        if headers:
            h.update(headers)
        extensions = {"sni_hostname": host} if scheme == "https" else {}
        try:
            client_timeout = httpx.Timeout(min(timeout, TIMEOUT), connect=min(timeout, 4.0), pool=min(timeout, 4.0))
            async with httpx.AsyncClient(timeout=client_timeout, follow_redirects=False, trust_env=False) as client:
                async with client.stream("GET", connect_url(scheme, ip, port, path), headers=h,
                                         extensions=extensions) as resp:
                    status = resp.status_code
                    if status in (301, 302, 303, 307, 308):
                        if not allow_redirects:
                            raise SafeFetchError("redirect_blocked", "外部 API 不允许重定向", status=status)
                        location = resp.headers.get("location") or ""
                        if not location:
                            raise SafeFetchError("redirect_invalid", "来源返回了没有目标地址的重定向")
                        if redirects >= MAX_REDIRECTS:
                            raise SafeFetchError("redirect_limit", "重定向次数超过上限")
                        redirects += 1
                        current = urljoin(original, location)
                        # Next loop resolves + validates ALL addresses before access.
                        continue
                    if status in (401, 403):
                        raise SafeFetchError("access_restricted", "来源要求登录或拒绝访问，未绕过访问限制", status=status, retry_after=300)
                    if status == 429:
                        retry = 60
                        try:
                            retry = max(1, min(3600, int(resp.headers.get("retry-after") or 60)))
                        except ValueError:
                            pass
                        raise SafeFetchError("rate_limited", "来源限流，请稍后再试", status=429, retry_after=retry)
                    if status == 451:
                        raise SafeFetchError("access_restricted", "来源因地区或政策限制不可访问", status=451, retry_after=3600)
                    if status >= 400:
                        raise SafeFetchError("http_error", f"来源返回 HTTP {status}", status=status)
                    length = resp.headers.get("content-length")
                    if length and length.isdigit() and int(length) > max_bytes:
                        raise SafeFetchError("too_large", "订阅响应超过大小上限")
                    chunks: list[bytes] = []
                    size = 0
                    async for chunk in resp.aiter_bytes():
                        size += len(chunk)
                        if size > max_bytes:
                            raise SafeFetchError("too_large", "订阅响应超过大小上限")
                        chunks.append(chunk)
                    return b"".join(chunks), resp.headers.get("content-type") or "", original
        except SafeFetchError:
            raise
        except httpx.TimeoutException as exc:
            raise SafeFetchError("timeout", "请求超时") from exc
        except httpx.HTTPError as exc:
            raise SafeFetchError("network_error", "连接失败") from exc
    raise SafeFetchError("redirect_limit", "重定向次数超过上限")
