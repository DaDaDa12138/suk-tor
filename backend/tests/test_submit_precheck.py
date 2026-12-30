"""Pre-submit vs post-submit semantics for manual, smart and deferred sends."""
from __future__ import annotations

import asyncio
import time
from typing import Any

import httpx
import pytest

from app import db, deferred, qbit, repo, selector, settings_store, smart
from app.api import downloads
from app.main import app

GIB = 1024**3
HASH = "a" * 40
CODE = "ABC-001"
CODE_KEY = "ABC001"
_REAL_ASYNC_CLIENT = httpx.AsyncClient


def call(method: str, path: str, **kwargs: Any) -> httpx.Response:
    async def run() -> httpx.Response:
        transport = httpx.ASGITransport(app=app)
        async with _REAL_ASYNC_CLIENT(transport=transport, base_url="http://suk.test") as c:
            return await c.request(method, path, **kwargs)
    return asyncio.run(run())


def _mock_client(categories: dict[str, Any], info: list[dict[str, Any]], *,
                 add_status: int = 200, seen: dict[str, Any]) -> qbit.QbitClient:
    def handler(request: httpx.Request) -> httpx.Response:
        seen["requests"].append((request.method, request.url.path))
        if request.method == "POST" and request.url.path == "/api/v2/torrents/add":
            seen["add_posts"] += 1
            return httpx.Response(add_status, text="Ok." if add_status == 200 else "synthetic failure")
        if request.method == "GET" and request.url.path == "/api/v2/torrents/info":
            return httpx.Response(200, json=info)
        if request.method == "GET" and request.url.path == "/api/v2/torrents/categories":
            return httpx.Response(200, json=categories)
        return httpx.Response(404)
    client = qbit.QbitClient("http://qb.test:8080", "admin", "")
    client._logged_in = True
    client._client = _REAL_ASYNC_CLIENT(
        base_url="http://qb.test:8080/", transport=httpx.MockTransport(handler)
    )
    return client


@pytest.fixture(autouse=True)
def _env():
    old = {k: settings_store.get(k) for k in (
        "qbit.url", "qbit.username", "qbit.password_enc", "qbit.api_key_enc",
        "qbit.savepath", "qbit.category", "qbit.deferred_enabled",
        "qbit.deferred_min_seeders", "qbit.deferred_interval", "qbit.deferred_days",
    )}
    db.init_db()
    with db.session() as conn:
        for table in ("smart_operations", "deferred_downloads", "download_log",
                      "downloaded_codes", "source_items", "torrents", "sources", "source_rounds"):
            conn.execute(f"DELETE FROM {table}")
    settings_store.set_many({
        "qbit.url": "http://qb.test:8080", "qbit.username": "admin",
        "qbit.password_enc": "", "qbit.api_key_enc": "",
        "qbit.savepath": "/downloads", "qbit.category": "missing-cat",
        "qbit.deferred_enabled": True, "qbit.deferred_min_seeders": 1,
        "qbit.deferred_interval": 10, "qbit.deferred_days": 7,
    })
    smart.reset_probe_cache()
    yield
    settings_store.set_many(old)
    deferred.LOOP_ALIVE = False


def _seed() -> tuple[int, str]:
    now = int(time.time())
    with db.session() as conn:
        sid = int(conn.execute(
            "INSERT INTO sources(name,url,enabled,kind,params,created_at) VALUES(?,?,?,?,?,?)",
            ("jd-pre", "https://example.test", 1, "javdb", "{}", now),
        ).lastrowid)
    repo.upsert_items([{
        "infohash": HASH, "title": f"{CODE} synthetic", "view_url": "https://example.test/v/1",
        "magnet": "magnet:?xt=urn:btih:" + HASH, "size_bytes": 8 * GIB,
        "seeders": 0, "leechers": 0, "completed": 0,
        "code": CODE, "code_key": CODE_KEY, "published_at": now,
        "torrent_posted_at": now, "source_published_at": now,
        "time_kind": "source_published", "time_precision": "second", "time_source": "synthetic",
    }], source_id=sid)
    resolved = selector.resolve_candidate(HASH, sid)
    assert resolved["ok"], resolved
    return sid, str(resolved["evidence_rev"])


def _live():
    async def fn(rows):
        return {HASH: {"seeders": 5, "leechers": 1, "completed": 2}}
    return fn


def test_manual_category_precheck_returns_4xx_without_uncertain_ledger(monkeypatch) -> None:
    sid, rev = _seed()
    seen = {"requests": [], "add_posts": 0}
    client = _mock_client({"suk": {}}, [], seen=seen)
    monkeypatch.setattr(downloads, "shared_client", lambda: client)
    monkeypatch.setattr(selector, "live_stats", _live())
    r = call("POST", "/api/downloads", json={
        "infohash": HASH, "source_id": sid, "evidence_rev": rev, "category": "missing-cat",
    })
    assert r.status_code == 409, r.text
    assert r.json()["code"] == "pre_submit_failed"
    assert "不存在" in r.json()["detail"]
    assert seen["add_posts"] == 0
    with db.session() as conn:
        assert conn.execute("SELECT COUNT(*) AS c FROM download_log").fetchone()["c"] == 0
        assert conn.execute("SELECT COUNT(*) AS c FROM smart_operations").fetchone()["c"] == 0


def test_smart_category_precheck_is_not_sent_and_not_blocking(monkeypatch) -> None:
    sid, _rev = _seed()
    seen = {"requests": [], "add_posts": 0}
    client = _mock_client({"suk": {}}, [], seen=seen)
    monkeypatch.setattr(downloads, "shared_client", lambda: client)
    monkeypatch.setattr(selector, "live_stats", _live())
    token = call("GET", f"/api/feed/scope?mode=work&code_key={CODE_KEY}").json()["scope_token"]
    body = call("POST", "/api/downloads/smart", json={
        "request_id": "req-pre-0001", "mode": "work", "code_key": CODE_KEY, "scope_token": token,
    }).json()
    assert body["status"] == "not_sent", body
    assert body["submit_disposition"] == "not_attempted", body
    assert "发送前检查失败" in body["error"]
    assert seen["add_posts"] == 0
    with db.session() as conn:
        op = dict(conn.execute(
            "SELECT status, submit_disposition, stage FROM smart_operations WHERE request_id='req-pre-0001'"
        ).fetchone())
        logs = conn.execute("SELECT COUNT(*) AS c FROM download_log").fetchone()["c"]
    assert op == {"status": "not_sent", "submit_disposition": "not_attempted", "stage": "done"}
    assert logs == 0
    assert smart.unresolved_conflict(CODE_KEY, HASH) is None
    second = call("POST", "/api/downloads/smart", json={
        "request_id": "req-pre-0002", "mode": "work", "code_key": CODE_KEY, "scope_token": token,
    }).json()
    assert second["status"] == "not_sent" and second["submit_disposition"] == "not_attempted"
    assert seen["add_posts"] == 0


def test_smart_real_post_submit_uncertainty_still_blocks(monkeypatch) -> None:
    sid, _rev = _seed()
    seen = {"requests": [], "add_posts": 0}
    client = _mock_client({"suk": {}}, [], add_status=500, seen=seen)
    monkeypatch.setattr(downloads, "shared_client", lambda: client)
    monkeypatch.setattr(selector, "live_stats", _live())
    settings_store.set_many({"qbit.category": "suk"})
    token = call("GET", f"/api/feed/scope?mode=work&code_key={CODE_KEY}").json()["scope_token"]
    body = call("POST", "/api/downloads/smart", json={
        "request_id": "req-unc-0001", "mode": "work", "code_key": CODE_KEY, "scope_token": token,
    }).json()
    assert body["status"] == "uncertain", body
    assert body["submit_disposition"] == "may_have_submitted"
    assert seen["add_posts"] == 1
    assert smart.unresolved_conflict(CODE_KEY, HASH) is not None
    token2 = call("GET", f"/api/feed/scope?mode=work&code_key={CODE_KEY}").json()["scope_token"]
    blocked = call("POST", "/api/downloads/smart", json={
        "request_id": "req-unc-0002", "mode": "work", "code_key": CODE_KEY, "scope_token": token2,
    }).json()
    assert blocked["status"] == "unresolved_conflict", blocked
    assert seen["add_posts"] == 1


def test_deferred_category_precheck_stays_authorized_and_retries_after_fix(monkeypatch) -> None:
    sid, rev = _seed()
    seen = {"requests": [], "add_posts": 0}
    categories: dict[str, Any] = {"suk": {}}
    client = _mock_client(categories, [], seen=seen)
    monkeypatch.setattr(selector, "live_stats", _live())
    deferred.LOOP_ALIVE = True
    reg = call("POST", "/api/deferred/wait", json={
        "infohash": HASH, "source_id": sid, "evidence_rev": rev,
    })
    assert reg.status_code == 202, reg.text
    now = int(time.time())
    first = asyncio.run(deferred.tick(client=client, now=now + 601))
    assert first["sent"] == 0 and first["ok"] is True
    assert seen["add_posts"] == 0
    row = deferred._get_row(HASH)
    assert row is not None
    assert row["status"] == "authorized_waiting"
    assert row["policy_state"] == "authorized"
    assert (row["error"] or "").startswith("发送前检查失败")
    assert row["attempts"] == 1 and row["claim_at"] == 0
    with db.session() as conn:
        assert conn.execute(
            "SELECT COUNT(*) AS c FROM download_log WHERE infohash=?", (HASH,)
        ).fetchone()["c"] == 0

    # Fix the remote destination by creating the category in qB; the captured
    # auth_category stays unchanged and the same authorized row can succeed.
    categories["missing-cat"] = {}
    second = asyncio.run(deferred.tick(client=client, now=now + 601 + 1201))
    assert second["sent"] == 1, second
    assert seen["add_posts"] == 1
    row = deferred._get_row(HASH)
    assert row is not None and row["status"] == "sent"
    with db.session() as conn:
        logs = [dict(r) for r in conn.execute(
            "SELECT status FROM download_log WHERE infohash=?", (HASH,)
        ).fetchall()]
    assert [x["status"] for x in logs] == ["added"]


def test_deferred_work_code_category_precheck_stays_authorized_and_retries(monkeypatch) -> None:
    sid, _rev = _seed()
    seen = {"requests": [], "add_posts": 0}
    categories: dict[str, Any] = {"suk": {}}
    client = _mock_client(categories, [], seen=seen)
    deferred.LOOP_ALIVE = True

    async def fake_probe(hashes, budget=deferred.WORK_PROBE_BUDGET):
        return {str(h).lower(): {"seeders": 5, "leechers": 1, "completed": 2} for h in hashes}

    monkeypatch.setattr(deferred, "_probe_cached", fake_probe)
    preview = asyncio.run(deferred.preview_work_codes([CODE]))
    item = preview["items"][0]
    assert item["conclusion"] == "ready", item
    confirmed = asyncio.run(deferred.confirm_work_codes([
        {"code": CODE, "preview_token": item["preview_token"]}
    ], operator="tester"))
    assert confirmed["ok_count"] == 1, confirmed
    key = deferred._work_key(CODE_KEY)
    now = int(time.time())
    first = asyncio.run(deferred.tick(client=client, now=now + 601))
    assert first["sent"] == 0 and first["ok"] is True
    assert seen["add_posts"] == 0
    row = deferred._get_row(key)
    assert row is not None
    assert row["status"] == "authorized_waiting" and row["policy_state"] == "authorized"
    assert (row["error"] or "").startswith("发送前检查失败")
    assert row["attempts"] == 1 and row["claim_at"] == 0
    categories["missing-cat"] = {}
    second = asyncio.run(deferred.tick(client=client, now=now + 601 + 1201))
    assert second["sent"] == 1, second
    assert seen["add_posts"] == 1
    row = deferred._get_row(key)
    assert row is not None and row["status"] == "sent"


class ManualQbit:
    """Local qBittorrent double for manual post-submit uncertainty paths."""

    def __init__(self) -> None:
        self.add_calls = 0
        self.add_mode = "raise"
        self.info_error = False
        self.info_error_after_add = False
        self.tasks: list[dict[str, Any]] = []

    async def info(self) -> list[dict[str, Any]]:
        if self.info_error:
            raise RuntimeError("synthetic qB info 503")
        return list(self.tasks)

    async def categories(self) -> dict[str, Any]:
        return {"suk": {}}

    async def ensure_category_exists(self, name: str) -> None:
        if name and name not in {"suk"}:
            raise RuntimeError("分类不存在")

    async def add(self, magnet: str, **kwargs: Any) -> bool:
        self.add_calls += 1
        if self.add_mode == "raise":
            if self.info_error_after_add:
                self.info_error = True
            raise RuntimeError("synthetic qB add timeout")
        if self.add_mode == "exists":
            self.tasks = [{"hash": HASH}]
            return False
        return True


@pytest.mark.parametrize("info_mode", ["absent", "error"])
def test_manual_post_submit_uncertain_is_persistent_and_blocks_all_senders(
    monkeypatch, info_mode: str,
) -> None:
    sid, rev = _seed()
    fake = ManualQbit()
    fake.info_error_after_add = info_mode == "error"
    monkeypatch.setattr(downloads, "shared_client", lambda: fake)
    monkeypatch.setattr(selector, "live_stats", _live())
    settings_store.set_many({"qbit.category": "suk"})
    payload = {"infohash": HASH, "source_id": sid, "evidence_rev": rev, "category": "suk"}

    first = call("POST", "/api/downloads", json=payload)
    assert first.status_code == 504, first.text
    body = first.json()
    assert body["code"] == "submit_uncertain"
    assert body["status"] == "uncertain" and body["reconcile_required"] is True
    assert body["request_id"].startswith("manual-")
    assert body["verify_mode"] == "operation"
    assert body["persistence_state"] == "operation_ledger"
    assert body["persisted"] is True and body["download_log_persisted"] is True
    assert body["operation_ledger_persisted"] is True and body["history_available"] is True
    assert body["uncertain"]["infohash"] == HASH and body["uncertain"]["retryable"] is False
    assert body["uncertain"]["request_id"] == body["request_id"]
    assert body["uncertain"]["verify_endpoint"].endswith(f"/{body['request_id']}/verify")
    assert fake.add_calls == 1
    with db.session() as conn:
        logs = [dict(r) for r in conn.execute(
            "SELECT * FROM download_log WHERE infohash=? ORDER BY id", (HASH,)
        ).fetchall()]
    assert len(logs) == 1 and logs[0]["status"] == "uncertain"
    assert logs[0]["qbit_hash"] is None

    # Every later send path sees the manual uncertain record before POST.
    second = call("POST", "/api/downloads", json=payload)
    assert second.status_code == 409 and second.json()["code"] == "unresolved_operation"
    assert fake.add_calls == 1

    token = call("GET", f"/api/feed/scope?mode=work&code_key={CODE_KEY}").json()["scope_token"]
    smart_r = call("POST", "/api/downloads/smart", json={
        "request_id": "req-manual-unc-1", "mode": "work", "code_key": CODE_KEY,
        "scope_token": token,
    }).json()
    assert smart_r["status"] == "unresolved_conflict", smart_r
    assert fake.add_calls == 1

    async def deferred_send() -> None:
        with pytest.raises(qbit.QbitPreSubmitError):
            await deferred._send_one(
                fake, {"infohash": HASH, "code_key": CODE_KEY, "title": "synthetic"},
                {"qbit.savepath": "/downloads", "qbit.category": "suk"}, now=int(time.time()),
            )
    asyncio.run(deferred_send())
    assert fake.add_calls == 1

    # Existing read-only smart verify path settles only when the exact hash is present.
    fake.info_error = False
    fake.tasks = [{"hash": HASH}]
    verify = call("POST", f"/api/downloads/smart/operations/{body['request_id']}/verify")
    assert verify.status_code == 200 and verify.json()["status"] == "present", verify.text
    op = call("GET", f"/api/downloads/smart/operations/{body['request_id']}").json()
    assert op["status"] == "already_present" and op["submit_disposition"] == "confirmed_present"
    with db.session() as conn:
        log = dict(conn.execute(
            "SELECT status, qbit_hash FROM download_log WHERE infohash=? ORDER BY id DESC LIMIT 1",
            (HASH,),
        ).fetchone())
        code = dict(conn.execute(
            "SELECT status FROM downloaded_codes WHERE code_key=?", (CODE_KEY,)
        ).fetchone())
    assert log == {"status": "already_present", "qbit_hash": HASH}
    assert code["status"] == "already_present"
    assert smart.unresolved_conflict(CODE_KEY, HASH) is None
    assert fake.add_calls == 1

    # A later manual request now uses the normal duplicate path, never a second add.
    again = call("POST", "/api/downloads", json=payload)
    assert again.status_code == 200 and again.json()["already"] is True
    assert fake.add_calls == 1


def test_manual_explicit_qb_already_present_settles_without_uncertain(monkeypatch) -> None:
    sid, rev = _seed()
    fake = ManualQbit()
    fake.add_mode = "exists"
    fake.tasks = []
    monkeypatch.setattr(downloads, "shared_client", lambda: fake)
    monkeypatch.setattr(selector, "live_stats", _live())
    settings_store.set_many({"qbit.category": "suk"})
    r = call("POST", "/api/downloads", json={
        "infohash": HASH, "source_id": sid, "evidence_rev": rev, "category": "suk",
    })
    assert r.status_code == 200, r.text
    assert r.json()["already"] is True
    assert fake.add_calls == 1
    with db.session() as conn:
        statuses = [r["status"] for r in conn.execute(
            "SELECT status FROM download_log WHERE infohash=? ORDER BY id", (HASH,)
        ).fetchall()]
    assert statuses == ["exists"]
    assert smart.unresolved_conflict(CODE_KEY, HASH) is None


def test_manual_mock_transport_post_500_unseen_is_uncertain_and_single_post(monkeypatch) -> None:
    sid, rev = _seed()
    seen = {"requests": [], "add_posts": 0}
    client = _mock_client({"suk": {}}, [], add_status=500, seen=seen)
    monkeypatch.setattr(downloads, "shared_client", lambda: client)
    monkeypatch.setattr(selector, "live_stats", _live())
    settings_store.set_many({"qbit.category": "suk"})
    payload = {"infohash": HASH, "source_id": sid, "evidence_rev": rev, "category": "suk"}
    first = call("POST", "/api/downloads", json=payload)
    assert first.status_code == 504, first.text
    assert first.json()["code"] == "submit_uncertain"
    assert seen["add_posts"] == 1
    second = call("POST", "/api/downloads", json=payload)
    assert second.status_code == 409 and second.json()["code"] == "unresolved_operation"
    assert seen["add_posts"] == 1


def test_legacy_manual_uncertain_raw_error_blocks_all_paths_without_history_rewrite(monkeypatch) -> None:
    sid, rev = _seed()
    fake = ManualQbit()
    fake.info_error = False
    fake.tasks = []
    monkeypatch.setattr(downloads, "shared_client", lambda: fake)
    monkeypatch.setattr(selector, "live_stats", _live())
    settings_store.set_many({"qbit.category": "suk"})
    with db.session() as conn:
        conn.execute(
            "INSERT INTO download_log(infohash, qbit_hash, savepath, category, added_at, status, error) "
            "VALUES(?,?,?,?,?,?,?)",
            (HASH, None, "/downloads", "suk", 1000, "uncertain", "legacy qB timeout"),
        )
        legacy_before = dict(conn.execute(
            "SELECT id, infohash, status, error, qbit_hash FROM download_log WHERE infohash=? ORDER BY id DESC LIMIT 1",
            (HASH,),
        ).fetchone())
    # Restart/upgrade readability: an idempotent startup migration does not
    # rewrite the historical row and the conflict remains visible.
    db.init_db()
    conflict = smart.unresolved_conflict(CODE_KEY, HASH)
    assert conflict is not None and conflict["source"] == "download_log"

    payload = {"infohash": HASH, "source_id": sid, "evidence_rev": rev, "category": "suk"}
    manual = call("POST", "/api/downloads", json=payload)
    assert manual.status_code == 409 and manual.json()["code"] == "unresolved_operation"
    assert fake.add_calls == 0

    token = call("GET", f"/api/feed/scope?mode=work&code_key={CODE_KEY}").json()["scope_token"]
    smart_r = call("POST", "/api/downloads/smart", json={
        "request_id": "req-legacy-unc-1", "mode": "work", "code_key": CODE_KEY,
        "scope_token": token,
    }).json()
    assert smart_r["status"] == "unresolved_conflict", smart_r
    assert fake.add_calls == 0

    async def deferred_send() -> None:
        with pytest.raises(qbit.QbitPreSubmitError):
            await deferred._send_one(
                fake, {"infohash": HASH, "code_key": CODE_KEY, "title": "synthetic"},
                {"qbit.savepath": "/downloads", "qbit.category": "suk"}, now=int(time.time()),
            )
    asyncio.run(deferred_send())
    assert fake.add_calls == 0

    # Read-only reconcile with the hash absent keeps the legacy row and guard.
    rec_absent = call("POST", "/api/downloads/reconcile")
    assert rec_absent.status_code == 200 and rec_absent.json()["uncertain_confirmed"] == 0
    assert smart.unresolved_conflict(CODE_KEY, HASH) is not None
    with db.session() as conn:
        legacy_after = dict(conn.execute(
            "SELECT id, infohash, status, error, qbit_hash FROM download_log WHERE id=?",
            (legacy_before["id"],),
        ).fetchone())
    assert legacy_after == legacy_before

    # A later failed row does not prove non-submission; a later positive
    # settled row does replace the historical uncertainty.
    with db.session() as conn:
        conn.execute(
            "INSERT INTO download_log(infohash, qbit_hash, savepath, category, added_at, status, error) "
            "VALUES(?,?,?,?,?,?,?)",
            (HASH, None, "/downloads", "suk", 1001, "failed", "later failed probe"),
        )
    assert smart.unresolved_conflict(CODE_KEY, HASH) is not None
    with db.session() as conn:
        conn.execute(
            "INSERT INTO download_log(infohash, qbit_hash, savepath, category, added_at, status, error) "
            "VALUES(?,?,?,?,?,?,?)",
            (HASH, HASH, "/downloads", "suk", 1002, "exists", "later positive confirmation"),
        )
    assert smart.unresolved_conflict(CODE_KEY, HASH) is None
    assert smart.unresolved_conflict("OTHER999", "9" * 40) is None


def test_manual_uncertain_smart_ledger_failure_uses_existing_reconcile_fallback(monkeypatch) -> None:
    sid, rev = _seed()
    fake = ManualQbit()
    fake.add_mode = "raise"
    fake.info_error = False
    fake.tasks = []
    monkeypatch.setattr(downloads, "shared_client", lambda: fake)
    monkeypatch.setattr(selector, "live_stats", _live())
    monkeypatch.setattr(smart, "record_manual_uncertain", lambda *a, **k: False)
    settings_store.set_many({"qbit.category": "suk"})
    payload = {"infohash": HASH, "source_id": sid, "evidence_rev": rev, "category": "suk"}

    first = call("POST", "/api/downloads", json=payload)
    assert first.status_code == 504, first.text
    body = first.json()
    assert body["code"] == "submit_uncertain" and body["status"] == "uncertain"
    assert body["retryable"] is False and body["reconcile_required"] is True
    assert body["request_id"] is None and body["history_available"] is False
    assert body["verify_mode"] == "reconcile"
    assert body["verify_endpoint"] == "/api/downloads/reconcile"
    assert "smart/operations" not in body["verify_endpoint"]
    assert body["persistence_state"] == "download_log_fallback"
    assert body["persisted"] is True and body["download_log_persisted"] is True
    assert body["operation_ledger_persisted"] is False
    assert body["uncertain"]["request_id"] is None
    assert fake.add_calls == 1

    second = call("POST", "/api/downloads", json=payload)
    assert second.status_code == 409 and second.json()["code"] == "unresolved_operation"
    assert fake.add_calls == 1

    absent = call("POST", "/api/downloads/reconcile")
    assert absent.status_code == 200 and absent.json()["uncertain_confirmed"] == 0
    assert smart.unresolved_conflict(CODE_KEY, HASH) is not None
    assert fake.add_calls == 1

    fake.tasks = [{"hash": HASH}]
    present = call("POST", "/api/downloads/reconcile")
    assert present.status_code == 200 and present.json()["uncertain_confirmed"] == 1
    assert smart.unresolved_conflict(CODE_KEY, HASH) is None
    with db.session() as conn:
        log = dict(conn.execute(
            "SELECT status, qbit_hash FROM download_log WHERE infohash=? ORDER BY id DESC LIMIT 1",
            (HASH,),
        ).fetchone())
    assert log == {"status": "exists", "qbit_hash": HASH}

    again = call("POST", "/api/downloads", json=payload)
    assert again.status_code == 200 and again.json()["already"] is True
    assert fake.add_calls == 1


def test_manual_uncertain_operation_ledger_survives_download_log_failure(monkeypatch) -> None:
    sid, rev = _seed()
    fake = ManualQbit()
    fake.add_mode = "raise"
    fake.info_error = False
    fake.tasks = []
    monkeypatch.setattr(downloads, "shared_client", lambda: fake)
    monkeypatch.setattr(selector, "live_stats", _live())
    original_log = repo.log_download

    def broken_log(*args, **kwargs):
        raise RuntimeError("synthetic download_log write failure")

    monkeypatch.setattr(repo, "log_download", broken_log)
    settings_store.set_many({"qbit.category": "suk"})
    payload = {"infohash": HASH, "source_id": sid, "evidence_rev": rev, "category": "suk"}
    first = call("POST", "/api/downloads", json=payload)
    assert first.status_code == 504, first.text
    body = first.json()
    assert body["persistence_state"] == "operation_ledger"
    assert body["persisted"] is True and body["download_log_persisted"] is False
    assert body["operation_ledger_persisted"] is True and body["history_available"] is True
    assert body["verify_mode"] == "operation"
    assert body["request_id"] and body["verify_endpoint"].endswith(f"/{body['request_id']}/verify")
    assert fake.add_calls == 1

    monkeypatch.setattr(repo, "log_download", original_log)
    fake.tasks = [{"hash": HASH}]
    verify = call("POST", f"/api/downloads/smart/operations/{body['request_id']}/verify")
    assert verify.status_code == 200 and verify.json()["status"] == "present", verify.text
    assert smart.unresolved_conflict(CODE_KEY, HASH) is None
    assert fake.add_calls == 1


def test_manual_uncertain_insufficient_persistence_keeps_local_guard_until_reconcile(monkeypatch) -> None:
    sid, rev = _seed()
    fake = ManualQbit()
    fake.add_mode = "raise"
    fake.info_error = False
    fake.tasks = []
    monkeypatch.setattr(downloads, "shared_client", lambda: fake)
    monkeypatch.setattr(selector, "live_stats", _live())
    original_log = repo.log_download

    def broken_log(*args, **kwargs):
        raise RuntimeError("synthetic download_log write failure")

    monkeypatch.setattr(repo, "log_download", broken_log)
    monkeypatch.setattr(smart, "record_manual_uncertain", lambda *a, **k: False)
    smart.clear_local_uncertain()
    settings_store.set_many({"qbit.category": "suk"})
    payload = {"infohash": HASH, "source_id": sid, "evidence_rev": rev, "category": "suk"}
    first = call("POST", "/api/downloads", json=payload)
    assert first.status_code == 504, first.text
    body = first.json()
    assert body["persistence_state"] == "insufficient"
    assert body["persisted"] is False and body["download_log_persisted"] is False
    assert body["operation_ledger_persisted"] is False and body["history_available"] is False
    assert body["request_id"] is None and body["verify_endpoint"] == "/api/downloads/reconcile"
    assert body["retryable"] is False and body["persistence_warning"]
    assert fake.add_calls == 1

    second = call("POST", "/api/downloads", json=payload)
    assert second.status_code == 409 and second.json()["code"] == "unresolved_operation"
    assert fake.add_calls == 1

    monkeypatch.setattr(repo, "log_download", original_log)
    fake.tasks = [{"hash": HASH}]
    rec = call("POST", "/api/downloads/reconcile")
    assert rec.status_code == 200
    assert smart.unresolved_conflict(CODE_KEY, HASH) is None
    again = call("POST", "/api/downloads", json=payload)
    assert again.status_code == 200 and again.json()["already"] is True
    assert fake.add_calls == 1


def test_legacy_uncertain_does_not_lock_after_settled_smart_conclusion() -> None:
    _sid, _rev = _seed()
    with db.session() as conn:
        conn.execute(
            "INSERT INTO download_log(infohash, qbit_hash, savepath, category, added_at, status, error) "
            "VALUES(?,?,?,?,?,?,?)",
            (HASH, None, "/downloads", "suk", 1000, "uncertain", "legacy raw timeout"),
        )
        conn.execute(
            """INSERT INTO smart_operations(request_id,user,fingerprint,mode,code_key,infohash,
                   status,result_json,created_at,updated_at,stage,selected_json,selected_infohash,
                   resolved_at,submit_disposition)
               VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            ("req-legacy-settled", "anonymous", "fp", "exact", CODE_KEY, HASH,
             "already_present", "{}", 1000, 1001, "done", "{}", HASH, 1001,
             "confirmed_present"),
        )
    assert smart.unresolved_conflict(CODE_KEY, HASH) is None


def test_manual_uncertain_smart_ledger_exception_uses_reconcile_fallback(monkeypatch) -> None:
    sid, rev = _seed()
    fake = ManualQbit()
    fake.add_mode = "raise"
    fake.info_error = False
    fake.tasks = []
    monkeypatch.setattr(downloads, "shared_client", lambda: fake)
    monkeypatch.setattr(selector, "live_stats", _live())

    def broken_op(*args, **kwargs):
        raise RuntimeError("synthetic smart_operations write failure")

    monkeypatch.setattr(smart, "record_manual_uncertain", broken_op)
    settings_store.set_many({"qbit.category": "suk"})
    payload = {"infohash": HASH, "source_id": sid, "evidence_rev": rev, "category": "suk"}
    first = call("POST", "/api/downloads", json=payload)
    assert first.status_code == 504, first.text
    body = first.json()
    assert body["persistence_state"] == "download_log_fallback"
    assert body["request_id"] is None and body["history_available"] is False
    assert body["verify_endpoint"] == "/api/downloads/reconcile"
    assert body["persisted"] is True and body["download_log_persisted"] is True
    assert body["operation_ledger_persisted"] is False
    assert fake.add_calls == 1
    second = call("POST", "/api/downloads", json=payload)
    assert second.status_code == 409 and second.json()["code"] == "unresolved_operation"
    assert fake.add_calls == 1


def _insert_log_row(infohash: str, status: str, added_at: int, error: str = "legacy raw") -> int:
    with db.session() as conn:
        cur = conn.execute(
            "INSERT INTO download_log(infohash, qbit_hash, savepath, category, added_at, status, error) "
            "VALUES(?,?,?,?,?,?,?)",
            (infohash, infohash if status in ("exists", "already_present") else None,
             "/downloads", "suk", added_at, status, error),
        )
        return int(cur.lastrowid)


def _insert_smart_positive(infohash: str, code_key: str, ts: int,
                           request_id: str = "req-r4-positive") -> None:
    with db.session() as conn:
        conn.execute(
            """INSERT INTO smart_operations(request_id,user,fingerprint,mode,code_key,infohash,
                   status,result_json,created_at,updated_at,stage,selected_json,selected_infohash,
                   resolved_at,submit_disposition)
               VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (request_id, "anonymous", "fp", "exact", code_key, infohash,
             "already_present", "{}", ts, ts, "done", "{}", infohash, ts,
             "confirmed_present"),
        )


def _clear_uncertain_tables() -> None:
    with db.session() as conn:
        conn.execute("DELETE FROM download_log")
        conn.execute("DELETE FROM smart_operations")


@pytest.mark.parametrize("order", ["smart_then_log", "log_then_smart"])
def test_cross_table_same_second_never_proves_order(order: str) -> None:
    _seed()
    ts = 1000
    if order == "smart_then_log":
        _insert_smart_positive(HASH, CODE_KEY, ts, f"req-r4-{order}")
        _insert_log_row(HASH, "uncertain", ts, "legacy raw timeout")
    else:
        _insert_log_row(HASH, "uncertain", ts, "legacy raw timeout")
        _insert_smart_positive(HASH, CODE_KEY, ts, f"req-r4-{order}")
    assert smart.unresolved_conflict(CODE_KEY, HASH) is not None


def test_same_second_unknown_order_still_settles_only_after_read_only_present(monkeypatch) -> None:
    _seed()
    ts = 1000
    _insert_smart_positive(HASH, CODE_KEY, ts, "req-r4-reconcile")
    _insert_log_row(HASH, "uncertain", ts, "legacy raw timeout")
    fake = ManualQbit()
    fake.tasks = []
    monkeypatch.setattr(downloads, "shared_client", lambda: fake)
    with db.session() as conn:
        before = dict(conn.execute(
            "SELECT id, status, error, qbit_hash FROM download_log WHERE infohash=? ORDER BY id DESC LIMIT 1",
            (HASH,),
        ).fetchone())
    assert smart.unresolved_conflict(CODE_KEY, HASH) is not None

    absent = call("POST", "/api/downloads/reconcile")
    assert absent.status_code == 200 and absent.json()["uncertain_confirmed"] == 0
    assert smart.unresolved_conflict(CODE_KEY, HASH) is not None
    with db.session() as conn:
        after_absent = dict(conn.execute(
            "SELECT id, status, error, qbit_hash FROM download_log WHERE id=?",
            (before["id"],),
        ).fetchone())
    assert after_absent == before

    fake.tasks = [{"hash": HASH}]
    present = call("POST", "/api/downloads/reconcile")
    assert present.status_code == 200 and present.json()["uncertain_confirmed"] == 1
    assert smart.unresolved_conflict(CODE_KEY, HASH) is None


def test_cross_table_strict_time_and_same_table_order_boundaries() -> None:
    _seed()
    # Strictly older smart positive (previous second) does not settle.
    _clear_uncertain_tables()
    _insert_log_row(HASH, "uncertain", 1000)
    _insert_smart_positive(HASH, CODE_KEY, 999, "req-r4-older")
    assert smart.unresolved_conflict(CODE_KEY, HASH) is not None

    # Strictly later smart positive (next second) settles.
    _clear_uncertain_tables()
    _insert_log_row(HASH, "uncertain", 1000)
    _insert_smart_positive(HASH, CODE_KEY, 1001, "req-r4-later")
    assert smart.unresolved_conflict(CODE_KEY, HASH) is None

    # Same download_log table: higher id in the same second is an ordered
    # positive confirmation; lower-id positive before uncertain is not.
    _clear_uncertain_tables()
    _insert_log_row(HASH, "uncertain", 1000)
    _insert_log_row(HASH, "exists", 1000, "positive confirmation")
    assert smart.unresolved_conflict(CODE_KEY, HASH) is None

    _clear_uncertain_tables()
    _insert_log_row(HASH, "exists", 1000, "older positive")
    _insert_log_row(HASH, "uncertain", 1000, "newer uncertain")
    assert smart.unresolved_conflict(CODE_KEY, HASH) is not None

    # A later failed row never proves non-submission; a different hash/code
    # smart conclusion neither clears this conflict nor locks an unrelated one.
    _clear_uncertain_tables()
    _insert_log_row(HASH, "uncertain", 1000)
    _insert_log_row(HASH, "failed", 1001, "later failed")
    _insert_smart_positive("9" * 40, "OTHER999", 1002, "req-r4-other")
    assert smart.unresolved_conflict(CODE_KEY, HASH) is not None
    assert smart.unresolved_conflict("OTHER999", "9" * 40) is None
