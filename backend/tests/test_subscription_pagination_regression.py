"""Permanent regressions for phase-2 subscription/rank/cursor issues.

Synthetic data only; no network, production DB, or credentials.  The JavDB
rank-sampling and filter-cursor tests intentionally describe the agreed
phase-2 contract and are expected to fail until that contract is implemented.
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import time
import urllib.parse
from unittest import mock

import httpx
import pytest

from app import collect_reasons as cr
from app import db, repo, settings_store, sites, sites_javdb
from app.main import app

GIB = 1024**3


@pytest.fixture(autouse=True)
def _clean():
    db.init_db()
    settings_store.set_many({"auth.enabled": False})
    tables = (
        "download_log", "downloaded_codes", "source_items", "torrents", "sources",
        "site_codes", "code_ratings", "detail_state", "detail_pending", "source_rounds",
        "source_work_versions", "source_works", "source_work_properties",
        "source_work_tags", "source_work_relations", "source_work_fields",
    )
    with db.session() as conn:
        for table in tables:
            conn.execute(f"DELETE FROM {table}")
        conn.execute("DELETE FROM settings WHERE key LIKE 'javbus.cursor.%'")
    sites_javdb._DETAIL_CACHE.clear()
    yield
    with db.session() as conn:
        for table in tables:
            conn.execute(f"DELETE FROM {table}")
    sites_javdb._DETAIL_CACHE.clear()


def _source(kind: str, label: str, params: dict | None = None) -> int:
    with db.session() as conn:
        return int(conn.execute(
            "INSERT INTO sources(name,url,enabled,kind,params,created_at) VALUES(?,?,?,?,?,?)",
            (f"{kind}-{label}", f"https://example.invalid/{label}", 1, kind,
             json.dumps(params or {}), int(time.time())),
        ).lastrowid)


def _item(h: str, code: str, **extra) -> dict:
    item = {
        "infohash": h, "title": f"{code} synthetic",
        "view_url": f"https://example.invalid/view/{h}",
        "magnet": f"magnet:?xt=urn:btih:{h}",
        "size_bytes": 5 * GIB, "seeders": 1, "leechers": 0, "completed": 0,
        "code": code, "code_key": code.replace("-", ""),
        "tags": "", "version_tags": "", "published_at": 1_700_000_000,
    }
    item.update(extra)
    return item


def _code_hash(code: str) -> str:
    return hashlib.sha1(code.encode()).hexdigest()


async def _api_get(path: str) -> tuple[int, dict]:
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://suk.test"
    ) as client:
        resp = await client.get(path)
        return resp.status_code, resp.json()


# ---------------------------------------------------------------------------
# 1. JavDB rank sampling across two rounds + duplicate code + off-list backfill
# ---------------------------------------------------------------------------


def _javdb_box(code: str, date_text: str = "2026-10-06") -> str:
    return (
        f'<a href="/v/{code}" class="box"><div class="cover">'
        f'<img src="https://example.invalid/{code}.jpg"></div>'
        f'<div class="video-title"><strong>{code}</strong> synthetic</div>'
        f'<div class="meta">{date_text}</div>'
        f'<div class="tags"><span class="tag">含磁鏈</span></div></a>'
    )


def _javdb_list_html(codes: list[str], dates: dict[str, str] | None = None) -> str:
    dates = dates or {}
    return (
        '<html><body><div class="movie-list">'
        + "".join(_javdb_box(c, dates.get(c, "2026-10-06")) for c in codes)
        + "</div></body></html>"
    )


def _javdb_detail_html(code: str) -> str:
    return (
        f'<html><body><h2 class="title">{code} synthetic</h2><div class="item">'
        f'<span class="size">5 GiB</span><time>2026-10-06T10:00:00+08:00</time>'
        f'<div class="magnet-name"><a href="magnet:?xt=urn:btih:{_code_hash(code)}">1080p</a>'
        f'</div></div></body></html>'
    )


def _run_javdb_round(sid: int, pages: dict[int, list[str]], *, ts: int,
                     max_details: int = 1) -> tuple[list[dict], list[tuple[str, int]]]:
    source = {
        "id": sid, "name": "jd-rank", "kind": "javdb",
        "params": {"scope": "censored", "path": "/censored", "pages": 2,
                   "max_details": max_details},
    }
    stats: dict = {}
    pairs_seen: list[tuple[str, int]] = []

    async def fake_get(url: str, **kwargs):
        if "/v/" in url:
            code = url.rsplit("/", 1)[-1]
            return _javdb_detail_html(code).encode(), "text/html", url
        page = int(url.rsplit("page=", 1)[-1])
        return _javdb_list_html(pages[page]).encode(), "text/html", url

    def rank_cb(pairs, at=None):
        pairs_seen.extend((str(p[0]), int(p[1])) for p in pairs)
        return repo.touch_site_ranks(pairs, at, sid, "censored", "有碼")

    sites.net.get = fake_get
    sites_javdb._DETAIL_CACHE.clear()
    with mock.patch("time.time", return_value=float(ts)):
        items = asyncio.run(sites.fetch(
            "javdb", source, limit=50, stats_out=stats, rank_cb=rank_cb
        ))
        repo.upsert_items(items, source_id=sid)
        sites_javdb.javdb_commit_success(sid, stats.get("_detail_success") or [])
    return items, pairs_seen


def test_javdb_two_samples_keep_first_rank_and_off_list_history():
    sid = _source("javdb", "two-samples",
                  {"scope": "censored", "path": "/censored", "pages": 2})
    t1, t2, t3 = 1_800_000_000, 1_800_000_100, 1_800_000_200

    # Round 1: full two-page sample.
    _run_javdb_round(sid, {
        1: ["AAA-001", "BBB-002"],
        2: ["CCC-003", "DDD-004"],
    }, ts=t1)

    # Round 2: BBB/DDD leave the visible sample; AAA appears on both pages.
    items2, pairs2 = _run_javdb_round(sid, {
        1: ["CCC-003", "AAA-001"],
        2: ["EEE-005", "AAA-001"],
    }, ts=t2)
    assert pairs2 == [("CCC-003", 0), ("AAA-001", 1), ("EEE-005", 2), ("AAA-001", 3)]

    with db.session() as conn:
        sc = {
            r["code_key"]: (int(r["site_rank"]), int(r["site_rank_at"]))
            for r in conn.execute("SELECT code_key, site_rank, site_rank_at FROM site_codes")
        }
    # Same-round multi-page duplicate keeps the first occurrence's rank.
    assert sc["AAA001"] == (1, t2)
    assert sc["CCC003"] == (0, t2)
    assert sc["EEE005"] == (2, t2)
    # Left-list records keep their historical rank and old sample timestamp.
    assert sc["BBB002"] == (1, t1)
    assert sc["DDD004"] == (3, t1)

    # Simulate previously-upserted current-list rows so source-view ordering is visible.
    repo.upsert_items([
        _item(_code_hash("CCC-003"), "CCC-003"),
        _item(_code_hash("AAA-001"), "AAA-001"),
        _item(_code_hash("EEE-005"), "EEE-005"),
    ], source_id=sid)

    # Round 3: off-list BBB is fetched from the pending backlog.  Its list
    # candidate still carries historical rank=1 but site_rank_at=None.
    items3, _ = _run_javdb_round(sid, {
        1: ["CCC-003", "AAA-001"],
        2: ["EEE-005", "AAA-001"],
    }, ts=t3)
    assert [i["code"] for i in items3] == ["BBB-002"]
    assert items3[0].get("site_rank") == 1 and items3[0].get("site_rank_at") is None

    with db.session() as conn:
        bbb = conn.execute(
            "SELECT site_rank, site_rank_at FROM site_codes WHERE code_key=? AND source_id=?",
            ("BBB002", sid),
        ).fetchone()
    # Backfill must not refresh the historical sample timestamp.
    assert int(bbb["site_rank"]) == 1
    assert int(bbb["site_rank_at"]) == t1

    rows, _ = repo.list_torrents(
        limit=20, source_id=sid, code_source_id=sid, sort="added", all_versions=True
    )
    order = [
        next(code for code in ("CCC-003", "AAA-001", "EEE-005", "BBB-002")
             if _code_hash(code) == r["infohash"])
        for r in rows
    ]
    # Off-list backfill must not jump ahead of any item in the latest sample.
    current = {"CCC-003", "AAA-001", "EEE-005"}
    assert order[-1] == "BBB-002"
    assert all(order.index(code) < order.index("BBB-002") for code in current)


def test_javdb_rank_sampling_scope_and_partial_failure(monkeypatch):
    sid_a = _source("javdb", "scope-a",
                    {"scope": "censored", "path": "/censored", "pages": 1})
    sid_b = _source("javdb", "scope-b",
                    {"scope": "uncensored", "path": "/uncensored", "pages": 1})
    with db.session() as conn:
        conn.execute(
            "INSERT INTO site_codes(code_key, source_id, site_rank, site_rank_at, first_at) "
            "VALUES(?,?,?,?,?)",
            ("SCO001", sid_b, 9, 111, 111),
        )

    t1, t2 = 1_800_001_000, 1_800_001_100
    list_urls: list[str] = []
    pages = {1: ["SCO-001", "SCO-002"], 2: ["SCO-003"]}
    dates = {"SCO-001": "2010-01-01", "SCO-002": "2026-10-06"}
    fail_page2 = {"on": False}

    async def fake_get(url: str, **kwargs):
        if "/v/" in url:
            code = url.rsplit("/", 1)[-1]
            return _javdb_detail_html(code).encode(), "text/html", url
        list_urls.append(url)
        page = int(url.rsplit("page=", 1)[-1])
        if page == 2 and fail_page2["on"]:
            raise RuntimeError("synthetic list page 2 failure")
        return _javdb_list_html(pages[page], dates).encode(), "text/html", url

    monkeypatch.setattr(sites.net, "get", fake_get)
    sites_javdb._DETAIL_CACHE.clear()

    # Sampling scope: configured pages bound list requests; ranks include the
    # filtered-out old box's real position; another source's snapshot is isolated.
    source_a = {"id": sid_a, "name": "scope-a", "kind": "javdb",
                "params": {"scope": "censored", "path": "/censored", "pages": 1,
                           "max_details": 1}}
    pairs: list[tuple[str, int]] = []

    def rank_cb(got, at=None):
        pairs.extend((str(p[0]), int(p[1])) for p in got)
        return repo.touch_site_ranks(got, at, sid_a, "censored", "有碼")

    with mock.patch("time.time", return_value=float(t1)):
        items = asyncio.run(sites.fetch(
            "javdb", source_a, limit=10, min_year=2020, rank_cb=rank_cb
        ))
        repo.upsert_items(items, source_id=sid_a)
    assert list_urls == ["https://javdb.com/censored?page=1"]
    assert pairs == [("SCO-001", 0), ("SCO-002", 1)]
    assert "SCO-001" not in {i["code"] for i in items}
    with db.session() as conn:
        a_rows = {
            r["code_key"]: (int(r["site_rank"]), int(r["site_rank_at"]))
            for r in conn.execute(
                "SELECT code_key, site_rank, site_rank_at FROM site_codes WHERE source_id=?",
                (sid_a,),
            )
        }
        b_row = conn.execute(
            "SELECT site_rank, site_rank_at FROM site_codes WHERE code_key=? AND source_id=?",
            ("SCO001", sid_b),
        ).fetchone()
    assert a_rows == {"SCO001": (0, t1), "SCO002": (1, t1)}
    assert (int(b_row["site_rank"]), int(b_row["site_rank_at"])) == (9, 111)

    # Partial list failure: page 2 errors after page 1 succeeded.  Conservative
    # contract pinned here: do not write a partial rank snapshot; keep previous
    # full snapshot.  (If phase-2 defines a different partial-failure contract,
    # update this test explicitly.)
    source_a2 = {**source_a, "params": {**source_a["params"], "pages": 2}}
    fail_page2["on"] = True
    called: list[object] = []

    def rank_cb2(got, at=None):
        called.append((got, at))
        return repo.touch_site_ranks(got, at, sid_a, "censored", "有碼")

    sites_javdb._DETAIL_CACHE.clear()
    with mock.patch("time.time", return_value=float(t2)):
        with pytest.raises(cr.CollectorStop):
            asyncio.run(sites.fetch(
                "javdb", source_a2, limit=10, rank_cb=rank_cb2, stats_out={}
            ))
    assert called == []
    with db.session() as conn:
        after = {
            r["code_key"]: (int(r["site_rank"]), int(r["site_rank_at"]))
            for r in conn.execute(
                "SELECT code_key, site_rank, site_rank_at FROM site_codes WHERE source_id=?",
                (sid_a,),
            )
        }
    assert after == a_rows


# ---------------------------------------------------------------------------
# 2. Cursor signature must bind download/work filter parameters
# ---------------------------------------------------------------------------


def _cursor_fixture() -> tuple[int, dict[str, str]]:
    sid = _source("nyaa", "cursor")
    now = int(time.time())
    hashes = {"A": "a1" * 20, "B": "b2" * 20, "C": "c3" * 20, "D": "d4" * 20}
    repo.upsert_items([
        _item(hashes["A"], "CUR-001", published_at=now - 100),
        _item(hashes["B"], "CUR-002", published_at=now - 200),
        _item(hashes["C"], "CUR-003", published_at=now - 300),
        _item(hashes["D"], "CUR-004", published_at=now - 400),
    ], source_id=sid)
    with db.session() as conn:
        conn.execute(
            "INSERT INTO download_log(infohash, status, added_at) VALUES(?,?,?)",
            (hashes["A"], "added", now),
        )
        for key, h, props in (
            ("CURA001", hashes["A"], [("g1", "Action"), ("g2", "Drama")]),
            ("CURC003", hashes["C"], [("g1", "Action")]),
        ):
            conn.execute(
                "INSERT INTO source_work_versions(source_id, work_key, infohash, first_at, last_at) "
                "VALUES(?,?,?,?,?)",
                (sid, key, h, now, now),
            )
            for pid, name in props:
                conn.execute(
                    "INSERT INTO source_work_properties(source_id, work_key, role, property_id, "
                    "name, name_key, legacy, observed_at, revision) VALUES(?,?,?,?,?,?,?,?,?)",
                    (sid, key, "genre", pid, name, name.lower(), 0, now, 1),
                )
    return sid, hashes


def test_cursor_same_query_next_page_and_new_filter_first_page():
    sid, h = _cursor_fixture()
    base = f"/api/feed?source_id={sid}&sort=date&all_versions=1&limit=2"
    st1, p1 = asyncio.run(_api_get(base))
    assert st1 == 200
    assert [i["infohash"] for i in p1["items"]] == [h["A"], h["B"]]
    cursor = p1["next_cursor"]
    st2, p2 = asyncio.run(_api_get(base + "&cursor=" + urllib.parse.quote(cursor)))
    assert st2 == 200
    assert [i["infohash"] for i in p2["items"]] == [h["C"], h["D"]]

    # Each changed filter has a correct fresh first page (without the old cursor).
    for query, expected in (
        ("&hide_exact_downloaded=1", [h["B"], h["C"]]),
        ("&hide_code_history=1", [h["B"], h["C"]]),
        ("&work_prop=genre:g1", [h["A"], h["C"]]),
    ):
        st, body = asyncio.run(_api_get(base + query))
        assert st == 200, (query, body)
        assert [i["infohash"] for i in body["items"]] == expected, query


@pytest.mark.parametrize(
    "switch_query",
    [
        "&hide_exact_downloaded=1",
        "&hide_code_history=1",
        "&work_prop=genre:g1",
        "&work_prop_mode=any",
    ],
)
def test_cursor_switch_with_changed_filter_requires_cursor_invalid(switch_query: str):
    sid, _ = _cursor_fixture()
    base = f"/api/feed?source_id={sid}&sort=date&all_versions=1&limit=2"
    if switch_query == "&work_prop_mode=any":
        # Baseline uses all-mode with two required genres; only A has both.
        base = (
            f"/api/feed?source_id={sid}&sort=date&all_versions=1&limit=1"
            "&work_prop=genre:g1,genre:g2&work_prop_mode=all"
        )
        switched_base = base.replace("&work_prop_mode=all", "&work_prop_mode=any")
    else:
        switched_base = base + switch_query
    st, body = asyncio.run(_api_get(base))
    assert st == 200
    cursor = body["next_cursor"]

    # Fresh filtered first page is still served correctly without the old cursor.
    st_fresh, fresh = asyncio.run(_api_get(switched_base))
    assert st_fresh == 200
    assert fresh["items"]

    # Reusing a cursor from a different filter signature must use the existing
    # cursor_invalid contract (HTTP 400, body code=cursor_invalid).
    st_switch, switched = asyncio.run(
        _api_get(switched_base + "&cursor=" + urllib.parse.quote(cursor))
    )
    assert st_switch == 400, (switch_query, st_switch, switched)
    assert switched.get("code") == "cursor_invalid"


# ---------------------------------------------------------------------------
# 3. Feed list vs version-scope endpoint time window alignment
# ---------------------------------------------------------------------------


def _window_fixture() -> tuple[int, str, str]:
    sid = _source("javdb", "window")
    now = int(time.time())
    h_conflict, h_ok = "d4" * 20, "e5" * 20
    repo.upsert_items([
        _item(h_conflict, "PGW-001", published_at=now - 100,
              torrent_posted_at=now - 100, source_published_at=now - 100,
              time_kind="source_published", time_precision="second",
              time_source="javdb_detail", time_raw="first"),
        _item(h_ok, "PGW-001", published_at=now - 500,
              torrent_posted_at=now - 500, source_published_at=now - 500,
              time_kind="source_published", time_precision="second",
              time_source="javdb_detail", time_raw="second"),
    ], source_id=sid)
    repo.upsert_items([
        _item(h_conflict, "PGW-001", published_at=now - 100,
              torrent_posted_at=now - 50, source_published_at=now - 50,
              time_kind="source_published", time_precision="second",
              time_source="javdb_detail", time_raw="conflict"),
    ], source_id=sid)
    release = int(time.mktime((2026, 1, 1, 0, 0, 0, 0, 0, -1)))
    with db.session() as conn:
        conn.execute(
            "INSERT OR REPLACE INTO site_codes(code_key, source_id, release_at) VALUES(?,?,?)",
            ("PGW001", sid, release),
        )
    return sid, h_conflict, h_ok


def test_feed_and_code_endpoint_agree_on_published_time_conflict_window():
    _, h_conflict, h_ok = _window_fixture()
    st_feed, feed_body = asyncio.run(_api_get(
        "/api/feed?code=PGW001&all_versions=1&sort=published&days=1&limit=10"
    ))
    st_code, code_body = asyncio.run(_api_get(
        "/api/codes/PGW001?sort=published&days=1&limit=10"
    ))
    assert st_feed == 200 and st_code == 200
    feed_items = {i["infohash"] for i in feed_body["items"]}
    code_items = {i["infohash"] for i in code_body["items"]}
    assert feed_items == code_items == {h_ok}
    assert h_conflict not in feed_items and h_conflict not in code_items


def test_feed_and_code_endpoint_agree_on_min_year_window():
    _, h_conflict, h_ok = _window_fixture()
    st_feed, feed_body = asyncio.run(_api_get(
        "/api/feed?code=PGW001&all_versions=1&min_year=2026&limit=10"
    ))
    st_code, code_body = asyncio.run(_api_get(
        "/api/codes/PGW001?min_year=2026"
    ))
    assert st_feed == 200 and st_code == 200
    feed_items = {i["infohash"] for i in feed_body["items"]}
    code_items = {i["infohash"] for i in code_body["items"]}
    assert feed_items == code_items == {h_conflict, h_ok}

def test_javdb_source_order_prefers_latest_sample_and_cursor_detects_sample_change():
    sid = _source("javdb", "source-order", {"scope": "censored", "path": "/censored", "pages": 2})
    h_new, h_old = _code_hash("NEW-001"), _code_hash("OLD-002")
    repo.upsert_items([
        _item(h_new, "NEW-001"),
        _item(h_old, "OLD-002"),
    ], source_id=sid)
    with db.session() as conn:
        conn.execute(
            "INSERT INTO site_codes(code_key, source_id, site_rank, site_rank_at, "
            "site_rank_current, first_at) VALUES(?,?,?,?,?,?)",
            ("NEW001", sid, 5, 200, 1, 200),
        )
        conn.execute(
            "INSERT INTO site_codes(code_key, source_id, site_rank, site_rank_at, "
            "site_rank_current, first_at) VALUES(?,?,?,?,?,?)",
            ("OLD002", sid, 0, 100, 0, 100),
        )
    rows, total = repo.list_torrents(
        limit=10, source_id=sid, code_source_id=sid, sort="source_order", all_versions=True
    )
    assert total == 2 and [r["infohash"] for r in rows] == [h_new, h_old]

    base = f"/api/feed?source_id={sid}&sort=source_order&all_versions=1&limit=1"
    st, first = asyncio.run(_api_get(base))
    assert st == 200
    assert [i["infohash"] for i in first["items"]] == [h_new]
    cursor = first["next_cursor"]
    st_next, second = asyncio.run(_api_get(base + "&cursor=" + urllib.parse.quote(cursor)))
    assert st_next == 200
    assert [i["infohash"] for i in second["items"]] == [h_old]

    # A new completed sample changes the current rank snapshot; old cursor must be rejected.
    repo.touch_site_ranks([("NEW-001", 1), ("NXT-003", 0)], at=300, source_id=sid)
    st_stale, stale = asyncio.run(_api_get(base + "&cursor=" + urllib.parse.quote(cursor)))
    assert st_stale == 400, stale
    assert stale.get("code") == "cursor_invalid"


def test_days_window_has_frozen_inclusive_bounds_and_survives_appends():
    sid = _source("nyaa", "days-bound")
    now = int(time.time())
    anchor = now - 1000
    day = 86400
    points = {
        "h0": anchor,
        "h1": anchor - 100,
        "h2": anchor - 200,
        "h3": anchor - 7 * day,
        "h4": anchor + 1,
        "h5": anchor - 7 * day - 1,
    }
    hashes = {k: _code_hash("DAY-" + k) for k in points}
    repo.upsert_items([
        _item(hashes[k], f"DAY-{k}", published_at=ts)
        for k, ts in points.items()
    ], source_id=sid)

    base = (
        f"/api/feed?source_id={sid}&sort=published&all_versions=1&days=7"
        f"&window_anchor={anchor}&limit=2"
    )
    st1, p1 = asyncio.run(_api_get(base))
    assert st1 == 200 and p1["total"] == 4
    assert [i["infohash"] for i in p1["items"]] == [hashes["h0"], hashes["h1"]]
    cursor = p1["next_cursor"]
    st2, p2 = asyncio.run(_api_get(
        f"/api/feed?source_id={sid}&sort=published&all_versions=1&days=7"
        f"&limit=2&cursor={urllib.parse.quote(cursor)}"
    ))
    assert st2 == 200 and p2["total"] == 4
    assert [i["infohash"] for i in p2["items"]] == [hashes["h2"], hashes["h3"]]

    # Appending a record newer than the frozen anchor must not enter the window.
    h_new = _code_hash("DAY-NEW")
    repo.upsert_items([_item(h_new, "DAY-NEW", published_at=anchor + 200)], source_id=sid)
    st3, p3 = asyncio.run(_api_get(
        f"/api/feed?source_id={sid}&sort=published&all_versions=1&days=7"
        f"&limit=2&cursor={urllib.parse.quote(cursor)}"
    ))
    assert st3 == 200 and p3["total"] == 4
    assert [i["infohash"] for i in p3["items"]] == [hashes["h2"], hashes["h3"]]

def test_same_second_rank_swap_invalidates_source_order_and_javdb_added_cursors():
    sid = _source("javdb", "same-second", {"scope": "censored", "path": "/censored", "pages": 2})
    h_new, h_old = _code_hash("NEW-001"), _code_hash("OLD-002")
    repo.upsert_items([
        _item(h_new, "NEW-001"),
        _item(h_old, "OLD-002"),
    ], source_id=sid)
    repo.touch_site_ranks([("NEW-001", 0), ("OLD-002", 1)], at=500, source_id=sid)
    with db.session() as conn:
        v1 = int(conn.execute(
            "SELECT rank_sample_version FROM sources WHERE id=?", (sid,)
        ).fetchone()["rank_sample_version"])
    assert v1 >= 1

    order_base = f"/api/feed?source_id={sid}&sort=source_order&all_versions=1&limit=1"
    st, first = asyncio.run(_api_get(order_base))
    assert st == 200 and [i["infohash"] for i in first["items"]] == [h_new]
    order_cursor = first["next_cursor"]

    added_base = f"/api/feed?source_id={sid}&sort=added&all_versions=1&limit=1"
    st_add, first_add = asyncio.run(_api_get(added_base))
    assert st_add == 200 and [i["infohash"] for i in first_add["items"]] == [h_new]
    added_cursor = first_add["next_cursor"]

    # Same timestamp, swapped ranks: persistent version must still advance.
    repo.touch_site_ranks([("NEW-001", 1), ("OLD-002", 0)], at=500, source_id=sid)
    with db.session() as conn:
        v2 = int(conn.execute(
            "SELECT rank_sample_version FROM sources WHERE id=?", (sid,)
        ).fetchone()["rank_sample_version"])
    assert v2 == v1 + 1

    st_old, body = asyncio.run(_api_get(order_base + "&cursor=" + urllib.parse.quote(order_cursor)))
    assert st_old == 400 and body.get("code") == "cursor_invalid"
    st_old_add, body_add = asyncio.run(
        _api_get(added_base + "&cursor=" + urllib.parse.quote(added_cursor))
    )
    assert st_old_add == 400 and body_add.get("code") == "cursor_invalid"


def _javdb_detail_for(code: str) -> str:
    return (
        f'<html><body><h2 class="title">{code} synthetic</h2><div class="item">'
        f'<span class="size">5 GiB</span><time>2026-10-06T10:00:00+08:00</time>'
        f'<div class="magnet-name"><a href="magnet:?xt=urn:btih:{_code_hash(code)}">1080p</a>'
        f'</div></div></body></html>'
    )


def test_javdb_later_page_unknown_structure_rejected_but_explicit_empty_is_complete(monkeypatch):
    sid = _source("javdb", "page-state", {"scope": "censored", "path": "/censored", "pages": 2})
    repo.touch_site_ranks([("AAA-001", 0), ("BBB-002", 1)], at=100, source_id=sid)
    with db.session() as conn:
        before = [
            tuple(r)
            for r in conn.execute(
                "SELECT code_key, site_rank, site_rank_at, site_rank_current "
                "FROM site_codes ORDER BY code_key"
            ).fetchall()
        ]
        version_before = int(conn.execute(
            "SELECT rank_sample_version FROM sources WHERE id=?", (sid,)
        ).fetchone()["rank_sample_version"])

    page2_mode = {"mode": "unknown"}

    async def fake_get(url: str, **kwargs):
        if "/v/" in url:
            code = url.rsplit("/", 1)[-1]
            return _javdb_detail_for(code).encode(), "text/html", url
        page = int(url.rsplit("page=", 1)[-1])
        if page == 1:
            return _javdb_list_html(["CCC-003", "DDD-004"]).encode(), "text/html", url
        if page2_mode["mode"] == "unknown":
            return b"<html><body>unexpected login/layout</body></html>", "text/html", url
        return b'<html><body><div class="movie-list"></div></body></html>', "text/html", url

    monkeypatch.setattr(sites.net, "get", fake_get)
    sites_javdb._DETAIL_CACHE.clear()
    calls: list[object] = []

    def rank_cb(got, at=None):
        calls.append((got, at))
        return repo.touch_site_ranks(got, at, sid, "censored", "有碼")

    source = {"id": sid, "name": "page-state", "kind": "javdb",
              "params": {"scope": "censored", "path": "/censored", "pages": 2,
                         "max_details": 1}}
    with pytest.raises(RuntimeError):
        asyncio.run(sites.fetch("javdb", source, limit=10, rank_cb=rank_cb))
    assert calls == []
    with db.session() as conn:
        after = [
            tuple(r)
            for r in conn.execute(
                "SELECT code_key, site_rank, site_rank_at, site_rank_current "
                "FROM site_codes ORDER BY code_key"
            ).fetchall()
        ]
        version_after = int(conn.execute(
            "SELECT rank_sample_version FROM sources WHERE id=?", (sid,)
        ).fetchone()["rank_sample_version"])
    assert after == before and version_after == version_before

    # Later explicit empty page is a legal complete sample (page 1 only).
    page2_mode["mode"] = "empty"
    sites_javdb._DETAIL_CACHE.clear()
    calls.clear()
    items = asyncio.run(sites.fetch("javdb", source, limit=10, rank_cb=rank_cb))
    assert len(calls) == 1
    assert calls[0][0] == [("CCC-003", 0, calls[0][0][0][2]), ("DDD-004", 1, calls[0][0][1][2])]
    assert {i["code"] for i in items} <= {"CCC-003", "DDD-004"}
    with db.session() as conn:
        rows = {
            r["code_key"]: (int(r["site_rank"]), int(r["site_rank_current"]))
            for r in conn.execute(
                "SELECT code_key, site_rank, site_rank_current FROM site_codes"
            )
        }
        version_after_empty = int(conn.execute(
            "SELECT rank_sample_version FROM sources WHERE id=?", (sid,)
        ).fetchone()["rank_sample_version"])
    assert rows["CCC003"] == (0, 1) and rows["DDD004"] == (1, 1)
    assert rows["AAA001"][1] == 0 and rows["BBB002"][1] == 0
    assert version_after_empty == version_before + 1

def test_javdb_explicit_first_screen_empty_commits_zero_snapshot_and_invalidates_cursors(monkeypatch):
    sid = _source("javdb", "first-empty",
                  {"scope": "censored", "path": "/censored", "pages": 2})
    h_new, h_old = _code_hash("NEW-001"), _code_hash("OLD-002")
    repo.upsert_items([
        _item(h_new, "NEW-001"),
        _item(h_old, "OLD-002"),
    ], source_id=sid)
    repo.touch_site_ranks([("NEW-001", 0), ("OLD-002", 1)], at=100, source_id=sid)
    with db.session() as conn:
        v1 = int(conn.execute(
            "SELECT rank_sample_version FROM sources WHERE id=?", (sid,)
        ).fetchone()["rank_sample_version"])

    order_base = f"/api/feed?source_id={sid}&sort=source_order&all_versions=1&limit=1"
    st_order, first_order = asyncio.run(_api_get(order_base))
    assert st_order == 200 and [i["infohash"] for i in first_order["items"]] == [h_new]
    order_cursor = first_order["next_cursor"]
    added_base = f"/api/feed?source_id={sid}&sort=added&all_versions=1&limit=1"
    st_added, first_added = asyncio.run(_api_get(added_base))
    assert st_added == 200 and [i["infohash"] for i in first_added["items"]] == [h_new]
    added_cursor = first_added["next_cursor"]

    list_requests: list[str] = []

    async def fake_get(url: str, **kwargs):
        assert "/v/" not in url
        list_requests.append(url)
        return b'<html><body><div class="movie-list"></div></body></html>', "text/html", url

    monkeypatch.setattr(sites.net, "get", fake_get)
    sites_javdb._DETAIL_CACHE.clear()
    calls: list[tuple[list, object]] = []

    def rank_cb(got, at=None):
        calls.append((list(got), at))
        return repo.touch_site_ranks(got, at, sid, "censored", "有碼")

    source = {"id": sid, "name": "first-empty", "kind": "javdb",
              "params": {"scope": "censored", "path": "/censored", "pages": 2,
                         "max_details": 1}}
    stats: dict = {}
    items = asyncio.run(sites.fetch(
        "javdb", source, limit=10, rank_cb=rank_cb, stats_out=stats
    ))
    assert items == []
    assert len(list_requests) == 1
    assert stats.get("list_empty") == 1
    assert len(calls) == 1 and calls[0][0] == []
    with db.session() as conn:
        rows = {
            r["code_key"]: (int(r["site_rank"]), int(r["site_rank_at"]),
                            int(r["site_rank_current"]))
            for r in conn.execute(
                "SELECT code_key, site_rank, site_rank_at, site_rank_current "
                "FROM site_codes WHERE source_id=?", (sid,)
            )
        }
        v2 = int(conn.execute(
            "SELECT rank_sample_version FROM sources WHERE id=?", (sid,)
        ).fetchone()["rank_sample_version"])
    # Explicit empty first screen is a completed 0-item snapshot: old current
    # ranks become historical, rank/rank_at evidence stays, version advances.
    assert rows["NEW001"] == (0, 100, 0) and rows["OLD002"] == (1, 100, 0)
    assert v2 == v1 + 1

    st_old_order, body_order = asyncio.run(
        _api_get(order_base + "&cursor=" + urllib.parse.quote(order_cursor))
    )
    assert st_old_order == 400 and body_order.get("code") == "cursor_invalid"
    st_old_added, body_added = asyncio.run(
        _api_get(added_base + "&cursor=" + urllib.parse.quote(added_cursor))
    )
    assert st_old_added == 400 and body_added.get("code") == "cursor_invalid"
    # Historical rows remain visible (with historical state) on a fresh load.
    st_fresh, fresh = asyncio.run(_api_get(
        f"/api/feed?source_id={sid}&sort=source_order&all_versions=1&limit=10"
    ))
    assert st_fresh == 200
    assert {i["infohash"] for i in fresh["items"]} == {h_new, h_old}
    assert all(i["site_rank_state"] == "historical" for i in fresh["items"])


def test_javdb_first_page_skeleton_unknown_keeps_snapshot_but_explicit_empty_marker_commits(monkeypatch):
    sid = _source("javdb", "skeleton-state",
                  {"scope": "censored", "path": "/censored", "pages": 2})
    h = _code_hash("AAA-001")
    repo.upsert_items([_item(h, "AAA-001")], source_id=sid)
    repo.touch_site_ranks([("AAA-001", 0)], at=100, source_id=sid)
    with db.session() as conn:
        before = [
            tuple(r)
            for r in conn.execute(
                "SELECT code_key, site_rank, site_rank_at, site_rank_current "
                "FROM site_codes WHERE source_id=? ORDER BY code_key", (sid,)
            ).fetchall()
        ]
        version_before = int(conn.execute(
            "SELECT rank_sample_version FROM sources WHERE id=?", (sid,)
        ).fetchone()["rank_sample_version"])

    mode = {"html": '<html><body><div class="movie-list"><div class="skeleton"></div></div></body></html>'}

    async def fake_get(url: str, **kwargs):
        assert "/v/" not in url
        return mode["html"].encode(), "text/html", url

    monkeypatch.setattr(sites.net, "get", fake_get)
    sites_javdb._DETAIL_CACHE.clear()
    calls: list[list] = []

    def rank_cb(got, at=None):
        calls.append(list(got))
        return repo.touch_site_ranks(got, at, sid, "censored", "有碼")

    source = {"id": sid, "name": "skeleton-state", "kind": "javdb",
              "params": {"scope": "censored", "path": "/censored", "pages": 2,
                         "max_details": 1}}
    with pytest.raises(RuntimeError):
        asyncio.run(sites.fetch("javdb", source, limit=10, rank_cb=rank_cb))
    assert calls == []
    with db.session() as conn:
        after_unknown = [
            tuple(r)
            for r in conn.execute(
                "SELECT code_key, site_rank, site_rank_at, site_rank_current "
                "FROM site_codes WHERE source_id=? ORDER BY code_key", (sid,)
            ).fetchall()
        ]
        version_unknown = int(conn.execute(
            "SELECT rank_sample_version FROM sources WHERE id=?", (sid,)
        ).fetchone()["rank_sample_version"])
    assert after_unknown == before and version_unknown == version_before

    # Explicit empty-state text is still a legal completed sample.
    mode["html"] = '<html><body><div class="movie-list">暫無資料</div></body></html>'
    sites_javdb._DETAIL_CACHE.clear()
    calls.clear()
    items = asyncio.run(sites.fetch("javdb", source, limit=10, rank_cb=rank_cb))
    assert items == [] and calls == [[]]
    with db.session() as conn:
        row = conn.execute(
            "SELECT site_rank, site_rank_at, site_rank_current FROM site_codes "
            "WHERE source_id=? AND code_key='AAA001'", (sid,)
        ).fetchone()
        version_empty = int(conn.execute(
            "SELECT rank_sample_version FROM sources WHERE id=?", (sid,)
        ).fetchone()["rank_sample_version"])
    assert (int(row["site_rank"]), int(row["site_rank_at"]), int(row["site_rank_current"])) == (0, 100, 0)
    assert version_empty == version_before + 1

def test_javdb_later_and_first_page_boxes_without_valid_identity_are_unknown(monkeypatch):
    sid = _source("javdb", "dirty-boxes",
                  {"scope": "censored", "path": "/censored", "pages": 2})
    h = _code_hash("AAA-001")
    repo.upsert_items([_item(h, "AAA-001")], source_id=sid)
    repo.touch_site_ranks([("AAA-001", 0)], at=100, source_id=sid)
    with db.session() as conn:
        before = [
            tuple(r)
            for r in conn.execute(
                "SELECT code_key, site_rank, site_rank_at, site_rank_current "
                "FROM site_codes WHERE source_id=? ORDER BY code_key", (sid,)
            ).fetchall()
        ]
        version_before = int(conn.execute(
            "SELECT rank_sample_version FROM sources WHERE id=?", (sid,)
        ).fetchone()["rank_sample_version"])

    dirty_boxes = (
        '<div class="movie-list">'
        '<a class="box"></a>'
        '<a class="box" href="/v/NOCODE"><div class="video-title"><strong>???</strong></div></a>'
        '<a class="box" href="https://example.invalid/not-v"><div class="video-title"><strong>BBB-002</strong></div></a>'
        '</div>'
    )
    mode = {"page1": "valid", "page2": "dirty"}

    async def fake_get(url: str, **kwargs):
        if "/v/" in url:
            code = url.rsplit("/", 1)[-1]
            return _javdb_detail_for(code).encode(), "text/html", url
        page = int(url.rsplit("page=", 1)[-1])
        if page == 1:
            if mode["page1"] == "dirty":
                return f"<html><body>{dirty_boxes}</body></html>".encode(), "text/html", url
            return _javdb_list_html(["CCC-003"]).encode(), "text/html", url
        if mode["page2"] == "dirty":
            return f"<html><body>{dirty_boxes}</body></html>".encode(), "text/html", url
        return _javdb_list_html(["DDD-004"]).encode(), "text/html", url

    monkeypatch.setattr(sites.net, "get", fake_get)
    sites_javdb._DETAIL_CACHE.clear()
    calls: list[object] = []

    def rank_cb(got, at=None):
        calls.append((list(got), at))
        return repo.touch_site_ranks(got, at, sid, "censored", "有碼")

    source = {"id": sid, "name": "dirty-boxes", "kind": "javdb",
              "params": {"scope": "censored", "path": "/censored", "pages": 2,
                         "max_details": 1}}
    # Later page has a.box nodes but no valid /v/ link + identifiable code.
    with pytest.raises(RuntimeError):
        asyncio.run(sites.fetch("javdb", source, limit=10, rank_cb=rank_cb))
    assert calls == []
    with db.session() as conn:
        after = [
            tuple(r)
            for r in conn.execute(
                "SELECT code_key, site_rank, site_rank_at, site_rank_current "
                "FROM site_codes WHERE source_id=? ORDER BY code_key", (sid,)
            ).fetchall()
        ]
        version_after = int(conn.execute(
            "SELECT rank_sample_version FROM sources WHERE id=?", (sid,)
        ).fetchone()["rank_sample_version"])
    assert after == before and version_after == version_before

    # First page all-dirty boxes are also unknown, never an explicit empty.
    mode["page1"] = "dirty"
    sites_javdb._DETAIL_CACHE.clear()
    with pytest.raises(RuntimeError):
        asyncio.run(sites.fetch("javdb", source, limit=10, rank_cb=rank_cb))
    assert calls == []
    with db.session() as conn:
        after_first = [
            tuple(r)
            for r in conn.execute(
                "SELECT code_key, site_rank, site_rank_at, site_rank_current "
                "FROM site_codes WHERE source_id=? ORDER BY code_key", (sid,)
            ).fetchall()
        ]
        version_first = int(conn.execute(
            "SELECT rank_sample_version FROM sources WHERE id=?", (sid,)
        ).fetchone()["rank_sample_version"])
    assert after_first == before and version_first == version_before


def test_single_source_pagination_plan_uses_normalized_index_and_batch_versions(monkeypatch):
    sid = _source("javdb", "plan-perf",
                  {"scope": "censored", "path": "/censored", "pages": 2})
    hashes = {}
    items = []
    for i in range(40):
        code = f"PLN-{100 + i}"
        h = _code_hash(code)
        hashes[code] = h
        items.append(_item(h, code))
    repo.upsert_items(items, source_id=sid)
    with db.session() as conn:
        # Enough historical site rows that a full source scan is visible.
        conn.executemany(
            "INSERT OR IGNORE INTO site_codes(code_key,source_id,site_rank,site_rank_at,"
            "site_rank_current,first_at,release_at) VALUES(?,?,?,?,?,?,?)",
            [(f"OLDH{i:04d}", sid, None, None, 0, 1000, 123456) for i in range(1200)],
        )
        conn.executemany(
            "INSERT OR IGNORE INTO site_codes(code_key,source_id,site_rank,site_rank_at,"
            "site_rank_current,first_at,release_at) VALUES(?,?,?,?,?,?,?)",
            [(f"PLN{100 + i}", sid, i, 1700000000 + i, 1, 1000, 1710000000)
             for i in range(40)],
        )
        indexes = {
            r["name"] for r in conn.execute("PRAGMA index_list(site_codes)")
        }
        si_indexes = {
            r["name"] for r in conn.execute("PRAGMA index_list(source_items)")
        }
    # Persistent expression indexes on Python UDFs are forbidden: older images
    # cannot write them.  Only ordinary indexes may remain.
    assert "idx_sc_source_norm" not in indexes
    assert "idx_si_source_code_norm" not in si_indexes

    captured: list[str] = []
    orig_connect = db.connect

    def traced_connect():
        conn = orig_connect()
        conn.set_trace_callback(
            lambda sql: captured.append(sql) if sql.lstrip().upper().startswith("SELECT") else None
        )
        return conn

    monkeypatch.setattr(db, "connect", traced_connect)

    repo.list_torrents(limit=20, source_id=sid, code_source_id=sid,
                       all_versions=True, sort="source_order")
    count_sql = next(q for q in captured if q.lstrip().startswith("SELECT COUNT(*)"))
    row_sql = next(q for q in captured if q.lstrip().startswith("SELECT t2.")
                   and "site_codes sc" in q)
    # Plain source count needs no site_codes/rating joins.
    assert "site_codes" not in count_sql and "code_ratings" not in count_sql
    # One indexed canonical site_codes lookup, not a full source scan.
    assert row_sql.count("FROM site_codes sc") == 1
    assert "MATERIALIZE wrel" not in row_sql
    conn = orig_connect()
    plan = [tuple(r) for r in conn.execute("EXPLAIN QUERY PLAN " + row_sql)]
    plan_text = "\n".join(str(r) for r in plan)
    assert "idx_sc_source" in plan_text
    assert "SCAN site_codes" not in plan_text and "SCAN sc" not in plan_text
    conn.close()

    # min_year count uses the same indexed canonical join once (no second wrel scan).
    captured.clear()
    repo.list_torrents(limit=20, source_id=sid, code_source_id=sid,
                       all_versions=True, sort="source_order", min_year=2025,
                       count_only=True)
    min_count_sql = next(q for q in captured if q.lstrip().startswith("SELECT COUNT(*)"))
    assert min_count_sql.count("FROM site_codes sc") == 1
    assert "MATERIALIZE wrel" not in min_count_sql
    conn = orig_connect()
    min_plan = "\n".join(str(tuple(r)) for r in conn.execute(
        "EXPLAIN QUERY PLAN " + min_count_sql
    ))
    assert "idx_sc_source" in min_plan
    assert "SCAN site_codes" not in min_plan and "SCAN sc" not in min_plan
    conn.close()

    # Batch versions only touch the requested keys via the normalized index.
    captured.clear()
    batch = ["PLN100", "PLN101", "PLN102"]
    out = repo.versions_for_codes(batch, source_id=sid)
    assert all(len(out[k]) == 1 for k in batch)
    version_sql = next(q for q in captured if "FROM torrents t" in q
                       and "_source_code_norm" in q)
    assert "FROM site_codes sc" in version_sql
    assert "AND suk_code_key(sc.code_key) IN ('PLN100','PLN101','PLN102')" in version_sql
    assert "MATERIALIZE wrel" not in version_sql
    conn = orig_connect()
    vplan = "\n".join(str(tuple(r)) for r in conn.execute(
        "EXPLAIN QUERY PLAN " + version_sql
    ))
    assert "idx_sc_source" in vplan
    assert "SCAN site_codes" not in vplan and "SCAN sc" not in vplan
    conn.close()

def test_javdb_later_page_v_links_without_detail_id_are_unknown_and_not_ranked(monkeypatch):
    sid = _source("javdb", "no-detail-id",
                  {"scope": "censored", "path": "/censored", "pages": 2})
    h = _code_hash("AAA-001")
    repo.upsert_items([_item(h, "AAA-001")], source_id=sid)
    repo.touch_site_ranks([("AAA-001", 0)], at=100, source_id=sid)
    with db.session() as conn:
        before = [
            tuple(r)
            for r in conn.execute(
                "SELECT code_key, site_rank, site_rank_at, site_rank_current "
                "FROM site_codes WHERE source_id=? ORDER BY code_key", (sid,)
            ).fetchall()
        ]
        version_before = int(conn.execute(
            "SELECT rank_sample_version FROM sources WHERE id=?", (sid,)
        ).fetchone()["rank_sample_version"])

    bad_box = (
        '<a href="/v/" class="box"><div class="video-title"><strong>DDD-004</strong> '
        'synthetic</div><div class="meta">2026-10-06</div></a>'
    )
    good_box = _javdb_box("EEE-005")
    mode = {"page2": "bad_only"}

    async def fake_get(url: str, **kwargs):
        if "/v/" in url and not url.rstrip("/").endswith("/v"):
            code = url.rsplit("/", 1)[-1]
            return _javdb_detail_for(code).encode(), "text/html", url
        page = int(url.rsplit("page=", 1)[-1])
        if page == 1:
            return _javdb_list_html(["CCC-003"]).encode(), "text/html", url
        if mode["page2"] == "bad_only":
            return f'<html><body><div class="movie-list">{bad_box}</div></body></html>'.encode(), "text/html", url
        return f'<html><body><div class="movie-list">{bad_box}{good_box}</div></body></html>'.encode(), "text/html", url

    monkeypatch.setattr(sites.net, "get", fake_get)
    sites_javdb._DETAIL_CACHE.clear()
    calls: list[object] = []

    def rank_cb(got, at=None):
        calls.append((list(got), at))
        return repo.touch_site_ranks(got, at, sid, "censored", "有碼")

    source = {"id": sid, "name": "no-detail-id", "kind": "javdb",
              "params": {"scope": "censored", "path": "/censored", "pages": 2,
                         "max_details": 1}}
    with pytest.raises(RuntimeError):
        asyncio.run(sites.fetch("javdb", source, limit=10, rank_cb=rank_cb))
    assert calls == []
    with db.session() as conn:
        after = [
            tuple(r)
            for r in conn.execute(
                "SELECT code_key, site_rank, site_rank_at, site_rank_current "
                "FROM site_codes WHERE source_id=? ORDER BY code_key", (sid,)
            ).fetchall()
        ]
        version_after = int(conn.execute(
            "SELECT rank_sample_version FROM sources WHERE id=?", (sid,)
        ).fetchone()["rank_sample_version"])
    assert after == before and version_after == version_before

    # Mixed later page: one valid box keeps the page legal, but the /v/ box
    # without a detail id must not enter ranks or samples.
    mode["page2"] = "mixed"
    sites_javdb._DETAIL_CACHE.clear()
    calls.clear()
    items = asyncio.run(sites.fetch("javdb", source, limit=10, rank_cb=rank_cb))
    assert len(calls) == 1
    ranks = calls[0][0]
    assert {code for code, _rank, _rel in ranks} == {"CCC-003", "EEE-005"}
    assert "DDD-004" not in {item["code"] for item in items}
    assert "DDD-004" not in {item["detail_key"] for item in items}

def test_javdb_empty_detail_path_with_query_or_fragment_is_unknown(monkeypatch):
    sid = _source("javdb", "fake-detail-path",
                  {"scope": "censored", "path": "/censored", "pages": 2})
    h = _code_hash("AAA-001")
    repo.upsert_items([_item(h, "AAA-001")], source_id=sid)
    repo.touch_site_ranks([("AAA-001", 0)], at=100, source_id=sid)
    with db.session() as conn:
        before = [
            tuple(r)
            for r in conn.execute(
                "SELECT code_key, site_rank, site_rank_at, site_rank_current "
                "FROM site_codes WHERE source_id=? ORDER BY code_key", (sid,)
            ).fetchall()
        ]
        version_before = int(conn.execute(
            "SELECT rank_sample_version FROM sources WHERE id=?", (sid,)
        ).fetchone()["rank_sample_version"])

    fake_boxes = (
        '<div class="movie-list">'
        '<a href="/v/?next=/v/DDD-004" class="box"><div class="video-title">'
        '<strong>DDD-004</strong> synthetic</div><div class="meta">2026-10-06</div></a>'
        '<a href="/v/#/v/EEE-005" class="box"><div class="video-title">'
        '<strong>EEE-005</strong> synthetic</div><div class="meta">2026-10-06</div></a>'
        '<a href="https://javdb.com/v/?redirect=/v/FFF-006" class="box"><div class="video-title">'
        '<strong>FFF-006</strong> synthetic</div><div class="meta">2026-10-06</div></a>'
        '</div>'
    )

    async def fake_get(url: str, **kwargs):
        if "/v/" in url:
            code = url.rsplit("/", 1)[-1]
            return _javdb_detail_for(code).encode(), "text/html", url
        page = int(url.rsplit("page=", 1)[-1])
        if page == 1:
            return _javdb_list_html(["CCC-003"]).encode(), "text/html", url
        return f"<html><body>{fake_boxes}</body></html>".encode(), "text/html", url

    monkeypatch.setattr(sites.net, "get", fake_get)
    sites_javdb._DETAIL_CACHE.clear()
    calls: list[object] = []

    def rank_cb(got, at=None):
        calls.append((list(got), at))
        return repo.touch_site_ranks(got, at, sid, "censored", "有碼")

    source = {"id": sid, "name": "fake-detail-path", "kind": "javdb",
              "params": {"scope": "censored", "path": "/censored", "pages": 2,
                         "max_details": 1}}
    with pytest.raises(RuntimeError):
        asyncio.run(sites.fetch("javdb", source, limit=10, rank_cb=rank_cb))
    assert calls == []
    with db.session() as conn:
        after = [
            tuple(r)
            for r in conn.execute(
                "SELECT code_key, site_rank, site_rank_at, site_rank_current "
                "FROM site_codes WHERE source_id=? ORDER BY code_key", (sid,)
            ).fetchall()
        ]
        version_after = int(conn.execute(
            "SELECT rank_sample_version FROM sources WHERE id=?", (sid,)
        ).fetchone()["rank_sample_version"])
    assert after == before and version_after == version_before


def test_javdb_detail_path_accepts_relative_absolute_and_normal_query(monkeypatch):
    sid = _source("javdb", "detail-path-positive",
                  {"scope": "censored", "path": "/censored", "pages": 1})
    valid = {
        "REL1": "REL-001",
        "ABS2": "ABS-002",
        "QRY3": "QRY-003",
        "ABSQ4": "ABS-004",
    }
    boxes = "".join(
        f'<a href="{href}" class="box"><div class="video-title"><strong>{code}</strong> '
        f'synthetic</div><div class="meta">2026-10-06</div></a>'
        for href, code in (
            ("/v/REL1", "REL-001"),
            ("https://javdb.com/v/ABS2", "ABS-002"),
            ("/v/QRY3?from=list", "QRY-003"),
            ("https://javdb.com/v/ABSQ4?foo=bar#frag", "ABS-004"),
            ("/v/?next=/v/BAD-005", "BAD-005"),
            ("/v/#/v/BAD-006", "BAD-006"),
            ("https://javdb.com/v/?next=/v/BAD-007", "BAD-007"),
        )
    )
    list_html = f'<html><body><div class="movie-list">{boxes}</div></body></html>'

    async def fake_get(url: str, **kwargs):
        if "/v/" in url:
            path_id = urllib.parse.urlsplit(url).path.rsplit("/", 1)[-1]
            code = valid.get(path_id)
            assert code is not None, url
            return _javdb_detail_for(code).encode(), "text/html", url
        return list_html.encode(), "text/html", url

    monkeypatch.setattr(sites.net, "get", fake_get)
    sites_javdb._DETAIL_CACHE.clear()
    ranks: list[tuple[str, int, int | None]] = []
    items = asyncio.run(sites.fetch(
        "javdb",
        {"id": sid, "name": "detail-path-positive", "kind": "javdb",
         "params": {"scope": "censored", "path": "/censored", "pages": 1}},
        limit=20,
        rank_cb=lambda pairs, at=None: ranks.extend(pairs),
    ))
    assert {item["code"] for item in items} == set(valid.values())
    assert {item["detail_key"] for item in items} == set(valid)
    assert {code for code, _rank, _rel in ranks} == set(valid.values())
    by_code = {item["code"]: item for item in items}
    assert by_code["REL-001"]["view_url"] == "https://javdb.com/v/REL1"
    assert by_code["ABS-002"]["view_url"] == "https://javdb.com/v/ABS2"
    assert by_code["QRY-003"]["view_url"] == "https://javdb.com/v/QRY3?from=list"
    assert by_code["ABS-004"]["view_url"] == "https://javdb.com/v/ABSQ4?foo=bar#frag"

