from __future__ import annotations

import asyncio
import ipaddress
import socket
from urllib.parse import urlparse

_PRIVATE_NETS = [
    ipaddress.ip_network("10.0.0.0/8"),
    ipaddress.ip_network("172.16.0.0/12"),
    ipaddress.ip_network("192.168.0.0/16"),
    ipaddress.ip_network("127.0.0.0/8"),
    ipaddress.ip_network("169.254.0.0/16"),
    ipaddress.ip_network("0.0.0.0/8"),
    ipaddress.ip_network("100.64.0.0/10"),
    ipaddress.ip_network("::1/128"),
    ipaddress.ip_network("fc00::/7"),
    ipaddress.ip_network("fe80::/10"),
]

_BLOCKED_SERVICE_HOSTS = {"metadata.google.internal", "metadata"}
# Image URLs are attacker controlled, so loopback names are refused as well.
_BLOCKED_IMAGE_HOSTS = _BLOCKED_SERVICE_HOSTS | {"localhost"}


def normalize_base_url(url: str) -> str:
    """Validate a user supplied service URL (qBittorrent)."""
    url = (url or "").strip()
    if not url:
        raise ValueError("URL 不能为空")
    parsed = urlparse(url)
    if parsed.scheme not in ("http", "https"):
        raise ValueError("只支持 http/https")
    if not parsed.hostname:
        raise ValueError("URL 缺少主机名")
    if parsed.hostname.lower() in _BLOCKED_SERVICE_HOSTS:
        raise ValueError("不允许的主机名")
    path = parsed.path.rstrip("/")
    port = f":{parsed.port}" if parsed.port else ""
    return f"{parsed.scheme}://{parsed.hostname}{port}{path}"


def _ip_is_public(ip: ipaddress._BaseAddress) -> bool:
    if ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_reserved:
        return False
    return not any(ip in net for net in _PRIVATE_NETS if ip.version == net.version)


async def host_is_public(host: str) -> bool:
    """True when every resolved address of host is a public IP."""
    try:
        ip = ipaddress.ip_address(host)
        return _ip_is_public(ip)
    except ValueError:
        pass
    try:
        infos = await asyncio.to_thread(
            socket.getaddrinfo, host, None, proto=socket.IPPROTO_TCP
        )
    except OSError:
        return False
    if not infos:
        return False
    for info in infos:
        try:
            ip = ipaddress.ip_address(info[4][0])
        except ValueError:
            return False
        if not _ip_is_public(ip):
            return False
    return True


_LOCAL_SUFFIXES = (".local", ".internal", ".localhost", ".home.arpa")


async def safe_image_url(url: str, *, strict: bool = False) -> bool:
    """Image URLs come from untrusted torrent descriptions: limit SSRF surface.

    Two layers:
    * always: http(s) only, no localhost/metadata/.local names, and IP literals
      must be public addresses;
    * strict mode: the resolved addresses must all be public too. Strict mode
      cannot be the default on hosts behind a fake-IP DNS proxy (Clash/TUN maps
      every name into 198.18.0.0/15), where it would reject every cover.
    """
    parsed = urlparse(url)
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        return False
    host = parsed.hostname.lower().rstrip(".")
    if host in _BLOCKED_IMAGE_HOSTS or host.endswith(_LOCAL_SUFFIXES):
        return False
    try:
        literal = ipaddress.ip_address(host)
    except ValueError:
        literal = None
    if literal is not None:
        return _ip_is_public(literal)
    if not strict:
        return True
    return await host_is_public(host)
