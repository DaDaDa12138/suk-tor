"""Synthetic collection-review regressions for JavBus.

Covers real Feed persistence paths for per-work failure backoff, limit=1
multi-lane fairness, full recheck-queue rotation, 200-row/256KiB overflow
classification, parsed-work preservation, head list metadata reuse, and the
on_demand search contract.  No network, production data, credentials, or
browser sessions.
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import time
from typing import Any

import httpx
import pytest

from app import (collect_reasons as cr, config, covers, db, fallback, feed, repo,
                 settings_store, sites, sites_javbus, source_health, sources,
                 translate_worker, workmeta)
from app.main import app

GIB = 1024 ** 3


def _hash(code: str) -> str:
    return hashlib.sha1(code.encode()).hexdigest()


def _call(method: str, path: str) -> httpx.Response:
    async def run() -> httpx.Response:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://suk.test") as client:
            response = await client.request(method, path)
            assert response.status_code == 200, response.text
            return response

    return asyncio.run(run())


@pytest.fixture
def local_db(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "DB_PATH", tmp_path / "collection-review.db")
    settings_store.invalidate()
    db.init_db()
    settings_store.set_many({"auth.enabled": False})
    settings_store.invalidate()
    monkeypatch.setattr(covers, "enqueue_many", lambda *a, **k: None)
    monkeypatch.setattr(translate_worker, "enqueue_source_hashes", lambda *a, **k: 0)
    yield
    settings_store.invalidate()


def _source_row(*, max_pages: int = 1, max_details: int = 1) -> int:
    with db.session() as conn:
        return int(conn.execute(
            "INSERT INTO sources(name,url,enabled,kind,params,created_at) VALUES(?,?,?,?,?,?)",
            (f"javbus-review-{time.time_ns()}", "https://api.example.invalid",
             1, "javbus", json.dumps({"origin": "https://api.example.invalid",
                                      "max_pages": max_pages, "max_details": max_details}),
             int(time.time())),
        ).lastrowid)


def _source_dict(sid: int, *, max_pages: int = 1, max_details: int = 1) -> dict[str, Any]:
    return {"id": sid, "name": "javbus-review", "kind": "javbus",
            "url": "https://api.example.invalid",
            "params": {"origin": "https://api.example.invalid",
                       "max_pages": max_pages, "max_details": max_details}}


def _movie(mid: str, *, title: str | None = None, date: str = "2026-12-20",
           tags: list[str] | None = None) -> dict[str, Any]:
    return {"id": mid, "title": title or f"{mid} list title", "date": date,
            "tags": list(tags or [])}


def _detail(mid: str, *, title: str | None = None) -> dict[str, Any]:
    return {"id": mid, "title": title or f"{mid} detail title",
            "date": "2026-12-20", "gid": "g", "uc": "u", "genres": []}


def _magnet(code: str) -> dict[str, Any]:
    h = _hash(code)
    return {"id": "m-" + code, "link": "magnet:?xt=urn:btih:" + h,
            "size": "5GB", "shareDate": "2026-12-27 12:00:00"}


def _pager(page: int = 1, has_next: bool = False) -> dict[str, Any]:
    return {"currentPage": page, "hasNextPage": has_next,
            "nextPage": page + 1 if has_next else None, "pages": [1]}


def _cursor(source: dict[str, Any], *, limit: int, wraps: int = 0,
            page: int = 1, offset: int = 0, anchor: str = "", last_id: str = "",
            recheck: list[str] | None = None, lane: int = 0) -> dict[str, Any]:
    origin = "https://api.example.invalid"
    key = sites_javbus._cursor_key(source, origin)
    fp = sites_javbus._cursor_fp(source, origin, source["params"]["max_pages"],
                                 source["params"]["max_details"], limit)
    raw: dict[str, Any] = {"fp": fp, "page": page, "offset": offset, "wraps": wraps,
                           "anchor": anchor, "last_id": last_id}
    if recheck is not None:
        raw["recheck"] = list(recheck)
    if lane:
        raw["lane"] = lane
    settings_store.set_many({key: raw})
    return raw


def test_feed_head_failure_backoff_commits_progress_and_second_work_succeeds(
    local_db, monkeypatch
) -> None:
    sid = _source_row(max_pages=1, max_details=1)
    source = sources.get_source(sid)
    head_code, next_code = "HEAD-001", "NEXT-002"
    head_h, next_h = _hash(head_code), _hash(next_code)
    fail_head = {"value": True}
    list_movies = [_movie(head_code, tags=["HeadTag"]), _movie(next_code)]

    async def fake_json(url: str, **kwargs: Any):
        if url.endswith("/api/movies?page=1&magnet=all"):
            return {"movies": list_movies, "pagination": _pager()}
        if "/api/movies/" in url:
            return _detail(url.rsplit("/", 1)[-1])
        if "/api/magnets/" in url:
            mid = url.split("/api/magnets/")[1].split("?")[0]
            if mid == head_code and fail_head["value"]:
                raise cr.CollectorStop("timeout", stage="magnet", message="synthetic timeout")
            return [_magnet(mid)]
        raise AssertionError(url)

    monkeypatch.setattr(sites_javbus, "_get_json", fake_json)
    monkeypatch.setattr(sites_javbus.external_api, "_token", lambda: "synthetic-token")

    out1 = asyncio.run(feed.refresh_source(source))
    assert out1["ok"] is False and out1["items"] == 0
    assert "本次未得到可用磁力" in out1["error"]
    assert out1["stats"]["javbus_magnets_failed"] == 1
    assert out1["stats"]["javbus_timeouts"] == 1
    assert out1["stats"]["javbus_work_backoff"] == 1
    assert out1["stats"]["javbus_magnets_too_many"] == 0
    assert out1["stats"]["javbus_response_too_large"] == 0
    with db.session() as conn:
        assert conn.execute(
            "SELECT COUNT(*) FROM source_works WHERE source_id=? AND work_id=?",
            (sid, head_code),
        ).fetchone()[0] == 1
        assert conn.execute(
            "SELECT COUNT(*) FROM source_items WHERE source_id=? AND infohash=?",
            (sid, head_h),
        ).fetchone()[0] == 0
        latest = conn.execute(
            "SELECT ok, stats FROM source_rounds WHERE source_id=? ORDER BY id DESC LIMIT 1",
            (sid,),
        ).fetchone()
        stored = settings_store.get(sites_javbus._cursor_key(source, "https://api.example.invalid"))
    assert latest["ok"] == 0
    round_stats = json.loads(latest["stats"])
    assert round_stats["outcome"] == "failed"
    assert round_stats["javbus_timeouts"] == 1
    assert stored["page"] == 1 and stored["offset"] == 1
    assert stored["anchor"] == next_code and stored["last_id"] == head_code
    assert stored["backoff"][head_code]["count"] == 1
    assert stored["backoff"][head_code]["until"] == 2
    assert head_code in (stored.get("recheck") or [])
    source_health.clear_cache()
    health = _call("GET", "/api/sources/health").json()
    health_item = next(r for r in health["items"] if r["id"] == sid)
    assert health_item["coverage"]["external"]["timeouts"] == 1
    assert health_item["coverage"]["external"]["magnets_too_many"] == 0
    assert health_item["coverage"]["external"]["response_too_large"] == 0

    # Second work succeeds on the next rotated round while HEAD-001 waits.
    out2 = asyncio.run(feed.refresh_source(source))
    assert out2["ok"] is True and out2["items"] == 1 and out2["new"] == 1
    with db.session() as conn:
        assert conn.execute(
            "SELECT COUNT(*) FROM source_items WHERE source_id=? AND infohash=?",
            (sid, next_h),
        ).fetchone()[0] == 1

    # Persistent HEAD failure retries only after backoff, still commits progress.
    out3 = asyncio.run(feed.refresh_source(source))
    assert out3["ok"] is False and out3["items"] == 0
    assert out3["stats"]["javbus_timeouts"] == 1
    assert out3["stats"]["javbus_work_backoff"] == 1
    with db.session() as conn:
        stored3 = settings_store.get(
            sites_javbus._cursor_key(source, "https://api.example.invalid")
        )
    assert stored3["backoff"][head_code]["count"] == 2
    assert stored3["backoff"][head_code]["until"] == 6

    # Pending work is not lost: after clearing the failure it is retried and ingested.
    fail_head["value"] = False
    for _ in range(8):
        out = asyncio.run(feed.refresh_source(source))
        with db.session() as conn:
            got = conn.execute(
                "SELECT COUNT(*) FROM source_items WHERE source_id=? AND infohash=?",
                (sid, head_h),
            ).fetchone()[0]
        if got:
            break
    assert got == 1


def test_feed_limit_one_multi_channel_does_not_starve_history_head_or_recheck(
    local_db, monkeypatch
) -> None:
    sid = _source_row(max_pages=1, max_details=1)
    source = sources.get_source(sid)
    multi_code, old_code, new_head = "MULTI-001", "OLD-002", "NEW-003"
    multi_h = _hash(multi_code)
    old_h = _hash(old_code)
    new_h = _hash(new_head)
    list_movies = [_movie(multi_code)]
    seen_urls: list[str] = []

    with db.session() as conn:
        conn.execute(
            "INSERT INTO source_works(source_id, work_key, work_id, title, metadata_revision, "
            "observed_at, attempt_at) VALUES(?,?,?,?,?,?,?)",
            (sid, old_code, old_code, old_code, 1, 100, 100),
        )
    source_dict = source
    _cursor(source_dict, limit=1, wraps=1)

    async def fake_json(url: str, **kwargs: Any):
        seen_urls.append(url)
        if url.endswith("/api/movies?page=1&magnet=all"):
            return {"movies": list_movies, "pagination": _pager()}
        if "/api/movies/" in url:
            return _detail(url.rsplit("/", 1)[-1])
        if "/api/magnets/" in url:
            mid = url.split("/api/magnets/")[1].split("?")[0]
            if mid == multi_code:
                return [_magnet(multi_code + "-1"), _magnet(multi_code + "-2")]
            return [_magnet(mid)]
        raise AssertionError(url)

    monkeypatch.setattr(sites_javbus, "_get_json", fake_json)
    monkeypatch.setattr(sites_javbus.external_api, "_token", lambda: "synthetic-token")
    real_fetch = sites.fetch

    async def limited_fetch(kind: str, src: dict[str, Any], limit: int = 100, **kwargs: Any):
        if kind == "javbus":
            return await sites_javbus.fetch(src, limit=1, stats_out=kwargs.get("stats_out"))
        return await real_fetch(kind, src, limit=limit, **kwargs)

    monkeypatch.setattr(sites, "fetch", limited_fetch)

    # Round 1: history starts MULTI-001 and stops mid-magnet at limit=1.
    out1 = asyncio.run(feed.refresh_source(source))
    assert out1["ok"] is True and out1["items"] == 1
    # Head insertion before next round must be captured even while history has
    # an active continuation, because rotation is independent of continuation.
    list_movies.insert(0, _movie(new_head))
    out2 = asyncio.run(feed.refresh_source(source))
    assert out2["ok"] is True and out2["items"] == 1
    # Subsequent rounds rotate to recheck and back to history continuation.
    for _ in range(5):
        asyncio.run(feed.refresh_source(source))
    with db.session() as conn:
        hashes = {
            r["infohash"] for r in conn.execute(
                "SELECT infohash FROM source_items WHERE source_id=?", (sid,)
            )
        }
    assert _hash(multi_code + "-1") in hashes
    assert _hash(multi_code + "-2") in hashes
    assert old_h in hashes
    assert new_h in hashes
    assert any(f"/api/movies/{old_code}" in u for u in seen_urls)
    assert any(f"/api/movies/{new_head}" in u for u in seen_urls)


def test_full_recheck_queue_rotates_in_an_outside_known_work(local_db, monkeypatch) -> None:
    sid = 7901
    monkeypatch.setattr(sites_javbus, "RECHECK_LIMIT", 2)
    with db.session() as conn:
        for i, wid in enumerate(("A-001", "B-002", "C-003")):
            conn.execute(
                "INSERT INTO source_works(source_id, work_key, work_id, title, "
                "metadata_revision, observed_at, attempt_at) VALUES(?,?,?,?,?,?,?)",
                (sid, wid, wid, wid, 1, 100 + i, 100 + i),
            )
    source = _source_dict(sid, max_pages=1, max_details=10)
    _cursor(source, limit=10, wraps=1, recheck=["A-001", "B-002"])
    calls: list[str] = []

    async def fake_json(url: str, **kwargs: Any):
        calls.append(url)
        if url.endswith("/api/movies?page=1&magnet=all"):
            return {"movies": [], "pagination": _pager()}
        if "/api/movies/" in url:
            return _detail(url.rsplit("/", 1)[-1])
        if "/api/magnets/" in url:
            mid = url.split("/api/magnets/")[1].split("?")[0]
            return [_magnet(mid)]
        raise AssertionError(url)

    monkeypatch.setattr(sites_javbus, "_get_json", fake_json)
    monkeypatch.setattr(sites_javbus.external_api, "_token", lambda: "synthetic-token")

    stats1: dict[str, Any] = {}
    items1 = asyncio.run(sites_javbus.fetch(source, limit=10, stats_out=stats1))
    assert {"A-001", "B-002", "C-003"} <= {i["code"] for i in items1}
    cp1 = stats1["_javbus_cursor"]
    assert len(cp1["recheck"]) == 2
    assert stats1["javbus_recheck_rotations"] >= 1
    assert cp1.get("recheck_db_cursor")
    assert any("/api/movies/C-003" in u for u in calls)
    assert sites_javbus.commit_cursor(cp1) is True

    stats2: dict[str, Any] = {}
    items2 = asyncio.run(sites_javbus.fetch(source, limit=10, stats_out=stats2))
    assert "C-003" in {i["code"] for i in items2}
    assert any("/api/movies/C-003" in u for u in calls)


def test_feed_row_overflow_reports_distinct_stat_health_and_preserves_work(
    local_db, monkeypatch
) -> None:
    sid = _source_row(max_pages=1, max_details=1)
    source = sources.get_source(sid)
    code = "OVER-001"
    h = _hash(code)

    async def fake_json(url: str, **kwargs: Any):
        if "/api/movies/search" in url:
            return {"movies": [_movie(code, tags=["OverflowTag"])], "pagination": _pager()}
        if url.endswith("/api/movies?page=1&magnet=all"):
            return {"movies": [_movie(code, tags=["OverflowTag"])], "pagination": _pager()}
        if "/api/movies/" in url:
            return _detail(code)
        if "/api/magnets/" in url:
            return [_magnet(f"{code}-{i}") for i in range(sites_javbus.MAX_MAGNETS_RESPONSE + 1)]
        raise AssertionError(url)

    monkeypatch.setattr(sites_javbus, "_get_json", fake_json)
    monkeypatch.setattr(sites_javbus.external_api, "_token", lambda: "synthetic-token")

    out = asyncio.run(feed.refresh_source(source))
    assert out["ok"] is False and out["items"] == 0
    assert "磁力行数超限 1" in out["error"]
    assert out["stats"]["javbus_magnets_too_many"] == 1
    assert out["stats"]["javbus_magnets_failed"] == 1
    assert out["stats"]["javbus_response_too_large"] == 0
    assert out["stats"]["javbus_timeouts"] == 0
    with db.session() as conn:
        assert conn.execute(
            "SELECT COUNT(*) FROM source_works WHERE source_id=? AND work_id=?",
            (sid, code),
        ).fetchone()[0] == 1
        latest = conn.execute(
            "SELECT ok, stats FROM source_rounds WHERE source_id=? ORDER BY id DESC LIMIT 1",
            (sid,),
        ).fetchone()
    assert latest["ok"] == 0
    assert json.loads(latest["stats"])["javbus_magnets_too_many"] == 1

    source_health.clear_cache()
    health = _call("GET", "/api/sources/health").json()
    item = next(r for r in health["items"] if r["id"] == sid)
    assert item["coverage"]["external"]["magnets_too_many"] == 1
    assert item["coverage"]["external"]["timeouts"] == 0
    assert item["coverage"]["external"]["response_too_large"] == 0
    assert item["last_stats"]["javbus_magnets_too_many"] == 1

    # On-demand path distinguishes the same row overflow and preserves the work.
    stats: dict[str, Any] = {}
    res = asyncio.run(sites_javbus.fetch_work(
        _source_dict(sid), code, stats_out=stats
    ))
    assert res["ok"] is False and res["reason"] == "response_too_many"
    assert res["work"] is not None and res["work"]["work_id"] == code
    assert stats["javbus_magnets_too_many"] == 1
    assert stats.get("javbus_timeouts", 0) == 0

    fb = asyncio.run(fallback.javbus_fallback(sid, code))
    assert fb["fallback_result"] == "response_too_many"
    assert fb["fallback_metadata_only"] == 1
    assert h  # synthetic hash retained for clarity; no secret output


def test_feed_and_on_demand_byte_overflow_distinct_and_preserve_work(
    local_db, monkeypatch
) -> None:
    sid = _source_row(max_pages=1, max_details=1)
    source = sources.get_source(sid)
    code = "BIG-001"
    list_body = json.dumps({
        "movies": [_movie(code, tags=["BigTag"])], "pagination": _pager(),
    }).encode()
    detail_body = json.dumps(_detail(code)).encode()

    async def fake_safefetch(url: str, **kwargs: Any):
        if "/api/movies?" in url:
            return list_body, "application/json", url
        if "/api/movies/search" in url:
            return list_body, "application/json", url
        if "/api/movies/" in url:
            return detail_body, "application/json", url
        if "/api/magnets/" in url:
            from app import safefetch
            raise safefetch.SafeFetchError("too_large", "response too large")
        raise AssertionError(url)

    monkeypatch.setattr(sites_javbus.safefetch, "fetch", fake_safefetch)
    monkeypatch.setattr(sites_javbus.external_api, "_token", lambda: "synthetic-token")

    out = asyncio.run(feed.refresh_source(source))
    assert out["ok"] is False and out["items"] == 0
    assert "响应字节超限 1" in out["error"]
    assert out["stats"]["javbus_response_too_large"] == 1
    assert out["stats"]["javbus_magnets_too_many"] == 0
    assert out["stats"]["javbus_timeouts"] == 0
    with db.session() as conn:
        assert conn.execute(
            "SELECT COUNT(*) FROM source_works WHERE source_id=? AND work_id=?",
            (sid, code),
        ).fetchone()[0] == 1
    source_health.clear_cache()
    health = _call("GET", "/api/sources/health").json()
    item = next(r for r in health["items"] if r["id"] == sid)
    assert item["coverage"]["external"]["response_too_large"] == 1
    assert item["coverage"]["external"]["magnets_too_many"] == 0
    assert item["coverage"]["external"]["timeouts"] == 0

    stats: dict[str, Any] = {}
    res = asyncio.run(sites_javbus.fetch_work(
        _source_dict(sid), code, stats_out=stats
    ))
    assert res["ok"] is False and res["reason"] == "response_too_large"
    assert res["work"] is not None and res["work"]["work_id"] == code
    assert stats["javbus_response_too_large"] == 1
    assert stats.get("javbus_timeouts", 0) == 0
    fb = asyncio.run(fallback.javbus_fallback(sid, code))
    assert fb["fallback_result"] == "response_too_large"
    assert fb["fallback_metadata_only"] == 1


def test_head_lane_reuses_list_title_date_tags_and_search_contract_on_demand(
    local_db, monkeypatch
) -> None:
    sid = 7902
    source = _source_dict(sid, max_pages=1, max_details=10)
    _cursor(source, limit=1, page=1, offset=1, anchor="B-002", last_id="A-001", lane=1)
    list_movies = [
        _movie("X-HEAD", title="Head list title", date="2026-02-03",
               tags=["ListTagA", "ListTagB"]),
        _movie("A-001"),
        _movie("B-002"),
    ]
    details: list[str] = []

    async def fake_json(url: str, **kwargs: Any):
        if url.endswith("/api/movies?page=1&magnet=all"):
            return {"movies": list_movies, "pagination": _pager()}
        if "/api/movies/" in url:
            mid = url.rsplit("/", 1)[-1]
            details.append(mid)
            if mid == "X-HEAD":
                return {"id": mid, "title": "Head detail title", "date": "2026-02-04",
                        "gid": "g", "uc": "u", "genres": []}
            return _detail(mid)
        if "/api/magnets/" in url:
            mid = url.split("/api/magnets/")[1].split("?")[0]
            return [_magnet(mid)]
        raise AssertionError(url)

    monkeypatch.setattr(sites_javbus, "_get_json", fake_json)
    monkeypatch.setattr(sites_javbus.external_api, "_token", lambda: "synthetic-token")
    stats: dict[str, Any] = {}
    items = asyncio.run(sites_javbus.fetch(source, limit=1, stats_out=stats))
    assert [i["code"] for i in items] == ["X-HEAD"]
    work = next(w for w in stats["_javbus_works"] if w["work_id"] == "X-HEAD")
    assert work["fields"]["list_tags"]["status"] == "valid"
    assert work["tags"] == ["ListTagA", "ListTagB"]
    assert items[0]["title"] == "Head list title"
    assert "X-HEAD" in details

    # Machine contract matches actual on-demand fallback status.
    caps = {c["route"]: c for c in workmeta.CAPABILITIES}
    assert caps["GET /api/movies/search"]["status"] == "on_demand"
    from pathlib import Path
    inventory = json.loads(
        (Path(sites_javbus.__file__).parent / "javbus_field_inventory.json").read_text()
    )
    route = next(r for r in inventory["routes"] if r["route"] == "GET /api/movies/search")
    assert route["status"] == "on_demand"


def test_on_demand_timeout_is_distinct_from_overflow_and_preserves_work(
    local_db, monkeypatch
) -> None:
    sid = _source_row(max_pages=1, max_details=1)
    code = "SLOW-001"
    source = _source_dict(sid)

    async def fake_json(url: str, **kwargs: Any):
        if "/api/movies/search" in url:
            return {"movies": [_movie(code)], "pagination": _pager()}
        if "/api/movies/" in url:
            return _detail(code)
        if "/api/magnets/" in url:
            raise cr.CollectorStop("timeout", stage="magnet", message="synthetic timeout")
        raise AssertionError(url)

    monkeypatch.setattr(sites_javbus, "_get_json", fake_json)
    monkeypatch.setattr(sites_javbus.external_api, "_token", lambda: "synthetic-token")
    stats: dict[str, Any] = {}
    res = asyncio.run(sites_javbus.fetch_work(source, code, stats_out=stats))
    assert res["ok"] is False and res["reason"] == "timeout"
    assert res["work"] is not None and res["work"]["work_id"] == code
    assert stats["javbus_timeouts"] == 1
    assert stats.get("javbus_magnets_too_many", 0) == 0
    assert stats.get("javbus_response_too_large", 0) == 0
    fb = asyncio.run(fallback.javbus_fallback(sid, code))
    assert fb["fallback_result"] == "timeout"
    assert fb["fallback_metadata_only"] == 1
