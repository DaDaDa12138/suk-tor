"""qBittorrent API-key settings contract and MockTransport-only endpoint checks."""
from __future__ import annotations

import asyncio
from typing import Any

import httpx
import pytest

from app import qbit, settings_store
from app.main import app

_REAL_ASYNC_CLIENT = httpx.AsyncClient


def call(method: str, path: str, **kwargs: Any) -> httpx.Response:
    async def run() -> httpx.Response:
        transport = httpx.ASGITransport(app=app)
        async with _REAL_ASYNC_CLIENT(transport=transport, base_url="http://suk.test") as c:
            return await c.request(method, path, **kwargs)
    return asyncio.run(run())


@pytest.fixture(autouse=True)
def _qbit_settings():
    old = {
        "qbit.url": settings_store.get("qbit.url"),
        "qbit.username": settings_store.get("qbit.username"),
        "qbit.password_enc": settings_store.get("qbit.password_enc"),
        "qbit.api_key_enc": settings_store.get("qbit.api_key_enc"),
        "qbit.category": settings_store.get("qbit.category"),
    }
    settings_store.set_many({
        "qbit.url": "http://127.0.0.1:8080",
        "qbit.username": "admin",
        "qbit.password_enc": "",
        "qbit.api_key_enc": "",
        "qbit.category": "suk",
    })
    yield
    settings_store.set_many(old)


def test_settings_api_key_set_rotate_clear_and_no_plaintext_echo() -> None:
    first = "qbt_synthetic_first"
    second = "qbt_synthetic_second"
    r = call("PUT", "/api/settings", json={"qbit.api_key": first})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["settings"]["qbit.api_key_set"] is True
    assert first not in r.text
    assert settings_store.qbit_api_key() == first
    assert first not in str(settings_store.get("qbit.api_key_enc"))

    # Unrelated settings keep the stored key; a new non-empty key rotates it.
    r = call("PUT", "/api/settings", json={"qbit.category": "suk"})
    assert r.status_code == 200 and settings_store.qbit_api_key() == first
    r = call("PUT", "/api/settings", json={"qbit.api_key": second})
    assert r.status_code == 200 and settings_store.qbit_api_key() == second
    assert second not in r.text
    assert first not in r.text

    # Empty string clears the stored key and returns to username/password mode.
    r = call("PUT", "/api/settings", json={"qbit.api_key": ""})
    assert r.status_code == 200
    assert r.json()["settings"]["qbit.api_key_set"] is False
    assert settings_store.qbit_api_key() == ""

    bad = call("PUT", "/api/settings", json={"qbit.api_key": 123})
    assert bad.status_code == 400 and "qbit.api_key" in bad.json()["detail"]


def test_test_qbit_api_key_only_uses_bearer_for_probe_and_categories(monkeypatch) -> None:
    expected = {"key": "qbt_synthetic_only"}
    seen: dict[str, Any] = {"requests": [], "logins": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["requests"].append((request.method, request.url.path, request.headers.get("authorization")))
        if request.url.path == "/api/v2/auth/login":
            seen["logins"] += 1
            return httpx.Response(200, text="Ok.")
        if request.url.path == "/api/v2/app/version":
            return httpx.Response(200, text="v5.3.0")
        if request.url.path == "/api/v2/app/webapiVersion":
            return httpx.Response(200, text="2.16.2")
        if request.url.path == "/api/v2/sync/maindata":
            return httpx.Response(200, json={"server_state": {"free_space_on_disk": 123456}})
        if request.url.path == "/api/v2/torrents/categories":
            return httpx.Response(200, json={"suk": {"savePath": "/downloads"}})
        return httpx.Response(404)

    def factory(*args: Any, **kwargs: Any) -> httpx.AsyncClient:
        kwargs.pop("transport", None)
        return _REAL_ASYNC_CLIENT(transport=httpx.MockTransport(handler), **kwargs)

    monkeypatch.setattr(qbit.httpx, "AsyncClient", factory)
    r = call("POST", "/api/settings/test-qbit", json={
        "url": "http://qb.test:8080",
        "api_key": expected["key"],
    })
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["ok"] is True and body["auth"] == "api_key"
    assert body["categories"] == ["suk"] and body["save_path"] == "/downloads"
    assert expected["key"] not in r.text
    assert seen["logins"] == 0
    assert seen["requests"]
    assert all(auth == f"Bearer {expected['key']}" for _m, _p, auth in seen["requests"])
    assert any(path == "/api/v2/torrents/categories" for _m, path, _a in seen["requests"])

    # Stored key fallback: no api_key in the request, or blank string, uses the saved key.
    saved = "qbt_synthetic_saved"
    save = call("PUT", "/api/settings", json={"qbit.api_key": saved})
    assert save.status_code == 200
    expected["key"] = saved
    seen["requests"].clear()
    for payload in ({"url": "http://qb.test:8080"}, {"url": "http://qb.test:8080", "api_key": ""}):
        r = call("POST", "/api/settings/test-qbit", json=payload)
        assert r.status_code == 200 and r.json()["ok"] is True, r.text
        assert r.json()["auth"] == "api_key"
        assert saved not in r.text
    assert seen["logins"] == 0
    assert seen["requests"]
    assert all(auth == f"Bearer {saved}" for _m, _p, auth in seen["requests"])
