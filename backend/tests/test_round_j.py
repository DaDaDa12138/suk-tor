"""v2026-12-17j 回归：智能发送操作账本/核对、未确认保护、范围指纹、探测与 JavDB 待复检分类。"""
from __future__ import annotations

import asyncio
import json
import time
import urllib.parse
from typing import Any

import httpx
import pytest

from app import db, deferred, peers, repo, selector, settings_store, sites_javdb, smart
from app.api import downloads
from app.main import app

GIB = 1024**3


class FakeQbit:
    def __init__(self) -> None:
        self.added: list[str] = []
        self.add_calls = 0
        self.tasks: list[dict[str, Any]] = []
        self.info_fail = False
        self.add_mode = "ok"
        self.info_after_error: list[dict[str, Any]] | None = None

    async def info(self) -> list[dict[str, Any]]:
        if self.info_fail:
            raise RuntimeError("qb info down")
        if self.add_calls and self.info_after_error not in (None, "fail"):
            return self.info_after_error
        return list(self.tasks)

    async def add(self, magnet: str, **kwargs: Any) -> bool:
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


def _bencode(value: Any) -> bytes:
    if isinstance(value, bool):
        raise TypeError("bool")
    if isinstance(value, int):
        return b"i" + str(value).encode() + b"e"
    if isinstance(value, str):
        value = value.encode()
    if isinstance(value, bytes):
        return str(len(value)).encode() + b":" + value
    if isinstance(value, list):
        return b"l" + b"".join(_bencode(v) for v in value) + b"e"
    if isinstance(value, dict):
        items = sorted((k if isinstance(k, bytes) else str(k).encode(), v) for k, v in value.items())
        return b"d" + b"".join(_bencode(k) + _bencode(v) for k, v in items) + b"e"
    raise TypeError(type(value))


def _source(name: str = "jd", kind: str = "javdb") -> int:
    with db.session() as conn:
        return int(conn.execute(
            "INSERT INTO sources(name,url,enabled,kind,params,created_at) VALUES(?,?,?,?,?,?)",
            (name, f"https://example.test/{name}", 1, kind, "{}", int(time.time())),
        ).lastrowid)


def _item(h: str, code: str, size: int, title: str) -> dict[str, Any]:
    return {
        "infohash": h, "title": title, "view_url": f"https://example.test/v/{h}",
        "magnet": "magnet:?xt=urn:btih:" + h, "size_bytes": size, "seeders": 1,
        "leechers": 0, "completed": 0, "code": code, "code_key": code.replace("-", ""),
        "tags": "2160p", "version_tags": "2160p",
    }


@pytest.fixture(autouse=True)
def _clean():
    db.init_db()
    smart.reset_probe_cache()
    tables = ("smart_operations", "deferred_downloads", "download_log", "downloaded_codes",
              "source_items", "torrents", "sources", "source_rounds", "detail_state", "detail_pending")
    with db.session() as conn:
        for t in tables:
            conn.execute(f"DELETE FROM {t}")
    old_save = settings_store.get("qbit.savepath")
    old_cat = settings_store.get("qbit.category")
    yield
    with db.session() as conn:
        for t in tables:
            conn.execute(f"DELETE FROM {t}")
    settings_store.set_many({"qbit.savepath": old_save or "", "qbit.category": old_cat or ""})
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


def _live(mapping: dict[str, int]):
    async def fn(rows):
        return {h: {"seeders": s, "leechers": 0, "completed": 0} for h, s in mapping.items()}
    return fn


def _seed(sid: int) -> None:
    repo.upsert_items([
        _item("a" * 40, "ABC-001", 8 * GIB, "ABC-001 4K 2160p"),
        _item("b" * 40, "ABC-001", 6 * GIB, "ABC-001 4K 2160p"),
    ], source_id=sid)


def test_operation_history_records_stages_selected_and_target_without_secrets(monkeypatch) -> None:
    sid = _source()
    _seed(sid)
    fake = FakeQbit()
    monkeypatch.setattr(downloads, "shared_client", lambda: fake)
    monkeypatch.setattr(selector, "live_stats", _live({"a" * 40: 5, "b" * 40: 20}))
    token = _mint("work", "ABC001", preferred="preferred")
    body = _call("POST", "/api/downloads/smart", json={
        "request_id": "req-j1-0001", "mode": "work", "code_key": "ABC001", "scope_token": token,
    }).json()
    assert body["status"] == "sent", body
    assert fake.add_calls == 1

    listing = _call("GET", "/api/downloads/smart/operations").json()
    assert listing["total"] == 1
    item = listing["items"][0]
    assert item["status"] == "sent" and item["stage"] == "done"
    assert item["selected"]["infohash"] == "b" * 40
    assert item["selected"]["source_id"] == sid
    assert item["selected"]["seeders"] == 20
    assert item["check_at"] and item["resolved_at"]
    assert "qbit_url" in item["target"] and "savepath" in item["target"]
    assert "password" not in json.dumps(item) and "magnet:?" not in json.dumps(item)
    assert item["summary"]["verified"] == 2
    detail = _call("GET", "/api/downloads/smart/operations/req-j1-0001").json()
    assert detail["request_id"] == "req-j1-0001"
    assert _call("GET", "/api/downloads/smart/operations/missing-id").status_code == 404


def test_uncertain_then_verify_present_settles_ledger_once(monkeypatch) -> None:
    sid = _source()
    _seed(sid)
    fake = FakeQbit()
    fake.add_mode = "raise"
    fake.info_after_error = "fail"
    monkeypatch.setattr(downloads, "shared_client", lambda: fake)
    monkeypatch.setattr(selector, "live_stats", _live({"a" * 40: 5, "b" * 40: 20}))
    token = _mint("work", "ABC001", preferred="preferred")
    body = _call("POST", "/api/downloads/smart", json={
        "request_id": "req-j2-0001", "mode": "work", "code_key": "ABC001", "scope_token": token,
    }).json()
    assert body["status"] == "uncertain" and fake.add_calls == 1
    op = _call("GET", "/api/downloads/smart/operations/req-j2-0001").json()
    assert op["status"] == "uncertain" and op["selected"]["infohash"] == "b" * 40

    # Still uncertain: a different request for the same work is blocked before qB write.
    token2 = _mint("work", "ABC001", preferred="preferred")
    blocked = _call("POST", "/api/downloads/smart", json={
        "request_id": "req-j2-0002", "mode": "work", "code_key": "ABC001", "scope_token": token2,
    }).json()
    assert blocked["status"] == "unresolved_conflict", blocked
    assert fake.add_calls == 1

    # Verify only: exact selected hash appears in qB -> settle, no resend.
    fake.info_fail = False
    fake.info_after_error = None
    fake.tasks = [{"hash": "b" * 40}]
    v = _call("POST", "/api/downloads/smart/operations/req-j2-0001/verify").json()
    assert v["status"] == "present" and v["read_only"] is True
    assert fake.add_calls == 1
    op = _call("GET", "/api/downloads/smart/operations/req-j2-0001").json()
    assert op["status"] == "already_present" and op["resolved_at"]
    with db.session() as conn:
        log = conn.execute("SELECT status, qbit_hash FROM download_log WHERE infohash=? ORDER BY id DESC LIMIT 1", ("b" * 40,)).fetchone()
        code = conn.execute("SELECT status FROM downloaded_codes WHERE code_key=?", ("ABC001",)).fetchone()
    assert log and log["status"] == "already_present" and log["qbit_hash"] == "b" * 40
    assert code and code["status"] == "already_present"

    # A now-confirmed operation no longer blocks a new explicit request.
    token3 = _mint("work", "ABC001", include_downloaded="true")
    again = _call("POST", "/api/downloads/smart", json={
        "request_id": "req-j2-0003", "mode": "work", "code_key": "ABC001", "scope_token": token3,
    }).json()
    assert again["status"] == "already_present", again
    assert fake.add_calls == 1


def test_verify_absent_keeps_uncertain_and_does_not_write(monkeypatch) -> None:
    sid = _source()
    _seed(sid)
    fake = FakeQbit()
    fake.add_mode = "raise"
    fake.info_after_error = "fail"
    monkeypatch.setattr(downloads, "shared_client", lambda: fake)
    monkeypatch.setattr(selector, "live_stats", _live({"a" * 40: 5, "b" * 40: 20}))
    token = _mint("work", "ABC001", preferred="preferred")
    body = _call("POST", "/api/downloads/smart", json={
        "request_id": "req-j3-0001", "mode": "work", "code_key": "ABC001", "scope_token": token,
    }).json()
    assert body["status"] == "uncertain"
    fake.info_fail = False
    fake.info_after_error = None
    fake.tasks = []
    v = _call("POST", "/api/downloads/smart/operations/req-j3-0001/verify").json()
    assert v["status"] == "absent"
    op = _call("GET", "/api/downloads/smart/operations/req-j3-0001").json()
    assert op["status"] == "uncertain"
    with db.session() as conn:
        assert conn.execute("SELECT 1 FROM downloaded_codes").fetchone() is None
    assert fake.add_calls == 1


def test_manual_add_and_deferred_send_are_blocked_by_unresolved_operation(monkeypatch) -> None:
    sid = _source()
    _seed(sid)
    h = "b" * 40
    with db.session() as conn:
        conn.execute(
            """INSERT INTO smart_operations(request_id,user,fingerprint,mode,code_key,infohash,status,
                   result_json,created_at,updated_at,selected_infohash,stage)
               VALUES(?,?,?,?,?,?,?,?,?,?,?,?)""",
            ("req-j4-0001", "anonymous", "fp", "work", "ABC001", "", "uncertain", "{}", 1, 1, h, "uncertain"),
        )
    resolved = selector.resolve_candidate(h, sid)
    r = _call("POST", "/api/downloads", json={
        "infohash": h, "source_id": sid, "evidence_rev": resolved["evidence_rev"],
    })
    assert r.status_code == 409 and r.json()["code"] == "unresolved_operation"

    fake = FakeQbit()
    async def send():
        with pytest.raises(RuntimeError) as err:
            await deferred._send_one(fake, {"infohash": h, "code_key": "ABC001", "title": "x"},
                                     {"qbit.savepath": "", "qbit.category": ""}, now=int(time.time()))
        return str(err.value)
    msg = asyncio.run(send())
    assert "未确认的发送记录" in msg and fake.add_calls == 0


def test_target_config_change_before_submit_aborts_without_add(monkeypatch) -> None:
    sid = _source()
    _seed(sid)
    fake = FakeQbit()
    monkeypatch.setattr(downloads, "shared_client", lambda: fake)

    async def changing(rows):
        settings_store.set_many({"qbit.savepath": "/changed-path"})
        return {"a" * 40: {"seeders": 5, "leechers": 0, "completed": 0},
                "b" * 40: {"seeders": 20, "leechers": 0, "completed": 0}}
    monkeypatch.setattr(selector, "live_stats", changing)
    token = _mint("work", "ABC001", preferred="preferred")
    body = _call("POST", "/api/downloads/smart", json={
        "request_id": "req-j5-0001", "mode": "work", "code_key": "ABC001", "scope_token": token,
    }).json()
    assert body["status"] == "target_changed", body
    assert fake.add_calls == 0


def test_scope_binds_sort_and_hide_before_with_version_2() -> None:
    s1 = smart.normalize_scope({"sort": "seeders", "hide_before": "123"})
    assert s1["sort"] == "seeders" and s1["hide_before"] == 123
    s2 = smart.normalize_scope({"sort": "date", "hide_before": 0})
    t1 = smart.mint_scope_token("u", "work", "ABC001", s1)[0]
    t2 = smart.mint_scope_token("u", "work", "ABC001", s2)[0]
    p1 = smart.verify_scope_token(t1, "u")
    assert p1 and p1["v"] == smart.SCOPE_VERSION == 2 and p1["scope"]["sort"] == "seeders"
    assert smart._fingerprint("work", "ABC001", "", None, s1) != smart._fingerprint("work", "ABC001", "", None, s2)
    assert smart.verify_scope_token(t2, "u")["scope"]["hide_before"] == 0
    assert smart.verify_scope_token(t1, "other") is None


def test_parse_scrape_requires_valid_complete_and_keeps_zero() -> None:
    h = bytes.fromhex("a" * 40)
    good = _bencode({b"files": {h: {b"complete": 0, b"incomplete": 2, b"downloaded": 5}}})
    parsed = peers.parse_scrape(good)
    assert parsed == {"a" * 40: {"seeders": 0, "leechers": 2, "completed": 5}}
    missing = _bencode({b"files": {h: {b"incomplete": 2}}})
    assert peers.parse_scrape(missing) == {}
    bad = _bencode({b"files": {h: {b"complete": -1, b"incomplete": 2}}})
    assert peers.parse_scrape(bad) == {}
    invalid_other = _bencode({b"files": {h: {b"complete": 3, b"incomplete": "x"}}})
    assert peers.parse_scrape(invalid_other) == {}


def test_probe_cache_prunes_expired_and_caps_entries() -> None:
    now = int(time.time())
    smart.reset_probe_cache()
    smart._probe_cache["old"] = {"seeders": 1, "leechers": 0, "completed": 0, "checked_at": now - 10_000}
    smart._probe_cache["future"] = {"seeders": 1, "leechers": 0, "completed": 0, "checked_at": now + 100}
    smart._probe_cache_prune(now)
    assert set(smart._probe_cache) == set()
    for i in range(smart.PROBE_CACHE_MAX + 20):
        smart._probe_cache[f"h{i}"] = {"seeders": 1, "leechers": 0, "completed": 0,
                                       "checked_at": now - (smart.PROBE_CACHE_MAX + 20 - i)}
    smart._probe_cache_prune(now)
    assert len(smart._probe_cache) == smart.PROBE_CACHE_MAX
    assert "h19" not in smart._probe_cache and "h20" in smart._probe_cache and "h275" in smart._probe_cache


def test_javdb_pending_classification_and_reconciliation() -> None:
    sid = _source()
    now = 10_000
    state_ok = {"last_attempt_at": 100, "last_success_at": 200, "next_recheck_at": 9_000,
                "last_result": "stored", "fail_count": 0, "cooldown_until": 0,
                "signal_key": "s1", "attempted_signal_key": "s1"}
    assert sites_javdb.detail_need_decision(state_ok, None, now)["category"] == "due"
    state_fresh = {**state_ok, "next_recheck_at": 20_000}
    assert sites_javdb.detail_need_decision(state_fresh, None, now)["category"] == "covered"
    assert sites_javdb.detail_need_decision(state_fresh, None, now, signal="s2")["category"] == "changed"
    assert sites_javdb.detail_need_decision({}, {"signal_key": "s1", "first_seen_at": 5}, now)["category"] == "first"
    attempted = {"last_attempt_at": 300, "last_success_at": None, "last_result": "attempt", "fail_count": 1,
                 "cooldown_until": 0, "signal_key": "s1"}
    d = sites_javdb.detail_need_decision(attempted, {"signal_key": "s1", "first_seen_at": 5}, now)
    assert d["category"] == "incomplete" and d["actionable"] is True
    cooled = {**attempted, "cooldown_until": now + 60}
    d2 = sites_javdb.detail_need_decision(cooled, {"signal_key": "s1", "first_seen_at": 5}, now)
    assert d2["category"] == "incomplete" and d2["cooldown"] is True and d2["actionable"] is False
    failed = {**state_ok, "last_result": "timeout", "fail_count": 1, "next_recheck_at": 20_000}
    assert sites_javdb.detail_need_decision(failed, None, now)["category"] == "incomplete"

    with db.session() as conn:
        conn.execute("INSERT INTO detail_state(source_id,detail_key,code_key,last_attempt_at,last_success_at,next_recheck_at,last_result,fail_count,cooldown_until,signal_key,signal_at,attempted_signal_key,attempted_signal_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
                     (sid, "COVERED", "COV001", 100, 200, 20_000, "stored", 0, 0, "s1", 200, "s1", 100))
        for i, (key, _code, first, last_attempt) in enumerate([("NEW", "NEW001", 10, None), ("TRY", "TRY001", 20, 500)]):
            conn.execute("INSERT INTO detail_pending(source_id,detail_key,code_key,code,title,view_url,date_text,site_rank,signal_key,first_seen_at,last_seen_at,last_attempt_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
                         (sid, key, key, key, key, "https://example.test/v", "", i, "s1", first, 1000, last_attempt))
    stats = sites_javdb.javdb_pending_stats(sid, now)
    assert stats["pending_total"] == 2
    assert stats["pending_first"] == 1 and stats["pending_incomplete"] == 1
    assert stats["pending_actionable"] == 2 and stats["pending_oldest_at"] == 10
    with db.session() as conn:
        sched = [dict(r)["detail_key"] for r in sites_javdb._schedulable_pending_rows(conn, sid, now)]
    assert sched == ["NEW", "TRY"]


def test_javdb_commit_success_cache_hit_creates_state_and_is_atomic() -> None:
    sid = _source()
    with db.session() as conn:
        conn.execute("INSERT INTO detail_pending(source_id,detail_key,code_key,code,title,view_url,date_text,site_rank,signal_key,first_seen_at,last_seen_at,last_attempt_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
                     (sid, "K1", "K1", "K1", "K1", "https://example.test/v", "", 0, "s1", 10, 20, None))
    entry = {"detail_key": "K1", "code_key": "K1", "result": "stored", "ttl": 3600,
             "signal": "s1", "signal_at": 200, "cache_hit": True, "attempted_at": 200}
    details: dict[str, int] = {}
    with db.atomic():
        n = sites_javdb.javdb_commit_success(sid, [entry], now=300, details=details)
    assert n == 1 and details["detail_committed"] == 1
    with db.session() as conn:
        state = conn.execute("SELECT * FROM detail_state WHERE source_id=? AND detail_key=?", (sid, "K1")).fetchone()
        pending = conn.execute("SELECT 1 FROM detail_pending WHERE source_id=? AND detail_key=?", (sid, "K1")).fetchone()
    assert state and state["last_success_at"] == 300 and state["signal_key"] == "s1"
    assert state["last_attempt_at"] is None and pending is None

    # Failure after commit inside the same transaction rolls both state and pending back.
    with db.session() as conn:
        conn.execute("INSERT INTO detail_pending(source_id,detail_key,code_key,code,title,view_url,date_text,site_rank,signal_key,first_seen_at,last_seen_at,last_attempt_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
                     (sid, "K2", "K2", "K2", "K2", "https://example.test/v", "", 1, "s1", 10, 20, None))
    with pytest.raises(RuntimeError):
        with db.atomic():
            sites_javdb.javdb_commit_success(sid, [{**entry, "detail_key": "K2", "code_key": "K2"}], now=300)
            raise RuntimeError("boom")
    with db.session() as conn:
        assert conn.execute("SELECT 1 FROM detail_state WHERE source_id=? AND detail_key=?", (sid, "K2")).fetchone() is None
        assert conn.execute("SELECT 1 FROM detail_pending WHERE source_id=? AND detail_key=?", (sid, "K2")).fetchone() is not None

def test_init_db_migrates_old_smart_operations_table(tmp_path, monkeypatch) -> None:
    import sqlite3

    old_db = tmp_path / "old.db"
    conn = sqlite3.connect(old_db)
    conn.executescript(
        """
        CREATE TABLE smart_operations (
            request_id TEXT PRIMARY KEY,
            user TEXT NOT NULL,
            fingerprint TEXT NOT NULL,
            mode TEXT NOT NULL,
            code_key TEXT,
            infohash TEXT,
            status TEXT NOT NULL,
            result_json TEXT NOT NULL DEFAULT '{}',
            created_at INTEGER NOT NULL,
            updated_at INTEGER NOT NULL
        );
        INSERT INTO smart_operations(request_id,user,fingerprint,mode,code_key,infohash,status,created_at,updated_at)
        VALUES('old-1','u','fp','work','ABC001','a'*40,'done',1,2);
        """
    )
    conn.commit()
    conn.close()

    monkeypatch.setattr(db.config, "DB_PATH", old_db)
    db.init_db()
    with db.session() as conn:
        cols = {row["name"] for row in conn.execute("PRAGMA table_info(smart_operations)")}
        assert {"stage", "selected_infohash", "target_json", "config_fp", "policy_version"} <= cols
        indexes = {row["name"] for row in conn.execute("PRAGMA index_list(smart_operations)")}
        assert "idx_smart_operations_unresolved" in indexes
        row = conn.execute("SELECT request_id, selected_infohash, policy_version FROM smart_operations WHERE request_id='old-1'").fetchone()
        assert row["request_id"] == "old-1" and row["selected_infohash"] is None
