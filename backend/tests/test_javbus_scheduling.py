"""Synthetic JavBus scheduling: head short scan, fair persistent recheck."""
from __future__ import annotations

import asyncio
from typing import Any

import pytest

from app import db, settings_store, sites_javbus

HASH = {"NEW-001": "1" * 40, "OLD-001": "2" * 40, "OLD-002": "3" * 40}


@pytest.fixture(autouse=True)
def _clean():
    with db.session() as conn:
        conn.execute("DELETE FROM settings WHERE key LIKE 'javbus.cursor.%'")
        conn.execute("DELETE FROM source_works WHERE source_id IN (7801, 7802)")
    yield
    with db.session() as conn:
        conn.execute("DELETE FROM settings WHERE key LIKE 'javbus.cursor.%'")
        conn.execute("DELETE FROM source_works WHERE source_id IN (7801, 7802)")


def _source(sid: int, *, max_pages: int = 1, max_details: int = 10) -> dict[str, Any]:
    return {"id": sid, "name": "javbus-sched-synthetic", "kind": "javbus",
            "url": "https://api.example.invalid",
            "params": {"origin": "https://api.example.invalid",
                       "max_pages": max_pages, "max_details": max_details}}


def _movie(mid: str) -> dict[str, Any]:
    return {"id": mid, "title": mid, "date": "2026-12-20", "tags": []}


def _detail(mid: str) -> dict[str, Any]:
    return {"id": mid, "title": mid, "date": "2026-12-20",
            "gid": "g", "uc": "u", "genres": []}


def _magnets(mid: str) -> list[dict[str, Any]]:
    return [{"id": "m-" + mid, "link": "magnet:?xt=urn:btih:" + HASH[mid],
             "size": "5GB", "shareDate": "2026-12-27 12:00:00"}]


def _api(monkeypatch, *, list_movies: list[dict[str, Any]],
         known: set[str]) -> list[str]:
    seen: list[str] = []

    async def fake_json(url: str, **kwargs: Any):
        seen.append(url)
        if url.endswith("/api/movies?page=1&magnet=all"):
            return {"movies": list_movies,
                    "pagination": {"currentPage": 1, "hasNextPage": False,
                                   "nextPage": None, "pages": [1]}}
        if "/api/movies/" in url:
            mid = url.rsplit("/", 1)[-1]
            if mid not in known:
                raise AssertionError(mid)
            return _detail(mid)
        if "/api/magnets/" in url:
            mid = url.split("/api/magnets/")[1].split("?")[0]
            if mid not in known:
                raise AssertionError(mid)
            return _magnets(mid)
        raise AssertionError(url)

    monkeypatch.setattr(sites_javbus, "_get_json", fake_json)
    monkeypatch.setattr(sites_javbus.external_api, "_token", lambda: "synthetic-token")
    return seen


def _seed_old(sid: int, work_ids: list[str]) -> None:
    with db.session() as conn:
        for i, wid in enumerate(work_ids):
            conn.execute(
                "INSERT INTO source_works(source_id, work_key, work_id, title, "
                "metadata_revision, observed_at, attempt_at) VALUES(?,?,?,?,?,?,?)",
                (sid, wid, wid, wid, 1, 100 + i, 100 + i),
            )


def _cursor_with_wrap(source: dict[str, Any], *, limit: int) -> None:
    origin = "https://api.example.invalid"
    key = sites_javbus._cursor_key(source, origin)
    fp = sites_javbus._cursor_fp(source, origin, source["params"]["max_pages"],
                                 source["params"]["max_details"], limit)
    settings_store.set_many({key: {"fp": fp, "page": 1, "offset": 0,
                                   "wraps": 1, "updated_at": 1}})


def test_javbus_recheck_known_old_work_outside_list(monkeypatch) -> None:
    sid = 7801
    _seed_old(sid, ["OLD-001"])
    source = _source(sid, max_pages=1, max_details=10)
    _cursor_with_wrap(source, limit=10)
    seen = _api(monkeypatch, list_movies=[_movie("NEW-001")],
                known={"NEW-001", "OLD-001"})

    stats: dict[str, Any] = {}
    items = asyncio.run(sites_javbus.fetch(source, limit=10, stats_out=stats))
    codes = {item["code"] for item in items}
    assert {"NEW-001", "OLD-001"} <= codes
    assert any("/api/movies/OLD-001" in u for u in seen)
    assert any("/api/magnets/OLD-001?" in u for u in seen)
    assert "OLD-001" in (stats["_javbus_cursor"].get("recheck") or [])


def test_javbus_low_budget_rotates_head_history_and_old_recheck(monkeypatch) -> None:
    sid = 7802
    _seed_old(sid, ["OLD-001", "OLD-002"])
    source = _source(sid, max_pages=1, max_details=1)
    _cursor_with_wrap(source, limit=1)
    _api(monkeypatch, list_movies=[_movie("NEW-001")],
         known={"NEW-001", "OLD-001", "OLD-002"})

    seen_codes: set[str] = set()
    for _ in range(12):
        stats: dict[str, Any] = {}
        items = asyncio.run(sites_javbus.fetch(source, limit=1, stats_out=stats))
        assert len(items) <= 1
        assert stats["javbus_pages_read"] <= 1
        assert stats["javbus_details_attempted"] <= 1
        seen_codes.update(item["code"] for item in items)
        cp = stats["_javbus_cursor"]
        assert sites_javbus.commit_cursor(cp) is True

    assert {"NEW-001", "OLD-001", "OLD-002"} <= seen_codes
