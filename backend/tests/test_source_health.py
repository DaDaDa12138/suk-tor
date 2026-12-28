from __future__ import annotations

import asyncio
import json
import sqlite3
import time

import httpx
import pytest

from app import db, feed, redact, sources, settings_store
from app.main import app
from app.schema import SCHEMA


def reset_feed() -> None:
    feed.RUNNING_SOURCE_ID = None
    feed.RUNNING_SOURCE_NAME = None
    feed.RUNNING_SINCE = 0.0
    feed.NEXT_RUN = 0.0
    feed.BACKOFF_UNTIL = 0.0
    feed._RETRY_INFLIGHT = None
    feed._RETRY_TASK = None
    feed._LAST_MANUAL_RETRY.clear()
    feed.LAST_TICK = 0.0
    feed.LAST_RUN = 0.0
    feed.RUNS = 0
    feed.FAILS = 0
    feed.LOOP_ERROR = None
    feed._refresh_lock = asyncio.Lock()


@pytest.fixture()
def clean():
    db.init_db()
    with db.session() as conn:
        conn.execute("DELETE FROM sources")
        conn.execute("DELETE FROM torrents")
    settings_store.set_many({"feed.url": "https://sukebei.nyaa.si/?page=rss&c=2_2&f=2"})
    reset_feed()
    yield
    reset_feed()


def call(method: str, path: str, **kw):
    async def run():
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            return await client.request(method, path, **kw)

    return asyncio.run(run())


def test_sanitize_error_hides_secrets_and_stack() -> None:
    raw = """Traceback (most recent call last):
  File "/app/feed.py", line 10, in refresh
    raise RuntimeError("boom")
RuntimeError: 429 Too Many Requests https://user:pass@proxy.example/sub?token=abc123 Cookie: session=supersecret; Authorization: Bearer tok_123456
"""
    out = redact.sanitize_error(raw)
    assert "429" in out
    assert "http" not in out
    assert "supersecret" not in out
    assert "tok_123456" not in out
    assert "Traceback" not in out
    assert "user:pass" not in out
    assert len(out) <= 240
    assert "限流" in redact.advice_for_error(raw)


def test_mark_run_tracks_last_success_and_preserves_on_failure(clean) -> None:
    source = sources.save_source({"name": "A", "url": "https://a.example/rss"})
    sources.mark_run(source["id"], count=2, new=3)
    row = sources.get_source(source["id"])
    assert row["last_ok"] and row["last_ok"] == row["last_run"]
    assert row["last_new"] == 3

    sources.mark_run(source["id"], count=0, error="connection reset https://secret.example/sub?token=x")
    row = sources.get_source(source["id"])
    assert row["last_ok"] and row["last_new"] == 3
    assert "http" not in row["last_error"]
    assert "secret.example" not in row["last_error"]
    assert row["last_count"] == 0


def test_migrate_adds_health_columns_to_old_sources() -> None:
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.executescript(SCHEMA)
    conn.execute("ALTER TABLE sources DROP COLUMN last_ok")
    conn.execute("ALTER TABLE sources DROP COLUMN last_new")
    db._migrate(conn)
    cols = {row["name"] for row in conn.execute("PRAGMA table_info(sources)")}
    assert {"last_ok", "last_new"} <= cols


def test_health_snapshot_states_and_redaction(clean) -> None:
    disabled = sources.save_source(
        {"name": "Disabled", "url": "https://d.example/rss", "enabled": False}
    )
    never = sources.save_source({"name": "Never", "url": "https://n.example/rss"})
    ok_empty = sources.save_source({"name": "Empty", "url": "https://e.example/rss"})
    ok = sources.save_source({"name": "OK", "url": "https://o.example/rss"})
    failed = sources.save_source({"name": "Failed", "url": "https://f.example/rss"})
    unknown = sources.save_source({"name": "Old", "url": "https://old.example/rss"})
    running = sources.save_source({"name": "Running", "url": "https://r.example/rss"})

    sources.mark_run(ok_empty["id"], count=0, new=0)
    sources.mark_run(ok["id"], count=2, new=1)
    sources.mark_run(failed["id"], count=0, error="429 Too Many Requests https://user:pass@proxy.example/sub?token=secret Cookie: sid=abc")
    sources.mark_run(running["id"], count=0, new=0)
    with db.session() as conn:
        conn.execute(
            "UPDATE sources SET last_run=?, last_ok=NULL, last_new=NULL, last_error=NULL WHERE id=?",
            (int(time.time()), unknown["id"]),
        )

    feed.LAST_TICK = time.time()
    feed.RUNNING_SOURCE_ID = running["id"]
    feed.RUNNING_SOURCE_NAME = "Running"
    feed.RUNNING_SINCE = time.time()

    body = call("GET", "/api/sources/health").json()
    items = {item["id"]: item for item in body["items"]}
    assert items[disabled["id"]]["status"] == "disabled"
    assert items[never["id"]]["status"] == "never"
    assert items[ok_empty["id"]]["status"] == "ok_empty"
    assert items[ok["id"]]["status"] == "ok"
    assert items[failed["id"]]["status"] == "rate_limited"
    assert items[unknown["id"]]["status"] == "unknown"
    assert items[running["id"]]["status"] == "running"
    assert items[failed["id"]]["retry_allowed"] is False
    assert "http" not in items[failed["id"]]["last_error"]
    assert "secret" not in items[failed["id"]]["last_error"]
    assert items[failed["id"]]["last_advice"]
    assert body["summary"]["total"] == 7
    for item in body["items"]:
        assert "url" not in item
        assert "params" not in item
    assert "user:pass" not in str(body)
    assert "secret" not in str(body)


def test_health_backoff_and_next_run(clean) -> None:
    source = sources.save_source(
        {"name": "JavDB", "kind": "javdb", "url": "javdb://default", "params": {"scope": "censored"}}
    )
    sources.mark_run(source["id"], count=1, new=1)
    now = time.time()
    feed.LAST_TICK = now
    feed.NEXT_RUN = now + 600
    feed.BACKOFF_UNTIL = now + 120
    body = call("GET", "/api/sources/health").json()
    item = body["items"][0]
    # 全局后台退避只影响排期，不改写来源自己的最近成功结果。
    assert item["status"] == "ok"
    assert item["backoff_remaining"] == 0
    assert item["rate_limit_remaining"] > 0
    assert item["next_run_at"] >= int(now + 600)
    assert item["retry_allowed"] is False
    assert body["worker"]["backoff_remaining"] > 0


def test_health_javdb_interval_not_labeled_rate_limited(clean) -> None:
    source = sources.save_source(
        {"name": "JavDB", "kind": "javdb", "url": "javdb://default", "params": {"scope": "censored"}}
    )
    sources.mark_run(source["id"], count=3, new=2)
    body = call("GET", "/api/sources/health").json()
    item = body["items"][0]
    assert item["status"] == "ok"
    assert item["rate_limit_remaining"] > 0
    assert item["retry_allowed"] is False
    assert "JavDB" in item["retry_reason"]


def test_health_sanitizes_source_name_and_expires_rate_limit_cooldown(clean) -> None:
    named = sources.save_source(
        {
            "name": "https://user:pass@proxy.example/sub?token=abc",
            "url": "https://n.example/rss",
        }
    )
    cooled = sources.save_source({"name": "Cooled", "url": "https://c.example/rss"})
    sources.mark_run(cooled["id"], count=0, error="429 Too Many Requests")
    with db.session() as conn:
        conn.execute(
            "UPDATE sources SET last_run=? WHERE id=?",
            (int(time.time()) - feed.RATE_LIMIT_RETRY_COOLDOWN_SEC - 1, cooled["id"]),
        )
    body = call("GET", "/api/sources/health").json()
    items = {item["id"]: item for item in body["items"]}
    assert "http" not in items[named["id"]]["name"]
    assert "user:pass" not in items[named["id"]]["name"]
    assert "token" not in items[named["id"]]["name"]
    assert items[cooled["id"]]["status"] == "failed"
    assert items[cooled["id"]]["retry_allowed"] is True


def test_loop_result_resets_fails_and_ignores_busy(clean) -> None:
    feed.FAILS = 3
    feed.LOOP_ERROR = "old"
    feed.BACKOFF_UNTIL = time.time() + 100
    feed._apply_result({"ok": True, "results": []})
    assert feed.FAILS == 0
    assert feed.LOOP_ERROR is None
    assert feed.BACKOFF_UNTIL == 0.0

    feed._apply_result({"ok": False, "results": [{"error": "429 https://x.example/secret"}]})
    assert feed.FAILS == 1
    assert "http" not in feed.LOOP_ERROR

    feed._apply_result({"ok": False, "busy": True, "results": []})
    assert feed.FAILS == 1


def test_retry_blocked_during_backoff_and_javdb_interval(clean) -> None:
    source = sources.save_source({"name": "A", "url": "https://a.example/rss"})
    feed.BACKOFF_UNTIL = time.time() + 120
    blocked = feed.start_retry(source["id"])
    assert blocked["ok"] is False
    assert blocked["code"] == "backoff"
    assert blocked["retry_after"] > 0

    reset_feed()
    javdb = sources.save_source(
        {"name": "J", "kind": "javdb", "url": "javdb://default", "params": {"scope": "censored"}}
    )
    sources.mark_run(javdb["id"], count=0, new=0)
    blocked = feed.start_retry(javdb["id"])
    assert blocked["ok"] is False
    assert blocked["code"] == "rate_limited"
    assert blocked["retry_after"] > 0

    feed.BACKOFF_UNTIL = time.time() + 120
    resp = call("POST", f"/api/sources/{source['id']}/retry")
    assert resp.status_code == 429
    assert resp.json()["code"] == "backoff"


def test_retry_blocked_by_recent_rate_limit_error(clean) -> None:
    source = sources.save_source({"name": "A", "url": "https://a.example/rss"})
    sources.mark_run(source["id"], count=0, error="429 Too Many Requests")
    resp = call("POST", f"/api/sources/{source['id']}/retry")
    assert resp.status_code == 429
    body = resp.json()
    assert body["code"] == "rate_limited"
    assert body["retry_after"] > 0


def test_retry_endpoint_prevents_duplicates_and_completes(clean, monkeypatch) -> None:
    source = sources.save_source({"name": "A", "url": "https://a.example/rss"})
    calls: list[int] = []
    gate = asyncio.Event()

    async def fake_refresh(item: dict) -> dict:
        calls.append(item["id"])
        await gate.wait()
        sources.mark_run(item["id"], count=1, new=1)
        return {"source": item["name"], "ok": True, "items": 1, "new": 1, "hashes": []}

    monkeypatch.setattr(feed, "refresh_source", fake_refresh)

    async def run():
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            first = await client.post(f"/api/sources/{source['id']}/retry")
            second = await client.post(f"/api/sources/{source['id']}/retry")
            gate.set()
            await feed.wait_retry()
            return first, second

    first, second = asyncio.run(run())
    assert first.status_code == 202
    assert first.json()["started"] is True
    assert second.status_code == 409
    assert second.json()["code"] == "busy"
    assert calls == [source["id"]]
    row = sources.get_source(source["id"])
    assert row["last_ok"] and row["last_new"] == 1


def _pending_row(source_id: int, key: str, first_seen: int, signal: str = "sig") -> tuple:
    return (source_id, key, "C" + key, "C" + key, "合成标题", "https://example.invalid/x", "2026-01-01", 1,
            signal, first_seen, first_seen)


def test_pending_stats_exposes_truncation_over_5000(clean) -> None:
    from app import sites, source_health

    src = sources.save_source(
        {"name": "JavDB 合成", "kind": "javdb", "url": "javdb://default", "params": {"scope": "censored"}}
    )
    now = int(time.time())
    with db.session() as conn:
        conn.executemany(
            "INSERT INTO detail_pending(source_id,detail_key,code_key,code,title,view_url,date_text,site_rank,"
            "signal_key,first_seen_at,last_seen_at) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
            [_pending_row(src["id"], f"k{i:05d}", now - (5004 - i)) for i in range(5005)],
        )
    stats = sites.javdb_pending_stats(src["id"], now)
    assert stats["pending_total_rows"] == 5005
    assert stats["pending_scanned"] == 5000
    assert stats["pending_truncated"] == 1
    assert stats["pending_complete"] == 0
    # 前缀统计仍然是 5000，不是 0；但不能被当作全量。
    assert stats["pending_total"] == 5000
    assert stats["pending_oldest_at"] == now - 5004
    assert stats["pending_physical_oldest_at"] == now - 5004
    body = source_health.snapshot(now)
    item = next(i for i in body["items"] if i["id"] == src["id"])
    assert item["coverage"]["plan"]["pending_truncated"] == 1
    assert item["coverage"]["plan"]["pending_total_rows"] == 5005
    assert item["coverage"]["plan"]["pending_scanned"] == 5000
    assert body["summary"]["plan_complete"] is False
    assert body["coverage"]["current"]["plan"]["complete"] is False
    assert body["coverage"]["current"]["plan"]["truncated"] == 1
    assert body["coverage"]["current"]["plan"]["total_rows"] == 5005
    assert body["coverage"]["current"]["plan"]["scanned"] == 5000


def test_schedulable_pending_rows_skips_cooldown_and_unknown_prefix(clean) -> None:
    from app import sites_javdb

    src = sources.save_source(
        {"name": "JavDB 合成", "kind": "javdb", "url": "javdb://default", "params": {"scope": "censored"}}
    )
    now = int(time.time())
    with db.session() as conn:
        conn.executemany(
            "INSERT INTO detail_pending(source_id,detail_key,code_key,code,title,view_url,date_text,site_rank,"
            "signal_key,first_seen_at,last_seen_at) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
            [_pending_row(src["id"], f"cool{i:05d}", now - 100000 + i) for i in range(2005)]
            + [_pending_row(src["id"], f"unk{i:05d}", now - 1000 + i, signal="") for i in range(5)]
            + [_pending_row(src["id"], "action", now)],
        )
        conn.executemany(
            "INSERT INTO detail_state(source_id,detail_key,code_key,last_success_at,next_recheck_at,last_result,fail_count,cooldown_until,signal_key,attempted_signal_key) VALUES(?,?,?,?,?,?,?,?,?,?)",
            [(src["id"], f"cool{i:05d}", f"Ccool{i:05d}", now - 5000, now - 10, "ok", 0, now + 3600, "sig", "sig")
             for i in range(2005)]
            + [(src["id"], f"unk{i:05d}", f"Cunk{i:05d}", now - 5000, now + 3600, "ok", 0, 0, None, None)
               for i in range(5)],
        )
    with db.session() as conn:
        rows = sites_javdb._schedulable_pending_rows(conn, src["id"], now, limit=2000)
    assert [r["detail_key"] for r in rows] == ["action"]


def test_round_detail_distinguishes_read_failure_from_missing(clean) -> None:
    from app import source_health

    sid = sources.save_source({"name": "A", "url": "https://a.example/rss"})["id"]
    other = sources.save_source({"name": "B", "url": "https://b.example/rss"})["id"]
    with db.session() as conn:
        rid = conn.execute(
            "INSERT INTO source_rounds(source_id, at, ok, stats) VALUES(?,?,?,?)",
            (sid, 1700000000, 1, json.dumps({"outcome": "ok_no_new", "private": "hidden"})),
        ).lastrowid
    path = f"/api/sources/health/rounds/{rid}?source_id={sid}"
    original = call("GET", path)
    assert original.status_code == 200
    row = original.json()
    assert (row["id"], row["source_id"], row["stats"]) == (rid, sid, {"outcome": "ok_no_new"})
    for round_id, source_id in ((rid + 1, sid), (1 << 63, sid), (rid, other)):
        missing = call("GET", f"/api/sources/health/rounds/{round_id}?source_id={source_id}")
        assert missing.status_code == 404
        assert missing.json() == {"detail": "round not found"}

    # Only fail reads of source_rounds on this connection; leave the record intact.
    def deny_round_read(action, table, *_):
        if action == sqlite3.SQLITE_READ and table == "source_rounds":
            return sqlite3.SQLITE_DENY
        return sqlite3.SQLITE_OK

    with db.atomic() as conn:
        conn.set_authorizer(deny_round_read)
        failed = call("GET", path)
        assert failed.status_code == 503
        assert failed.json() == {"detail": "round temporarily unavailable"}
        with pytest.raises(sqlite3.DatabaseError):
            source_health.round_detail(rid)

    recovered = call("GET", path)
    assert recovered.status_code == 200 and recovered.json() == row


def test_recent_actual_attempt_survives_gate_blocked_rounds(clean) -> None:
    """连续闸门拦截的轮次不能遮住更早的真实尝试。"""
    from app import source_health

    src = sources.save_source(
        {"name": "JavDB 合成", "kind": "javdb", "url": "javdb://default", "params": {"scope": "censored"}}
    )
    now = int(time.time())
    with db.session() as conn:
        actual_id = conn.execute(
            "INSERT INTO source_rounds(source_id, at, ok, stats) VALUES(?,?,?,?)",
            (src["id"], now - 900, 1, json.dumps({"outcome": "ok_no_new"})),
        ).lastrowid
        for i in range(7):
            conn.execute(
                "INSERT INTO source_rounds(source_id, at, ok, stats) VALUES(?,?,?,?)",
                (src["id"], now - 700 + i * 10, 0,
                 json.dumps({"gate_blocked": 1, "stop_reason": "rate_limited"})),
            )
    body = source_health.snapshot(now)
    item = next(row for row in body["items"] if row["id"] == src["id"])
    assert item["last_attempt_at"] == now - 900
    assert item["last_attempt_round"]["id"] == actual_id
    assert item["last_attempt_round"]["outcome"] == "ok_no_new"
    assert item["last_attempt_ok"] is True
    assert item["latest_record_kind"] == "gate_blocked"
    assert item["latest_record_kind_label"] == "未尝试·闸门拦截"
    assert item["gate_blocked"] is True
    assert item["gate_blocked_at"] == now - 700 + 6 * 10
    assert len(item["rounds"]) == 5
    assert all(round_row["record_kind"] == "gate_blocked" for round_row in item["rounds"])


def test_legacy_round_without_outcome_is_reported_unknown(clean) -> None:
    """旧轮次缺少结果分类时不再伪造成功/失败结论。"""
    from app import source_health

    src = sources.save_source({"name": "旧记录", "url": "https://legacy.example/rss"})
    now = int(time.time())
    with db.session() as conn:
        conn.execute(
            "INSERT INTO source_rounds(source_id, at, ok, stats) VALUES(?,?,?,?)",
            (src["id"], now - 60, 1, json.dumps({"details_planned": 5})),
        )
    body = source_health.snapshot(now)
    item = next(row for row in body["items"] if row["id"] == src["id"])
    assert item["latest_record_kind"] == "unknown"
    assert item["latest_round"]["outcome"] == "unknown"
    assert item["latest_round"]["legacy"] is True
    assert item["latest_round"]["record_kind_label"] == "未知（旧记录缺少结果分类）"
    assert item["last_attempt_round"]["id"] == item["latest_round"]["id"]


def test_snapshot_cache_ttl_refresh_and_fingerprint(clean, monkeypatch) -> None:
    from app import source_health

    source_health.clear_cache()
    calls: list[float | None] = []

    def fake_snapshot(now=None):
        calls.append(now)
        return {"generated_at": int(now or time.time()), "items": [], "summary": {}, "worker": {}}

    monkeypatch.setattr(source_health, "snapshot", fake_snapshot)
    t = 1_800_000_000.0
    try:
        first = source_health.snapshot_cached(t)
        assert first["cache"]["hit"] is False
        assert first["cache"]["ttl_sec"] == source_health.CACHE_TTL_SEC
        second = source_health.snapshot_cached(t + 1, refresh=True)
        assert second["cache"]["hit"] is True
        assert second["cache"]["refresh_requested"] is True
        assert second["cache"]["refresh_blocked"] is True
        assert len(calls) == 1
        sources.save_source({"name": "新来源", "url": "https://new.example/rss"})
        third = source_health.snapshot_cached(t + 2)
        assert third["cache"]["hit"] is False
        assert third["cache"]["refresh_blocked"] is False
        assert len(calls) == 2
        fourth = source_health.snapshot_cached(t + source_health.CACHE_TTL_SEC + 5)
        assert fourth["cache"]["hit"] is False
        assert len(calls) == 3
    finally:
        source_health.clear_cache()


def test_snapshot_cache_returns_stale_on_refresh_failure(clean, monkeypatch) -> None:
    from app import source_health

    source_health.clear_cache()
    t = 1_800_000_000.0

    def ok_snapshot(now=None):
        return {"generated_at": int(now or t), "items": [], "summary": {}, "worker": {}}

    monkeypatch.setattr(source_health, "snapshot", ok_snapshot)
    created = sources.save_source({"name": "原始来源", "url": "https://stale.example/rss"})
    try:
        source_health.snapshot_cached(t)
        with db.session() as conn:
            conn.execute("UPDATE sources SET name=? WHERE id=?", ("变更来源", created["id"]))

        def bad_snapshot(now=None):
            raise RuntimeError("boom https://user:pass@proxy.example/sub?token=abc123 Cookie: sid=secret")

        monkeypatch.setattr(source_health, "snapshot", bad_snapshot)
        stale = source_health.snapshot_cached(t + 5)
        assert stale["stale"] is True
        assert stale["cache"]["stale"] is True
        assert stale["cache"]["hit"] is True
        assert "token" not in stale["stale_error"]
        assert "secret" not in stale["stale_error"]
        assert "http" not in stale["stale_error"]
    finally:
        source_health.clear_cache()


def test_snapshot_uses_light_source_read_without_source_counts(clean, monkeypatch) -> None:
    from app import repo, source_health

    source_health.clear_cache()
    s1 = sources.save_source({
        "name": "轻量读取 A", "url": "https://a.example/rss",
        "params": {"title_language": "original"},
    })
    s2 = sources.save_source({
        "name": "轻量读取 B", "kind": "rss", "url": "https://b.example/rss",
        "enabled": False,
    })
    now_i = int(time.time())
    with db.session() as conn:
        conn.execute(
            "INSERT INTO torrents(infohash,title,view_url,published_at,first_seen,last_seen,source_id)"
            " VALUES(?,?,?,?,?,?,?)",
            ("c" * 40, "LIGHT-001", "https://example.invalid/v/c",
             now_i, now_i, now_i, s1["id"]),
        )
        conn.execute(
            "INSERT INTO source_items(source_id,infohash,first_at,title,size_bytes,magnet)"
            " VALUES(?,?,?,?,?,?)",
            (s1["id"], "c" * 40, now_i, "LIGHT-001", 1,
             "magnet:?xt=urn:btih:" + "c" * 40),
        )
        # Invalid stored params must fall back to {} just like sources._row.
        conn.execute("UPDATE sources SET params='not-json' WHERE id=?", (s2["id"],))

    count_calls: list[int] = []
    original_counts = repo.source_counts

    def counted_source_counts():
        count_calls.append(1)
        return original_counts()

    monkeypatch.setattr(repo, "source_counts", counted_source_counts)
    snapshot_calls: list[float | None] = []
    original_snapshot = source_health.snapshot

    def wrapped_snapshot(now=None):
        snapshot_calls.append(now)
        return original_snapshot(now)

    monkeypatch.setattr(source_health, "snapshot", wrapped_snapshot)
    t = 1_800_000_000.0
    try:
        # Cold refresh: snapshot recomputes but never calls repo.source_counts.
        cold = source_health.snapshot_cached(t)
        assert cold["cache"]["hit"] is False
        assert len(snapshot_calls) == 1 and count_calls == []
        assert [item["id"] for item in cold["items"]] == [s1["id"], s2["id"]]
        by_id = {item["id"]: item for item in cold["items"]}
        assert by_id[s1["id"]]["enabled"] is True
        assert by_id[s1["id"]]["translation"]["preference"] == "original"
        assert by_id[s2["id"]]["enabled"] is False
        assert by_id[s2["id"]]["translation"]["preference"] == "zh"

        # Hot cache: no snapshot and no source_counts.
        hot = source_health.snapshot_cached(t + 1)
        assert hot["cache"]["hit"] is True and hot["cache"]["age_sec"] == 1
        assert len(snapshot_calls) == 1 and count_calls == []

        # Source fingerprint change: recompute without full-table counts.
        with db.session() as conn:
            conn.execute(
                "UPDATE sources SET last_run=?, last_ok=?, last_new=? WHERE id=?",
                (int(t), int(t), 2, s1["id"]),
            )
        changed = source_health.snapshot_cached(t + 2)
        assert changed["cache"]["hit"] is False
        assert len(snapshot_calls) == 2 and count_calls == []
        changed_item = next(item for item in changed["items"] if item["id"] == s1["id"])
        assert changed_item["last_new"] == 2

        # TTL expiry refresh: still no source_counts.
        expired = source_health.snapshot_cached(t + source_health.CACHE_TTL_SEC + 5)
        assert expired["cache"]["hit"] is False
        assert len(snapshot_calls) == 3 and count_calls == []

        # Source management list still returns count via the existing path.
        listed = sources.list_sources()
        assert count_calls == [1]
        assert [row["id"] for row in listed] == [s1["id"], s2["id"]]
        assert {row["id"]: row["count"] for row in listed} == {s1["id"]: 1, s2["id"]: 0}
        # Common light reader preserves fields, order and parsing minus count.
        direct = source_health._read_source_rows()
        assert direct == [
            {key: value for key, value in row.items() if key != "count"} for row in listed
        ]
    finally:
        source_health.clear_cache()


def test_snapshot_read_failure_keeps_stale_and_fails_without_cache(clean, monkeypatch) -> None:
    from app import source_health

    source_health.clear_cache()
    src = sources.save_source({"name": "读取失败来源", "url": "https://fail.example/rss"})
    t = 1_800_000_000.0
    try:
        first = source_health.snapshot_cached(t)
        assert first["cache"]["hit"] is False
        assert [item["id"] for item in first["items"]] == [src["id"]]

        def fail_read():
            raise RuntimeError(
                "db read failed https://user:pass@example.invalid/?token=abc123 Cookie: sid=secret"
            )

        monkeypatch.setattr(source_health, "_read_source_rows", fail_read)

        # Direct snapshot must propagate the read failure, never look like an
        # empty healthy snapshot.
        with pytest.raises(RuntimeError):
            source_health.snapshot(t + 1)

        # Expired refresh failure returns the last good snapshot marked stale.
        stale = source_health.snapshot_cached(t + source_health.CACHE_TTL_SEC + 5)
        assert stale["stale"] is True and stale["cache"]["stale"] is True
        assert stale["cache"]["hit"] is True
        assert [item["id"] for item in stale["items"]] == [src["id"]]
        assert "token" not in (stale.get("stale_error") or "")
        assert "secret" not in (stale.get("stale_error") or "")
        assert "http" not in (stale.get("stale_error") or "")

        # With no usable cache, refresh failure propagates (no empty fallback).
        source_health.clear_cache()
        with pytest.raises(RuntimeError):
            source_health.snapshot_cached(t + source_health.CACHE_TTL_SEC + 10)
    finally:
        source_health.clear_cache()
