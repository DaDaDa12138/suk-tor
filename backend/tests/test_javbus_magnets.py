"""Synthetic JavBus magnet traversal regressions.

No network, credentials, production data, or real upstream content.
"""
from __future__ import annotations

import asyncio
import json
import time
from typing import Any

import pytest

from app import collect_reasons as cr
from app import settings_store, sites_javbus

HASH_A = "a" * 40
HASH_B = "b" * 40
HASH_C = "c" * 40
HASH_D = "d" * 40
HASH_E = "e" * 40
HASH_F = "f" * 40


@pytest.fixture(autouse=True)
def _clean_cursor():
    with settings_store.db.session() as conn:
        conn.execute("DELETE FROM settings WHERE key LIKE 'javbus.cursor.%'")
    yield
    with settings_store.db.session() as conn:
        conn.execute("DELETE FROM settings WHERE key LIKE 'javbus.cursor.%'")


def _source(sid: int = 7701) -> dict[str, Any]:
    return {
        "id": sid,
        "name": "javbus-magnet-synthetic",
        "kind": "javbus",
        "url": "https://api.example.invalid",
        "params": {"origin": "https://api.example.invalid",
                   "max_pages": 1, "max_details": 1},
    }


def _movie(mid: str, title: str = "Synthetic") -> dict[str, Any]:
    return {"id": mid, "title": title, "date": "2026-12-20", "tags": []}


def _detail(mid: str) -> dict[str, Any]:
    return {"id": mid, "title": "Synthetic", "date": "2026-12-20",
            "gid": "g", "uc": "u", "genres": []}


def _magnet(infohash: str, share_date: str | None, size: str = "5GB") -> dict[str, Any]:
    out: dict[str, Any] = {
        "id": "m-" + infohash[:6],
        "link": "magnet:?xt=urn:btih:" + infohash,
        "size": size,
    }
    if share_date is not None:
        out["shareDate"] = share_date
    return out


def test_javbus_requests_explicit_date_sort_and_uses_twenty_first_new_small(monkeypatch) -> None:
    sid = 7702
    source = _source(sid)
    source["params"]["max_pages"] = 1
    source["params"]["max_details"] = 1
    movie = _movie("WORK-001")
    magnets = [
        _magnet(f"{i:040x}", f"2026-12-{i + 1:02d} 12:00:00", "8GB")
        for i in range(1, 21)
    ]
    newest = _magnet(HASH_F, "2026-12-27 12:00:00", "1GB")
    magnets.append(newest)
    seen_urls: list[str] = []

    async def fake_json(url: str, **kwargs: Any):
        seen_urls.append(url)
        if url.endswith("/api/movies?page=1&magnet=all"):
            return {"movies": [movie],
                    "pagination": {"currentPage": 1, "hasNextPage": False,
                                   "nextPage": None, "pages": [1]}}
        if url.endswith("/api/movies/WORK-001"):
            return _detail("WORK-001")
        if "/api/magnets/WORK-001?" in url:
            return magnets
        raise AssertionError(url)

    monkeypatch.setattr(sites_javbus, "_get_json", fake_json)
    monkeypatch.setattr(sites_javbus.external_api, "_token", lambda: "synthetic-token")
    stats: dict[str, Any] = {}
    items = asyncio.run(sites_javbus.fetch(source, limit=1, stats_out=stats))

    assert len(items) == 1
    assert items[0]["infohash"] == HASH_F
    assert items[0]["size_bytes"] == 1024 ** 3
    magnet_url = next(u for u in seen_urls if "/api/magnets/" in u)
    assert "sortBy=date" in magnet_url and "sortOrder=desc" in magnet_url
    assert stats["javbus_magnets"] == 21
    assert stats["javbus_items"] == 1
    cp = stats["_javbus_cursor"]
    assert cp["page"] == 1 and cp["offset"] == 0
    assert cp["magnet"]["work_id"] == "WORK-001"
    assert cp["magnet"]["anchor"] == f"{20:040x}"
    assert cp["magnet"]["last_hash"] == HASH_F


def test_javbus_fetch_work_validates_all_magnets_and_keeps_sorted_unknown(monkeypatch) -> None:
    sid = 7703
    source = _source(sid)
    movie = _movie("WORK-001")
    magnets = [
        _magnet(HASH_A, "2026-12-20 12:00:00", "8GB"),
        _magnet(HASH_B, "2026-12-26 12:00:00", "2GB"),
        _magnet(HASH_A, "2026-12-27 12:00:00", "8GB"),  # duplicate, newer wins
        {"link": "not-a-magnet", "size": "1GB", "shareDate": "2026-12-28 00:00:00"},
        _magnet(HASH_C, None, "3GB"),  # unknown shareDate is kept
        _magnet(HASH_D, "2026-12-25 12:00:00", "1GB"),
        "bad-row",
    ]
    seen_urls: list[str] = []

    async def fake_json(url: str, **kwargs: Any):
        seen_urls.append(url)
        if "/api/movies/search" in url:
            return {"movies": [movie],
                    "pagination": {"currentPage": 1, "hasNextPage": False}}
        if url.endswith("/api/movies/WORK-001"):
            return _detail("WORK-001")
        if "/api/magnets/WORK-001?" in url:
            return magnets
        raise AssertionError(url)

    monkeypatch.setattr(sites_javbus, "_get_json", fake_json)
    monkeypatch.setattr(sites_javbus.external_api, "_token", lambda: "synthetic-token")
    stats: dict[str, Any] = {}
    res = asyncio.run(sites_javbus.fetch_work(source, "WORK-001", stats_out=stats))

    assert res["ok"] is True
    assert [i["infohash"] for i in res["items"]] == [HASH_A, HASH_B, HASH_D, HASH_C]
    assert res["items"][0]["time_raw"] == "2026-12-27 12:00:00"
    assert res["items"][-1]["time_kind"] == "unknown"
    assert stats["javbus_magnets"] == 7
    assert stats["javbus_magnets_rejected"] == 2
    assert stats["javbus_magnets_duplicate"] == 1
    magnet_url = next(u for u in seen_urls if "/api/magnets/" in u)
    assert "sortBy=date" in magnet_url and "sortOrder=desc" in magnet_url


def test_javbus_limit_one_traverses_magnets_then_next_work(monkeypatch) -> None:
    sid = 7704
    source = _source(sid)
    source["params"]["max_pages"] = 1
    source["params"]["max_details"] = 10
    movies = [_movie("WORK-A"), _movie("WORK-B")]
    magnets_by_work = {
        "WORK-A": [
            _magnet(HASH_A, "2026-12-27 12:00:00"),
            _magnet(HASH_B, "2026-12-26 12:00:00"),
            _magnet(HASH_C, "2026-12-25 12:00:00"),
        ],
        "WORK-B": [
            _magnet(HASH_D, "2026-12-24 12:00:00"),
            _magnet(HASH_E, "2026-12-23 12:00:00"),
        ],
    }

    async def fake_json(url: str, **kwargs: Any):
        if url.endswith("/api/movies?page=1&magnet=all"):
            return {"movies": movies,
                    "pagination": {"currentPage": 1, "hasNextPage": False,
                                   "nextPage": None, "pages": [1]}}
        if "/api/movies/" in url:
            mid = url.rsplit("/", 1)[-1]
            return _detail(mid)
        if "/api/magnets/" in url:
            mid = url.split("/api/magnets/")[1].split("?")[0]
            return magnets_by_work[mid]
        raise AssertionError(url)

    monkeypatch.setattr(sites_javbus, "_get_json", fake_json)
    monkeypatch.setattr(sites_javbus.external_api, "_token", lambda: "synthetic-token")
    rounds: list[list[str]] = []
    checkpoints: list[dict[str, Any]] = []
    for _ in range(6):
        stats: dict[str, Any] = {}
        items = asyncio.run(sites_javbus.fetch(source, limit=1, stats_out=stats))
        rounds.append([i["infohash"] for i in items])
        cp = stats["_javbus_cursor"]
        checkpoints.append(cp)
        assert sites_javbus.commit_cursor(cp) is True

    assert rounds == [
        [HASH_A], [HASH_B], [HASH_C], [HASH_D], [HASH_E], [],
    ]
    assert checkpoints[0]["magnet"]["work_id"] == "WORK-A"
    assert checkpoints[0]["magnet"]["anchor"] == HASH_B
    assert checkpoints[2].get("magnet") is None
    assert checkpoints[2]["anchor"] == "WORK-B"
    assert checkpoints[3]["magnet"]["work_id"] == "WORK-B"
    assert checkpoints[4].get("magnet") is None
    assert checkpoints[5]["wraps"] == 1 and checkpoints[5]["page"] == 1


def test_javbus_magnet_resume_head_insertion_keeps_old_items(monkeypatch) -> None:
    sid = 7705
    source = _source(sid)
    source["params"]["max_pages"] = 1
    source["params"]["max_details"] = 10
    movie = _movie("WORK-A")
    current = [
        _magnet(HASH_A, "2026-12-27 12:00:00"),
        _magnet(HASH_B, "2026-12-26 12:00:00"),
        _magnet(HASH_C, "2026-12-25 12:00:00"),
    ]

    async def fake_json(url: str, **kwargs: Any):
        if url.endswith("/api/movies?page=1&magnet=all"):
            return {"movies": [movie],
                    "pagination": {"currentPage": 1, "hasNextPage": False,
                                   "nextPage": None, "pages": [1]}}
        if url.endswith("/api/movies/WORK-A"):
            return _detail("WORK-A")
        if "/api/magnets/WORK-A?" in url:
            return list(current)
        raise AssertionError(url)

    monkeypatch.setattr(sites_javbus, "_get_json", fake_json)
    monkeypatch.setattr(sites_javbus.external_api, "_token", lambda: "synthetic-token")

    def one_round() -> tuple[list[str], dict[str, Any]]:
        stats: dict[str, Any] = {}
        items = asyncio.run(sites_javbus.fetch(source, limit=1, stats_out=stats))
        cp = stats["_javbus_cursor"]
        sites_javbus.commit_cursor(cp)
        return [i["infohash"] for i in items], cp

    first, cp = one_round()
    assert first == [HASH_A]
    assert cp["magnet"]["anchor"] == HASH_B

    # A new head magnet arrives while resuming.  The unpersisted prefix X is
    # checked first, then old remaining B/C continue without starvation.
    current.insert(0, _magnet(HASH_F, "2026-12-28 12:00:00"))
    second, cp = one_round()
    assert second == [HASH_F]
    assert cp["magnet"]["anchor"] == HASH_B
    assert cp["magnet"]["last_prefix"] is True
    third, cp = one_round()
    assert third == [HASH_B]
    assert cp["magnet"]["anchor"] == HASH_C
    fourth, cp = one_round()
    assert fourth == [HASH_C]
    assert cp.get("magnet") is None
    fifth, cp = one_round()
    assert fifth == [] and cp["wraps"] == 1


def test_javbus_magnet_failure_keeps_old_checkpoint(monkeypatch) -> None:
    sid = 7706
    source = _source(sid)
    source["params"]["max_pages"] = 1
    source["params"]["max_details"] = 10
    movie = _movie("WORK-A")
    fail = {"value": False}

    async def fake_json(url: str, **kwargs: Any):
        if url.endswith("/api/movies?page=1&magnet=all"):
            return {"movies": [movie],
                    "pagination": {"currentPage": 1, "hasNextPage": False,
                                   "nextPage": None, "pages": [1]}}
        if url.endswith("/api/movies/WORK-A"):
            return _detail("WORK-A")
        if "/api/magnets/WORK-A?" in url:
            if fail["value"]:
                raise cr.CollectorStop("timeout", stage="magnet", message="synthetic timeout")
            return [
                _magnet(HASH_A, "2026-12-27 12:00:00"),
                _magnet(HASH_B, "2026-12-26 12:00:00"),
            ]
        raise AssertionError(url)

    monkeypatch.setattr(sites_javbus, "_get_json", fake_json)
    monkeypatch.setattr(sites_javbus.external_api, "_token", lambda: "synthetic-token")
    stats1: dict[str, Any] = {}
    first = asyncio.run(sites_javbus.fetch(source, limit=1, stats_out=stats1))
    assert [i["infohash"] for i in first] == [HASH_A]
    old = stats1["_javbus_cursor"]
    assert sites_javbus.commit_cursor(old) is True

    fail["value"] = True
    stats2: dict[str, Any] = {}
    second = asyncio.run(sites_javbus.fetch(source, limit=1, stats_out=stats2))
    assert second == []
    assert stats2["javbus_magnets_failed"] == 1
    resumed = stats2["_javbus_cursor"]
    assert resumed["page"] == old["page"]
    assert resumed["offset"] == old["offset"]
    # Failure now advances safe scheduling progress and keeps the partial
    # magnet checkpoint in per-work backoff/recheck instead of blocking forever.
    assert resumed.get("magnet") is None
    assert resumed["backoff"]["WORK-A"]["magnet"] == old["magnet"]
    assert "WORK-A" in (resumed.get("recheck") or [])


def test_javbus_magnet_response_over_bound_and_list_default_normal(monkeypatch) -> None:
    sid = 7707
    source = _source(sid)
    source["params"]["max_pages"] = 99
    source["params"]["max_details"] = 999
    movie = _movie("WORK-001")
    seen_urls: list[str] = []

    async def fake_json(url: str, **kwargs: Any):
        seen_urls.append(url)
        if "/api/movies?page=1&magnet=all" in url:
            return {"movies": [movie],
                    "pagination": {"currentPage": 1, "hasNextPage": False,
                                   "nextPage": None, "pages": [1]}}
        if url.endswith("/api/movies/WORK-001"):
            return _detail("WORK-001")
        if "/api/magnets/WORK-001?" in url:
            return [_magnet(f"{i:040x}", "2026-12-27 12:00:00")
                    for i in range(sites_javbus.MAX_MAGNETS_RESPONSE + 1)]
        raise AssertionError(url)

    monkeypatch.setattr(sites_javbus, "_get_json", fake_json)
    monkeypatch.setattr(sites_javbus.external_api, "_token", lambda: "synthetic-token")
    stats: dict[str, Any] = {}
    items = asyncio.run(sites_javbus.fetch(source, limit=1, stats_out=stats))

    assert items == []
    assert stats["javbus_magnets_failed"] == 1
    list_url = next(u for u in seen_urls if "/api/movies?" in u)
    assert list_url == "https://api.example.invalid/api/movies?page=1&magnet=all"
    assert "type=" not in list_url
    # The source config is clamped to the existing hard page/detail caps.
    assert sites_javbus._int_param(source["params"], "max_pages", 1, 1, sites_javbus.MAX_PAGES) == 3
    assert sites_javbus._int_param(source["params"], "max_details", 12, 1,
                                   sites_javbus.MAX_DETAILS) == 30


def test_javbus_adapter_size_limit_and_new_quota_counters(monkeypatch) -> None:
    from app import safefetch, sources

    async def too_large(*args: Any, **kwargs: Any):
        raise safefetch.SafeFetchError("too_large", "response too large")

    monkeypatch.setattr(sites_javbus.safefetch, "fetch", too_large)
    stats: dict[str, Any] = {}
    with pytest.raises(cr.CollectorStop) as excinfo:
        asyncio.run(sites_javbus._get_json(
            "https://api.example.invalid/api/movies?page=1&magnet=all",
            token="synthetic-token", stage="list", stats=stats,
        ))
    assert excinfo.value.reason == "response_too_large"
    assert excinfo.value.stage == "list"
    assert stats["javbus_response_too_large"] == 1
    assert json.loads(sources._safe_stats({
        "javbus_magnets_duplicate": 2,
        "javbus_magnet_realigned": 1,
        "javbus_magnet_anchor_miss": 3,
        "javbus_magnet_cursor_reset": 1,
        "javbus_magnets_too_many": 1,
        "javbus_response_too_large": 2,
        "javbus_timeouts": 3,
        "javbus_work_backoff": 1,
        "javbus_backoff_skips": 2,
        "javbus_recheck_rotations": 1,
    })) == {
        "javbus_magnets_duplicate": 2,
        "javbus_magnet_realigned": 1,
        "javbus_magnet_anchor_miss": 3,
        "javbus_magnet_cursor_reset": 1,
        "javbus_magnets_too_many": 1,
        "javbus_response_too_large": 2,
        "javbus_timeouts": 3,
        "javbus_work_backoff": 1,
        "javbus_backoff_skips": 2,
        "javbus_recheck_rotations": 1,
    }


def test_javbus_cursor_round_trips_magnet_head_recheck_and_seen() -> None:
    checkpoint = {
        "key": "javbus.cursor.v2.7799",
        "fp": {"v": 2},
        "page": 1, "offset": 2, "wraps": 1,
        "anchor": "WORK-002", "last_id": "WORK-001",
        "magnet": {"v": sites_javbus.MAGNET_ORDER_VERSION,
                   "order": sites_javbus.MAGNET_ORDER_NAME,
                   "work_id": "WORK-002", "anchor": HASH_B,
                   "last_hash": HASH_A, "offset": 1},
        "head": {"pending": ["WORK-003"], "active": None},
        "recheck": ["WORK-001", "WORK-002"],
        "recheck_magnet": {"v": sites_javbus.MAGNET_ORDER_VERSION,
                           "order": sites_javbus.MAGNET_ORDER_NAME,
                           "work_id": "WORK-001", "anchor": "", "last_hash": "",
                           "offset": 0},
        "lane": 2,
        "seen": ["WORK-001", "WORK-002"],
        "updated_at": 1,
    }
    assert sites_javbus.commit_cursor(checkpoint) is True
    stored = settings_store.get("javbus.cursor.v2.7799", None)
    assert stored["magnet"] == checkpoint["magnet"]
    assert stored["head"] == checkpoint["head"]
    assert stored["recheck"] == checkpoint["recheck"]
    assert stored["recheck_magnet"] == checkpoint["recheck_magnet"]
    assert stored["lane"] == 2
    assert stored["seen"] == checkpoint["seen"]
