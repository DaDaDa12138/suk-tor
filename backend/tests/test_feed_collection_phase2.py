"""Phase-2 feed collection reliability regressions.

Synthetic data only: no real site, network, credentials, or production data.
Covers:
- Sukebei cross-page overlap recorded in existing collection stats without
  extra requests, hash dedupe changes, short-page changes, or backfill changes.
- Generic feed_items_dropped stays all-dropped; feed_cross_page_overlap is the
  independent cross-page subset, with same-page duplicates covered too.
- JavBus positional checkpoint behaviour on a synthetic movable list:
  head insertion, deletion, reorder, wrap, failure retry, and bounded recovery
  using saved stable work IDs on the same page.
- JavBus diagnostics survive the existing stats whitelist, source_rounds write
  and current /api/sources/health diagnostic response.
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import time
from typing import Any

import httpx
import pytest

from app import collect_reasons as cr
from app import covers, db, feed, settings_store, source_health, sources, sites_javbus
from app import translate_worker
from app.main import app

GIB = 1024**3


@pytest.fixture(autouse=True)
def _clean_javbus_cursor():
    db.init_db()
    cr.clear_gate("javbus")
    with db.session() as conn:
        conn.execute("DELETE FROM settings WHERE key LIKE 'javbus.cursor.%'")
    yield
    with db.session() as conn:
        conn.execute("DELETE FROM settings WHERE key LIKE 'javbus.cursor.%'")
    cr.clear_gate("javbus")


# ---------------------------------------------------------------------------
# Sukebei / Nyaa
# ---------------------------------------------------------------------------


def _nyaa_xml(indices: list[int]) -> bytes:
    body = []
    for index in indices:
        hash_hex = f"{index:040x}"
        body.append(
            f"<item><title>item-{index:03d}</title>"
            f"<guid>https://sukebei.nyaa.si/view/{index}</guid>"
            f"<pubDate>Sat, 07 Nov 2026 06:01:57 +0000</pubDate>"
            f"<nyaa:infoHash>{hash_hex}</nyaa:infoHash>"
            f"<nyaa:size>1 GiB</nyaa:size></item>"
        )
    return (
        '<?xml version="1.0" encoding="utf-8"?><rss version="2.0" '
        'xmlns:nyaa="https://sukebei.nyaa.si/xmlns/nyaa"><channel>'
        + "".join(body)
        + "</channel></rss>"
    ).encode()


def test_sukebei_cross_page_overlap_recorded_without_extra_requests(monkeypatch):
    settings_store.set_many({"feed.nyaa_pages": "2"})
    page1 = list(range(0, 75))
    page2 = list(range(60, 135))  # 15 entries overlap page 1
    urls: list[str] = []

    async def fake_get(url: str, **kwargs):
        urls.append(url)
        idxs = page1 if "p=2" not in url else page2
        return _nyaa_xml(idxs), "application/rss+xml", url

    monkeypatch.setattr(feed.net, "get", fake_get)
    stats: dict[str, Any] = {}
    items = asyncio.run(feed._fetch_nyaa_pages(
        "https://sukebei.nyaa.si/?page=rss&c=2_2&f=2", stats_out=stats
    ))

    assert urls == [
        "https://sukebei.nyaa.si/?page=rss&c=2_2&f=2",
        "https://sukebei.nyaa.si/?page=rss&c=2_2&f=2&p=2",
    ]
    hashes = [str(item["infohash"]).lower() for item in items]
    assert len(hashes) == 135
    assert len(set(hashes)) == 135
    assert hashes[0] == f"{0:040x}" and hashes[-1] == f"{134:040x}"
    assert stats["feed_entries_seen"] == 150
    assert stats["feed_items_kept"] == 135
    assert stats["feed_items_dropped"] == 15
    assert stats["feed_cross_page_overlap"] == 15

    # The existing stats mechanism whitelist/persistence still carries the counts.
    persisted = json.loads(sources._safe_stats(stats))
    assert persisted["feed_entries_seen"] == 150
    assert persisted["feed_items_kept"] == 135
    assert persisted["feed_items_dropped"] == 15
    assert persisted["feed_cross_page_overlap"] == 15


def test_sukebei_same_page_duplicate_is_not_cross_page_overlap(monkeypatch):
    settings_store.set_many({"feed.nyaa_pages": "3"})
    # 76 raw entries but one duplicate within the same page; short-page stop is
    # not triggered because raw page length is >= 75, so page 2 is requested too.
    page1 = list(range(0, 75)) + [0]
    page2 = list(range(75, 90))
    urls: list[str] = []

    async def fake_get(url: str, **kwargs):
        urls.append(url)
        idxs = page1 if "p=2" not in url else page2
        return _nyaa_xml(idxs), "application/rss+xml", url

    monkeypatch.setattr(feed.net, "get", fake_get)
    stats: dict[str, Any] = {}
    items = asyncio.run(feed._fetch_nyaa_pages(
        "https://sukebei.nyaa.si/?page=rss&c=2_2&f=2", stats_out=stats
    ))

    assert len(urls) == 2
    assert len(items) == 90
    assert stats["feed_entries_seen"] == 91
    assert stats["feed_items_kept"] == 90
    # feed_items_dropped keeps its generic meaning: the same-page duplicate is
    # dropped too, but it is not a cross-page overlap.
    assert stats["feed_items_dropped"] == 1
    assert stats["feed_cross_page_overlap"] == 0


def test_sukebei_same_page_and_cross_page_duplicates_sum_correctly(monkeypatch):
    settings_store.set_many({"feed.nyaa_pages": "2"})
    page1 = list(range(0, 75)) + [0]        # 76 raw, 1 same-page duplicate
    page2 = list(range(60, 135)) + [75]     # 76 raw: 15 cross-page + 1 same-page
    urls: list[str] = []

    async def fake_get(url: str, **kwargs):
        urls.append(url)
        idxs = page1 if "p=2" not in url else page2
        return _nyaa_xml(idxs), "application/rss+xml", url

    monkeypatch.setattr(feed.net, "get", fake_get)
    stats: dict[str, Any] = {}
    items = asyncio.run(feed._fetch_nyaa_pages(
        "https://sukebei.nyaa.si/?page=rss&c=2_2&f=2", stats_out=stats
    ))

    assert len(urls) == 2
    assert len(items) == 135
    assert stats["feed_entries_seen"] == 152
    assert stats["feed_items_kept"] == 135
    # Generic dropped = all duplicate entries (2 same-page + 15 cross-page).
    assert stats["feed_items_dropped"] == 17
    assert stats["feed_items_dropped"] == stats["feed_entries_seen"] - stats["feed_items_kept"]
    assert stats["feed_cross_page_overlap"] == 15
    assert stats["feed_cross_page_overlap"] < stats["feed_items_dropped"]


def test_sukebei_short_page_stops_and_records_zero_overlap(monkeypatch):
    settings_store.set_many({"feed.nyaa_pages": "3"})
    urls: list[str] = []

    async def fake_get(url: str, **kwargs):
        urls.append(url)
        return _nyaa_xml([1, 2]), "application/rss+xml", url

    monkeypatch.setattr(feed.net, "get", fake_get)
    stats: dict[str, Any] = {}
    items = asyncio.run(feed._fetch_nyaa_pages(
        "https://sukebei.nyaa.si/?page=rss&c=2_2&f=2", stats_out=stats
    ))

    assert len(urls) == 1 and "p=2" not in urls[0]
    assert len(items) == 2
    assert stats["feed_entries_seen"] == 2
    assert stats["feed_items_kept"] == 2
    assert stats["feed_items_dropped"] == 0
    assert stats["feed_cross_page_overlap"] == 0


# ---------------------------------------------------------------------------
# JavBus movable list / checkpoint
# ---------------------------------------------------------------------------


def _hash_for(code: str) -> str:
    return hashlib.sha1(code.encode()).hexdigest()


class _MovableJavBus:
    def __init__(self, monkeypatch, pages: dict[int, list[str]], *, max_pages: int = 2):
        self.pages = {page: list(codes) for page, codes in pages.items()}
        self.max_pages = max_pages
        self.list_urls: list[str] = []
        self.fail_magnet: set[str] = set()
        monkeypatch.setattr(sites_javbus, "_get_json", self._fake_json)
        monkeypatch.setattr(sites_javbus.external_api, "_token", lambda: "synthetic-token")

    def source(self, *, max_details: int = 10) -> dict[str, Any]:
        return {
            "id": 4242,
            "name": "jb-movable",
            "kind": "javbus",
            "url": "https://api.example.invalid",
            "params": {
                "origin": "https://api.example.invalid",
                "max_pages": self.max_pages,
                "max_details": max_details,
            },
        }

    async def _fake_json(self, url: str, **kwargs):
        if "/api/movies?" in url:
            self.list_urls.append(url)
            page = int(url.split("page=")[1].split("&")[0])
            codes = self.pages.get(page, [])
            has_next = page < self.max_pages
            return {
                "movies": [
                    {"id": code, "title": code, "date": "2026-10-06"} for code in codes
                ],
                "pagination": {
                    "currentPage": page,
                    "hasNextPage": has_next,
                    "nextPage": page + 1 if has_next else None,
                    "pages": list(range(1, self.max_pages + 1)),
                },
            }
        if "/api/movies/" in url:
            mid = url.rsplit("/", 1)[-1]
            return {"id": mid, "date": "2026-10-06", "gid": "g", "uc": "u"}
        if "/api/magnets/" in url:
            mid = url.split("/api/magnets/")[1].split("?")[0]
            if mid in self.fail_magnet:
                raise cr.CollectorStop("timeout", stage="magnet", message="synthetic timeout")
            return [{
                "link": "magnet:?xt=urn:btih:" + _hash_for(mid),
                "size": "5GB",
                "shareDate": "2026-10-06 10:00:00",
            }]
        raise AssertionError(url)

    def round(self, source: dict[str, Any], *, limit: int = 1):
        stats: dict[str, Any] = {}
        items = asyncio.run(sites_javbus.fetch(source, limit=limit, stats_out=stats))
        checkpoint = stats.get("_javbus_cursor") or {}
        sites_javbus.commit_cursor(checkpoint)
        return [item["code"] for item in items], checkpoint, stats


def test_javbus_head_insertion_realigns_to_saved_anchor_and_wraps(monkeypatch):
    fx = _MovableJavBus(monkeypatch, {1: ["A-001", "B-002"], 2: ["C-003"]}, max_pages=2)
    source = fx.source(max_details=10)

    codes, cp, stats = fx.round(source)
    assert codes == ["A-001"]
    assert (cp["page"], cp["offset"], cp["anchor"], cp["last_id"]) == (1, 1, "B-002", "A-001")

    fx.pages[1] = ["X-000", "A-001", "B-002"]  # head insertion between rounds
    codes, cp, stats = fx.round(source)
    assert codes == ["X-000"]  # head short scan captures new prefix without waiting for wrap
    assert stats["javbus_cursor_realigned"] == 1
    # Head lane does not rewrite the history position; old B-002 is still next.
    assert (cp["page"], cp["offset"], cp["anchor"], cp["last_id"]) == (1, 1, "B-002", "A-001")

    codes, cp, stats = fx.round(source)
    assert codes == ["B-002"]  # no duplicate A-001, old anchor still reached
    assert stats["javbus_cursor_realigned"] == 1
    assert (cp["page"], cp["offset"], cp["anchor"], cp["last_id"]) == (1, 3, "", "B-002")

    codes, cp, _ = fx.round(source)
    assert codes == ["C-003"]
    assert cp["page"] == 2

    codes, cp, _ = fx.round(source)
    assert codes == [] and cp["wraps"] == 1 and cp["page"] == 1 and cp["offset"] == 0
    assert cp["anchor"] == "" and cp["last_id"] == ""
    # Wrap seeds the fair persistent recheck queue with known works.
    assert "X-000" in (cp.get("recheck") or [])
    # No request amplification: every round stayed within the configured page cap.
    assert all("/api/movies?" in url for url in fx.list_urls)
    assert len(fx.list_urls) <= 5 * 2


def test_javbus_deletion_before_offset_realigns_and_does_not_skip_next(monkeypatch):
    fx = _MovableJavBus(monkeypatch, {1: ["A-001", "B-002", "C-003"]}, max_pages=1)
    source = fx.source(max_details=10)

    codes, cp, _ = fx.round(source)
    assert codes == ["A-001"]
    assert (cp["offset"], cp["anchor"]) == (1, "B-002")

    fx.pages[1] = ["B-002", "C-003"]  # delete already-processed head item
    codes, cp, stats = fx.round(source)
    assert codes == ["B-002"]  # old positional offset=1 would have skipped to C
    assert stats["javbus_cursor_realigned"] == 1
    assert (cp["offset"], cp["anchor"]) == (1, "C-003")

    fx.pages[1] = ["C-003"]  # delete B-002 after it was processed
    codes, cp, stats = fx.round(source)
    assert codes == ["C-003"]
    assert stats["javbus_cursor_realigned"] == 1


def test_javbus_reorder_realigns_anchor_but_does_not_promise_complete_capture(monkeypatch):
    fx = _MovableJavBus(
        monkeypatch, {1: ["A-001", "B-002", "C-003", "D-004"]}, max_pages=1
    )
    source = fx.source(max_details=10)

    codes, cp, _ = fx.round(source)
    assert codes == ["A-001"]
    assert (cp["offset"], cp["anchor"]) == (1, "B-002")

    # Reorder moves C-003 before the saved anchor.  The head short scan captures
    # that newly visible prefix, while the history anchor still reaches B-002
    # and D-004 in later rounds (bounded, no complete-capture claim).
    fx.pages[1] = ["A-001", "C-003", "B-002", "D-004"]
    codes, cp, stats = fx.round(source)
    assert codes == ["C-003"]
    assert stats["javbus_cursor_realigned"] == 1
    assert (cp["offset"], cp["anchor"]) == (1, "B-002")

    codes, cp, stats = fx.round(source)
    assert codes == ["B-002"]
    assert stats["javbus_cursor_realigned"] == 1
    assert (cp["offset"], cp["anchor"]) == (3, "D-004")

    codes, cp, _ = fx.round(source)
    assert codes == ["D-004"]

    codes, cp, _ = fx.round(source)
    assert codes == [] and cp["wraps"] == 1 and cp["offset"] == 0


def test_javbus_deleted_anchor_uses_last_id_then_preserves_positional_fallback(monkeypatch):
    fx = _MovableJavBus(
        monkeypatch, {1: ["A-001", "B-002", "C-003", "D-004"]}, max_pages=1
    )
    source = fx.source(max_details=10)

    assert fx.round(source)[0] == ["A-001"]
    codes, cp, _ = fx.round(source)
    assert codes == ["B-002"]
    assert (cp["offset"], cp["anchor"], cp["last_id"]) == (2, "C-003", "B-002")

    # Saved next anchor C-003 deleted and A-001 (before offset) deleted too:
    # last processed B-002 still locates the position, avoiding old offset=2
    # skipping D-004.
    fx.pages[1] = ["B-002", "D-004"]
    codes, cp, stats = fx.round(source)
    assert codes == ["D-004"]
    assert stats["javbus_cursor_anchor_miss"] == 1
    assert stats["javbus_cursor_realigned"] == 1

    # Both saved IDs are gone: no reliable evidence, keep the old positional
    # offset (no extra request, no reset-to-zero rescan, no completeness claim).
    with db.session() as conn:
        conn.execute("DELETE FROM settings WHERE key LIKE 'javbus.cursor.%'")
    fx2 = _MovableJavBus(monkeypatch, {1: ["A-001", "B-002", "C-003"]}, max_pages=1)
    source2 = fx2.source(max_details=10)
    codes, _, _ = fx2.round(source2)
    assert codes == ["A-001"]
    fx2.pages[1] = ["D-004", "E-005", "F-006"]
    codes, cp, stats = fx2.round(source2)
    assert codes == ["E-005"]  # old positional offset=1 behaviour preserved
    assert stats["javbus_cursor_anchor_miss"] == 1
    assert stats["javbus_cursor_realigned"] == 0
    assert cp["offset"] == 2
    assert len(fx2.list_urls) == 2


def test_javbus_static_list_advances_and_wrap_clears_anchor(monkeypatch):
    fx = _MovableJavBus(monkeypatch, {1: ["A-001", "B-002"]}, max_pages=1)
    source = fx.source(max_details=10)

    assert fx.round(source)[0] == ["A-001"]
    codes, cp, _ = fx.round(source)
    assert codes == ["B-002"]
    assert cp["offset"] == 2 and cp["wraps"] == 0
    codes, cp, stats = fx.round(source)
    assert codes == [] and cp["wraps"] == 1 and cp["offset"] == 0
    assert cp["anchor"] == "" and cp["last_id"] == ""
    assert stats["javbus_cursor_wrapped"] == 1
    # Static list keeps the existing round-robin progression after wrap.
    assert fx.round(source)[0] == ["A-001"]
    assert len(fx.list_urls) == 4  # exactly one list request per round


def test_javbus_magnet_failure_retry_keeps_anchor_and_retries_same_work(monkeypatch):
    fx = _MovableJavBus(monkeypatch, {1: ["A-001", "B-002"]}, max_pages=1)
    source = fx.source(max_details=10)
    fx.fail_magnet.add("B-002")

    codes, cp, stats = fx.round(source, limit=10)
    assert codes == ["A-001"]
    assert stats["javbus_magnets_failed"] == 1
    # Failure advances safe progress, keeps B-002 in per-work backoff/recheck.
    assert cp["backoff"]["B-002"]["count"] == 1
    assert "B-002" in cp["recheck"]

    # Head insertion before retry: the short scan captures X-000; B-002 is
    # retried after its backoff, not lost and not blocking every round.
    fx.pages[1] = ["X-000", "A-001", "B-002"]
    fx.fail_magnet.clear()
    codes, cp, stats = fx.round(source, limit=10)
    assert codes == ["X-000"]
    codes, cp, stats = fx.round(source, limit=10)
    assert "B-002" in codes


def test_javbus_commit_cursor_round_trips_anchor_fields():
    checkpoint = {
        "key": "javbus.cursor.v2.9999",
        "fp": {"v": 2},
        "page": 1,
        "offset": 2,
        "wraps": 1,
        "anchor": "SYN-0002",
        "last_id": "SYN-0001",
        "updated_at": int(time.time()),
    }
    assert sites_javbus.commit_cursor(checkpoint) is True
    stored = settings_store.get("javbus.cursor.v2.9999", None)
    assert stored["anchor"] == "SYN-0002"
    assert stored["last_id"] == "SYN-0001"
    assert stored["page"] == 1 and stored["offset"] == 2


def _api_get_json(path: str) -> dict[str, Any]:
    async def run() -> dict[str, Any]:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://suk.test") as client:
            response = await client.get(path)
            assert response.status_code == 200, response.text
            return response.json()

    return asyncio.run(run())


def test_javbus_cursor_diagnostics_persist_in_rounds_and_health_api(monkeypatch):
    """Counts only (no IDs/URLs) flow through the existing whitelist, transaction
    flow and source_health diagnostic response."""
    assert json.loads(sources._safe_stats({
        "javbus_cursor_realigned": 2,
        "javbus_cursor_anchor_miss": 1,
    })) == {
        "javbus_cursor_realigned": 2,
        "javbus_cursor_anchor_miss": 1,
    }

    fx = _MovableJavBus(monkeypatch, {1: ["A-001", "B-002"]}, max_pages=1)
    url = f"https://api.example.invalid/javbus-diag-{time.time_ns()}"
    params = {"origin": "https://api.example.invalid", "max_pages": 1, "max_details": 1}
    with db.session() as conn:
        sid = int(conn.execute(
            "INSERT INTO sources(name,url,enabled,kind,params,created_at) VALUES(?,?,?,?,?,?)",
            ("javbus-diag-synthetic", url, 1, "javbus", json.dumps(params), int(time.time())),
        ).lastrowid)
    monkeypatch.setattr(covers, "enqueue_many", lambda *a, **k: None)
    monkeypatch.setattr(translate_worker, "enqueue_source_hashes", lambda *a, **k: 0)

    try:
        out1 = asyncio.run(feed.refresh_source(sources.get_source(sid)))
        assert out1["ok"] is True and out1["items"] == 1

        # Head insertion makes the next saved anchor shift: realigned=1.
        fx.pages[1] = ["X-000", "A-001", "B-002"]
        out2 = asyncio.run(feed.refresh_source(sources.get_source(sid)))
        assert out2["ok"] is True and out2["items"] == 1
        assert out2["stats"]["javbus_cursor_realigned"] == 1
        assert out2["stats"]["javbus_cursor_anchor_miss"] == 0

        with db.session() as conn:
            row = conn.execute(
                "SELECT stats FROM source_rounds WHERE source_id=? ORDER BY id DESC LIMIT 1",
                (sid,),
            ).fetchone()
        round_stats = json.loads(row["stats"])
        assert round_stats["javbus_cursor_realigned"] == 1
        assert round_stats["javbus_cursor_anchor_miss"] == 0

        source_health.clear_cache()
        body = _api_get_json("/api/sources/health")
        item = next(row for row in body["items"] if row["id"] == sid)
        assert item["coverage"]["external"]["cursor_realigned"] == 1
        assert item["coverage"]["external"]["cursor_anchor_miss"] == 0
        assert item["last_stats"]["javbus_cursor_realigned"] == 1
        assert item["rounds"][0]["stats"]["javbus_cursor_realigned"] == 1
        rounds_body = _api_get_json(f"/api/sources/health/rounds?source_id={sid}&limit=1")
        assert rounds_body["items"][0]["stats"]["javbus_cursor_realigned"] == 1

        # Both saved IDs gone: positional fallback records anchor_miss=1.
        fx.pages[1] = ["Q-001", "R-002"]
        out3 = asyncio.run(feed.refresh_source(sources.get_source(sid)))
        assert out3["ok"] is True
        assert out3["stats"]["javbus_cursor_anchor_miss"] == 1
        assert out3["stats"]["javbus_cursor_realigned"] == 0
        with db.session() as conn:
            row = conn.execute(
                "SELECT stats FROM source_rounds WHERE source_id=? ORDER BY id DESC LIMIT 1",
                (sid,),
            ).fetchone()
        round_stats = json.loads(row["stats"])
        assert round_stats["javbus_cursor_anchor_miss"] == 1
        assert round_stats["javbus_cursor_realigned"] == 0

        source_health.clear_cache()
        body = _api_get_json("/api/sources/health")
        item = next(row for row in body["items"] if row["id"] == sid)
        assert item["coverage"]["external"]["cursor_anchor_miss"] == 1
        assert item["coverage"]["external"]["cursor_realigned"] == 0
    finally:
        hashes = [_hash_for(code) for code in ("A-001", "B-002", "X-000", "Q-001", "R-002")]
        with db.session() as conn:
            for table in (
                "source_rounds", "source_items", "source_works", "source_work_versions",
                "source_work_properties", "source_work_tags", "source_work_relations",
                "source_work_fields", "source_properties", "detail_state",
                "detail_pending", "site_codes",
            ):
                try:
                    conn.execute(f"DELETE FROM {table} WHERE source_id=?", (sid,))
                except Exception:
                    pass
            conn.execute("DELETE FROM feed_state WHERE source=?", (url,))
            for infohash in hashes:
                conn.execute("DELETE FROM torrents WHERE infohash=?", (infohash,))
            conn.execute("DELETE FROM sources WHERE id=?", (sid,))
        source_health.clear_cache()
