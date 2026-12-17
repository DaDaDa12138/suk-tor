"""qBittorrent 控制面已移除：全局/任务限速不再由本应用写入。"""

from __future__ import annotations

import asyncio

import httpx

from app import settings_store
from app.api import settings as settings_api
from app.main import app


def test_apply_global_limits_helper_is_gone() -> None:
    import app.qbit as qbit

    assert not hasattr(qbit, "apply_global_limits")
    assert not hasattr(qbit.QbitClient, "set_global_download_limit")
    assert not hasattr(qbit.QbitClient, "set_preferences")


def test_settings_no_longer_accepts_qbit_control_keys() -> None:
    assert "qbit.max_active" not in settings_api.EDITABLE
    assert "qbit.global_dl_limit" not in settings_api.EDITABLE
    assert "qbit.start_paused" not in settings_api.EDITABLE
    assert "qbit.only_video" not in settings_api.EDITABLE
    assert "qbit.tags" not in settings_api.EDITABLE


def test_put_settings_does_not_touch_qbit_limits(monkeypatch) -> None:
    import app.api.settings as api_mod

    saved: dict = {}

    def fake_set_many(values):
        saved.update(values)

    monkeypatch.setattr(api_mod.settings_store, "set_many", fake_set_many)
    monkeypatch.setattr(api_mod.settings_store, "public_settings", lambda: {"qbit.url": "http://x"})

    async def go():
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://suk.test") as c:
            return await c.put("/api/settings", json={"qbit.max_active": 3, "qbit.savepath": "/data"})

    response = asyncio.run(go())
    assert response.status_code == 200
    assert "qbit.max_active" not in saved
    assert response.json().get("limits") is None
