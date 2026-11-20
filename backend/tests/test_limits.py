from __future__ import annotations

import pytest

from app import qbit, settings_store


class FakeClient:
    def __init__(self, prefs: dict, limit: int) -> None:
        self.prefs = dict(prefs)
        self.limit = limit
        self.writes: list[tuple[str, object]] = []

    async def preferences(self):
        return dict(self.prefs)

    async def set_preferences(self, prefs):
        self.prefs.update(prefs)
        self.writes.append(("prefs", prefs))

    async def set_global_download_limit(self, bps):
        self.limit = bps
        self.writes.append(("limit", bps))

    async def _request(self, method, path, **kw):
        class Resp:
            text = str(self.limit)

        return Resp()

    async def close(self):
        return None


@pytest.fixture()
def store(monkeypatch):
    data: dict[str, object] = {"qbit.max_active": 0, "qbit.global_dl_limit": 0}

    def fake_get(key, default=None):
        return data.get(key, default)

    def fake_set_many(values):
        data.update(values)

    monkeypatch.setattr(settings_store, "get", fake_get)
    monkeypatch.setattr(settings_store, "set_many", fake_set_many)
    return data


@pytest.mark.asyncio
async def test_noop_when_never_touched(monkeypatch, store) -> None:
    created: list[FakeClient] = []

    def factory():
        client = FakeClient({"max_active_downloads": 3}, 0)
        created.append(client)
        return client

    monkeypatch.setattr(qbit, "client_from_settings", factory)
    result = await qbit.apply_global_limits()
    assert result == {"ok": True, "applied": []}
    assert created == []


@pytest.mark.asyncio
async def test_apply_records_original_then_restores(monkeypatch, store) -> None:
    client = FakeClient({"max_active_downloads": 3, "queueing_enabled": False}, 0)
    monkeypatch.setattr(qbit, "client_from_settings", lambda: client)

    store["qbit.max_active"] = 5
    store["qbit.global_dl_limit"] = 2.0
    await qbit.apply_global_limits()
    assert client.prefs["max_active_downloads"] == 5
    assert client.prefs["queueing_enabled"] is True
    assert client.limit == 2 * 1024 * 1024
    assert store["qbit.orig_max_active"] == "3"
    assert store["qbit.orig_global_limit"] == "0"
    assert store["qbit.applied_max_active"] == "1"

    # 用户把两个值都改回 0：应当还原成我们改之前的样子，而不是继续生效
    store["qbit.max_active"] = 0
    store["qbit.global_dl_limit"] = 0
    result = await qbit.apply_global_limits()
    assert client.prefs["max_active_downloads"] == 3
    assert client.limit == 0
    assert store["qbit.applied_max_active"] == "0"
    assert store["qbit.applied_global_limit"] == "0"
    assert any("还原" in item for item in result["applied"])

    # 还原之后再把 0 保存一次，不应该再去动 qBittorrent
    before = len(client.writes)
    await qbit.apply_global_limits()
    assert len(client.writes) == before
