"""v2026-12-17l 回归：游标类型、source_order 归一、优选补集、统一 scope 过滤。"""
from __future__ import annotations

import time

import pytest

from app import db, repo, repo_list, selector
from app.repo_rating import set_rating

GIB = 1024**3


def _source(name: str, kind: str = "javdb", enabled: int = 1) -> int:
    with db.session() as conn:
        return int(conn.execute(
            "INSERT INTO sources(name,url,enabled,kind,params,created_at) VALUES(?,?,?,?,?,?)",
            (name, f"https://example.test/{name}", enabled, kind, "{}", int(time.time())),
        ).lastrowid)


def _item(h: str, code: str, size: int, **extra):
    return {
        "infohash": h, "title": f"{code} 1080p", "view_url": f"https://example.test/v/{h}",
        "magnet": "magnet:?xt=urn:btih:" + h, "size_bytes": size, "seeders": 3,
        "leechers": 0, "completed": 0, "code": code, "code_key": code.replace("-", ""),
        "tags": "1080p", "version_tags": "1080p", **extra,
    }


@pytest.fixture(autouse=True)
def _clean():
    db.init_db()
    with db.session() as conn:
        for t in ("deferred_downloads", "source_items", "torrents", "sources",
                  "source_rounds", "detail_pending", "code_ratings", "downloaded_codes",
                  "download_log", "site_codes"):
            conn.execute(f"DELETE FROM {t}")
    yield
    with db.session() as conn:
        for t in ("deferred_downloads", "source_items", "torrents", "sources",
                  "source_rounds", "detail_pending", "code_ratings", "downloaded_codes",
                  "download_log", "site_codes"):
            conn.execute(f"DELETE FROM {t}")


def test_rating_cursor_accepts_float_and_pages_without_duplicates():
    sid = _source("jd")
    hashes = ["c1" * 20, "c2" * 20, "c3" * 20]
    repo.upsert_items([
        _item(hashes[0], "RAT-001", 5 * GIB),
        _item(hashes[1], "RAT-002", 6 * GIB),
        _item(hashes[2], "RAT-003", 7 * GIB),
    ], source_id=sid)
    set_rating("RAT001", 4.7, 30)
    set_rating("RAT002", 4.5, 20)
    set_rating("RAT003", 4.5, 10)
    seen = []
    cursor = ""
    for _ in range(3):
        rows, total = repo_list.list_torrents(limit=1, sort="rating", cursor=cursor, all_versions=True)
        assert total == 3
        assert len(rows) == 1
        seen.append(rows[0]["infohash"])
        cursor = rows[0]["_cursor"]
    assert seen == hashes
    # 4.5 的游标 k1 必须保持浮点，而不是被 int() 截成 4 后下一页失败
    import json as _json
    vals = _json.loads(cursor)
    assert vals[2] == 4.5 and isinstance(vals[2], float)
    rows, _ = repo_list.list_torrents(limit=1, sort="rating", cursor=cursor, all_versions=True)
    assert rows == []


def test_source_order_without_javdb_source_falls_back_to_date():
    sid = _source("jd")
    repo.upsert_items([_item("d1" * 20, "ORD-001", 5 * GIB)], source_id=sid)
    rows, total = repo_list.list_torrents(limit=10, sort="source_order")
    assert total == 1 and rows[0]["infohash"] == "d1" * 20
    assert repo_list.normalize_sort("source_order", code_source_id=0) == "date"
    assert repo_list.normalize_sort("source_order", code_source_id=sid) == "source_order"


def test_preferred_excluded_is_exact_complement_with_null_size():
    sid = _source("jd")
    # size 0 的行让 preferred_expr 中的 size 比较为假，但 NOT 它不能把行吃掉
    repo.upsert_items([
        _item("e1" * 20, "NUL-001", 5 * GIB),
        _item("e2" * 20, "NUL-002", 0),
    ], source_id=sid)
    with db.session() as conn:
        conn.execute("UPDATE torrents SET size_bytes=NULL WHERE infohash=?", ("e2" * 20,))
    pref, pref_total = repo_list.list_torrents(limit=50, preferred="preferred", all_versions=True)
    excl, excl_total = repo_list.list_torrents(limit=50, preferred="excluded", all_versions=True)
    all_rows, all_total = repo_list.list_torrents(limit=50, all_versions=True)
    assert pref_total == 1 and {r["infohash"] for r in pref} == {"e1" * 20}
    assert excl_total == 1 and {r["infohash"] for r in excl} == {"e2" * 20}
    assert pref_total + excl_total == all_total == 2


def test_scope_versions_mirrors_rating_cover_and_download_filters():
    sid = _source("jd")
    h1, h2, h3 = "f1" * 20, "f2" * 20, "f3" * 20
    repo.upsert_items([
        _item(h1, "SCO-001", 5 * GIB, cover_status="ok"),
        _item(h2, "SCO-001", 6 * GIB, cover_status="pending"),
        _item(h3, "SCO-001", 7 * GIB, cover_status="ok"),
    ], source_id=sid)
    set_rating("SCO001", 4.6, 10)
    with db.session() as conn:
        conn.execute("UPDATE torrents SET cover_status='ok' WHERE infohash IN (?,?)", (h1, h3))
        conn.execute("UPDATE torrents SET cover_status='pending' WHERE infohash=?", (h2,))
        conn.execute("UPDATE torrents SET viewed_at=? WHERE infohash=?", (int(time.time()), h3))
    rows = repo.versions_for_codes(["SCO001"], sid)["SCO001"]
    scoped = selector.scope_versions(rows, min_rating=4.5, cover="yes", hide_viewed=True, source_id=sid)
    assert {r["infohash"] for r in scoped} == {h1}
    sql_rows, total = repo_list.list_torrents(limit=50, source_id=sid, all_versions=True,
                                              min_rating=4.5, cover="yes", hide_viewed=True)
    assert total == 1 and {r["infohash"] for r in sql_rows} == {h1}


def test_days_anchor_is_stable_across_pages():
    sid = _source("jd")
    now = int(time.time())
    repo.upsert_items([_item("g1" * 20, "DAY-001", 5 * GIB)], source_id=sid)
    with db.session() as conn:
        conn.execute("UPDATE source_items SET first_at=? WHERE infohash=?", (now - 2 * 86400, "g1" * 20))
    anchor = now - 86400  # 窗口起点固定；用同一 anchor 翻页不能因墙钟移动而丢行
    rows, total = repo_list.list_torrents(limit=10, days=3, window_anchor=anchor, all_versions=True)
    assert total == 1
    assert repo_list.cursor_anchor(rows[0]["_cursor"]) == anchor
