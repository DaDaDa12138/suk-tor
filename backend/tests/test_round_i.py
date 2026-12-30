"""v2026-12-17i 智能下载：候选选择、实测做种、幂等与 qB 只提交。"""
from __future__ import annotations

import asyncio
import json
import time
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


def _seed_abc(sid: int) -> None:
    repo.upsert_items([
        _item("a" * 40, "ABC-001", 8 * GIB, "ABC-001 4K 2160p"),
        _item("b" * 40, "ABC-001", 6 * GIB, "ABC-001 4K 2160p"),
        _item("c" * 40, "ABC-001", 4 * GIB, "ABC-001 1080p"),
    ], source_id=sid)


def test_a1_work_card_selects_4k_with_live_seeders_and_adds_once(monkeypatch) -> None:
    sid = _source()
    _seed_abc(sid)
    fake = FakeQbit()
    monkeypatch.setattr(downloads, "shared_client", lambda: fake)
    monkeypatch.setattr(selector, "live_stats", _live({"a" * 40: 7, "b" * 40: 30, "c" * 40: 120}))
    token = _mint("work", "ABC001", preferred="preferred")
    body = _smart({"request_id": "req-a1-0001", "mode": "work", "code_key": "ABC001", "scope_token": token}).json()
    assert body["status"] == "sent", body
    # 新策略：8GiB 优先于 6GiB，即使 6GiB 是 4K 且做种更多。
    assert body["selected"]["infohash"] == "a" * 40
    assert body["selected"]["quality_label"] == "4K"
    assert body["selected"]["seeders"] == 7
    assert body["selected"]["source_id"] == sid
    assert body["qbit_result"]["accepted"] is True
    assert len(fake.added) == 1 and ("a" * 40) in fake.added[0]
    assert fake.add_calls == 1


def test_a2_ranking_thresholds_unknown_conflict_and_size(monkeypatch) -> None:
    sid = _source()
    repo.upsert_items([
        _item("1" * 40, "TIE-001", 8 * GIB, "TIE-001 2160p"),
        _item("2" * 40, "TIE-001", 4 * GIB, "TIE-001 1080p"),
    ], source_id=sid)
    fake = FakeQbit()
    monkeypatch.setattr(downloads, "shared_client", lambda: fake)
    monkeypatch.setattr(selector, "live_stats", _live({"1" * 40: 3, "2" * 40: 100}))
    token = _mint("work", "TIE001")
    body = _smart({"request_id": "req-a2-tie", "mode": "work", "code_key": "TIE001", "scope_token": token}).json()
    assert body["status"] == "sent" and body["selected"]["infohash"] == "1" * 40

    # Unknown/conflict/out-of-range are never auto-selected.
    sid2 = _source("jd2")
    repo.upsert_items([
        _item("3" * 40, "BAD-001", 6 * GIB, "BAD-001 4K 1080p"),
        _item("4" * 40, "BAD-001", 6 * GIB, "BAD-001 清晰版"),
        _item("5" * 40, "BAD-001", 25 * GIB, "BAD-001 2160p"),
        _item("6" * 40, "BAD-001", 512 * 1024**2, "BAD-001 2160p"),
    ], source_id=sid2)
    monkeypatch.setattr(selector, "live_stats", _live({"3" * 40: 500, "4" * 40: 400}))
    token = _mint("work", "BAD001")
    before = fake.add_calls
    body = _smart({"request_id": "req-a2-bad", "mode": "work", "code_key": "BAD001", "scope_token": token}).json()
    # 新策略：清晰度未知/冲突不再阻止发送，体积最大且实测达标者胜出。
    assert body["status"] == "sent" and body["selected"]["infohash"] == "3" * 40
    assert fake.add_calls == before + 1


def test_a2_unknown_or_below_threshold_no_submit(monkeypatch) -> None:
    sid = _source()
    repo.upsert_items([_item("7" * 40, "LOW-001", 6 * GIB, "LOW-001 2160p")], source_id=sid)
    fake = FakeQbit()
    monkeypatch.setattr(downloads, "shared_client", lambda: fake)
    monkeypatch.setattr(selector, "live_stats", _live({"7" * 40: 1}))
    token = _mint("work", "LOW001")
    body = _smart({"request_id": "req-a2-low", "mode": "work", "code_key": "LOW001", "scope_token": token}).json()
    assert body["status"] == "no_live"
    assert fake.add_calls == 0

    smart.reset_probe_cache()
    monkeypatch.setattr(selector, "live_stats", _live({}))
    token = _mint("work", "LOW001")
    body = _smart({"request_id": "req-a2-unk", "mode": "work", "code_key": "LOW001", "scope_token": token}).json()
    assert body["status"] == "unknown"
    assert body["candidate_summary"]["unknown"] == 1
    assert fake.add_calls == 0


def test_a3_same_hash_multi_source_probed_once_and_conflict_source_skipped(monkeypatch) -> None:
    s1 = _source("main")
    s2 = _source("mirror", kind="nyaa")
    h = "8" * 40
    repo.upsert_items([_item(h, "MUL-001", 6 * GIB, "MUL-001 2160p")], source_id=s1)
    repo.upsert_items([_item(h, "MUL-001", 6 * GIB, "MUL-001 2160p 1080p")], source_id=s2)
    fake = FakeQbit()
    monkeypatch.setattr(downloads, "shared_client", lambda: fake)
    calls: list[list[str]] = []
    monkeypatch.setattr(selector, "live_stats", _live({h: 20}, calls))
    token = _mint("exact", "MUL001", infohash=h)
    body = _smart({"request_id": "req-a3-0001", "mode": "exact", "infohash": h, "code_key": "MUL001", "scope_token": token}).json()
    assert body["status"] == "sent", body
    assert body["selected"]["source_id"] == s1
    assert calls == [[h]]
    assert fake.add_calls == 1

    # A source-filtered scope never picks evidence from another source.
    smart.reset_probe_cache()
    with db.session() as conn:
        conn.execute("DELETE FROM downloaded_codes")
    token = _mint("work", "MUL001", source_id=s2, include_downloaded="true")
    before = fake.add_calls
    body = _smart({"request_id": "req-a3-0002", "mode": "work", "code_key": "MUL001", "scope_token": token}).json()
    # 新策略：清晰度冲突不阻止发送；来源过滤后只使用 s2 自己的证据。
    assert body["status"] == "sent" and body["selected"]["source_id"] == s2, body
    assert fake.add_calls == before + 1


def test_a3_disabled_source_and_evidence_change_fail_closed(monkeypatch) -> None:
    s1 = _source("main")
    s2 = _source("off", enabled=0)
    h = "9" * 40
    repo.upsert_items([_item(h, "OFF-001", 6 * GIB, "OFF-001 2160p")], source_id=s2)
    fake = FakeQbit()
    monkeypatch.setattr(downloads, "shared_client", lambda: fake)
    monkeypatch.setattr(selector, "live_stats", _live({h: 20}))
    token = _mint("exact", "OFF001", infohash=h)
    body = _smart({"request_id": "req-a3-off", "mode": "exact", "infohash": h, "code_key": "OFF001", "scope_token": token}).json()
    assert body["status"] in ("no_eligible", "scope_changed")
    assert fake.add_calls == 0

    h2 = "0" * 40
    repo.upsert_items([_item(h2, "CHG-001", 6 * GIB, "CHG-001 2160p")], source_id=s1)
    monkeypatch.setattr(selector, "live_stats", _live({h: 20, h2: 20}))
    token = _mint("exact", "CHG001", infohash=h2)
    real_probe = smart.probe_hashes

    async def probe_then_change(hashes, now, **kw):
        out = await real_probe(hashes, now, **kw)
        with db.session() as conn:
            conn.execute("UPDATE source_items SET size_bytes=? WHERE infohash=?", (25 * GIB, h2))
        return out

    monkeypatch.setattr(smart, "probe_hashes", probe_then_change)
    body = _smart({"request_id": "req-a3-chg", "mode": "exact", "infohash": h2, "code_key": "CHG001", "scope_token": token}).json()
    assert body["status"] == "evidence_changed", body
    assert fake.add_calls == 0


def test_a4_exact_never_switches_hash_while_work_can_pick_best(monkeypatch) -> None:
    sid = _source()
    _seed_abc(sid)
    fake = FakeQbit()
    monkeypatch.setattr(downloads, "shared_client", lambda: fake)
    monkeypatch.setattr(selector, "live_stats", _live({"a" * 40: 50, "b" * 40: 10, "c" * 40: 5}))
    token = _mint("exact", "ABC001", infohash="c" * 40)
    body = _smart({"request_id": "req-a4-exact", "mode": "exact", "infohash": "c" * 40, "code_key": "ABC001", "scope_token": token}).json()
    assert body["status"] == "sent" and body["selected"]["infohash"] == "c" * 40
    assert ("c" * 40) in fake.added[0]

    # An exact token cannot be reused for another hash.
    token2 = _mint("exact", "ABC001", infohash="c" * 40)
    before = fake.add_calls
    body = _smart({"request_id": "req-a4-other", "mode": "exact", "infohash": "a" * 40, "code_key": "ABC001", "scope_token": token2}).json()
    assert body["status"] == "scope_changed"
    assert fake.add_calls == before


def test_a5_idempotency_replay_mismatch_busy_stale_and_restart(monkeypatch) -> None:
    sid = _source()
    _seed_abc(sid)
    fake = FakeQbit()
    monkeypatch.setattr(downloads, "shared_client", lambda: fake)
    monkeypatch.setattr(selector, "live_stats", _live({"b" * 40: 30}))
    token = _mint("work", "ABC001")
    payload = {"request_id": "req-a5-0001", "mode": "work", "code_key": "ABC001", "scope_token": token}
    first = _smart(payload).json()
    assert first["status"] == "sent"
    second = _smart(payload).json()
    assert second["replayed"] is True and second["status"] == "sent"
    assert fake.add_calls == 1

    # Same request id bound to another target/scope is rejected, not replayed.
    other_token = _mint("work", "ABC001", min_size=str(4 * GIB))
    mismatch = _smart({**payload, "scope_token": other_token}).json()
    assert mismatch["status"] == "scope_changed"
    assert fake.add_calls == 1

    # Stale in_progress with legacy empty stage is NOT proven pre-submit: it must
    # stay busy/unresolved and never be downgraded to not_sent or re-sent.
    with db.session() as conn:
        conn.execute(
            "INSERT INTO smart_operations(request_id,user,fingerprint,mode,code_key,infohash,status,result_json,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?,?)",
            ("req-a5-stale", "anonymous",
             smart._fingerprint("work", "ABC001", "", None, smart.normalize_scope({})),
             "work", "ABC001", "", "in_progress", "{}", 1, 1),
        )
        # Stale in_progress already in submitting stays uncertain: the old
        # execution may have reached qB, so it must never be downgraded.
        conn.execute(
            "INSERT INTO smart_operations(request_id,user,fingerprint,mode,code_key,infohash,status,result_json,created_at,updated_at,stage,owner_token,heartbeat_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
            ("req-a5-submitting", "anonymous",
             smart._fingerprint("work", "ABC001", "", None, smart.normalize_scope({})),
             "work", "ABC001", "", "in_progress", "{}", 1, 1, "submitting", "dead-owner", 1),
        )
    stale = _smart({"request_id": "req-a5-stale", "mode": "work", "code_key": "ABC001", "scope_token": token}).json()
    assert stale["status"] == "busy"
    assert stale.get("submit_disposition", "") == ""
    with db.session() as conn:
        row = conn.execute("SELECT status FROM smart_operations WHERE request_id='req-a5-stale'").fetchone()
    assert row["status"] == "in_progress"
    assert fake.add_calls == 1
    uncertain = _smart({"request_id": "req-a5-submitting", "mode": "work", "code_key": "ABC001", "scope_token": token}).json()
    assert uncertain["status"] == "busy"
    with db.session() as conn:
        row = conn.execute("SELECT status FROM smart_operations WHERE request_id='req-a5-submitting'").fetchone()
    assert row["status"] == "in_progress"
    assert fake.add_calls == 1


def test_a5_concurrent_same_request_sends_once(monkeypatch) -> None:
    sid = _source()
    _seed_abc(sid)
    fake = FakeQbit()
    monkeypatch.setattr(downloads, "shared_client", lambda: fake)
    gate = asyncio.Event()

    async def slow_live(rows):
        await asyncio.sleep(0.15)
        return {"b" * 40: {"seeders": 30, "leechers": 0, "completed": 0}}

    monkeypatch.setattr(selector, "live_stats", slow_live)
    token = _mint("work", "ABC001")
    payload = {"request_id": "req-a5-conc", "mode": "work", "code_key": "ABC001", "scope_token": token}

    async def run_two():
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://suk.test") as client:
            return await asyncio.gather(
                client.post("/api/downloads/smart", json=payload),
                client.post("/api/downloads/smart", json=payload),
            )

    a, b = asyncio.run(run_two())
    statuses = sorted([a.json().get("status"), b.json().get("status")])
    assert "sent" in statuses
    assert statuses.count("sent") == 1
    assert fake.add_calls == 1


def test_a6_already_present_same_work_risk_and_uncertain(monkeypatch) -> None:
    sid = _source()
    _seed_abc(sid)
    fake = FakeQbit()
    monkeypatch.setattr(downloads, "shared_client", lambda: fake)
    monkeypatch.setattr(selector, "live_stats", _live({"b" * 40: 30}))

    fake.tasks = [{"hash": "b" * 40}]
    token = _mint("exact", "ABC001", infohash="b" * 40)
    body = _smart({"request_id": "req-a6-here", "mode": "exact", "infohash": "b" * 40, "code_key": "ABC001", "scope_token": token}).json()
    assert body["status"] == "already_present"
    assert fake.add_calls == 0

    # Work mode refuses silently adding a second version when qB already has this code.
    with db.session() as conn:
        conn.execute("DELETE FROM downloaded_codes")
    fake.tasks = [{"hash": "a" * 40}]
    token = _mint("work", "ABC001")
    body = _smart({"request_id": "req-a6-dup", "mode": "work", "code_key": "ABC001", "scope_token": token}).json()
    assert body["status"] == "duplicate_review"
    assert fake.add_calls == 0

    # add timeout followed by a read-only recheck: present => already_present.
    fake.tasks = []
    fake.add_mode = "raise"
    fake.info_after_error = [{"hash": "b" * 40}]
    smart.reset_probe_cache()
    token = _mint("exact", "ABC001", infohash="b" * 40)
    body = _smart({"request_id": "req-a6-timeout", "mode": "exact", "infohash": "b" * 40, "code_key": "ABC001", "scope_token": token}).json()
    assert body["status"] == "already_present" and body["qbit_result"]["verified_after_error"] is True
    assert fake.add_calls == 1

    # add timeout and recheck cannot confirm => uncertain, no retry.
    with db.session() as conn:
        conn.execute("DELETE FROM downloaded_codes")
    fake.add_mode = "raise"
    fake.info_after_error = "fail"
    fake.tasks = []
    token = _mint("exact", "ABC001", infohash="b" * 40)
    body = _smart({"request_id": "req-a6-unc", "mode": "exact", "infohash": "b" * 40, "code_key": "ABC001", "scope_token": token}).json()
    assert body["status"] == "uncertain"
    assert fake.add_calls == 2

    # qB info unavailable before submit => unknown, no write.
    # （上一段的 uncertain 记录会触发未确认保护；本段单独验证 qB 不可读分支，先清掉历史。）
    with db.session() as conn:
        conn.execute("DELETE FROM downloaded_codes")
        conn.execute("DELETE FROM smart_operations")
        conn.execute("DELETE FROM download_log WHERE status='uncertain'")
    fake.info_fail = True
    token = _mint("exact", "ABC001", infohash="b" * 40)
    body = _smart({"request_id": "req-a6-info", "mode": "exact", "infohash": "b" * 40, "code_key": "ABC001", "scope_token": token}).json()
    assert body["status"] == "unknown"
    assert fake.add_calls == 2


def test_a7_scope_get_never_probes_or_sends_and_control_apis_410(monkeypatch) -> None:
    sid = _source()
    _seed_abc(sid)
    fake = FakeQbit()
    monkeypatch.setattr(downloads, "shared_client", lambda: fake)

    async def boom(rows):
        raise AssertionError("GET must not probe")

    monkeypatch.setattr(selector, "live_stats", boom)
    token = _mint("work", "ABC001")
    assert token
    assert fake.add_calls == 0
    for path in ("/api/downloads/limit", "/api/downloads/" + "b" * 40 + "/stop", "/api/downloads/bulk"):
        r = _call("POST", path, json={})
        assert r.status_code == 410
        assert r.json()["code"] == "qbit_control_removed"


def test_a8_scope_token_forged_expired_and_filter_change(monkeypatch) -> None:
    sid = _source()
    _seed_abc(sid)
    fake = FakeQbit()
    monkeypatch.setattr(downloads, "shared_client", lambda: fake)
    monkeypatch.setattr(selector, "live_stats", _live({"b" * 40: 30}))
    body = _smart({"request_id": "req-a8-forge", "mode": "work", "code_key": "ABC001", "scope_token": "forged.token"}).json()
    assert body["status"] == "scope_changed" and fake.add_calls == 0

    token, _exp = smart.mint_scope_token("anonymous", "work", "ABC001", smart.normalize_scope({}), ttl=-1)
    body = _smart({"request_id": "req-a8-exp", "mode": "work", "code_key": "ABC001", "scope_token": token}).json()
    assert body["status"] == "scope_changed"

    # A size filter in scope excludes the 8 GiB candidate; only 4 GiB survives.
    token = _mint("work", "ABC001", max_size=str(5 * GIB))
    monkeypatch.setattr(selector, "live_stats", _live({"a" * 40: 50, "b" * 40: 30, "c" * 40: 120}))
    body = _smart({"request_id": "req-a8-size", "mode": "work", "code_key": "ABC001", "scope_token": token}).json()
    assert body["status"] == "sent" and body["selected"]["infohash"] == "c" * 40


def test_a9_committed_counter_precedence_and_days_semantics() -> None:
    from app import source_health

    both = source_health._coverage({"works_scanned": 10, "details_attempted": 4,
                                    "details_committed": 0, "detail_state_committed": 7})
    assert both["persisted"] == 7
    assert both["coverage_pct"] is None
    legacy = source_health._coverage({"works_scanned": 10, "details_committed": 3})
    assert legacy["persisted"] == 3
    missing = source_health._coverage({"works_scanned": 10})
    assert missing["persisted"] is None and missing["coverage_pct"] is None

    now = int(time.time())
    sid = _source("rss", kind="nyaa")
    h1, h2 = "d" * 40, "e" * 40
    repo.upsert_items([
        _item(h1, "TIME-001", 6 * GIB, "TIME-001 2160p", published_at=now - 86400),
        _item(h2, "TIME-001", 7 * GIB, "TIME-001 1080p", published_at=now - 30 * 86400),
    ], source_id=sid)
    with db.session() as conn:
        conn.execute("UPDATE torrents SET first_seen=? WHERE infohash=?", (now - 30 * 86400, h1))
        conn.execute("UPDATE torrents SET first_seen=? WHERE infohash=?", (now - 86400, h2))
        conn.execute("UPDATE source_items SET first_at=? WHERE infohash=?", (now - 30 * 86400, h1))
        conn.execute("UPDATE source_items SET first_at=? WHERE infohash=?", (now - 86400, h2))
    rows, _total = __import__("app.repo_list", fromlist=["list_torrents"]).list_torrents(
        code="TIME001", days=7, sort="date", limit=50)
    scoped = selector.scope_versions(rows, preferred="", min_size=0, max_size=0, min_seeders=0,
                                     category="", scope="", tag="", maker="", query="", filter_id="",
                                     days=7, lang="", sort="date", source_id=0, now=now)
    assert {r["infohash"] for r in rows} == {h1}
    assert {r["infohash"] for r in scoped} == {h1}


def test_a6_add_timeout_recheck_absent_is_uncertain(monkeypatch) -> None:
    sid = _source()
    _seed_abc(sid)
    fake = FakeQbit()
    monkeypatch.setattr(downloads, "shared_client", lambda: fake)
    monkeypatch.setattr(selector, "live_stats", _live({"b" * 40: 30}))
    fake.add_mode = "raise"
    fake.info_after_error = []  # add raised, but qB is readable and does not show the hash
    token = _mint("exact", "ABC001", infohash="b" * 40)
    body = _smart({"request_id": "req-a6-absent", "mode": "exact", "infohash": "b" * 40,
                   "code_key": "ABC001", "scope_token": token}).json()
    assert body["status"] == "uncertain", body
    assert body["qbit_result"].get("uncertain") is True
    assert fake.add_calls == 1


def test_a10_work_source_filter_restricts_candidates(monkeypatch) -> None:
    s1 = _source("main")
    s2 = _source("mirror", kind="nyaa")
    h1, h2 = "1" * 40, "2" * 40
    repo.upsert_items([_item(h1, "SRC-001", 8 * GIB, "SRC-001 2160p")], source_id=s1)
    repo.upsert_items([_item(h2, "SRC-001", 8 * GIB, "SRC-001 2160p")], source_id=s2)
    fake = FakeQbit()
    monkeypatch.setattr(downloads, "shared_client", lambda: fake)
    monkeypatch.setattr(selector, "live_stats", _live({h1: 7, h2: 300}))
    token = _mint("work", "SRC001", source_id=s1)
    body = _smart({"request_id": "req-a10-src", "mode": "work", "code_key": "SRC001",
                   "scope_token": token}).json()
    assert body["status"] == "sent", body
    assert body["selected"]["infohash"] == h1 and body["selected"]["source_id"] == s1
    assert fake.add_calls == 1


def test_a10_stale_probe_result_and_threshold_change_fail_closed(monkeypatch) -> None:
    sid = _source()
    _seed_abc(sid)
    fake = FakeQbit()
    monkeypatch.setattr(downloads, "shared_client", lambda: fake)

    real_probe = smart.probe_hashes

    async def stale_probe(hashes, now, **kw):
        return {h: {"seeders": 30, "leechers": 0, "completed": 0, "checked_at": now - 400} for h in hashes}

    monkeypatch.setattr(smart, "probe_hashes", stale_probe)
    token = _mint("work", "ABC001")
    body = _smart({"request_id": "req-a10-stale", "mode": "work", "code_key": "ABC001",
                   "scope_token": token}).json()
    assert body["status"] == "unknown", body
    assert fake.add_calls == 0

    # Restore the real probe, but change the configured threshold during probing.
    monkeypatch.setattr(selector, "live_stats", _live({"a" * 40: 50, "b" * 40: 30, "c" * 40: 120}))

    async def change_threshold(hashes, now, **kw):
        out = await real_probe(hashes, now, **kw)
        monkeypatch.setattr(selector, "min_seeders", lambda: 99)
        return out

    monkeypatch.setattr(smart, "probe_hashes", change_threshold)
    smart.reset_probe_cache()
    token = _mint("work", "ABC001")
    body = _smart({"request_id": "req-a10-thr", "mode": "work", "code_key": "ABC001",
                   "scope_token": token}).json()
    assert body["status"] == "evidence_changed", body
    assert fake.add_calls == 0


def test_a10_qbit_write_401_is_not_retried(monkeypatch) -> None:
    from app.qbit import QbitAuthError, QbitClient

    class Resp:
        status_code = 401
        text = ""

    class FakeHttp:
        def __init__(self) -> None:
            self.calls: list[tuple[str, str]] = []

        async def request(self, method: str, url: str, **kw: Any):
            self.calls.append((method, url))
            return Resp()

        async def post(self, url: str, **kw: Any):
            raise AssertionError("write 401 must not trigger a login POST")

    async def run():
        q = QbitClient("http://qbit.test", "u", "p")
        q._client = FakeHttp()  # type: ignore[assignment]
        q._logged_in = True
        with pytest.raises(QbitAuthError):
            await q._request("POST", "/api/v2/torrents/add", data={"urls": "magnet:?xt=urn:btih:" + "a" * 40})
        return q._client.calls  # type: ignore[union-attr]

    calls = asyncio.run(run())
    assert len(calls) == 1


def test_a13_limited_comparison_larger_unknown_sends_smaller_active(monkeypatch) -> None:
    sid = _source()
    repo.upsert_items([
        _item("d" * 40, "LM1-001", 9 * GIB, "LM1-001 4K 2160p"),
        _item("e" * 40, "LM1-001", 6 * GIB, "LM1-001 1080p"),
    ], source_id=sid)
    fake = FakeQbit()
    monkeypatch.setattr(downloads, "shared_client", lambda: fake)
    monkeypatch.setattr(selector, "live_stats", _live({"e" * 40: 5}))
    token = _mint("work", "LM1001")
    body = _smart({"request_id": "req-a13-limited", "mode": "work", "code_key": "LM1001", "scope_token": token}).json()
    assert body["status"] == "sent", body
    assert body["selected"]["infohash"] == "e" * 40
    summary = body["candidate_summary"]
    assert summary["unverified_larger"] == 1
    assert summary["limited_comparison"] is True
    assert "有限比较" in summary["reason"]
    assert fake.add_calls == 1


def test_a14_probe_continues_next_batch_when_first_batch_all_inactive(monkeypatch) -> None:
    sid = _source()
    items = []
    for i in range(24):
        items.append(_item(f"{i:040x}", "BAT-001", 8 * GIB, f"BAT-001 4K {i}", seeders=100 - i))
    last = f"{99:040x}"
    items.append(_item(last, "BAT-001", 7 * GIB, "BAT-001 1080p", seeders=0))
    repo.upsert_items(items, source_id=sid)
    live = {f"{i:040x}": 0 for i in range(24)}
    live[last] = 5
    fake = FakeQbit()
    monkeypatch.setattr(downloads, "shared_client", lambda: fake)
    monkeypatch.setattr(selector, "live_stats", _live(live))
    token = _mint("work", "BAT001")
    body = _smart({"request_id": "req-a14-batch", "mode": "work", "code_key": "BAT001", "scope_token": token}).json()
    assert body["status"] == "sent", body
    assert body["selected"]["infohash"] == last
    assert body["candidate_summary"]["probed"] == 25
    assert fake.add_calls == 1


def test_a15_quality_only_change_accepted_size_change_rejected(monkeypatch) -> None:
    sid = _source()
    h = "f" * 40
    repo.upsert_items([_item(h, "QCH-001", 8 * GIB, "QCH-001 1080p")], source_id=sid)
    fake = FakeQbit()
    monkeypatch.setattr(downloads, "shared_client", lambda: fake)
    monkeypatch.setattr(selector, "live_stats", _live({h: 9}))
    real_probe = smart.probe_hashes

    async def probe_quality_change(hashes, now, **kw):
        out = await real_probe(hashes, now, **kw)
        with db.session() as conn:
            conn.execute("UPDATE source_items SET title=?, version_tags=? WHERE infohash=?",
                         ("QCH-001 2160p 4K", "2160p", h))
        return out

    monkeypatch.setattr(smart, "probe_hashes", probe_quality_change)
    token = _mint("work", "QCH001")
    body = _smart({"request_id": "req-a15-quality", "mode": "work", "code_key": "QCH001", "scope_token": token}).json()
    assert body["status"] == "sent", body
    assert fake.add_calls == 1

    # Substantive size change must fail closed and never add.
    smart.reset_probe_cache()
    h2 = "1" * 40
    repo.upsert_items([_item(h2, "QCH-002", 8 * GIB, "QCH-002 1080p")], source_id=sid)
    monkeypatch.setattr(selector, "live_stats", _live({h2: 9}))

    async def probe_size_change(hashes, now, **kw):
        out = await real_probe(hashes, now, **kw)
        with db.session() as conn:
            conn.execute("UPDATE source_items SET size_bytes=? WHERE infohash=?", (7 * GIB, h2))
        return out

    monkeypatch.setattr(smart, "probe_hashes", probe_size_change)
    token = _mint("work", "QCH002")
    body = _smart({"request_id": "req-a15-size", "mode": "work", "code_key": "QCH002", "scope_token": token}).json()
    assert body["status"] == "evidence_changed", body
    assert fake.add_calls == 1


def test_a16_probe_total_budget_48_and_second_batch(monkeypatch) -> None:
    sid = _source()
    items = [
        _item(f"{i:040x}", "CAP-001", 9 * GIB - i * (GIB // 100), f"CAP-001 4K {i}", seeders=0)
        for i in range(60)
    ]
    repo.upsert_items(items, source_id=sid)
    fake = FakeQbit()
    monkeypatch.setattr(downloads, "shared_client", lambda: fake)
    live = {f"{i:040x}": 0 for i in range(60)}
    calls: list[list[str]] = []
    monkeypatch.setattr(selector, "live_stats", _live(live, calls))
    token = _mint("work", "CAP001")
    body = _smart({"request_id": "req-a16-budget", "mode": "work", "code_key": "CAP001", "scope_token": token}).json()
    summary = body["candidate_summary"]
    assert body["status"] == "unknown", body
    assert summary["probed"] == 48
    assert summary["unprobed"] == 12
    assert sorted(len(c) for c in calls) == [24, 24]
    assert len({h for c in calls for h in c}) == 48
    assert fake.add_calls == 0


def test_a17_scope_over_500_rows_keeps_largest_candidate(monkeypatch) -> None:
    sid = _source()
    now = int(time.time())
    items = [
        _item(
            f"{i:040x}", "BIG-001",
            9 * GIB if i == 519 else 6 * GIB,
            f"BIG-001 {'4K' if i == 519 else '1080p'} {i}",
            published_at=now - i * 60,
        )
        for i in range(520)
    ]
    repo.upsert_items(items, source_id=sid)
    fake = FakeQbit()
    monkeypatch.setattr(downloads, "shared_client", lambda: fake)
    live = {f"{i:040x}": 5 for i in range(520)}
    monkeypatch.setattr(selector, "live_stats", _live(live))
    token = _mint("work", "BIG001")
    body = _smart({"request_id": "req-a17-scope", "mode": "work", "code_key": "BIG001", "scope_token": token}).json()
    assert body["status"] == "sent", body
    assert body["selected"]["infohash"] == f"{519:040x}"
    assert body["selected"]["size_bytes"] == 9 * GIB
    assert fake.add_calls == 1
