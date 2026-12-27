"""Synthetic follow-up regressions for collection queue and on-demand deadline."""
from __future__ import annotations

import asyncio
import hashlib
import json
import time
from typing import Any

import pytest

from app import collect_reasons as cr
from app import config, db, fallback, settings_store, sites_javbus

GIB = 1024 ** 3


def _hash(code: str) -> str:
    return hashlib.sha1(code.encode()).hexdigest()


@pytest.fixture
def local_db(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "DB_PATH", tmp_path / "followup.db")
    settings_store.invalidate()
    db.init_db()
    settings_store.invalidate()
    yield
    settings_store.invalidate()


def _source_dict(sid: int, *, max_pages: int = 1, max_details: int = 10) -> dict[str, Any]:
    return {"id": sid, "name": "javbus-followup", "kind": "javbus",
            "url": "https://api.example.invalid",
            "params": {"origin": "https://api.example.invalid",
                       "max_pages": max_pages, "max_details": max_details}}


def _source_row(sid: int) -> None:
    with db.session() as conn:
        conn.execute(
            "INSERT INTO sources(id,name,url,enabled,kind,params,created_at) "
            "VALUES(?,?,?,?,?,?,?)",
            (sid, "javbus-followup", "https://api.example.invalid", 1, "javbus",
             json.dumps({"origin": "https://api.example.invalid",
                         "max_pages": 1, "max_details": 10}), int(time.time())),
        )


def _detail(mid: str) -> dict[str, Any]:
    return {"id": mid, "title": mid, "date": "2026-12-20", "gid": "g", "uc": "u"}


def _magnet(mid: str) -> dict[str, Any]:
    h = _hash(mid)
    return {"id": "m-" + mid, "link": "magnet:?xt=urn:btih:" + h,
            "size": "5GB", "shareDate": "2026-12-27 12:00:00"}


def _pager() -> dict[str, Any]:
    return {"currentPage": 1, "hasNextPage": False, "nextPage": None, "pages": [1]}


def test_full_recheck_queue_all_fail_backs_off_and_admits_outside_healthy(
    local_db, monkeypatch,
) -> None:
    sid = 7901
    monkeypatch.setattr(sites_javbus, "RECHECK_LIMIT", 2)
    with db.session() as conn:
        for i, wid in enumerate(("FAIL-A", "FAIL-B", "OK-C")):
            conn.execute(
                "INSERT INTO source_works(source_id, work_key, work_id, title, "
                "metadata_revision, observed_at, attempt_at) VALUES(?,?,?,?,?,?,?)",
                (sid, wid, wid, wid, 1, 100 + i, 100 + i),
            )
    source = _source_dict(sid, max_pages=1, max_details=10)
    origin = "https://api.example.invalid"
    key = sites_javbus._cursor_key(source, origin)
    fp = sites_javbus._cursor_fp(source, origin, 1, 10, 10)
    settings_store.set_many({key: {
        "fp": fp, "page": 1, "offset": 0, "wraps": 1,
        "recheck": ["FAIL-A", "FAIL-B"], "updated_at": 1,
    }})
    calls: list[str] = []

    async def fake_json(url: str, **kwargs: Any):
        calls.append(url)
        if url.endswith("/api/movies?page=1&magnet=all"):
            return {"movies": [], "pagination": _pager()}
        if "/api/movies/" in url:
            return _detail(url.rsplit("/", 1)[-1])
        if "/api/magnets/" in url:
            mid = url.split("/api/magnets/")[1].split("?")[0]
            if mid in ("FAIL-A", "FAIL-B"):
                raise cr.CollectorStop("timeout", stage="magnet", message="synthetic timeout")
            return [_magnet(mid)]
        raise AssertionError(url)

    monkeypatch.setattr(sites_javbus, "_get_json", fake_json)
    monkeypatch.setattr(sites_javbus.external_api, "_token", lambda: "synthetic-token")
    stats: dict[str, Any] = {}
    items = asyncio.run(sites_javbus.fetch(source, limit=10, stats_out=stats))
    assert [i["code"] for i in items] == ["OK-C"]
    assert any("/api/movies/OK-C" in u for u in calls)
    cp = stats["_javbus_cursor"]
    assert stats["javbus_recheck_rotations"] >= 1
    assert cp["backoff"]["FAIL-A"]["count"] == 1
    assert cp["backoff"]["FAIL-B"]["count"] == 1
    assert len(cp["recheck"]) == 2
    assert sites_javbus.commit_cursor(cp) is True


def test_on_demand_magnet_deadline_preserves_work_and_cancellation_propagates(
    local_db, monkeypatch,
) -> None:
    sid = 7902
    _source_row(sid)
    code = "SLOW-001"
    monkeypatch.setattr(fallback, "FALLBACK_BUDGET", 0.18)

    async def fake_json(url: str, **kwargs: Any):
        if "/api/movies/search" in url:
            await asyncio.sleep(0.03)
            return {"movies": [{"id": code, "title": code, "date": "2026-12-20",
                                "tags": ["Tag"]}], "pagination": _pager()}
        if "/api/movies/" in url:
            await asyncio.sleep(0.03)
            return _detail(code)
        if "/api/magnets/" in url:
            await asyncio.sleep(1.0)
            return [_magnet(code)]
        raise AssertionError(url)

    monkeypatch.setattr(sites_javbus, "_get_json", fake_json)
    monkeypatch.setattr(sites_javbus.external_api, "_token", lambda: "synthetic-token")
    started = time.monotonic()
    out = asyncio.run(fallback.javbus_fallback(sid, code))
    elapsed = time.monotonic() - started
    assert elapsed < 0.6
    assert out["fallback_result"] == "timeout"
    assert out["fallback_metadata_only"] == 1
    with db.session() as conn:
        assert conn.execute(
            "SELECT COUNT(*) FROM source_works WHERE source_id=? AND work_id=?",
            (sid, code),
        ).fetchone()[0] == 1
        assert conn.execute(
            "SELECT COUNT(*) FROM source_items WHERE source_id=? AND infohash=?",
            (sid, _hash(code)),
        ).fetchone()[0] == 0

    # Caller cancellation must propagate, not be swallowed as a fallback result.
    async def slow_fetch(src: dict[str, Any], code_key: str):
        await asyncio.sleep(10)
        return {"ok": False, "reason": "timeout", "items": [], "work": None}

    monkeypatch.setattr(sites_javbus, "fetch_work", slow_fetch)

    async def cancel_run() -> None:
        task = asyncio.create_task(fallback.javbus_fallback(sid, "CANCEL-001"))
        await asyncio.sleep(0.02)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    asyncio.run(cancel_run())


def test_on_demand_slow_magnet_cleanup_after_old_margin_keeps_work(
    local_db, monkeypatch,
) -> None:
    sid = 7903
    _source_row(sid)
    code = "CLEAN-001"
    monkeypatch.setattr(fallback, "FALLBACK_BUDGET", 0.15)

    async def fake_json(url: str, **kwargs: Any):
        if "/api/movies/search" in url:
            return {"movies": [{"id": code, "title": code, "date": "2026-12-20",
                                "tags": []}], "pagination": _pager()}
        if "/api/movies/" in url:
            return _detail(code)
        if "/api/magnets/" in url:
            try:
                await asyncio.sleep(5.0)
            except asyncio.CancelledError:
                # Deterministic slow cancellation cleanup (> old 100ms margin).
                await asyncio.sleep(0.25)
                raise
            return [_magnet(code)]
        raise AssertionError(url)

    monkeypatch.setattr(sites_javbus, "_get_json", fake_json)
    monkeypatch.setattr(sites_javbus.external_api, "_token", lambda: "synthetic-token")
    started = time.monotonic()
    out = asyncio.run(fallback.javbus_fallback(sid, code))
    elapsed = time.monotonic() - started
    assert elapsed >= 0.25
    assert elapsed < 1.0
    assert out["fallback_result"] == "timeout"
    assert out["fallback_metadata_only"] == 1
    with db.session() as conn:
        assert conn.execute(
            "SELECT COUNT(*) FROM source_works WHERE source_id=? AND work_id=?",
            (sid, code),
        ).fetchone()[0] == 1


@pytest.mark.parametrize("slow_stage", ["search", "detail"])
def test_on_demand_search_detail_deadline_has_no_work(
    local_db, monkeypatch, slow_stage: str,
) -> None:
    sid = 7904
    _source_row(sid)
    code = "EARLY-001"
    monkeypatch.setattr(fallback, "FALLBACK_BUDGET", 0.12)

    async def fake_json(url: str, **kwargs: Any):
        if "/api/movies/search" in url:
            if slow_stage == "search":
                await asyncio.sleep(1.0)
            return {"movies": [{"id": code, "title": code, "date": "2026-12-20",
                                "tags": []}], "pagination": _pager()}
        if "/api/movies/" in url:
            if slow_stage == "detail":
                await asyncio.sleep(1.0)
            return _detail(code)
        raise AssertionError(url)

    monkeypatch.setattr(sites_javbus, "_get_json", fake_json)
    monkeypatch.setattr(sites_javbus.external_api, "_token", lambda: "synthetic-token")
    out = asyncio.run(fallback.javbus_fallback(sid, code))
    assert out["fallback_result"] == "timeout"
    assert not out.get("fallback_metadata_only")
    with db.session() as conn:
        assert conn.execute(
            "SELECT COUNT(*) FROM source_works WHERE source_id=? AND work_id=?",
            (sid, code),
        ).fetchone()[0] == 0
