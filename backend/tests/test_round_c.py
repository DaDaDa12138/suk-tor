"""v2026-12-17c 回归：多版本解析、时间语义、增量复检、旧候补复核与只读边界。"""
from __future__ import annotations

import asyncio
import time
from datetime import datetime, timezone

import pytest

from app import db, deferred, repo, sites, selector

GIB = 1024**3

LIST = """
<html><body><div class="movie-list">
  <a href="/v/AAA111" class="box">
    <div class="cover"><img src="https://img.test/a.jpg"></div>
    <div class="video-title"><strong>AAA-001</strong> Work Title</div>
    <div class="meta">2026-10-06</div>
    <div class="tags"><span class="tag">含磁鏈</span></div>
  </a>
</div></body></html>
"""

DETAIL = """
<html><body><h2 class="title">AAA-001 Work Title</h2>
<div class="magnet-name" data-size="8GB">
  <a href="magnet:?xt=urn:btih:{h1}">2160p</a>
  <span class="tag">4K</span><span class="time" data-time="2026-12-01 10:00:00+08:00"></span>
</div>
<div class="magnet-name" data-size="6GiB">
  <a href="magnet:?xt=urn:btih:{h2}">1080p</a>
  <span class="tag">1080p</span>
</div>
<div class="magnet-name" data-size="25GB">
  <a href="magnet:?xt=urn:btih:{h3}">2160p</a>
  <span class="tag">2160p</span>
</div>
<div class="magnet-name" data-size="5GB">
  <a href="magnet:?xt=urn:btih:zzzzzzzzzzzzzzzzzzzzzzzzzzzzzzzzzzzzzzzz">bad</a>
</div>
</body></html>
"""


def _source(kind: str = "javdb") -> int:
    with db.session() as conn:
        cur = conn.execute(
            "INSERT INTO sources(name, url, enabled, kind, params, created_at) VALUES(?,?,?,?,?,?)",
            (f"round-c-{kind}", f"https://example.test/{kind}", 1, kind, "{}", int(time.time())),
        )
        return int(cur.lastrowid)


def test_javdb_parses_every_row_with_own_time_and_keeps_out_of_range(monkeypatch) -> None:
    h1, h2, h3 = "1" * 40, "2" * 40, "3" * 40
    detail = DETAIL.format(h1=h1, h2=h2, h3=h3)

    async def fake_get(url, **kwargs):
        body = detail if "/v/" in url else LIST
        return body.encode(), "text/html", url

    monkeypatch.setattr(sites.net, "get", fake_get)
    sid = _source()
    stats: dict = {}
    items = asyncio.run(sites.fetch("javdb", {"id": sid, "kind": "javdb", "params": {"scope": "censored", "pages": 1}}, stats_out=stats))

    by_hash = {it["infohash"]: it for it in items}
    assert set(by_hash) == {h1, h2, h3}
    assert by_hash[h1]["size_bytes"] == 8 * GIB
    assert by_hash[h1]["torrent_posted_at"] == int(datetime(2026, 12, 1, 2, 0, tzinfo=timezone.utc).timestamp())
    assert by_hash[h1]["time_kind"] == "source_published"
    assert by_hash[h1]["time_precision"] == "second"
    assert "4K" in by_hash[h1]["version_tags"]
    assert by_hash[h2]["size_bytes"] == 6 * GIB
    assert by_hash[h2]["torrent_posted_at"] is None
    assert by_hash[h2]["time_kind"] == "first_seen"
    assert by_hash[h2]["published_at"] > 0  # work release date is kept separately
    assert by_hash[h3]["size_bytes"] == 25 * GIB  # stored, never sendable
    assert not selector.size_eligible(by_hash[h3]["size_bytes"])
    assert stats["magnets_parsed"] == 3
    assert stats["out_of_range"] == 1
    assert stats["unknown_time"] == 2
    assert stats["invalid_hash"] == 1
    assert stats["details_success"] == 1
    sites.javdb_commit_success(sid, stats.get("_detail_success") or [])

    # Second run inside TTL: committed success is covered, not re-added to the
    # pending plan and not counted as cooldown-blocked work.
    stats2: dict = {}
    asyncio.run(sites.fetch("javdb", {"id": sid, "kind": "javdb", "params": {"scope": "censored", "pages": 1}}, stats_out=stats2))
    assert stats2["details_planned"] == 0
    assert stats2["pending_total"] == 0
    assert stats2["pending_redundant"] == 0

    # Expire the TTL: bounded known-code recheck happens and reports counters.
    with db.session() as conn:
        conn.execute("UPDATE detail_state SET next_recheck_at=0, cooldown_until=0 WHERE source_id=?", (sid,))
    stats3: dict = {}
    asyncio.run(sites.fetch("javdb", {"id": sid, "kind": "javdb", "params": {"scope": "censored", "pages": 1}}, stats_out=stats3))
    assert stats3["details_planned"] == 1
    assert stats3["known_rechecks"] == 1
    assert stats3["known_recheck_success"] == 1


def test_legacy_waiting_policy_blocked_and_not_due() -> None:
    sid = _source("javdb")
    h_big = "4" * 40
    with db.session() as conn:
        conn.execute("DELETE FROM deferred_downloads WHERE infohash=?", (h_big,))
        conn.execute(
            """INSERT INTO deferred_downloads(infohash, code_key, code, title, size_bytes,
                   status, policy_state, policy_reason, attempts, first_at, last_at, next_at)
               VALUES(?,?,?,?,?,'waiting','legacy_review','升级前候补',0,?,?,?)""",
            (h_big, "AAA001", "AAA-001", "legacy", 25 * GIB, 100, 100, 0),
        )
    rows = deferred.due(now=10_000)
    assert h_big not in {r["infohash"] for r in rows}
    with db.session() as conn:
        row = dict(conn.execute("SELECT * FROM deferred_downloads WHERE infohash=?", (h_big,)).fetchone())
    pub = deferred.public_item(row, now=10_000, enabled=True, alive=True)
    assert pub["policy_state"] == "legacy_review"
    assert pub["retry_action"] == "requeue"
    assert pub["auto_execute"] is False
    assert pub["checking"] is False
    # disabled/worker stopped must not offer a bypass
    assert deferred.public_item(row, now=10_000, enabled=False, alive=True)["retry_allowed"] is False
    assert deferred.public_item(row, now=10_000, enabled=True, alive=False)["retry_allowed"] is False


def test_unknown_rss_time_stays_unknown_not_now(monkeypatch) -> None:
    from app import feed

    xml = b"""<?xml version="1.0"?><rss version="2.0" xmlns:nyaa="https://sukebei.nyaa.si/xmlns/nyaa"><channel><item>
      <title>AAA-001 no date</title><link>https://example.test/x</link>
      <nyaa:infoHash>5555555555555555555555555555555555555555</nyaa:infoHash>
    </item></channel></rss>"""
    items = feed.parse_rss(xml.decode())
    assert items and items[0]["published_at"] == 0
    assert items[0]["torrent_posted_at"] is None
    assert items[0]["time_kind"] == "unknown"


def test_qbit_legacy_control_routes_require_auth_and_return_410(monkeypatch) -> None:
    from app import auth, settings_store
    from app.main import app
    import httpx

    settings_store.set_many({"auth.enabled": True, "auth.token": "round-c-token"})
    auth.reset_limits()

    async def go():
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://t") as client:
            path = f"/api/downloads/{'a' * 40}/stop"
            unauth = await client.post(path)
            authed = await client.post(path, headers={"x-suk-token": "round-c-token"})
            return unauth, authed

    unauth, authed = asyncio.run(go())
    assert unauth.status_code in (401, 403)
    assert authed.status_code == 410
    assert authed.json()["code"] == "qbit_control_removed"
