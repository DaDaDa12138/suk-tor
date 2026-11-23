"""首屏合并请求：auth + health + settings 一个往返，元数据一个往返。

用 ASGITransport 直接打 app（不跑 lifespan），否则 `TestClient(app)` 的
上下文管理器会起后台 loop，把 `feed.status()["alive"]` 改成 True，
`test_workers.py::test_feed_status_reports_dead_before_start` 就挂了。
"""

from __future__ import annotations

import asyncio
from typing import Any

import httpx

from app.main import app


def call(path: str) -> httpx.Response:
    async def run() -> httpx.Response:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://suk.test") as client:
            return await client.get(path)

    return asyncio.run(run())


def test_bootstrap_bundles_auth_health_settings() -> None:
    body = call("/api/bootstrap").json()
    assert set(body) == {"auth", "health", "settings"}
    assert body["auth"]["authenticated"] is True
    assert body["health"]["ok"] is True
    # health 里最贵的是几次全表 count，合并请求的意义就在于只算一遍
    assert "db" in body["health"] and "total" in body["health"]["db"]
    assert isinstance(body["settings"], dict)


def test_bootstrap_meta_bundles_three_payloads() -> None:
    body = call("/api/bootstrap/meta").json()
    assert set(body) == {"sources", "presets", "categories"}
    assert "items" in body["sources"] and "count" in body["sources"]
    assert any(item["kind"] == "javdb" for item in body["presets"]["items"])
    assert body["presets"]["kinds"]
    assert isinstance(body["categories"]["categories"], list)
    assert isinstance(body["categories"]["filters"], list)


def test_bootstrap_is_reachable_without_login_but_hides_settings() -> None:
    from app import auth, settings_store

    settings_store.set_many({"auth.enabled": True, "auth.password_hash": auth.hash_password("x")})
    try:
        body = call("/api/bootstrap").json()
        assert body["auth"]["required"] is True
        assert body["auth"]["authenticated"] is False
        # 未登录时不能把订阅链接、路径这些发出去
        assert body["settings"] == {}
        # 元数据要登录才给
        assert call("/api/bootstrap/meta").status_code == 401
    finally:
        settings_store.set_many({"auth.enabled": False})
