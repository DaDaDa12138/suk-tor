"""发送前的去重：同一 infohash 是强去重；不同 hash 的同尺寸文件只提示「可能重复」。"""

from __future__ import annotations

import asyncio
import time
from typing import Any

import httpx
import pytest

from app import db, repo, selector
from app.api import downloads
from app.main import app

NOW = int(time.time())
GB = 1024**3
ME = "1" * 40
MATE = "2" * 40


class FakeQbit:
    def __init__(self, rows: list[dict[str, Any]]) -> None:
        self.rows = rows
        self.added: list[str] = []

    async def info(self) -> list[dict[str, Any]]:
        return self.rows

    async def categories(self) -> dict[str, Any]:
        return {"suk": {}}

    async def ensure_category_exists(self, name: str) -> None:
        return None

    async def add(self, magnet: str, **_kwargs: Any) -> bool:
        self.added.append(magnet)
        return True


def _item(infohash: str, title: str, size: int) -> dict[str, Any]:
    return {
        "infohash": infohash,
        "title": title,
        "view_url": f"https://sukebei.nyaa.si/view/{infohash}",
        "torrent_url": None,
        "magnet": f"magnet:?xt=urn:btih:{infohash}",
        "category_id": "2_2",
        "category_name": "Real Life - Videos",
        "size_bytes": size,
        "seeders": 5,
        "leechers": 0,
        "completed": 0,
        "published_at": NOW,
        "trusted": False,
    }


@pytest.fixture()
def seeded():
    db.init_db()
    with db.session() as conn:
        conn.execute("DELETE FROM torrents")
        conn.execute("DELETE FROM source_items")
        sid = int(conn.execute(
            "INSERT INTO sources(name,url,enabled,kind,params,created_at) VALUES(?,?,?,?,?,?)",
            ("nyaa", "https://sukebei.nyaa.si", 1, "nyaa", "{}", NOW),
        ).lastrowid)
    repo.upsert_items([
        _item(ME, "SSIS-858 [HD] 1080p", 5 * GB),
        _item(MATE, "SSIS-858 [FHD] 1080p", 5 * GB + 10 * 1024**2),
    ], source_id=sid)
    yield
    with db.session() as conn:
        conn.execute("DELETE FROM torrents")
        conn.execute("DELETE FROM source_items")


def post(payload: dict[str, Any]) -> httpx.Response:
    async def run() -> httpx.Response:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://suk.test") as client:
            return await client.post("/api/downloads", json=payload)

    return asyncio.run(run())


def _live(monkeypatch):
    async def live(rows):
        return {str(r["infohash"]): {"seeders": 9, "leechers": 1, "completed": 3} for r in rows}
    monkeypatch.setattr(selector, "live_stats", live)


def test_skips_when_hash_already_in_qbittorrent(seeded, monkeypatch) -> None:
    fake = FakeQbit([{"hash": ME.upper()}])
    monkeypatch.setattr(downloads, "shared_client", lambda: fake)

    body = post({"infohash": ME}).json()
    assert body["already"] is True
    assert "任务列表" in body["reason"]
    assert fake.added == []
    assert repo.code_downloaded("SSIS858") is True


def test_same_file_sibling_is_only_possible_duplicate(seeded, monkeypatch) -> None:
    fake = FakeQbit([{"hash": MATE}])
    monkeypatch.setattr(downloads, "shared_client", lambda: fake)
    _live(monkeypatch)

    body = post({"infohash": ME}).json()
    assert body["ok"] is True
    assert body["already"] is False
    assert MATE in body["possible_duplicates"]
    assert len(fake.added) == 1


def test_adds_when_nothing_matches(seeded, monkeypatch) -> None:
    fake = FakeQbit([])
    monkeypatch.setattr(downloads, "shared_client", lambda: fake)
    _live(monkeypatch)

    body = post({"infohash": ME}).json()
    assert body["ok"] is True
    assert body["already"] is False
    assert len(fake.added) == 1
