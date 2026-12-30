"""Nyaa backfill must obey the shared site gate before and during a round."""
from __future__ import annotations

import asyncio
import time
from typing import Any

import httpx
import pytest

from app import collect_reasons as cr, db, feed, settings_store

SOURCE_URL = "https://nyaa.example/?page=rss&c=2_2&f=2"


@pytest.fixture(autouse=True)
def _env():
    old_max = settings_store.get("feed.max_items")
    old_gate = settings_store.get(cr.GATE_SETTING, {})
    db.init_db()
    with db.session() as conn:
        for table in ("source_items", "torrents", "sources", "feed_state", "source_rounds"):
            conn.execute(f"DELETE FROM {table}")
    settings_store.set_many({"feed.max_items": 100, cr.GATE_SETTING: {}})
    yield
    settings_store.set_many({"feed.max_items": old_max, cr.GATE_SETTING: old_gate})


def _add_source() -> int:
    with db.session() as conn:
        return int(conn.execute(
            "INSERT INTO sources(name,url,enabled,kind,params,created_at) VALUES(?,?,?,?,?,?)",
            ("nyaa-gate", SOURCE_URL, 1, "nyaa", "{}", int(time.time())),
        ).lastrowid)


def test_direct_backfill_respects_existing_gate_without_any_request(monkeypatch) -> None:
    _add_source()
    cr.set_gate("nyaa", "rate_limited", retry_after=60, stage="list")

    async def boom(*args, **kwargs):
        raise AssertionError("gated backfill must not issue requests")

    monkeypatch.setattr(feed.net, "get", boom)
    out = asyncio.run(feed.backfill({"id": 1, "name": "nyaa", "url": SOURCE_URL}))
    assert out["ok"] is False and out["skipped"] == "site_gate"
    assert out["pages"] == 0 and out["new"] == 0
    assert out["gate_reason"] == "rate_limited"


def test_refresh_all_skips_backfill_after_new_round_gate(monkeypatch) -> None:
    _add_source()
    backfill_calls: list[Any] = []

    async def fail_429(url, stats_out=None):
        raise cr.CollectorStop("rate_limited", stage="list", retry_after=60, message="synthetic 429")

    async def record_backfill(source, target=None):
        backfill_calls.append(source.get("id"))
        return {"ok": True}

    monkeypatch.setattr(feed, "_fetch_nyaa_pages", fail_429)
    monkeypatch.setattr(feed, "backfill", record_backfill)
    out = asyncio.run(feed.refresh_all())
    assert out["ok"] is False
    assert out["results"][0]["ok"] is False and out["results"][0]["outcome"] == "blocked"
    assert backfill_calls == []
    assert out["backfill"] and out["backfill"][0]["skipped"] == "site_gate"
    gate = cr.get_gate("nyaa")
    assert gate is not None and gate["reason"] == "rate_limited"


def test_refresh_all_skips_backfill_when_gate_existed_before_round(monkeypatch) -> None:
    _add_source()
    cr.set_gate("nyaa", "rate_limited", retry_after=60, stage="list")

    async def no_fetch(*args, **kwargs):
        raise AssertionError("pre-gated source must not be fetched")

    monkeypatch.setattr(feed, "_fetch_nyaa_pages", no_fetch)
    monkeypatch.setattr(feed, "backfill", no_fetch)
    out = asyncio.run(feed.refresh_all())
    assert out["results"][0]["skipped"] == "site_gate"
    assert out["backfill"] and out["backfill"][0]["skipped"] == "site_gate"


def test_backfill_page_429_sets_gate_and_stops(monkeypatch) -> None:
    _add_source()
    calls = 0

    async def page_429(url, **kwargs):
        nonlocal calls
        calls += 1
        req = httpx.Request("GET", url)
        resp = httpx.Response(429, request=req, headers={"Retry-After": "30"})
        raise httpx.HTTPStatusError("429", request=req, response=resp)

    monkeypatch.setattr(feed.net, "get", page_429)
    out = asyncio.run(feed.backfill({"id": 1, "name": "nyaa", "url": SOURCE_URL}))
    assert calls == 1
    assert out["ok"] is False and out["skipped"] == "site_gate"
    gate = cr.get_gate("nyaa")
    assert gate is not None and gate["reason"] == "rate_limited"
