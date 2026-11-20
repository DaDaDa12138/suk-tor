from __future__ import annotations

import asyncio
import time

import httpx
import pytest
from fastapi import HTTPException

from app import db, feed, repo, settings_store, sources
from app.api.feed import serialize  # noqa: F401  (保证模块可导入)
from app.main import app

RSS = """<?xml version="1.0" encoding="utf-8"?>
<rss version="2.0" xmlns:nyaa="https://sukebei.nyaa.si/xmlns/nyaa">
<channel><title>{title}</title>
<item>
  <title>{item_title}</title>
  <link>https://sukebei.nyaa.si/download/{h}.torrent</link>
  <guid>https://sukebei.nyaa.si/view/{h}</guid>
  <pubDate>Sat, 07 Nov 2026 09:38:49 -0000</pubDate>
  <nyaa:seeders>5</nyaa:seeders>
  <nyaa:leechers>1</nyaa:leechers>
  <nyaa:downloads>9</nyaa:downloads>
  <nyaa:infoHash>{h}</nyaa:infoHash>
  <nyaa:categoryId>2_2</nyaa:categoryId>
  <nyaa:category>Real Life - Videos</nyaa:category>
  <nyaa:size>1.0 GiB</nyaa:size>
  <nyaa:trusted>Yes</nyaa:trusted>
  <nyaa:remake>No</nyaa:remake>
</item>
</channel></rss>
"""


@pytest.fixture()
def clean() -> None:
    db.init_db()
    with db.session() as conn:
        conn.execute("DELETE FROM sources")
        conn.execute("DELETE FROM torrents")
    settings_store.set_many({"feed.url": "https://sukebei.nyaa.si/?page=rss&c=2_2&f=2"})


def call(method: str, path: str, **kw):
    async def run():
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            return await client.request(method, path, **kw)

    return asyncio.run(run())


def test_seed_default_is_idempotent(clean) -> None:
    sources.seed_default()
    sources.seed_default()
    items = sources.list_sources()
    assert len(items) == 1
    assert items[0]["url"].startswith("https://sukebei.nyaa.si/")
    assert items[0]["enabled"] is True


def test_save_source_validation(clean) -> None:
    with pytest.raises(HTTPException) as bad:
        sources.save_source({"url": "ftp://x"})
    assert bad.value.status_code == 400

    sources.save_source({"name": "A", "url": "https://a.example/rss"})
    with pytest.raises(HTTPException) as dup:
        sources.save_source({"name": "B", "url": "https://a.example/rss"})
    assert dup.value.status_code == 400


def test_update_and_delete(clean) -> None:
    created = sources.save_source({"name": "A", "url": "https://a.example/rss"})
    updated = sources.save_source(
        {"name": "A2", "url": "https://a.example/rss", "enabled": False}, created["id"]
    )
    assert updated["name"] == "A2" and updated["enabled"] is False
    assert sources.list_sources(only_enabled=True) == []

    sources.delete_source(created["id"])
    with pytest.raises(HTTPException) as gone:
        sources.delete_source(created["id"])
    assert gone.value.status_code == 404


def test_refresh_all_covers_every_source(clean, monkeypatch) -> None:
    a = sources.save_source({"name": "A", "url": "https://a.example/rss"})
    b = sources.save_source({"name": "B", "url": "https://b.example/rss"})

    async def fake_get(url, delay=0.0, max_bytes=None):
        if "a.example" in url:
            return RSS.format(title="A", item_title="+++ SIRO-5715 a", h="a" * 40).encode(), "application/rss+xml", url
        return RSS.format(title="B", item_title="+++ FC2-PPV-5004007 b", h="b" * 40).encode(), "application/rss+xml", url

    monkeypatch.setattr(feed.net, "get", fake_get)
    result = asyncio.run(feed.refresh_all())

    assert result["ok"] is True
    assert result["new"] == 2
    rows = {r["infohash"]: r for r in _all_rows()}
    assert rows["a" * 40]["source_id"] == a["id"]
    assert rows["b" * 40]["source_id"] == b["id"]

    refreshed = {s["name"]: s for s in sources.list_sources()}
    assert refreshed["A"]["last_count"] == 1
    assert refreshed["B"]["last_error"] is None


def test_disabled_source_is_skipped(clean, monkeypatch) -> None:
    sources.save_source({"name": "A", "url": "https://a.example/rss", "enabled": False})
    sources.save_source({"name": "B", "url": "https://b.example/rss"})
    seen: list[str] = []

    async def fake_get(url, delay=0.0, max_bytes=None):
        seen.append(url)
        return RSS.format(title="B", item_title="+++ SIRO-1 b", h="c" * 40).encode(), "text/xml", url

    monkeypatch.setattr(feed.net, "get", fake_get)
    asyncio.run(feed.refresh_all())
    assert seen == ["https://b.example/rss"]


def test_feed_filter_by_source(clean, monkeypatch) -> None:
    a = sources.save_source({"name": "A", "url": "https://a.example/rss"})

    async def fake_get(url, delay=0.0, max_bytes=None):
        return RSS.format(title="A", item_title="+++ SIRO-5715 a", h="d" * 40).encode(), "text/xml", url

    monkeypatch.setattr(feed.net, "get", fake_get)
    asyncio.run(feed.refresh_all())

    hit = call("GET", f"/api/feed?source_id={a['id']}").json()
    miss = call("GET", "/api/feed?source_id=999").json()
    assert hit["total"] == 1
    assert hit["items"][0]["source_id"] == a["id"]
    assert miss["total"] == 0


def test_sources_api_crud(clean) -> None:
    created = call("POST", "/api/sources", json={"name": "X", "url": "https://x.example/rss"}).json()
    source_id = created["source"]["id"]
    assert call("GET", "/api/sources").json()["count"] == 1
    assert call("PUT", f"/api/sources/{source_id}", json={"name": "Y", "url": "https://x.example/rss"}).json()["source"]["name"] == "Y"
    assert call("DELETE", f"/api/sources/{source_id}").json()["ok"] is True
    assert call("GET", "/api/sources").json()["count"] == 0


def _all_rows() -> list[dict]:
    with db.session() as conn:
        return [dict(r) for r in conn.execute("SELECT * FROM torrents")]


def test_knaben_source_roundtrip_and_refresh(clean, monkeypatch):
    """非 RSS 源：能存 kind/params，refresh_source 走适配器而不是 parse_rss。"""
    import json

    from app import sites

    async def fake_get(url, **kwargs):
        assert url == "https://api.knaben.org/v1"
        assert kwargs.get("method") == "POST"
        body = {
            "hits": [
                {
                    "title": "FC2PPV-4995343",
                    "hash": "E1E76F7216D81E7A68896A4545034BA8509140D9",
                    "magnetUrl": "magnet:?xt=urn:btih:E1E76F7216D81E7A68896A4545034BA8509140D9",
                    "bytes": 4470000000,
                    "date": "2026-10-30T09:09:02+00:00",
                    "seeders": 4,
                    "peers": 9,
                    "category": "XXX / Video",
                    "categoryId": [5001000],
                    "details": "https://example.org/x",
                }
            ]
        }
        return json.dumps(body).encode(), "application/json", url

    monkeypatch.setattr(sites.net, "get", fake_get)
    saved = sources.save_source(
        {
            "name": "Knaben · XXX Video",
            "kind": "knaben",
            "url": "https://api.knaben.org/v1",
            "params": {"query": "*", "categories": [5001000]},
        }
    )
    assert saved["kind"] == "knaben"
    assert saved["params"]["categories"] == [5001000]

    queued: list[list[str]] = []
    from app import covers

    monkeypatch.setattr(covers, "enqueue_many", lambda hashes: queued.append(list(hashes)))

    result = asyncio.run(feed.refresh_source(saved))
    assert result["ok"] is True
    assert result["new"] == 1
    row = repo.get("e1e76f7216d81e7a68896a4545034ba8509140d9")
    assert row is not None and row["source_id"] == saved["id"]
    assert row["title"] == "FC2PPV-4995343"
    # 外站源没有可用详情页 → 不排封面队列，直接标 none
    assert queued == []
    assert row["cover_status"] == "none"


def test_source_rejects_unknown_kind(clean):
    with pytest.raises(HTTPException) as exc:
        sources.save_source({"name": "x", "kind": "pornhub", "url": "https://x"})
    assert exc.value.status_code == 400


def test_presets_endpoint(clean):
    async def call():
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://t") as client:
            return await client.get("/api/sources/presets")

    resp = asyncio.run(call())
    assert resp.status_code == 200
    data = resp.json()
    assert data["items"] and data["kinds"]
    assert {"key", "label"} == set(data["kinds"][0])


def test_same_api_allows_different_params():
    db.init_db()
    with db.session() as conn:
        conn.execute("DELETE FROM sources")
    base = {"kind": "knaben", "url": "https://api.knaben.org/v1", "enabled": True}
    first = sources.save_source({**base, "name": "素人", "params": {"query": "素人"}})
    second = sources.save_source({**base, "name": "無修正", "params": {"query": "無修正"}})
    assert first["id"] != second["id"]
    with pytest.raises(HTTPException) as exc:
        sources.save_source({**base, "name": "重复", "params": {"query": "素人"}})
    assert exc.value.status_code == 400


def test_javdb_source_skips_until_its_own_interval(monkeypatch):
    """番号站不跟 10 分钟的 RSS 轮询：没到自己的间隔就跳过，一个请求都不发。"""
    import time as _time

    from app import feed, sources

    recent = {"id": 9, "name": "JavDB · 有码", "kind": "javdb", "url": "javdb://default",
              "enabled": True, "last_run": int(_time.time()) - 60, "params": {"scope": "censored"}}
    monkeypatch.setattr(sources, "list_sources", lambda **kw: [recent])

    called = []

    async def fake_refresh(source):
        called.append(source)
        return {"ok": True, "name": source["name"], "items": 1, "new": 1, "hashes": []}

    monkeypatch.setattr(feed, "refresh_source", fake_refresh)
    out = asyncio.run(feed.refresh_all())
    assert called == []
    assert out["results"][0]["skipped"] == "interval"
    assert out["results"][0]["ok"] is True


def test_upsert_keeps_category_of_first_source() -> None:
    """同一个 infohash 被两个源同时收录时，分类不能被后来的源改写。

    否则 nyaa 的条目会变成 JavDB 的「有碼/無碼」，在 nyaa 源里混出一批
    不属于它的分类（2026-11-18 实测远端 Real Life - Videos 里有 3 条「無碼」）。
    """
    from app import repo

    base = {
        "infohash": "f" * 40,
        "title": "+++ ABP-123 テスト",
        "view_url": "https://example.test/view",
        "torrent_url": None,
        "magnet": "magnet:?xt=urn:btih:" + "f" * 40,
        "size_bytes": 1024,
        "seeders": 1,
        "leechers": 0,
        "completed": 0,
        "published_at": 1,
    }
    repo.upsert_items([{**base, "category_id": "2_2", "category_name": "Real Life - Videos"}], source_id=1)
    repo.upsert_items([{**base, "category_id": "uncensored", "category_name": "無碼"}], source_id=6)
    row = repo.get("f" * 40)
    assert row["category_id"] == "2_2"
    assert row["category_name"] == "Real Life - Videos"
    assert row["source_id"] == 1


def test_presets_cover_rankings_and_tags() -> None:
    """榜单 / 标签页都要有推荐源，且榜单必须 pages=1（站点不分页，翻页会拿到同一批）。"""
    from app import sites

    by_key = {p["key"]: p for p in sites.PRESETS}
    for key in ("javdb-rank-playback", "javdb-rank-movies"):
        assert key in by_key
        assert by_key[key]["params"]["pages"] == 1
        assert by_key[key]["params"]["path"].startswith("/rankings/")
    for key in ("javdb-tags-censored", "javdb-tags-uncensored", "javdb-tags-western", "javdb-tags-fc2"):
        assert key in by_key
        assert by_key[key]["params"]["path"].startswith("/tags")
    # 榜单混着各分类，不能标成「有碼」；标签页按 scope 标
    assert sites.JD_SCOPE_LABEL["ranking"] == "榜單"


def _call(method: str, path: str) -> httpx.Response:
    """走 ASGI transport（不跑 lifespan）：起 TestClient 的上下文会把后台轮询拉起来，
    后面的 `test_feed_status_reports_dead_before_start` 就会因为 tick_age 有值而失败。"""

    async def run() -> httpx.Response:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://suk.test") as client:
            return await client.request(method, path)

    return asyncio.run(run())


def test_create_source_from_preset_is_idempotent() -> None:
    first = _call("POST", "/api/sources/presets/javdb-rank-playback").json()
    assert first["created"] is True
    assert first["source"]["params"]["path"].startswith("/rankings/playback")
    again = _call("POST", "/api/sources/presets/javdb-rank-playback").json()
    assert again["created"] is False
    assert again["source"]["id"] == first["source"]["id"]
    missing = _call("POST", "/api/sources/presets/nope")
    assert missing.status_code == 404
