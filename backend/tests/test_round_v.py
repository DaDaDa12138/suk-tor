"""v2026-12-20a: authenticated watch scope isolation, revision invalidation, exact read/undo."""
from __future__ import annotations

import time

import pytest

from app import db, repo, repo_list, smart, watchlist
from tests.test_api import call

GIB = 1024 ** 3
NOW = int(time.time())


@pytest.fixture(autouse=True)
def _clean_after_round_v():
    yield
    with db.session() as conn:
        for table in ("source_items", "torrents", "sources", "source_translations",
                      "detail_pending", "work_watchlist", "smart_operations"):
            conn.execute(f"DELETE FROM {table}")


def _item(h: str, title: str, size: int = 4 * GIB, **kw) -> dict:
    d = {
        "infohash": h, "title": title, "view_url": f"https://example.org/view/{h}",
        "magnet": f"magnet:?xt=urn:btih:{h}", "category_id": "2_2",
        "category_name": "Real Life - Videos", "size_bytes": size, "seeders": 3,
        "published_at": NOW - 60, "time_kind": "trusted", "trusted": True,
    }
    d.update(kw)
    return d


def _reset() -> None:
    db.init_db()
    with db.session() as conn:
        for table in ("source_items", "torrents", "sources", "source_translations",
                      "detail_pending", "work_watchlist"):
            conn.execute(f"DELETE FROM {table}")
        conn.execute("INSERT OR REPLACE INTO sources(id,name,url,enabled,kind,params) VALUES(1,'s1','https://example.org/rss',1,'rss','{}')")


def _seed() -> tuple[str, str]:
    a, b = "1" * 40, "2" * 40
    repo.upsert_items([_item(a, "AAA-001 v1"), _item(b, "BBB-002 v1")], source_id=1)
    with db.session() as conn:
        conn.execute("UPDATE torrents SET first_seen=?", (NOW - 3600,))
        conn.execute("UPDATE source_items SET first_at=?", (NOW - 3600,))
    return a, b


def test_watch_sql_isolation_preferred_discover_and_cursor() -> None:
    _reset()
    a, b = _seed()
    watchlist.follow("u1", "AAA001")
    watchlist.follow("u2", "BBB002")
    rows, total = repo_list.list_torrents(watch_user="u1")
    assert total == 1 and [r["infohash"] for r in rows] == [a]
    rows, total = repo_list.list_torrents(watch_user="u2")
    assert total == 1 and [r["infohash"] for r in rows] == [b]
    rows, total = repo_list.list_torrents(watch_user="u3")
    assert total == 0 and rows == []
    rows, total = repo_list.list_torrents(watch_user="u1", preferred="preferred")
    assert total == 1 and rows[0]["infohash"] == a
    rows, total = repo_list.list_torrents(watch_user="u1", discover="all", days=7, window_anchor=NOW)
    assert total == 1 and rows[0]["infohash"] == a
    # A cursor minted under the old watch revision must not survive unfollow.
    rows, total = repo_list.list_torrents(watch_user="u1", limit=1, watch_rev=watchlist.watch_revision("u1"))
    assert rows[0]["_cursor"]
    cursor = rows[0]["_cursor"]
    watchlist.unfollow("u1", "AAA001")
    try:
        repo_list.list_torrents(watch_user="u1", limit=1, cursor=cursor, watch_rev=watchlist.watch_revision("u1"))
        raise AssertionError("stale watch cursor accepted")
    except repo_list.CursorInvalid:
        pass


def test_watch_undo_is_revision_cas_and_follow_rebuild() -> None:
    _reset()
    a, b = _seed()
    watchlist.follow("u1", "AAA001")
    repo.upsert_items([_item("3" * 40, "AAA-001 v2")])
    repo.upsert_items([_item("4" * 40, "AAA-001 v3")])
    events = watchlist.events_page("u1", "AAA001")["items"]
    first = events[0]
    second = next(e for e in events if e["key"] != first["key"])
    r1 = watchlist.mark_read("u1", "AAA001", [{"key": first["key"], "at": first["at"]}])
    r2 = watchlist.mark_read("u1", "AAA001", [{"key": second["key"], "at": second["at"]}])
    # Two tabs: the older undo token is stale once a newer read revision exists.
    try:
        watchlist.restore_read("u1", "AAA001", r1["undo_token"])
        raise AssertionError("stale undo accepted")
    except ValueError as exc:
        assert "已阅状态已变化" in str(exc)
    assert watchlist.unread_summary("u1")["events"] == 0
    # Current undo restores only the second key; the first stays read.
    watchlist.restore_read("u1", "AAA001", r2["undo_token"])
    ev = {e["key"]: e["read"] for e in watchlist.events_page("u1", "AAA001")["items"]}
    assert ev[first["key"]] is True and ev[second["key"]] is False
    # Undo token from before unfollow cannot apply after re-follow.
    r3 = watchlist.mark_read("u1", "AAA001", [{"key": second["key"], "at": second["at"]}])
    watchlist.unfollow("u1", "AAA001")
    watchlist.follow("u1", "AAA001")
    try:
        watchlist.restore_read("u1", "AAA001", r3["undo_token"])
        raise AssertionError("undo survived follow rebuild")
    except ValueError:
        pass


def test_watch_mark_read_does_not_swallow_unshown_older_event() -> None:
    _reset()
    a, b = _seed()
    with db.session() as conn:
        conn.execute("UPDATE torrents SET first_seen=? WHERE infohash=?", (NOW - 2000, a))
    state = watchlist.follow("u1", "AAA001")
    base = int(state["state"]["followed_at"])
    older, newer = "3" * 40, "4" * 40
    repo.upsert_items([_item(older, "AAA-001 v2"), _item(newer, "AAA-001 v3")])
    with db.session() as conn:
        conn.execute("UPDATE torrents SET first_seen=? WHERE infohash=?", (base + 1, older))
        conn.execute("UPDATE torrents SET first_seen=? WHERE infohash=?", (base + 2, newer))
    events = watchlist.events_page("u1", "AAA001")["items"]
    assert len(events) >= 2
    newest = events[0]
    assert newest["infohash"] == newer
    watchlist.mark_read("u1", "AAA001", [{"key": newest["key"], "at": newest["at"]}])
    remaining = [e for e in watchlist.events_page("u1", "AAA001")["items"] if not e["read"]]
    assert len(remaining) == 1 and remaining[0]["infohash"] == older


def test_scope_token_binds_watch_revision() -> None:
    _reset()
    _seed()
    watchlist.follow("u1", "AAA001")
    scope = {"watch": True, "watch_user": "u1", "watch_rev": watchlist.watch_revision("u1")}
    tok, _ = smart.mint_scope_token("u1", "work", "AAA001", smart.normalize_scope(scope))
    ok = smart.verify_scope_token(tok, "u1")
    assert ok["scope"]["watch_rev"] == scope["watch_rev"]
    watchlist.unfollow("u1", "AAA001")
    assert smart.verify_scope_token(tok, "u1")["scope"]["watch_rev"] != watchlist.watch_revision("u1")


def test_get_code_honours_ordinary_days_and_sort() -> None:
    _reset()
    a, b = _seed()
    repo.upsert_items([_item("5" * 40, "AAA-001 v2", published_at=NOW - 20 * 86400)])
    with db.session() as conn:
        conn.execute("UPDATE torrents SET first_seen=? WHERE infohash=?", (NOW - 20 * 86400, "5" * 40))
        conn.execute("UPDATE torrents SET published_at=?, source_published_at=?, time_kind='source_published', torrent_posted_at=? WHERE infohash=?", (NOW - 120, NOW - 120, NOW - 120, a))
        conn.execute("UPDATE torrents SET published_at=?, source_published_at=?, time_kind='source_published', torrent_posted_at=? WHERE infohash=?", (NOW - 20 * 86400, NOW - 20 * 86400, NOW - 20 * 86400, "5" * 40))
    body = call("GET", "/api/codes/AAA001?days=1&sort=published").json()
    hashes = {v["infohash"] for v in body["hit_items"]}
    assert a in hashes and "5" * 40 not in hashes
    scope = body["scope"]
    assert scope["sort"] == "published" and scope["days"] == 1
    body2 = call("GET", "/api/codes/AAA001?days=0&sort=date").json()
    assert {"5" * 40, a}.issubset({v["infohash"] for v in body2["all_items"]})


def test_rating_failure_keeps_valid_evidence_and_records_attempt() -> None:
    from app import repo_rating
    _reset()
    with db.session() as conn:
        conn.execute("DELETE FROM code_ratings WHERE code_key='AAA001'")
    repo_rating.set_rating("AAA001", 4.25, 12, url="https://example.org/good",
                           detail_id="good-detail")
    repo_rating.set_rating("AAA001", None, None, status="error", error="timeout",
                           url="https://example.org/failed-attempt", detail_id="bad-detail")
    row = repo_rating.rating_of("AAA001")
    assert row["score"] == 4.25 and row["votes"] == 12 and row["status"] == "ok"
    assert row["url"] == "https://example.org/good"
    assert row["verified_detail_id"] == "good-detail"
    assert row["attempt_status"] == "error"
    assert row["attempt_url"] == "https://example.org/failed-attempt"
    assert row["attempt_detail_id"] == "bad-detail"
    # Unknown votes stay NULL, never a fabricated 0.
    repo_rating.set_rating("AAA002", 3.5, None, url="https://example.org/u", detail_id="u")
    assert repo_rating.rating_of("AAA002")["votes"] is None
    # A later valid rating replaces the evidence and clears the failure streak.
    repo_rating.set_rating("AAA001", 4.5, 13, url="https://example.org/new", detail_id="new-detail")
    row2 = repo_rating.rating_of("AAA001")
    assert row2["score"] == 4.5 and row2["url"] == "https://example.org/new"
    assert row2["consecutive_failures"] == 0 and row2["attempt_status"] == "ok"


def test_detail_partial_never_counts_as_success() -> None:
    from app import sites_javdb
    assert "detail_partial" in sites_javdb.DETAIL_FAILURE_RESULTS
    assert "detail_partial" not in sites_javdb.DETAIL_SUCCESS_RESULTS


def test_smart_watch_scope_revision_rejects_stale_token_without_add(monkeypatch) -> None:
    from app import selector
    from app.api import downloads
    from tests.test_round_i import FakeQbit, _mint, _seed_abc, _smart, _source, _live
    _reset()
    with db.session() as conn:
        conn.execute("DELETE FROM smart_operations")
    sid = _source()
    _seed_abc(sid)
    fake = FakeQbit()
    monkeypatch.setattr(downloads, "shared_client", lambda: fake)
    monkeypatch.setattr(selector, "live_stats", _live({"a" * 40: 30, "b" * 40: 25, "c" * 40: 20}))
    watchlist.follow("anonymous", "ABC001")
    token = _mint("work", "ABC001", watch="1")
    # Unfollowing invalidates an already-minted scope token before any write.
    watchlist.unfollow("anonymous", "ABC001")
    body = _smart({"request_id": "req-v-watch-stale", "mode": "work", "code_key": "ABC001", "scope_token": token}).json()
    assert body["status"] == "scope_changed", body
    assert fake.add_calls == 0
    # Re-following creates a new watch revision; the old token stays invalid.
    watchlist.follow("anonymous", "ABC001")
    body2 = _smart({"request_id": "req-v-watch-refollow", "mode": "work", "code_key": "ABC001", "scope_token": token}).json()
    assert body2["status"] == "scope_changed" and fake.add_calls == 0
    # A fresh token for the current watch revision sends at most one valid version.
    fresh = _mint("work", "ABC001", watch="1")
    body3 = _smart({"request_id": "req-v-watch-fresh", "mode": "work", "code_key": "ABC001", "scope_token": fresh}).json()
    assert body3["status"] == "sent", body3
    assert fake.add_calls == 1
    assert body3["selected"]["infohash"] == "a" * 40


def test_source_translation_rechecks_enabled_and_preference_inside_transaction() -> None:
    _reset()
    h = "3" * 40
    _seed()
    with db.session() as conn:
        conn.execute("UPDATE sources SET params=? WHERE id=1", ('{"title_language":"zh"}',))
        conn.execute(
            "INSERT OR REPLACE INTO source_items(source_id,infohash,first_at,title,size_bytes,magnet)"
            " VALUES(1,?,?,?,?,?)",
            (h, NOW - 60, "SRC-003 original", 4 * GIB, f"magnet:?xt=urn:btih:{h}"),
        )
    rev = repo.title_hash("SRC-003 original")
    assert repo.set_source_translation(1, h, "中文译文", expected_src_hash=rev) is True
    # Switching the source back to original titles rejects both success and failure writes.
    with db.session() as conn:
        conn.execute("UPDATE sources SET params=? WHERE id=1", ('{"title_language":"original"}',))
    assert repo.set_source_translation(1, h, "不应写入", expected_src_hash=rev) is False
    assert repo.mark_source_translation_failed(1, h, src_hash=rev) == 0
    with db.session() as conn:
        row = conn.execute("SELECT status,title_zh,attempts FROM source_translations WHERE source_id=1 AND infohash=?", (h,)).fetchone()
    assert row["status"] == "ok" and row["title_zh"] == "中文译文" and row["attempts"] == 0
    # Re-enabling Chinese allows a new revision write; disabling the source blocks it again.
    with db.session() as conn:
        conn.execute("UPDATE sources SET params=?, enabled=1 WHERE id=1", ('{"title_language":"zh"}',))
        conn.execute("UPDATE source_items SET title=? WHERE source_id=1 AND infohash=?", ("SRC-003 v2", h))
    rev2 = repo.title_hash("SRC-003 v2")
    assert repo.set_source_translation(1, h, "新译文", expected_src_hash=rev2) is True
    with db.session() as conn:
        conn.execute("UPDATE sources SET enabled=0 WHERE id=1")
    assert repo.set_source_translation(1, h, "禁用后不写", expected_src_hash=rev2) is False
    assert repo.mark_source_translation_failed(1, h, src_hash=rev2) == 0


def test_source_view_search_uses_own_title_and_effective_translation() -> None:
    _reset()
    h = "4" * 40
    with db.session() as conn:
        conn.execute("INSERT OR IGNORE INTO sources(id,name,url,enabled,kind,params) VALUES(2,'s2','https://example.org/rss2',1,'rss','{}')")
    repo.upsert_items([_item(h, "SRC2 BETA GLOBAL")], source_id=2)
    repo.upsert_items([_item(h, "SRC1 ALPHA TITLE")], source_id=1)
    rows, total = repo_list.list_torrents(source_id=1, query="SRC2", limit=10)
    assert total == 0 and rows == []
    rows, total = repo_list.list_torrents(source_id=1, query="SRC1", limit=10)
    assert total == 1 and rows[0]["infohash"] == h
    # Effective Chinese translation for the requested source is searchable.
    with db.session() as conn:
        conn.execute("UPDATE sources SET params=? WHERE id=1", ('{"title_language":"zh"}',))
    assert repo.set_source_translation(1, h, "一号来源中文标题", expected_src_hash=repo.title_hash("SRC1 ALPHA TITLE")) is True
    rows, total = repo_list.list_torrents(source_id=1, query="一号来源", limit=10)
    assert total == 1 and rows[0]["infohash"] == h
    rows, total = repo_list.list_torrents(source_id=2, query="一号来源", limit=10)
    assert total == 0
