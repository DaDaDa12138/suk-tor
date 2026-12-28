"""Contract checks for /api/codes/{key} discover window semantics.

Covers omitted days (default 7-day discovery window), explicit days=1, an
out-of-window version, and non-discover mode staying unchanged.
"""
from __future__ import annotations

import asyncio
import time
import uuid

import httpx

from app import db, repo, sources
from app.main import app

GIB = 1024 ** 3


def _call(path: str) -> dict:
    async def run() -> httpx.Response:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://suk.test") as client:
            return await client.get(path)

    resp = asyncio.run(run())
    assert resp.status_code == 200, resp.text
    return resp.json()


def _item(h: str, title: str, code: str, code_key: str, ts: int) -> dict:
    return {
        "infohash": h,
        "title": title,
        "code": code,
        "code_key": code_key,
        "view_url": f"https://example.invalid/view/{h}",
        "magnet": f"magnet:?xt=urn:btih:{h}",
        "category_id": "2_2",
        "category_name": "Real Life - Videos",
        "size_bytes": 4 * GIB,
        "seeders": 3,
        "published_at": ts,
        "time_kind": "trusted",
        "trusted": True,
    }


def test_code_discover_default_days_aligns_hit_and_window() -> None:
    db.init_db()
    tag = f"{uuid.uuid4().int % 900000 + 100000}"
    code = f"WND-{tag}"
    code_key = f"WND{tag}"
    src = sources.save_source({
        "name": f"Window fixture {tag}",
        "kind": "rss",
        "url": f"https://example.invalid/{tag}/rss",
    })
    sid = int(src["id"])
    anchor = int(time.time()) + 10
    specs = (
        ("recent", anchor - 12 * 3600),
        ("day3", anchor - 3 * 86400),
        ("day6", anchor - 6 * 86400),
        ("old", anchor - 8 * 86400),
    )
    hashes = {name: f"{i:02x}" * 20 for i, (name, _ts) in enumerate(specs, start=1)}
    try:
        repo.upsert_items(
            [_item(hashes[name], f"{code} {name}", code, code_key, ts) for name, ts in specs],
            source_id=sid,
        )
        with db.session() as conn:
            for name, ts in specs:
                h = hashes[name]
                conn.execute(
                    "UPDATE torrents SET first_seen=?, source_id=? WHERE infohash=?",
                    (ts, sid, h),
                )
                conn.execute(
                    "INSERT OR REPLACE INTO source_items"
                    "(source_id,infohash,source_code_key,first_at,title,size_bytes,magnet)"
                    " VALUES(?,?,?,?,?,?,?)",
                    (sid, h, code, ts, f"{code} {name}", 4 * GIB,
                     f"magnet:?xt=urn:btih:{h}"),
                )

        # Omitted days in discover mode must use the same 7-day window for
        # window_items and hit_items: day-2..7 versions are hittable, old is out.
        body = _call(f"/api/codes/{code_key}?discover=all&window_anchor={anchor}")
        assert body["scope"]["days"] == 7
        assert body["discover"]["days"] == 7
        assert body["window_count"] == 3
        assert body["hit_count"] == 3
        assert body["all_count"] == 4
        window_hashes = {row["infohash"] for row in body["window_items"]}
        hit_hashes = {row["infohash"] for row in body["hit_items"]}
        assert window_hashes == hit_hashes == {
            hashes["recent"], hashes["day3"], hashes["day6"],
        }
        assert hashes["old"] not in window_hashes
        assert hashes["old"] not in hit_hashes
        assert hashes["old"] in {row["infohash"] for row in body["all_items"]}

        # Explicit days=1 still respects the 1-day window for both layers.
        one = _call(
            f"/api/codes/{code_key}?discover=all&days=1&window_anchor={anchor}"
        )
        assert one["scope"]["days"] == 1 and one["discover"]["days"] == 1
        assert one["window_count"] == 1 and one["hit_count"] == 1
        assert {row["infohash"] for row in one["window_items"]} == {hashes["recent"]}
        assert {row["infohash"] for row in one["hit_items"]} == {hashes["recent"]}

        # Non-discover mode stays unchanged: no discovery window, all versions hit.
        plain = _call(f"/api/codes/{code_key}")
        assert "discover" not in plain
        assert plain["scope"]["discover"] is None
        assert plain["scope"]["days"] is None
        assert plain["window_items"] == [] and plain["window_count"] == 0
        assert plain["hit_count"] == plain["all_count"] == 4
        assert {row["infohash"] for row in plain["hit_items"]} == set(hashes.values())
    finally:
        with db.session() as conn:
            for h in hashes.values():
                conn.execute("DELETE FROM torrents WHERE infohash=?", (h,))
            conn.execute("DELETE FROM source_items WHERE source_id=?", (sid,))
            conn.execute("DELETE FROM sources WHERE id=?", (sid,))
