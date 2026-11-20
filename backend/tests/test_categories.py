"""分类/过滤选项：URL 构造、反解、接口、按分类筛选。"""

from __future__ import annotations

import pytest

from app import categories, db, repo
from tests.test_api import call


@pytest.fixture(autouse=True)
def _db():
    db.init_db()


def test_rss_url_for_leaf_and_parent():
    assert categories.rss_url("2_2", "2") == "https://sukebei.nyaa.si/?page=rss&c=2_2&f=2"
    assert categories.rss_url("2_0", "0") == "https://sukebei.nyaa.si/?page=rss&c=2_0&f=0"
    assert categories.rss_url("1_1", "1", "hello world").endswith("&q=hello+world")


def test_rss_url_rejects_unknown():
    for args in (("9_9", "2"), ("2_2", "9")):
        try:
            categories.rss_url(*args)
        except ValueError:
            pass
        else:
            raise AssertionError(f"{args} 应该报错")


def test_parse_and_rebuild():
    url = "https://sukebei.nyaa.si/?page=rss&c=2_0&f=0&q=siro"
    parsed = categories.parse_rss_url(url)
    assert parsed == {"category": "2_0", "filter": "0", "query": "siro"}
    assert categories.parse_rss_url("https://example.com/?page=rss&c=2_2") is None

    moved = categories.rebuild(url, category="2_2", filter_id="2", query="")
    assert "c=2_2" in moved and "f=2" in moved and "q=" not in moved and "page=rss" in moved


def test_labels():
    assert categories.label("2_2") == "Real Life · Videos"
    assert categories.label("2_0") == "Real Life"
    assert categories.label("9_9") == "9_9"
    assert categories.label(None) == ""


def test_api_lists_categories_with_counts():
    body = call("GET", "/api/categories").json()
    ids = [row["id"] for row in body["categories"]]
    assert "2_2" in ids and "2_0" in ids and "0_0" in ids
    assert {f["id"] for f in body["filters"]} == {"0", "1", "2"}
    assert isinstance(body["counts"], dict)
    leaf = next(row for row in body["categories"] if row["id"] == "2_2")
    assert leaf["label"] == "Real Life · Videos" and "count" in leaf


def test_api_builds_rss_and_validates():
    ok = call("GET", "/api/categories/rss?c=2_0&f=0").json()
    assert ok["url"] == "https://sukebei.nyaa.si/?page=rss&c=2_0&f=0"
    assert call("GET", "/api/categories/rss?c=9_9&f=0").status_code == 400


def test_feed_filters_by_category():
    db.init_db()
    repo.upsert_items(
        [
            {
                "infohash": "d" * 40,
                "title": "CAT-001 video",
                "view_url": "https://example/view/1",
                "size_bytes": 2 * 1024**3,
                "seeders": 3,
                "leechers": 0,
                "completed": 0,
                "published_at": 1800000000,
                "category_id": "2_1",
                "category_name": "Real Life - Photobooks / Pictures",
                "trusted": False,
            },
            {
                "infohash": "e" * 40,
                "title": "CAT-002 video",
                "view_url": "https://example/view/2",
                "size_bytes": 2 * 1024**3,
                "seeders": 3,
                "leechers": 0,
                "completed": 0,
                "published_at": 1800000001,
                "category_id": "2_2",
                "category_name": "Real Life - Videos",
                "trusted": True,
            },
        ]
    )
    only_photo = call("GET", "/api/feed?category=2_1&limit=50").json()
    hashes = [item["infohash"] for item in only_photo["items"]]
    assert "d" * 40 in hashes and "e" * 40 not in hashes
    counts = call("GET", "/api/categories").json()["counts"]
    assert counts.get("2_1", 0) >= 1


def test_fetch_category_creates_source_once(monkeypatch):
    """首页点一个还没数据的分类：第一次建源并抓取，第二次复用同一个源。"""
    calls = []

    async def fake_refresh(source):
        calls.append(source["url"])
        return {"ok": True, "items": 75, "new": 42, "hashes": []}

    monkeypatch.setattr("app.feed.refresh_source", fake_refresh)
    body = call("POST", "/api/categories/fetch", json={"category": "1_1", "filter": "0"}).json()
    assert body["created"] is True and body["new"] == 42
    assert calls[-1] == "https://sukebei.nyaa.si/?page=rss&c=1_1&f=0"

    again = call("POST", "/api/categories/fetch", json={"category": "1_1", "filter": "0"}).json()
    assert again["created"] is False and again["source_id"] == body["source_id"]
    assert calls.count("https://sukebei.nyaa.si/?page=rss&c=1_1&f=0") == 2


def test_fetch_category_rejects_bad_id():
    assert call("POST", "/api/categories/fetch", json={"category": "9_9"}).status_code == 400


def test_parent_category_covers_children():
    """`2_0` 这种父分类要能筛出 2_1 + 2_2 的全部条目，条数也要是求和。"""
    db.init_db()
    repo.upsert_items(
        [
            {
                "infohash": "f" * 40,
                "title": "PAR-001",
                "view_url": "https://example/view/3",
                "size_bytes": 1024**3,
                "seeders": 1,
                "leechers": 0,
                "completed": 0,
                "published_at": 1800000002,
                "category_id": "2_2",
                "category_name": "Real Life - Videos",
                "trusted": True,
            }
        ]
    )
    body = call("GET", "/api/feed?category=2_0&limit=50").json()
    assert "f" * 40 in [item["infohash"] for item in body["items"]]

    cats = call("GET", "/api/categories").json()
    parent = next(row for row in cats["categories"] if row["id"] == "2_0")
    kids = sum(row["count"] for row in cats["categories"] if row["parent"] == "2_0")
    assert parent["count"] == kids >= 1


def test_fetch_reuses_source_when_only_filter_changes(monkeypatch):
    """同一分类换过滤档：改这条源的地址，不能再建一条（否则两档互相顶掉）。"""
    from app import feed, sources

    async def fake_refresh(source, target=None):
        return {"ok": True, "items": 0, "new": 0}

    monkeypatch.setattr(feed, "refresh_source", fake_refresh)
    with db.session() as conn:
        conn.execute("DELETE FROM sources")

    first = call("POST", "/api/categories/fetch", json={"category": "1_1", "filter": "0"})
    assert first.status_code == 200
    assert first.json()["created"] is True
    before = sources.list_sources()
    assert len(before) == 1
    assert before[0]["category"] == "1_1"
    assert before[0]["filter"] == "0"

    second = call("POST", "/api/categories/fetch", json={"category": "1_1", "filter": "1"})
    assert second.status_code == 200
    assert second.json()["created"] is False
    after = sources.list_sources()
    assert len(after) == 1
    assert after[0]["id"] == before[0]["id"]
    assert after[0]["filter"] == "1"
    assert "f=1" in after[0]["url"]
