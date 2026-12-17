import asyncio
import time

import httpx
import pytest

from app import db, numbering, repo
from app.main import app


def call(method: str, path: str, **kw):
    async def run():
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://t") as client:
            return await client.request(method, path, **kw)

    return asyncio.run(run())


def _seed(infohash: str, title: str, *, code: str, key: str, published: int | None = None) -> None:
    now = published or int(time.time())
    with db.session() as conn:
        conn.execute(
            """INSERT OR REPLACE INTO torrents(
                   infohash, title, view_url, size_bytes, seeders, leechers, published_at,
                   first_seen, last_seen, code, code_key)
               VALUES(?,?,?,?,?,?,?,?,?,?,?)""",
            (infohash, title, "https://example/view/1", 1024, 1, 0, now, now, now, code, key),
        )


def test_record_code_accumulates_and_reblocks() -> None:
    repo.record_code("SSIS858", "SSIS-858", infohash="a" * 40, title="t1")
    repo.record_code("SSIS858", "SSIS-858", infohash="b" * 40, title="t2", status="exists")
    rows, total = repo.list_downloaded_codes()
    assert total == 1
    row = rows[0]
    assert row["times"] == 2
    assert row["status"] == "exists"
    assert row["infohash"] == "b" * 40
    assert row["blocked"] == 1

    repo.unblock_code("SSIS858")
    assert repo.code_blocked_set() == set()
    assert repo.code_downloaded("SSIS858") is True  # 解除只是不再挡，还知道下过

    repo.record_code("SSIS858", "SSIS-858", status="added")
    assert repo.code_blocked_set() == {"SSIS858"}
    assert repo.list_downloaded_codes()[0][0]["times"] == 3


def test_unblock_all_and_search() -> None:
    repo.record_code("SSIS858", "SSIS-858")
    repo.record_code("ABW249", "ABW-249")
    assert len(repo.code_blocked_set()) == 2
    assert repo.list_downloaded_codes("abw")[1] == 1
    assert repo.unblock_all_codes() == 2
    assert repo.code_blocked_set() == set()


def test_api_add_export_and_delete() -> None:
    r = call("POST", "/api/downloaded-codes", json={"code": "FC2-PPV-5004007"})
    assert r.status_code == 200, r.text
    key = r.json()["code_key"]
    assert key == numbering.parse_code("FC2-PPV-5004007")[1]

    body = call("GET", "/api/downloaded-codes").json()
    assert body["total"] == 1
    assert body["blocked"] == 1
    assert body["items"][0]["code"] == "FC2-PPV-5004007"

    csv_resp = call("GET", "/api/downloaded-codes/export")
    assert csv_resp.status_code == 200
    assert "code_key" in csv_resp.text
    assert key in csv_resp.text

    assert call("POST", "/api/downloaded-codes", json={"code": "??"}).status_code == 400
    assert call("DELETE", f"/api/downloaded-codes/{key}").status_code == 200
    assert call("DELETE", "/api/downloaded-codes/NOPE").status_code == 404
    assert repo.code_blocked_set() == set()


def test_migration_backfills_from_download_log() -> None:
    _seed("c" * 40, "+++ SSIS-858 4K", code="SSIS-858", key="SSIS858")
    with db.session() as conn:
        conn.execute("DELETE FROM downloaded_codes")
        conn.execute("DELETE FROM settings WHERE key LIKE 'migration.downloaded_codes%'")
        conn.execute(
            "INSERT INTO download_log(infohash, added_at, status, finished_at) VALUES(?,?,?,?)",
            ("c" * 40, 1000, "completed", 2000),
        )
        db._migrate(conn)
        row = conn.execute("SELECT * FROM downloaded_codes WHERE code_key='SSIS858'").fetchone()
    assert row is not None
    assert row["status"] == "completed"
    assert row["finished_at"] == 2000
    assert row["blocked"] == 1


def test_record_code_for_skips_items_without_code() -> None:
    _seed("d" * 40, "no code here", code=None, key=None)
    repo.record_code_for("d" * 40, status="added")
    assert repo.list_downloaded_codes()[1] == 0


def test_mark_removed_keeps_code_blocked() -> None:
    _seed("e" * 40, "+++ ABW-249", code="ABW-249", key="ABW249")
    repo.log_download("e" * 40, qbit_hash="e" * 40, savepath="/d", category="suk", status="added")
    repo.record_code_for("e" * 40, status="added")
    repo.mark_removed("e" * 40)
    row = repo.list_downloaded_codes()[0][0]
    assert row["status"] == "removed"
    assert row["blocked"] == 1


@pytest.fixture()
def live_cache():
    from app.api import codes as codes_api

    codes_api._LIVE_CACHE.clear()
    codes_api._LIVE_INFLIGHT.clear()
    codes_api._LIVE_SEMAPHORES.clear()
    yield codes_api
    codes_api._LIVE_CACHE.clear()
    codes_api._LIVE_INFLIGHT.clear()
    codes_api._LIVE_SEMAPHORES.clear()


def _live_fixture(monkeypatch, api, *, delay: float = 0.0, stats_calls: dict | None = None,
                  active: dict | None = None):
    def fake_rows(key: str):
        import hashlib
        infohash = hashlib.sha1(key.encode()).hexdigest()
        return [{
            "infohash": infohash,
            "title": f"[1080p] title {key}",
            "size_bytes": 2 * 1024**3,
            "published_at": 123,
            "code": key,
            "code_key": key,
            "source_kind": "javdb",
            "time_kind": "first_seen",
            "first_seen": 100,
            "peers_at": None,
        }]

    async def fake_stats(rows):
        if active is not None:
            active["now"] += 1
            active["max"] = max(active["max"], active["now"])
        if stats_calls is not None:
            stats_calls["n"] += 1
        if delay:
            await asyncio.sleep(delay)
        if active is not None:
            active["now"] -= 1
        return {
            row["infohash"]: {"seeders": 3, "leechers": 1, "completed": 9}
            for row in rows
        }

    monkeypatch.setattr(api.selector, "candidate_rows", fake_rows)
    monkeypatch.setattr(api.selector, "version_rows", lambda key, limit=60, source_id=None: fake_rows(key))
    monkeypatch.setattr(api.selector, "live_stats", fake_stats)


def test_live_cache_ttl_and_refresh(live_cache, monkeypatch) -> None:
    calls = {"n": 0}
    _live_fixture(monkeypatch, live_cache, stats_calls=calls)

    first = call("GET", "/api/codes/SSIS-858/live")
    assert first.status_code == 200, first.text
    body = first.json()
    assert body["cached"] is False and body["items"][0]["seeders"] == 3

    second = call("GET", "/api/codes/SSIS-858/live")
    assert second.json()["cached"] is True
    assert calls["n"] == 1

    forced = call("GET", "/api/codes/SSIS-858/live", params={"refresh": 1})
    assert forced.status_code == 200 and forced.json()["cached"] is False
    assert calls["n"] == 2


def test_live_cache_capacity_evicts_lru(live_cache, monkeypatch) -> None:
    calls = {"n": 0}
    _live_fixture(monkeypatch, live_cache, stats_calls=calls)
    monkeypatch.setattr(live_cache, "_LIVE_CACHE_MAX", 2)

    for code in ("SSIS-858", "ABW-249", "FC2-PPV-5004007"):
        assert call("GET", f"/api/codes/{code}/live").status_code == 200
    assert len(live_cache._LIVE_CACHE) == 2
    assert "SSIS858|s0" not in live_cache._LIVE_CACHE
    assert "ABW249|s0" in live_cache._LIVE_CACHE and "FC25004007|s0" in live_cache._LIVE_CACHE

    # 命中 ABW-249 会把它移到最近使用，再写新条目时淘汰 FC2
    assert call("GET", "/api/codes/ABW-249/live").json()["cached"] is True
    assert call("GET", "/api/codes/IPX-456/live").status_code == 200
    assert len(live_cache._LIVE_CACHE) == 2
    assert "ABW249|s0" in live_cache._LIVE_CACHE
    assert "FC25004007|s0" not in live_cache._LIVE_CACHE


def test_live_cache_evicts_expired_entries(live_cache, monkeypatch) -> None:
    _live_fixture(monkeypatch, live_cache)
    now = time.time()
    stale_payload = {"code": "OLD-001", "code_key": "OLD001", "items": [], "checked_at": int(now)}
    live_cache._LIVE_CACHE["OLD001"] = (now - live_cache._LIVE_TTL - 1, stale_payload)
    live_cache._LIVE_CACHE["KEEP01"] = (now, stale_payload)

    assert call("GET", "/api/codes/SSIS-858/live").status_code == 200
    assert "OLD001" not in live_cache._LIVE_CACHE
    assert "KEEP01" in live_cache._LIVE_CACHE


def test_live_requests_for_same_code_are_coalesced(live_cache, monkeypatch) -> None:
    calls = {"n": 0}
    _live_fixture(monkeypatch, live_cache, delay=0.05, stats_calls=calls)

    async def run():
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://t") as client:
            return await asyncio.gather(
                *[client.get("/api/codes/SSIS-858/live") for _ in range(6)]
            )

    responses = asyncio.run(run())
    assert all(r.status_code == 200 for r in responses)
    assert calls["n"] == 1
    assert all(r.json()["cached"] is False for r in responses)
    assert all(r.json()["items"][0]["seeders"] == 3 for r in responses)
    assert live_cache._LIVE_INFLIGHT == {}


def test_live_refresh_joins_inflight_request(live_cache, monkeypatch) -> None:
    calls = {"n": 0}
    _live_fixture(monkeypatch, live_cache, delay=0.05, stats_calls=calls)

    async def run():
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://t") as client:
            first = asyncio.create_task(client.get("/api/codes/SSIS-858/live"))
            await asyncio.sleep(0.01)
            second = await client.get("/api/codes/SSIS-858/live", params={"refresh": 1})
            return await first, second

    first, second = asyncio.run(run())
    assert first.status_code == 200 and second.status_code == 200
    assert calls["n"] == 1


def test_live_probes_are_concurrency_limited(live_cache, monkeypatch) -> None:
    active = {"now": 0, "max": 0}
    calls = {"n": 0}
    _live_fixture(monkeypatch, live_cache, delay=0.03, stats_calls=calls, active=active)
    monkeypatch.setattr(live_cache, "_LIVE_MAX_CONCURRENCY", 2)

    codes = ["SSIS-858", "ABW-249", "FC2-PPV-5004007", "MIDE-123", "IPX-456"]

    async def run():
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://t") as client:
            return await asyncio.gather(
                *[client.get(f"/api/codes/{code}/live") for code in codes]
            )

    responses = asyncio.run(run())
    assert all(r.status_code == 200 for r in responses)
    assert calls["n"] == 5
    assert active["max"] <= 2
    assert len(live_cache._LIVE_CACHE) == 5
