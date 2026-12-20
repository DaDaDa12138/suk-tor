"""v2026-12-19e: watchlist inbox, discovery window anchor, facet scope, translation CAS, rating parse."""
from __future__ import annotations

import time

from app import db, discovery, repo, repo_list, sites_javdb, watchlist
from tests.test_api import call

GIB = 1024 ** 3
NOW = int(time.time())


def _item(h: str, title: str, size: int = 4 * GIB) -> dict:
    return {
        "infohash": h,
        "title": title,
        "view_url": f"https://example.org/view/{h}",
        "magnet": f"magnet:?xt=urn:btih:{h}",
        "category_id": "2_2",
        "category_name": "Real Life - Videos",
        "size_bytes": size,
        "seeders": 3,
        "published_at": NOW - 60,
        "time_kind": "trusted",
        "trusted": True,
    }


def _reset() -> None:
    db.init_db()
    with db.session() as conn:
        for table in ("source_items", "torrents", "sources", "source_translations", "detail_pending", "work_watchlist"):
            conn.execute(f"DELETE FROM {table}")


def _source(sid: int = 1, enabled: int = 1, lang: str = "zh") -> None:
    with db.session() as conn:
        conn.execute(
            "INSERT OR REPLACE INTO sources(id,name,url,enabled,kind,params) VALUES(?,?,?,?,?,?)",
            (sid, f"s{sid}", f"https://example.org/rss{sid}", enabled, "rss", '{"title_language":"%s"}' % lang),
        )


def test_watchlist_follow_read_same_second_and_unfollow() -> None:
    _reset()
    _source()
    a, b, c = "a" * 40, "b" * 40, "c" * 40
    repo.upsert_items([_item(a, "AAA-001 v1")])
    with db.session() as conn:
        conn.execute("UPDATE torrents SET first_seen=? WHERE infohash=?", (NOW - 1000, a))
        conn.execute("UPDATE source_items SET first_at=? WHERE infohash=?", (NOW - 1000, a))
    created = watchlist.follow("local", "AAA001")
    assert created["created"] is True
    # Old events before following do not pile up as unread.
    assert watchlist.unread_summary("local")["events"] == 0
    repo.upsert_items([_item(b, "AAA-001 v2")])
    summary = watchlist.unread_summary("local")
    assert summary["works"] == 1 and summary["events"] == 1
    assert summary["new_versions"] == 1
    events = watchlist.events_page("local", "AAA001")
    new_ev = next(e for e in events["items"] if e["infohash"] == b)
    assert new_ev["kind"] == "new_version"
    # Mark read up to the version event; same-second later insert must stay unread.
    state = watchlist.mark_read("local", "AAA001", [{"key": new_ev["key"], "at": new_ev["at"]}])
    assert state["unread"] == 0
    boundary = state["state"]["read_through"]
    repo.upsert_items([_item(c, "AAA-001 v3")])
    with db.session() as conn:
        conn.execute("UPDATE torrents SET first_seen=? WHERE infohash=?", (boundary, c))
        conn.execute("UPDATE source_items SET first_at=? WHERE infohash=?", (boundary, c))
    after = watchlist.unread_summary("local")
    assert after["events"] == 1
    # Unfollow removes only the watch row; library history stays.
    assert watchlist.unfollow("local", "AAA001")["removed"] is True
    with db.session() as conn:
        assert conn.execute("SELECT COUNT(*) FROM torrents WHERE code_key='AAA001'").fetchone()[0] == 3
        assert conn.execute("SELECT COUNT(*) FROM work_watchlist").fetchone()[0] == 0


def test_watchlist_relation_event_and_dedupe() -> None:
    _reset()
    _source(1)
    _source(2)
    h = "d" * 40
    item = _item(h, "BBB-002 v1")
    item["source_id"] = 1
    repo.upsert_items([item])
    with db.session() as conn:
        conn.execute("INSERT OR IGNORE INTO source_items(source_id,infohash,first_at,title,size_bytes,magnet) VALUES(1,?,?,?,?,?)", (h, NOW - 500, "BBB-002 v1", 4 * GIB, item["magnet"]))
        conn.execute("UPDATE torrents SET first_seen=? WHERE infohash=?", (NOW - 500, h))
        conn.execute("UPDATE source_items SET first_at=? WHERE source_id=1 AND infohash=?", (NOW - 500, h))
    watchlist.follow("local", "BBB002")
    # Baseline at follow time; the later relation must still be unread.
    with db.session() as conn:
        conn.execute("UPDATE work_watchlist SET followed_at=?, read_through=?, read_keys='[]' WHERE user='local'", (NOW - 100, NOW - 100))
        conn.execute("INSERT INTO source_items(source_id,infohash,first_at,title,size_bytes,magnet) VALUES(2,?,?,?,?,?)", (h, NOW - 10, "BBB-002 v1", 4 * GIB, item["magnet"]))
    ev = watchlist.events_page("local", "BBB002")["items"]
    rel = [e for e in ev if e["kind"] == "new_relation"]
    assert len(rel) == 1 and rel[0]["source_id"] == 2
    assert len([e for e in ev if e["kind"] == "new_version"]) == 1
    s = watchlist.unread_summary("local")
    assert s["new_relations"] == 1 and s["new_versions"] == 0


def test_versions_window_anchor_ignores_later_relation() -> None:
    _reset()
    _source(1)
    _source(2)
    anchor = NOW - 20
    start = anchor - 86400
    old_h, h1 = "e" * 40, "f" * 40
    old_item = _item(old_h, "CCC-003 old")
    old_item["source_id"] = 1
    repo.upsert_items([old_item])
    item = _item(h1, "CCC-003 v1")
    item["source_id"] = 1
    repo.upsert_items([item])
    with db.session() as conn:
        conn.execute("UPDATE torrents SET first_seen=? WHERE infohash=?", (start - 200, old_h))
        conn.execute("UPDATE source_items SET first_at=? WHERE source_id=1 AND infohash=?", (start - 200, old_h))
        conn.execute("UPDATE torrents SET first_seen=? WHERE infohash=?", (start - 150, h1))
        conn.execute("INSERT OR IGNORE INTO source_items(source_id,infohash,first_at,title,size_bytes,magnet) VALUES(1,?,?,?,?,?)", (h1, start + 100, "CCC-003 v1", 4 * GIB, item["magnet"]))
        conn.execute("UPDATE source_items SET first_at=? WHERE source_id=1 AND infohash=?", (start + 100, h1))
        # A later relation for the same hash arrives after the anchor.
        conn.execute("INSERT INTO source_items(source_id,infohash,first_at,title,size_bytes,magnet) VALUES(2,?,?,?,?,?)", (h1, NOW, "CCC-003 v1", 4 * GIB, item["magnet"]))
    rows = repo.versions("CCC003", rel_start=start, rel_anchor=anchor)
    row = next(r for r in rows if r["infohash"] == h1)
    assert int(row.get("_rel_max_at") or 0) == start + 100
    assert discovery.membership(row, "new_relation", start, anchor, source_view=False) is True
    rows_all = repo.versions("CCC003")
    row_all = next(r for r in rows_all if r["infohash"] == h1)
    assert int(row_all.get("_rel_max_at") or 0) > anchor
    assert discovery.membership(row_all, "new_relation", start, anchor, source_view=False) is False
    rows, _total = repo_list.list_torrents(discover="new_relation", days=1, window_anchor=anchor, limit=50)
    assert any(r["infohash"] == h1 for r in rows)


def test_discover_facets_preserve_site_category() -> None:
    _reset()
    _source()
    h = "1" * 40
    item = _item(h, "DDD-004 v1")
    item["category_id"] = "2_2"
    repo.upsert_items([item])
    with db.session() as conn:
        conn.execute("UPDATE torrents SET first_seen=? WHERE infohash=?", (NOW - 10, h))
        conn.execute("UPDATE source_items SET first_at=? WHERE infohash=?", (NOW - 10, h))
    facets = repo_list.discover_facets(days=1, anchor=NOW + 5, category="2_2")
    assert facets["filtered"]["categories"]["new_work"] == 1
    other = repo_list.discover_facets(days=1, anchor=NOW + 5, category="9_9")
    assert other["filtered"]["categories"]["new_work"] == 0


def test_source_translation_cas_and_disabled() -> None:
    _reset()
    _source(1)
    h = "2" * 40
    item = _item(h, "EEE-005 原标题")
    item["source_id"] = 1
    repo.upsert_items([item])
    with db.session() as conn:
        conn.execute("INSERT OR IGNORE INTO source_items(source_id,infohash,first_at,title,size_bytes,magnet) VALUES(1,?,?,?,?,?)", (h, NOW, "EEE-005 原标题", 4 * GIB, item["magnet"]))
        conn.execute("UPDATE source_items SET title=? WHERE source_id=1 AND infohash=?", ("EEE-005 原标题", h))
    old_hash = repo.title_hash("EEE-005 原标题")
    assert repo.set_source_translation(1, h, "EEE-005 中文旧", expected_src_hash=old_hash) is True
    with db.session() as conn:
        conn.execute("UPDATE source_items SET title=? WHERE source_id=1 AND infohash=?", ("EEE-005 新标题", h))
    new_hash = repo.title_hash("EEE-005 新标题")
    assert repo.set_source_translation(1, h, "EEE-005 中文旧", expected_src_hash=old_hash) is False
    assert repo.set_source_translation(1, h, "EEE-005 中文新", expected_src_hash=new_hash) is True
    with db.session() as conn:
        conn.execute("UPDATE sources SET enabled=0 WHERE id=1")
    assert repo.set_source_translation(1, h, "EEE-005 中文禁用", expected_src_hash=new_hash) is False
    with db.session() as conn:
        assert conn.execute("SELECT title_zh FROM source_translations WHERE source_id=1 AND infohash=?", (h,)).fetchone()[0] == "EEE-005 中文新"


def test_rating_parser_strict_numbers() -> None:
    from selectolax.lexbor import LexborHTMLParser as HTMLParser

    def parse(text: str, stars: str = "×4") -> dict:
        html = ('<html><body><div class="panel-block"><strong>評分:</strong>'
                '<span class="value"><span class="score-stars">' + stars + '</span> ' + text + '</span></div></body></html>')
        return sites_javdb._parse_rating_info(HTMLParser(html))

    assert parse("4.4, by 143 users")["score"] == 4.4
    assert parse("4.4, by 143 users")["votes"] == 143
    assert parse("4.4, by 1,234 users")["votes"] == 1234
    assert parse("4.4 / 5 by 143 users")["score"] == 4.4
    bad = parse("12/34")
    assert bad["score"] is None and bad["status"] == "schema_changed"
    no_votes = parse("4.4")
    assert no_votes["score"] == 4.4 and no_votes["votes"] is None
    # Simplified/Traditional Chinese and English share one strict grammar.
    for text in ("4.4 分，由 143 人評分", "4.4分 由 1,234 人评分", "4.4 分 143 人"):
        got = parse(text)
        assert got["status"] == "ok" and got["score"] == 4.4, (text, got)
    assert parse("4.4 分，由 1,234 人評分")["votes"] == 1234
    # A numeric run that is not a labeled score must never become a rating.
    for text in ("143 users", "評分 12/34", "4.4 1234"):
        got = parse(text)
        assert got["score"] is None or got["votes"] is None, (text, got)
    assert parse("4.4", "×4")["score"] == 4.4
    assert parse("0.0, by 0 users")["votes"] == 0


def test_watchlist_api_requires_canonical_code() -> None:
    _reset()
    _source()
    h = "3" * 40
    repo.upsert_items([_item(h, "FFF-006 v1")])
    r = call("PUT", "/api/watchlist/FFF006")
    assert r.status_code == 200 and r.json()["ok"] is True
    body = call("GET", "/api/watchlist").json()
    assert body["total"] == 1 and body["items"][0]["code_key"] == "FFF006"
    codes = call("GET", "/api/watchlist/codes").json()
    assert "FFF006" in codes["codes"]
    assert call("DELETE", "/api/watchlist/FFF006").status_code == 200
    assert call("GET", "/api/watchlist").json()["total"] == 0
    assert call("PUT", "/api/watchlist/NOPE999").status_code == 404
