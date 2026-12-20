"""v2026-12-19c: library discovery, per-source translation, identity and parse gates."""
from __future__ import annotations

import time

from app import db, feedparse, preflight, repo, sites_javdb, source_health
from tests.test_api import call

GIB = 1024 ** 3
NOW = int(time.time())


def _item(h: str, title: str, size: int = 4 * GIB, published: int | None = None) -> dict:
    return {
        "infohash": h,
        "title": title,
        "view_url": f"https://example.org/view/{h}",
        "magnet": f"magnet:?xt=urn:btih:{h}",
        "category_id": "2_2",
        "category_name": "Real Life - Videos",
        "size_bytes": size,
        "seeders": 3,
        "published_at": published if published is not None else NOW - 60,
        "time_kind": "trusted",
        "trusted": True,
    }


def _reset() -> None:
    db.init_db()
    with db.session() as conn:
        for table in ("source_items", "torrents", "sources", "source_translations", "detail_pending"):
            conn.execute(f"DELETE FROM {table}")


def test_discover_counts_library_time_not_publish_time() -> None:
    _reset()
    old = "a" * 40
    new = "b" * 40
    work = "c" * 40
    src = "d" * 40
    with db.session() as conn:
        conn.execute(
            "INSERT INTO sources(id,name,url,enabled,kind,params) VALUES(1,'s1','https://example.org/rss',1,'rss','{\"title_language\":\"zh\"}'),(2,'s2','https://example.org/rss2',1,'rss','{\"title_language\":\"zh\"}')"
        )
    repo.upsert_items([_item(old, "AAA-001 old", published=NOW - 86400 * 30)])
    repo.upsert_items([_item(new, "AAA-001 new"), _item(work, "BBB-002 work"), _item(src, "CCC-003 source")])
    with db.session() as conn:
        conn.execute("UPDATE torrents SET first_seen=? WHERE infohash=?", (NOW - 86400 * 10, old))
        conn.execute("UPDATE source_items SET first_at=? WHERE infohash=?", (NOW - 86400 * 10, old))
        conn.execute("UPDATE torrents SET first_seen=?, source_id=1 WHERE infohash=?", (NOW - 86400 * 10, src))
        conn.execute("UPDATE source_items SET first_at=?, source_id=1 WHERE infohash=?", (NOW - 86400 * 10, src))
        conn.execute(
            "INSERT INTO source_items(source_id,infohash,first_at,title,size_bytes,magnet) VALUES(2,?,?,'CCC-003 source',?,?)",
            (src, NOW - 30, 5 * GIB, f"magnet:?xt=urn:btih:{src}"),
        )
    counts = repo.repo_list.discover_counts(days=1, anchor=int(time.time()) + 10)
    assert counts["categories"]["new_work"] == 1
    assert counts["categories"]["new_version"] == 1
    assert counts["categories"]["new_relation"] == 1
    body = call("GET", "/api/feed?discover=all&days=1&limit=50").json()
    assert body["discover"]["category"] == "all"
    assert body["discover"]["counts"]["window"]["hashes"] == 3
    assert body["discover"]["counts"]["filtered"]["hashes"] == 3
    hashes = {row["infohash"] for row in body["items"]}
    assert old not in hashes and {new, work, src} <= hashes


def test_source_translation_isolation_by_source() -> None:
    _reset()
    h = "e" * 40
    with db.session() as conn:
        conn.execute(
            "INSERT INTO sources(id,name,url,enabled,kind,params) VALUES(1,'s1','https://example.org/rss',1,'rss','{\"title_language\":\"zh\"}'),(2,'s2','https://example.org/rss2',1,'rss','{\"title_language\":\"zh\"}')"
        )
    item = _item(h, "XYZ-009 原标题")
    item["source_id"] = 1
    repo.upsert_items([item])
    with db.session() as conn:
        conn.execute("INSERT INTO source_items(source_id,infohash,first_at,title,size_bytes,magnet) VALUES(1,?,?,?,?,?)", (h, NOW, "XYZ-009 原标题", 4 * GIB, item["magnet"]))
        conn.execute("INSERT INTO source_items(source_id,infohash,first_at,title,size_bytes,magnet) VALUES(2,?,?,?,?,?)", (h, NOW, "XYZ-009 原标题", 4 * GIB, item["magnet"]))
    ok = repo.set_source_translation(1, h, "一号来源译文", status="ok", src_hash=repo.title_hash("XYZ-009 原标题"))
    assert ok
    rows1, _ = repo.list_torrents(source_id=1, all_versions=True, limit=10)
    rows2, _ = repo.list_torrents(source_id=2, all_versions=True, limit=10)
    assert rows1[0]["title_zh"] == "一号来源译文"
    assert rows2[0]["title_zh"] is None and rows2[0]["title_zh_status"] in ("original", "pending")


def test_preflight_requires_hash_size_code_in_same_entry() -> None:
    items = [
        {"infohash": "f" * 40, "magnet": f"magnet:?xt=urn:btih:{'f'*40}", "title": "ABC-001 only hash", "size_bytes": 0},
        {"infohash": "", "magnet": "", "title": "DEF-002 only size", "size_bytes": 5 * GIB},
    ]
    result = feedparse.ParseResult(items=items, entries=2, kind="ok")
    status, readable, candidates = preflight._classify(result)
    assert status == "partial" and readable is True and candidates is False
    good = feedparse.ParseResult(items=[_item("1" * 40, "GHI-003 valid")], entries=1, kind="ok")
    status2, readable2, candidates2 = preflight._classify(good)
    assert status2 == "readable" and readable2 and candidates2


def test_identity_mismatch_is_failure_and_pending() -> None:
    assert "identity_mismatch" in sites_javdb.DETAIL_FAILURE_RESULTS
    assert "identity_mismatch" not in sites_javdb.DETAIL_SUCCESS_RESULTS
    assert "no_magnet" in sites_javdb.DETAIL_SUCCESS_RESULTS
    labels = {
        "identity_pending": source_health._result_kind({"identity_mismatch": 1}, last_error=None, last_new=0, last_count=0),
        "metadata_only": source_health._result_kind({"feed_metadata_only": 1}, last_error=None, last_new=0, last_count=0),
        "new_relation": source_health._result_kind({"ingest_new_relations": 1, "ingest_new_hashes": 0}, last_error=None, last_new=1, last_count=1),
        "new_versions": source_health._result_kind({"ingest_new_hashes": 2}, last_error=None, last_new=2, last_count=2),
        "legal_empty": source_health._result_kind({"feed_ok_empty": 1}, last_error=None, last_new=0, last_count=0),
    }
    assert labels == {
        "identity_pending": "identity_pending",
        "metadata_only": "metadata_only",
        "new_relation": "new_relation",
        "new_versions": "new_versions",
        "legal_empty": "legal_empty",
    }
