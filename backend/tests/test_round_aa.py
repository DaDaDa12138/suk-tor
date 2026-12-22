"""v2026-12-22a: feed evidence semantics, source quality summary, cache."""

from __future__ import annotations

import asyncio
import time

import pytest

from app import collect_reasons as cr, db, feed, feedparse, source_health, sources


def _xml(extra: str = "", attrs: str = "") -> str:
    return (
        '<rss version="2.0" xmlns:torznab="http://torznab.com/schemas/2015/feed"><channel><item>'
        '<title>synthetic</title>'
        '<enclosure url="magnet:?xt=urn:btih:aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa" length="123"/>'
        '<torznab:attr name="size" value="1073741824"/>'
        + attrs + extra + '</item></channel></rss>'
    )


def test_seeders_explicit_zero_is_preserved_not_missing() -> None:
    r = feedparse.parse_feed(_xml(attrs='<torznab:attr name="seeders" value="0"/>'), observed_at=777)
    it = r.items[0]
    assert it["seeders"] == 0 and it["seeders_status"] == "provided"
    assert it["seeders_source"] == "torznab_attr"
    assert it["seeders_observed_at"] == 777 and it["time_observed_at"] == 777
    assert r.evidence["seeders_zero"] == 1 and r.missing_fields["seeders"] == 0


def test_seeders_missing_stays_none_and_conflict_not_resolved() -> None:
    missing = feedparse.parse_feed(_xml())
    assert missing.items[0]["seeders"] is None
    assert missing.items[0]["seeders_status"] == "missing"
    conflict = feedparse.parse_feed(_xml(
        attrs='<torznab:attr name="seeders" value="0"/><torznab:attr name="seeders" value="9"/>'
    ))
    assert conflict.items[0]["seeders"] is None
    assert conflict.items[0]["seeders_status"] == "conflict"
    assert conflict.conflicts["seeders"] == 1


def test_explicit_midnight_keeps_second_precision() -> None:
    r = feedparse.parse_feed(_xml(attrs='<torznab:attr name="pubdate" value="2026-12-18T00:00:00Z"/>'))
    it = r.items[0]
    assert it["time_precision"] == "second"
    assert it["time_kind"] == "source_published"
    assert it["source_published_at"] == 1797552000


def test_article_date_is_not_source_published_time() -> None:
    xml = _xml('<pubDate>Thu, 17 Dec 2026 12:00:00 GMT</pubDate>')
    r = feedparse.parse_feed(xml)
    it = r.items[0]
    assert it["published_at"] == 0 and it["time_kind"] == "unknown"
    assert it["feed_published_at"] > 0
    assert r.missing_fields["published"] == 0
    assert r.evidence["time_article_only"] == 1


def test_metadata_only_is_not_parse_success_and_keeps_diagnostics() -> None:
    xml = '<rss version="2.0"><channel><item><title>only title</title></item></channel></rss>'
    r = feedparse.parse_feed(xml)
    assert r.kind == "metadata_only"
    assert r.ok is False and r.complete is False
    assert r.evidence["entries_seen"] == 1 and r.evidence["items_dropped"] == 1


def test_mixed_identity_items_and_truncation_are_partial() -> None:
    good = ('<item><title>g</title><enclosure url="magnet:?xt=urn:btih:aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"/>'
            '<torznab:attr name="size" value="1073741824"/></item>')
    bad = '<item><title>no identity</title></item>'
    head = '<rss version="2.0" xmlns:torznab="http://torznab.com/schemas/2015/feed"><channel>'
    r = feedparse.parse_feed(head + good + bad + '</channel></rss>')
    assert len(r.items) == 1 and r.kind == "partial" and r.ok
    assert r.evidence["items_dropped"] == 1
    many = head + good * (feedparse.MAX_ENTRIES + 1) + '</channel></rss>'
    rt = feedparse.parse_feed(many)
    assert rt.truncated and rt.kind == "partial" and rt.complete is False


def test_quality_summary_units_gate_and_translation(monkeypatch) -> None:
    db.init_db()
    with db.session() as conn:
        for table in ("source_rounds", "source_items", "torrents", "sources", "detail_pending"):
            conn.execute(f"DELETE FROM {table}")
    cr.clear_gate("javdb")
    a = sources.save_source({"name": "A", "kind": "javdb", "url": "javdb://a"})
    b = sources.save_source({"name": "B", "kind": "javdb", "url": "javdb://b"})
    c = sources.save_source({"name": "C", "kind": "nyaa", "url": "https://c.example/rss"})
    now = int(time.time())
    sources.mark_run(a["id"], count=3, new=1, stats={"works_scanned": 10})
    sources.record_round(a["id"], True, {"works_scanned": 10}, outcome="ok_new")
    sources.record_round(b["id"], False, {"stop_reason": "rate_limited", "gate_blocked": 1}, outcome="blocked")
    sources.mark_run(c["id"], count=0, new=0, stats={"feed_ok_empty": 1})
    sources.record_round(c["id"], True, {"feed_ok_empty": 1}, outcome="ok_legal_empty")
    cr.set_gate("javdb", "rate_limited", retry_after=600, stage="list")
    try:
        snap = source_health.snapshot(now=now)
    finally:
        cr.clear_gate("javdb")
    items = {x["id"]: x for x in snap["items"]}
    # Shared gate must not rewrite A's own last actual success.
    assert items[a["id"]]["status"] == "ok"
    assert items[a["id"]]["gate"] is not None
    assert items[a["id"]]["gate_blocked"] is False
    assert items[b["id"]]["gate_blocked"] is True
    q = snap["summary"]["quality"]
    assert q["independent_sources"]["total"] == 3
    assert q["independent_sources"]["same_site_groups"] == 2
    assert q["records"]["available"] is True
    assert isinstance(q["records"]["known_records"], int)
    assert isinstance(q["unknown_evidence"]["sum"], (int, type(None)))
    assert len(q["shared_gates"]) == 1 and q["shared_gates"][0]["total"] == 2
    tr = q["translation"]
    assert tr["total"] == tr["ok"] + tr["not_needed"] + tr["pending"] + tr["stale"] + tr["failed"] + tr["giveup"]
    assert q["last_actual"]["counts"].get("ok") == 1
    assert q["last_actual"]["counts"].get("ok_empty") == 1
    assert q["last_actual"]["counts"].get("never") == 1


def test_snapshot_cache_hit_age_and_invalidation() -> None:
    db.init_db()
    with db.session() as conn:
        conn.execute("DELETE FROM sources")
    s = sources.save_source({"name": "Cache", "url": "https://cache.example/rss"})
    now = time.time()
    first = source_health.snapshot_cached(now)
    second = source_health.snapshot_cached(now + 2)
    assert first["cache"]["hit"] is False
    assert second["cache"]["hit"] is True and second["cache"]["age_sec"] == 2
    sources.mark_run(s["id"], count=1, new=1)
    third = source_health.snapshot_cached(now + 3)
    assert third["cache"]["hit"] is False


def test_global_worker_backoff_does_not_rewrite_source_status() -> None:
    db.init_db()
    with db.session() as conn:
        for table in ("source_rounds", "sources"):
            conn.execute(f"DELETE FROM {table}")
    ok_src = sources.save_source({"name": "OK", "kind": "nyaa", "url": "https://ok.example/rss"})
    limited = sources.save_source({"name": "Limited", "kind": "nyaa", "url": "https://limit.example/rss"})
    sources.mark_run(ok_src["id"], count=1, new=1)
    sources.mark_run(limited["id"], count=0, error="429 Too Many Requests")
    feed.BACKOFF_UNTIL = time.time() + 120
    try:
        snap = source_health.snapshot()
    finally:
        feed.BACKOFF_UNTIL = 0.0
    items = {x["id"]: x for x in snap["items"]}
    assert items[ok_src["id"]]["status"] == "ok"
    assert items[ok_src["id"]]["backoff_remaining"] == 0
    assert items[limited["id"]]["status"] == "rate_limited"
    assert items[limited["id"]]["backoff_remaining"] > 0
    assert snap["worker"]["backoff_remaining"] > 0


def test_metadata_only_round_is_not_marked_success(monkeypatch) -> None:
    db.init_db()
    with db.session() as conn:
        for table in ("source_rounds", "sources"):
            conn.execute(f"DELETE FROM {table}")
    s = sources.save_source({"name": "Meta", "kind": "rss", "url": "https://meta.example/rss"})
    async def fake_fetch(kind, source, **kw):
        st = kw.get("stats_out")
        if st is not None:
            st["feed_metadata_only"] = 1
            st["feed_entries"] = 2
        return []
    monkeypatch.setattr("app.sites.fetch", fake_fetch)
    feed.reset_worker_state() if hasattr(feed, "reset_worker_state") else None
    res = asyncio.run(feed.refresh_source(s))
    assert res["ok"] is False and res["outcome"] == "ok_metadata"
    row = sources.list_sources()[0]
    assert row["last_error"]
    snap = source_health.snapshot()
    item = next(x for x in snap["items"] if x["id"] == s["id"])
    assert item["status"] == "metadata_only"
    assert item["result_kind"] == "metadata_only"
