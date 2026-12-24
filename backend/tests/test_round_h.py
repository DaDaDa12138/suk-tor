"""v2026-12-17h 回归：逐来源证据选项、来源视图位次/时间语义与优选边界。"""
from __future__ import annotations

import asyncio
import time
from typing import Any

import httpx
import pytest

from app import db, repo, selector
from app.main import app

GIB = 1024**3


def _source(name: str = "jd", kind: str = "javdb", enabled: int = 1) -> int:
    with db.session() as conn:
        return int(conn.execute(
            "INSERT INTO sources(name,url,enabled,kind,params,created_at) VALUES(?,?,?,?,?,?)",
            (name, f"https://example.test/{name}", enabled, kind, "{}", int(time.time())),
        ).lastrowid)


def _item(h: str, code: str, size: int, title: str | None = None, **extra: Any) -> dict[str, Any]:
    return {
        "infohash": h, "title": title or f"{code} 1080p", "view_url": f"https://example.test/v/{h}",
        "magnet": "magnet:?xt=urn:btih:" + h, "size_bytes": size, "seeders": 1,
        "leechers": 0, "completed": 0, "code": code, "code_key": code.replace("-", ""),
        "tags": "1080p", "version_tags": "1080p", **extra,
    }


@pytest.fixture(autouse=True)
def _clean():
    db.init_db()
    tables = ("deferred_downloads", "source_items", "torrents", "sources", "site_codes")
    with db.session() as conn:
        for t in tables:
            conn.execute(f"DELETE FROM {t}")
    yield
    with db.session() as conn:
        for t in tables:
            conn.execute(f"DELETE FROM {t}")


def _call(method: str, path: str, **kwargs: Any) -> httpx.Response:
    async def run() -> httpx.Response:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://suk.test") as client:
            return await client.request(method, path, **kwargs)
    return asyncio.run(run())


def test_source_options_isolate_multi_source_evidence_and_disabled():
    a = _source("JavDB 主源")
    b = _source("RSS 镜像", kind="nyaa")
    c = _source("https://user:pass@mirror.test/rss?token=secret", kind="nyaa", enabled=0)
    h = "c1" * 20
    repo.upsert_items([_item(h, "CCC-001", 5 * GIB, "CCC-001 1080p 主源")], source_id=a)
    repo.upsert_items([_item(h, "CCC-001", 25 * GIB, "CCC-001 2160p 镜像")], source_id=b)
    repo.upsert_items([_item(h, "CCC-001", 6 * GIB, "CCC-001 1080p 禁用")], source_id=c)

    base = repo.get(h)
    opts = {o["source_id"]: o for o in selector.source_options([base])[h]}
    assert set(opts) == {a, b, c}
    assert opts[a]["size_bytes"] == 5 * GIB and opts[b]["size_bytes"] == 25 * GIB
    assert opts[a]["title"] == "CCC-001 1080p 主源" and opts[b]["title"] == "CCC-001 2160p 镜像"
    assert opts[a]["evidence_rev"] != opts[b]["evidence_rev"]
    assert opts[a]["enabled"] is True and opts[c]["enabled"] is False
    assert opts[a]["eligible"] is True and opts[b]["eligible"] is False
    assert "oversize_confirmation_required" in opts[b]["reasons"]
    # Legacy source names may be full URLs; never leak credentials or tokens.
    assert "http" not in opts[c]["name"] and "secret" not in opts[c]["name"]
    assert "pass" not in opts[c]["name"]

    # Two enabled sources for one hash -> the caller must choose explicitly.
    ambiguous = selector.resolve_candidate(h)
    assert not ambiguous["ok"] and ambiguous["error_code"] == "source_required"
    ok_a = selector.resolve_candidate(h, a, opts[a]["evidence_rev"])
    assert ok_a["ok"] and ok_a["source_id"] == a and ok_a["row"]["title"] == "CCC-001 1080p 主源"
    # Evidence from B must never authorize A.
    wrong = selector.resolve_candidate(h, a, opts[b]["evidence_rev"])
    assert not wrong["ok"] and wrong["error_code"] == "evidence_changed"

    # Disabling B leaves exactly one enabled relation; the UI still shows B as disabled.
    with db.session() as conn:
        conn.execute("UPDATE sources SET enabled=0 WHERE id=?", (b,))
    unique = selector.resolve_candidate(h)
    assert unique["ok"] and unique["source_id"] == a
    opts2 = {o["source_id"]: o for o in selector.source_options([base])[h]}
    assert opts2[b]["enabled"] is False and opts2[b]["size_bytes"] == 25 * GIB


def test_source_options_live_stats_apply_per_option_without_crossing_evidence():
    a = _source("JavDB 主源")
    b = _source("RSS 镜像", kind="nyaa")
    h = "c2" * 20
    repo.upsert_items([_item(h, "CCC-002", 5 * GIB, "CCC-002 1080p")], source_id=a)
    repo.upsert_items([_item(h, "CCC-002", 25 * GIB, "CCC-002 2160p")], source_id=b)
    now = 1_800_000_000
    stats = {h: {"seeders": 5, "leechers": 1, "completed": 3, "checked_at": now - 10}}
    opts = {o["source_id"]: o for o in selector.source_options([repo.get(h)], stats, now=now)[h]}
    assert opts[a]["availability"] == "available" and opts[a]["sendable"] is True
    assert opts[b]["availability"] == "available" and opts[b]["sendable"] is False
    assert opts[b]["eligible"] is False and "oversize_confirmation_required" in opts[b]["reasons"]

    # Expired measurement is distinct from measured zero and never stays sendable.
    stale = {h: {"seeders": 5, "leechers": 0, "completed": 0, "checked_at": now - 3600}}
    opts_stale = {o["source_id"]: o for o in selector.source_options([repo.get(h)], stale, now=now)[h]}
    assert opts_stale[a]["availability"] == "expired" and opts_stale[a]["sendable"] is False
    assert "probe_expired" in opts_stale[a]["reasons"]

    zero = {h: {"seeders": 0, "leechers": 0, "completed": 0, "checked_at": now - 10}}
    opts_zero = {o["source_id"]: o for o in selector.source_options([repo.get(h)], zero, now=now)[h]}
    assert opts_zero[a]["availability"] == "insufficient" and opts_zero[a]["sendable"] is False
    assert "seeders_below_threshold" in opts_zero[a]["reasons"]


def test_preferred_size_boundaries_are_binary_gib():
    sid = _source("jd")
    rows = [
        ("d1" * 20, "DDD-001", GIB - 1),
        ("d2" * 20, "DDD-002", GIB),
        ("d3" * 20, "DDD-003", 10 * GIB - 1),
        ("d4" * 20, "DDD-004", 10 * GIB),
    ]
    repo.upsert_items([_item(h, code, size) for h, code, size in rows], source_id=sid)
    got, total = repo.list_torrents(limit=50, preferred="preferred", all_versions=True)
    assert total == 2 and {r["infohash"] for r in got} == {"d2" * 20, "d3" * 20}
    excluded, total_ex = repo.list_torrents(limit=50, preferred="excluded", all_versions=True)
    assert total_ex == 2 and {r["infohash"] for r in excluded} == {"d1" * 20, "d4" * 20}


def test_source_view_rank_and_time_never_fall_back_to_global_or_owner():
    sid = _source("JavDB 主源")
    h1, h2 = "e1" * 20, "e2" * 20
    repo.upsert_items([
        _item(h1, "EEE-001", 5 * GIB, "EEE-001 1080p"),
        _item(h2, "EEE-002", 5 * GIB, "EEE-002 1080p"),
    ], source_id=sid)
    with db.session() as conn:
        conn.execute("UPDATE source_items SET first_at=1500 WHERE source_id=? AND infohash=?", (sid, h1))
        conn.execute("UPDATE source_items SET first_at=2500 WHERE source_id=? AND infohash=?", (sid, h2))
        # Owner/global site_rank belongs to another site's row; a source view must not borrow it.
        conn.execute("UPDATE torrents SET first_seen=9000, site_rank=1, site_rank_at=9999")

    rows, _ = repo.list_torrents(limit=50, source_id=sid, code_source_id=sid, sort="source_order", all_versions=True)
    by_hash = {r["infohash"]: r for r in rows}
    assert by_hash[h1]["site_rank"] is None and by_hash[h1]["site_rank_at"] is None
    assert by_hash[h1]["site_first_at"] == 1500
    assert by_hash[h2]["site_rank"] is None

    # Without confirmed site_codes rank, "added" uses source first_at, not global rank/time.
    added, _ = repo.list_torrents(limit=50, source_id=sid, code_source_id=sid, sort="added", all_versions=True)
    assert [r["infohash"] for r in added] == [h2, h1]

    with db.session() as conn:
        conn.execute(
            "INSERT INTO site_codes(code_key,source_id,site_rank,site_rank_at,first_at) VALUES(?,?,?,?,?)",
            ("EEE001", sid, 2, 6000, 1500),
        )
    rows2, _ = repo.list_torrents(limit=50, source_id=sid, code_source_id=sid, sort="source_order", all_versions=True)
    by_hash2 = {r["infohash"]: r for r in rows2}
    assert by_hash2[h1]["site_rank"] == 2 and by_hash2[h1]["site_rank_at"] == 6000
    assert by_hash2[h2]["site_rank"] is None
    assert [r["infohash"] for r in rows2] == [h1, h2]
    added2, _ = repo.list_torrents(limit=50, source_id=sid, code_source_id=sid, sort="added", all_versions=True)
    assert [r["infohash"] for r in added2] == [h1, h2]

    # API DTO for a source view uses the source's own first_seen, never the global fallback.
    body = _call("GET", "/api/feed", params={"source_id": sid, "all_versions": 1, "limit": 50}).json()
    item = next(i for i in body["items"] if i["infohash"] == h1)
    assert item["source_view"] is True
    assert item["source_first_seen_at"] == 1500 and item["first_seen"] == 1500
    assert item["global_first_seen_at"] == 9000
    assert len(item["source_options"]) >= 1


def test_feed_code_and_torrent_dto_expose_per_source_options():
    a = _source("JavDB 主源")
    b = _source("RSS 镜像", kind="nyaa")
    h = "f1" * 20
    repo.upsert_items([_item(h, "FFF-001", 5 * GIB, "FFF-001 1080p")], source_id=a)
    repo.upsert_items([_item(h, "FFF-001", 25 * GIB, "FFF-001 2160p")], source_id=b)

    feed = _call("GET", "/api/feed", params={"all_versions": 1, "limit": 50}).json()
    card = next(i for i in feed["items"] if i["infohash"] == h)
    assert {o["source_id"] for o in card["source_options"]} == {a, b}

    code = _call("GET", "/api/codes/FFF-001").json()
    opts = code["items"][0]["source_options"]
    assert {o["source_id"] for o in opts} == {a, b}
    assert sorted(o["size_bytes"] for o in opts) == [5 * GIB, 25 * GIB]

    detail = _call("GET", f"/api/torrents/{h}").json()
    assert {o["source_id"] for o in detail["source_options"]} == {a, b}
    # No credentials/URLs leak through option names or evidence fields.
    for o in detail["source_options"]:
        assert "magnet:" not in str(o.get("title") or "")
        assert "http" not in str(o.get("name") or "")
