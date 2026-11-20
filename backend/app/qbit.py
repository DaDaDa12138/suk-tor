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
        client = await self._ensure()
        try:
            resp = await client.request(method, path.lstrip("/"), **kwargs)
        except httpx.HTTPError as exc:
            raise QbitError(f"qBittorrent 请求失败: {exc}") from exc
        if resp.status_code in (401, 403):
            if self.api_key:
                raise QbitAuthError(
                    "qBittorrent 拒绝了这个 API 密钥（401/403）："
                    "密钥可能已在 WebUI 里轮换，或该版本不支持 API key（需 >= 5.2.0）"
                )
            self._logged_in = False
            await self.login()
            resp = await client.request(method, path.lstrip("/"), **kwargs)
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

    async def ensure_category(self, name: str, save_path: str = "") -> None:
        if not name:
            return
        existing = await self.categories()
        if name in existing:
            return
        try:
            await self._request(
                "POST",
                "/api/v2/torrents/createCategory",
                data={"category": name, "savePath": save_path},
            )
        except QbitError as exc:
            # 5.3+ answers 409 when the category appeared in the meantime
            if "409" not in str(exc):
                raise
            return
        logger.info("created qBittorrent category %s", name)

    async def add(
        self,
        url: str,
        *,
        savepath: str = "",
        category: str = "",
        tags: str = "",
        start_paused: bool = False,
    ) -> bool:
        data: dict[str, str] = {
            "urls": url,
            "autoTMM": "false",
            "sequentialDownload": "false",
            "firstLastPiecePrio": "false",
        }
        if savepath:
            data["savepath"] = savepath
        if category:
            data["category"] = category
        if tags:
            data["tags"] = tags
        webapi = await self.webapi_version()
        if webapi >= (2, 11, 0):
            data["stopped"] = "true" if start_paused else "false"
        else:
            data["paused"] = "true" if start_paused else "false"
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
        # qBittorrent 5.3+ / Web API 2.16 answers JSON instead of "Ok."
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
        # 不带参数就是"全部任务"，这是 qBittorrent 的原生语义；早先这里返回 []，
        # 结果清理脚本把"服务器上还有 31 个任务"误读成"已经空了"。
        resp = await self._request("GET", "/api/v2/torrents/info", params=params)
        return resp.json()

    async def maindata(self) -> dict[str, Any]:
        return (await self._request("GET", "/api/v2/sync/maindata")).json()

    async def stop(self, hashes: list[str] | str) -> None:
        await self._request("POST", "/api/v2/torrents/stop", data={"hashes": _hash_param(hashes)})

    async def start(self, hashes: list[str] | str) -> None:
        await self._request("POST", "/api/v2/torrents/start", data={"hashes": _hash_param(hashes)})

    async def files(self, infohash: str) -> list[dict[str, Any]]:
        resp = await self._request(
            "GET", "/api/v2/torrents/files", params={"hash": infohash}
        )
        return resp.json()

    async def skip_files(self, infohash: str, ids: list[int]) -> None:
        """priority=0 = 不下载。元数据还没到时 qBittorrent 会返回 400。"""
        if not ids:
            return
        await self._request(
            "POST",
            "/api/v2/torrents/filePrio",
            data={"hash": infohash, "id": "|".join(str(i) for i in ids), "priority": "0"},
        )

    async def set_download_limit(self, hashes: list[str], bytes_per_sec: int) -> None:
        """bytes_per_sec <= 0 表示恢复全局限速。"""
        await self._request(
            "POST",
            "/api/v2/torrents/setDownloadLimit",
            data={"hashes": "|".join(hashes), "limit": str(max(0, bytes_per_sec))},
        )

    async def preferences(self) -> dict[str, Any]:
        return (await self._request("GET", "/api/v2/app/preferences")).json()

    async def set_preferences(self, prefs: dict[str, Any]) -> None:
        await self._request(
            "POST", "/api/v2/app/setPreferences", data={"json": json.dumps(prefs)}
        )

    async def set_global_download_limit(self, bytes_per_sec: int) -> None:
        """0 表示不限速（qBittorrent 用 0 而不是 -1 表示全局无限制）。"""
        await self._request(
            "POST",
            "/api/v2/transfer/setDownloadLimit",
            data={"limit": str(max(0, bytes_per_sec))},
        )

    async def delete(self, hashes: list[str] | str, *, delete_files: bool = False) -> None:
        await self._request(
            "POST",
            "/api/v2/torrents/delete",
            data={"hashes": _hash_param(hashes), "deleteFiles": "true" if delete_files else "false"},
        )

    async def close(self) -> None:
        if self._client is not None:
            await self._client.aclose()
            self._client = None


async def global_download_limit() -> int:
    client = client_from_settings()
    try:
        resp = await client._request("GET", "/api/v2/transfer/downloadLimit")
        return int((resp.text or "0").strip() or 0)
    finally:
        await client.close()


async def apply_global_limits() -> dict[str, Any]:
    """把「最大同时下载数」和「全局限速」推到 qBittorrent。

    0 表示放手不管，但**不是**什么都不做：如果之前推过值，现在填 0 就要把
    qBittorrent 恢复成我们改之前的样子。所以第一次写之前把原值记在设置里
    （``qbit.orig_max_active`` / ``qbit.orig_global_limit``），填 0 时按原值
    还原并把记录清掉 —— 否则用户的 WebUI 设置会被我们永久改掉。
    """
    from . import settings_store

    max_active = int(settings_store.get("qbit.max_active") or 0)
    limit_mb = float(settings_store.get("qbit.global_dl_limit") or 0)
    touched_active = settings_store.get("qbit.applied_max_active") == "1"
    touched_limit = settings_store.get("qbit.applied_global_limit") == "1"
    if not max_active and not limit_mb and not touched_active and not touched_limit:
        return {"ok": True, "applied": []}

    client = client_from_settings()
    applied: list[str] = []
    restore: dict[str, str] = {}
    try:
        if max_active:
            if not touched_active:
                prefs = await client.preferences()
                orig = prefs.get("max_active_downloads")
                if isinstance(orig, int):
                    restore["qbit.orig_max_active"] = str(orig)
            await client.set_preferences(
                {"queueing_enabled": True, "max_active_downloads": max_active}
            )
            applied.append(f"max_active={max_active}")
            restore["qbit.applied_max_active"] = "1"
        elif touched_active:
            orig = int(settings_store.get("qbit.orig_max_active") or 0)
            if orig > 0:
                await client.set_preferences({"max_active_downloads": orig})
                applied.append(f"max_active 还原为 {orig}")
            restore.pop("qbit.orig_max_active", None)
            restore["qbit.applied_max_active"] = "0"

        if limit_mb:
            if not touched_limit:
                current = int((await client._request(
                    "GET", "/api/v2/transfer/downloadLimit")).text.strip() or 0)
                restore["qbit.orig_global_limit"] = str(current)
            await client.set_global_download_limit(int(limit_mb * 1024 * 1024))
            applied.append(f"global_limit={limit_mb}MB/s")
            restore["qbit.applied_global_limit"] = "1"
        elif touched_limit:
            orig = int(settings_store.get("qbit.orig_global_limit") or 0)
            await client.set_global_download_limit(orig)
            applied.append(f"global_limit 还原为 {orig} B/s")
            restore.pop("qbit.orig_global_limit", None)
            restore["qbit.applied_global_limit"] = "0"
    finally:
        await client.close()
        if restore:
            settings_store.set_many(restore)
    return {"ok": True, "applied": applied}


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
        return {"ok": False, "error": str(exc), "url": client.base_url}
    finally:
        await client.close()
