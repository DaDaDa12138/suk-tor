"""F3: outer wait_for timeout during JavDB detail must record stop_stage=detail.

All HTTP is local synthetic doubles; no real network / upstream access.
"""
import asyncio
import hashlib
import json
from urllib.parse import urlsplit

import httpx
import pytest

from app import (
    collect_reasons,
    config,
    covers,
    db,
    feed,
    javdb_auth,
    rules,
    settings_store,
    sites,
    sites_javdb,
    sources,
    translate_worker,
)

LIST_ONE = (
    '<div class="movie-list">'
    '<a class="box" href="/v/AAA111"><div class="video-title"><strong>ABC-123</strong> One</div>'
    '<div class="meta">2026-12-20</div></a>'
    '</div>'
)
LIST_TWO = (
    '<div class="movie-list">'
    '<a class="box" href="/v/AAA111"><div class="video-title"><strong>ABC-123</strong> One</div>'
    '<div class="meta">2026-12-20</div></a>'
    '<a class="box" href="/v/BBB222"><div class="video-title"><strong>DEF-456</strong> Two</div>'
    '<div class="meta">2026-12-20</div></a>'
    '</div>'
)
HASH1 = "a" * 40
HASH2 = "b" * 40
VALID_DETAIL = (
    '<html><body><h2 class="title">ABC-123 Example</h2>'
    '<div class="panel-block"><strong>番號:</strong><span class="value">ABC-123</span></div>'
    '<div class="panel-block"><strong>類別:</strong><a href="/tags?c1">Drama</a></div>'
    '<div class="panel-block"><strong>片商:</strong><a href="/makers/x">Maker</a></div>'
    '<div class="magnet-name"><div class="item" data-size="6000" data-time="2026-12-20">'
    f'<a href="magnet:?xt=urn:btih:{HASH1}">Example</a></div></div>'
    '</body></html>'
)
VALID_DETAIL_2 = VALID_DETAIL.replace("ABC-123", "DEF-456").replace(HASH1, HASH2)


@pytest.fixture
def javdb_source(tmp_path, monkeypatch):
    async def no_background(*args, **kwargs):
        return None

    monkeypatch.setattr(config, "DB_PATH", tmp_path / "f3-stage.sqlite")
    settings_store.invalidate()
    db.init_db()
    settings_store.set_many({"auth.enabled": False})
    with db.session() as conn:
        conn.execute("DELETE FROM sources")
    source = sources.save_source({
        "kind": "javdb",
        "name": "F3 Synthetic",
        "params": {"scope": "censored", "pages": 1, "max_details": 1},
    })
    monkeypatch.setattr(javdb_auth, "stored_cookie", lambda: "")
    monkeypatch.setattr(sites_javdb, "_pick", lambda url: (None, None))
    monkeypatch.setattr(sites_javdb, "_DETAIL_CACHE", {})
    monkeypatch.setattr(sites_javdb, "_DETAIL_LOCKS", {})
    monkeypatch.setattr(sites, "backfill_meta", no_background)
    monkeypatch.setattr(covers, "enqueue_many", lambda *args, **kwargs: None)
    monkeypatch.setattr(translate_worker, "enqueue_source_hashes", lambda *args, **kwargs: None)
    monkeypatch.setattr(rules, "apply_new", no_background)
    try:
        yield source
    finally:
        settings_store.invalidate()


def _record_wait_for(monkeypatch, *, force_timeout=None):
    orig = asyncio.wait_for
    seen = []

    def wrapped(aw, timeout=None):
        seen.append(timeout)
        return orig(aw, timeout=force_timeout if force_timeout is not None else timeout)

    monkeypatch.setattr(asyncio, "wait_for", wrapped)
    return orig, seen


def _db_rounds(sid):
    with db.session() as conn:
        return [
            dict(r) for r in conn.execute(
                "SELECT id, ok, stats FROM source_rounds WHERE source_id=? ORDER BY id", (sid,)
            ).fetchall()
        ]


def _db_state(sid):
    with db.session() as conn:
        states = [
            dict(r) for r in conn.execute(
                "SELECT detail_key, last_result, fail_count, last_attempt_at, "
                "next_recheck_at, cooldown_until FROM detail_state "
                "WHERE source_id=? ORDER BY detail_key", (sid,)
            ).fetchall()
        ]
        pending = [
            r["detail_key"] for r in conn.execute(
                "SELECT detail_key FROM detail_pending WHERE source_id=? ORDER BY detail_key",
                (sid,),
            ).fetchall()
        ]
        items = conn.execute(
            "SELECT COUNT(*) FROM source_items WHERE source_id=?", (sid,)
        ).fetchone()[0]
    return states, pending, items


def test_detail_outer_timeout_records_detail_stage_and_attempt_recovers(
    monkeypatch, javdb_source,
):
    source = javdb_source
    requests = []

    async def fake_get(url, **kwargs):
        path = urlsplit(url).path
        requests.append(path)
        if path == "/v/AAA111":
            await asyncio.sleep(0.3)
            return VALID_DETAIL.encode(), "text/html", url
        return LIST_ONE.encode(), "text/html", url

    monkeypatch.setattr(sites.net, "get", fake_get)
    orig_wait, budgets = _record_wait_for(monkeypatch, force_timeout=0.05)
    result = asyncio.run(feed.refresh_source(source))
    assert budgets == [900]  # production budget preserved; only wait duration forced in test
    assert result["ok"] is False
    assert result["stats"]["stop_reason"] == "timeout"
    assert result["stats"]["stop_stage"] == "detail"
    assert result["stats"]["http_requests"] == 2
    assert result["stats"]["detail_requests"] == 1
    assert result["stats"]["details_attempted"] == 1
    assert collect_reasons.get_gate("javdb") is None

    rounds = _db_rounds(source["id"])
    assert len(rounds) == 1 and rounds[0]["ok"] == 0
    first_stats = json.loads(rounds[0]["stats"])
    assert first_stats["stop_stage"] == "detail"
    assert first_stats["stop_reason"] == "timeout"
    states, pending, items = _db_state(source["id"])
    assert items == 0 and pending == ["AAA111"]
    assert len(states) == 1
    attempt = states[0]
    assert attempt["last_result"] == "attempt"
    assert attempt["fail_count"] == 0
    assert attempt["cooldown_until"] == 0 and attempt["next_recheck_at"] == 0

    # Retained attempt is actionable on the next round and recovers without new semantics.
    monkeypatch.setattr(asyncio, "wait_for", orig_wait)
    calls2 = []

    async def valid_get(url, **kwargs):
        path = urlsplit(url).path
        calls2.append(path)
        if path == "/v/AAA111":
            return VALID_DETAIL.encode(), "text/html", url
        return LIST_ONE.encode(), "text/html", url

    monkeypatch.setattr(sites.net, "get", valid_get)
    second = asyncio.run(feed.refresh_source(source))
    assert second["ok"] is True and second["new"] == 1
    assert second["stats"]["plan_pending"] == 1
    assert second["stats"]["detail_requests"] == 1
    assert calls2.count("/v/AAA111") == 1
    rounds = _db_rounds(source["id"])
    assert len(rounds) == 2
    assert json.loads(rounds[0]["stats"])["stop_stage"] == "detail"  # old round not rewritten
    assert rounds[1]["ok"] == 1
    states, pending, items = _db_state(source["id"])
    assert items == 1 and pending == []
    assert states[0]["last_result"] == "stored" and states[0]["fail_count"] == 0


def test_list_page2_outer_timeout_remains_list_stage(monkeypatch, javdb_source):
    source = {**javdb_source, "params": {**javdb_source["params"], "pages": 2}}
    requests = []

    async def fake_get(url, **kwargs):
        path = urlsplit(url).path
        requests.append(url)
        if "page=2" in url:
            await asyncio.sleep(0.3)
        return LIST_ONE.encode(), "text/html", url

    monkeypatch.setattr(sites.net, "get", fake_get)
    _record_wait_for(monkeypatch, force_timeout=0.05)
    result = asyncio.run(feed.refresh_source(source))
    assert result["ok"] is False
    assert result["stats"]["stop_reason"] == "timeout"
    assert result["stats"]["stop_stage"] == "list"
    assert result["stats"]["lists_scanned"] == 1
    assert result["stats"]["details_planned"] == 0
    assert result["stats"]["detail_requests"] == 0
    assert not any("/v/" in u for u in requests)
    rounds = _db_rounds(source["id"])
    assert json.loads(rounds[-1]["stats"])["stop_stage"] == "list"
    states, pending, items = _db_state(source["id"])
    assert states == [] and pending == [] and items == 0


def test_detail_prepare_lock_timeout_is_detail_stage(monkeypatch, javdb_source):
    source = javdb_source
    requests = []

    async def fake_get(url, **kwargs):
        requests.append(url)
        if "/v/" in url:
            await asyncio.sleep(0.3)
        return LIST_ONE.encode(), "text/html", url

    monkeypatch.setattr(sites.net, "get", fake_get)
    auth_ctx = hashlib.sha1(b"").hexdigest()[:12]
    lock_key = f"AAA111|censored|{auth_ctx}"
    _record_wait_for(monkeypatch, force_timeout=0.05)

    async def run():
        lock = asyncio.Lock()
        await lock.acquire()
        sites_javdb._DETAIL_LOCKS[lock_key] = lock
        try:
            return await feed.refresh_source(source)
        finally:
            lock.release()

    result = asyncio.run(run())
    assert result["ok"] is False
    assert result["stats"]["stop_reason"] == "timeout"
    assert result["stats"]["stop_stage"] == "detail"
    assert result["stats"]["details_planned"] == 1
    assert result["stats"]["details_attempted"] == 1
    assert result["stats"]["detail_requests"] == 0
    assert result["stats"]["http_requests"] == 1
    assert not any("/v/" in u for u in requests)
    states, pending, items = _db_state(source["id"])
    assert items == 0 and pending == ["AAA111"]
    assert states[0]["last_result"] == "attempt"
    assert states[0]["fail_count"] == 0 and states[0]["cooldown_until"] == 0


def test_detail_after_success_timeout_keeps_stage_detail_and_existing_persist_failed(
    monkeypatch, javdb_source,
):
    source = {**javdb_source, "params": {**javdb_source["params"], "max_details": 2}}

    async def fake_get(url, **kwargs):
        path = urlsplit(url).path
        if path == "/v/AAA111":
            return VALID_DETAIL.encode(), "text/html", url
        if path == "/v/BBB222":
            await asyncio.sleep(0.3)
            return VALID_DETAIL_2.encode(), "text/html", url
        return LIST_TWO.encode(), "text/html", url

    monkeypatch.setattr(sites.net, "get", fake_get)
    _record_wait_for(monkeypatch, force_timeout=0.05)
    result = asyncio.run(feed.refresh_source(source))
    assert result["ok"] is False
    assert result["stats"]["stop_stage"] == "detail"
    assert result["stats"]["details_success"] == 1
    assert result["stats"]["details_attempted"] == 2
    assert result["stats"]["detail_requests"] == 2
    assert result["stats"]["http_requests"] == 3
    assert collect_reasons.get_gate("javdb") is None
    states, pending, items = _db_state(source["id"])
    assert items == 0 and pending == ["AAA111", "BBB222"]
    by_key = {s["detail_key"]: s for s in states}
    # Existing commit-failure behavior for a processed-but-uncommitted success is unchanged.
    assert by_key["AAA111"]["last_result"] == "persist_failed"
    assert by_key["AAA111"]["fail_count"] == 1
    assert by_key["AAA111"]["cooldown_until"] == by_key["AAA111"]["last_attempt_at"] + 300
    # The timed-out second detail keeps its attempt row; no inferred failure/cooldown.
    assert by_key["BBB222"]["last_result"] == "attempt"
    assert by_key["BBB222"]["fail_count"] == 0
    assert by_key["BBB222"]["cooldown_until"] == 0


def test_inner_single_and_partial_detail_network_timeouts_unchanged(monkeypatch, javdb_source):
    source = javdb_source
    timeout_exc = httpx.ReadTimeout("synthetic per-detail timeout")

    async def one_timeout(url, **kwargs):
        path = urlsplit(url).path
        if path == "/v/AAA111":
            raise timeout_exc
        return LIST_ONE.encode(), "text/html", url

    monkeypatch.setattr(sites.net, "get", one_timeout)
    result = asyncio.run(feed.refresh_source(source))
    assert result["ok"] is False
    assert result["stats"]["stop_reason"] == "timeout"
    assert result["stats"]["stop_stage"] == "detail"
    assert result["stats"]["details_failed"] == 1
    assert collect_reasons.get_gate("javdb") is None
    states, pending, items = _db_state(source["id"])
    assert items == 0 and pending == ["AAA111"]
    assert states[0]["last_result"] == "timeout"
    assert states[0]["fail_count"] == 1
    assert states[0]["cooldown_until"] == states[0]["last_attempt_at"] + 300

    # Partial: first detail success, second per-detail network timeout.
    with db.session() as conn:
        conn.execute("DELETE FROM source_rounds WHERE source_id=?", (source["id"],))
        conn.execute("DELETE FROM detail_state WHERE source_id=?", (source["id"],))
        conn.execute("DELETE FROM detail_pending WHERE source_id=?", (source["id"],))
        conn.execute("DELETE FROM source_items WHERE source_id=?", (source["id"],))
    source2 = {**source, "params": {**source["params"], "max_details": 2}}

    async def partial_timeout(url, **kwargs):
        path = urlsplit(url).path
        if path == "/v/AAA111":
            return VALID_DETAIL.encode(), "text/html", url
        if path == "/v/BBB222":
            raise timeout_exc
        return LIST_TWO.encode(), "text/html", url

    monkeypatch.setattr(sites.net, "get", partial_timeout)
    result2 = asyncio.run(feed.refresh_source(source2))
    assert result2["outcome"] == "partial"
    states, pending, items = _db_state(source["id"])
    assert items == 1 and pending == ["BBB222"]
    by_key = {s["detail_key"]: s for s in states}
    assert by_key["AAA111"]["last_result"] == "stored"
    assert by_key["BBB222"]["last_result"] == "timeout"
    assert by_key["BBB222"]["fail_count"] == 1
    assert by_key["BBB222"]["cooldown_until"] == by_key["BBB222"]["last_attempt_at"] + 300


def test_user_cancel_during_detail_propagates_and_next_round_recovers(monkeypatch, javdb_source):
    source = javdb_source
    started = asyncio.Event()
    requests = []

    async def hanging_detail(url, **kwargs):
        requests.append(url)
        if "/v/" in url:
            started.set()
            await asyncio.Event().wait()
        return LIST_ONE.encode(), "text/html", url

    monkeypatch.setattr(sites.net, "get", hanging_detail)
    orig_wait, budgets = _record_wait_for(monkeypatch)

    async def run_cancel():
        task = asyncio.create_task(feed.refresh_source(source))
        await orig_wait(started.wait(), timeout=2.0)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    asyncio.run(run_cancel())
    assert budgets == [900]
    assert _db_rounds(source["id"]) == []
    states, pending, items = _db_state(source["id"])
    assert items == 0 and pending == ["AAA111"]
    assert states[0]["last_result"] == "attempt"
    assert states[0]["fail_count"] == 0 and states[0]["cooldown_until"] == 0
    assert collect_reasons.get_gate("javdb") is None

    # Next round can recover the retained attempt; cancellation semantics unchanged.
    monkeypatch.setattr(asyncio, "wait_for", orig_wait)
    calls2 = []

    async def valid_get(url, **kwargs):
        path = urlsplit(url).path
        calls2.append(path)
        if path == "/v/AAA111":
            return VALID_DETAIL.encode(), "text/html", url
        return LIST_ONE.encode(), "text/html", url

    monkeypatch.setattr(sites.net, "get", valid_get)
    second = asyncio.run(feed.refresh_source(source))
    assert second["ok"] is True and second["new"] == 1
    assert calls2.count("/v/AAA111") == 1
    states, pending, items = _db_state(source["id"])
    assert items == 1 and pending == []
    assert states[0]["last_result"] == "stored"
