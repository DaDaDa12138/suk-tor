"""Deferred requeue CAS, uncertain protection, exact/work conflict and terminal cancel."""
from __future__ import annotations

import asyncio
import json
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from typing import Any

import httpx
import pytest

from app import db, deferred, repo, selector, settings_store
from app.main import app

GIB = 1024**3


@pytest.fixture(autouse=True)
def _env():
    old = {k: settings_store.get(k) for k in (
        "qbit.savepath", "qbit.category", "qbit.deferred_enabled",
        "qbit.deferred_min_seeders", "qbit.deferred_interval", "qbit.deferred_days",
    )}
    db.init_db()
    with db.session() as conn:
        for table in ("deferred_downloads", "source_items", "torrents", "sources", "download_log", "downloaded_codes"):
            conn.execute(f"DELETE FROM {table}")
    settings_store.set_many({
        "qbit.savepath": "/downloads", "qbit.category": "",
        "qbit.deferred_enabled": True, "qbit.deferred_min_seeders": 1,
        "qbit.deferred_interval": 10, "qbit.deferred_days": 7,
    })
    deferred.LOOP_ALIVE = True
    yield
    with db.session() as conn:
        for table in ("deferred_downloads", "source_items", "torrents", "sources", "download_log", "downloaded_codes"):
            conn.execute(f"DELETE FROM {table}")
    settings_store.set_many(old)
    deferred.LOOP_ALIVE = False


def _seed(code: str = "ABC-123", code_key: str = "ABC123", h: str = "1" * 40,
          source_name: str = "jd", kind: str = "javdb") -> tuple[int, str, str]:
    now = int(time.time())
    with db.session() as conn:
        sid = int(conn.execute(
            "INSERT INTO sources(name,url,enabled,kind,params,created_at) VALUES(?,?,?,?,?,?)",
            (source_name, f"https://{source_name}.test", 1, kind, "{}", now),
        ).lastrowid)
    repo.upsert_items([{
        "infohash": h, "title": f"{code} synthetic", "view_url": f"https://example.test/v/{h}",
        "magnet": "magnet:?xt=urn:btih:" + h, "size_bytes": 8 * GIB,
        "seeders": 0, "leechers": 0, "completed": 0,
        "code": code, "code_key": code_key, "published_at": now,
        "torrent_posted_at": now, "source_published_at": now,
        "time_kind": "source_published", "time_precision": "second", "time_source": "synthetic",
    }], source_id=sid)
    resolved = selector.resolve_candidate(h, sid)
    assert resolved["ok"], resolved
    return sid, h, str(resolved["evidence_rev"])


def _insert(h: str, code_key: str = "ABC123", code: str = "ABC-123", *,
            status: str = "review_required", policy: str = "legacy_review",
            scope: str = "exact_hash", source_id: int | None = None, **extra: Any) -> None:
    now = int(time.time())
    data: dict[str, Any] = {
        "infohash": h, "code_key": code_key, "code": code, "title": f"{code} synthetic",
        "size_bytes": 8 * GIB, "source_id": source_id, "status": status,
        "attempts": 0, "first_at": 1000, "last_at": 1000, "next_at": 1000,
        "lifecycle_state": status, "policy_state": policy, "scope": scope,
        "auth_sources_json": "[]", "task_revision": 1,
    }
    data.update(extra)
    cols = ",".join(data)
    marks = ",".join("?" for _ in data)
    with db.session() as conn:
        conn.execute(f"INSERT INTO deferred_downloads({cols}) VALUES({marks})", list(data.values()))


def _probe(monkeypatch: pytest.MonkeyPatch, seeders: int = 5) -> None:
    async def fake(hashes, budget=deferred.WORK_PROBE_BUDGET):
        return {str(h).lower(): {"seeders": seeders, "leechers": 0, "completed": 1} for h in hashes}
    monkeypatch.setattr(deferred, "_probe_cached", fake)


def test_review_required_and_archived_requeue_actually_transition(monkeypatch) -> None:
    _probe(monkeypatch)
    sid, h, rev = _seed()
    for status, policy in (("review_required", "legacy_review"), ("archived", "archived")):
        _insert(h, status=status, policy=policy, terminal_reason=status, source_id=sid)
        out = asyncio.run(deferred.retry(h, "requeue", sid, rev))
        assert out["ok"] is True and out["http"] == 202 and out["action"] == "requeue", out
        row = deferred._get_row(h)
        assert row is not None
        assert row["status"] == "authorized_waiting"
        assert row["policy_state"] == "authorized"
        assert row["auth_kind"] == "explicit_requeue"
        assert row["auth_source_id"] == sid and row["evidence_rev"] == rev
        assert row["auth_savepath"] == "/downloads"
        assert row["first_at"] > 1000 and row["attempts"] == 0
        assert row["terminal_reason"] is None and row["archived_at"] is None
        fresh = selector.resolve_candidate(h, sid)["row"]
        assert row["code_key"] == fresh["code_key"] and row["code"] == fresh["code"]
        with db.session() as conn:
            conn.execute("DELETE FROM deferred_downloads WHERE infohash=?", (h,))


def test_uncertain_send_cannot_be_requeued_archived_or_reregistered(monkeypatch) -> None:
    _probe(monkeypatch)
    sid, h, rev = _seed()
    _insert(h, status="review_required", policy="uncertain",
            terminal_reason="send_unconfirmed", error="发送结果未确认：synthetic", source_id=sid)
    pub = deferred.public_item(deferred._get_row(h), alive=True, now=int(time.time()))
    assert pub["retry_allowed"] is False and pub["retry_action"] is None
    out = asyncio.run(deferred.retry(h, "requeue", sid, rev))
    assert out["ok"] is False and out["http"] == 409 and out["code"] == "verification_required"
    assert deferred._get_row(h)["status"] == "review_required"

    archived = asyncio.run(deferred.archive_rows([h], now=3000))
    assert archived["ok_count"] == 1
    row = deferred._get_row(h)
    assert row["status"] == "archived" and row["policy_state"] == "uncertain"
    assert row["terminal_reason"] == "send_unconfirmed"
    out = asyncio.run(deferred.retry(h, "requeue", sid, rev))
    assert out["ok"] is False and out["http"] == 409 and out["code"] == "verification_required"

    restored = asyncio.run(deferred.restore_archived([h], now=4000))
    assert restored["ok_count"] == 1
    row = deferred._get_row(h)
    assert row["status"] == "review_required" and row["policy_state"] == "uncertain"
    wait = asyncio.run(deferred.register_wait({"infohash": h}, sid, rev))
    assert wait["ok"] is False and wait["http"] == 409 and wait["code"] == "verification_required"
    assert deferred._get_row(h)["status"] == "review_required"

    cancelled = asyncio.run(deferred.cancel(h))
    assert cancelled["ok"] is False and cancelled["http"] == 409
    assert cancelled["code"] == "verification_required"
    row = deferred._get_row(h)
    assert row["status"] == "review_required" and row["policy_state"] == "uncertain"
    out = asyncio.run(deferred.retry(h, "requeue", sid, rev))
    assert out["ok"] is False and out["http"] == 409 and out["code"] == "verification_required"


def test_requeue_cas_losing_race_never_returns_success(monkeypatch) -> None:
    sid, h, rev = _seed()
    _insert(h, status="review_required", policy="legacy_review", source_id=sid)
    original = deferred._policy_authorize

    def racing(row, **kwargs):
        ok, reason, resolved = original(row, **kwargs)
        if ok:
            with db.session() as conn:
                conn.execute(
                    "UPDATE deferred_downloads SET status='sent', lifecycle_state='sent' WHERE infohash=?",
                    (h,),
                )
        return ok, reason, resolved

    monkeypatch.setattr(deferred, "_policy_authorize", racing)
    out = asyncio.run(deferred.retry(h, "requeue", sid, rev))
    assert out["ok"] is False and out["http"] == 409 and out["code"] == "already_sent"
    assert deferred._get_row(h)["status"] == "sent"


def test_active_live_claim_is_not_stolen(monkeypatch) -> None:
    sid, h, rev = _seed()
    now = int(time.time())
    _insert(h, status="authorized_waiting", policy="authorized", source_id=sid,
            auth_kind="explicit_wait", auth_at=now, auth_hash=h,
            auth_policy_version=deferred.AUTH_POLICY_VERSION,
            auth_savepath="/downloads", auth_category="", auth_source_id=sid,
            evidence_rev=rev, claim_at=now, claim_owner=deferred._INSTANCE_ID,
            auth_sources_json=json.dumps([sid]))
    out = asyncio.run(deferred.retry(h, "retry"))
    assert out["ok"] is False and out["http"] == 409 and out["code"] == "checking"
    row = deferred._get_row(h)
    assert row["claim_at"] == now and row["claim_owner"] == deferred._INSTANCE_ID


def test_exact_wait_blocks_work_preview_and_confirm(monkeypatch) -> None:
    _probe(monkeypatch)
    sid, h, rev = _seed()
    now = int(time.time())
    for status, policy, expected in (
        ("authorized_waiting", "authorized", "already_authorized"),
        ("sent", "authorized", "already_present"),
        ("confirmed_present", "authorized", "already_present"),
        ("review_required", "uncertain", "verification_required"),
    ):
        with db.session() as conn:
            conn.execute("DELETE FROM deferred_downloads")
        _insert(
            h, status=status, policy=policy, source_id=sid,
            terminal_reason="send_unconfirmed" if policy == "uncertain" else None,
            error="发送结果未确认：synthetic" if policy == "uncertain" else None,
            **({
                "auth_kind": "explicit_wait", "auth_at": now, "auth_hash": h,
                "auth_policy_version": deferred.AUTH_POLICY_VERSION,
                "auth_savepath": "/downloads", "auth_category": "",
                "auth_source_id": sid, "evidence_rev": rev,
            } if status == "authorized_waiting" else {}),
        )
        preview = asyncio.run(deferred.preview_work_codes(["ABC-123"]))
        item = preview["items"][0]
        assert item["conclusion"] == expected, (status, item)
        assert item["existing"] and item["existing"]["infohash"] == h
        confirmed = asyncio.run(deferred.confirm_work_codes([
            {"code": "ABC-123", "preview_token": item["preview_token"]}
        ], operator="tester"))
        assert confirmed["ok_count"] == 0, (status, confirmed)
        assert confirmed["items"][0]["code_error"] == expected
        assert deferred._get_work_row("ABC123") is None


def test_work_wait_blocks_exact_registration_and_requeue_in_both_orders(monkeypatch) -> None:
    _probe(monkeypatch)
    sid, h, rev = _seed()
    preview = asyncio.run(deferred.preview_work_codes(["ABC-123"]))
    item = preview["items"][0]
    assert item["conclusion"] == "ready"
    confirmed = asyncio.run(deferred.confirm_work_codes([
        {"code": "ABC-123", "preview_token": item["preview_token"]}
    ], operator="tester"))
    assert confirmed["ok_count"] == 1, confirmed
    wc = deferred._get_work_row("ABC123")
    assert wc is not None and wc["status"] == "authorized_waiting"

    # Work first -> exact registration is refused and creates no exact row.
    wait = asyncio.run(deferred.register_wait({"infohash": h}, sid, rev))
    assert wait["ok"] is False and wait["http"] == 409 and wait["code"] == "already_authorized"
    assert deferred._get_row(h) is None

    # A legacy exact record cannot be requeued while work wait is active.
    _insert(h, status="review_required", policy="legacy_review", source_id=sid)
    out = asyncio.run(deferred.retry(h, "requeue", sid, rev))
    assert out["ok"] is False and out["http"] == 409 and out["code"] == "already_authorized"
    assert deferred._get_row(h)["status"] == "review_required"

    # Preview also reports the work wait as already authorized.
    p2 = asyncio.run(deferred.preview_work_codes(["ABC-123"]))
    assert p2["items"][0]["conclusion"] == "already_authorized"


def test_confirm_final_transaction_rechecks_conflict_created_after_preview(monkeypatch) -> None:
    _probe(monkeypatch)
    sid, h, rev = _seed()
    preview = asyncio.run(deferred.preview_work_codes(["ABC-123"]))
    item = preview["items"][0]
    assert item["conclusion"] == "ready"
    original = deferred.work_candidates

    async def racing_work(*args, **kwargs):
        result = await original(*args, **kwargs)
        now = int(time.time())
        _insert(
            h, status="authorized_waiting", policy="authorized", source_id=sid,
            auth_kind="explicit_wait", auth_at=now, auth_hash=h,
            auth_policy_version=deferred.AUTH_POLICY_VERSION,
            auth_savepath="/downloads", auth_category="",
            auth_source_id=sid, evidence_rev=rev,
        )
        return result

    monkeypatch.setattr(deferred, "work_candidates", racing_work)
    confirmed = asyncio.run(deferred.confirm_work_codes([
        {"code": "ABC-123", "preview_token": item["preview_token"]}
    ], operator="tester"))
    assert confirmed["ok_count"] == 0, confirmed
    assert confirmed["items"][0]["code_error"] == "already_authorized"
    assert deferred._get_work_row("ABC123") is None


def test_unrelated_or_different_source_code_does_not_block_work_wait(monkeypatch) -> None:
    _probe(monkeypatch)
    sid_a, h_a, _rev_a = _seed("ABC-123", "ABC123", "2" * 40, "src-a")
    sid_b, h_b, _rev_b = _seed("XYZ-999", "XYZ999", "3" * 40, "src-b")
    _insert(h_b, code_key="XYZ999", code="XYZ-999", status="authorized_waiting",
            policy="authorized", source_id=sid_b)
    preview = asyncio.run(deferred.preview_work_codes(["ABC-123"]))
    item = preview["items"][0]
    assert item["conclusion"] == "ready", item
    confirmed = asyncio.run(deferred.confirm_work_codes([
        {"code": "ABC-123", "preview_token": item["preview_token"]}
    ], operator="tester"))
    assert confirmed["ok_count"] == 1, confirmed


def test_cancel_keeps_confirmed_present_protected() -> None:
    sid, h, _rev = _seed()
    _insert(h, status="confirmed_present", policy="authorized",
            terminal_reason="qb_present", source_id=sid)
    out = asyncio.run(deferred.cancel(h))
    assert out["ok"] is False and out["http"] == 409 and out["code"] == "already_sent"
    row = deferred._get_row(h)
    assert row["status"] == "confirmed_present"


def _call(method: str, path: str, **kwargs: Any) -> httpx.Response:
    async def run() -> httpx.Response:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://suk.test") as client:
            return await client.request(method, path, **kwargs)
    return asyncio.run(run())


def _exact_auth(h: str, sid: int, rev: str, now: int) -> dict[str, Any]:
    return {
        "auth_kind": "explicit_wait", "auth_at": now, "auth_hash": h,
        "auth_policy_version": deferred.AUTH_POLICY_VERSION,
        "auth_savepath": "/downloads", "auth_category": "",
        "auth_source_id": sid, "evidence_rev": rev,
    }


def test_work_code_cancel_retry_api_uses_canonical_key_and_protects_states(monkeypatch) -> None:
    _probe(monkeypatch)
    sid, h, rev = _seed()
    preview = asyncio.run(deferred.preview_work_codes(["ABC-123"]))
    item = preview["items"][0]
    confirmed = asyncio.run(deferred.confirm_work_codes([
        {"code": "ABC-123", "preview_token": item["preview_token"]}
    ], operator="tester"))
    assert confirmed["ok_count"] == 1
    key = "wc:ABC123"

    # Normal API path with different case / display spelling hits the wc row.
    cancelled = _call("DELETE", "/api/deferred/wc:abc-123")
    assert cancelled.status_code == 200, cancelled.text
    assert cancelled.json()["infohash"] == key
    row = deferred._get_row(key)
    assert row is not None and row["status"] == "cancelled"

    # Re-confirm through the explicit preview/confirm path, then immediate retry.
    preview2 = asyncio.run(deferred.preview_work_codes(["ABC-123"]))
    item2 = preview2["items"][0]
    assert item2["conclusion"] == "ready", item2
    confirmed2 = asyncio.run(deferred.confirm_work_codes([
        {"code": "ABC-123", "preview_token": item2["preview_token"]}
    ], operator="tester"))
    assert confirmed2["ok_count"] == 1
    with db.session() as conn:
        conn.execute("UPDATE deferred_downloads SET next_at=9999999999 WHERE infohash=?", (key,))
    retried = _call("POST", "/api/deferred/wc:abc123/retry", json={"action": "retry"})
    assert retried.status_code == 202, retried.text
    assert retried.json()["action"] == "retry" and retried.json()["infohash"] == key
    row = deferred._get_row(key)
    assert row is not None and row["next_at"] < 9999999999

    # Work-code requeue is not supported: real reason, never 404.
    requeue = _call("POST", "/api/deferred/wc:ABC123/retry", json={"action": "requeue"})
    assert requeue.status_code == 409 and "按番号" in requeue.json()["detail"]

    # Protected terminal states through the same canonical API path.
    with db.session() as conn:
        conn.execute(
            "UPDATE deferred_downloads SET status='confirmed_present', lifecycle_state='confirmed_present' WHERE infohash=?",
            (key,),
        )
    c1 = _call("DELETE", "/api/deferred/wc:ABC123")
    assert c1.status_code == 409 and "已送入" in c1.json()["detail"]
    r1 = _call("POST", "/api/deferred/wc:ABC123/retry", json={"action": "retry"})
    assert r1.status_code == 409 and "已送入" in r1.json()["detail"]

    with db.session() as conn:
        conn.execute(
            "UPDATE deferred_downloads SET status='review_required', lifecycle_state='review_required', "
            "policy_state='uncertain', terminal_reason='send_unconfirmed', error='发送结果未确认：synthetic' "
            "WHERE infohash=?", (key,),
        )
    c2 = _call("DELETE", "/api/deferred/wc:ABC123")
    assert c2.status_code == 409 and "未确认" in c2.json()["detail"]
    r2 = _call("POST", "/api/deferred/wc:ABC123/retry", json={"action": "requeue"})
    assert r2.status_code == 409 and "未确认" in r2.json()["detail"]
    assert deferred._get_row(key)["policy_state"] == "uncertain"


def test_legacy_review_waiting_is_not_authorized_and_does_not_block_work_confirmation(monkeypatch) -> None:
    _probe(monkeypatch)
    sid, h, rev = _seed()
    now = int(time.time())
    _insert(h, status="waiting", policy="legacy_review", source_id=sid)
    pub = deferred.public_item(deferred._get_row(h), alive=True, now=now)
    assert pub["status"] == "review_required"
    assert pub["auth_state"] == "review"
    assert pub["retry_action"] == "requeue"
    assert deferred.due(now=now) == []

    preview = asyncio.run(deferred.preview_work_codes(["ABC-123"]))
    item = preview["items"][0]
    assert item["conclusion"] == "ready", item
    confirmed = asyncio.run(deferred.confirm_work_codes([
        {"code": "ABC-123", "preview_token": item["preview_token"]}
    ], operator="tester"))
    assert confirmed["ok_count"] == 1, confirmed
    legacy = deferred._get_row(h)
    assert legacy is not None and legacy["status"] == "waiting"
    assert legacy["policy_state"] == "legacy_review"

    # Even an old waiting row whose policy claims authorized but lacks valid
    # auth evidence must display review_required and not block new confirmation.
    with db.session() as conn:
        conn.execute("DELETE FROM deferred_downloads")
    _insert(h, status="waiting", policy="authorized", source_id=sid)
    invalid_pub = deferred.public_item(deferred._get_row(h), alive=True, now=now)
    assert invalid_pub["status"] == "review_required"
    assert invalid_pub["auth_state"] == "review"
    assert deferred.due(now=now) == []
    preview_invalid = asyncio.run(deferred.preview_work_codes(["ABC-123"]))
    item_invalid = preview_invalid["items"][0]
    assert item_invalid["conclusion"] == "ready", item_invalid
    confirmed_invalid = asyncio.run(deferred.confirm_work_codes([
        {"code": "ABC-123", "preview_token": item_invalid["preview_token"]}
    ], operator="tester"))
    assert confirmed_invalid["ok_count"] == 1, confirmed_invalid

    # A legacy work_code waiting row is also not an active authorization; a new
    # explicit preview/confirm may replace it, but it never auto-sends as-is.
    with db.session() as conn:
        conn.execute("DELETE FROM deferred_downloads")
    _insert(
        "wc:ABC123", status="waiting", policy="legacy_review", scope="work_code",
        source_id=sid, auth_sources_json="[]",
    )
    legacy_pub = deferred.public_item(deferred._get_row("wc:ABC123"), alive=True, now=now)
    assert legacy_pub["status"] == "review_required" and legacy_pub["auth_state"] == "review"
    preview2 = asyncio.run(deferred.preview_work_codes(["ABC-123"]))
    item2 = preview2["items"][0]
    assert item2["conclusion"] == "ready", item2
    confirmed2 = asyncio.run(deferred.confirm_work_codes([
        {"code": "ABC-123", "preview_token": item2["preview_token"]}
    ], operator="tester"))
    assert confirmed2["ok_count"] == 1, confirmed2
    row = deferred._get_row("wc:ABC123")
    assert row is not None and row["status"] == "authorized_waiting"
    assert row["policy_state"] == "authorized"
    assert row["auth_kind"] == "explicit_work_code"


def test_retry_requeue_and_work_confirm_race_yields_single_authorization(monkeypatch) -> None:
    _probe(monkeypatch)
    sid, h, rev = _seed()
    preview = asyncio.run(deferred.preview_work_codes(["ABC-123"]))
    item = preview["items"][0]
    assert item["conclusion"] == "ready"
    _insert(h, status="review_required", policy="legacy_review", source_id=sid)

    original_work_conflict = deferred._find_work_wait_conflict_conn
    original_exact_conflict = deferred._find_exact_wait_conflict_conn

    def slow_work(*args: Any, **kwargs: Any):
        result = original_work_conflict(*args, **kwargs)
        time.sleep(0.05)  # widen the old read-then-write window
        return result

    def slow_exact(*args: Any, **kwargs: Any):
        result = original_exact_conflict(*args, **kwargs)
        time.sleep(0.05)
        return result

    monkeypatch.setattr(deferred, "_find_work_wait_conflict_conn", slow_work)
    monkeypatch.setattr(deferred, "_find_exact_wait_conflict_conn", slow_exact)
    barrier = threading.Barrier(2)

    def run_retry() -> dict[str, Any]:
        barrier.wait(timeout=5)
        return asyncio.run(deferred.retry(h, "requeue", sid, rev))

    def run_confirm() -> dict[str, Any]:
        barrier.wait(timeout=5)
        return asyncio.run(deferred.confirm_work_codes([
            {"code": "ABC-123", "preview_token": item["preview_token"]}
        ], operator="tester"))

    with ThreadPoolExecutor(max_workers=2) as pool:
        f1 = pool.submit(run_retry)
        f2 = pool.submit(run_confirm)
        out_retry, out_confirm = f1.result(timeout=15), f2.result(timeout=15)
    successes = int(bool(out_retry.get("ok"))) + int(bool(out_confirm.get("ok")))
    assert successes == 1, (out_retry, out_confirm)
    with db.session() as conn:
        rows = [dict(r) for r in conn.execute(
            "SELECT infohash, status, scope, policy_state FROM deferred_downloads "
            "WHERE status IN ('authorized_waiting','waiting')"
        ).fetchall()]
    assert len(rows) == 1, rows


def test_active_register_wait_and_work_confirm_race_keeps_one_authorization(monkeypatch) -> None:
    _probe(monkeypatch)
    sid, h, rev = _seed()
    preview = asyncio.run(deferred.preview_work_codes(["ABC-123"]))
    item = preview["items"][0]
    assert item["conclusion"] == "ready"
    now = int(time.time())
    # Existing active exact authorization for the same hash, with stale work key.
    _insert(
        h, code_key="OLD999", code="OLD-999", status="authorized_waiting",
        policy="authorized", source_id=sid, **_exact_auth(h, sid, rev, now),
    )
    barrier = threading.Barrier(2)

    def run_register() -> dict[str, Any]:
        barrier.wait(timeout=5)
        return asyncio.run(deferred.register_wait({"infohash": h}, sid, rev))

    def run_confirm() -> dict[str, Any]:
        barrier.wait(timeout=5)
        return asyncio.run(deferred.confirm_work_codes([
            {"code": "ABC-123", "preview_token": item["preview_token"]}
        ], operator="tester"))

    with ThreadPoolExecutor(max_workers=2) as pool:
        f1 = pool.submit(run_register)
        f2 = pool.submit(run_confirm)
        out_register, out_confirm = f1.result(timeout=15), f2.result(timeout=15)
    assert out_register.get("ok") is True, out_register
    assert out_confirm.get("ok") is False, out_confirm
    assert out_confirm["items"][0]["code_error"] in ("already_authorized", "already_present")
    assert deferred._get_work_row("ABC123") is None
    with db.session() as conn:
        rows = [dict(r) for r in conn.execute(
            "SELECT infohash, code_key, status FROM deferred_downloads "
            "WHERE status IN ('authorized_waiting','waiting')"
        ).fetchall()]
    assert len(rows) == 1 and rows[0]["infohash"] == h
    assert rows[0]["code_key"] == "ABC123"
