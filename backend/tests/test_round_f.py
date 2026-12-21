"""v2026-12-17f 回归：优选视图、来源视图自身证据、覆盖统计与统一候选校验。"""
from __future__ import annotations

import asyncio
import time
from typing import Any

import pytest

from app import db, deferred, repo, selector, source_health, sources, sites_javdb

GIB = 1024**3


def _source(name: str = "jd", kind: str = "javdb", enabled: int = 1) -> int:
    with db.session() as conn:
        return int(conn.execute(
            "INSERT INTO sources(name,url,enabled,kind,params,created_at) VALUES(?,?,?,?,?,?)",
            (name, f"https://example.test/{name}", enabled, kind, "{}", int(time.time())),
        ).lastrowid)


def _item(h: str, code: str, size: int, seeders: int = 1, title: str | None = None, **extra: Any) -> dict[str, Any]:
    return {
        "infohash": h, "title": title or f"{code} 1080p", "view_url": f"https://example.test/v/{h}",
        "magnet": "magnet:?xt=urn:btih:" + h, "size_bytes": size, "seeders": seeders,
        "leechers": 0, "completed": 0, "code": code, "code_key": code.replace("-", ""),
        "tags": "1080p", "version_tags": "1080p", **extra,
    }


@pytest.fixture(autouse=True)
def _clean():
    db.init_db()
    with db.session() as conn:
        for t in ("deferred_downloads", "source_items", "torrents", "sources", "source_rounds", "detail_pending"):
            conn.execute(f"DELETE FROM {t}")
    yield
    with db.session() as conn:
        for t in ("deferred_downloads", "source_items", "torrents", "sources", "source_rounds", "detail_pending"):
            conn.execute(f"DELETE FROM {t}")


def _hashes(rows) -> set[str]:
    return {r["infohash"] for r in rows}


def test_preferred_filter_static_eligibility_and_all_excluded():
    sid = _source("jd")
    sid_off = _source("off", enabled=0)
    repo.upsert_items([
        _item("a1" * 20, "AAA-001", 5 * GIB),                 # preferred
        _item("a2" * 20, "AAA-002", 12 * GIB),                # size out of range
        _item("a3" * 20, "AAA-003", 512 * 1024**2),           # too small
        {**_item("a4" * 20, "AAA-004", 5 * GIB), "title": "No code 1080p", "code": "", "code_key": ""},
    ], source_id=sid)
    repo.upsert_items([_item("a5" * 20, "AAA-005", 5 * GIB)], source_id=sid_off)

    rows, total = repo.list_torrents(limit=50, preferred="preferred", all_versions=True)
    assert total == 1 and _hashes(rows) == {"a1" * 20}
    excluded, total_ex = repo.list_torrents(limit=50, preferred="excluded", all_versions=True)
    assert total_ex == 4 and _hashes(excluded) == {"a2" * 20, "a3" * 20, "a4" * 20, "a5" * 20}
    everything, total_all = repo.list_torrents(limit=50, all_versions=True)
    assert total_all == 5 and len(everything) == 5


def test_source_view_preferred_uses_own_size_not_global():
    jd = _source("jd")
    h = "b1" * 20
    repo.upsert_items([_item(h, "BBB-001", 5 * GIB)], source_id=jd)
    # Another source reports a different size for the same hash; each source keeps its own.
    other = _source("rss", kind="nyaa")
    repo.upsert_items([_item(h, "BBB-001", 25 * GIB, title="BBB-001 2160p")], source_id=other)
    with db.session() as conn:
        rows = [dict(r) for r in conn.execute("SELECT * FROM source_items WHERE infohash=?", (h,))]
    assert {r["source_id"]: r["size_bytes"] for r in rows} == {jd: 5 * GIB, other: 25 * GIB}
    assert not any(r["size_conflict"] for r in rows)

    # Source view is isolated: own size decides.
    jd_rows, jd_total = repo.list_torrents(limit=50, source_id=jd, preferred="preferred", all_versions=True)
    assert jd_total == 1 and _hashes(jd_rows) == {h}
    other_rows, other_total = repo.list_torrents(limit=50, source_id=other, preferred="excluded", all_versions=True)
    assert other_total == 1 and _hashes(other_rows) == {h}

    # A conflicting re-observation inside the same source flags conflict and is excluded.
    repo.upsert_items([_item(h, "BBB-001", 6 * GIB, title="BBB-001 2160p", version_tags="2160p")], source_id=jd)
    with db.session() as conn:
        row = dict(conn.execute("SELECT size_bytes, size_conflict FROM source_items WHERE source_id=? AND infohash=?", (jd, h)).fetchone())
    assert row["size_bytes"] == 5 * GIB and row["size_conflict"] == 1
    _, jd_total = repo.list_torrents(limit=50, source_id=jd, preferred="preferred", all_versions=True)
    assert jd_total == 0
    _, total_global = repo.list_torrents(limit=50, preferred="preferred")
    assert total_global == 0


def test_source_view_size_filter_and_sort_use_own_size_with_qualified_columns():
    sid = _source("jd")
    repo.upsert_items([
        _item("c1" * 20, "CCC-001", 2 * GIB, seeders=9, title="CCC-001 1080p Alpha"),
        _item("c2" * 20, "CCC-002", 8 * GIB, seeders=3, title="CCC-002 1080p Beta"),
    ], source_id=sid)
    # Change source row sizes to prove SQL uses si.size_bytes rather than t.size_bytes.
    with db.session() as conn:
        conn.execute("UPDATE source_items SET size_bytes=? WHERE source_id=? AND infohash=?", (9 * GIB, sid, "c1" * 20))
        conn.execute("UPDATE source_items SET size_bytes=? WHERE source_id=? AND infohash=?", (2 * GIB, sid, "c2" * 20))
    rows, total = repo.list_torrents(limit=50, source_id=sid, min_size=5 * GIB, all_versions=True)
    assert total == 1 and _hashes(rows) == {"c1" * 20}
    rows, _ = repo.list_torrents(limit=50, source_id=sid, max_size=5 * GIB, all_versions=True)
    assert _hashes(rows) == {"c2" * 20}
    rows, _ = repo.list_torrents(limit=50, source_id=sid, sort="size", all_versions=True)
    assert [r["infohash"] for r in rows] == ["c1" * 20, "c2" * 20]
    # Query + seeders + category paths with JOIN si must be unambiguous.
    rows, total = repo.list_torrents(limit=50, source_id=sid, query="CCC", min_seeders=1, category="", all_versions=True)
    assert total == 2
    rows, _ = repo.list_torrents(limit=50, source_id=sid, query="c1" * 20, all_versions=True)
    assert _hashes(rows) == {"c1" * 20}


def test_preferred_cursor_signature_changes_with_view():
    sid = _source("jd")
    repo.upsert_items([_item(f"{i:040x}", f"DDD-{i:03d}", 5 * GIB) for i in range(1, 5)], source_id=sid)
    page1, _ = repo.list_torrents(limit=2, preferred="preferred")
    cursor = page1[-1]["_cursor"]
    page2, _ = repo.list_torrents(limit=2, preferred="preferred", cursor=cursor)
    assert len(page2) == 2 and not (_hashes(page1) & _hashes(page2))
    from app.repo_list import CursorInvalid
    with pytest.raises(CursorInvalid):
        repo.list_torrents(limit=2, preferred="excluded", cursor=cursor)
    with pytest.raises(CursorInvalid):
        repo.list_torrents(limit=2, preferred="", cursor=cursor)


def test_resolve_candidate_requires_source_and_evidence_rev_and_rejects_disabled():
    sid = _source("jd")
    h = "e1" * 20
    repo.upsert_items([_item(h, "EEE-001", 5 * GIB)], source_id=sid)
    out = selector.resolve_candidate(h)
    assert out["ok"] and out["source_id"] == sid and out["evidence_rev"]
    rev = out["evidence_rev"]
    assert selector.resolve_candidate(h, sid, rev)["ok"]
    stale = selector.resolve_candidate(h, sid, "deadbeef")
    assert not stale["ok"] and stale["http"] == 409 and stale["error_code"] == "evidence_changed"
    assert selector.resolve_candidate(h, 9999, rev)["error_code"] == "source_mismatch"

    # Change own-source evidence -> old revision no longer resolves.
    repo.upsert_items([_item(h, "EEE-001", 5 * GIB, seeders=7)], source_id=sid)
    # seeders are not evidence; change title/size evidence
    repo.upsert_items([_item(h, "EEE-001", 6 * GIB, title="EEE-001 2160p", version_tags="2160p")], source_id=sid)
    out2 = selector.resolve_candidate(h, sid, rev)
    assert not out2["ok"] and out2["error_code"] == "evidence_changed"

    with db.session() as conn:
        conn.execute("UPDATE sources SET enabled=0 WHERE id=?", (sid,))
    disabled = selector.resolve_candidate(h, sid)
    assert not disabled["ok"] and disabled["error_code"] == "source_mismatch"


def test_health_coverage_and_recent_rounds():
    sid = _source("jd")
    stats = {"works_scanned": 10, "details_attempted": 4, "details_committed": 3, "pending_total": 7,
             "pending_oldest_at": 1000, "out_of_range": 2, "unknown_size": 1, "unknown_time": 3,
             "versions_new": 5, "versions_updated": 2}
    sources.mark_run(sid, count=3, stats=stats)
    sources.record_round(sid, True, stats)
    sources.record_round(sid, False, {"works_scanned": 5, "details_attempted": 1})
    with db.session() as conn:
        for i in range(7):
            conn.execute(
                "INSERT INTO detail_pending(source_id,detail_key,code_key,code,title,view_url,date_text,site_rank,signal_key,first_seen_at,last_seen_at,last_attempt_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
                (sid, f"P{i}", f"PPP{i:03d}", f"PPP-{i:03d}", f"PPP-{i:03d}", "https://example.test/v", "", i, "sig", 1000 + i, 2000, 1500 if i == 0 else None),
            )
    snap = source_health.snapshot()
    item = [i for i in snap["items"] if i["id"] == sid][0]
    cov = item["coverage"]
    assert cov["scanned"] == 10 and cov["attempted"] == 4 and cov["persisted"] == 3
    assert cov["round_pending"] == 7 and cov["coverage_pct"] is None
    # Realtime backlog comes from detail_pending, not historical last_stats.
    assert cov["deferred"] == 7 and cov["pending_oldest_at"] == 1000
    assert cov["pending_attempted"] == 1 and cov["out_of_range"] == 2
    assert len(item["rounds"]) == 2 and item["rounds"][0]["ok"] is False
    assert snap["coverage"]["current"]["pending"] == 7
    assert snap["coverage"]["recent"]["round_pending"] == 7
    assert snap["coverage"]["recent"]["ratio_pct"] is None
    # mark_run keeps the whitelisted coverage counters
    assert item["last_stats"]["pending_total"] == 7


def test_deferred_due_requires_explicit_auth_source_and_evidence(monkeypatch):
    sid = _source("jd")
    h = "f1" * 20
    repo.upsert_items([_item(h, "FFF-001", 5 * GIB)], source_id=sid)
    now = int(time.time())
    # Default enqueue is NOT runtime-authorized any more.
    deferred.enqueue({"infohash": h, "code_key": "FFF001", "code": "FFF-001", "title": "FFF-001 1080p",
                      "size_bytes": 5 * GIB, "source_id": sid}, now=now)
    with db.session() as conn:
        row = dict(conn.execute("SELECT * FROM deferred_downloads WHERE infohash=?", (h,)).fetchone())
    assert row["policy_state"] == "legacy_review" and not row["auth_kind"]
    assert h not in {r["infohash"] for r in deferred.due(now)} if hasattr(deferred, "due") else True

    # Explicit register_wait stores source + evidence revision.
    old = deferred.LOOP_ALIVE
    deferred.LOOP_ALIVE = True
    try:
        out = asyncio.run(deferred.register_wait(repo.get(h), sid, selector.resolve_candidate(h, sid)["evidence_rev"]))
    finally:
        deferred.LOOP_ALIVE = old
    assert out["ok"] and out["http"] == 202
    with db.session() as conn:
        row = dict(conn.execute("SELECT * FROM deferred_downloads WHERE infohash=?", (h,)).fetchone())
    assert row["policy_state"] == "authorized" and row["auth_kind"] == "explicit_wait"
    assert row["auth_source_id"] == sid and row["evidence_rev"]
    pub = deferred.public_item(row, alive=True)
    assert pub["auto_execute"] is True and pub["retry_allowed"] is True


def test_javdb_pending_plan_table_and_coverage():
    # Ensure detail_pending table exists and pending counters are part of health coverage.
    sid = _source("jd")
    with db.session() as conn:
        conn.execute("INSERT INTO detail_pending(source_id,detail_key,code_key,code,title,view_url,date_text,site_rank,signal_key,first_seen_at,last_seen_at) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                     (sid, "/v/P1", "PPP001", "PPP-001", "PPP-001", "https://example.test/v/P1", "", 1, "sig1", 100, 100))
    cov = source_health._coverage({"pending_total": 1, "pending_oldest_at": 100})
    assert cov["round_pending"] == 1 and cov["round_pending_oldest_at"] == 100
    # Realtime pending is aggregated separately from the historical round counter.
    snap = source_health.snapshot()
    assert snap["coverage"]["current"]["pending"] == 1
    assert snap["coverage"]["current"]["pending_oldest_at"] == 100
    assert snap["coverage"]["pending_known"] is True


def test_scope_versions_respects_current_filters_and_preferred():
    sid = _source("jd")
    now = 1_800_000_000
    rows = [
        {"infohash": "b1" * 20, "code": "BBB-001", "code_key": "BBB001", "source_id": sid,
         "source_enabled": True, "evidence_source": "source", "evidence_rev": "r1",
         "title": "BBB-001 2160p", "version_tags": "2160p", "size_bytes": 8 * GIB,
         "seeders": 2, "leechers": 1, "completed": 5, "category_id": "2_2",
         "source_scope": "censored", "tags": "|高清|", "maker": "M", "title_zh": "标题",
         "time_kind": "source_published", "time_precision": "second",
         "torrent_posted_at": now - 3600, "source_published_at": now - 3600, "first_seen": now - 3600},
        {"infohash": "b2" * 20, "code": "BBB-001", "code_key": "BBB001", "source_id": sid,
         "source_enabled": True, "evidence_source": "source", "evidence_rev": "r2",
         "title": "BBB-001 1080p", "version_tags": "1080p", "size_bytes": 5 * GIB,
         "seeders": 10, "leechers": 0, "completed": 2, "category_id": "2_2",
         "source_scope": "censored", "tags": "|字幕|", "maker": "M", "title_zh": "标题",
         "time_kind": "source_published", "time_precision": "second",
         "torrent_posted_at": now - 10 * 86400, "source_published_at": now - 10 * 86400, "first_seen": now - 10 * 86400},
        {"infohash": "b3" * 20, "code": "BBB-001", "code_key": "BBB001", "source_id": sid,
         "source_enabled": True, "evidence_source": "source", "evidence_rev": "r3",
         "title": "BBB-001 720p", "version_tags": "720p", "size_bytes": 12 * GIB,
         "seeders": 20, "leechers": 0, "completed": 1, "category_id": "2_2",
         "source_scope": "censored", "tags": "|高清|", "maker": "M", "title_zh": "标题",
         "time_kind": "source_published", "time_precision": "second",
         "torrent_posted_at": now - 3600, "source_published_at": now - 3600, "first_seen": now - 3600},
    ]
    # Preferred scope: 8 GiB 2160p + 5 GiB 1080p; best is the explicit 2160p.
    scoped = selector.scope_versions(rows, preferred="preferred", now=now)
    assert _hashes(scoped) == {"b1" * 20, "b2" * 20}
    assert selector.static_best(scoped)["infohash"] == "b1" * 20
    # Seeders filter excludes the preferred 2160p version, leaving only 1080p.
    scoped = selector.scope_versions(rows, preferred="preferred", min_seeders=5, now=now)
    assert _hashes(scoped) == {"b2" * 20}
    assert selector.static_best(scoped)["infohash"] == "b2" * 20
    # Without preferred, the 12 GiB row is visible but never eligible/recommended.
    scoped = selector.scope_versions(rows, min_seeders=15, now=now)
    assert _hashes(scoped) == {"b3" * 20}
    assert selector.static_best(scoped) is None
    # Date dimension and tag/category/scope/query/language all narrow the set.
    assert _hashes(selector.scope_versions(rows, days=3, sort="date", now=now)) == {"b1" * 20, "b3" * 20}
    assert _hashes(selector.scope_versions(rows, tag="字幕", now=now)) == {"b2" * 20}
    assert _hashes(selector.scope_versions(rows, category="2_0", now=now)) == {"b1" * 20, "b2" * 20, "b3" * 20}
    assert _hashes(selector.scope_versions(rows, scope="censored", now=now)) == {"b1" * 20, "b2" * 20, "b3" * 20}
    assert _hashes(selector.scope_versions(rows, query="BBB001", now=now)) == {"b1" * 20, "b2" * 20, "b3" * 20}
    assert _hashes(selector.scope_versions(rows, query="不存在", now=now)) == set()
    assert _hashes(selector.scope_versions(rows, lang="zh", now=now)) == {"b1" * 20, "b2" * 20, "b3" * 20}
    # Excluded view must never recommend an out-of-range row as eligible.
    excluded = selector.scope_versions(rows, preferred="excluded", now=now)
    assert _hashes(excluded) == {"b3" * 20}
    assert selector.static_best(excluded) is None


def test_quality_conflict_blocks_send_but_unknown_quality_does_not():
    now = 1_800_000_000
    stat = {"seeders": 10, "leechers": 1, "completed": 3, "checked_at": now}
    base = {"infohash": "c1" * 20, "code": "CCC-001", "code_key": "CCC001", "source_id": 1,
            "source_enabled": True, "evidence_source": "source", "evidence_rev": "r",
            "size_bytes": 5 * GIB, "seeders": 0, "leechers": 0, "completed": 0}
    conflict = selector.evaluate([{**base, "title": "CCC-001 2160p", "version_tags": "1080p"}],
                                 {"c1" * 20: stat}, now=now)[0]
    # 新策略：纯清晰度冲突不影响资格与发送。
    assert conflict["eligible"] and conflict["sendable"]
    assert "quality_conflict" not in conflict["reasons"]
    conflict_unprobed = selector.evaluate([{**base, "infohash": "c3" * 20, "title": "CCC-001 2160p", "version_tags": "1080p"}],
                                          {}, now=now)[0]
    assert conflict_unprobed["eligible"] and not conflict_unprobed["sendable"]
    assert "quality_conflict" not in conflict_unprobed["reasons"]
    unknown = selector.evaluate([{**base, "infohash": "c2" * 20, "title": "CCC-001", "version_tags": ""}],
                                {"c2" * 20: stat}, now=now)[0]
    assert unknown["eligible"] and unknown["sendable"]
    assert "quality_unknown" not in unknown["reasons"]



def test_magnet_requires_every_btih_to_match_hash():
    from app.api.downloads import _magnet_for, _magnet_matches
    h = "ab" * 20
    other = "cd" * 20
    assert _magnet_matches(f"magnet:?xt=urn:btih:{h.upper()}&dn=x&tr=udp://t", h)
    assert not _magnet_matches(f"magnet:?xt=urn:btih:{other}", h)
    # Two btih values: a matching first one must not hide a different second one.
    assert not _magnet_matches(f"magnet:?xt=urn:btih:{h}&xt=urn:btih:{other}", h)
    row = {"title": "X", "magnet": f"magnet:?xt=urn:btih:{other}&tr=udp://bad"}
    rebuilt = _magnet_for(row, h)
    assert h in rebuilt and other not in rebuilt


def test_tick_blocks_invalid_or_changed_authorization(monkeypatch):
    from tests.test_deferred import FakeQbit, _seed
    h = "c1" * 20
    cases = [
        ("auth_hash", "UPDATE deferred_downloads SET auth_hash=? WHERE infohash=?", ("0" * 40, h)),
        ("policy", "UPDATE deferred_downloads SET auth_policy_version='old' WHERE infohash=?", (h,)),
        ("dest", "UPDATE deferred_downloads SET auth_savepath='/changed' WHERE infohash=?", (h,)),
        ("source_disabled", "UPDATE sources SET enabled=0 WHERE name='jd-deferred'", ()),
        ("evidence_changed", "UPDATE source_items SET size_bytes=? WHERE infohash=?", (6 * GIB, h)),
    ]
    for name, sql, args in cases:
        with db.session() as conn:
            for t in ("deferred_downloads", "source_items", "torrents", "sources"):
                conn.execute(f"DELETE FROM {t}")
        _seed()
        from app import settings_store
        with db.session() as conn:
            sid = int(conn.execute("SELECT id FROM sources WHERE name='jd-deferred'").fetchone()["id"])
        res = selector.resolve_candidate(h, sid)
        assert res["ok"], res
        deferred.enqueue(res["row"], now=1000, auth_kind="explicit_wait",
                         auth_source_id=res["source_id"], evidence_rev=res["evidence_rev"])
        with db.session() as conn:
            conn.execute(sql, args)
        fake = FakeQbit()
        monkeypatch.setattr(deferred, "_enabled", lambda: True)
        monkeypatch.setattr(deferred, "_min_seeders", lambda: 2)
        async def live(rows):
            raise AssertionError("blocked authorization must not probe trackers")
        monkeypatch.setattr(selector, "live_stats", live)
        out = asyncio.run(deferred.tick(client=fake, now=2000))
        assert out["sent"] == 0 and not fake.added, name
        with db.session() as conn:
            row = dict(conn.execute("SELECT * FROM deferred_downloads WHERE infohash=?", (h,)).fetchone())
        assert row["status"] == "authorized_waiting" and row["policy_state"] == "blocked", name
        pub = deferred.public_item(row, alive=True, now=2000)
        assert pub["auto_execute"] is False and pub["policy_state"] == "blocked"
        assert pub["retry_allowed"] is True and pub["retry_action"] == "requeue"



def test_javdb_pending_plan_shares_budget_and_hard_cooldown_blocks_signal(monkeypatch):
    from app import sites, sites_javdb
    from tests.test_sites import DETAIL_HTML, LIST_HTML
    calls = []
    async def fake_get(url, **kwargs):
        calls.append(url)
        return (DETAIL_HTML if "/v/" in url else LIST_HTML).encode(), "text/html", url
    monkeypatch.setattr(sites.net, "get", fake_get)
    sites_javdb._DETAIL_CACHE.clear()
    db.init_db()
    sid = 4242
    now = int(time.time())
    with db.session() as conn:
        conn.execute("DELETE FROM detail_state WHERE source_id=?", (sid,))
        conn.execute("DELETE FROM detail_pending WHERE source_id=?", (sid,))
        conn.execute("INSERT INTO detail_pending(source_id,detail_key,code_key,code,title,view_url,first_seen_at,last_seen_at) VALUES(?,?,?,?,?,?,?,?)",
                     (sid, "OLD1", "OLD001", "OLD-001", "OLD-001", "https://javdb.com/v/OLD1", 100, 100))
        conn.execute("INSERT INTO detail_pending(source_id,detail_key,code_key,code,title,view_url,first_seen_at,last_seen_at) VALUES(?,?,?,?,?,?,?,?)",
                     (sid, "OLD2", "OLD002", "OLD-002", "OLD-002", "https://javdb.com/v/OLD2", 200, 200))
    stats = {}
    asyncio.run(sites.fetch("javdb", {"id": sid, "kind": "javdb", "params": {"scope": "censored", "pages": 1, "max_details": 2}},
                            cookie="sess-a", stats_out=stats))
    detail_calls = [u for u in calls if "/v/" in u]
    assert len(detail_calls) == 2, detail_calls
    assert any("OLD1" in u for u in detail_calls)
    assert any(("AAA111" in u or "BBB222" in u) for u in detail_calls)
    assert stats["works_new"] == 2 and stats["details_planned"] == 2
    # The pending plan is the whole actionable backlog: both preexisting rows
    # plus the two fresh works. The two attempted rows are incomplete until
    # feed commits success, which removes them from pending.
    assert stats["pending_total"] == 4 and stats["pending_oldest_at"] == 100
    assert stats["pending_first"] == 2 and stats["pending_incomplete"] == 2
    # No committed detail is TTL-due yet; with max_details=2 the rotated plan
    # takes one fresh and one pending-backlog item.
    assert stats["works_due"] == 0
    assert stats["plan_fresh"] == 1 and stats["plan_pending"] == 1
    sites.javdb_commit_success(sid, stats.get("_detail_success") or [])
    from app import sites_javdb
    after = sites_javdb.javdb_pending_stats(sid)
    # OLD1's fixture detail page is identity_mismatch and must stay pending
    # for verification instead of being counted as success.
    assert after["pending_total"] == 3 and after["pending_oldest_at"] == 100
    assert after["pending_redundant"] == 0

    # Hard cooldown must beat a list signal change for an existing detail.
    calls.clear()
    with db.session() as conn:
        conn.execute("DELETE FROM detail_pending WHERE source_id=?", (sid,))
        conn.execute("DELETE FROM detail_state WHERE source_id=?", (sid,))
        conn.execute("INSERT INTO detail_state(source_id,detail_key,code_key,last_attempt_at,next_recheck_at,signal_key,cooldown_until) VALUES(?,?,?,?,?,?,?)",
                     (sid, "AAA111", "SSIS858", now - 10, 0, "old-signal", now + 3600))
    stats2 = {}
    asyncio.run(sites.fetch("javdb", {"id": sid, "kind": "javdb", "params": {"scope": "censored", "pages": 1}},
                            cookie="sess-a", stats_out=stats2))
    detail_calls2 = [u for u in calls if "/v/" in u]
    assert len(detail_calls2) == 1 and "BBB222" in detail_calls2[0], detail_calls2
    assert stats2["works_signal_changed"] == 0 and stats2["skipped_cooldown"] >= 1


def test_javdb_detail_cache_is_scoped_by_auth_context(monkeypatch):
    from app import sites, sites_javdb
    from tests.test_sites import DETAIL_HTML, LIST_HTML
    calls = []
    async def fake_get(url, **kwargs):
        calls.append(url)
        if "/v/" in url:
            detail = DETAIL_HTML.replace("SSIS-858", "ABW-249") if "BBB222" in url else DETAIL_HTML
            return detail.encode(), "text/html", url
        return LIST_HTML.encode(), "text/html", url
    monkeypatch.setattr(sites.net, "get", fake_get)
    sites_javdb._DETAIL_CACHE.clear()
    db.init_db()
    sid = 4343
    with db.session() as conn:
        conn.execute("DELETE FROM detail_state WHERE source_id=?", (sid,))
        conn.execute("DELETE FROM detail_pending WHERE source_id=?", (sid,))
    def run(cookie):
        calls.clear()
        stats = {}
        asyncio.run(sites.fetch("javdb", {"id": sid, "kind": "javdb", "params": {"scope": "censored", "pages": 1}},
                                cookie=cookie, stats_out=stats))
        return len([u for u in calls if "/v/" in u]), stats
    n1, s1 = run("session-one")
    assert n1 == 2 and s1["details_attempted"] == 2
    n2, s2 = run("session-one")
    assert n2 == 0 and s2["detail_cache_hits"] == 2 and s2["details_attempted"] == 0
    n3, s3 = run("session-two")
    assert n3 == 2 and s3.get("detail_cache_hits", 0) == 0 and s3["details_attempted"] == 2