"""JavBus / Sukebei / JavDB time evidence regressions (phase 1).

Synthetic data only; no network, production DB, or credentials.
"""
from __future__ import annotations

import asyncio
import calendar
import sqlite3
import time
from datetime import datetime
from typing import Any, Iterator
from zoneinfo import ZoneInfo

import httpx
import pytest

from app import config, db, feed, repo, settings_store, sites, sites_javbus, sites_javdb
from app.main import app

GIB = 1024**3
TZ = ZoneInfo("Asia/Shanghai")
UTC = ZoneInfo("UTC")


def _ts(year: int, month: int, day: int, hour: int = 0, minute: int = 0,
        second: int = 0, tz: ZoneInfo = TZ) -> int:
    return int(datetime(year, month, day, hour, minute, second, tzinfo=tz).timestamp())


class _Env:
    def __init__(self) -> None:
        self.source_ids: list[int] = []
        self.hashes: list[str] = []

    def source(self, kind: str, label: str) -> int:
        with db.session() as conn:
            sid = int(conn.execute(
                "INSERT INTO sources(name,url,enabled,kind,params,created_at) VALUES(?,?,?,?,?,?)",
                (f"{kind}-{label}-{time.time_ns()}", f"https://example.invalid/{kind}/{label}",
                 1, kind, "{}", int(time.time())),
            ).lastrowid)
        self.source_ids.append(sid)
        return sid

    def upsert(self, items: list[dict[str, Any]], source_id: int) -> list[str]:
        self.hashes.extend(str(it["infohash"]) for it in items)
        return repo.upsert_items(items, source_id=source_id)


@pytest.fixture
def env() -> Iterator[_Env]:
    db.init_db()
    e = _Env()
    yield e
    with db.session() as conn:
        for sid in e.source_ids:
            conn.execute("DELETE FROM source_items WHERE source_id=?", (sid,))
            conn.execute("DELETE FROM site_codes WHERE source_id=?", (sid,))
        for infohash in dict.fromkeys(e.hashes):
            conn.execute("DELETE FROM torrents WHERE infohash=?", (infohash,))
        for sid in e.source_ids:
            conn.execute("DELETE FROM sources WHERE id=?", (sid,))


def _item(h: str, code: str, **extra: Any) -> dict[str, Any]:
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


def _call(method: str, path: str, **kwargs: Any) -> httpx.Response:
    async def run() -> httpx.Response:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://suk.test") as client:
            return await client.request(method, path, **kwargs)
    return asyncio.run(run())


def _javbus_share_item(h: str, code: str, raw: str, **extra: Any) -> dict[str, Any]:
    ts, prec, status = sites_javbus._parse_share_time(raw, {})
    assert status == "ok" and ts is not None
    return _item(
        h, code, torrent_posted_at=0, source_published_at=ts,
        time_kind="source_published", time_precision=prec,
        time_source="javbus_share_date", time_raw=raw, **extra,
    )


def test_javbus_time_compatible_precision_and_shanghai_day() -> None:
    day = _ts(2026, 10, 6)
    precise = _ts(2026, 10, 6, 10, 0, 30)
    minute = _ts(2026, 10, 6, 10, 0)
    assert repo.time_compatible(day, "day", "javbus_share_date", precise, "second", "javbus_share_date")
    assert not repo.time_compatible(
        day, "day", "javbus_share_date", _ts(2026, 10, 7, 10, 0), "second", "javbus_share_date"
    )
    # 2026-10-06 Shanghai midnight is 2026-10-05 16:00 UTC; using UTC would wrongly reject same day.
    assert repo.time_compatible(
        minute, "minute", "javbus_share_date", minute + 30, "second", "javbus_share_date"
    )
    assert not repo.time_compatible(
        minute, "minute", "javbus_share_date", minute + 60, "second", "javbus_share_date"
    )
    assert repo.time_compatible(
        minute, "minute", "javbus_share_date", minute, "minute", "javbus_share_date"
    )
    assert not repo.time_compatible(
        precise, "second", "javbus_share_date", precise + 1, "second", "javbus_share_date"
    )


def test_javbus_parse_share_time_raw_inputs_keep_precision() -> None:
    cases = [
        ("2026-10-06", _ts(2026, 10, 6), "day"),
        ("2026-10-06 10:30", _ts(2026, 10, 6, 10, 30), "minute"),
        ("2026-10-06 10:30:45", _ts(2026, 10, 6, 10, 30, 45), "second"),
        ("2026-10-06T10:30+08:00", _ts(2026, 10, 6, 10, 30), "minute"),
        ("2026-10-06T02:30:45Z", _ts(2026, 10, 6, 2, 30, 45, UTC), "second"),
        ("2026-10-07T00:00:00+08:00", _ts(2026, 10, 7), "second"),
    ]
    for raw, expected, precision in cases:
        stats: dict[str, Any] = {}
        ts, prec, status = sites_javbus._parse_share_time(raw, stats)
        assert (ts, prec, status) == (expected, precision, "ok"), raw
        assert stats.get(f"javbus_time_{precision}") == 1


def test_javbus_write_merge_refines_precision_and_keeps_conflicts(env: _Env) -> None:
    sid = env.source("javbus", "merge")
    h = "e1" * 20
    day_item = _javbus_share_item(h, "JBT-001", "2026-10-06")
    env.upsert([day_item], sid)
    with db.session() as conn:
        first_at = conn.execute(
            "SELECT first_at FROM source_items WHERE source_id=? AND infohash=?", (sid, h)
        ).fetchone()["first_at"]
    # Repeated day observation stays stable (same day in Asia/Shanghai).
    env.upsert([day_item], sid)
    with db.session() as conn:
        si = dict(conn.execute(
            "SELECT first_at, posted_at, time_kind, time_precision, time_source, time_conflict, time_raw "
            "FROM source_items WHERE source_id=? AND infohash=?", (sid, h)
        ).fetchone())
    assert si == {
        "first_at": first_at, "posted_at": _ts(2026, 10, 6),
        "time_kind": "source_published", "time_precision": "day",
        "time_source": "javbus_share_date", "time_conflict": 0, "time_raw": "2026-10-06",
    }
    # Same-day minute then second refine without conflict.
    env.upsert([_javbus_share_item(h, "JBT-001", "2026-10-06 10:30")], sid)
    with db.session() as conn:
        si = dict(conn.execute(
            "SELECT posted_at, time_precision, time_conflict, time_raw FROM source_items "
            "WHERE source_id=? AND infohash=?", (sid, h)
        ).fetchone())
    assert si["posted_at"] == _ts(2026, 10, 6, 10, 30)
    assert si["time_precision"] == "minute" and si["time_conflict"] == 0
    assert si["time_raw"] == "2026-10-06 10:30"
    env.upsert([_javbus_share_item(h, "JBT-001", "2026-10-06 10:30:45")], sid)
    with db.session() as conn:
        si = dict(conn.execute(
            "SELECT posted_at, time_precision, time_conflict, time_raw FROM source_items "
            "WHERE source_id=? AND infohash=?", (sid, h)
        ).fetchone())
    assert si["posted_at"] == _ts(2026, 10, 6, 10, 30, 45)
    assert si["time_precision"] == "second" and si["time_conflict"] == 0
    # Different minute is incompatible; keep the first observation and both raw values.
    env.upsert([_javbus_share_item(h, "JBT-001", "2026-10-06 10:31")], sid)
    with db.session() as conn:
        si = dict(conn.execute(
            "SELECT posted_at, time_precision, time_conflict, time_raw FROM source_items "
            "WHERE source_id=? AND infohash=?", (sid, h)
        ).fetchone())
    assert si["posted_at"] == _ts(2026, 10, 6, 10, 30, 45)
    assert si["time_precision"] == "second" and si["time_conflict"] == 1
    assert "2026-10-06 10:30:45" in si["time_raw"] and "2026-10-06 10:31" in si["time_raw"]
    assert "|" in si["time_raw"]


def test_javbus_day_dto_single_and_folded_dates_use_shanghai(env: _Env) -> None:
    sid = env.source("javbus", "dto")
    h1, h2 = "e2" * 20, "e3" * 20
    code = "JBD-001"
    day_item = _javbus_share_item(h1, code, "2026-10-06")
    day_item2 = _javbus_share_item(h2, code, "2026-10-06", size_bytes=6 * GIB)
    env.upsert([day_item, day_item2], sid)
    day_ts = _ts(2026, 10, 6)

    single = _call(
        "GET", f"/api/feed?source_id={sid}&sort=date&all_versions=1&limit=10"
    ).json()
    rows = [r for r in single["items"] if r["infohash"] in {h1, h2}]
    assert len(rows) == 2
    for row in rows:
        assert row["time_kind"] == "source_published"
        assert row["time_precision"] == "day"
        assert row["time_source"] == "javbus_share_date"
        assert row["source_published_at"] == day_ts
        assert row["torrent_posted_at"] is None  # shareDate is not a torrent posted timestamp
        assert row["posted_at"] == day_ts
        assert row["time_is_proxy"] is False
        assert row["time_date"] == "2026-10-06"
        assert row["time_tz"] == "Asia/Shanghai"
        assert row["time_conflict"] is False

    folded = _call("GET", f"/api/feed?source_id={sid}&sort=date&limit=10").json()
    card = next(r for r in folded["items"] if r["code_key"] == "JBD001")
    assert card["group_time_at"] == day_ts
    assert card["group_time_kind"] == "source_published"
    assert card["group_time_precision"] == "day"
    assert card["group_time_date"] == "2026-10-06"
    assert card["group_time_tz"] == "Asia/Shanghai"

    # Global fallback for a JavBus-only hash keeps labelled share time (not proxy).
    global_body = _call("GET", "/api/feed?code=JBD001&all_versions=1&limit=10").json()
    grows = [r for r in global_body["items"] if r["infohash"] in {h1, h2}]
    assert len(grows) == 2
    for row in grows:
        assert row["time_kind"] == "source_published"
        assert row["time_precision"] == "day"
        assert row["time_source"] == "javbus_share_date"
        assert row["source_published_at"] == day_ts
        assert row["torrent_posted_at"] is None
        assert row["time_is_proxy"] is False
        assert row["time_date"] == "2026-10-06"
        assert row["time_tz"] == "Asia/Shanghai"

    global_folded = _call("GET", "/api/feed?code=JBD001&sort=date&limit=10").json()
    gcard = next(r for r in global_folded["items"] if r["code_key"] == "JBD001")
    assert gcard["group_time_at"] == day_ts
    assert gcard["group_time_precision"] == "day"
    assert gcard["group_time_date"] == "2026-10-06"
    assert gcard["group_time_tz"] == "Asia/Shanghai"


def test_javbus_window_filters_use_shanghai_calendar_boundary(env: _Env) -> None:
    sid = env.source("javbus", "window")
    h = "e4" * 20
    release = _ts(2026, 1, 1)
    item = _javbus_share_item(
        h, "JBW-001", "2026-01-01", published_at=release, site_release_at=release
    )
    env.upsert([item], sid)
    with db.session() as conn:
        sc = conn.execute(
            "SELECT release_at FROM site_codes WHERE code_key=? AND source_id=?",
            ("JBW001", sid),
        ).fetchone()
    assert sc is not None and int(sc["release_at"]) == release
    rows, total = repo.list_torrents(
        limit=10, source_id=sid, sort="date", all_versions=True, min_year=2026
    )
    assert total == 1 and rows[0]["infohash"] == h
    anchor = _ts(2026, 1, 2)
    rows, total = repo.list_torrents(
        limit=10, source_id=sid, sort="published", all_versions=True,
        days=1, window_anchor=anchor,
    )
    assert total == 1 and rows[0]["infohash"] == h


def test_sukebei_rss_explicit_utc_midnight_keeps_second_precision(env: _Env) -> None:
    xml = """<?xml version="1.0" encoding="utf-8"?>
<rss version="2.0" xmlns:nyaa="https://sukebei.nyaa.si/xmlns/nyaa"><channel>
<item>
  <title>Synthetic midnight</title>
  <guid>https://sukebei.nyaa.si/view/1</guid>
  <pubDate>Sat, 07 Nov 2026 00:00:00 +0000</pubDate>
  <nyaa:infoHash>1111111111111111111111111111111111111111</nyaa:infoHash>
  <nyaa:size>1 GiB</nyaa:size>
</item></channel></rss>"""
    items = feed.parse_rss(xml)
    assert len(items) == 1
    it = items[0]
    expected = calendar.timegm((2026, 11, 7, 0, 0, 0))
    assert it["time_kind"] == "source_published"
    assert it["time_precision"] == "second"
    assert it["time_source"] == "rss_pubdate"
    assert it["torrent_posted_at"] == expected
    assert it["source_published_at"] == expected
    sid = env.source("nyaa", "midnight")
    it = {**it, "code": "SKB-001", "code_key": "SKB001"}
    env.upsert([it], sid)
    body = _call(
        "GET", f"/api/feed?source_id={sid}&sort=published&all_versions=1&limit=10"
    ).json()
    row = next(r for r in body["items"] if r["infohash"] == it["infohash"])
    assert row["torrent_posted_at"] == expected
    assert row["source_published_at"] == expected
    assert row["time_precision"] == "second"
    assert row["time_source"] == "rss_pubdate"
    assert row["time_is_proxy"] is False


def test_javdb_offset_hhmm_keeps_minute_precision_raw_and_endpoint(monkeypatch, env: _Env) -> None:
    list_html = """<html><body><div class="movie-list">
      <a href="/v/SSIS-858" class="box">
        <div class="video-title"><strong>SSIS-858</strong> Synthetic</div>
        <div class="meta">2026-10-06</div>
        <div class="tags"><span class="tag">含磁鏈</span></div>
      </a>
    </div></body></html>"""
    detail_html = """<html><body><h2 class="title">SSIS-858 Synthetic</h2>
      <div class="item">
        <span class="size">5 GiB</span>
        <time>2026-10-06T10:30+08:00</time>
        <div class="magnet-name"><a href="magnet:?xt=urn:btih:eeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeee">1080p</a></div>
      </div>
    </body></html>"""

    async def fake_get(url, **kwargs):
        body = detail_html if "/v/" in url else list_html
        return body.encode(), "text/html", url

    monkeypatch.setattr(sites.net, "get", fake_get)
    sites_javdb._DETAIL_CACHE.clear()
    items = asyncio.run(sites.fetch(
        "javdb", {"kind": "javdb", "params": {"scope": "censored", "pages": 1}}
    ))
    assert len(items) == 1
    it = items[0]
    expected = _ts(2026, 10, 6, 10, 30)
    assert it["torrent_posted_at"] == expected
    assert it["source_published_at"] == expected
    assert it["time_kind"] == "source_published"
    assert it["time_precision"] == "minute"
    assert it["time_source"] == "javdb_detail"
    assert it["time_raw"] == "2026-10-06T10:30+08:00"

    sid = env.source("javdb", "minute")
    env.upsert([it], sid)
    body = _call(
        "GET", f"/api/feed?source_id={sid}&sort=published&all_versions=1&limit=10"
    ).json()
    row = next(r for r in body["items"] if r["infohash"] == it["infohash"])
    assert row["torrent_posted_at"] == expected
    assert row["time_precision"] == "minute"
    assert row["time_source"] == "javdb_detail"
    assert row["time_is_proxy"] is False
    assert row["time_date"] is None


def test_global_time_evidence_is_order_independent_and_source_isolated(env: _Env) -> None:
    share_raw = "2026-10-06"
    share_ts = _ts(2026, 10, 6)
    upload_ts = _ts(2026, 10, 7, 12, 34, 56, UTC)
    upload_raw = "2026-10-07 12:34:56"
    jb_item = _javbus_share_item("e5" * 20, "JBO-001", share_raw)
    ny_item = _item(
        "e5" * 20, "JBO-001",
        torrent_posted_at=upload_ts, source_published_at=upload_ts,
        time_kind="source_published", time_precision="second",
        time_source="rss_pubdate", time_raw=upload_raw,
    )

    def run(order: list[str], label: str) -> dict[str, Any]:
        jb = env.source("javbus", label + "jb")
        ny = env.source("nyaa", label + "ny")
        for who in order:
            env.upsert([jb_item if who == "jb" else ny_item], jb if who == "jb" else ny)
        with db.session() as conn:
            t = dict(conn.execute(
                "SELECT torrent_posted_at, source_published_at, time_kind, time_precision, "
                "time_source, time_conflict, time_raw FROM torrents WHERE infohash=?",
                ("e5" * 20,),
            ).fetchone())
            sis = {}
            for row in conn.execute(
                """SELECT s.kind, si.posted_at, si.time_kind, si.time_precision,
                          si.time_source, si.time_conflict, si.time_raw
                     FROM source_items si JOIN sources s ON s.id=si.source_id
                    WHERE si.infohash=? AND si.source_id IN (?,?)""",
                ("e5" * 20, jb, ny),
            ).fetchall():
                sis[str(row["kind"])] = dict(row)
        return {"global": t, "sources": sis}

    first = run(["jb", "ny"], "o1-")
    # Clean only the row between runs so the two orders start from identical empty state.
    with db.session() as conn:
        conn.execute("DELETE FROM source_items WHERE infohash=?", ("e5" * 20,))
        conn.execute("DELETE FROM torrents WHERE infohash=?", ("e5" * 20,))
    second = run(["ny", "jb"], "o2-")
    assert first == second
    # Explicit torrent posted (Sukebei upload) wins over JavBus shareDate; no conflict.
    assert first["global"] == {
        "torrent_posted_at": upload_ts, "source_published_at": upload_ts,
        "time_kind": "source_published", "time_precision": "second",
        "time_source": "rss_pubdate", "time_conflict": 0, "time_raw": upload_raw,
    }
    assert first["sources"]["javbus"] == {
        "kind": "javbus", "posted_at": share_ts, "time_kind": "source_published",
        "time_precision": "day", "time_source": "javbus_share_date",
        "time_conflict": 0, "time_raw": share_raw,
    }
    assert first["sources"]["nyaa"] == {
        "kind": "nyaa", "posted_at": upload_ts, "time_kind": "source_published",
        "time_precision": "second", "time_source": "rss_pubdate",
        "time_conflict": 0, "time_raw": upload_raw,
    }

    # DTO source isolation: each view shows its own event/precision.
    # Use the current (second run) sources; find by kind from DB.
    with db.session() as conn:
        jb_sid = int(conn.execute(
            "SELECT si.source_id FROM source_items si JOIN sources s ON s.id=si.source_id "
            "WHERE si.infohash=? AND s.kind='javbus'", ("e5" * 20,)
        ).fetchone()["source_id"])
        ny_sid = int(conn.execute(
            "SELECT si.source_id FROM source_items si JOIN sources s ON s.id=si.source_id "
            "WHERE si.infohash=? AND s.kind='nyaa'", ("e5" * 20,)
        ).fetchone()["source_id"])
    glob = _call("GET", "/api/feed?code=JBO001&all_versions=1&limit=10").json()["items"]
    grow = next(r for r in glob if r["infohash"] == "e5" * 20)
    assert grow["torrent_posted_at"] == upload_ts
    assert grow["source_published_at"] == upload_ts
    assert grow["time_source"] == "rss_pubdate"
    assert grow["time_conflict"] is False and grow["time_is_proxy"] is False

    jb_row = next(
        r for r in _call(
            "GET", f"/api/feed?source_id={jb_sid}&all_versions=1&limit=10"
        ).json()["items"] if r["infohash"] == "e5" * 20
    )
    assert jb_row["source_published_at"] == share_ts
    assert jb_row["torrent_posted_at"] is None
    assert jb_row["time_precision"] == "day"
    assert jb_row["time_source"] == "javbus_share_date"
    assert jb_row["time_date"] == "2026-10-06" and jb_row["time_tz"] == "Asia/Shanghai"
    assert jb_row["time_conflict"] is False

    ny_row = next(
        r for r in _call(
            "GET", f"/api/feed?source_id={ny_sid}&all_versions=1&limit=10"
        ).json()["items"] if r["infohash"] == "e5" * 20
    )
    assert ny_row["torrent_posted_at"] == upload_ts
    assert ny_row["source_published_at"] == upload_ts
    assert ny_row["time_precision"] == "second"
    assert ny_row["time_source"] == "rss_pubdate"
    assert ny_row["time_conflict"] is False


def test_javbus_evidence_migration_handles_missing_columns_and_repeats() -> None:
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.executescript("""
        CREATE TABLE settings (key TEXT PRIMARY KEY, value TEXT NOT NULL, updated_at INTEGER NOT NULL);
        CREATE TABLE audit_events (id INTEGER PRIMARY KEY AUTOINCREMENT, at INTEGER NOT NULL,
            actor TEXT NOT NULL, action TEXT NOT NULL, target TEXT, result TEXT, detail TEXT);
        CREATE TABLE sources (id INTEGER PRIMARY KEY, name TEXT, url TEXT, kind TEXT);
        CREATE TABLE source_items (source_id INTEGER NOT NULL, infohash TEXT NOT NULL,
            first_at INTEGER, posted_at INTEGER, title TEXT, url TEXT,
            PRIMARY KEY (source_id, infohash));
        CREATE TABLE torrents (infohash TEXT PRIMARY KEY, first_seen INTEGER NOT NULL);
        INSERT INTO sources(id,name,url,kind) VALUES(1,'jb','https://example.invalid','javbus');
        INSERT INTO source_items(source_id,infohash,first_at,posted_at,title,url)
            VALUES(1,'ffffffffffffffffffffffffffffffffffffffff',111,222,'T','u');
        INSERT INTO torrents(infohash,first_seen) VALUES('ffffffffffffffffffffffffffffffffffffffff',333);
    """)
    db._migrate_javbus_evidence_v1(conn)
    cols = {row["name"] for row in conn.execute("PRAGMA table_info(source_items)")}
    assert {"time_kind", "time_precision", "time_source", "time_conflict", "time_raw",
            "size_bytes", "size_raw", "size_conflict", "posted_at"} <= cols
    row = conn.execute(
        "SELECT first_at, posted_at, title, url FROM source_items WHERE source_id=1"
    ).fetchone()
    assert dict(row) == {"first_at": 111, "posted_at": 222, "title": "T", "url": "u"}
    torrent = conn.execute("SELECT first_seen FROM torrents").fetchone()
    assert torrent["first_seen"] == 333
    marker = conn.execute(
        "SELECT value FROM settings WHERE key='migration.javbus_evidence_v1'"
    ).fetchone()
    assert marker["value"] == "time=0,size=0"
    db._migrate_javbus_evidence_v1(conn)
    assert conn.execute("SELECT COUNT(*) FROM audit_events").fetchone()[0] == 0
    assert conn.execute(
        "SELECT first_at, posted_at FROM source_items WHERE source_id=1"
    ).fetchone()["first_at"] == 111
    conn.close()


def test_old_database_init_keeps_first_seen_first_at_and_raw(monkeypatch, tmp_path) -> None:
    old_db = tmp_path / "old.db"
    conn = sqlite3.connect(old_db)
    conn.executescript("""
        CREATE TABLE settings (key TEXT PRIMARY KEY, value TEXT NOT NULL, updated_at INTEGER NOT NULL);
        CREATE TABLE audit_events (id INTEGER PRIMARY KEY AUTOINCREMENT, at INTEGER NOT NULL,
            actor TEXT NOT NULL, action TEXT NOT NULL, target TEXT, result TEXT, detail TEXT);
        CREATE TABLE sources (id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT NOT NULL,
            url TEXT NOT NULL, enabled INTEGER NOT NULL DEFAULT 1, kind TEXT NOT NULL DEFAULT 'nyaa',
            params TEXT NOT NULL DEFAULT '{}');
        CREATE TABLE torrents (infohash TEXT PRIMARY KEY, title TEXT NOT NULL, view_url TEXT NOT NULL,
            magnet TEXT, size_bytes INTEGER DEFAULT 0, seeders INTEGER DEFAULT 0,
            leechers INTEGER DEFAULT 0, completed INTEGER DEFAULT 0, published_at INTEGER NOT NULL,
            first_seen INTEGER NOT NULL, last_seen INTEGER NOT NULL, source_id INTEGER,
            cover_status TEXT, cover_attempts INTEGER, code_key TEXT, category_id TEXT, category_name TEXT, cover_path TEXT);
        CREATE TABLE source_items (source_id INTEGER NOT NULL, infohash TEXT NOT NULL,
            first_at INTEGER, posted_at INTEGER, title TEXT, url TEXT,
            PRIMARY KEY (source_id, infohash));
        INSERT INTO sources(id,name,url,kind) VALUES(1,'jb','https://example.invalid','javbus');
        INSERT INTO torrents(infohash,title,view_url,published_at,first_seen,last_seen,source_id)
            VALUES('aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa','T','v',1,333,444,1);
        INSERT INTO source_items(source_id,infohash,first_at,posted_at,title,url)
            VALUES(1,'aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa',111,222,'T','u');
    """)
    conn.commit()
    conn.close()
    monkeypatch.setattr(config, "DB_PATH", old_db)
    db.init_db()
    db.init_db()
    with db.session() as conn:
        si = dict(conn.execute(
            "SELECT first_at, posted_at, time_raw FROM source_items WHERE source_id=1"
        ).fetchone())
        t = dict(conn.execute("SELECT first_seen FROM torrents WHERE source_id=1").fetchone())
        marker = conn.execute(
            "SELECT value FROM settings WHERE key='migration.javbus_evidence_v1'"
        ).fetchone()
    assert si["first_at"] == 111
    assert si["posted_at"] == 222
    assert si["time_raw"] is None
    assert t["first_seen"] == 333
    assert marker["value"] == "time=0,size=0"

def test_time_conflict_raw_preserved_after_refinement_single_and_global(env: _Env) -> None:
    sid = env.source("nyaa", "conflict-refine")
    h = "c9" * 20
    day6 = _ts(2026, 10, 6, tz=UTC)
    day7_precise = _ts(2026, 10, 7, 10, 0, tz=UTC)
    day6_precise = _ts(2026, 10, 6, 10, 0, 30, tz=UTC)

    def obs(ts: int, prec: str, raw: str) -> dict[str, Any]:
        return _item(
            h, "CON-001", torrent_posted_at=ts, source_published_at=ts,
            time_kind="source_published", time_precision=prec,
            time_source="synthetic_pub", time_raw=raw, published_at=ts,
        )

    env.upsert([obs(day6, "day", "raw-a")], sid)
    # Incompatible observation establishes real conflict in both source_items and global.
    env.upsert([obs(day7_precise, "second", "raw-b")], sid)
    with db.session() as conn:
        si = dict(conn.execute(
            "SELECT posted_at, time_precision, time_conflict, time_raw FROM source_items "
            "WHERE source_id=? AND infohash=?", (sid, h)
        ).fetchone())
        t = dict(conn.execute(
            "SELECT torrent_posted_at, time_precision, time_conflict, time_raw FROM torrents "
            "WHERE infohash=?", (h,)
        ).fetchone())
    assert si["time_conflict"] == 1 and t["time_conflict"] == 1
    for raw in ("raw-a", "raw-b"):
        assert raw in si["time_raw"] and raw in t["time_raw"]

    # A compatible refinement after the conflict must adopt the precise instant
    # while retaining every original conflict raw value in BOTH records.
    env.upsert([obs(day6_precise, "second", "raw-c")], sid)
    with db.session() as conn:
        si = dict(conn.execute(
            "SELECT posted_at, time_precision, time_conflict, time_raw FROM source_items "
            "WHERE source_id=? AND infohash=?", (sid, h)
        ).fetchone())
        t = dict(conn.execute(
            "SELECT torrent_posted_at, source_published_at, time_precision, time_conflict, time_raw "
            "FROM torrents WHERE infohash=?", (h,)
        ).fetchone())
    for record in (si, t):
        assert record["time_conflict"] == 1
        assert record["time_precision"] == "second"
        for raw in ("raw-a", "raw-b", "raw-c"):
            assert raw in record["time_raw"], record["time_raw"]
    assert si["posted_at"] == day6_precise
    assert t["torrent_posted_at"] == day6_precise


def test_upload_and_share_time_are_different_events_after_share_conflict(env: _Env) -> None:
    h = "ca" * 20
    jb = env.source("javbus", "share-conflict")
    ny = env.source("nyaa", "upload-replace")
    share6 = _ts(2026, 10, 6)
    share7 = _ts(2026, 10, 7)
    upload = _ts(2026, 10, 8, 12, 0, 0, tz=UTC)
    jb1 = _javbus_share_item(h, "EVT-001", "2026-10-06")
    jb2 = _javbus_share_item(h, "EVT-001", "2026-10-07")
    env.upsert([jb1], jb)
    env.upsert([jb2], jb)
    with db.session() as conn:
        si = dict(conn.execute(
            "SELECT time_conflict, time_raw FROM source_items WHERE source_id=? AND infohash=?",
            (jb, h),
        ).fetchone())
    assert si["time_conflict"] == 1 and "2026-10-06" in si["time_raw"] and "2026-10-07" in si["time_raw"]

    upload_item = _item(
        h, "EVT-001", torrent_posted_at=upload, source_published_at=upload,
        time_kind="source_published", time_precision="second",
        time_source="rss_pubdate", time_raw="upload-raw", published_at=upload,
    )
    env.upsert([upload_item], ny)
    with db.session() as conn:
        t = dict(conn.execute(
            "SELECT torrent_posted_at, time_kind, time_precision, time_source, time_conflict, time_raw "
            "FROM torrents WHERE infohash=?", (h,)
        ).fetchone())
        jb_si = dict(conn.execute(
            "SELECT time_conflict, time_raw FROM source_items WHERE source_id=? AND infohash=?",
            (jb, h),
        ).fetchone())
        ny_si = dict(conn.execute(
            "SELECT time_conflict, time_raw FROM source_items WHERE source_id=? AND infohash=?",
            (ny, h),
        ).fetchone())
    assert t == {
        "torrent_posted_at": upload, "time_kind": "source_published",
        "time_precision": "second", "time_source": "rss_pubdate",
        "time_conflict": 0, "time_raw": "upload-raw",
    }
    assert jb_si["time_conflict"] == 1
    assert "2026-10-06" in jb_si["time_raw"] and "2026-10-07" in jb_si["time_raw"]
    assert ny_si == {"time_conflict": 0, "time_raw": "upload-raw"}


def test_source_release_year_scoped_missing_and_shanghai_boundary(env: _Env) -> None:
    h = "cb" * 20
    code = "RYS-001"
    s_2025 = env.source("javdb", "rel-2025")
    s_2026 = env.source("javbus", "rel-2026")
    s_missing = env.source("nyaa", "rel-missing")
    for sid in (s_2025, s_2026, s_missing):
        env.upsert([_item(h, code)], sid)
    rel_2025 = _ts(2025, 6, 1)
    rel_2026 = _ts(2026, 1, 1)  # 2025-12-31 16:00 UTC: Shanghai year 2026
    with db.session() as conn:
        conn.execute(
            "INSERT INTO site_codes(code_key, source_id, release_at) VALUES(?,?,?)",
            ("RYS001", s_2025, rel_2025),
        )
        conn.execute(
            "INSERT INTO site_codes(code_key, source_id, release_at) VALUES(?,?,?)",
            ("RYS001", s_2026, rel_2026),
        )

    expectations = {
        s_2025: (rel_2025, False),
        s_2026: (rel_2026, True),
        s_missing: (0, False),
    }
    for sid, (expected_release, included_2026) in expectations.items():
        body = _call(
            "GET", f"/api/feed?source_id={sid}&all_versions=1&limit=10"
        ).json()
        row = next(r for r in body["items"] if r["infohash"] == h)
        assert row["release_date"] == expected_release, (sid, row["release_date"])
        assert row["site_release_at"] == (expected_release or None), (sid, row["site_release_at"])

        min_body = _call(
            "GET", f"/api/feed?source_id={sid}&all_versions=1&min_year=2026&limit=10"
        ).json()
        assert (h in {r["infohash"] for r in min_body["items"]}) is included_2026, sid

        code_body = _call("GET", f"/api/codes/RYS001?source_id={sid}").json()
        crow = next(r for r in code_body["items"] if r["infohash"] == h)
        assert crow["release_date"] == expected_release, (sid, crow["release_date"])
        assert crow["site_release_at"] == (expected_release or None), (sid, crow["site_release_at"])
        code_min = _call(
            "GET", f"/api/codes/RYS001?source_id={sid}&min_year=2026"
        ).json()
        assert (h in {r["infohash"] for r in code_min["items"]}) is included_2026, sid


def test_javbus_evidence_migration_correct_posted_at_select_and_repeat_startup(env: _Env) -> None:
    sid = env.source("javbus", "migration-correct")
    h_conflict, h_clean = "cc" * 20, "cd" * 20
    raw1, raw2 = "2026-12-17", "2026-12-18"
    parsed1 = sites_javbus._parse_share_time(raw1)[0]
    parsed2 = sites_javbus._parse_share_time(raw2)[0]
    binary = int(round(4.61 * 1024 ** 3))
    with db.session() as conn:
        conn.execute("DELETE FROM settings WHERE key='migration.javbus_evidence_v1'")
        conn.execute("DELETE FROM audit_events WHERE action='javbus.evidence.repair'")
        for h, first_at, posted_at, conflict, raw in (
            (h_conflict, 111, parsed1, 1, raw1),
            (h_clean, 222, parsed2, 0, raw2),
        ):
            conn.execute(
                """INSERT INTO source_items(source_id, infohash, first_at, posted_at, title, url,
                        time_kind, time_precision, time_source, size_bytes, magnet, version_tags,
                        work_title, version_title_raw, quality_evidence, quality_conflict,
                        time_conflict, size_raw, time_raw, size_conflict)
                   VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (sid, h, first_at, posted_at, "Synthetic", "https://example.invalid/v",
                 "source_published", "day", "javbus_share_date", binary,
                 "magnet:?xt=urn:btih:" + h, "", "Synthetic", "Synthetic", "{}", 0,
                 conflict, "4.61GB", raw, 1),
            )
    # Two startups: the first exercises the branch where posted_at already
    # matches the raw value (must not crash on missing SELECT fields); the
    # second must be a no-op and preserve raw/conflict/first_at values.
    db.init_db()
    db.init_db()
    with db.session() as conn:
        r_conf = dict(conn.execute(
            "SELECT first_at, posted_at, time_kind, time_precision, time_source, "
            "time_conflict, time_raw, size_bytes, size_raw, size_conflict "
            "FROM source_items WHERE source_id=? AND infohash=?", (sid, h_conflict)
        ).fetchone())
        r_clean = dict(conn.execute(
            "SELECT first_at, posted_at, time_kind, time_precision, time_source, "
            "time_conflict, time_raw, size_bytes, size_raw, size_conflict "
            "FROM source_items WHERE source_id=? AND infohash=?", (sid, h_clean)
        ).fetchone())
        marker = conn.execute(
            "SELECT value FROM settings WHERE key='migration.javbus_evidence_v1'"
        ).fetchone()
        audits = conn.execute(
            "SELECT COUNT(*) FROM audit_events WHERE action='javbus.evidence.repair'"
        ).fetchone()[0]
    assert r_conf == {
        "first_at": 111, "posted_at": parsed1, "time_kind": "source_published",
        "time_precision": "day", "time_source": "javbus_share_date",
        "time_conflict": 1, "time_raw": raw1, "size_bytes": binary,
        "size_raw": "4.61GB", "size_conflict": 1,
    }
    assert r_clean == {
        "first_at": 222, "posted_at": parsed2, "time_kind": "source_published",
        "time_precision": "day", "time_source": "javbus_share_date",
        "time_conflict": 0, "time_raw": raw2, "size_bytes": binary,
        "size_raw": "4.61GB", "size_conflict": 1,
    }
    assert marker["value"] == "time=0,size=0"
    assert audits == 0

def test_javdb_detail_same_hash_three_times_preserves_conflict_raw(monkeypatch, env: _Env) -> None:
    sid = env.source("javdb", "dup-times")
    h = "ce" * 20
    list_html = """<html><body><div class="movie-list">
      <a href="/v/JDT-001" class="box"><div class="cover"><img src="https://example.invalid/JDT-001.jpg"></div>
        <div class="video-title"><strong>JDT-001</strong> synthetic</div>
        <div class="meta">2026-10-06</div><div class="tags"><span class="tag">含磁鏈</span></div>
      </a></div></body></html>"""
    def row(t: str) -> str:
        return (
            f'<div class="item"><span class="size">5 GiB</span><time>{t}</time>'
            f'<div class="magnet-name"><a href="magnet:?xt=urn:btih:{h}">1080p</a></div></div>'
        )
    detail_html = (
        '<html><body><h2 class="title">JDT-001 synthetic</h2>'
        + row("2026-10-06") + row("2026-10-07") + row("2026-10-06 10:30+08:00")
        + "</body></html>"
    )

    async def fake_get(url, **kwargs):
        body = detail_html if "/v/" in url else list_html
        return body.encode(), "text/html", url

    monkeypatch.setattr(sites.net, "get", fake_get)
    sites_javdb._DETAIL_CACHE.clear()
    items = asyncio.run(sites.fetch(
        "javdb", {"id": sid, "kind": "javdb",
                  "params": {"scope": "censored", "pages": 1, "max_details": 1}},
        limit=10,
    ))
    assert len(items) == 1
    it = items[0]
    assert it["time_conflict"] == 1
    assert it["time_precision"] == "minute"
    assert it["torrent_posted_at"] == _ts(2026, 10, 6, 10, 30)
    for raw in ("2026-10-06", "2026-10-07", "2026-10-06 10:30+08:00"):
        assert raw in it["time_raw"]
    assert len(it["time_raw"]) <= 500

    env.upsert([it], sid)
    with db.session() as conn:
        si = dict(conn.execute(
            "SELECT posted_at, time_precision, time_conflict, time_raw FROM source_items "
            "WHERE source_id=? AND infohash=?", (sid, h)
        ).fetchone())
        t = dict(conn.execute(
            "SELECT torrent_posted_at, time_precision, time_conflict, time_raw FROM torrents "
            "WHERE infohash=?", (h,)
        ).fetchone())
    for record in (si, t):
        assert record["time_conflict"] == 1
        assert record["time_precision"] == "minute"
        for raw in ("2026-10-06", "2026-10-07", "2026-10-06 10:30+08:00"):
            assert raw in record["time_raw"], record["time_raw"]
    assert si["posted_at"] == _ts(2026, 10, 6, 10, 30)
    assert t["torrent_posted_at"] == _ts(2026, 10, 6, 10, 30)

    # Conflicted published time is excluded from published windows / DTO is not trusted.
    rows, total = repo.list_torrents(
        limit=10, code="JDT001", sort="published", all_versions=True, days=1
    )
    assert total == 0 and rows == []
    body = _call("GET", "/api/feed?code=JDT001&all_versions=1&limit=10").json()
    row_dto = next(r for r in body["items"] if r["infohash"] == h)
    assert row_dto["time_conflict"] is True
    assert row_dto["time_kind"] == "unknown" and row_dto["torrent_posted_at"] is None


def test_site_release_at_migration_is_source_scoped_and_idempotent(env: _Env) -> None:
    s_a = env.source("javdb", "mig-a")
    s_b = env.source("javdb", "mig-b")
    s_c = env.source("nyaa", "mig-c")
    h_b, h_c = "cf" * 20, "d0" * 20
    rel_b = _ts(2025, 1, 1)
    env.upsert([_item(h_b, "MRG-001", published_at=rel_b)], s_b)
    env.upsert([_item(h_c, "MRG-001", published_at=_ts(2024, 1, 1))], s_c)
    with db.session() as conn:
        conn.execute("DELETE FROM settings WHERE key='migration.site_release_at'")
        for sid in (s_a, s_b, s_c):
            conn.execute(
                "INSERT INTO site_codes(code_key, source_id, release_at) VALUES(?,?,NULL)",
                ("MRG001", sid),
            )
        conn.execute(
            "INSERT INTO site_codes(code_key, source_id, release_at) VALUES(?,?,?)",
            ("KEEP001", s_b, 12345),
        )
    db.init_db()
    with db.session() as conn:
        first = {
            (r["source_id"], r["code_key"]): r["release_at"]
            for r in conn.execute(
                "SELECT source_id, code_key, release_at FROM site_codes "
                "WHERE code_key IN ('MRG001','KEEP001')"
            )
        }
    # Only B can prove its own JavDB release date; A must not borrow same-code B,
    # C (nyaa upload time) must stay empty; existing data stays untouched.
    assert first[(s_b, "MRG001")] == rel_b
    assert first[(s_a, "MRG001")] is None
    assert first[(s_c, "MRG001")] is None
    assert first[(s_b, "KEEP001")] == 12345

    # After the marker exists, even new evidence for A is not bulk-repaired on restart.
    env.upsert([_item("d1" * 20, "MRG-001", published_at=_ts(2022, 1, 1))], s_a)
    db.init_db()
    with db.session() as conn:
        second = conn.execute(
            "SELECT release_at FROM site_codes WHERE source_id=? AND code_key='MRG001'",
            (s_a,),
        ).fetchone()
        marker = conn.execute(
            "SELECT value FROM settings WHERE key='migration.site_release_at'"
        ).fetchone()
    assert second["release_at"] is None
    assert marker is not None


def test_source_release_year_uses_source_local_code_key_across_sources(env: _Env) -> None:
    h = "d2" * 20
    s_a = env.source("javdb", "code-a")
    s_b = env.source("javbus", "code-b")
    rel_a, rel_b = _ts(2025, 1, 1), _ts(2026, 1, 1)
    env.upsert([_item(h, "XRA-001")], s_a)
    env.upsert([_item(h, "XRB-002")], s_b)  # global torrents.code_key becomes XRB002
    with db.session() as conn:
        conn.execute(
            "INSERT INTO site_codes(code_key, source_id, release_at) VALUES(?,?,?)",
            ("XRA001", s_a, rel_a),
        )
        conn.execute(
            "INSERT INTO site_codes(code_key, source_id, release_at) VALUES(?,?,?)",
            ("XRB002", s_b, rel_b),
        )

    body_a = _call("GET", f"/api/feed?source_id={s_a}&all_versions=1&limit=10").json()
    row_a = next(r for r in body_a["items"] if r["infohash"] == h)
    assert row_a["release_date"] == rel_a and row_a["site_release_at"] == rel_a
    min_a = _call(
        "GET", f"/api/feed?source_id={s_a}&all_versions=1&min_year=2026&limit=10"
    ).json()
    assert h not in {r["infohash"] for r in min_a["items"]}

    # Source-scoped version lookup follows A's own code, never B's global key.
    code_a_global = _call("GET", f"/api/codes/XRB002?source_id={s_a}")
    assert code_a_global.status_code == 404
    code_a = _call("GET", f"/api/codes/XRA001?source_id={s_a}").json()
    crow_a = next(r for r in code_a["items"] if r["infohash"] == h)
    assert crow_a["release_date"] == rel_a and crow_a["site_release_at"] == rel_a
    code_a_min = _call(
        "GET", f"/api/codes/XRA001?source_id={s_a}&min_year=2026"
    ).json()
    assert h not in {r["infohash"] for r in code_a_min["items"]}

    body_b = _call("GET", f"/api/feed?source_id={s_b}&all_versions=1&limit=10").json()
    row_b = next(r for r in body_b["items"] if r["infohash"] == h)
    assert row_b["release_date"] == rel_b and row_b["site_release_at"] == rel_b
    min_b = _call(
        "GET", f"/api/feed?source_id={s_b}&all_versions=1&min_year=2026&limit=10"
    ).json()
    assert h in {r["infohash"] for r in min_b["items"]}

def test_site_rank_state_exposes_current_historical_and_none(env: _Env) -> None:
    sid = env.source("javdb", "rank-state")
    h_cur, h_hist, h_none = "e4" * 20, "e5" * 20, "e6" * 20
    env.upsert([
        _item(h_cur, "RKS-001"),
        _item(h_hist, "RKS-002"),
        _item(h_none, "RKS-003"),
    ], sid)
    with db.session() as conn:
        conn.execute(
            "INSERT INTO site_codes(code_key, source_id, site_rank, site_rank_at, "
            "site_rank_current, first_at) VALUES(?,?,?,?,?,?)",
            ("RKS001", sid, 0, 200, 1, 200),
        )
        conn.execute(
            "INSERT INTO site_codes(code_key, source_id, site_rank, site_rank_at, "
            "site_rank_current, first_at) VALUES(?,?,?,?,?,?)",
            ("RKS002", sid, 3, 100, 0, 100),
        )
    body = _call("GET", f"/api/feed?source_id={sid}&all_versions=1&limit=10").json()
    rows = {r["infohash"]: r for r in body["items"]}
    assert rows[h_cur]["site_rank_current"] is True
    assert rows[h_cur]["site_rank_state"] == "current"
    assert rows[h_hist]["site_rank_current"] is False
    assert rows[h_hist]["site_rank_state"] == "historical"
    assert rows[h_hist]["site_rank"] == 3 and rows[h_hist]["site_rank_at"] == 100
    assert rows[h_none]["site_rank_current"] is False
    assert rows[h_none]["site_rank_state"] == "none"


def test_old_database_rank_column_migration_is_conservative_and_api_state(monkeypatch, tmp_path) -> None:
    old_db = tmp_path / "old-rank.db"
    conn = sqlite3.connect(old_db)
    conn.executescript("""
        CREATE TABLE settings (key TEXT PRIMARY KEY, value TEXT NOT NULL, updated_at INTEGER NOT NULL);
        CREATE TABLE audit_events (id INTEGER PRIMARY KEY AUTOINCREMENT, at INTEGER NOT NULL,
            actor TEXT NOT NULL, action TEXT NOT NULL, target TEXT, result TEXT, detail TEXT);
        CREATE TABLE sources (id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT NOT NULL,
            url TEXT NOT NULL, enabled INTEGER NOT NULL DEFAULT 1, kind TEXT NOT NULL DEFAULT 'nyaa',
            params TEXT NOT NULL DEFAULT '{}');
        CREATE TABLE torrents (infohash TEXT PRIMARY KEY, title TEXT NOT NULL, view_url TEXT NOT NULL,
            magnet TEXT, size_bytes INTEGER DEFAULT 0, seeders INTEGER DEFAULT 0,
            leechers INTEGER DEFAULT 0, completed INTEGER DEFAULT 0, published_at INTEGER NOT NULL,
            first_seen INTEGER NOT NULL, last_seen INTEGER NOT NULL, source_id INTEGER,
            cover_status TEXT, cover_attempts INTEGER, code_key TEXT, category_id TEXT,
            category_name TEXT, cover_path TEXT);
        CREATE TABLE source_items (source_id INTEGER NOT NULL, infohash TEXT NOT NULL,
            first_at INTEGER, posted_at INTEGER, title TEXT, url TEXT,
            PRIMARY KEY (source_id, infohash));
        CREATE TABLE site_codes (code_key TEXT NOT NULL, source_id INTEGER NOT NULL,
            site_rank INTEGER, site_rank_at INTEGER, first_at INTEGER,
            category_id TEXT, category_name TEXT, release_at INTEGER,
            PRIMARY KEY (code_key, source_id));
        INSERT INTO sources(id,name,url,kind) VALUES(1,'jd','https://example.invalid','javdb');
        INSERT INTO site_codes(code_key,source_id,site_rank,site_rank_at,first_at)
            VALUES('OLD001',1,0,100,100),('OLD002',1,1,200,200);
    """)
    conn.commit()
    conn.close()
    monkeypatch.setattr(config, "DB_PATH", old_db)
    db.init_db()
    db.init_db()
    settings_store.set_many({"auth.enabled": False})
    with db.session() as conn:
        flags = {
            r["code_key"]: int(r["site_rank_current"])
            for r in conn.execute("SELECT code_key, site_rank_current FROM site_codes")
        }
    # Conservative migration: legacy ranks are historical until a new completed sample.
    assert flags == {"OLD001": 0, "OLD002": 0}

    with db.session() as conn:
        for infohash, code, key in (
            ("e7" * 20, "OLD-001", "OLD001"),
            ("e8" * 20, "OLD-002", "OLD002"),
        ):
            conn.execute(
                "INSERT INTO torrents(infohash,title,view_url,published_at,first_seen,"
                "last_seen,source_id,code,code_key) VALUES(?,?,?,?,?,?,?,?,?)",
                (infohash, code + " synthetic", "https://example.invalid/v", 1, 1, 1,
                 1, code, key),
            )
            conn.execute(
                "INSERT INTO source_items(source_id,infohash,first_at,source_code_key,title) "
                "VALUES(?,?,?,?,?)",
                (1, infohash, 1, key, code + " synthetic"),
            )
    resp = _call("GET", "/api/feed?source_id=1&all_versions=1&limit=10")
    body = resp.json()
    assert "items" in body, (resp.status_code, body)
    rows = {r["infohash"]: r for r in body["items"]}
    assert rows["e7" * 20]["site_rank_current"] is False
    assert rows["e7" * 20]["site_rank_state"] == "historical"
    assert rows["e8" * 20]["site_rank_state"] == "historical"

    repo.touch_site_ranks([("OLD-001", 0)], at=300, source_id=1)
    body2 = _call("GET", "/api/feed?source_id=1&all_versions=1&limit=10").json()
    rows2 = {r["infohash"]: r for r in body2["items"]}
    assert rows2["e7" * 20]["site_rank_current"] is True
    assert rows2["e7" * 20]["site_rank_state"] == "current"
    assert rows2["e8" * 20]["site_rank_current"] is False
    assert rows2["e8" * 20]["site_rank_state"] == "historical"


def test_source_release_year_normalizes_legacy_display_key_after_global_rewrite(env: _Env) -> None:
    h = "e9" * 20
    s_a = env.source("javdb", "display-key")
    s_b = env.source("nyaa", "global-rewrite")
    rel_a, rel_b = _ts(2025, 1, 1), _ts(2026, 1, 1)
    env.upsert([_item(h, "START-679")], s_a)
    env.upsert([_item(h, "OTHR-002")], s_b)  # global code_key overwritten to OTHR002
    with db.session() as conn:
        conn.execute(
            "UPDATE source_items SET source_code_key='START-679' WHERE source_id=? AND infohash=?",
            (s_a, h),
        )
        conn.execute(
            "INSERT INTO site_codes(code_key, source_id, release_at) VALUES(?,?,?)",
            ("START679", s_a, rel_a),
        )
        conn.execute(
            "INSERT INTO site_codes(code_key, source_id, release_at) VALUES(?,?,?)",
            ("OTHR002", s_b, rel_b),
        )

    body = _call("GET", f"/api/feed?source_id={s_a}&all_versions=1&limit=10").json()
    row = next(r for r in body["items"] if r["infohash"] == h)
    assert row["release_date"] == rel_a and row["site_release_at"] == rel_a
    min_body = _call(
        "GET", f"/api/feed?source_id={s_a}&all_versions=1&min_year=2026&limit=10"
    ).json()
    assert h not in {r["infohash"] for r in min_body["items"]}
    # Global key from another source must not address A's version; A's own key does.
    assert _call("GET", f"/api/codes/OTHR002?source_id={s_a}").status_code == 404
    code_body = _call("GET", f"/api/codes/START679?source_id={s_a}").json()
    crow = next(r for r in code_body["items"] if r["infohash"] == h)
    assert crow["release_date"] == rel_a

    # Empty legacy source_code_key falls back to the source's own title, not global key.
    with db.session() as conn:
        conn.execute(
            "UPDATE source_items SET source_code_key='', title='START-679 Synthetic' "
            "WHERE source_id=? AND infohash=?",
            (s_a, h),
        )
    body2 = _call("GET", f"/api/feed?source_id={s_a}&all_versions=1&limit=10").json()
    row2 = next(r for r in body2["items"] if r["infohash"] == h)
    assert row2["release_date"] == rel_a and row2["site_release_at"] == rel_a
    code_body2 = _call("GET", f"/api/codes/START679?source_id={s_a}").json()
    crow2 = next(r for r in code_body2["items"] if r["infohash"] == h)
    assert crow2["release_date"] == rel_a


def test_site_release_at_migration_uses_source_and_normalized_code_identity(env: _Env) -> None:
    s_a = env.source("javdb", "rel-id-a")
    s_b = env.source("javdb", "rel-id-b")
    h = "ea" * 20
    rel_a, rel_b = _ts(2025, 2, 1), _ts(2026, 2, 1)
    env.upsert([_item(h, "START-679", published_at=rel_a)], s_a)
    env.upsert([_item(h, "OTHR-002", published_at=rel_b)], s_b)
    with db.session() as conn:
        conn.execute(
            "UPDATE source_items SET source_code_key='START-679' WHERE source_id=? AND infohash=?",
            (s_a, h),
        )
        conn.execute("DELETE FROM settings WHERE key='migration.site_release_at'")
        conn.execute(
            "INSERT INTO site_codes(code_key, source_id, release_at) VALUES(?,?,NULL)",
            ("START679", s_a),
        )
        conn.execute(
            "INSERT INTO site_codes(code_key, source_id, release_at) VALUES(?,?,NULL)",
            ("OTHR002", s_b),
        )
    db.init_db()
    with db.session() as conn:
        a = conn.execute(
            "SELECT release_at FROM site_codes WHERE source_id=? AND code_key='START679'",
            (s_a,),
        ).fetchone()
        b = conn.execute(
            "SELECT release_at FROM site_codes WHERE source_id=? AND code_key='OTHR002'",
            (s_b,),
        ).fetchone()
    # A proves source (source_id owner) + code identity via normalized display key.
    assert a["release_at"] == rel_a
    # B has relation/global code but torrents.source_id is A, so it cannot borrow A's date.
    assert b["release_at"] is None

def test_release_only_and_no_evidence_rank_rows_are_not_current(env: _Env) -> None:
    sid = env.source("javdb", "release-only")
    h = "f3" * 20
    rel = _ts(2025, 5, 1)
    env.upsert([_item(h, "REL-001", site_release_at=rel)], sid)
    with db.session() as conn:
        row = dict(conn.execute(
            "SELECT code_key, site_rank, site_rank_at, site_rank_current, release_at "
            "FROM site_codes WHERE source_id=? AND code_key='REL001'", (sid,)
        ).fetchone())
        # New schema default itself must be conservative.
        default = next(
            r["dflt_value"] for r in conn.execute("PRAGMA table_info(site_codes)")
            if r["name"] == "site_rank_current"
        )
        conn.execute(
            "INSERT INTO site_codes(code_key, source_id, release_at) VALUES(?,?,?)",
            ("RAW001", sid, rel),
        )
        raw = dict(conn.execute(
            "SELECT site_rank_current FROM site_codes WHERE source_id=? AND code_key='RAW001'",
            (sid,),
        ).fetchone())
    assert str(default) == "0"
    assert row["site_rank"] is None and row["site_rank_at"] is None
    assert int(row["site_rank_current"]) == 0 and int(row["release_at"]) == rel
    assert int(raw["site_rank_current"]) == 0

    def state_for(infohash: str) -> dict[str, Any]:
        body = _call(
            "GET", f"/api/feed?source_id={sid}&all_versions=1&limit=10"
        ).json()
        return next(r for r in body["items"] if r["infohash"] == infohash)

    first = state_for(h)
    assert first["site_rank_current"] is False and first["site_rank_state"] == "none"

    # A raw current=1 without rank/sample evidence is still not trusted by API.
    with db.session() as conn:
        conn.execute(
            "UPDATE site_codes SET site_rank_current=1, site_rank=0, site_rank_at=NULL "
            "WHERE source_id=? AND code_key='REL001'", (sid,)
        )
    missing_at = state_for(h)
    assert missing_at["site_rank_current"] is False
    assert missing_at["site_rank_state"] == "none"

    with db.session() as conn:
        conn.execute(
            "UPDATE site_codes SET site_rank_at=100 "
            "WHERE source_id=? AND code_key='REL001'", (sid,)
        )
    trusted = state_for(h)
    assert trusted["site_rank_current"] is True and trusted["site_rank_state"] == "current"

    with db.session() as conn:
        conn.execute(
            "UPDATE site_codes SET site_rank_current=0 "
            "WHERE source_id=? AND code_key='REL001'", (sid,)
        )
    historical = state_for(h)
    assert historical["site_rank_current"] is False
    assert historical["site_rank_state"] == "historical"


def test_previous_iteration_default_current_migration_keeps_trusted_samples(monkeypatch, tmp_path) -> None:
    old_db = tmp_path / "prev-iteration-rank.db"
    conn = sqlite3.connect(old_db)
    conn.executescript("""
        CREATE TABLE settings (key TEXT PRIMARY KEY, value TEXT NOT NULL, updated_at INTEGER NOT NULL);
        CREATE TABLE audit_events (id INTEGER PRIMARY KEY AUTOINCREMENT, at INTEGER NOT NULL,
            actor TEXT NOT NULL, action TEXT NOT NULL, target TEXT, result TEXT, detail TEXT);
        CREATE TABLE sources (id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT NOT NULL,
            url TEXT NOT NULL, enabled INTEGER NOT NULL DEFAULT 1, kind TEXT NOT NULL DEFAULT 'nyaa',
            params TEXT NOT NULL DEFAULT '{}');
        CREATE TABLE torrents (infohash TEXT PRIMARY KEY, title TEXT NOT NULL, view_url TEXT NOT NULL,
            magnet TEXT, size_bytes INTEGER DEFAULT 0, seeders INTEGER DEFAULT 0,
            leechers INTEGER DEFAULT 0, completed INTEGER DEFAULT 0, published_at INTEGER NOT NULL,
            first_seen INTEGER NOT NULL, last_seen INTEGER NOT NULL, source_id INTEGER,
            cover_status TEXT, cover_attempts INTEGER, code_key TEXT, category_id TEXT,
            category_name TEXT, cover_path TEXT);
        CREATE TABLE source_items (source_id INTEGER NOT NULL, infohash TEXT NOT NULL,
            first_at INTEGER, posted_at INTEGER, title TEXT, url TEXT,
            PRIMARY KEY (source_id, infohash));
        CREATE TABLE site_codes (code_key TEXT NOT NULL, source_id INTEGER NOT NULL,
            site_rank INTEGER, site_rank_at INTEGER,
            site_rank_current INTEGER NOT NULL DEFAULT 1,
            first_at INTEGER, category_id TEXT, category_name TEXT, release_at INTEGER,
            PRIMARY KEY (code_key, source_id));
        INSERT INTO sources(id,name,url,kind) VALUES(1,'jd','https://example.invalid','javdb');
        INSERT INTO site_codes(code_key,source_id,site_rank,site_rank_at,first_at)
            VALUES('TRU001',1,0,100,100),('REL001',1,NULL,NULL,200),('HALF001',1,3,NULL,300);
        INSERT INTO site_codes(code_key,source_id,site_rank,site_rank_at,site_rank_current,first_at)
            VALUES('HIS001',1,4,150,0,150);
    """)
    conn.commit()
    conn.close()
    monkeypatch.setattr(config, "DB_PATH", old_db)
    db.init_db()
    db.init_db()
    settings_store.set_many({"auth.enabled": False})
    with db.session() as conn:
        flags = {
            r["code_key"]: int(r["site_rank_current"])
            for r in conn.execute("SELECT code_key, site_rank_current FROM site_codes")
        }
        version = conn.execute(
            "SELECT rank_sample_version FROM sources WHERE id=1"
        ).fetchone()["rank_sample_version"]
    # Previous iteration had no sample-version column and DEFAULT 1.  Rows with
    # real rank+sample time stay trusted; release-only / half evidence become
    # historical; an explicit historical row is untouched.
    assert flags == {"TRU001": 1, "REL001": 0, "HALF001": 0, "HIS001": 0}
    assert int(version) == 0

    with db.session() as conn:
        for infohash, code, key in (
            ("f7" * 20, "TRU-001", "TRU001"),
            ("f8" * 20, "REL-001", "REL001"),
        ):
            conn.execute(
                "INSERT INTO torrents(infohash,title,view_url,published_at,first_seen,"
                "last_seen,source_id,code,code_key) VALUES(?,?,?,?,?,?,?,?,?)",
                (infohash, code + " synthetic", "https://example.invalid/v", 1, 1, 1,
                 1, code, key),
            )
            conn.execute(
                "INSERT INTO source_items(source_id,infohash,first_at,source_code_key,title) "
                "VALUES(?,?,?,?,?)",
                (1, infohash, 1, key, code + " synthetic"),
            )
    body = _call("GET", "/api/feed?source_id=1&all_versions=1&limit=10").json()
    rows = {r["infohash"]: r for r in body["items"]}
    assert rows["f7" * 20]["site_rank_current"] is True
    assert rows["f7" * 20]["site_rank_state"] == "current"
    assert rows["f8" * 20]["site_rank_current"] is False
    assert rows["f8" * 20]["site_rank_state"] == "none"


def test_javbus_ssis_406_synthetic_adapter_reaches_list_versions_and_year(monkeypatch, env: _Env) -> None:
    sid = env.source("javbus", "ssis406")
    h = "f9" * 20
    rel = _ts(2022, 5, 20)

    async def fake_json(url: str, **kwargs: Any):
        if "/api/movies?" in url:
            return {
                "movies": [{
                    "id": "SSIS-406", "title": "SSIS-406 Synthetic",
                    "date": "2022-05-20", "tags": ["高清"],
                }],
                "pagination": {
                    "currentPage": 1, "hasNextPage": False,
                    "nextPage": None, "pages": [1],
                },
            }
        if url.endswith("/api/movies/SSIS-406"):
            return {"id": "SSIS-406", "date": "2022-05-20", "gid": "g1", "uc": "u1"}
        if "/api/magnets/SSIS-406?" in url:
            return [{
                "link": f"magnet:?xt=urn:btih:{h}",
                "size": "5GB", "shareDate": "2022-05-21 12:00:00",
                "title": "SSIS-406 Synthetic",
            }]
        raise AssertionError(url)

    monkeypatch.setattr(sites_javbus, "_get_json", fake_json)
    monkeypatch.setattr(sites_javbus.external_api, "_token", lambda: "synthetic-token")
    source = {
        "id": sid, "name": "javbus-ssis406", "kind": "javbus",
        "url": "https://api.example.invalid",
        "params": {"origin": "https://api.example.invalid",
                   "max_pages": 1, "max_details": 1},
    }
    items = asyncio.run(sites_javbus.fetch(source, limit=1, stats_out={}))
    assert len(items) == 1
    assert items[0]["code_key"] == "SSIS-406"
    assert items[0]["site_release_at"] == rel
    env.upsert(items, sid)
    with db.session() as conn:
        si = conn.execute(
            "SELECT source_code_key FROM source_items WHERE source_id=? AND infohash=?",
            (sid, h),
        ).fetchone()
        sc = conn.execute(
            "SELECT code_key, site_rank_current, release_at FROM site_codes "
            "WHERE source_id=? AND suk_code_key(code_key)='SSIS406'", (sid,)
        ).fetchone()
    assert si["source_code_key"] == "SSIS-406"
    assert sc["code_key"] == "SSIS406"
    assert int(sc["site_rank_current"]) == 0 and int(sc["release_at"]) == rel

    body = _call("GET", f"/api/feed?source_id={sid}&all_versions=1&limit=10").json()
    rows = [r for r in body["items"] if r["infohash"] == h]
    assert len(rows) == 1
    assert rows[0]["release_date"] == rel and rows[0]["site_release_at"] == rel
    assert rows[0]["site_rank_current"] is False and rows[0]["site_rank_state"] == "none"

    filtered = _call(
        "GET", f"/api/feed?source_id={sid}&code=SSIS406&all_versions=1&limit=10"
    ).json()
    assert [r["infohash"] for r in filtered["items"]] == [h]

    feed_2022 = _call(
        "GET", f"/api/feed?source_id={sid}&all_versions=1&min_year=2022&limit=10"
    ).json()
    feed_2023 = _call(
        "GET", f"/api/feed?source_id={sid}&all_versions=1&min_year=2023&limit=10"
    ).json()
    assert h in {r["infohash"] for r in feed_2022["items"]}
    assert h not in {r["infohash"] for r in feed_2023["items"]}

    code_body = _call(
        "GET", f"/api/codes/SSIS406?source_id={sid}&min_year=2022"
    ).json()
    assert len(code_body["items"]) == 1
    assert code_body["items"][0]["release_date"] == rel
    code_2023 = _call(
        "GET", f"/api/codes/SSIS406?source_id={sid}&min_year=2023"
    ).json()
    assert code_2023["items"] == []


def test_legacy_hyphen_site_codes_key_matches_without_duplicate_rows(env: _Env) -> None:
    sid = env.source("javbus", "hyphen-a")
    sid2 = env.source("javbus", "hyphen-b")
    h, h_legacy, h_other = "fa" * 20, "fb" * 20, "fc" * 20
    rel_new, rel_legacy, rel_other = _ts(2024, 1, 1), _ts(2022, 1, 1), _ts(2026, 1, 1)

    # New release-only row uses canonical SSIS406; old row still has SSIS-406.
    env.upsert([_item(h, "SSIS-406", code_key="SSIS-406",
                      site_release_at=rel_new)], sid)
    env.upsert([_item(h_legacy, "SSIS-407", code_key="SSIS-407")], sid)
    env.upsert([_item(h_other, "SSIS-406", code_key="SSIS-406",
                      site_release_at=rel_other)], sid2)
    with db.session() as conn:
        conn.execute(
            "INSERT INTO site_codes(code_key, source_id, release_at) VALUES(?,?,?)",
            ("SSIS-406", sid, rel_legacy),
        )
        conn.execute(
            "INSERT INTO site_codes(code_key, source_id, release_at) VALUES(?,?,?)",
            ("SSIS-407", sid, rel_legacy),
        )

    body = _call("GET", f"/api/feed?source_id={sid}&all_versions=1&limit=10").json()
    same = [r for r in body["items"] if r["infohash"] == h]
    assert len(same) == 1
    assert same[0]["release_date"] == rel_new and same[0]["site_release_at"] == rel_new
    legacy_row = next(r for r in body["items"] if r["infohash"] == h_legacy)
    assert legacy_row["release_date"] == rel_legacy
    assert legacy_row["site_release_at"] == rel_legacy
    # Same-source only: sid2's 2026 date for the same code must not leak into sid.
    assert h not in {
        r["infohash"] for r in _call(
            "GET", f"/api/feed?source_id={sid}&all_versions=1&min_year=2025&limit=10"
        ).json()["items"]
    }
    assert h_legacy in {
        r["infohash"] for r in _call(
            "GET", f"/api/feed?source_id={sid}&all_versions=1&min_year=2022&limit=10"
        ).json()["items"]
    }
    other_body = _call(
        "GET", f"/api/feed?source_id={sid2}&all_versions=1&min_year=2026&limit=10"
    ).json()
    assert h_other in {r["infohash"] for r in other_body["items"]}
    assert h not in {r["infohash"] for r in other_body["items"]}

    for key, expected_h, expected_rel in (
        ("SSIS406", h, rel_new),
        ("SSIS-406", h, rel_new),
        ("SSIS407", h_legacy, rel_legacy),
        ("SSIS-407", h_legacy, rel_legacy),
    ):
        code_body = _call("GET", f"/api/codes/{key}?source_id={sid}").json()
        rows = [r for r in code_body["items"] if r["infohash"] == expected_h]
        assert len(rows) == 1, (key, code_body)
        assert rows[0]["release_date"] == expected_rel, (key, rows[0]["release_date"])

    vrows = repo.versions_for_codes(["SSIS406"], source_id=sid).get("SSIS406") or []
    assert len(vrows) == 1 and vrows[0]["infohash"] == h
    assert vrows[0]["site_release_at"] == rel_new

    # Deterministic repeat read: same row count, identity, and release date.
    again = _call("GET", f"/api/feed?source_id={sid}&all_versions=1&limit=10").json()
    assert [(r["infohash"], r["release_date"]) for r in again["items"]] == [
        (r["infohash"], r["release_date"]) for r in body["items"]
    ]


def test_legacy_identity_backfill_rejects_global_code_and_release_dates(env: _Env) -> None:
    s_a = env.source("javdb", "identity-a")
    s_b = env.source("javbus", "identity-b")
    h, h_miss, h_second = "fd" * 20, "fe" * 20, "ff" * 20
    rel_a, rel_miss, rel_second = _ts(2025, 4, 1), _ts(2024, 4, 1), _ts(2027, 4, 1)

    # A owns h with its own title/date.  Clear its source key so the
    # source_items backfill must recover display form from A's own title.
    env.upsert([_item(h, "AAA-001", published_at=rel_a)], s_a)
    env.upsert([_item(h_miss, "MIS-001", published_at=rel_miss)], s_a)
    # B sees the same hash and overwrites global code/title projection.
    env.upsert([_item(h, "BBB-002")], s_b)
    with db.session() as conn:
        conn.execute(
            "UPDATE source_items SET source_code_key='' WHERE source_id=? AND infohash=?",
            (s_a, h),
        )
        conn.execute(
            "UPDATE source_items SET title=NULL, version_title_raw=NULL, source_code_key='' "
            "WHERE source_id=? AND infohash=?", (s_a, h_miss)
        )
        conn.execute(
            "UPDATE torrents SET code_key='BBB002', title='BBB-002 global' WHERE infohash=?",
            (h,),
        )
        conn.execute(
            "UPDATE torrents SET title='MIS-001 global' WHERE infohash=?", (h_miss,)
        )
        for code, sid in (("AAA001", s_a), ("BBB002", s_b),
                          ("MIS001", s_a), ("KEEP001", s_a)):
            release = 12345 if code == "KEEP001" else None
            conn.execute(
                "INSERT INTO site_codes(code_key, source_id, release_at) VALUES(?,?,?)",
                (code, sid, release),
            )
        conn.execute("DELETE FROM settings WHERE key='migration.site_release_at'")

    db.init_db()
    with db.session() as conn:
        a_si = conn.execute(
            "SELECT source_code_key FROM source_items WHERE source_id=? AND infohash=?",
            (s_a, h),
        ).fetchone()
        miss_si = conn.execute(
            "SELECT source_code_key FROM source_items WHERE source_id=? AND infohash=?",
            (s_a, h_miss),
        ).fetchone()
        rels = {
            (int(r["source_id"]), r["code_key"]): r["release_at"]
            for r in conn.execute(
                "SELECT source_id, code_key, release_at FROM site_codes "
                "WHERE code_key IN ('AAA001','BBB002','MIS001','KEEP001')"
            )
        }
        marker = conn.execute(
            "SELECT value FROM settings WHERE key='migration.site_release_at'"
        ).fetchone()
    assert a_si["source_code_key"] == "AAA-001"
    assert not (miss_si["source_code_key"] or "")
    assert rels[(s_a, "AAA001")] == rel_a
    assert rels[(s_b, "BBB002")] is None
    assert rels[(s_a, "MIS001")] is None
    assert rels[(s_a, "KEEP001")] == 12345
    assert marker is not None

    # Second startup: marker blocks bulk repair of newly added legacy evidence.
    env.upsert([_item(h_second, "NEW-001", published_at=rel_second)], s_a)
    with db.session() as conn:
        conn.execute(
            "INSERT INTO site_codes(code_key, source_id, release_at) VALUES(?,?,NULL)",
            ("NEW001", s_a),
        )
    db.init_db()
    with db.session() as conn:
        second = conn.execute(
            "SELECT release_at FROM site_codes WHERE source_id=? AND code_key='NEW001'",
            (s_a,),
        ).fetchone()
        keep = conn.execute(
            "SELECT release_at FROM site_codes WHERE source_id=? AND code_key='AAA001'",
            (s_a,),
        ).fetchone()
    assert second["release_at"] is None
    assert keep["release_at"] == rel_a

def test_source_identity_blocks_overwritten_global_code_across_list_versions_and_deps(env: _Env) -> None:
    from app import repo_list, selector

    s_a = env.source("javdb", "cross-a")
    s_b = env.source("javbus", "cross-b")
    h_real, h_missing, h_own = "a1" * 20, "a2" * 20, "a3" * 20
    rel_2025, rel_2024 = _ts(2025, 1, 1), _ts(2024, 1, 1)

    # A already has a real BBB-002 work with rank/release/year evidence.
    env.upsert([_item(h_real, "BBB-002", published_at=rel_2025)], s_a)
    # A relation with no source-local identity: B overwrites the shared global
    # code to BBB-002, which must not attach it to A's real BBB-002 work.
    env.upsert([_item(h_missing, "AAA-001", published_at=rel_2024)], s_a)
    env.upsert([_item(h_missing, "BBB-002")], s_b)
    # A own identity AAA-001 whose global projection was overwritten by B.
    env.upsert([_item(h_own, "AAA-001", published_at=rel_2024)], s_a)
    env.upsert([_item(h_own, "BBB-002")], s_b)
    with db.session() as conn:
        conn.execute(
            "UPDATE source_items SET source_code_key=NULL, title=NULL, version_title_raw=NULL "
            "WHERE source_id=? AND infohash=?", (s_a, h_missing)
        )
        conn.execute(
            "UPDATE torrents SET code_key='BBB002', title='BBB-002 global' WHERE infohash IN (?,?)",
            (h_missing, h_own),
        )
        for code, rank, release in (("BBB002", 0, rel_2025), ("AAA001", 1, rel_2024)):
            conn.execute(
                "INSERT OR REPLACE INTO site_codes(code_key, source_id, site_rank, site_rank_at, "
                "site_rank_current, first_at, release_at) VALUES(?,?,?,?,?,?,?)",
                (code, s_a, rank, 100, 1, 100, release),
            )

    rows, _ = repo.list_torrents(
        limit=10, source_id=s_a, code_source_id=s_a,
        all_versions=True, sort="source_order",
    )
    by_hash = {r["infohash"]: r for r in rows}
    assert int(by_hash[h_real]["site_rank"]) == 0
    assert int(by_hash[h_real]["site_release_at"]) == rel_2025
    assert by_hash[h_missing]["site_rank"] is None
    assert by_hash[h_missing]["site_rank_at"] is None
    assert by_hash[h_missing]["site_release_at"] is None
    # A's own AAA-001 still gets its own rank/release despite the global rewrite.
    assert int(by_hash[h_own]["site_rank"]) == 1
    assert int(by_hash[h_own]["site_release_at"]) == rel_2024

    min_2025 = repo.list_torrents(
        limit=10, source_id=s_a, code_source_id=s_a,
        all_versions=True, sort="source_order", min_year=2025,
    )[0]
    assert {r["infohash"] for r in min_2025} == {h_real}
    min_2024 = repo.list_torrents(
        limit=10, source_id=s_a, code_source_id=s_a,
        all_versions=True, sort="source_order", min_year=2024,
    )[0]
    assert {r["infohash"] for r in min_2024} == {h_real, h_own}

    by_code = repo.list_torrents(
        limit=10, source_id=s_a, code_source_id=s_a,
        all_versions=True, code="BBB002",
    )[0]
    assert {r["infohash"] for r in by_code} == {h_real}
    by_code_own = repo.list_torrents(
        limit=10, source_id=s_a, code_source_id=s_a,
        all_versions=True, code="AAA001",
    )[0]
    assert {r["infohash"] for r in by_code_own} == {h_own}

    assert {r["infohash"] for r in repo.versions("BBB002", source_id=s_a)} == {h_real}
    assert {r["infohash"] for r in repo.versions("AAA001", source_id=s_a)} == {h_own}
    vfc = repo.versions_for_codes(["BBB002", "AAA001"], source_id=s_a)
    assert {r["infohash"] for r in vfc.get("BBB002") or []} == {h_real}
    assert {r["infohash"] for r in vfc.get("AAA001") or []} == {h_own}
    assert {r["infohash"] for r in selector.version_rows("BBB002", source_id=s_a)} == {h_real}
    assert {r["infohash"] for r in selector.version_rows("AAA001", source_id=s_a)} == {h_own}

    feed_bbb = _call(
        "GET", f"/api/feed?source_id={s_a}&code=BBB002&all_versions=1&limit=10"
    ).json()
    assert {r["infohash"] for r in feed_bbb["items"]} == {h_real}
    feed_aaa = _call(
        "GET", f"/api/feed?source_id={s_a}&code=AAA001&all_versions=1&limit=10"
    ).json()
    assert {r["infohash"] for r in feed_aaa["items"]} == {h_own}
    codes_bbb = _call("GET", f"/api/codes/BBB002?source_id={s_a}").json()
    assert {r["infohash"] for r in codes_bbb["all_items"]} == {h_real}
    codes_aaa = _call("GET", f"/api/codes/AAA001?source_id={s_a}").json()
    assert {r["infohash"] for r in codes_aaa["all_items"]} == {h_own}
    assert {r["infohash"] for r in codes_aaa["items"]} == {h_own}
    assert {r["infohash"] for r in codes_bbb["items"]} == {h_real}

    cov = repo_list.source_coverage(s_a)
    assert cov["views"]["total"] == 3
    assert cov["source_groups"] == 3


def test_suspicious_existing_source_key_requires_own_evidence_and_preserves_nonempty(env: _Env) -> None:
    sid = env.source("javdb", "repair-existing")
    h_sus, h_hyphen, h_existing = "b1" * 20, "b2" * 20, "b3" * 20
    rel_sus, rel_hyphen, rel_existing = _ts(2023, 1, 1), _ts(2024, 1, 1), _ts(2025, 1, 1)

    env.upsert([_item(h_sus, "AAA-001", published_at=rel_sus)], sid)
    env.upsert([_item(h_hyphen, "SSIS-406", code_key="SSIS-406",
                      published_at=rel_hyphen)], sid)
    env.upsert([_item(h_existing, "SSIS-407", code_key="SSIS-407",
                      published_at=rel_existing)], sid)
    with db.session() as conn:
        # Suspicious existing key copied from an older global projection.
        conn.execute(
            "UPDATE source_items SET source_code_key='BBB002' "
            "WHERE source_id=? AND infohash=?", (sid, h_sus)
        )
        conn.execute(
            "UPDATE torrents SET code_key='BBB002', title='BBB-002 global' WHERE infohash=?",
            (h_sus,)
        )
        # Non-empty existing key without own title evidence must stay verbatim.
        conn.execute(
            "UPDATE source_items SET title=NULL, version_title_raw=NULL "
            "WHERE source_id=? AND infohash=?", (sid, h_existing)
        )
        for code in ("AAA001", "BBB002", "SSIS406", "SSIS407"):
            conn.execute(
                "INSERT OR IGNORE INTO site_codes(code_key, source_id, release_at) VALUES(?,?,NULL)",
                (code, sid),
            )
        conn.execute("DELETE FROM settings WHERE key='migration.site_release_at'")

    db.init_db()
    with db.session() as conn:
        keys = {
            r["infohash"]: r["source_code_key"]
            for r in conn.execute(
                "SELECT infohash, source_code_key FROM source_items WHERE source_id=?",
                (sid,),
            )
        }
        rels = {
            r["code_key"]: r["release_at"]
            for r in conn.execute(
                "SELECT code_key, release_at FROM site_codes WHERE source_id=?", (sid,)
            )
        }
    # Suspicious BBB002 is repaired from own title evidence; matching legacy
    # hyphen key and existing non-empty key without own evidence are untouched.
    assert keys[h_sus] == "AAA-001"
    assert keys[h_hyphen] == "SSIS-406"
    assert keys[h_existing] == "SSIS-407"
    assert rels["AAA001"] == rel_sus
    assert rels["BBB002"] is None
    assert rels["SSIS406"] == rel_hyphen
    assert rels["SSIS407"] == rel_existing

def test_single_source_identity_never_infers_from_owned_global_code(env: _Env) -> None:
    from app import repo_list, selector

    s_a = env.source("javdb", "owned-global-a")
    s_b = env.source("javbus", "owned-global-b")
    h = "c4" * 20
    rel = _ts(2025, 1, 1)
    env.upsert([_item(h, "AAA-001", published_at=rel)], s_a)
    env.upsert([_item(h, "BBB-002")], s_b)
    with db.session() as conn:
        conn.execute(
            "UPDATE source_items SET source_code_key=NULL, title=NULL, version_title_raw=NULL "
            "WHERE source_id=? AND infohash=?", (s_a, h)
        )
        conn.execute(
            "INSERT OR REPLACE INTO site_codes(code_key, source_id, site_rank, site_rank_at, "
            "site_rank_current, first_at, release_at) VALUES(?,?,?,?,?,?,?)",
            ("BBB002", s_a, 0, 100, 1, 100, rel),
        )
    # torrents.source_id stays the first source A; this must not license a
    # global-key inference for A's identity-less relation.
    assert int(repo.get(h)["source_id"]) == s_a
    rows, _ = repo.list_torrents(
        limit=10, source_id=s_a, code_source_id=s_a,
        all_versions=True, sort="source_order",
    )
    row = next(r for r in rows if r["infohash"] == h)
    assert row["site_rank"] is None
    assert row["site_rank_at"] is None
    assert row["site_release_at"] is None
    assert repo.list_torrents(
        limit=10, source_id=s_a, code_source_id=s_a,
        all_versions=True, min_year=2025,
    )[0] == []
    assert repo.list_torrents(
        limit=10, source_id=s_a, code_source_id=s_a,
        all_versions=True, code="BBB002",
    )[0] == []
    assert repo.versions("BBB002", source_id=s_a) == []
    assert (repo.versions_for_codes(["BBB002"], source_id=s_a).get("BBB002") or []) == []
    assert selector.version_rows("BBB002", source_id=s_a) == []
    feed = _call(
        "GET", f"/api/feed?source_id={s_a}&code=BBB002&all_versions=1&limit=10"
    ).json()
    assert feed["items"] == []
    assert _call("GET", f"/api/codes/BBB002?source_id={s_a}").status_code == 404
    assert repo_list.source_coverage(s_a)["views"]["total"] == 1


def test_migrated_copy_drops_udf_indexes_and_accepts_old_connection_writes(monkeypatch, tmp_path) -> None:
    db_path = tmp_path / "migrated-old-writer.db"
    monkeypatch.setattr(config, "DB_PATH", db_path)
    db.init_db()
    # Simulate a copy migrated by the previous iteration that still has the
    # UDF expression indexes; the next migration must remove them.
    with db.session() as conn:
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_sc_source_norm "
            "ON site_codes(source_id, suk_code_key(code_key))"
        )
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_si_source_code_norm "
            "ON source_items(source_id, suk_source_code_key(source_code_key, version_title_raw, title))"
        )
        conn.execute(
            "INSERT INTO sources(id,name,url,enabled,kind,params,created_at) "
            "VALUES(1,'old','https://example.invalid',1,'javbus','{}',1)"
        )
    db.init_db()
    # Raw old-image connection: none of the new suk_* UDFs are registered.
    old = sqlite3.connect(db_path)
    indexes = {r[0] for r in old.execute("SELECT name FROM sqlite_master WHERE type='index'")}
    assert "idx_sc_source_norm" not in indexes
    assert "idx_si_source_code_norm" not in indexes
    persistent_udf = [
        r[0] for r in old.execute(
            "SELECT name FROM sqlite_master WHERE type IN ('index','trigger','view') "
            "AND COALESCE(sql,'') LIKE '%suk_%'"
        )
    ]
    assert persistent_udf == []
    h = "d4" * 20
    old.execute(
        "INSERT INTO source_items(source_id,infohash,first_at,title,url) VALUES(?,?,?,?,?)",
        (1, h, 1, "OLD-001 synthetic", "https://example.invalid/v"),
    )
    old.execute(
        "UPDATE source_items SET title='OLD-001 updated' WHERE source_id=1 AND infohash=?",
        (h,),
    )
    old.execute(
        "INSERT INTO site_codes(code_key,source_id,site_rank,site_rank_at,first_at,release_at) "
        "VALUES(?,?,?,?,?,?)", ("OLD001", 1, 0, 100, 100, 123)
    )
    old.execute(
        "UPDATE site_codes SET release_at=456 WHERE source_id=1 AND code_key='OLD001'"
    )
    old.commit()
    si = old.execute(
        "SELECT title FROM source_items WHERE source_id=1 AND infohash=?", (h,)
    ).fetchone()
    sc = old.execute(
        "SELECT release_at FROM site_codes WHERE source_id=1 AND code_key='OLD001'"
    ).fetchone()
    old.close()
    assert si[0] == "OLD-001 updated"
    assert sc[0] == 456

