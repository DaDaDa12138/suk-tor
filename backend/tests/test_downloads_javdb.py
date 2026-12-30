"""JavDB 手动发送：仅提交，1–10 GiB 策略，发送前确认活种；无活种登记候补。"""

from __future__ import annotations

import asyncio
import time
from typing import Any

import httpx
import pytest

from app import db, deferred, repo, selector
from app.api import downloads
from app.main import app

GB = 1024**3
HASH = "b" * 40


class FakeQbit:
    def __init__(self) -> None:
        self.added: list[str] = []

    async def info(self) -> list[dict[str, Any]]:
        return []

    async def categories(self) -> dict[str, Any]:
        return {"suk": {}}

    async def ensure_category_exists(self, name: str) -> None:
        if name and name not in {"suk"}:
            raise RuntimeError("所选分类在 qBittorrent 中不存在")

    async def add(self, magnet: str, **kwargs: Any) -> bool:
        assert set(kwargs) <= {"savepath", "category"}, kwargs
        self.added.append(magnet)
        return True


@pytest.fixture()
def javdb_item():
    db.init_db()
    with db.session() as conn:
        conn.execute("DELETE FROM deferred_downloads")
        conn.execute("DELETE FROM torrents")
        conn.execute("DELETE FROM source_items")
        sid = int(conn.execute(
            "INSERT INTO sources(name,url,enabled,kind,params,created_at) VALUES(?,?,?,?,?,?)",
            ("jd", "https://javdb.com", 1, "javdb", "{}", int(time.time())),
        ).lastrowid)
    repo.upsert_items([{
        "infohash": HASH, "title": "+++ SIRO-7777 test", "view_url": "https://javdb.com/v/x",
        "magnet": "magnet:?xt=urn:btih:" + HASH, "size_bytes": 8 * GB,
        "seeders": 0, "published_at": int(time.time()),
    }], source_id=sid)
    yield
    with db.session() as conn:
        conn.execute("DELETE FROM torrents")
        conn.execute("DELETE FROM source_items")
        conn.execute("DELETE FROM deferred_downloads")


def post(payload: dict[str, Any]) -> httpx.Response:
    async def run() -> httpx.Response:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://suk.test") as client:
            return await client.post("/api/downloads", json=payload)

    return asyncio.run(run())


def _call_deferred() -> list[dict[str, Any]]:
    async def run() -> list[dict[str, Any]]:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://suk.test") as client:
            r = await client.get("/api/deferred?status=")
            assert r.status_code == 200
            return r.json()["items"]

    return asyncio.run(run())


def test_javdb_download_sends_submit_only_payload(javdb_item, monkeypatch) -> None:
    fake = FakeQbit()
    monkeypatch.setattr(downloads, "shared_client", lambda: fake)

    async def live(rows):
        return {HASH: {"seeders": 7, "leechers": 1, "completed": 20}}

    monkeypatch.setattr(selector, "live_stats", live)
    body = post({"infohash": HASH}).json()

    assert body["ok"] is True
    assert len(fake.added) == 1
    assert HASH in fake.added[0].lower()


def test_javdb_download_rejects_when_no_live_seed(javdb_item, monkeypatch) -> None:
    fake = FakeQbit()
    monkeypatch.setattr(downloads, "shared_client", lambda: fake)

    async def dead(rows):
        return {}

    monkeypatch.setattr(selector, "live_stats", dead)
    response = post({"infohash": HASH})

    assert response.status_code == 409
    body = response.json()
    assert body["code"] == "probe_unknown"
    assert "未提交种子" in body["error"]
    assert fake.added == []
    # An immediate send that cannot be confirmed must never auto-authorize a
    # future deferred send, and must not insert or reset any waiting row.
    assert deferred.list_rows("waiting") == []
    assert _call_deferred() == []


def test_javdb_download_rejects_out_of_range(javdb_item, monkeypatch) -> None:
    fake = FakeQbit()
    monkeypatch.setattr(downloads, "shared_client", lambda: fake)

    # v2026-12-23r: >10 GiB is no longer a flat rejection - it returns a
    # token-bound confirmation_required and never submits without the second step.
    for size in (10 * GB, 21 * GB):
        with db.session() as conn:
            conn.execute("UPDATE torrents SET size_bytes=? WHERE infohash=?", (size, HASH))
            conn.execute("UPDATE source_items SET size_bytes=? WHERE infohash=?", (size, HASH))
        response = post({"infohash": HASH})
        assert response.status_code == 200
        body = response.json()
        assert body["status"] == "confirmation_required" and body["reason"] == "oversize"
        assert body["confirmation_token"] and body["selected"]["size_bytes"] == size
        assert fake.added == []
    # <1 GiB and unknown size still fail closed without any confirmation path.
    for size in (512 * 1024**2, 0):
        with db.session() as conn:
            conn.execute("UPDATE torrents SET size_bytes=? WHERE infohash=?", (size, HASH))
            conn.execute("UPDATE source_items SET size_bytes=? WHERE infohash=?", (size, HASH))
        response = post({"infohash": HASH})
        assert response.status_code == 400
        assert fake.added == []


def test_javdb_download_requires_existing_category(javdb_item, monkeypatch) -> None:
    fake = FakeQbit()
    monkeypatch.setattr(downloads, "shared_client", lambda: fake)

    async def live(rows):
        return {HASH: {"seeders": 7, "leechers": 1, "completed": 20}}

    monkeypatch.setattr(selector, "live_stats", live)
    response = post({"infohash": HASH, "category": "does-not-exist"})

    assert response.status_code == 409
    assert response.json()["code"] == "pre_submit_failed"
    assert "不存在" in response.json()["detail"]
    assert fake.added == []
