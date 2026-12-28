"""候补工作台：分页/搜索/重试状态机/并发锁/脱敏。"""

from __future__ import annotations

import asyncio
import time
from typing import Any

import httpx
import pytest

from app import db, deferred, selector
from app.api import downloads as downloads_api
from app.main import app


def _reset() -> None:
    db.init_db()
    with db.session() as conn:
        conn.execute("DELETE FROM deferred_downloads")
        row = conn.execute("SELECT id FROM sources ORDER BY id LIMIT 1").fetchone()
        if not row:
            conn.execute(
                "INSERT INTO sources(name,url,enabled,kind,params,created_at) VALUES(?,?,?,?,?,?)",
                ("test-source", "https://example.invalid", 1, "javdb", "{}", int(time.time())),
            )
        _reset.source_id = int(conn.execute(
            "SELECT id FROM sources ORDER BY id LIMIT 1"
        ).fetchone()["id"])


def _seed_torrent(h: str, *, size_bytes: int = 8 * 1024**3) -> None:
    """A fresh torrents row + source relation: deferred sends now revalidate both."""
    sid = int(_reset.source_id)
    now = int(time.time())
    with db.session() as conn:
        conn.execute(
            """INSERT INTO torrents(infohash, title, view_url, code, code_key, size_bytes,
                   published_at, first_seen, last_seen, source_id, trusted, time_kind)
               VALUES(?,?,?,?,?,?,?,?,?,?,?,?)
               ON CONFLICT(infohash) DO UPDATE SET
                   size_bytes=excluded.size_bytes, source_id=excluded.source_id,
                   code=excluded.code, code_key=excluded.code_key, title=excluded.title""",
            (h, f"候补 {h[:8]}", "https://example.invalid/view", f"TEST-{h[:6]}",
             f"TEST-{h[:6]}", size_bytes, now, now, now, sid, 1, "first_seen"),
        )
        conn.execute(
            """INSERT INTO source_items(source_id, infohash, first_at, title,
                   source_code_key, source_code_state, size_bytes, magnet,
                   time_kind, time_precision)
               VALUES(?,?,?,?,?,'source',?,?,?,?)
               ON CONFLICT(source_id, infohash) DO UPDATE SET
                   title=excluded.title, source_code_key=excluded.source_code_key,
                   source_code_state='source', size_bytes=excluded.size_bytes""",
            (sid, h, now, f"候补 {h[:8]} 1080p", f"TEST-{h[:6]}",
             size_bytes, "magnet:?xt=urn:btih:" + h, "first_seen", "unknown"),
        )


def _enq(row: dict[str, Any], **kwargs: Any) -> Any:
    """Authorize explicitly when a real source relation exists; else legacy review."""
    h = row["infohash"]
    res = selector.resolve_candidate(h, row.get("source_id"))
    if res["ok"]:
        kwargs.setdefault("auth_kind", "explicit_wait")
        kwargs["auth_source_id"] = res["source_id"]
        kwargs["evidence_rev"] = res["evidence_rev"]
        return deferred.enqueue(res["row"], **kwargs)
    kwargs.setdefault("auth_kind", "explicit_wait")
    kwargs["auth_source_id"] = row.get("source_id")
    kwargs["evidence_rev"] = "test-rev"
    return deferred.enqueue(row, **kwargs)


def _row(h: str, *, title: str | None = None) -> dict[str, Any]:
    return {
        "infohash": h,
        "code_key": f"TEST-{h[:6]}",
        "code": f"TEST-{h[:6]}",
        "title": title or f"候补 {h[:8]}",
        "size_bytes": 8 * 1024**3,
        "source_id": getattr(_reset, "source_id", None),
        "source_kind": "javdb",
        "seeders": 0,
        "leechers": 0,
        "completed": 0,
    }


def _call(method: str, path: str, **kwargs: Any) -> httpx.Response:
    async def run() -> httpx.Response:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://suk.test") as client:
            return await client.request(method, path, **kwargs)

    return asyncio.run(run())


def _enable(monkeypatch) -> None:
    monkeypatch.setattr(deferred, "_enabled", lambda: True)
    monkeypatch.setattr(deferred, "LOOP_ALIVE", True)


def test_list_page_paginates_without_duplicates_or_omissions() -> None:
    _reset()
    for i in range(130):
        _enq(_row(f"{i:040x}", title=f"分页条目 {i:03d}"), now=1000)

    seen: list[str] = []
    offset = 0
    while True:
        page = deferred.list_page(status="waiting", limit=50, offset=offset, sort="next_at")
        seen.extend(row["infohash"] for row in page["items"])
        if not page["has_more"]:
            break
        offset += 50
    assert len(seen) == 130
    assert len(set(seen)) == 130
    assert seen == sorted(seen)

    page = deferred.list_page(status="waiting", limit=20, offset=0, q="条目 12", sort="seeders")
    assert page["total"] == 10
    assert all("条目 12" in row["title"] for row in page["items"])


def test_list_page_escapes_like_and_validates_arguments() -> None:
    _reset()
    _enq(_row("a" * 40, title="100% 完成"), now=1000)
    _enq(_row("b" * 40, title="普通标题"), now=1000)
    page = deferred.list_page(q="%", limit=10)
    assert page["total"] == 1
    assert page["items"][0]["infohash"] == "a" * 40

    for kwargs in (
        {"status": "bogus"},
        {"sort": "evil; DROP TABLE"},
        {"limit": 0},
        {"limit": 201},
        {"offset": -1},
        {"q": "x" * 121},
    ):
        with pytest.raises(ValueError):
            deferred.list_page(**kwargs)


def test_deferred_api_returns_pagination_and_validates(monkeypatch) -> None:
    _reset()
    _enable(monkeypatch)
    for i in range(5):
        _enq(_row(f"{i:040x}", title=f"接口条目 {i}"), now=1000)

    response = _call("GET", "/api/deferred?status=waiting&limit=2&offset=0&sort=first_at")
    assert response.status_code == 200
    body = response.json()
    assert body["ok"] is True
    assert body["total"] == 5
    assert len(body["items"]) == 2
    assert body["has_more"] is True
    assert body["stats"]["waiting"] == 5
    assert body["items"][0]["status_label"] == "已授权等待"
    assert "retry_allowed" in body["items"][0]

    for query in ("status=nope", "sort=nope", "limit=0", "offset=-1"):
        assert _call("GET", f"/api/deferred?{query}").status_code == 400


def test_retry_state_machine_and_sent_is_never_revived(monkeypatch) -> None:
    _reset()
    _enable(monkeypatch)
    h = "c" * 40
    _enq(_row(h), now=1000)
    with db.session() as conn:
        before = dict(conn.execute(
            "SELECT attempts, first_at, next_at FROM deferred_downloads WHERE infohash=?", (h,)
        ).fetchone())

    response = _call("POST", f"/api/deferred/{h}/retry", json={})
    assert response.status_code == 202
    assert response.json()["action"] == "retry"
    with db.session() as conn:
        after = dict(conn.execute(
            "SELECT attempts, first_at, next_at, priority FROM deferred_downloads WHERE infohash=?", (h,)
        ).fetchone())
    assert after["attempts"] == before["attempts"]
    assert after["first_at"] == before["first_at"]
    assert after["next_at"] == int(time.time())
    assert after["priority"] == 1

    deferred.mark(h, "sent", error="手动发送成功", now=5000)
    assert _call("POST", f"/api/deferred/{h}/retry", json={}).status_code == 409
    assert _call("DELETE", f"/api/deferred/{h}").status_code == 409
    _enq(_row(h, title="不应复活"), now=6000)
    with db.session() as conn:
        saved = dict(conn.execute(
            "SELECT status, title FROM deferred_downloads WHERE infohash=?", (h,)
        ).fetchone())
    assert saved["status"] == "sent"
    assert saved["title"] != "不应复活"


def test_terminal_requeue_and_disabled_worker_errors(monkeypatch) -> None:
    _reset()
    _enable(monkeypatch)
    h = "d" * 40
    _seed_torrent(h)
    _enq(_row(h), now=1000)
    deferred.mark(h, "cancelled", error="已手动取消", now=2000)

    assert _call("POST", f"/api/deferred/{h}/retry", json={}).status_code == 409
    response = _call("POST", f"/api/deferred/{h}/retry", json={"action": "requeue"})
    assert response.status_code == 202
    assert response.json()["action"] == "requeue"
    with db.session() as conn:
        saved = dict(conn.execute(
            "SELECT status, attempts, first_at, error FROM deferred_downloads WHERE infohash=?", (h,)
        ).fetchone())
    assert saved["status"] == "authorized_waiting"
    assert saved["attempts"] == 0
    assert saved["first_at"] > 1000
    assert saved["error"] is None

    monkeypatch.setattr(deferred, "_enabled", lambda: False)
    assert _call("POST", f"/api/deferred/{h}/retry", json={}).status_code == 409
    monkeypatch.setattr(deferred, "_enabled", lambda: True)
    monkeypatch.setattr(deferred, "LOOP_ALIVE", False)
    assert _call("POST", f"/api/deferred/{h}/retry", json={}).status_code == 503
    assert _call("POST", "/api/deferred/" + "e" * 40 + "/retry", json={}).status_code == 503


def test_retry_blocks_while_claimed_but_allows_stale_claim(monkeypatch) -> None:
    _reset()
    _enable(monkeypatch)
    h = "f" * 40
    _enq(_row(h), now=1000)
    with db.session() as conn:
        conn.execute(
            "UPDATE deferred_downloads SET claim_at=?, claim_owner=? WHERE infohash=?",
            (int(time.time()), deferred._INSTANCE_ID, h),
        )
    assert _call("POST", f"/api/deferred/{h}/retry", json={}).status_code == 409

    with db.session() as conn:
        conn.execute(
            "UPDATE deferred_downloads SET claim_at=?, claim_owner='dead-worker' WHERE infohash=?",
            (int(time.time()) - deferred.STALE_CLAIM_SEC - 10, h),
        )
    assert _call("POST", f"/api/deferred/{h}/retry", json={}).status_code == 202


class SlowQbit:
    def __init__(self) -> None:
        self.started = asyncio.Event()
        self.release = asyncio.Event()
        self.added: list[str] = []

    async def info(self) -> list[dict[str, Any]]:
        return []

    async def ensure_category(self, *args: Any, **kwargs: Any) -> None:
        return None

    async def add(self, url: str, **kwargs: Any) -> bool:
        self.started.set()
        await self.release.wait()
        self.added.append(url)
        return True

    async def close(self) -> None:
        return None


def test_cancel_waits_for_inflight_send_and_reports_conflict(monkeypatch) -> None:
    _reset()
    h = "1" * 40
    _seed_torrent(h)
    _enq(_row(h), now=1000)
    monkeypatch.setattr(deferred, "_enabled", lambda: True)
    monkeypatch.setattr(deferred, "_min_seeders", lambda: 1)

    async def live(rows):
        return {h: {"seeders": 5, "leechers": 0, "completed": 0}}

    monkeypatch.setattr(selector, "live_stats", live)

    async def scenario():
        fake = SlowQbit()
        tick_task = asyncio.create_task(deferred.tick(client=fake, now=2000))
        await asyncio.wait_for(fake.started.wait(), 2)
        cancel_task = asyncio.create_task(deferred.cancel(h))
        await asyncio.sleep(0.05)
        assert not cancel_task.done()
        fake.release.set()
        out = await tick_task
        result = await cancel_task
        return out, result, fake

    out, result, fake = asyncio.run(scenario())
    assert out["sent"] == 1
    assert fake.added
    assert result["ok"] is False and result["http"] == 409 and result["code"] == "already_sent"
    with db.session() as conn:
        assert conn.execute(
            "SELECT status FROM deferred_downloads WHERE infohash=?", (h,)
        ).fetchone()["status"] == "sent"


def test_cancel_before_send_blocks_later_automatic_send(monkeypatch) -> None:
    _reset()
    h = "2" * 40
    _enq(_row(h), now=1000)
    monkeypatch.setattr(deferred, "_enabled", lambda: True)
    monkeypatch.setattr(deferred, "_min_seeders", lambda: 1)

    async def live(rows):
        return {h: {"seeders": 5, "leechers": 0, "completed": 0}}

    monkeypatch.setattr(selector, "live_stats", live)
    fake = SlowQbit()
    fake.release.set()
    result = asyncio.run(deferred.cancel(h))
    assert result["ok"] is True
    out = asyncio.run(deferred.tick(client=fake, now=2000))
    assert out["sent"] == 0
    assert fake.added == []
    with db.session() as conn:
        assert conn.execute(
            "SELECT status FROM deferred_downloads WHERE infohash=?", (h,)
        ).fetchone()["status"] == "cancelled"


class FlakyQbit(SlowQbit):
    def __init__(self, *, delivered: bool) -> None:
        super().__init__()
        self.delivered = delivered
        self.attempted = False

    async def info(self) -> list[dict[str, Any]]:
        if self.delivered and self.attempted:
            return [{"hash": "3" * 40}]
        return []

    async def add(self, url: str, **kwargs: Any) -> bool:
        self.attempted = True
        raise TimeoutError(
            "http://user:pass@tracker.example/announce?token=abc Cookie: session=secret Authorization: Bearer xyz"
        )


def test_send_timeout_checks_qbit_before_marking_sent(monkeypatch) -> None:
    _reset()
    h = "3" * 40
    with db.session() as conn:
        conn.execute("DELETE FROM download_log WHERE infohash=?", (h,))
    _seed_torrent(h)
    _enq(_row(h), now=1000)
    monkeypatch.setattr(deferred, "_enabled", lambda: True)
    monkeypatch.setattr(deferred, "_min_seeders", lambda: 1)

    async def live(rows):
        return {h: {"seeders": 5, "leechers": 0, "completed": 0}}

    monkeypatch.setattr(selector, "live_stats", live)
    fake = FlakyQbit(delivered=True)
    out = asyncio.run(deferred.tick(client=fake, now=2000))
    assert out["sent"] == 1
    with db.session() as conn:
        saved = conn.execute(
            "SELECT status, error FROM deferred_downloads WHERE infohash=?", (h,)
        ).fetchone()
        log = conn.execute(
            "SELECT status FROM download_log WHERE infohash=? ORDER BY rowid DESC LIMIT 1", (h,)
        ).fetchone()
    assert saved["status"] == "sent"
    assert "已存在" in (saved["error"] or "")
    assert log["status"] == "exists"


def test_send_timeout_uncertain_reschedules_with_sanitized_error(monkeypatch) -> None:
    _reset()
    h = "4" * 40
    _seed_torrent(h)
    _enq(_row(h), now=1000)
    monkeypatch.setattr(deferred, "_enabled", lambda: True)
    monkeypatch.setattr(deferred, "_min_seeders", lambda: 1)

    async def live(rows):
        return {h: {"seeders": 5, "leechers": 0, "completed": 0}}

    monkeypatch.setattr(selector, "live_stats", live)
    out = asyncio.run(deferred.tick(client=FlakyQbit(delivered=False), now=2000))
    assert out["sent"] == 0
    with db.session() as conn:
        saved = dict(conn.execute(
            "SELECT status, attempts, error FROM deferred_downloads WHERE infohash=?", (h,)
        ).fetchone())
    assert saved["status"] == "review_required"
    assert saved["attempts"] == 0
    error = saved["error"] or ""
    assert error.startswith("发送结果未确认")
    for secret in ("user:pass", "token=abc", "session=secret", "Bearer xyz", "tracker.example"):
        assert secret not in error

    page = _call("GET", "/api/deferred?status=review_required&limit=10")
    assert page.status_code == 200
    item = next(row for row in page.json()["items"] if row["infohash"] == h)
    assert "user:pass" not in (item["error"] or "")
    assert item["last_advice"]


def test_legacy_qbit_control_routes_are_gone(monkeypatch) -> None:
    calls: list[str] = []

    class BulkQbit:
        async def stop(self, hashes: list[str]) -> None:
            calls.append("stop")

        async def start(self, hashes: list[str]) -> None:
            calls.append("start")

    monkeypatch.setattr(downloads_api, "shared_client", lambda: BulkQbit())
    for path, payload in (
        ("/api/downloads/bulk", {"action": "stop", "hashes": ["5" * 40]}),
        ("/api/downloads/bulk", {"action": "start", "hashes": ["5" * 40]}),
        ("/api/downloads/limit", {"limit": 10}),
        ("/api/downloads/filter-all", {}),
    ):
        response = _call("POST", path, json=payload)
        assert response.status_code == 410
        assert response.json()["code"] == "qbit_control_removed"
    assert calls == []