"""Synthetic SQLite trigger tests for atomic source-run/round recording."""
from __future__ import annotations

import asyncio
import json
import time

import httpx
import pytest

from app import (
    collect_reasons as cr,
    config,
    covers,
    db,
    feed,
    settings_store,
    sites,
    sites_javbus,
    source_health,
    sources,
    translate_worker,
)
from app.main import app


@pytest.fixture()
def atomic_db(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "DB_PATH", tmp_path / "atomic.sqlite")
    monkeypatch.setattr(covers, "enqueue_many", lambda *a, **k: None)
    monkeypatch.setattr(translate_worker, "enqueue_source_hashes", lambda *a, **k: None)
    settings_store.invalidate()
    source_health.clear_cache()
    db.init_db()
    settings_store.set_many({"auth.enabled": False})
    try:
        yield
    finally:
        settings_store.invalidate()
        source_health.clear_cache()


def _source(name: str = "Atomic JavBus") -> dict:
    slug = "".join(ch if ch.isalnum() else "-" for ch in name).strip("-") or "source"
    return sources.save_source({
        "name": name,
        "kind": "javbus",
        "url": f"https://example.invalid/{slug}",
        "enabled": True,
        "params": {},
    }, allow_formal=True)


def _install_trigger(sid: int) -> str:
    name = f"synthetic_round_fail_{sid}"
    with db.session() as conn:
        conn.execute(f"DROP TRIGGER IF EXISTS {name}")
        conn.execute(
            f"CREATE TRIGGER {name} BEFORE INSERT ON source_rounds "
            f"WHEN NEW.source_id = {int(sid)} BEGIN "
            "SELECT RAISE(ABORT, 'synthetic round write interrupted'); END"
        )
    return name


def _drop_trigger(name: str) -> None:
    with db.session() as conn:
        conn.execute(f"DROP TRIGGER IF EXISTS {name}")


def _row_and_rounds(sid: int) -> tuple[dict, list[dict]]:
    with db.session() as conn:
        row = dict(conn.execute(
            "SELECT last_run,last_ok,last_new,last_count,last_error,last_stats "
            "FROM sources WHERE id=?", (sid,),
        ).fetchone())
        rounds = [dict(r) for r in conn.execute(
            "SELECT id,at,ok,stats FROM source_rounds WHERE source_id=? ORDER BY id",
            (sid,),
        ).fetchall()]
    row["last_stats"] = json.loads(row.get("last_stats") or "{}")
    for r in rounds:
        r["stats"] = json.loads(r.get("stats") or "{}")
    return row, rounds


def _api_health() -> dict:
    async def run():
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://suk.test") as client:
            resp = await client.get("/api/sources/health")
            assert resp.status_code == 200
            return resp.json()

    return asyncio.run(run())


def _item(body: dict, sid: int) -> dict:
    return next(item for item in body["items"] if item["id"] == sid)


def _snapshot(sid: int) -> dict:
    body = source_health.snapshot()
    return next(item for item in body["items"] if item["id"] == sid)


def _db_snapshot() -> dict:
    out = {}
    with db.session() as conn:
        for table in ("sources", "source_rounds", "feed_state"):
            rows = [dict(r) for r in conn.execute(f'SELECT * FROM "{table}"').fetchall()]
            out[table] = rows
    return json.loads(json.dumps(out, sort_keys=True, default=str))


def _fetch_behavior(monkeypatch, sid: int, behavior: dict) -> None:
    movie = {"id": "SYN-ATOMIC-001", "title": "Synthetic atomic", "date": "2020-08-15"}
    item = sites_javbus._work_item(
        movie, movie,
        {"link": "magnet:?xt=urn:btih:" + "c" * 40,
         "shareDate": "2020-08-15", "size": "2GB"},
    )

    async def fetch(kind, src, *, stats_out, **kwargs):
        mode = behavior.get(sid, "zero_fail")
        if mode == "zero_fail":
            stats_out.update({
                "javbus_lists": 1, "javbus_pages_read": 1, "javbus_movies": 1,
                "javbus_details_attempted": 1, "javbus_details_ok": 0,
                "javbus_details_failed": 1, "javbus_magnets_failed": 0,
                "reasons": {"timeout": 1},
            })
            return []
        if mode == "partial":
            stats_out.update({
                "javbus_lists": 1, "javbus_pages_read": 1, "javbus_movies": 1,
                "javbus_details_attempted": 1, "javbus_details_ok": 1,
                "javbus_details_failed": 0, "javbus_magnets_failed": 1,
                "reasons": {"timeout": 1},
            })
            return [item]
        stats_out.update({
            "javbus_lists": 1, "javbus_pages_read": 1, "javbus_movies": 1,
            "javbus_details_attempted": 1, "javbus_details_ok": 1,
            "javbus_details_failed": 0, "javbus_magnets_failed": 0,
        })
        return [item]

    monkeypatch.setattr(sites, "fetch", fetch)


def _access_health(sid: int) -> dict:
    source_health.clear_cache()
    before = _db_snapshot()
    body = _api_health()
    after = _db_snapshot()
    assert after == before
    item = _item(body, sid)
    direct = _snapshot(sid)
    for field in ("status", "last_result", "result_kind", "diagnosis_group",
                  "diagnosis_advice", "last_attempt_recorded", "latest_round",
                  "last_attempt_round", "reasons", "outcome"):
        assert item.get(field) == direct.get(field), field
    return item


def test_triggered_first_failure_keeps_failure_and_marks_unrecorded(atomic_db, monkeypatch) -> None:
    now = int(time.time())
    monkeypatch.setattr(sources.time, "time", lambda: now)
    source = _source("L1 Atomic failure")
    sid = source["id"]
    _fetch_behavior(monkeypatch, sid, {sid: "zero_fail"})
    trig = _install_trigger(sid)
    result = asyncio.run(feed.refresh_source(source))
    _drop_trigger(trig)

    assert result["ok"] is False and result["outcome"] == "failed"
    row, rounds = _row_and_rounds(sid)
    assert row["last_run"] == now
    assert row["last_error"]
    assert row["last_stats"]["outcome"] == "failed"
    assert row["last_stats"]["partial_error"] == 1
    assert row["last_stats"]["round_recorded"] == 0
    assert rounds == []
    item = _access_health(sid)
    assert item["status"] == "failed"
    assert item["last_result"] == "failed"
    assert item["result_kind"] == "unknown"
    assert item["latest_round"] is None
    assert item["last_attempt_round"] is None
    assert item["last_attempt_recorded"] is False
    assert item["outcome"] is None
    assert item["last_recorded_run_at"] == now
    assert item["diagnosis_group"] == "insufficient_data"
    assert "部分条目入库" not in item["diagnosis_advice"]
    # Current-attempt reasons/exits remain on the source row; top-level round
    # fields stay historical/empty until a round is actually recorded.
    assert row["last_stats"]["reasons"] == {"timeout": 1, "detail_partial": 1}
    assert row["last_stats"]["stop_reason"] == "detail_partial"
    assert item["last_stats"]["reasons"] == {"timeout": 1, "detail_partial": 1}
    assert item["reasons"] == []
    source_health.clear_cache()
    cold = _api_health()
    hot = _api_health()
    assert cold["cache"]["hit"] is False and hot["cache"]["hit"] is True
    assert _item(cold, sid)["last_attempt_recorded"] is False
    assert _item(hot, sid)["last_attempt_recorded"] is False
    assert _item(hot, sid)["status"] == "failed"

    # Repeated failed retries remain truthful and retain no-round signal.
    trig = _install_trigger(sid)
    retry = asyncio.run(feed.refresh_source(sources.get_source(sid)))
    _drop_trigger(trig)
    assert retry["outcome"] == "failed"
    row2, rounds2 = _row_and_rounds(sid)
    assert rounds2 == []
    assert row2["last_stats"]["round_recorded"] == 0
    assert row2["last_stats"]["outcome"] == "failed"
    retry_item = _access_health(sid)
    assert retry_item["status"] == "failed"
    assert retry_item["last_attempt_recorded"] is False

    # Once SQLite accepts the round again, the same source records normally.
    _fetch_behavior(monkeypatch, sid, {sid: "zero_fail"})
    asyncio.run(feed.refresh_source(sources.get_source(sid)))
    row3, rounds3 = _row_and_rounds(sid)
    assert len(rounds3) == 1
    round_stats = rounds3[0]["stats"]
    assert round_stats["outcome"] == "failed"
    assert round_stats["round_recorded"] == 1
    assert {k: v for k, v in round_stats.items() if k != "outcome"} == row3["last_stats"]
    recovered = _access_health(sid)
    assert recovered["last_attempt_recorded"] is True
    assert recovered["latest_round"]["outcome"] == "failed"
    assert recovered["status"] == "failed"


def test_triggered_failure_after_success_preserves_old_round(atomic_db, monkeypatch) -> None:
    clock = {"t": int(time.time())}
    monkeypatch.setattr(sources.time, "time", lambda: clock["t"])
    source = _source("L2 Failure after success")
    sid = source["id"]
    _fetch_behavior(monkeypatch, sid, {sid: "success"})
    first = asyncio.run(feed.refresh_source(source))
    assert first["ok"] is True and first["outcome"] == "ok_new"
    row1, rounds1 = _row_and_rounds(sid)
    assert len(rounds1) == 1
    old_round = rounds1[0]
    old_ok = row1["last_ok"]
    old_new = row1["last_new"]
    item1 = _access_health(sid)
    assert item1["last_attempt_recorded"] is True
    assert item1["status"] == "ok"

    clock["t"] += 100
    _fetch_behavior(monkeypatch, sid, {sid: "zero_fail"})
    trig = _install_trigger(sid)
    result = asyncio.run(feed.refresh_source(sources.get_source(sid)))
    assert result["outcome"] == "failed"
    row2, rounds2 = _row_and_rounds(sid)
    assert [r["id"] for r in rounds2] == [old_round["id"]]
    assert rounds2[0]["stats"] == old_round["stats"]
    assert row2["last_run"] == clock["t"]
    assert row2["last_ok"] == old_ok
    assert row2["last_new"] == old_new
    assert row2["last_error"]
    assert row2["last_stats"]["outcome"] == "failed"
    assert row2["last_stats"]["round_recorded"] == 0
    item2 = _access_health(sid)
    assert item2["status"] == "failed"
    assert item2["last_result"] == "failed"
    assert item2["result_kind"] == "unknown"
    assert item2["latest_round"]["id"] == old_round["id"]
    assert item2["latest_round"]["outcome"] == "ok_new"
    assert item2["last_attempt_recorded"] is False
    assert item2["last_recorded_run_at"] == clock["t"]
    assert "部分条目入库" not in item2["diagnosis_advice"]

    clock["t"] += 100
    retry = asyncio.run(feed.refresh_source(sources.get_source(sid)))
    assert retry["outcome"] == "failed"
    row3, rounds3 = _row_and_rounds(sid)
    assert [r["id"] for r in rounds3] == [old_round["id"]]
    assert row3["last_run"] == clock["t"]
    assert row3["last_stats"]["round_recorded"] == 0
    item3 = _access_health(sid)
    assert item3["last_attempt_recorded"] is False
    assert item3["last_recorded_run_at"] == clock["t"]
    assert item3["status"] == "failed"
    _drop_trigger(trig)


def test_triggered_same_second_partial_after_failure_keeps_partial(
    atomic_db, monkeypatch
) -> None:
    now = int(time.time())
    monkeypatch.setattr(sources.time, "time", lambda: now)
    source = _source("L3 Same second partial")
    sid = source["id"]
    _fetch_behavior(monkeypatch, sid, {sid: "zero_fail"})
    first = asyncio.run(feed.refresh_source(source))
    assert first["outcome"] == "failed"
    row1, rounds1 = _row_and_rounds(sid)
    assert len(rounds1) == 1
    old_round = rounds1[0]
    assert old_round["at"] == now
    assert old_round["stats"]["outcome"] == "failed"
    assert row1["last_stats"]["round_recorded"] == 1

    _fetch_behavior(monkeypatch, sid, {sid: "partial"})
    trig = _install_trigger(sid)
    partial = asyncio.run(feed.refresh_source(sources.get_source(sid)))
    assert partial["outcome"] == "partial"
    row2, rounds2 = _row_and_rounds(sid)
    assert [r["id"] for r in rounds2] == [old_round["id"]]
    assert rounds2[0]["at"] == now
    assert rounds2[0]["stats"] == old_round["stats"]
    assert row2["last_run"] == now
    assert row2["last_stats"]["outcome"] == "partial"
    assert row2["last_stats"]["round_recorded"] == 0
    assert row2["last_stats"]["partial_error"] == 1
    assert row2["last_stats"]["javbus_magnets_failed"] == 1
    item = _access_health(sid)
    assert item["status"] == "partial"
    assert item["last_result"] == "partial"
    assert item["result_kind"] == "partial"
    assert item["latest_round"]["id"] == old_round["id"]
    assert item["latest_round"]["outcome"] == "failed"
    assert item["last_attempt_recorded"] is False
    assert item["last_recorded_run_at"] == now
    assert item["diagnosis_group"] == "structure_adaptation"
    assert "部分条目入库" in item["diagnosis_advice"]

    retry = asyncio.run(feed.refresh_source(sources.get_source(sid)))
    assert retry["outcome"] == "partial"
    row3, rounds3 = _row_and_rounds(sid)
    assert [r["id"] for r in rounds3] == [old_round["id"]]
    assert row3["last_stats"]["round_recorded"] == 0
    assert _access_health(sid)["last_attempt_recorded"] is False
    _drop_trigger(trig)


def test_write_failure_preserves_business_result_and_reasons(atomic_db, monkeypatch) -> None:
    now = int(time.time())
    monkeypatch.setattr(sources.time, "time", lambda: now)
    normal = _source("Normal failure result")
    broken = _source("Triggered failure result")
    _fetch_behavior(monkeypatch, normal["id"], {
        normal["id"]: "zero_fail", broken["id"]: "zero_fail",
    })
    normal_result = asyncio.run(feed.refresh_source(normal))
    trig = _install_trigger(broken["id"])
    broken_result = asyncio.run(feed.refresh_source(broken))
    _drop_trigger(trig)
    for field in ("ok", "outcome", "error", "items", "new", "hashes", "stats"):
        assert broken_result.get(field) == normal_result.get(field), field
    assert normal_result["ok"] is False and normal_result["outcome"] == "failed"
    row, rounds = _row_and_rounds(broken["id"])
    assert rounds == []
    assert row["last_stats"]["reasons"] == {
        "timeout": 1, "detail_partial": 1,
    }
    assert row["last_stats"]["round_recorded"] == 0


def test_triggered_gate_round_preserves_gate_priority_and_unrecorded(
    atomic_db, monkeypatch
) -> None:
    now = int(time.time())
    monkeypatch.setattr(sources.time, "time", lambda: now)
    source = _source("Gate write failure")
    sid = source["id"]
    cr.set_gate("javbus", "rate_limited", retry_after=120, stage="list", now=now)
    _fetch_behavior(monkeypatch, sid, {sid: "zero_fail"})
    trig = _install_trigger(sid)
    result = asyncio.run(feed.refresh_source(source))
    _drop_trigger(trig)
    assert result["ok"] is False and result.get("code") == "site_gate"
    row, rounds = _row_and_rounds(sid)
    assert rounds == []
    assert row["last_stats"]["outcome"] == "blocked"
    assert row["last_stats"]["round_recorded"] == 0
    assert row["last_stats"]["gate_blocked"] == 1
    assert row["last_stats"]["stop_reason"] == "rate_limited"
    item = _access_health(sid)
    assert item["status"] == "rate_limited"
    assert item["last_result"] == "failed"
    assert item["result_kind"] == "unknown"
    assert item["last_attempt_recorded"] is False
    assert item["gate_reason"] == "rate_limited"
    assert item["gate_remaining"] > 0
    assert item["retry_allowed"] is False
    assert item["latest_round"] is None


def test_normal_atomic_writes_and_legacy_signal_compatibility(atomic_db, monkeypatch) -> None:
    now = int(time.time())
    monkeypatch.setattr(sources.time, "time", lambda: now)
    source = _source("Normal atomic")
    sid = source["id"]
    _fetch_behavior(monkeypatch, sid, {sid: "zero_fail"})
    failed = asyncio.run(feed.refresh_source(source))
    assert failed["outcome"] == "failed"
    row, rounds = _row_and_rounds(sid)
    assert len(rounds) == 1
    assert row["last_stats"]["round_recorded"] == 1
    assert rounds[0]["stats"]["round_recorded"] == 1
    assert rounds[0]["stats"]["outcome"] == "failed"
    assert {k: v for k, v in rounds[0]["stats"].items() if k != "outcome"} == row["last_stats"]
    item = _access_health(sid)
    assert item["last_attempt_recorded"] is True
    assert item["status"] == "failed"

    # Legacy rows without round_recorded keep exact-match association behavior.
    legacy = _source("Legacy signal")
    lsid = legacy["id"]
    legacy_stats = {"partial_error": 1, "stop_reason": "detail_partial",
                    "reasons": {"timeout": 1}}
    with db.session() as conn:
        conn.execute(
            "UPDATE sources SET last_run=?,last_error=?,last_stats=? WHERE id=?",
            (now, "legacy failure", json.dumps(legacy_stats), lsid),
        )
        conn.execute(
            "INSERT INTO source_rounds(source_id,at,ok,stats) VALUES(?,?,?,?)",
            (lsid, now, 0, json.dumps({**legacy_stats, "outcome": "failed"})),
        )
    assert _access_health(lsid)["last_attempt_recorded"] is True
    # Mismatched legacy round is not treated as current attempt.
    with db.session() as conn:
        conn.execute(
            "UPDATE sources SET last_stats=? WHERE id=?",
            (json.dumps({**legacy_stats, "reasons": {"network_error": 1}}), lsid),
        )
    assert _access_health(lsid)["last_attempt_recorded"] is False
    never = _source("Never run")
    assert _access_health(never["id"])["last_attempt_recorded"] is None
