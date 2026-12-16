"""JavDB 手动下载：补 tracker、20 GiB 硬上限、发送前确认活种。"""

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

    async def ensure_category(self, *_args: Any, **_kwargs: Any) -> None:
        return None

    async def add(self, magnet: str, **_kwargs: Any) -> bool:
        self.added.append(magnet)
        return True


@pytest.fixture()
def javdb_item():
    db.init_db()
    with db.session() as conn:
        conn.execute("DELETE FROM deferred_downloads")
        conn.execute("DELETE FROM torrents")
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


def post(payload: dict[str, Any]) -> httpx.Response:
    async def run() -> httpx.Response:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://suk.test") as client:
            return await client.post("/api/downloads", json=payload)

    return asyncio.run(run())


def test_javdb_download_adds_trackers_and_live_seed(javdb_item, monkeypatch) -> None:
    fake = FakeQbit()
    monkeypatch.setattr(downloads, "shared_client", lambda: fake)

    async def live(rows):
        return {HASH: {"seeders": 7, "leechers": 1, "completed": 20}}

    monkeypatch.setattr(selector, "live_stats", live)
    body = post({"infohash": HASH}).json()

    assert body["ok"] is True
    assert len(fake.added) == 1
    assert "tr=" in fake.added[0]


def test_javdb_download_rejects_when_no_live_seed(javdb_item, monkeypatch) -> None:
    fake = FakeQbit()
    monkeypatch.setattr(downloads, "shared_client", lambda: fake)

    async def dead(rows):
        return {}

    monkeypatch.setattr(selector, "live_stats", dead)
    response = post({"infohash": HASH})

    assert response.status_code == 409
    assert "已登记候补" in response.json()["detail"]
    assert fake.added == []
    waiting = deferred.list_rows("waiting")
    assert [row["infohash"] for row in waiting] == [HASH]


def test_javdb_download_rejects_over_20_gib(javdb_item, monkeypatch) -> None:
    with db.session() as conn:
        conn.execute("UPDATE torrents SET size_bytes=? WHERE infohash=?", (21 * GB, HASH))
    fake = FakeQbit()
    monkeypatch.setattr(downloads, "shared_client", lambda: fake)

    response = post({"infohash": HASH})

    assert response.status_code == 400
    assert fake.added == []
