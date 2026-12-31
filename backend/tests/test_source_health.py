from __future__ import annotations

import asyncio
import json
import sqlite3
import time

import httpx
import pytest

from app import (
    collect_reasons as cr,
    covers,
    db,
    feed,
    javdb_auth,
    redact,
    sites,
    sites_javbus,
    sites_javdb,
    source_health,
    sources,
    settings_store,
    translate_worker,
)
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


@pytest.fixture()
def health_clean(clean):
    source_health.clear_cache()
    try:
        yield
    finally:
        source_health.clear_cache()


def _health_body() -> dict:
    response = call("GET", "/api/sources/health")
    assert response.status_code == 200
    return response.json()


def _health_item(body: dict, sid: int) -> dict:
    return next(item for item in body["items"] if item["id"] == sid)


def _set_source_run(
    sid: int,
    *,
    last_run: int,
    last_ok: int | None = None,
    last_new: int | None = None,
    last_count: int | None = 0,
    last_error: str | None = None,
    last_stats: dict | None = None,
) -> None:
    with db.session() as conn:
        conn.execute(
            "UPDATE sources SET last_run=?, last_ok=?, last_new=?, last_count=?, "
            "last_error=?, last_stats=? WHERE id=?",
            (
                last_run,
                last_ok,
                last_new,
                last_count,
                last_error,
                json.dumps(last_stats or {}, ensure_ascii=False),
                sid,
            ),
        )


def _add_round(sid: int, at: int, ok: bool, stats: dict) -> int:
    with db.session() as conn:
        return int(conn.execute(
            "INSERT INTO source_rounds(source_id, at, ok, stats) VALUES(?,?,?,?)",
            (sid, at, 1 if ok else 0, json.dumps(stats, ensure_ascii=False)),
        ).lastrowid)


def _javbus_source(name: str = "Synthetic JavBus") -> dict:
    slug = "".join(ch if ch.isalnum() else "-" for ch in name).strip("-") or "source"
    return sources.save_source({
        "name": name,
        "kind": "javbus",
        "url": f"https://example.invalid/{slug}",
    }, allow_formal=True)


def _javdb_source(name: str = "Synthetic JavDB") -> dict:
    slug = "".join(ch if ch.isalnum() else "-" for ch in name).strip("-") or "source"
    return sources.save_source({
        "name": name,
        "kind": "javdb",
        "url": f"https://example.invalid/javdb/{slug}",
        "params": {"pages": 1},
    }, allow_formal=True)


def _patch_javdb_list(monkeypatch, page) -> list[str]:
    calls: list[str] = []

    async def fake_get(url, **kwargs):
        calls.append(url)
        if isinstance(page, Exception):
            raise page
        return page.encode(), "text/html", url

    monkeypatch.setattr(sites_javdb, "_pick", lambda url: (None, None))
    monkeypatch.setattr(sites.net, "get", fake_get)
    monkeypatch.setattr(javdb_auth, "stored_cookie", lambda: "")
    return calls


def _patch_refresh(monkeypatch) -> None:
    monkeypatch.setattr(covers, "enqueue_many", lambda *a, **k: None)
    monkeypatch.setattr(translate_worker, "enqueue_source_hashes", lambda *a, **k: None)
    monkeypatch.setattr(cr, "get_gate", lambda *a, **k: None)
    monkeypatch.setattr(cr, "clear_gate", lambda *a, **k: None)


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


def test_health_zero_output_javbus_failure_is_failed_not_partial(health_clean, monkeypatch) -> None:
    """正常刷新入口的零产出整轮失败不能被 partial_error 改写成部分成功。"""
    source = _javbus_source()
    _patch_refresh(monkeypatch)

    async def fetch(kind, src, *, stats_out, **kwargs):
        stats_out.update({
            "javbus_details_ok": 0,
            "javbus_details_failed": 1,
            "javbus_details_attempted": 1,
            "javbus_magnets_failed": 0,
            "reasons": {"timeout": 1},
        })
        return []

    monkeypatch.setattr(sites, "fetch", fetch)
    result = asyncio.run(feed.refresh_source(source))
    assert result["ok"] is False and result["outcome"] == "failed"
    stored = sources.get_source(source["id"])
    stored_stats = json.loads(stored["last_stats"])
    assert stored_stats["partial_error"] == 1
    assert stored["last_error"]
    assert stored["last_run"] is not None
    with db.session() as conn:
        round_row = conn.execute(
            "SELECT stats FROM source_rounds WHERE source_id=? ORDER BY id DESC LIMIT 1",
            (source["id"],),
        ).fetchone()
    round_stats = json.loads(round_row["stats"])
    assert round_stats["outcome"] == "failed"
    assert {k: v for k, v in round_stats.items() if k != "outcome"} == stored_stats

    body = _health_body()
    item = _health_item(body, source["id"])
    assert item["latest_round"]["outcome"] == "failed"
    assert item["outcome"] == "failed"
    assert item["status"] == "failed"
    assert item["last_result"] == "failed"
    assert item["result_kind"] == "unknown"
    assert item["result_kind_label"] == "尚无记录"
    assert item["diagnosis_group"] == "insufficient_data"
    assert "部分条目入库" not in item["diagnosis_advice"]
    assert {r["code"]: r["count"] for r in item["reasons"]} == {
        "timeout": 1, "detail_partial": 1,
    }
    assert item["consecutive_failures"] == 1
    assert body["summary"]["counts"]["failed"] == 1
    assert body["summary"]["counts"]["partial"] == 0
    assert body["summary"]["result_counts"]["unknown"] == 1
    assert body["summary"]["result_counts"]["partial"] == 0


def test_health_reads_saved_failed_round_without_backfill(health_clean) -> None:
    """已保存的完整写入不变量记录只读兼容：不迁移、不回写历史记录。"""
    now = int(time.time())
    source = _javbus_source("Saved failed")
    stats = {
        "partial_error": 1,
        "javbus_details_failed": 2,
        "stop_reason": "detail_partial",
        "stop_stage": "detail",
        "reasons": {"timeout": 2, "detail_partial": 1},
    }
    _set_source_run(
        source["id"],
        last_run=now,
        last_ok=now - 300,
        last_new=0,
        last_count=0,
        last_error="JavBus API 已尝试 2 个作品，详情失败 2 个、磁力失败 0 个，本次未得到可用磁力",
        last_stats=stats,
    )
    _add_round(source["id"], now, False, {**stats, "outcome": "failed"})
    with db.session() as conn:
        before_source = dict(conn.execute(
            "SELECT last_run,last_ok,last_new,last_count,last_error,last_stats "
            "FROM sources WHERE id=?", (source["id"],)
        ).fetchone())
        before_exact = dict(conn.execute(
            "SELECT id,source_id,at,ok,stats FROM source_rounds WHERE source_id=? ORDER BY id",
            (source["id"],),
        ).fetchall()[0])

    item = _health_item(_health_body(), source["id"])
    assert item["status"] == "failed"
    assert item["last_result"] == "failed"
    assert item["result_kind"] == "unknown"
    assert item["diagnosis_group"] == "insufficient_data"
    assert "部分条目入库" not in item["diagnosis_advice"]
    assert item["outcome"] == "failed"
    assert item["latest_round"]["outcome"] == "failed"
    assert item["evidence_quality"] == "recorded"
    assert {r["code"]: r["count"] for r in item["reasons"]} == {
        "timeout": 2, "detail_partial": 1,
    }
    with db.session() as conn:
        after_source = dict(conn.execute(
            "SELECT last_run,last_ok,last_new,last_count,last_error,last_stats "
            "FROM sources WHERE id=?", (source["id"],)
        ).fetchone())
        after_exact = dict(conn.execute(
            "SELECT id,source_id,at,ok,stats FROM source_rounds WHERE source_id=? ORDER BY id",
            (source["id"],),
        ).fetchall()[0])
    assert after_source == before_source
    assert after_exact == before_exact


def test_health_does_not_use_missing_or_stale_round(health_clean) -> None:
    now = int(time.time())
    error = "JavBus API 部分请求失败（详情 1 条、磁力 0 条），已保留成功解析的版本；失败条目将在后续轮次重试"
    no_round = _javbus_source("No rounds")
    _set_source_run(
        no_round["id"], last_run=now, last_ok=now - 100, last_new=0,
        last_error=error, last_stats={"partial_error": 1},
    )
    stale = _javbus_source("Stale round")
    _set_source_run(
        stale["id"], last_run=now, last_ok=now - 100, last_new=0,
        last_error=error, last_stats={"partial_error": 1},
    )
    # Even an identical stats core cannot belong to the current attempt if the
    # only round predates the current source-row attempt timestamp.
    _add_round(stale["id"], now - 120, False, {
        "outcome": "failed", "partial_error": 1,
    })
    explicit_failed = _javbus_source("Explicit row failed")
    _set_source_run(
        explicit_failed["id"], last_run=now, last_ok=now - 100, last_new=0,
        last_error=error, last_stats={"partial_error": 1, "outcome": "failed"},
    )
    explicit_partial = _javbus_source("Explicit row partial")
    _set_source_run(
        explicit_partial["id"], last_run=now, last_ok=now - 100, last_new=0,
        last_error=error, last_stats={"partial_error": 1, "outcome": "partial"},
    )
    body = _health_body()
    for sid in (no_round["id"], stale["id"], explicit_partial["id"]):
        item = _health_item(body, sid)
        assert item["status"] == "partial"
        assert item["last_result"] == "partial"
        assert item["result_kind"] == "partial"
    explicit_item = _health_item(body, explicit_failed["id"])
    assert explicit_item["status"] == "failed"
    assert explicit_item["last_result"] == "failed"
    assert explicit_item["result_kind"] == "unknown"


def test_health_last_run_missing_or_zero_uses_latest_real_failed_round(health_clean) -> None:
    now = int(time.time())
    error = "JavBus API 已尝试 2 个作品，详情失败 2 个、磁力失败 0 个，本次未得到可用磁力"
    for label, last_run in (("Missing", None), ("Zero", 0)):
        source = _javbus_source(f"Last run {label}")
        _set_source_run(
            source["id"], last_run=last_run, last_ok=None, last_new=None, last_count=0,
            last_error=error, last_stats={"partial_error": 1},
        )
        _add_round(source["id"], now, False, {
            "outcome": "failed", "partial_error": 1,
            "stop_reason": "detail_partial", "stop_stage": "detail",
            "reasons": {"timeout": 1},
        })
        item = _health_item(_health_body(), source["id"])
        assert item["latest_round"]["outcome"] == "failed"
        assert item["last_attempt_round"]["outcome"] == "failed"
        assert item["status"] == "failed"
        assert item["last_result"] == "failed"
        assert item["result_kind"] == "unknown"
        assert item["diagnosis_group"] == "insufficient_data"
        assert "部分条目入库" not in item["diagnosis_advice"]

    # A newer gate-blocked round means the latest record is not a real failed
    # attempt; the timestamp-less row semantics remain unchanged.
    gated = _javbus_source("Missing with newer gate")
    _set_source_run(
        gated["id"], last_run=None, last_ok=None, last_new=None, last_count=0,
        last_error=error, last_stats={"partial_error": 1},
    )
    _add_round(gated["id"], now - 10, False, {
        "outcome": "failed", "partial_error": 1,
        "stop_reason": "detail_partial", "reasons": {"timeout": 1},
    })
    _add_round(gated["id"], now, False, {
        "outcome": "blocked", "gate_blocked": 1, "stop_reason": "rate_limited",
        "stop_stage": "list", "reasons": {"rate_limited": 1},
    })
    gated_item = _health_item(_health_body(), gated["id"])
    assert gated_item["status"] == "partial"
    assert gated_item["last_result"] == "partial"
    assert gated_item["result_kind"] == "partial"


def test_health_old_same_second_failed_round_cannot_override_partial_row(health_clean) -> None:
    now = int(time.time())
    error = "JavBus API 部分请求失败（详情 1 条、磁力 0 条），已保留成功解析的版本；失败条目将在后续轮次重试"
    old_failed = _javbus_source("Old same second failed")
    _set_source_run(
        old_failed["id"], last_run=now, last_ok=now - 100, last_new=0, last_count=0,
        last_error=error, last_stats={"partial_error": 1},
    )
    _add_round(old_failed["id"], now, False, {
        "outcome": "failed", "partial_error": 1, "stop_reason": "detail_partial",
        "reasons": {"timeout": 1},
    })
    old_failed_gate = _javbus_source("Old same second gate")
    _set_source_run(
        old_failed_gate["id"], last_run=now, last_ok=now - 100, last_new=0, last_count=0,
        last_error=error, last_stats={"partial_error": 1},
    )
    _add_round(old_failed_gate["id"], now - 100, False, {
        "outcome": "failed", "partial_error": 1, "stop_reason": "detail_partial",
        "reasons": {"timeout": 1},
    })
    _add_round(old_failed_gate["id"], now, False, {
        "outcome": "blocked", "gate_blocked": 1, "stop_reason": "rate_limited",
        "stop_stage": "list", "reasons": {"rate_limited": 1},
    })
    body = _health_body()
    for source in (old_failed, old_failed_gate):
        item = _health_item(body, source["id"])
        assert item["status"] == "partial"
        assert item["last_result"] == "partial"
        assert item["result_kind"] == "partial"
        assert item["diagnosis_group"] == "structure_adaptation"
        assert "部分条目入库" in item["diagnosis_advice"]
        # Direct snapshot agrees with the cached ASGI response.
        direct = source_health.snapshot(now=now)
        direct_item = next(row for row in direct["items"] if row["id"] == source["id"])
        assert direct_item["status"] == "partial"
        assert direct_item["last_result"] == "partial"
        assert direct_item["result_kind"] == "partial"
    assert _health_item(body, old_failed["id"])["latest_round"]["outcome"] == "failed"
    assert _health_item(body, old_failed_gate["id"])["latest_round"]["record_kind"] == "gate_blocked"


def test_health_explicit_row_outcome_wins_over_conflicting_round_evidence(health_clean) -> None:
    now = int(time.time())
    error = "JavBus API 部分请求失败（详情 1 条、磁力 0 条），已保留成功解析的版本；失败条目将在后续轮次重试"
    row_partial = _javbus_source("Row partial round failed")
    _set_source_run(
        row_partial["id"], last_run=now, last_ok=now - 100, last_new=0, last_count=0,
        last_error=error, last_stats={"partial_error": 1, "outcome": "partial"},
    )
    _add_round(row_partial["id"], now, False, {
        "outcome": "failed", "partial_error": 1, "stop_reason": "detail_partial",
        "reasons": {"timeout": 1},
    })
    row_failed = _javbus_source("Row failed round partial")
    _set_source_run(
        row_failed["id"], last_run=now, last_ok=now - 100, last_new=0, last_count=0,
        last_error=error, last_stats={"partial_error": 1, "outcome": "failed"},
    )
    _add_round(row_failed["id"], now, False, {
        "outcome": "partial", "partial_error": 1, "reasons": {"timeout": 1},
    })
    body = _health_body()
    partial_item = _health_item(body, row_partial["id"])
    assert partial_item["status"] == "partial"
    assert partial_item["last_result"] == "partial"
    assert partial_item["result_kind"] == "partial"
    failed_item = _health_item(body, row_failed["id"])
    assert failed_item["status"] == "failed"
    assert failed_item["last_result"] == "failed"
    assert failed_item["result_kind"] == "unknown"


def test_health_same_second_rounds_by_latest_id(health_clean) -> None:
    now = int(time.time())
    newer_partial = _javbus_source("Same second newer partial")
    newer_failed = _javbus_source("Same second newer failed")
    for source in (newer_partial, newer_failed):
        _set_source_run(
            source["id"], last_run=now, last_ok=now - 100, last_new=0, last_count=0,
            last_error="JavBus API 部分请求失败（详情 1 条、磁力 0 条），已保留成功解析的版本；失败条目将在后续轮次重试",
            last_stats={"partial_error": 1},
        )
    # Both rounds share the exact stats core of the source row at the same
    # second; the newest id decides the current outcome.
    _add_round(newer_partial["id"], now, False, {"outcome": "failed", "partial_error": 1})
    _add_round(newer_partial["id"], now, False, {"outcome": "partial", "partial_error": 1})
    _add_round(newer_failed["id"], now, False, {"outcome": "partial", "partial_error": 1})
    _add_round(newer_failed["id"], now, False, {"outcome": "failed", "partial_error": 1})
    body = _health_body()
    partial_item = _health_item(body, newer_partial["id"])
    assert partial_item["latest_round"]["outcome"] == "partial"
    assert partial_item["status"] == "partial"
    assert partial_item["last_result"] == "partial"
    assert partial_item["result_kind"] == "partial"
    failed_item = _health_item(body, newer_failed["id"])
    assert failed_item["latest_round"]["outcome"] == "failed"
    assert failed_item["status"] == "failed"
    assert failed_item["last_result"] == "failed"
    assert failed_item["result_kind"] == "unknown"


def test_health_true_partial_and_normal_empty_are_preserved(health_clean, monkeypatch) -> None:
    _patch_refresh(monkeypatch)
    partial_source = _javbus_source("True partial")
    empty_source = _javbus_source("Normal empty")
    movie = {"id": "SYN-001", "title": "Synthetic", "date": "2020-08-15"}

    async def fetch(kind, src, *, stats_out, **kwargs):
        if src["id"] == partial_source["id"]:
            stats_out.update({
                "javbus_magnets_failed": 1,
                "javbus_details_ok": 1,
                "javbus_details_failed": 0,
                "reasons": {"timeout": 1},
            })
            return [sites_javbus._work_item(
                movie, movie,
                {"link": "magnet:?xt=urn:btih:" + "a" * 40,
                 "shareDate": "2020-08-15", "size": "2GB"},
            )]
        stats_out.update({
            "javbus_lists": 1, "javbus_pages_read": 1, "javbus_movies": 0,
            "javbus_details_attempted": 0, "javbus_details_ok": 0,
            "javbus_details_failed": 0, "javbus_magnets_failed": 0,
        })
        return []

    monkeypatch.setattr(sites, "fetch", fetch)
    partial_result = asyncio.run(feed.refresh_source(partial_source))
    empty_result = asyncio.run(feed.refresh_source(empty_source))
    assert partial_result["outcome"] == "partial"
    assert empty_result["ok"] is True and empty_result["outcome"] == "ok_no_new"
    body = _health_body()
    partial_item = _health_item(body, partial_source["id"])
    assert partial_item["status"] == "partial"
    assert partial_item["last_result"] == "partial"
    assert partial_item["result_kind"] == "partial"
    assert partial_item["diagnosis_group"] == "structure_adaptation"
    assert "部分条目入库" in partial_item["diagnosis_advice"]
    assert partial_item["latest_round"]["outcome"] == "partial"
    empty_item = _health_item(body, empty_source["id"])
    assert empty_item["status"] == "ok_empty"
    assert empty_item["last_result"] == "ok"
    assert empty_item["result_kind"] != "partial"
    assert empty_item["diagnosis_group"] == "normal_empty"
    assert empty_item["latest_round"]["outcome"] == "ok_no_new"


def test_health_newer_success_updates_real_row_and_stale_mismatch_stays_row_partial(
    health_clean, monkeypatch
) -> None:
    _patch_refresh(monkeypatch)
    source = _javbus_source("Success after failure")
    movie = {"id": "SYN-002", "title": "Synthetic success", "date": "2020-08-16"}
    item = sites_javbus._work_item(
        movie, movie,
        {"link": "magnet:?xt=urn:btih:" + "b" * 40,
         "shareDate": "2020-08-16", "size": "2GB"},
    )
    phase = {"zero": True}

    async def fetch(kind, src, *, stats_out, **kwargs):
        if phase["zero"]:
            stats_out.update({
                "javbus_lists": 1, "javbus_pages_read": 1, "javbus_movies": 1,
                "javbus_details_attempted": 1, "javbus_details_ok": 0,
                "javbus_details_failed": 1, "javbus_magnets_failed": 0,
                "reasons": {"timeout": 1},
            })
            return []
        stats_out.update({
            "javbus_lists": 1, "javbus_pages_read": 1, "javbus_movies": 1,
            "javbus_details_attempted": 1, "javbus_details_ok": 1,
            "javbus_details_failed": 0, "javbus_magnets_failed": 0,
        })
        return [item]

    monkeypatch.setattr(sites, "fetch", fetch)
    first = asyncio.run(feed.refresh_source(source))
    assert first["outcome"] == "failed"
    phase["zero"] = False
    second = asyncio.run(feed.refresh_source(sources.get_source(source["id"])))
    assert second["ok"] is True and second["outcome"] == "ok_new"
    success_item = _health_item(_health_body(), source["id"])
    assert success_item["status"] == "ok"
    assert success_item["last_result"] == "ok"
    assert success_item["result_kind"] == "new_versions"
    assert success_item["diagnosis_group"] == "new_results"
    assert success_item["latest_round"]["outcome"] == "ok_new"

    # Mismatched stale row + newer ok_new round is not a writer-order state;
    # without the exact stats association, preserve the current row semantics.
    now = int(time.time())
    stale = _javbus_source("Stale partial after ok_new")
    _set_source_run(
        stale["id"], last_run=now, last_ok=now - 100, last_new=0, last_count=0,
        last_error="JavBus API 部分请求失败（详情 1 条、磁力 0 条），已保留成功解析的版本；失败条目将在后续轮次重试",
        last_stats={"partial_error": 1},
    )
    _add_round(stale["id"], now - 50, False, {
        "outcome": "failed", "partial_error": 1, "stop_reason": "detail_partial",
        "reasons": {"timeout": 1},
    })
    _add_round(stale["id"], now, True, {
        "outcome": "ok_new", "ingest_new_hashes": 1,
    })
    stale_item = _health_item(_health_body(), stale["id"])
    assert stale_item["latest_round"]["outcome"] == "ok_new"
    assert stale_item["status"] == "partial"
    assert stale_item["last_result"] == "partial"


def test_health_newer_gate_records_follow_proven_association(health_clean) -> None:
    now = int(time.time())
    gate_stats = {
        "gate_blocked": 1, "stop_reason": "rate_limited", "stop_stage": "list",
        "reasons": {"rate_limited": 1},
    }
    # Real gate write order: mark_run writes the gate stats to the source row,
    # and the newest round carries the same core stats plus outcome=blocked.
    gate_row = _javbus_source("Real gate row")
    _set_source_run(
        gate_row["id"], last_run=now, last_ok=now - 300, last_new=0, last_count=0,
        last_error="同站访问限制冷却中（被限流），约 60 秒后再试",
        last_stats=gate_stats,
    )
    _add_round(gate_row["id"], now - 50, False, {
        "outcome": "failed", "partial_error": 1, "stop_reason": "detail_partial",
        "stop_stage": "detail", "reasons": {"timeout": 2, "detail_partial": 1},
    })
    _add_round(gate_row["id"], now, False, {**gate_stats, "outcome": "blocked"})
    gate_item = _health_item(_health_body(), gate_row["id"])
    assert gate_item["latest_round"]["outcome"] == "blocked"
    assert gate_item["latest_round"]["record_kind"] == "gate_blocked"
    assert gate_item["last_attempt_round"]["outcome"] == "failed"
    assert gate_item["status"] == "rate_limited"
    assert gate_item["last_result"] == "failed"
    assert gate_item["result_kind"] == "unknown"
    assert gate_item["diagnosis_group"] == "permission_rate_limit"

    # A mismatched partial row plus a newer gate record has no proven row/round
    # association; gate scheduling remains visible, source-row result is kept.
    mismatch = _javbus_source("Mismatched gate row")
    _set_source_run(
        mismatch["id"], last_run=now, last_ok=now - 100, last_new=0, last_count=0,
        last_error="JavBus API 部分请求失败（详情 1 条、磁力 0 条），已保留成功解析的版本；失败条目将在后续轮次重试",
        last_stats={"partial_error": 1},
    )
    _add_round(mismatch["id"], now - 100, False, {
        "outcome": "failed", "partial_error": 1, "stop_reason": "detail_partial",
        "reasons": {"timeout": 1},
    })
    _add_round(mismatch["id"], now, False, {**gate_stats, "outcome": "blocked"})
    mismatch_item = _health_item(_health_body(), mismatch["id"])
    assert mismatch_item["status"] == "partial"
    assert mismatch_item["last_result"] == "partial"
    assert mismatch_item["result_kind"] == "partial"


def test_health_mixed_summary_and_cache_keep_failed_round_consistent(health_clean) -> None:
    now = int(time.time())
    error = "JavBus API 已尝试 2 个作品，详情失败 2 个、磁力失败 0 个，本次未得到可用磁力"
    failed_stats = {
        "partial_error": 1, "stop_reason": "detail_partial", "stop_stage": "detail",
        "reasons": {"timeout": 2, "detail_partial": 1},
    }
    failed = _javbus_source("Mixed failed")
    _set_source_run(
        failed["id"], last_run=now, last_ok=now - 300, last_new=0, last_count=0,
        last_error=error, last_stats=failed_stats,
    )
    _add_round(failed["id"], now, False, {**failed_stats, "outcome": "failed"})
    partial_stats = {"partial_error": 1, "ingest_new_hashes": 1,
                     "reasons": {"timeout": 1}}
    partial = _javbus_source("Mixed partial")
    _set_source_run(
        partial["id"], last_run=now, last_ok=now - 200, last_new=1, last_count=1,
        last_error="JavBus API 部分请求失败（详情 0 条、磁力 1 条），已保留成功解析的版本；失败条目将在后续轮次重试",
        last_stats=partial_stats,
    )
    _add_round(partial["id"], now, False, {**partial_stats, "outcome": "partial"})
    ok_stats = {"ingest_new_hashes": 1, "javbus_lists": 1, "javbus_pages_read": 1}
    ok = sources.save_source({
        "name": "Mixed ok nyaa", "kind": "nyaa",
        "url": "https://example.invalid/mixed-ok-nyaa",
    })
    _set_source_run(
        ok["id"], last_run=now, last_ok=now, last_new=1, last_count=1,
        last_error=None, last_stats=ok_stats,
    )
    _add_round(ok["id"], now, True, {**ok_stats, "outcome": "ok_new"})

    first = _health_body()
    items = {item["id"]: item for item in first["items"]}
    assert items[failed["id"]]["status"] == "failed"
    assert items[failed["id"]]["result_kind"] == "unknown"
    assert items[failed["id"]]["result_kind_label"] == "尚无记录"
    assert "部分条目入库" not in items[failed["id"]]["diagnosis_advice"]
    assert items[partial["id"]]["status"] == "partial"
    assert items[partial["id"]]["result_kind"] == "partial"
    assert "部分条目入库" in items[partial["id"]]["diagnosis_advice"]
    assert items[ok["id"]]["kind"] == "nyaa"
    assert items[ok["id"]]["status"] == "ok"
    assert items[ok["id"]]["result_kind"] == "new_versions"
    assert items[ok["id"]]["diagnosis_group"] == "new_results"
    assert first["summary"]["total"] == 3
    assert first["summary"]["healthy"] == 1
    assert first["summary"]["attention"] == 2
    assert first["summary"]["counts"]["failed"] == 1
    assert first["summary"]["counts"]["partial"] == 1
    assert first["summary"]["counts"]["ok"] == 1
    assert first["summary"]["result_counts"]["unknown"] == 1
    assert first["summary"]["result_counts"]["partial"] == 1
    assert first["summary"]["result_counts"]["new_versions"] == 1
    assert first["summary"]["quality"]["last_actual"]["counts"] == {
        "failed": 1, "partial": 1, "ok": 1,
    }
    assert first["summary"]["quality"]["groups"][0]["attention"] == 2
    second = _health_body()
    assert second["cache"]["hit"] is True
    second_items = {item["id"]: item for item in second["items"]}
    for sid in (failed["id"], partial["id"], ok["id"]):
        for field in ("status", "last_result", "result_kind", "diagnosis_group",
                      "diagnosis_advice", "latest_round", "reasons"):
            assert second_items[sid][field] == items[sid][field]


def test_health_javdb_list_layout_failure_is_failed_not_auth(health_clean, monkeypatch) -> None:
    """列表结构失败必须按结构化轮次显示失败，不能被“未重试匿名/自动登录”文本误报认证异常。"""
    _patch_refresh(monkeypatch)
    monkeypatch.setattr(cr, "set_gate", lambda *a, **k: None)
    skeleton = '<div class="movie-list"><i></i></div>'
    calls = _patch_javdb_list(monkeypatch, skeleton)
    source = _javdb_source("Synthetic layout failure")

    result = asyncio.run(feed.refresh_source(source))
    assert len(calls) == 1 and "page=1" in calls[0]
    assert result["ok"] is False and result["outcome"] == "failed"
    assert result["items"] == 0 and result["new"] == 0
    stored = sources.get_source(source["id"])
    stored_stats = json.loads(stored["last_stats"])
    assert stored_stats["stop_reason"] == "list_layout"
    assert stored_stats["stop_stage"] == "list"
    assert stored_stats["reasons"] == {"list_layout": 1}
    assert stored_stats["list_layout"] == 1 and stored_stats["lists_failed"] == 0
    assert "未重试匿名/自动登录" in stored["last_error"]
    with db.session() as conn:
        round_row = conn.execute(
            "SELECT id, at, ok, stats FROM source_rounds WHERE source_id=? ORDER BY id DESC LIMIT 1",
            (source["id"],),
        ).fetchone()
    round_stats = json.loads(round_row["stats"])
    assert round_row["ok"] == 0 and round_stats["outcome"] == "failed"
    assert {k: v for k, v in round_stats.items() if k != "outcome"} == stored_stats

    with db.session() as conn:
        before_source = dict(conn.execute(
            "SELECT last_run,last_ok,last_new,last_count,last_error,last_stats FROM sources WHERE id=?",
            (source["id"],),
        ).fetchone())
        before_round = dict(conn.execute(
            "SELECT id,source_id,at,ok,stats FROM source_rounds WHERE source_id=? ORDER BY id",
            (source["id"],),
        ).fetchall()[0])

    body = _health_body()
    item = _health_item(body, source["id"])
    assert item["status"] == "failed" and item["status_label"] == "失败"
    assert item["last_result"] == "failed" and item["result_kind"] == "unknown"
    assert item["outcome"] == "failed" and item["latest_round"]["outcome"] == "failed"
    assert item["last_attempt_recorded"] is True
    assert item["stop_reason"] == "list_layout" and item["stop_stage"] == "list"
    assert {r["code"]: r["count"] for r in item["reasons"]} == {"list_layout": 1}
    assert item["last_stats"]["list_layout"] == 1
    assert item["diagnosis_group"] == "structure_adaptation"
    assert "结构" in item["diagnosis_advice"]
    assert "登录" not in (item["last_advice"] or "")
    assert "Cookie" not in (item["last_advice"] or "")
    assert body["summary"]["counts"]["failed"] == 1
    assert body["summary"]["counts"]["auth"] == 0
    assert body["summary"]["attention"] == 1 and body["summary"]["healthy"] == 0
    assert body["summary"]["quality"]["last_actual"]["counts"] == {"failed": 1}
    assert body["cache"]["hit"] is False

    with db.session() as conn:
        after_source = dict(conn.execute(
            "SELECT last_run,last_ok,last_new,last_count,last_error,last_stats FROM sources WHERE id=?",
            (source["id"],),
        ).fetchone())
        after_round = dict(conn.execute(
            "SELECT id,source_id,at,ok,stats FROM source_rounds WHERE source_id=? ORDER BY id",
            (source["id"],),
        ).fetchall()[0])
    assert after_source == before_source and after_round == before_round

    second = _health_body()
    second_item = _health_item(second, source["id"])
    assert second["cache"]["hit"] is True
    for field in ("status", "status_label", "last_result", "result_kind", "outcome",
                  "diagnosis_group", "diagnosis_advice", "last_advice", "latest_round",
                  "reasons", "last_attempt_recorded", "last_stats"):
        assert second_item[field] == item[field]
    assert second["summary"]["counts"] == body["summary"]["counts"]
    assert second["summary"]["quality"]["last_actual"]["counts"] == \
        body["summary"]["quality"]["last_actual"]["counts"]


def test_health_network_and_real_auth_failures_keep_structured_classification(
    health_clean, monkeypatch
) -> None:
    """network_error 仍是普通失败；真实 401/403 认证失败仍显示 auth，不被布局/失败覆盖。"""
    _patch_refresh(monkeypatch)
    monkeypatch.setattr(cr, "set_gate", lambda *a, **k: None)

    network_error = httpx.HTTPStatusError(
        "synthetic",
        request=httpx.Request("GET", "https://example.invalid/"),
        response=httpx.Response(503),
    )
    _patch_javdb_list(monkeypatch, network_error)
    network = _javdb_source("Synthetic network failure")
    network_result = asyncio.run(feed.refresh_source(network))
    assert network_result["ok"] is False and network_result["outcome"] == "failed"

    auth_error = httpx.HTTPStatusError(
        "synthetic",
        request=httpx.Request("GET", "https://example.invalid/"),
        response=httpx.Response(401),
    )
    _patch_javdb_list(monkeypatch, auth_error)
    auth = _javdb_source("Synthetic auth failure")
    auth_result = asyncio.run(feed.refresh_source(auth))
    assert auth_result["ok"] is False and auth_result["outcome"] == "blocked"
    auth_row = sources.get_source(auth["id"])
    auth_stats = json.loads(auth_row["last_stats"])
    assert auth_stats["stop_reason"] == "auth_fail"
    assert auth_stats["reasons"] == {"auth_fail": 1}
    with db.session() as conn:
        auth_round = conn.execute(
            "SELECT ok,stats FROM source_rounds WHERE source_id=? ORDER BY id DESC LIMIT 1",
            (auth["id"],),
        ).fetchone()
    assert auth_round["ok"] == 0
    assert json.loads(auth_round["stats"])["outcome"] == "blocked"

    body = _health_body()
    network_item = _health_item(body, network["id"])
    auth_item = _health_item(body, auth["id"])
    assert network_item["status"] == "failed" and network_item["last_result"] == "failed"
    assert network_item["outcome"] == "failed"
    assert network_item["stop_reason"] == "network_error"
    assert network_item["diagnosis_group"] != "permission_rate_limit"
    assert "登录" not in (network_item["last_advice"] or "")
    assert auth_item["status"] == "auth"
    assert auth_item["status_label"] == "登录或认证异常"
    assert auth_item["last_result"] == "failed" and auth_item["outcome"] == "blocked"
    assert auth_item["stop_reason"] == "auth_fail"
    assert auth_item["latest_round"]["outcome"] == "blocked"
    assert auth_item["diagnosis_group"] == "permission_rate_limit"
    assert auth_item["last_attempt_recorded"] is True
    assert "登录" in (auth_item["last_advice"] or "")
    assert body["summary"]["counts"]["failed"] == 1
    assert body["summary"]["counts"]["auth"] == 1
    assert body["summary"]["attention"] == 2


def test_health_legacy_unknown_unrecorded_layout_statuses(health_clean) -> None:
    """旧记录文本回退、未知原因、未记录轮次均按明确结构化证据给出稳定状态。"""
    now = int(time.time())
    legacy_auth = _javbus_source("Legacy auth text")
    _set_source_run(
        legacy_auth["id"], last_run=now, last_ok=None, last_new=None, last_count=0,
        last_error="401 Unauthorized 登录态失效", last_stats={},
    )

    unknown = _javbus_source("Unknown reason layout text")
    unknown_stats = {
        "outcome": "failed", "stop_reason": "unknown_result", "stop_stage": "list",
        "reasons": {"unknown_result": 1},
    }
    _set_source_run(
        unknown["id"], last_run=now, last_ok=None, last_new=None, last_count=0,
        last_error="javdb 列表结构无法解析（layout_or_empty），未重试匿名/自动登录",
        last_stats={k: v for k, v in unknown_stats.items() if k != "outcome"},
    )
    _add_round(unknown["id"], now, False, unknown_stats)

    unrecorded = _javbus_source("Unrecorded fallback layout")
    unrecorded_stats = {
        "outcome": "failed", "stop_reason": "list_layout", "stop_stage": "list",
        "reasons": {"list_layout": 1}, "list_layout": 1, "round_recorded": 0,
    }
    _set_source_run(
        unrecorded["id"], last_run=now, last_ok=None, last_new=None, last_count=0,
        last_error="javdb 列表结构无法解析（layout_or_empty），未重试匿名/自动登录",
        last_stats=unrecorded_stats,
    )

    missing_marker = _javbus_source("Missing marker layout")
    missing_stats = {
        "outcome": "failed", "stop_reason": "list_layout", "stop_stage": "list",
        "reasons": {"list_layout": 1}, "list_layout": 1,
    }
    _set_source_run(
        missing_marker["id"], last_run=now, last_ok=None, last_new=None, last_count=0,
        last_error="javdb 列表结构无法解析（layout_or_empty），未重试匿名/自动登录",
        last_stats=missing_stats,
    )

    body = _health_body()
    legacy_item = _health_item(body, legacy_auth["id"])
    assert legacy_item["status"] == "auth"
    assert legacy_item["diagnosis_group"] == "permission_rate_limit"
    assert "登录" in (legacy_item["last_advice"] or "")

    for source, expected_reason in (
        (unknown, "unknown_result"),
        (unrecorded, "list_layout"),
        (missing_marker, "list_layout"),
    ):
        item = _health_item(body, source["id"])
        assert item["status"] == "failed"
        assert item["last_result"] == "failed"
        assert item["diagnosis_group"] == "structure_adaptation"
        assert "结构" in item["diagnosis_advice"]
        assert "登录" not in (item["last_advice"] or "")
        assert item["last_stats"]["stop_reason"] == expected_reason
    unknown_item = _health_item(body, unknown["id"])
    assert unknown_item["outcome"] == "failed"
    assert unknown_item["latest_round"]["outcome"] == "failed"
    assert unknown_item["stop_reason"] == "unknown_result"
    for source in (unrecorded, missing_marker):
        item = _health_item(body, source["id"])
        assert item["latest_round"] is None and item["outcome"] is None
        assert item["stop_reason"] is None
        assert item["last_attempt_recorded"] is False
    assert unknown_item["last_attempt_recorded"] is True
    assert body["summary"]["counts"]["failed"] == 3
    assert body["summary"]["counts"]["auth"] == 1
    assert body["summary"]["attention"] == 4


def test_health_same_second_layout_round_wins_over_older_auth_round(health_clean) -> None:
    """同秒多条轮次按最新 id 关联；较旧 auth 轮次不能把 layout 失败改写成 auth。"""
    now = int(time.time())
    source = _javbus_source("Same second layout")
    layout_stats = {
        "outcome": "failed", "stop_reason": "list_layout", "stop_stage": "list",
        "reasons": {"list_layout": 1}, "list_layout": 1, "round_recorded": 1,
    }
    _set_source_run(
        source["id"], last_run=now, last_ok=None, last_new=None, last_count=0,
        last_error="javdb 列表结构无法解析（layout_or_empty），未重试匿名/自动登录",
        last_stats={k: v for k, v in layout_stats.items() if k != "outcome"},
    )
    _add_round(source["id"], now, False, {
        "outcome": "blocked", "stop_reason": "auth_fail", "stop_stage": "list",
        "reasons": {"auth_fail": 1},
    })
    newer_id = _add_round(source["id"], now, False, layout_stats)

    body = _health_body()
    item = _health_item(body, source["id"])
    assert item["latest_round"]["id"] == newer_id
    assert item["status"] == "failed" and item["last_result"] == "failed"
    assert item["outcome"] == "failed" and item["stop_reason"] == "list_layout"
    assert item["last_attempt_recorded"] is True
    assert item["diagnosis_group"] == "structure_adaptation"
    assert "登录" not in (item["last_advice"] or "")


def test_health_gate_priority_and_unrelated_source_status(health_clean, monkeypatch) -> None:
    """闸门优先于文本/来源状态，但不改写不匹配闸门原因的其他来源实际结果。"""
    now = int(time.time())
    gates = {
        "javbus": {
            "kind": "javbus", "reason": "rate_limited", "label": "被限流", "stage": "list",
            "until": now + 60, "remaining": 60, "at": now,
        },
        "nyaa": {
            "kind": "nyaa", "reason": "auth_fail", "label": "登录态/访问被拒绝", "stage": "list",
            "until": now + 60, "remaining": 60, "at": now,
        },
        "rss": {
            "kind": "rss", "reason": "rate_limited", "label": "被限流", "stage": "list",
            "until": now + 60, "remaining": 60, "at": now,
        },
    }
    monkeypatch.setattr(cr, "get_gate", lambda kind, now=None: gates.get(kind))

    rate = sources.save_source(
        {"name": "Gate rate", "kind": "javbus", "url": "https://example.invalid/gate-rate"},
        allow_formal=True,
    )
    rate_stats = {
        "outcome": "blocked", "stop_reason": "rate_limited", "stop_stage": "list",
        "reasons": {"rate_limited": 1},
    }
    _set_source_run(
        rate["id"], last_run=now, last_ok=None, last_new=None, last_count=0,
        last_error="登录态失效", last_stats={k: v for k, v in rate_stats.items() if k != "outcome"},
    )
    _add_round(rate["id"], now, False, rate_stats)

    auth = sources.save_source(
        {"name": "Gate auth", "kind": "nyaa", "url": "https://example.invalid/gate-auth"},
        allow_formal=True,
    )
    auth_stats = {
        "outcome": "blocked", "stop_reason": "auth_fail", "stop_stage": "list",
        "reasons": {"auth_fail": 1},
    }
    _set_source_run(
        auth["id"], last_run=now, last_ok=None, last_new=None, last_count=0,
        last_error="javdb 列表结构无法解析（layout_or_empty）",
        last_stats={k: v for k, v in auth_stats.items() if k != "outcome"},
    )
    _add_round(auth["id"], now, False, auth_stats)

    unrelated = sources.save_source(
        {"name": "Gate unrelated layout", "kind": "rss", "url": "https://example.invalid/gate-layout"},
        allow_formal=True,
    )
    layout_stats = {
        "outcome": "failed", "stop_reason": "list_layout", "stop_stage": "list",
        "reasons": {"list_layout": 1}, "list_layout": 1,
    }
    _set_source_run(
        unrelated["id"], last_run=now, last_ok=None, last_new=None, last_count=0,
        last_error="javdb 列表结构无法解析（layout_or_empty），未重试匿名/自动登录",
        last_stats={k: v for k, v in layout_stats.items() if k != "outcome"},
    )
    _add_round(unrelated["id"], now, False, layout_stats)

    body = _health_body()
    rate_item = _health_item(body, rate["id"])
    auth_item = _health_item(body, auth["id"])
    unrelated_item = _health_item(body, unrelated["id"])
    assert rate_item["status"] == "rate_limited" and rate_item["gate_reason"] == "rate_limited"
    assert auth_item["status"] == "auth" and auth_item["gate_reason"] == "auth_fail"
    assert unrelated_item["status"] == "failed"
    assert unrelated_item["gate_reason"] == "rate_limited"
    assert unrelated_item["last_result"] == "failed"
    assert unrelated_item["diagnosis_group"] == "structure_adaptation"
    assert "登录" not in (unrelated_item["last_advice"] or "")
    assert body["summary"]["counts"]["rate_limited"] == 1
    assert body["summary"]["counts"]["auth"] == 1
    assert body["summary"]["counts"]["failed"] == 1
    assert body["summary"]["gated"] == 3
    second = _health_body()
    assert second["cache"]["hit"] is True
    for source, expected in (
        (rate, "rate_limited"), (auth, "auth"), (unrelated, "failed"),
    ):
        assert _health_item(second, source["id"])["status"] == expected


_LEGACY_LAYOUT_ERROR = "javdb 列表结构无法解析（layout_or_empty），未重试匿名/自动登录"
_LEGACY_LAYOUT_STATS = {
    "list_layout": 1, "lists_failed": 0, "lists_scanned": 1,
    "reasons": {"list_layout": 1},
}


def test_health_legacy_layout_counter_reason_without_stop_reason_is_failed_not_auth(health_clean) -> None:
    """旧行/旧轮缺 stop_reason/outcome，但有明确同次 list_layout 计数与 reasons。"""
    now = int(time.time())
    source = _javdb_source("Legacy layout counter")
    _set_source_run(
        source["id"], last_run=now, last_ok=None, last_new=None, last_count=0,
        last_error=_LEGACY_LAYOUT_ERROR, last_stats=dict(_LEGACY_LAYOUT_STATS),
    )
    _add_round(source["id"], now, False, dict(_LEGACY_LAYOUT_STATS))
    with db.session() as conn:
        before_source = dict(conn.execute(
            "SELECT last_run,last_ok,last_new,last_count,last_error,last_stats "
            "FROM sources WHERE id=?", (source["id"],)
        ).fetchone())
        before_rounds = [dict(r) for r in conn.execute(
            "SELECT id,source_id,at,ok,stats FROM source_rounds WHERE source_id=? ORDER BY id",
            (source["id"],),
        ).fetchall()]

    body = _health_body()
    item = _health_item(body, source["id"])
    assert item["status"] == "failed"
    assert item["status_label"] == "失败"
    assert item["last_result"] == "failed"
    assert item["diagnosis_group"] == "structure_adaptation"
    assert "结构" in (item["last_advice"] or "")
    assert "登录" not in (item["last_advice"] or "")
    assert "结构" in (item["diagnosis_advice"] or "")
    assert item["outcome"] == "unknown"
    assert item["latest_round"]["outcome"] == "unknown"
    assert item["latest_round"]["stop_reason"] is None
    assert item["latest_round"]["reasons"] == [{"code": "list_layout", "label": "列表结构无法解析", "count": 1}]
    assert item["stop_reason"] is None
    assert item["evidence_quality"] == "recorded"
    assert item["last_attempt_recorded"] is True
    assert item["last_stats"] == _LEGACY_LAYOUT_STATS
    assert body["summary"]["counts"]["failed"] == 1
    assert body["summary"]["counts"]["auth"] == 0
    direct = source_health.snapshot(now=now)
    direct_item = next(row for row in direct["items"] if row["id"] == source["id"])
    assert direct_item["status"] == "failed"
    assert direct_item["diagnosis_group"] == "structure_adaptation"
    assert "登录" not in (direct_item["last_advice"] or "")

    with db.session() as conn:
        after_source = dict(conn.execute(
            "SELECT last_run,last_ok,last_new,last_count,last_error,last_stats "
            "FROM sources WHERE id=?", (source["id"],)
        ).fetchone())
        after_rounds = [dict(r) for r in conn.execute(
            "SELECT id,source_id,at,ok,stats FROM source_rounds WHERE source_id=? ORDER BY id",
            (source["id"],),
        ).fetchall()]
    assert after_source == before_source
    assert after_rounds == before_rounds


def test_health_legacy_layout_same_second_latest_round_and_stale_round_not_reused(health_clean) -> None:
    now = int(time.time())
    marked = {**_LEGACY_LAYOUT_STATS, "round_recorded": 1}
    matched = _javdb_source("Legacy same second matched")
    _set_source_run(
        matched["id"], last_run=now, last_ok=None, last_new=None, last_count=0,
        last_error=_LEGACY_LAYOUT_ERROR, last_stats=dict(marked),
    )
    _add_round(matched["id"], now, False, {
        "outcome": "blocked", "stop_reason": "auth_fail", "stop_stage": "list",
        "reasons": {"auth_fail": 1},
    })
    newer_id = _add_round(matched["id"], now, False, dict(marked))

    stale = _javdb_source("Legacy stale matching round")
    _set_source_run(
        stale["id"], last_run=now, last_ok=None, last_new=None, last_count=0,
        last_error=_LEGACY_LAYOUT_ERROR, last_stats=dict(_LEGACY_LAYOUT_STATS),
    )
    _add_round(stale["id"], now - 10, False, dict(_LEGACY_LAYOUT_STATS))

    older_match = _javdb_source("Legacy older match shadowed")
    _set_source_run(
        older_match["id"], last_run=now, last_ok=None, last_new=None, last_count=0,
        last_error=_LEGACY_LAYOUT_ERROR, last_stats=dict(_LEGACY_LAYOUT_STATS),
    )
    _add_round(older_match["id"], now - 1, False, dict(_LEGACY_LAYOUT_STATS))
    _add_round(older_match["id"], now, False, {
        "stop_reason": "auth_fail", "stop_stage": "list", "reasons": {"auth_fail": 1},
    })

    body = _health_body()
    matched_item = _health_item(body, matched["id"])
    assert matched_item["latest_round"]["id"] == newer_id
    assert matched_item["status"] == "failed"
    assert matched_item["diagnosis_group"] == "structure_adaptation"
    assert "登录" not in (matched_item["last_advice"] or "")

    for source in (stale, older_match):
        item = _health_item(body, source["id"])
        assert item["status"] == "auth"
        assert item["diagnosis_group"] == "permission_rate_limit"
        assert "登录" in (item["last_advice"] or "")


def test_health_legacy_layout_rejects_conflict_missing_invalid_and_mixed_evidence(health_clean) -> None:
    now = int(time.time())
    cases: list[tuple[str, dict, dict | None, int | None, bool]] = [
        ("row round conflict", dict(_LEGACY_LAYOUT_STATS),
         {**_LEGACY_LAYOUT_STATS, "list_layout": 2, "reasons": {"list_layout": 2}}, now, True),
        ("no round", dict(_LEGACY_LAYOUT_STATS), None, None, False),
        ("unrecorded marker", {**_LEGACY_LAYOUT_STATS, "round_recorded": 0},
         {**_LEGACY_LAYOUT_STATS, "round_recorded": 0}, now, True),
        ("missing counter", {"lists_scanned": 1, "reasons": {"list_layout": 1}},
         {"lists_scanned": 1, "reasons": {"list_layout": 1}}, now, True),
        ("zero counter", {**_LEGACY_LAYOUT_STATS, "list_layout": 0},
         {**_LEGACY_LAYOUT_STATS, "list_layout": 0}, now, True),
        ("negative counter", {**_LEGACY_LAYOUT_STATS, "list_layout": -1},
         {**_LEGACY_LAYOUT_STATS, "list_layout": -1}, now, True),
        ("bool counter", {**_LEGACY_LAYOUT_STATS, "list_layout": True},
         {**_LEGACY_LAYOUT_STATS, "list_layout": True}, now, True),
        ("string counter", {**_LEGACY_LAYOUT_STATS, "list_layout": "1"},
         {**_LEGACY_LAYOUT_STATS, "list_layout": "1"}, now, True),
        ("count mismatch", {**_LEGACY_LAYOUT_STATS, "list_layout": 1, "reasons": {"list_layout": 2}},
         {**_LEGACY_LAYOUT_STATS, "list_layout": 1, "reasons": {"list_layout": 2}}, now, True),
        ("mixed reasons tie", {**_LEGACY_LAYOUT_STATS, "reasons": {"list_layout": 1, "timeout": 1}},
         {**_LEGACY_LAYOUT_STATS, "reasons": {"list_layout": 1, "timeout": 1}}, now, True),
        ("mixed dominant layout", {**_LEGACY_LAYOUT_STATS, "list_layout": 5, "reasons": {"list_layout": 5, "timeout": 1}},
         {**_LEGACY_LAYOUT_STATS, "list_layout": 5, "reasons": {"list_layout": 5, "timeout": 1}}, now, True),
        ("reasons only", {"lists_scanned": 1, "reasons": {"list_layout": 1}},
         {"lists_scanned": 1, "reasons": {"list_layout": 1}}, now, True),
        ("counter only", {"list_layout": 1, "lists_scanned": 1},
         {"list_layout": 1, "lists_scanned": 1}, now, True),
        ("other reason", {"list_layout": 1, "lists_scanned": 1, "reasons": {"timeout": 1}},
         {"list_layout": 1, "lists_scanned": 1, "reasons": {"timeout": 1}}, now, True),
        ("other positive counter", {**_LEGACY_LAYOUT_STATS, "detail_structure_unknown": 1},
         {**_LEGACY_LAYOUT_STATS, "detail_structure_unknown": 1}, now, True),
        ("no last_run", dict(_LEGACY_LAYOUT_STATS), dict(_LEGACY_LAYOUT_STATS), None, False),
    ]
    sources_by_name = []
    for idx, (name, row_stats, round_stats, round_at, add_round) in enumerate(cases):
        source = _javdb_source(f"Legacy reject {idx} {name}")
        _set_source_run(
            source["id"], last_run=now if name != "no last_run" else None,
            last_ok=None, last_new=None, last_count=0,
            last_error=_LEGACY_LAYOUT_ERROR, last_stats=row_stats,
        )
        if add_round and round_stats is not None:
            _add_round(source["id"], round_at if round_at is not None else now, False, round_stats)
        sources_by_name.append((name, source["id"]))
    body = _health_body()
    for name, sid in sources_by_name:
        item = _health_item(body, sid)
        assert item["status"] == "auth", (name, item["status"], item["diagnosis_group"])
        assert item["diagnosis_group"] == "permission_rate_limit", name
        assert "登录" in (item["last_advice"] or ""), name


def test_health_legacy_layout_preserves_explicit_stop_reason_pure_text_partial_metadata_gate(
    health_clean, monkeypatch,
) -> None:
    now = int(time.time())
    explicit = _javdb_source("Legacy explicit auth wins")
    explicit_stats = {
        "outcome": "blocked", "stop_reason": "auth_fail", "stop_stage": "list",
        "reasons": {"list_layout": 1}, "list_layout": 1,
    }
    _set_source_run(
        explicit["id"], last_run=now, last_ok=None, last_new=None, last_count=0,
        last_error=_LEGACY_LAYOUT_ERROR, last_stats={k: v for k, v in explicit_stats.items() if k != "outcome"},
    )
    _add_round(explicit["id"], now, False, explicit_stats)

    pure_text = _javbus_source("Legacy pure auth text")
    _set_source_run(
        pure_text["id"], last_run=now, last_ok=None, last_new=None, last_count=0,
        last_error="401 Unauthorized 登录态失效", last_stats={},
    )

    partial = _javdb_source("Legacy partial keeps partial")
    partial_stats = {**_LEGACY_LAYOUT_STATS, "partial_error": 1}
    _set_source_run(
        partial["id"], last_run=now, last_ok=now - 100, last_new=0, last_count=0,
        last_error=_LEGACY_LAYOUT_ERROR, last_stats=partial_stats,
    )
    _add_round(partial["id"], now, False, dict(partial_stats))

    metadata = _javdb_source("Legacy metadata only keeps metadata")
    metadata_stats = {**_LEGACY_LAYOUT_STATS, "feed_metadata_only": 1}
    _set_source_run(
        metadata["id"], last_run=now, last_ok=now - 100, last_new=0, last_count=0,
        last_error=_LEGACY_LAYOUT_ERROR, last_stats=metadata_stats,
    )
    _add_round(metadata["id"], now, False, dict(metadata_stats))

    gates = {
        "rss": {
            "kind": "rss", "reason": "rate_limited", "label": "被限流", "stage": "list",
            "until": now + 60, "remaining": 60, "at": now,
        },
    }
    monkeypatch.setattr(cr, "get_gate", lambda kind, now=None: gates.get(kind))
    gated = sources.save_source(
        {"name": "Legacy gated layout", "kind": "rss", "url": "https://example.invalid/legacy-gated"},
        allow_formal=True,
    )
    _set_source_run(
        gated["id"], last_run=now, last_ok=None, last_new=None, last_count=0,
        last_error=_LEGACY_LAYOUT_ERROR, last_stats=dict(_LEGACY_LAYOUT_STATS),
    )
    _add_round(gated["id"], now, False, dict(_LEGACY_LAYOUT_STATS))

    body = _health_body()
    explicit_item = _health_item(body, explicit["id"])
    assert explicit_item["status"] == "auth"
    assert explicit_item["outcome"] == "blocked"
    assert explicit_item["stop_reason"] == "auth_fail"

    pure_item = _health_item(body, pure_text["id"])
    assert pure_item["status"] == "auth"
    assert pure_item["diagnosis_group"] == "permission_rate_limit"
    assert "登录" in (pure_item["last_advice"] or "")

    partial_item = _health_item(body, partial["id"])
    assert partial_item["status"] == "partial"
    assert partial_item["last_result"] == "partial"
    assert partial_item["result_kind"] == "partial"
    assert partial_item["diagnosis_group"] == "structure_adaptation"

    metadata_item = _health_item(body, metadata["id"])
    assert metadata_item["status"] == "metadata_only"
    assert metadata_item["result_kind"] == "metadata_only"

    gated_item = _health_item(body, gated["id"])
    assert gated_item["status"] == "failed"
    assert gated_item["gate_reason"] == "rate_limited"
    assert gated_item["diagnosis_group"] == "structure_adaptation"
    assert "登录" not in (gated_item["last_advice"] or "")


def test_health_legacy_layout_hot_cold_cache_asgi_contract_no_writes(health_clean) -> None:
    now = int(time.time())
    source = _javdb_source("Legacy layout cache contract")
    _set_source_run(
        source["id"], last_run=now, last_ok=None, last_new=None, last_count=0,
        last_error=_LEGACY_LAYOUT_ERROR, last_stats=dict(_LEGACY_LAYOUT_STATS),
    )
    _add_round(source["id"], now, False, dict(_LEGACY_LAYOUT_STATS))
    with db.session() as conn:
        before = {
            "source": dict(conn.execute("SELECT * FROM sources WHERE id=?", (source["id"],)).fetchone()),
            "rounds": [dict(r) for r in conn.execute(
                "SELECT id,source_id,at,ok,stats FROM source_rounds WHERE source_id=? ORDER BY id",
                (source["id"],),
            ).fetchall()],
        }
    cold = _health_body()
    cold_item = _health_item(cold, source["id"])
    assert cold["cache"]["hit"] is False
    assert cold_item["status"] == "failed"
    assert cold_item["diagnosis_group"] == "structure_adaptation"
    assert "登录" not in (cold_item["last_advice"] or "")
    assert cold_item["latest_round"]["outcome"] == "unknown"
    assert cold_item["latest_round"]["stop_reason"] is None
    assert cold_item["reasons"] == [{"code": "list_layout", "label": "列表结构无法解析", "count": 1}]
    assert cold_item["last_attempt_recorded"] is True
    json.dumps(cold, ensure_ascii=False)  # ASGI/frontend contract remains JSON serializable
    hot = _health_body()
    hot_item = _health_item(hot, source["id"])
    assert hot["cache"]["hit"] is True
    assert hot_item["status"] == "failed"
    assert hot_item["diagnosis_group"] == "structure_adaptation"
    assert "登录" not in (hot_item["last_advice"] or "")
    assert hot_item["last_stats"] == cold_item["last_stats"]
    with db.session() as conn:
        after = {
            "source": dict(conn.execute("SELECT * FROM sources WHERE id=?", (source["id"],)).fetchone()),
            "rounds": [dict(r) for r in conn.execute(
                "SELECT id,source_id,at,ok,stats FROM source_rounds WHERE source_id=? ORDER BY id",
                (source["id"],),
            ).fetchall()],
        }
    assert after == before


def test_health_javdb_config_advice_exact_same_attempt_cold_hot(health_clean) -> None:
    """非法 pages/max_details 的同次 config 证据给出具体建议，冷热缓存一致且不写 DB。"""
    now = int(time.time())
    msg = sites_javdb.JAVDB_CONFIG_MESSAGES["pages"]
    advice = sites_javdb.JAVDB_CONFIG_ADVICES["pages"]
    stats = {
        "outcome": "failed", "stop_reason": "unknown_result", "stop_stage": "config",
        "reasons": {"unknown_result": 1}, "round_recorded": 1,
    }
    source = _javdb_source("F2b config pages")
    _set_source_run(
        source["id"], last_run=now, last_ok=None, last_new=None, last_count=0,
        last_error=msg, last_stats={k: v for k, v in stats.items() if k != "outcome"},
    )
    _add_round(source["id"], now, False, {
        "outcome": "blocked", "stop_reason": "auth_fail", "stop_stage": "list",
        "reasons": {"auth_fail": 1},
    })
    config_round_id = _add_round(source["id"], now, False, dict(stats))
    with db.session() as conn:
        before_source = dict(conn.execute("SELECT * FROM sources WHERE id=?", (source["id"],)).fetchone())
        before_rounds = [dict(r) for r in conn.execute(
            "SELECT id,source_id,at,ok,stats FROM source_rounds WHERE source_id=? ORDER BY id",
            (source["id"],),
        ).fetchall()]

    cold = _health_body()
    item = _health_item(cold, source["id"])
    assert cold["cache"]["hit"] is False
    assert item["status"] == "failed" and item["diagnosis_group"] == "insufficient_data"
    assert item["diagnosis_advice"] == advice and item["last_advice"] == advice
    assert "pages" in advice and "本次未发起请求" in advice
    assert "响应无法解析" not in (item["diagnosis_advice"] or "")
    assert "连接失败" not in (item["last_advice"] or "")
    assert item["last_error"] == msg
    assert item["stop_reason"] == "unknown_result" and item["stop_stage"] == "config"
    assert item["latest_round"]["id"] == config_round_id
    assert item["latest_round"]["stop_stage"] == "config"
    assert item["latest_round"]["reasons"] == [{"code": "unknown_result", "label": "未知失败", "count": 1}]

    warm = _health_body()
    assert warm["cache"]["hit"] is True
    warm_item = _health_item(cold, source["id"])
    assert warm_item["status"] == "failed"
    assert warm_item["diagnosis_advice"] == advice and warm_item["last_advice"] == advice
    with db.session() as conn:
        after_source = dict(conn.execute("SELECT * FROM sources WHERE id=?", (source["id"],)).fetchone())
        after_rounds = [dict(r) for r in conn.execute(
            "SELECT id,source_id,at,ok,stats FROM source_rounds WHERE source_id=? ORDER BY id",
            (source["id"],),
        ).fetchall()]
    assert after_source == before_source and after_rounds == before_rounds


def test_health_config_advice_does_not_override_unproven_or_other_evidence(health_clean) -> None:
    now = int(time.time())
    msg = sites_javdb.JAVDB_CONFIG_MESSAGES["pages"]
    advice = sites_javdb.JAVDB_CONFIG_ADVICES["pages"]

    # Row without explicit stop_stage but a round carrying it: core mismatch, no inference.
    unproven = _javdb_source("F2b unproven stage")
    row_stats = {"stop_reason": "unknown_result", "reasons": {"unknown_result": 1}}
    _set_source_run(
        unproven["id"], last_run=now, last_ok=None, last_new=None, last_count=0,
        last_error=msg, last_stats=row_stats,
    )
    _add_round(unproven["id"], now, False, {
        "outcome": "failed", **row_stats, "stop_stage": "config",
    })

    # Stale matching round cannot supply config stage to an old row lacking it.
    stale = _javdb_source("F2b stale config round")
    stale_row_stats = {"stop_reason": "unknown_result", "reasons": {"unknown_result": 1}}
    _set_source_run(
        stale["id"], last_run=now, last_ok=None, last_new=None, last_count=0,
        last_error=msg, last_stats=stale_row_stats,
    )
    _add_round(stale["id"], now - 10, False, {"outcome": "failed", **stale_row_stats, "stop_stage": "config"})

    # Unrecorded round with explicit row stop_stage + fixed message still uses row evidence.
    unrecorded = _javdb_source("F2b unrecorded config row")
    _set_source_run(
        unrecorded["id"], last_run=now, last_ok=None, last_new=None, last_count=0,
        last_error=msg, last_stats={"stop_reason": "unknown_result", "stop_stage": "config",
                                    "reasons": {"unknown_result": 1}, "round_recorded": 0},
    )

    # Normal network/parse exception keeps its own advice.
    normal = _javdb_source("F2b real parse error")
    _set_source_run(
        normal["id"], last_run=now, last_ok=None, last_new=None, last_count=0,
        last_error="unrelated parser failure",
        last_stats={"stop_reason": "unknown_result", "stop_stage": "list", "reasons": {"unknown_result": 1}},
    )

    # JavBus config-stage reasons must not be rewritten to JavDB param advice.
    javbus_cfg = _javbus_source("F2b javbus config")
    javbus_stats = {"stop_reason": "identity_mismatch", "stop_stage": "config", "reasons": {"identity_mismatch": 1}}
    _set_source_run(
        javbus_cfg["id"], last_run=now, last_ok=None, last_new=None, last_count=0,
        last_error="正式源源站配置无效", last_stats=javbus_stats,
    )
    _add_round(javbus_cfg["id"], now, False, {"outcome": "failed", **javbus_stats})

    body = _health_body()
    for source in (unproven, stale):
        item = _health_item(body, source["id"])
        assert item["diagnosis_advice"] != advice and item["last_advice"] != advice
        assert "检查 pages" not in (item["last_advice"] or "")
    unrecorded_item = _health_item(body, unrecorded["id"])
    assert unrecorded_item["last_attempt_recorded"] is False
    assert unrecorded_item["diagnosis_advice"] == advice
    assert unrecorded_item["last_advice"] == advice
    assert unrecorded_item["latest_round"] is None
    normal_item = _health_item(body, normal["id"])
    assert normal_item["diagnosis_group"] == "structure_adaptation"
    assert "来源页面结构可能已变化" in (normal_item["diagnosis_advice"] or "")
    assert "响应无法解析或为空" in (normal_item["last_advice"] or "")
    assert "检查 pages" not in (normal_item["last_advice"] or "")
    javbus_item = _health_item(body, javbus_cfg["id"])
    assert javbus_item["stop_stage"] == "config"
    assert "检查 pages" not in (javbus_item["diagnosis_advice"] or "")
    assert "检查 pages" not in (javbus_item["last_advice"] or "")
