"""v2026-12-17l P0-B 回归：操作可见性、响应丢失恢复、状态单调、目标变更与用户隔离。"""
from __future__ import annotations

import asyncio
import json
import time
from typing import Any

import httpx
import pytest

from app import db, deferred, repo, selector, settings_store, smart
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
        self.base_url = "http://127.0.0.1:8080"
        self.username = ""
        self.password = ""
        self.api_key = ""

    async def info(self) -> list[dict[str, Any]]:
        self.info_calls += 1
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
    import urllib.parse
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


def _source(name: str = "jd") -> int:
    with db.session() as conn:
        return int(conn.execute(
            "INSERT INTO sources(name,url,enabled,kind,params,created_at) VALUES(?,?,?,?,?,?)",
            (name, f"https://example.test/{name}", 1, "javdb", "{}", int(time.time())),
        ).lastrowid)


def _item(h: str, code: str, size: int, title: str) -> dict[str, Any]:
    return {
        "infohash": h, "title": title, "view_url": f"https://example.test/v/{h}",
        "magnet": "magnet:?xt=urn:btih:" + h, "size_bytes": size, "seeders": 1,
        "leechers": 0, "completed": 0, "code": code, "code_key": code.replace("-", ""),
        "tags": "2160p", "version_tags": "2160p",
    }


def _seed(sid: int) -> None:
    repo.upsert_items([
        _item("a" * 40, "ABC-001", 8 * GIB, "ABC-001 4K 2160p"),
        _item("b" * 40, "ABC-001", 6 * GIB, "ABC-001 4K 2160p"),
    ], source_id=sid)


def test_operation_is_visible_before_qb_add_with_request_ids(monkeypatch) -> None:
    sid = _source()
    _seed(sid)
    started = asyncio.Event()
    release = asyncio.Event()

    class SlowQbit(FakeQbit):
        async def add(self, magnet: str, **kwargs: Any) -> bool:
            self.add_calls += 1
            started.set()
            await release.wait()
            self.added.append(magnet)
            return True

    fake = SlowQbit()
    monkeypatch.setattr(downloads, "shared_client", lambda: fake)
    monkeypatch.setattr(selector, "live_stats", _live({"a" * 40: 5, "b" * 40: 20}))
    token = _mint("work", "ABC001", preferred="preferred")

    async def scenario() -> tuple[httpx.Response, dict[str, Any], int]:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://suk.test") as client:
            task = asyncio.create_task(client.post("/api/downloads/smart", json={
                "request_id": "req-m1-0001", "mode": "work", "code_key": "ABC001",
                "scope_token": token,
            }))
            await asyncio.wait_for(started.wait(), timeout=5)
            # The minimal reference is persisted before qB add; GET is read-only.
            info_before = fake.info_calls
            r = await client.get("/api/downloads/smart/operations",
                                 params={"request_ids": "req-m1-0001,other-id"})
            info_after = fake.info_calls
            release.set()
            resp = await task
            return resp, r.json(), info_after - info_before

    resp, listing, info_calls = asyncio.run(scenario())
    assert resp.status_code == 200 and resp.json()["status"] == "sent", resp.text
    assert info_calls == 0
    assert listing["total"] == 1
    op = listing["items"][0]
    assert op["request_id"] == "req-m1-0001"
    assert op["status"] == "in_progress" and op["stage"] == "submitting"
    assert fake.add_calls == 1
    # Another request-id filter must not return this operation.
    assert _call("GET", "/api/downloads/smart/operations?request_ids=other-id").json()["total"] == 0


def test_finish_persistence_failure_becomes_uncertain_and_verify_settles_once(monkeypatch) -> None:
    sid = _source()
    _seed(sid)
    fake = FakeQbit()
    monkeypatch.setattr(downloads, "shared_client", lambda: fake)
    monkeypatch.setattr(selector, "live_stats", _live({"a" * 40: 5, "b" * 40: 20}))
    real_finish = smart._op_finish
    monkeypatch.setattr(smart, "_op_finish", lambda *a, **k: False)
    token = _mint("work", "ABC001", preferred="preferred")
    body = _call("POST", "/api/downloads/smart", json={
        "request_id": "req-m2-0001", "mode": "work", "code_key": "ABC001", "scope_token": token,
    }).json()
    assert body["status"] == "uncertain", body
    assert "操作记录写入失败" in body["error"]
    assert fake.add_calls == 1
    with db.session() as conn:
        row = conn.execute("SELECT status, stage FROM smart_operations WHERE request_id='req-m2-0001'").fetchone()
    assert row["status"] == "in_progress" and row["stage"] == "submitting"

    # Fresh in_progress: read-only verify sees the hash but lets the live flow settle.
    fake.tasks = [{"hash": "b" * 40}]
    v1 = _call("POST", "/api/downloads/smart/operations/req-m2-0001/verify").json()
    assert v1["status"] == "present" and v1["settled"] is False and v1["read_only"] is True
    assert _call("GET", "/api/downloads/smart/operations/req-m2-0001").json()["status"] == "in_progress"

    # Owner is gone and heartbeat is stale: verify settles exactly once.
    old = int(time.time()) - smart.OP_STALE_SEC - 10
    with db.session() as conn:
        conn.execute("UPDATE smart_operations SET heartbeat_at=?, updated_at=? WHERE request_id='req-m2-0001'", (old, old))
    v2 = _call("POST", "/api/downloads/smart/operations/req-m2-0001/verify").json()
    assert v2["status"] == "present" and v2["settled"] is True
    v3 = _call("POST", "/api/downloads/smart/operations/req-m2-0001/verify").json()
    assert v3["status"] == "present" and v3["settled"] is True
    op = _call("GET", "/api/downloads/smart/operations/req-m2-0001").json()
    assert op["status"] == "already_present"
    with db.session() as conn:
        n = conn.execute("SELECT COUNT(*) AS n FROM download_log WHERE infohash=? AND status='already_present'", ("b" * 40,)).fetchone()["n"]
    assert n == 1
    assert fake.add_calls == 1
    # A late finish by the old owner cannot upgrade/downgrade the settled record.
    assert real_finish("req-m2-0001", "", {"request_id": "req-m2-0001", "status": "sent"}, int(time.time())) is False
    assert _call("GET", "/api/downloads/smart/operations/req-m2-0001").json()["status"] == "already_present"


def test_operation_state_cas_is_monotonic() -> None:
    now = int(time.time())
    old = now - smart.OP_STALE_SEC - 5
    with db.session() as conn:
        conn.execute(
            """INSERT INTO smart_operations(request_id,user,fingerprint,mode,code_key,infohash,status,
                   result_json,created_at,updated_at,stage,owner_token,heartbeat_at)
               VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            ("req-m3-0001", "anonymous", "fp", "work", "ABC001", "", "in_progress", "{}",
             old, old, "before_submit", "owner-a", old),
        )
    # Wrong owner cannot settle, stage or finish.
    assert smart._op_settle_stale("req-m3-0001", "owner-b", now) is False
    assert smart._op_stage("req-m3-0001", "owner-b", "probing", now) is False
    assert smart._op_mark_submitting("req-m3-0001", "owner-b", now) is False
    assert smart._op_finish("req-m3-0001", "owner-b", {"status": "sent"}, now) is False
    # Correct owner can settle a stale pre-submit stage -> not_sent (it can
    # never reach the add call after losing the CAS); a later finish cannot
    # overwrite the settled record.
    assert smart._op_settle_stale("req-m3-0001", "owner-a", now) is True
    assert smart._op_finish("req-m3-0001", "owner-a", {"status": "sent"}, now) is False
    with db.session() as conn:
        row = conn.execute("SELECT status, stage FROM smart_operations WHERE request_id='req-m3-0001'").fetchone()
    assert row["status"] == "not_sent" and row["stage"] == "not_sent"

    # A stale row already in submitting may have reached qB: it must stay
    # in_progress/uncertain and never be settled to not_sent by timeout.
    with db.session() as conn:
        conn.execute(
            """INSERT INTO smart_operations(request_id,user,fingerprint,mode,code_key,infohash,status,
                   result_json,created_at,updated_at,stage,owner_token,heartbeat_at)
               VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            ("req-m3-0003", "anonymous", "fp3", "work", "ABC001", "", "in_progress", "{}",
             old, old, "submitting", "owner-c", old),
        )
    assert smart._op_settle_stale("req-m3-0003", "owner-c", now) is False
    with db.session() as conn:
        row3 = conn.execute("SELECT status, stage FROM smart_operations WHERE request_id='req-m3-0003'").fetchone()
    assert row3["status"] == "in_progress" and row3["stage"] == "submitting"

    # Terminal sent records are never downgraded by finish or verify.
    with db.session() as conn:
        conn.execute(
            """INSERT INTO smart_operations(request_id,user,fingerprint,mode,code_key,infohash,status,
                   result_json,created_at,updated_at,stage,selected_infohash,selected_json)
               VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            ("req-m3-0002", "anonymous", "fp2", "work", "ABC001", "", "sent",
             json.dumps({"status": "sent"}), now, now, "done", "b" * 40,
             json.dumps({"infohash": "b" * 40})),
        )
    assert smart._op_finish("req-m3-0002", "any", {"status": "failed"}, now) is False
    op2 = smart._op_get("req-m3-0002")
    assert smart._confirm_operation_present(op2, "b" * 40, now) is True
    with db.session() as conn:
        row2 = conn.execute("SELECT status FROM smart_operations WHERE request_id='req-m3-0002'").fetchone()
        logs = conn.execute("SELECT COUNT(*) AS n FROM download_log").fetchone()["n"]
    assert row2["status"] == "sent" and logs == 0


def test_verify_reports_target_change_and_credential_rotation_separately(monkeypatch) -> None:
    sid = _source()
    _seed(sid)
    fake = FakeQbit()
    monkeypatch.setattr(downloads, "shared_client", lambda: fake)
    monkeypatch.setattr(selector, "live_stats", _live({"a" * 40: 5, "b" * 40: 20}))
    token = _mint("work", "ABC001", preferred="preferred")
    body = _call("POST", "/api/downloads/smart", json={
        "request_id": "req-m4-0001", "mode": "work", "code_key": "ABC001", "scope_token": token,
    }).json()
    assert body["status"] == "sent", body
    with db.session() as conn:
        op = dict(conn.execute("SELECT target_fp, auth_fp FROM smart_operations WHERE request_id='req-m4-0001'").fetchone())
    assert op["target_fp"] and op["auth_fp"]

    fake.tasks = [{"hash": "b" * 40}]
    old_save = settings_store.get("qbit.savepath")
    settings_store.set_many({"qbit.savepath": "/other-path"})
    v = _call("POST", "/api/downloads/smart/operations/req-m4-0001/verify").json()
    assert v["status"] == "target_changed" and v["target_changed"] is True
    assert v["read_only"] is True
    settings_store.set_many({"qbit.savepath": old_save or ""})

    with db.session() as conn:
        conn.execute("UPDATE smart_operations SET auth_fp='rotated-credential' WHERE request_id='req-m4-0001'")
    v2 = _call("POST", "/api/downloads/smart/operations/req-m4-0001/verify").json()
    assert v2["status"] == "present" and v2["target_changed"] is False
    assert v2["credential_changed"] is True
    assert _call("GET", "/api/downloads/smart/operations/req-m4-0001").json()["status"] == "sent"
    assert fake.add_calls == 1

    # User isolation: another user cannot read or verify the operation by id.
    other = smart.list_operations("other-user", request_ids=["req-m4-0001"])
    assert other["items"] == [] and other["total"] == 0
    assert asyncio.run(smart.verify_operation("req-m4-0001", "other-user", fake)) is None
    assert smart.unresolved_conflict("OTHER", "c" * 40) is None


def test_manual_add_target_gate_aborts_without_add(monkeypatch) -> None:
    sid = _source()
    _seed(sid)
    fake = FakeQbit()
    monkeypatch.setattr(downloads, "shared_client", lambda: fake)
    monkeypatch.setattr(selector, "live_stats", _live({"b" * 40: 20}))

    async def ensure_changes(category: str) -> None:
        settings_store.set_many({"qbit.savepath": "/changed-midflight"})

    fake.ensure_category_exists = ensure_changes  # type: ignore[attr-defined]
    resolved = selector.resolve_candidate("b" * 40, sid)
    r = _call("POST", "/api/downloads", json={
        "infohash": "b" * 40, "source_id": sid, "evidence_rev": resolved["evidence_rev"],
        "category": "suk",
    })
    assert r.status_code == 409 and r.json()["code"] == "target_changed", r.text
    assert fake.add_calls == 0
