from __future__ import annotations

import asyncio
import json
import logging
from typing import Any

import httpx

from . import security

logger = logging.getLogger(__name__)


def _hash_param(hashes: str | list[str]) -> str:
    """qBittorrent 的 hashes 参数是 `a|b|c`。传字符串时原样用，别按字符 join。"""
    return hashes if isinstance(hashes, str) else "|".join(hashes)


class QbitError(RuntimeError):
    """qBittorrent WebUI call failed."""


class QbitAuthError(QbitError):
    """qBittorrent rejected the credentials."""


class QbitPreSubmitError(QbitError):
    """Validation/read-only failure that provably happened before torrents/add."""


# Single source of truth for every outbound qBittorrent WebUI request.
# Reads + login + one business write (torrents/add). Everything else fails closed.
ALLOWED_REQUESTS: frozenset[tuple[str, str]] = frozenset({
    ("POST", "/api/v2/auth/login"),
    ("GET", "/api/v2/app/version"),
    ("GET", "/api/v2/app/webapiVersion"),
    ("GET", "/api/v2/torrents/info"),
    ("GET", "/api/v2/sync/maindata"),
    ("GET", "/api/v2/torrents/categories"),
    ("GET", "/api/v2/torrents/files"),
    ("GET", "/api/v2/torrents/properties"),
    ("POST", "/api/v2/torrents/add"),
})
ALLOWED_READ_PATHS: frozenset[str] = frozenset(p for m, p in ALLOWED_REQUESTS if m == "GET")
ALLOWED_WRITE_PATHS: frozenset[str] = frozenset({"/api/v2/torrents/add"})


def check_request_allowed(method: str, path: str) -> str:
    """Normalize and validate one outbound request; raise before any network I/O."""
    clean = "/" + str(path or "").split("?", 1)[0].lstrip("/")
    verb = str(method or "").upper()
    if (verb, clean) not in ALLOWED_REQUESTS:
        raise QbitError(
            f"qBittorrent 操作不在只读+提交白名单内，已拒绝：{verb} {clean}"
        )
    return clean


def _version_tuple(text: str) -> tuple[int, ...]:
    parts: list[int] = []
    for chunk in (text or "").strip().lstrip("v").split("."):
        digits = "".join(c for c in chunk if c.isdigit())
        parts.append(int(digits) if digits else 0)
    return tuple(parts)


class QbitClient:
    """Minimal async qBittorrent WebUI API v2 client.

    Verified against qBittorrent v5.1.0 / Web API 2.11.4 and v5.3.0 / Web API 2.16.2:
    * <= 5.2 answers login with 200 "Ok.", 5.3+ answers 204 + Set-Cookie,
    * every request needs a Referer/Origin that matches the WebUI host (CSRF),
    * torrents/add answers "Fails." with HTTP 200 on <= 5.2, JSON with
      added_torrent_ids/success_count on 5.3+, and 409 when already present,
    * a sub-path base URL (https://host/qbt) keeps its prefix.
    """

    def __init__(self, url: str, username: str = "", password: str = "",
                 api_key: str = "") -> None:
        self.base_url = security.normalize_base_url(url)
        self.username = username
        self.password = password
        # qBittorrent >= 5.2 / WebAPI 2.14.1 支持在 WebUI 里生成 API key，
        # 之后每个请求带 Authorization: Bearer <key>，不需要登录换 SID cookie。
        self.api_key = (api_key or "").strip()
        self._client: httpx.AsyncClient | None = None
        self._lock = asyncio.Lock()
        self._webapi: tuple[int, ...] | None = None
        self._logged_in = bool(self.api_key)

    @property
    def auth_mode(self) -> str:
        return "api_key" if self.api_key else "password"

    def _headers(self) -> dict[str, str]:
        headers = {"Referer": self.base_url, "Origin": self.base_url}
        if self.api_key:
            headers["Authorization"] = f"Bearer {self.api_key}"
        return headers

    async def _ensure(self) -> httpx.AsyncClient:
        if self._client is None:
            self._client = httpx.AsyncClient(
                base_url=self.base_url + "/",
                timeout=httpx.Timeout(20.0, connect=5.0),
                headers=self._headers(),
                follow_redirects=False,
            )
        if not self._logged_in:
            await self.login()
        return self._client

    async def login(self) -> None:
        if self.api_key:
            # API key 是无状态的，没有登录/登出这一步
            self._logged_in = True
            return
        if self._client is None:
            self._client = httpx.AsyncClient(
                base_url=self.base_url + "/",
                timeout=httpx.Timeout(20.0, connect=5.0),
                headers=self._headers(),
                follow_redirects=False,
            )
        check_request_allowed("POST", "/api/v2/auth/login")
        try:
            resp = await self._client.post(
                "api/v2/auth/login",
                data={"username": self.username, "password": self.password},
            )
        except httpx.HTTPError as exc:
            raise QbitError(f"无法连接 qBittorrent: {exc}") from exc
        body = (resp.text or "").strip()
        lowered = body.lower()
        # qBittorrent <= 5.2 answers 200 "Ok."; 5.3+ (and some reverse proxies)
        # answer 204 with just a Set-Cookie. Both mean success.
        if resp.status_code in (401, 403):
            raise QbitAuthError(
                "qBittorrent 拒绝登录：用户名或密码错误，或 IP 已被封禁"
                f" ({resp.status_code}{': ' + body[:80] if body else ''})"
            )
        if resp.status_code == 429:
            raise QbitAuthError("qBittorrent 登录尝试过于频繁，请稍后再试")
        if resp.status_code >= 400:
            raise QbitError(
                f"qBittorrent 登录接口异常 ({resp.status_code})：请检查地址是否正确"
                f"{'，' + body[:80] if body else ''}"
            )
        if lowered.startswith("fails"):
            raise QbitAuthError("qBittorrent 用户名或密码错误")
        if resp.status_code == 200 and lowered not in ("ok.", "ok", ""):
            raise QbitAuthError(f"qBittorrent 登录失败：{body[:120]}")
        self._logged_in = True

    async def _request(self, method: str, path: str, **kwargs: Any) -> httpx.Response:
        clean = check_request_allowed(method, path)
        client = await self._ensure()
        try:
            resp = await client.request(method, clean, **kwargs)
        except httpx.HTTPError as exc:
            raise QbitError(f"qBittorrent 请求失败: {exc}") from exc
        if resp.status_code in (401, 403):
            if self.api_key:
                raise QbitAuthError(
                    "qBittorrent 拒绝了这个 API 密钥（401/403）："
                    "密钥可能已在 WebUI 里轮换，或该版本不支持 API key（需 >= 5.2.0）"
                )
            self._logged_in = False
            if method.upper() != "GET":
                # Never replay a write (torrents/add) after an auth failure: the
                # caller re-checks qB read-only and treats an unconfirmed write as
                # uncertain instead of risking a second POST.
                raise QbitAuthError("qBittorrent 会话已失效（401/403）；写请求不会自动重试")
            await self.login()
            resp = await client.request(method, path.lstrip("/"), **kwargs)
            if resp.status_code in (401, 403):
                raise QbitAuthError(
                    "qBittorrent 会话在重新登录后仍被拒绝（401/403）"
                )
        if resp.status_code >= 400:
            raise QbitError(
                f"qBittorrent {method} {path} -> {resp.status_code}: {resp.text[:200]}"
            )
        return resp

    async def version(self) -> str:
        return (await self._request("GET", "/api/v2/app/version")).text.strip()

    async def webapi_version(self) -> tuple[int, ...]:
        if self._webapi is None:
            text = (await self._request("GET", "/api/v2/app/webapiVersion")).text.strip()
            self._webapi = _version_tuple(text)
        return self._webapi

    async def categories(self) -> dict[str, Any]:
        return (await self._request("GET", "/api/v2/torrents/categories")).json()

    async def ensure_category_exists(self, name: str) -> None:
        """Read-only category validation; never creates or edits remote categories."""
        if not name:
            return
        existing = await self.categories()
        if name not in existing:
            raise QbitPreSubmitError(
                f"所选分类「{name}」在 qBittorrent 中不存在；请在 qBittorrent 中自行创建，"
                "或把投递分类留空使用远端默认"
            )

    async def add(self, url: str, *, savepath: str = "", category: str = "") -> bool:
        """Submit exactly one already-authorized torrent with minimal payload.

        No paused/stopped, autoTMM, sequentialDownload, firstLastPiecePrio, tags,
        limits, priorities or file selection: qB decides its own scheduling.
        """
        data: dict[str, str] = {"urls": url}
        if savepath:
            data["savepath"] = savepath
        if category:
            # Any category read/validation failure occurs BEFORE the single add
            # POST and is therefore a proven pre-submit failure.
            try:
                await self.ensure_category_exists(category)
            except QbitPreSubmitError:
                raise
            except Exception as exc:  # noqa: BLE001
                raise QbitPreSubmitError(str(exc) or "分类检查失败") from exc
            data["category"] = category
        try:
            resp = await self._request("POST", "/api/v2/torrents/add", data=data)
        except QbitError as exc:
            # 5.3+ answers 409 Conflict when the torrent is already there
            if "409" in str(exc):
                return False
            raise
        body = (resp.text or "").strip()
        if not body or body.lower().startswith("ok"):
            return True
        if body.lower().startswith("fails"):
            raise QbitError("qBittorrent 拒绝添加种子（Fails.）：链接无效或已被过滤")
        try:
            payload = json.loads(body)
        except ValueError:
            raise QbitError(f"qBittorrent 返回无法识别的响应: {body[:160]}") from None
        added = payload.get("added_torrent_ids") or []
        failed = int(payload.get("failure_count") or 0)
        if failed or (not added and not int(payload.get("success_count") or 0)):
            raise QbitError(f"qBittorrent 拒绝添加种子: {body[:200]}")
        return True

    async def info(
        self, hashes: list[str] | str | None = None, category: str | None = None
    ) -> list[dict[str, Any]]:
        params: dict[str, str] = {}
        if hashes:
            params["hashes"] = _hash_param(hashes)
        if category:
            params["category"] = category
        resp = await self._request("GET", "/api/v2/torrents/info", params=params)
        return resp.json()

    async def maindata(self) -> dict[str, Any]:
        return (await self._request("GET", "/api/v2/sync/maindata")).json()

    async def files(self, infohash: str) -> list[dict[str, Any]]:
        resp = await self._request(
            "GET", "/api/v2/torrents/files", params={"hash": infohash}
        )
        return resp.json()

    async def properties(self, infohash: str) -> dict[str, Any]:
        resp = await self._request(
            "GET", "/api/v2/torrents/properties", params={"hash": infohash}
        )
        return resp.json()

    async def close(self) -> None:
        if self._client is not None:
            await self._client.aclose()
            self._client = None


def client_from_settings() -> QbitClient:
    from . import settings_store

    url, user, password = settings_store.qbit_credentials()
    return QbitClient(url, user, password, settings_store.qbit_api_key())


async def probe(url: str | None = None, username: str | None = None,
                password: str | None = None, api_key: str | None = None) -> dict[str, Any]:
    import time

    from . import settings_store

    s_url, s_user, s_password = settings_store.qbit_credentials()
    s_key = settings_store.qbit_api_key()
    client = QbitClient(
        url or s_url,
        username or s_user,
        password if password is not None else s_password,
        api_key if api_key is not None else s_key,
    )
    started = time.perf_counter()
    try:
        # 有 API key 时没有登录往返，用一次 version 请求测延迟
        await client.login()
        if client.api_key:
            await client.version()
        latency = int((time.perf_counter() - started) * 1000)
        version, webapi_t, data = await asyncio.gather(
            client.version(), client.webapi_version(), client.maindata(),
            return_exceptions=True,
        )
        if isinstance(version, Exception):
            raise version
        webapi = ".".join(str(p) for p in webapi_t) if not isinstance(webapi_t, Exception) else ""
        free = None
        if isinstance(data, dict):
            free = (data.get("server_state") or {}).get("free_space_on_disk")
        return {"ok": True, "version": version, "webapi": webapi,
                "free_space": free, "latency_ms": latency, "url": client.base_url,
                "auth": client.auth_mode}
    except Exception as exc:  # noqa: BLE001 - surfaced to the settings page
        from . import redact
        return {"ok": False, "error": redact.sanitize_error(str(exc)), "url": client.base_url}
    finally:
        await client.close()
