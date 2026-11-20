"""发送前的去重：同一颗种子、以及「同一个文件」的兄弟行，都不该再下一次。

qBittorrent 收到重复的磁力不会报错，只是把同一份数据再下一遍——用户在
列表里换个来源点下载，就会白占一份带宽和磁盘。
"""

from __future__ import annotations

import asyncio
import time
from typing import Any

import httpx
import pytest

from app import db, repo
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

    async def ensure_category(self, *_args: Any, **_kwargs: Any) -> None:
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
    repo.upsert_items([
        _item(ME, "SSIS-858 [HD] 1080p", 5 * GB),
        _item(MATE, "SSIS-858 [FHD] 1080p", 5 * GB + 10 * 1024**2),
    ])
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


def test_skips_when_hash_already_in_qbittorrent(seeded, monkeypatch) -> None:
    fake = FakeQbit([{"hash": ME.upper()}])
    monkeypatch.setattr(downloads, "shared_client", lambda: fake)

    body = post({"infohash": ME}).json()
    assert body["already"] is True
    assert "任务列表" in body["reason"]
    assert fake.added == []
    # 台账照样记一笔：用户要过这个番号
    assert repo.code_downloaded("SSIS858") is True


def test_skips_when_same_file_is_already_downloading(seeded, monkeypatch) -> None:
    fake = FakeQbit([{"hash": MATE}])
    monkeypatch.setattr(downloads, "shared_client", lambda: fake)

    body = post({"infohash": ME}).json()
    assert body["already"] is True
    assert "同一份文件" in body["reason"]
    assert body["duplicate_of"] == MATE
    assert fake.added == []


def test_adds_when_nothing_matches(seeded, monkeypatch) -> None:
    fake = FakeQbit([])
    monkeypatch.setattr(downloads, "shared_client", lambda: fake)

    body = post({"infohash": ME}).json()
    assert body["ok"] is True
    assert body["already"] is False
    assert len(fake.added) == 1
