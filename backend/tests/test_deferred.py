"""死种候补：到期复检、活跃后自动补发、无活种退避。"""

from __future__ import annotations

import time
from typing import Any

from app import db, deferred, repo, selector

GIB = 1024**3
HASH = "c1" * 20


def _seed() -> dict[str, Any]:
    db.init_db()
    with db.session() as conn:
        conn.execute("DELETE FROM deferred_downloads")
        conn.execute("DELETE FROM torrents")
        sid = int(conn.execute(
            "INSERT INTO sources(name,url,enabled,kind,params,created_at) VALUES(?,?,?,?,?,?)",
            ("jd-deferred", "https://javdb.com", 1, "javdb", "{}", int(time.time())),
        ).lastrowid)
    repo.upsert_items([{
        "infohash": HASH, "title": "+++ SIRO-8888 test", "view_url": "https://javdb.com/v/x",
        "magnet": "magnet:?xt=urn:btih:" + HASH, "size_bytes": 8 * GIB,
        "seeders": 0, "code_key": "SIRO-8888", "published_at": int(time.time()),
    }], source_id=sid)
    row = repo.get(HASH)
    assert row is not None
    return row


def _enqueue(row: dict[str, Any], **kwargs: Any) -> Any:
    """Authorize explicitly with the resolved source evidence, as the UI now does."""
    res = selector.resolve_candidate(row["infohash"], row.get("source_id"))
    assert res["ok"], res
    kwargs.setdefault("auth_kind", "explicit_wait")
    kwargs["auth_source_id"] = res["source_id"]
    kwargs["evidence_rev"] = res["evidence_rev"]
    return deferred.enqueue(res["row"], **kwargs)


class FakeQbit:
    def __init__(self) -> None:
        self.added: list[str] = []
        self.stopped: list[list[str]] = []

    async def info(self) -> list[dict[str, Any]]:
        return []

    async def ensure_category(self, *args: Any, **kwargs: Any) -> None:
        return None

    async def add(self, url: str, **kwargs: Any) -> bool:
        self.added.append(url)
        return True

    async def close(self) -> None:
        return None


def test_enqueue_and_due_respect_next_at() -> None:
    row = _seed()
    _enqueue(row, now=1000)

    assert deferred.due(now=1000) == []
    assert deferred.due(now=2000)[0]["infohash"] == HASH

    deferred.reschedule(HASH, seeders=0, leechers=0, completed=0, now=2000)
    later = deferred.due(now=4000)[0]
    assert later["attempts"] == 1
    assert later["next_at"] > 2000


def test_tick_sends_when_live_seeders_reach_threshold(monkeypatch) -> None:
    row = _seed()
    _enqueue(row, now=1000)
    fake = FakeQbit()

    async def live(rows):
        return {HASH: {"seeders": 5, "leechers": 2, "completed": 10}}

    monkeypatch.setattr(selector, "live_stats", live)
    monkeypatch.setattr(deferred, "_enabled", lambda: True)
    monkeypatch.setattr(deferred, "_min_seeders", lambda: 2)

    result = deferred.tick  # type: ignore[attr-defined]
    import asyncio
    out = asyncio.run(result(client=fake, now=2000))  # type: ignore[misc]

    assert out["sent"] == 1
    assert fake.added and fake.added[0].startswith("magnet:?xt=urn:btih:")
    assert "tr=" in fake.added[0]
    with db.session() as conn:
        assert conn.execute(
            "SELECT status FROM deferred_downloads WHERE infohash=?", (HASH,)
        ).fetchone()["status"] == "sent"


def test_tick_reschedules_when_no_live_seeders(monkeypatch) -> None:
    row = _seed()
    _enqueue(row, now=1000)
    fake = FakeQbit()

    async def live(rows):
        return {HASH: {"seeders": 1, "leechers": 0, "completed": 0}}

    monkeypatch.setattr(selector, "live_stats", live)
    monkeypatch.setattr(deferred, "_enabled", lambda: True)
    monkeypatch.setattr(deferred, "_min_seeders", lambda: 2)

    import asyncio
    out = asyncio.run(deferred.tick(client=fake, now=2000))  # type: ignore[attr-defined]

    assert out["sent"] == 0
    assert not fake.added
    with db.session() as conn:
        saved = conn.execute(
            "SELECT status, attempts, error FROM deferred_downloads WHERE infohash=?", (HASH,)
        ).fetchone()
    assert saved["status"] == "authorized_waiting"
    assert saved["attempts"] == 1
    assert "低于阈值" in (saved["error"] or "")
