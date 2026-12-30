"""v2026-12-18c 体积优先比较、有界候选读取与未提交语义。"""
from __future__ import annotations

import asyncio
import sqlite3
import time
import tracemalloc
import urllib.parse
from typing import Any

import httpx
import pytest

from app import db, repo, selector, smart
from app.api import downloads
from app.main import app

GIB = 1024**3


class FakeQbit:
    def __init__(self) -> None:
        self.added: list[str] = []
        self.add_calls = 0
        self.info_calls = 0
        self.tasks: list[dict[str, Any]] = []
        self.info_fail = False
        self.add_mode = "ok"
        self.info_after_error: list[dict[str, Any]] | None = None

    async def info(self) -> list[dict[str, Any]]:
        self.info_calls += 1
        if self.info_fail:
            raise RuntimeError("qb info down")
        if self.add_calls and self.info_after_error not in (None, "fail"):
            return self.info_after_error
        return list(self.tasks)

    async def add(self, magnet: str, **kwargs: Any) -> bool:
        assert set(kwargs) <= {"savepath", "category"}
        self.add_calls += 1
        if self.add_mode == "raise":
            if self.info_after_error == "fail":
                self.info_fail = True
            elif self.info_after_error:
                self.tasks = list(self.info_after_error)
            raise RuntimeError("qb add timeout")
        if self.add_mode == "exists":
            return False
        self.added.append(magnet)
        return True


def _h(n: int) -> str:
    return f"{n:040x}"


def _source(name: str = "jd", kind: str = "javdb", enabled: int = 1) -> int:
    with db.session() as conn:
        return int(conn.execute(
            "INSERT INTO sources(name,url,enabled,kind,params,created_at) VALUES(?,?,?,?,?,?)",
            (name, f"https://example.test/{name}", enabled, kind, "{}", int(time.time())),
        ).lastrowid)


def _item(h: str, code: str, size: int, title: str, **extra: Any) -> dict[str, Any]:
    key = code.replace("-", "")
    return {
        "infohash": h, "title": title, "view_url": f"https://example.test/v/{h}",
        "magnet": "magnet:?xt=urn:btih:" + h, "size_bytes": size,
        "seeders": 1, "leechers": 0, "completed": 0,
        "code": code, "code_key": key, "tags": "1080p", "version_tags": "", **extra,
    }


@pytest.fixture(autouse=True)
def _clean():
    db.init_db()
    smart.reset_probe_cache()
    tables = ("smart_operations", "deferred_downloads", "download_log", "downloaded_codes",
              "source_items", "torrents", "sources")
    with db.session() as conn:
        for t in tables:
            conn.execute(f"DELETE FROM {t}")
    yield
    with db.session() as conn:
        for t in tables:
            conn.execute(f"DELETE FROM {t}")
    smart.reset_probe_cache()


def _call(method: str, path: str, **kwargs: Any) -> httpx.Response:
    async def run() -> httpx.Response:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://suk.test") as client:
            return await client.request(method, path, **kwargs)
    return asyncio.run(run())


def _mint(mode: str, code_key: str, infohash: str = "", **params: Any) -> str:
    q = {"mode": mode, "code_key": code_key, **{k: v for k, v in params.items() if v is not None}}
    if infohash:
        q["infohash"] = infohash
    r = _call("GET", "/api/feed/scope?" + urllib.parse.urlencode(q))
    assert r.status_code == 200, r.text
    return r.json()["scope_token"]


def _smart(payload: dict[str, Any]) -> httpx.Response:
    return _call("POST", "/api/downloads/smart", json=payload)


def _live(mapping: dict[str, int], calls: list[list[str]] | None = None):
    async def fn(rows):
        if calls is not None:
            calls.append([str(r.get("infohash")) for r in rows])
        return {h: {"seeders": s, "leechers": 0, "completed": 0} for h, s in mapping.items()}
    return fn


def _ops_row(request_id: str) -> dict[str, Any]:
    with db.session() as conn:
        row = conn.execute("SELECT * FROM smart_operations WHERE request_id=?", (request_id,)).fetchone()
    return dict(row)


def test_o1_same_size_second_batch_wins_with_live_seeders(monkeypatch) -> None:
    sid = _source()
    hashes = [_h(i) for i in range(30)]
    # stored seeders reversed: first batch is hash 0..23 by stored seeders DESC.
    repo.upsert_items([
        _item(h, "ABC-001", 8 * GIB, f"ABC-001 4K {i}", seeders=1000 - i)
        for i, h in enumerate(hashes)
    ], source_id=sid)
    fake = FakeQbit()
    calls: list[list[str]] = []
    monkeypatch.setattr(downloads, "shared_client", lambda: fake)
    live = {h: (5 if i < 24 else (100 if i == 24 else 1)) for i, h in enumerate(hashes)}
    monkeypatch.setattr(selector, "live_stats", _live(live, calls))
    token = _mint("work", "ABC001")
    body = _smart({"request_id": "req-o1-0001", "mode": "work", "code_key": "ABC001", "scope_token": token}).json()
    assert body["status"] == "sent", body
    assert body["submit_disposition"] == "confirmed_present"
    assert [len(c) for c in calls] == [24, 6]
    assert body["selected"]["infohash"] == _h(24)
    assert body["selected"]["seeders"] == 100
    assert fake.add_calls == 1
    s = body["candidate_summary"]
    assert s["probed"] == 30 and s["verified"] == 30 and s["available"] == 25 and s["below"] == 5
    assert s["unknown"] == 0 and s["unprobed"] == 0
    assert s["maximum_confirmed"] is True and s["limited_comparison"] is False
    assert s["truncated"] is False
    assert s["reason"].startswith("已确认最大候选")


def test_o2_larger_confirmed_smaller_unprobed_is_not_limited(monkeypatch) -> None:
    sid = _source()
    small = [_h(i) for i in range(1, 101)]
    big = [_h(1000 + i) for i in range(1, 25)]
    repo.upsert_items([
        *[_item(h, "ABC-001", 6 * GIB, f"ABC-001 small {i}", seeders=500) for i, h in enumerate(small)],
        *[_item(h, "ABC-001", 9 * GIB, f"ABC-001 big {i}", seeders=1) for i, h in enumerate(big)],
    ], source_id=sid)
    fake = FakeQbit()
    calls: list[list[str]] = []
    monkeypatch.setattr(downloads, "shared_client", lambda: fake)
    live = {**{h: 100 for h in small}, **{h: 10 for h in big}}
    monkeypatch.setattr(selector, "live_stats", _live(live, calls))
    token = _mint("work", "ABC001")
    body = _smart({"request_id": "req-o2-0001", "mode": "work", "code_key": "ABC001", "scope_token": token}).json()
    assert body["status"] == "sent", body
    assert [len(c) for c in calls] == [24]
    assert body["selected"]["infohash"] == _h(1001)
    assert fake.add_calls == 1
    s = body["candidate_summary"]
    assert s["probed"] == 24 and s["verified"] == 24 and s["available"] == 24 and s["below"] == 0
    assert s["unprobed"] == 100 and s["unprobed_smaller"] == 100
    assert s["maximum_confirmed"] is True and s["limited_comparison"] is False
    assert s["truncated"] is False
    assert s["unverified_larger"] == 0 and s["unverified_equal"] == 0
    assert "有限比较" not in s["reason"]
    assert "已核验全部候选" not in s["reason"]


def test_o3_same_size_budget_exhausted_is_limited_and_one_add(monkeypatch) -> None:
    sid = _source()
    hashes = [_h(i) for i in range(60)]
    repo.upsert_items([
        _item(h, "ABC-001", 8 * GIB, f"ABC-001 4K {i}", seeders=100 - i)
        for i, h in enumerate(hashes)
    ], source_id=sid)
    fake = FakeQbit()
    calls: list[list[str]] = []
    monkeypatch.setattr(downloads, "shared_client", lambda: fake)
    live = {h: (10 if i == 0 else 1) for i, h in enumerate(hashes)}
    monkeypatch.setattr(selector, "live_stats", _live(live, calls))
    token = _mint("work", "ABC001")
    body = _smart({"request_id": "req-o3-0001", "mode": "work", "code_key": "ABC001", "scope_token": token}).json()
    assert body["status"] == "sent", body
    assert [len(c) for c in calls] == [24, 24]
    assert body["selected"]["infohash"] == _h(0)
    assert fake.add_calls == 1
    s = body["candidate_summary"]
    assert s["probed"] == 48 and s["verified"] == 48 and s["available"] == 1 and s["below"] == 47
    assert s["unprobed"] == 12 and s["unverified_equal"] == 12
    assert s["maximum_confirmed"] is False and s["limited_comparison"] is True
    assert s["truncated"] is True
    assert s["reason"].startswith("有限比较")


def test_o3b_larger_unknown_smaller_active_is_limited(monkeypatch) -> None:
    sid = _source()
    big, small = _h(900), _h(901)
    repo.upsert_items([
        _item(big, "ABC-001", 9 * GIB, "ABC-001 9G", seeders=50),
        _item(small, "ABC-001", 6 * GIB, "ABC-001 6G", seeders=50),
    ], source_id=sid)
    fake = FakeQbit()
    monkeypatch.setattr(downloads, "shared_client", lambda: fake)
    monkeypatch.setattr(selector, "live_stats", _live({small: 50}))
    token = _mint("work", "ABC001")
    body = _smart({"request_id": "req-o3b-0001", "mode": "work", "code_key": "ABC001", "scope_token": token}).json()
    assert body["status"] == "sent", body
    assert body["selected"]["infohash"] == small
    assert fake.add_calls == 1
    s = body["candidate_summary"]
    assert s["unverified_larger"] == 1 and s["unknown"] == 1
    assert s["probed"] == 2 and s["verified"] == 1 and s["available"] == 1 and s["below"] == 0
    assert s["maximum_confirmed"] is False and s["limited_comparison"] is True


def test_o4_no_live_vs_partial_unknown(monkeypatch) -> None:
    sid = _source()
    a, b = _h(1), _h(2)
    repo.upsert_items([
        _item(a, "ABC-001", 8 * GIB, "ABC-001 8G"),
        _item(b, "ABC-001", 6 * GIB, "ABC-001 6G"),
    ], source_id=sid)
    fake = FakeQbit()
    monkeypatch.setattr(downloads, "shared_client", lambda: fake)
    monkeypatch.setattr(selector, "live_stats", _live({a: 1, b: 1}))
    token = _mint("work", "ABC001")
    body = _smart({"request_id": "req-o4-0001", "mode": "work", "code_key": "ABC001", "scope_token": token}).json()
    assert body["status"] == "no_live", body
    assert body["submit_disposition"] == "not_attempted"
    assert fake.add_calls == 0
    s = body["candidate_summary"]
    assert s["all_below_threshold"] is True
    assert s["limited_comparison"] is False and s["maximum_confirmed"] is None
    assert s["verified"] == 2 and s["below"] == 2 and s["unknown"] == 0 and s["unprobed"] == 0
    assert s["reason"].startswith("已核验全部候选")

    # 50 same-size all inactive: only 48 budget probed, 2 unprobed -> unknown, not no_live.
    with db.session() as conn:
        conn.execute("DELETE FROM source_items")
        conn.execute("DELETE FROM torrents")
    hashes = [_h(100 + i) for i in range(50)]
    repo.upsert_items([_item(h, "XYZ-002", 8 * GIB, f"XYZ-002 {i}") for i, h in enumerate(hashes)], source_id=sid)
    smart.reset_probe_cache()
    monkeypatch.setattr(selector, "live_stats", _live({h: 1 for h in hashes}))
    token = _mint("work", "XYZ002")
    body = _smart({"request_id": "req-o4-0002", "mode": "work", "code_key": "XYZ002", "scope_token": token}).json()
    assert body["status"] == "unknown", body
    assert body["submit_disposition"] == "not_attempted"
    assert fake.add_calls == 0
    s = body["candidate_summary"]
    assert s["probed"] == 48 and s["verified"] == 48 and s["below"] == 48
    assert s["unprobed"] == 2 and s["unknown"] == 0
    assert s["all_below_threshold"] is False and s["limited_comparison"] is True


def test_o5_threshold_boundary_quality_and_multisource(monkeypatch) -> None:
    sid = _source()
    a, b = _h(11), _h(12)
    repo.upsert_items([
        _item(a, "ABC-001", 8 * GIB, "ABC-001 4K 8G", seeders=100),
        _item(b, "ABC-001", 6 * GIB, "ABC-001 4K 6G", seeders=50),
    ], source_id=sid)
    fake = FakeQbit()
    monkeypatch.setattr(downloads, "shared_client", lambda: fake)
    monkeypatch.setattr(selector, "min_seeders", lambda: 5)
    monkeypatch.setattr(selector, "live_stats", _live({a: 4, b: 5}))
    token = _mint("work", "ABC001")
    body = _smart({"request_id": "req-o5-0001", "mode": "work", "code_key": "ABC001", "scope_token": token}).json()
    assert body["status"] == "sent", body
    # threshold 5: 8GiB live 4 is below threshold, so 6GiB live 5 wins.
    assert body["selected"]["infohash"] == b
    assert fake.add_calls == 1
    s = body["candidate_summary"]
    assert s["maximum_confirmed"] is True and s["limited_comparison"] is False
    assert s["unverified_larger"] == 0

    # Boundaries: [1 GiB, 10 GiB) eligible; just outside excluded.
    monkeypatch.setattr(selector, "min_seeders", lambda: 2)
    with db.session() as conn:
        conn.execute("DELETE FROM source_items")
        conn.execute("DELETE FROM torrents")
    c, d, e, f = _h(21), _h(22), _h(23), _h(24)
    repo.upsert_items([
        _item(c, "BND-001", 1 * GIB, "BND-001 min"),
        _item(d, "BND-001", 10 * GIB - 1, "BND-001 max"),
        _item(e, "BND-001", 1 * GIB - 1, "BND-001 too small"),
        _item(f, "BND-001", 10 * GIB, "BND-001 too big"),
    ], source_id=sid)
    smart.reset_probe_cache()
    monkeypatch.setattr(selector, "live_stats", _live({c: 5, d: 5, e: 5, f: 5}))
    token = _mint("work", "BND001")
    body = _smart({"request_id": "req-o5-0002", "mode": "work", "code_key": "BND001", "scope_token": token}).json()
    assert body["status"] == "sent", body
    assert body["selected"]["infohash"] == d
    s = body["candidate_summary"]
    assert s["unique_hashes"] == 4 and s["included"] == 2 and s["excluded"] == 2
    assert s["probed"] == 2 and s["verified"] == 2 and s["available"] == 2 and s["below"] == 0

    # Quality conflict / 4K labels never change the size-first result.
    with db.session() as conn:
        conn.execute("DELETE FROM source_items")
        conn.execute("DELETE FROM torrents")
    g, h = _h(31), _h(32)
    repo.upsert_items([
        _item(g, "QLT-001", 8 * GIB, "QLT-001 8G", seeders=1),
        _item(h, "QLT-001", 6 * GIB, "QLT-001 4K 6G", seeders=100),
    ], source_id=sid)
    with db.session() as conn:
        conn.execute("UPDATE torrents SET quality_conflict=1 WHERE infohash=?", (g,))
        conn.execute("UPDATE source_items SET quality_conflict=1 WHERE infohash=?", (g,))
    smart.reset_probe_cache()
    monkeypatch.setattr(selector, "live_stats", _live({g: 5, h: 100}))
    token = _mint("work", "QLT001")
    body = _smart({"request_id": "req-o5-0003", "mode": "work", "code_key": "QLT001", "scope_token": token}).json()
    assert body["status"] == "sent", body
    assert body["selected"]["infohash"] == g
    assert body["candidate_summary"]["maximum_confirmed"] is True

    # Same hash across two sources: one probe, best source size wins.
    with db.session() as conn:
        conn.execute("DELETE FROM source_items")
        conn.execute("DELETE FROM torrents")
        conn.execute("DELETE FROM sources")
    s1 = _source("s1", "javdb")
    s2 = _source("s2", "javdb")
    x, y = _h(41), _h(42)
    repo.upsert_items([_item(x, "MUL-001", 6 * GIB, "MUL-001 s1 6G"), _item(y, "MUL-001", 7 * GIB, "MUL-001 s1 7G")], source_id=s1)
    repo.upsert_items([_item(x, "MUL-001", 8 * GIB, "MUL-001 s2 8G")], source_id=s2)
    smart.reset_probe_cache()
    calls: list[list[str]] = []
    monkeypatch.setattr(selector, "live_stats", _live({x: 5, y: 5}, calls))
    token = _mint("work", "MUL001")
    body = _smart({"request_id": "req-o5-0004", "mode": "work", "code_key": "MUL001", "scope_token": token}).json()
    assert body["status"] == "sent", body
    assert body["selected"]["infohash"] == x and body["selected"]["source_id"] == s2
    assert body["selected"]["size_bytes"] == 8 * GIB
    assert calls == [[x, y]]
    assert fake.add_calls == 4


def _seed_huge(sid: int, n: int = 5000, big_index: int = 4321) -> None:
    now = int(time.time())
    torrents = []
    items = []
    for i in range(n):
        h = _h(i)
        size = int(9.9 * GIB) if i == big_index else 6 * GIB
        conflict = 1 if i == 0 else 0
        torrents.append((h, f"HUGE-001 {i}", "HUGE-001", "HUGE001", size, 1, sid,
                         "magnet:?xt=urn:btih:" + h, f"https://example.test/v/{h}", now, now, now))
        items.append((sid, h, now, now, f"HUGE-001 {i}", f"https://example.test/v/{h}", size,
                      "magnet:?xt=urn:btih:" + h, conflict))
    with db.session() as conn:
        conn.executemany(
            "INSERT INTO torrents(infohash,title,code,code_key,size_bytes,seeders,source_id,magnet,view_url,published_at,first_seen,last_seen) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
            torrents,
        )
        conn.executemany(
            "INSERT INTO source_items(source_id,infohash,first_at,posted_at,title,url,size_bytes,magnet,size_conflict) VALUES(?,?,?,?,?,?,?,?,?)",
            items,
        )


def test_o6_bounded_candidate_read_and_huge_scope(monkeypatch) -> None:
    sid = _source()
    _seed_huge(sid)
    scope = smart.normalize_scope({})
    rows, total, truncated = smart.scope_candidates_meta(scope, "HUGE001", limit=50)
    assert total == 5000 and truncated is True and len(rows) == 50
    assert rows[0]["infohash"] == _h(4321)
    assert rows[0]["_cand_order_size"] == int(9.9 * GIB)
    assert smart._candidate_cutoff(rows, truncated) == 6 * GIB

    # Preferred filter excludes the conflict row; the true max is still first,
    # independent of the feed sort the scope was created with.
    scope_pub = smart.normalize_scope({"sort": "published", "preferred": "preferred"})
    rows2, total2, truncated2 = smart.scope_candidates_meta(scope_pub, "HUGE001", limit=50)
    assert total2 == 4999 and truncated2 is True
    assert rows2[0]["infohash"] == _h(4321)

    # EXPLAIN QUERY PLAN for the candidate SELECT (captured via sqlite trace).
    captured: list[str] = []
    real_connect = db.connect

    def traced_connect():
        conn = real_connect()
        conn.set_trace_callback(lambda sql: captured.append(sql) if "_cand_order_size" in sql else None)
        return conn

    monkeypatch.setattr(db, "connect", traced_connect)
    tracemalloc.start()
    rows3, _total3, _trunc3 = smart.scope_candidates_meta(scope, "HUGE001", limit=2000)
    _cur, peak = tracemalloc.get_traced_memory()
    tracemalloc.stop()
    assert len(rows3) == 2000 and peak < 64 * 1024 * 1024, peak
    sql = next(s for s in captured if "ORDER BY _cand_order_size DESC" in s)
    assert "LIMIT" in sql
    with db.session() as conn:
        plan = [dict(r) for r in conn.execute("EXPLAIN QUERY PLAN " + sql.replace("?", "NULL")).fetchall()]
    assert plan and any("torrents" in str(p.get("detail", "")) for p in plan)

    # Full smart send: only 24 probes, one add, true max chosen, limited by truncation.
    fake = FakeQbit()
    calls: list[list[str]] = []
    monkeypatch.setattr(downloads, "shared_client", lambda: fake)
    live = {_h(i): (5 if i == 4321 else 1) for i in range(5000)}
    monkeypatch.setattr(selector, "live_stats", _live(live, calls))
    token = _mint("work", "HUGE001")
    body = _smart({"request_id": "req-o6-0001", "mode": "work", "code_key": "HUGE001", "scope_token": token}).json()
    assert body["status"] == "sent", body
    assert body["selected"]["infohash"] == _h(4321)
    assert fake.add_calls == 1
    assert [len(c) for c in calls] == [24]
    s = body["candidate_summary"]
    assert s["scope_truncated"] is True and s["scope_total"] == 5000
    assert s["unique_hashes"] == 2000 and s["included"] == 1999 and s["excluded"] == 1
    assert s["probed"] == 24 and s["verified"] == 24 and s["available"] == 1 and s["below"] == 23
    assert s["unprobed"] == 1975 and s["unprobed_smaller"] == 1975
    assert s["unverified_truncated"] is True
    assert s["maximum_confirmed"] is False and s["limited_comparison"] is True
    assert s["reason"].startswith("有限比较")


def test_o7_submit_disposition_matrix(monkeypatch) -> None:
    sid = _source()
    h = _h(71)
    repo.upsert_items([_item(h, "ABC-001", 8 * GIB, "ABC-001 4K")], source_id=sid)
    fake = FakeQbit()
    monkeypatch.setattr(downloads, "shared_client", lambda: fake)
    real_probe = smart.probe_hashes
    monkeypatch.setattr(selector, "live_stats", _live({h: 5}))
    token = _mint("work", "ABC001")

    # 1) qB read-only failure before submit: proven not attempted, new request can send.
    fake.info_fail = True
    first = _smart({"request_id": "req-o7-info", "mode": "work", "code_key": "ABC001", "scope_token": token}).json()
    assert first["status"] == "unknown", first
    assert first["submit_disposition"] == "not_attempted"
    assert fake.add_calls == 0
    assert _call("GET", "/api/downloads/smart/operations/req-o7-info").json()["submit_disposition"] == "not_attempted"
    fake.info_fail = False
    second = _smart({"request_id": "req-o7-sent", "mode": "work", "code_key": "ABC001", "scope_token": token}).json()
    assert second["status"] == "sent" and second["submit_disposition"] == "confirmed_present", second
    assert fake.add_calls == 1
    replay = _smart({"request_id": "req-o7-sent", "mode": "work", "code_key": "ABC001", "scope_token": token}).json()
    assert replay["replayed"] is True and replay["submit_disposition"] == "confirmed_present"
    assert fake.add_calls == 1

    # 2) stale probe -> unknown / not_attempted.
    with db.session() as conn:
        conn.execute("DELETE FROM source_items")
        conn.execute("DELETE FROM torrents")
        conn.execute("DELETE FROM smart_operations")
    h2 = _h(72)
    repo.upsert_items([_item(h2, "DEF-002", 8 * GIB, "DEF-002 4K")], source_id=sid)
    smart.reset_probe_cache()

    async def stale_probe(hashes, now, **kw):
        return {hh: {"seeders": 30, "leechers": 0, "completed": 0, "checked_at": now - 400} for hh in hashes}

    monkeypatch.setattr(smart, "probe_hashes", stale_probe)
    token2 = _mint("work", "DEF002")
    stale = _smart({"request_id": "req-o7-stale", "mode": "work", "code_key": "DEF002", "scope_token": token2}).json()
    assert stale["status"] == "unknown" and stale["submit_disposition"] == "not_attempted"
    assert fake.add_calls == 1

    # 3) add timeout with qB unreadable after error -> uncertain / may_have_submitted,
    #    and a fresh request is blocked by unresolved-conflict protection.
    with db.session() as conn:
        conn.execute("DELETE FROM smart_operations")
    monkeypatch.setattr(smart, "probe_hashes", real_probe)
    smart.reset_probe_cache()
    monkeypatch.setattr(selector, "live_stats", _live({h2: 5}))
    fake.add_mode = "raise"
    fake.info_after_error = "fail"
    token2 = _mint("work", "DEF002")
    unc = _smart({"request_id": "req-o7-unc", "mode": "work", "code_key": "DEF002", "scope_token": token2}).json()
    assert unc["status"] == "uncertain", unc
    assert unc["submit_disposition"] == "may_have_submitted"
    assert fake.add_calls == 2
    blocked = _smart({"request_id": "req-o7-again", "mode": "work", "code_key": "DEF002", "scope_token": token2}).json()
    assert blocked["status"] == "unresolved_conflict", blocked
    assert blocked["submit_disposition"] == "not_attempted"
    assert fake.add_calls == 2
    assert _ops_row("req-o7-unc")["submit_disposition"] == "may_have_submitted"

    # 4) already_present (exact) and sent both settle as confirmed_present.
    fake.add_mode = "ok"
    fake.info_after_error = None
    fake.info_fail = False
    fake.tasks = [{"hash": h2}]
    with db.session() as conn:
        conn.execute("DELETE FROM smart_operations")
        conn.execute("DELETE FROM download_log WHERE status='uncertain'")
    exact_token = _mint("exact", "DEF002", infohash=h2)
    here = _smart({"request_id": "req-o7-here", "mode": "exact", "infohash": h2, "code_key": "DEF002", "scope_token": exact_token}).json()
    assert here["status"] == "already_present" and here["submit_disposition"] == "confirmed_present"
    assert fake.add_calls == 2

    # 5) legacy rows without stage evidence are not upgraded to safe retry.
    with db.session() as conn:
        conn.execute(
            "INSERT INTO smart_operations(request_id,user,fingerprint,mode,code_key,infohash,status,stage,result_json,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
            ("req-legacy-unknown", "anonymous", "fp", "work", "LEG-001", "", "unknown", "done", "{}", 1, 1),
        )
        conn.execute(
            "INSERT INTO smart_operations(request_id,user,fingerprint,mode,code_key,infohash,status,stage,result_json,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
            ("req-legacy-unc", "anonymous", "fp", "work", "LEG-001", "", "uncertain", "uncertain", "{}", 1, 1),
        )
    assert smart._op_public(_ops_row("req-legacy-unknown"))["submit_disposition"] == ""
    # Legacy uncertain rows have no persisted disposition; they stay empty and
    # the UI treats empty as may-have-submitted (never auto-retryable).
    assert smart._op_public(_ops_row("req-legacy-unc"))["submit_disposition"] == ""
    assert smart._submit_disposition("uncertain", "uncertain") == "may_have_submitted"
    legacy_ops = _call("GET", "/api/downloads/smart/operations?limit=50").json()
    by_id = {op["request_id"]: op for op in legacy_ops["items"]}
    assert by_id["req-legacy-unknown"]["submit_disposition"] == ""
    assert by_id["req-legacy-unc"]["submit_disposition"] == ""

    # 6) stale pre-submit in_progress settles as confirmed_not_sent.
    with db.session() as conn:
        conn.execute(
            "INSERT INTO smart_operations(request_id,user,fingerprint,mode,code_key,infohash,status,stage,result_json,created_at,updated_at,owner_token,heartbeat_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
            ("req-o7-stale-settle", "anonymous",
             smart._fingerprint("work", "DEF002", "", None, smart.normalize_scope({})),
             "work", "DEF002", "", "in_progress", "probing", "{}", 1, 1, "dead-owner", 1),
        )
    settled = _smart({"request_id": "req-o7-stale-settle", "mode": "work", "code_key": "DEF002", "scope_token": token2}).json()
    assert settled["status"] == "not_sent", settled
    assert settled["submit_disposition"] == "confirmed_not_sent"
    assert fake.add_calls == 2
