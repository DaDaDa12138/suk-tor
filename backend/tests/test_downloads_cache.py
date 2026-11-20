"""/api/downloads：一次请求取全量、短缓存、ETag/304。"""

from __future__ import annotations

import asyncio
from typing import Any

import httpx

from app import db
from app.api import downloads as downloads_api
from app.main import app


class FakeClient:
    def __init__(self) -> None:
        self.calls = 0

    async def info(self, *args: Any, **kwargs: Any) -> list[dict[str, Any]]:
        self.calls += 1
        return [{
            "hash": "a" * 40, "name": "x", "state": "downloading", "progress": 0.5,
            "size": 100, "downloaded": 50, "dlspeed": 1, "upspeed": 0, "eta": 60,
            "num_seeds": 2, "num_leechs": 1, "save_path": "/downloads",
            "category": "suk", "dl_limit": 0, "added_on": 10,
        }]


def call(method: str, path: str, **kwargs: Any) -> httpx.Response:
    async def run() -> httpx.Response:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://suk.test") as client:
            return await client.request(method, path, **kwargs)

    return asyncio.run(run())


def test_list_uses_one_upstream_call_and_etag(monkeypatch) -> None:
    db.init_db()
    downloads_api.invalidate_cache()
    fake = FakeClient()
    monkeypatch.setattr(downloads_api, "shared_client", lambda: fake)

    first = call("GET", "/api/downloads")
    assert first.status_code == 200
    assert first.json()["items"][0]["infohash"] == "a" * 40
    assert fake.calls == 1

    # 5 秒缓存内再来一次：不再打 qBittorrent，内容一样就是 304
    etag = first.headers["etag"]
    second = call("GET", "/api/downloads", headers={"if-none-match": etag})
    assert second.status_code == 304
    assert fake.calls == 1

    # 有动作（暂停/继续/删除）后缓存作废，必须重新拉
    downloads_api.invalidate_cache()
    third = call("GET", "/api/downloads")
    assert third.status_code == 200
    assert fake.calls == 2


def test_other_peoples_torrents_are_hidden(monkeypatch) -> None:
    db.init_db()
    downloads_api.invalidate_cache()
    fake = FakeClient()

    async def info(*args: Any, **kwargs: Any) -> list[dict[str, Any]]:
        return [
            {"hash": "b" * 40, "name": "别人的", "category": "", "added_on": 1},
            {"hash": "c" * 40, "name": "本分类", "category": "suk", "added_on": 2},
        ]

    fake.info = info  # type: ignore[assignment]
    monkeypatch.setattr(downloads_api, "shared_client", lambda: fake)
    body = call("GET", "/api/downloads").json()
    assert [item["infohash"] for item in body["items"]] == ["c" * 40]


def test_adopts_task_added_outside_the_app(monkeypatch) -> None:
    """用户直接在 qBittorrent 里加的任务：只要库里有这条种子，就补记录并标「已添加」。"""
    from app import repo

    db.init_db()
    with db.session() as conn:
        conn.execute("DELETE FROM download_log")
        conn.execute("DELETE FROM torrents")
    repo.upsert_items([{
        "infohash": "f" * 40,
        "title": "+++ MANUAL-001 手动加的",
        "view_url": "https://sukebei.nyaa.si/view/1",
        "torrent_url": None,
        "magnet": "magnet:?xt=urn:btih:" + "f" * 40,
        "category_id": "2_2",
        "category_name": "Real Life - Videos",
        "size_bytes": 1024,
        "seeders": 1,
        "leechers": 0,
        "completed": 0,
        "published_at": 1,
        "trusted": True,
    }])

    class Client:
        async def info(self, *args: Any, **kwargs: Any) -> list[dict[str, Any]]:
            return [{
                "hash": "f" * 40, "name": "MANUAL-001", "state": "uploading", "progress": 1.0,
                "size": 1024, "downloaded": 1024, "dlspeed": 0, "upspeed": 0, "eta": 0,
                "num_seeds": 0, "num_leechs": 0, "save_path": "/downloads",
                "category": "", "dl_limit": 0, "added_on": 10,
            }]

    downloads_api.invalidate_cache()
    monkeypatch.setattr(downloads_api, "shared_client", lambda: Client())
    body = call("GET", "/api/downloads").json()
    assert body["items"][0]["tracked"] is True

    row = repo.get("f" * 40)
    assert row is not None and row["downloaded"] is True
    assert row["download_status"] == "completed"
