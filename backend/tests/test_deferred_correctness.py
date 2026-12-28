"""Deferred concurrency and probe-to-submit correctness regressions."""
from __future__ import annotations

import asyncio
import json
import sqlite3
import time
import uuid
from typing import Any, Callable, Iterator

import pytest

from app import config, db, deferred, repo, selector, settings_store
from app import smart as smart_mod

GIB = 1024 ** 3
SAVE = "/tmp/opencode/deferred-correctness-save"
CAT = "deferred-correctness"


def _hash() -> str:
    return uuid.uuid4().hex + "00000000"


def _source(kind: str, name: str) -> int:
    with db.session() as conn:
        cur = conn.execute(
            "INSERT INTO sources(name,url,enabled,kind,params,created_at) VALUES(?,?,?,?,?,?)",
            (name, f"https://example.invalid/{kind}/{uuid.uuid4().hex}/rss", 1, kind, "{}",
             int(time.time())),
        )
        return int(cur.lastrowid)


def _item(h: str, code: str, title: str, *, size: int = 4 * GIB,
          category_id: str = "2_2", category_name: str = "Real Life - Videos",
          tags: list[str] | None = None, maker: str = "Maker") -> dict[str, Any]:
    return {
        "infohash": h,
        "title": title,
        "code": code,
        "code_key": code.replace("-", ""),
        "view_url": f"https://example.invalid/view/{h}",
        "magnet": f"magnet:?xt=urn:btih:{h}",
        "category_id": category_id,
        "category_name": category_name,
        "tags": tags or ["Tag"],
        "version_tags": tags or ["Tag"],
        "maker": maker,
        "size_bytes": size,
        "seeders": 5,
        "leechers": 1,
        "completed": 2,
        "published_at": int(time.time()) - 60,
        "torrent_posted_at": int(time.time()) - 60,
        "source_published_at": int(time.time()) - 60,
        "time_kind": "source_published",
        "time_precision": "second",
        "time_source": "synthetic",
        "trusted": True,
    }


class _Env:
    def __init__(self) -> None:
        self.sids: list[int] = []
        self.hashes: list[str] = []
        self.jd = self._add(_source("javdb", f"JD {time.time_ns()}"))
        self.suk = self._add(_source("nyaa", f"SUK {time.time_ns()}"))
        self.h = _hash()
        self.hashes.append(self.h)
        repo.upsert_items([
            _item(self.h, "JAV-101", "JAV-101 JavDB shared title", size=5 * GIB,
                  category_id="censored", category_name="有碼", tags=["JDTag"], maker="JavDB Maker"),
        ], source_id=self.jd)
        repo.upsert_items([
            _item(self.h, "SUK-202", "SUK-202 SUK shared title", size=4 * GIB,
                  tags=["SUKTag"], maker="SUK Maker"),
        ], source_id=self.suk)
        self.rev_j = selector.resolve_candidate(self.h, self.jd)["evidence_rev"]
        self.rev_s = selector.resolve_candidate(self.h, self.suk)["evidence_rev"]

    def _add(self, sid: int) -> int:
        self.sids.append(sid)
        return sid

    def wait(self, sid: int, rev: str | None = None) -> dict[str, Any]:
        rev = rev if rev is not None else (self.rev_j if sid == self.jd else self.rev_s)
        return asyncio.run(deferred.register_wait(repo.get(self.h), sid, rev))

    def row(self, infohash: str | None = None) -> dict[str, Any]:
        with db.session() as conn:
            return dict(conn.execute(
                "SELECT * FROM deferred_downloads WHERE infohash=?",
                (infohash or self.h,),
            ).fetchone())


@pytest.fixture
def env(tmp_path, monkeypatch: pytest.MonkeyPatch) -> Iterator[_Env]:
    monkeypatch.setattr(config, "DB_PATH", tmp_path / "deferred.db")
    db.init_db()
    settings_store.set_many({"qbit.savepath": SAVE, "qbit.category": CAT})
    monkeypatch.setattr(deferred, "_enabled", lambda: True)
    monkeypatch.setattr(deferred, "LOOP_ALIVE", True)
    monkeypatch.setattr(deferred, "_min_seeders", lambda: 2)
    monkeypatch.setattr(deferred, "LAST_SENT", [])
    deferred._PROBE_CACHE.clear()
    e = _Env()
    try:
        yield e
    finally:
        deferred._PROBE_CACHE.clear()


def _concurrent_commit(sql: str, params: tuple[Any, ...]) -> None:
    conn = sqlite3.connect(config.DB_PATH, timeout=5.0)
    try:
        conn.execute(sql, params)
        conn.commit()
    finally:
        conn.close()


class _RaceCase:
    def __init__(self, name: str, mutation: Callable[[_Env, int], None],
                 rev: str | None, expected_code: str) -> None:
        self.name = name
        self.mutation = mutation
        self.rev = rev
        self.expected_code = expected_code


@pytest.mark.parametrize("case", [
    pytest.param(_RaceCase(
        "claim_race",
        lambda e, at: _concurrent_commit(
            "UPDATE deferred_downloads SET claim_at=?, claim_owner=? WHERE infohash=?",
            (at - 5, "other-task", e.h)),
        None, "checking"), id="claim"),
    pytest.param(_RaceCase(
        "failure_claim_race",
        lambda e, at: _concurrent_commit(
            "UPDATE deferred_downloads SET claim_at=?, claim_owner=? WHERE infohash=?",
            (at - 5, "other-task", e.h)),
        "deadbeef", "checking"), id="failure-claim"),
    pytest.param(_RaceCase(
        "scope_race",
        lambda e, at: _concurrent_commit(
            "UPDATE deferred_downloads SET scope='work_code' WHERE infohash=?",
            (e.h,)),
        None, "policy_blocked"), id="scope"),
    pytest.param(_RaceCase(
        "sent_race",
        lambda e, at: _concurrent_commit(
            "UPDATE deferred_downloads SET status='sent', lifecycle_state='sent', sent_at=? WHERE infohash=?",
            (at, e.h)),
        None, "already_sent"), id="sent"),
    pytest.param(_RaceCase(
        "auth_race",
        lambda e, at: _concurrent_commit(
            "UPDATE deferred_downloads SET auth_source_id=?, evidence_rev=?, selected_source_id=?, selected_rev=? WHERE infohash=?",
            (e.jd, "concurrent-rev", e.jd, "concurrent-selected-rev", e.h)),
        None, "checking"), id="auth"),
])
def test_active_wait_conditional_updates_do_not_overwrite_concurrent_state(
    env: _Env, monkeypatch: pytest.MonkeyPatch, case: _RaceCase,
) -> None:
    assert env.wait(env.jd)["ok"] is True
    before = env.row()
    wake_calls: list[bool] = []
    monkeypatch.setattr(deferred, "_wake", lambda: wake_calls.append(True))
    real_resolve = selector.resolve_candidate
    fired = {"done": False}

    def wrapped(infohash: str, source_id: int | None = None,
                evidence_rev: str | None = None, *args: Any, **kwargs: Any) -> dict[str, Any]:
        if source_id == env.suk and not fired["done"]:
            fired["done"] = True
            case.mutation(env, int(time.time()))
        return real_resolve(infohash, source_id, evidence_rev, *args, **kwargs)

    monkeypatch.setattr(deferred.selector, "resolve_candidate", wrapped)
    out = env.wait(env.suk, case.rev) if case.rev is not None else env.wait(env.suk)
    row = env.row()

    assert out["ok"] is False and out["http"] == 409, (case.name, out)
    assert out["code"] == case.expected_code, (case.name, out)
    assert not out.get("started")
    assert wake_calls == [], (case.name, wake_calls)
    # Concurrently persisted fields must survive our zero-row update.
    if case.name in ("claim_race", "failure_claim_race"):
        assert row["claim_at"] > 0 and row["claim_owner"] == "other-task"
        assert row["policy_state"] == "authorized"
        assert row["source_id"] == env.jd and row["code_key"] == "JAV101"
        assert row["auth_source_id"] == env.jd
    elif case.name == "scope_race":
        assert row["scope"] == "work_code"
        assert row["source_id"] == env.jd and row["code_key"] == "JAV101"
    elif case.name == "sent_race":
        assert row["status"] == "sent"
        assert row["source_id"] == env.jd and row["code_key"] == "JAV101"
    else:
        assert row["auth_source_id"] == env.jd
        assert row["evidence_rev"] == "concurrent-rev"
        assert row["selected_source_id"] == env.jd
        assert row["selected_rev"] == "concurrent-selected-rev"
        assert row["source_id"] == env.jd and row["code_key"] == "JAV101"
    assert row["infohash"] == before["infohash"]
    with db.session() as conn:
        assert conn.execute("SELECT COUNT(*) FROM deferred_downloads").fetchone()[0] == 1


class _FakeQbit:
    def __init__(self, on_info: Callable[[int], None] | None = None) -> None:
        self.added: list[str] = []
        self.info_calls = 0
        self.on_info = on_info

    async def info(self) -> list[dict[str, Any]]:
        self.info_calls += 1
        if self.on_info is not None:
            self.on_info(self.info_calls)
        return []

    async def ensure_category(self, *args: Any, **kwargs: Any) -> None:
        return None

    async def add(self, url: str, **kwargs: Any) -> bool:
        self.added.append(url)
        return True

    async def close(self) -> None:
        return None


def _seed_work_row(env: _Env, *, size: int = 4 * GIB) -> tuple[str, str, int, str]:
    h = env.h
    code_key = "JAV101"
    work_key = deferred._work_key(code_key)
    at = 1000
    expires = at + 86400
    rev = env.rev_j
    with db.session() as conn:
        conn.execute(
            """INSERT INTO deferred_downloads(
                   infohash, code_key, code, title, size_bytes, source_id, payload_key,
                   status, attempts, first_at, last_at, next_at, policy_state,
                   auth_kind, auth_at, auth_hash, auth_policy_version, auth_savepath,
                   auth_category, auth_source_id, evidence_rev, lifecycle_state, scope,
                   auth_code_key, auth_rule_version, auth_sources_json,
                   auth_size_min, auth_size_max, auth_min_seeders, auth_expires_at,
                   auth_operator, selected_hash, selected_source_id, selected_rev)
               VALUES(?,?,?,?,?,?,?, 'authorized_waiting',0,?,?,?,'authorized',
                      'explicit_work_code',?,?,?,?,?,?,?,'authorized_waiting','work_code',
                      ?,?,?,?,?,?,?,?,?,?,?)""",
            (work_key, code_key, "JAV-101", "JAV-101 JavDB shared title", size, env.jd,
             f"{code_key}:64", at, at, at,
             at, h, deferred.WORK_RULE_VERSION, SAVE, CAT, env.jd, rev,
             code_key, deferred.WORK_RULE_VERSION, json.dumps([env.jd]),
             selector.MIN_BYTES, selector.MAX_BYTES, 2, expires, "tester",
             h, env.jd, rev),
        )
    return work_key, h, env.jd, rev


def _live_stats(h: str, now: int = 2000) -> dict[str, dict[str, int]]:
    return {h: {"seeders": 5, "leechers": 0, "completed": 0, "checked_at": now}}


def test_background_claim_matches_rechecked_selection_version(env: _Env, monkeypatch) -> None:
    work_key, h, sid, _rev = _seed_work_row(env)
    other_hash = "9" * 40
    sent_rows: list[dict[str, Any]] = []

    async def fake_send(client: Any, row: dict[str, Any], settings: dict[str, Any],
                        *, now: int) -> bool:
        sent_rows.append(dict(row))
        return True

    async def live(rows: list[dict[str, Any]]) -> dict[str, dict[str, int]]:
        return _live_stats(h)

    monkeypatch.setattr(deferred, "_send_one", fake_send)
    monkeypatch.setattr(selector, "live_stats", live)
    real_conflict = smart_mod.unresolved_conflict
    fired = {"done": False}

    def conflict_wrapper(code_key: str, infohash: str) -> Any:
        if not fired["done"]:
            fired["done"] = True
            _concurrent_commit(
                "UPDATE deferred_downloads SET selected_hash=?, selected_source_id=?, selected_rev=? WHERE infohash=?",
                (other_hash, sid, "concurrent-selected-rev", work_key),
            )
        return real_conflict(code_key, infohash)

    monkeypatch.setattr(smart_mod, "unresolved_conflict", conflict_wrapper)
    fake = _FakeQbit()
    out = asyncio.run(deferred.tick(client=fake, now=2000))
    assert out["sent"] == 0
    assert sent_rows == [] and fake.added == []
    with db.session() as conn:
        row = dict(conn.execute(
            "SELECT * FROM deferred_downloads WHERE infohash=?", (work_key,)
        ).fetchone())
    assert row["status"] == "authorized_waiting"
    assert row["claim_at"] == 0 and row["claim_owner"] is None
    assert row["selected_hash"] == other_hash
    assert row["selected_source_id"] == sid
    assert row["selected_rev"] == "concurrent-selected-rev"


def test_background_claim_does_not_overwrite_selection_changed_during_probe(
    env: _Env, monkeypatch,
) -> None:
    work_key, h, sid, _rev = _seed_work_row(env)
    other_hash = "8" * 40
    sent_rows: list[dict[str, Any]] = []

    async def fake_send(client: Any, row: dict[str, Any], settings: dict[str, Any],
                        *, now: int) -> bool:
        sent_rows.append(dict(row))
        return True

    async def probe(hashes: list[str], budget: int = 0) -> dict[str, dict[str, int]]:
        _concurrent_commit(
            "UPDATE deferred_downloads SET selected_hash=?, selected_source_id=?, selected_rev=? WHERE infohash=?",
            (other_hash, sid, "probe-concurrent-rev", work_key),
        )
        return _live_stats(h)

    monkeypatch.setattr(deferred, "_send_one", fake_send)
    monkeypatch.setattr(deferred, "_probe_cached", probe)
    fake = _FakeQbit()
    out = asyncio.run(deferred.tick(client=fake, now=2000))
    assert out["sent"] == 0
    assert sent_rows == [] and fake.added == []
    with db.session() as conn:
        row = dict(conn.execute(
            "SELECT * FROM deferred_downloads WHERE infohash=?", (work_key,)
        ).fetchone())
    assert row["selected_hash"] == other_hash
    assert row["selected_source_id"] == sid
    assert row["selected_rev"] == "probe-concurrent-rev"
    assert row["claim_at"] == 0


def test_work_probe_to_submit_rechecks_size_and_defers_stale_4gib(
    env: _Env, monkeypatch,
) -> None:
    work_key, h, sid, _rev = _seed_work_row(env, size=4 * GIB)
    sent_rows: list[dict[str, Any]] = []

    async def fake_send(client: Any, row: dict[str, Any], settings: dict[str, Any],
                        *, now: int) -> bool:
        sent_rows.append(dict(row))
        return True

    async def probe_after_size_update(hashes: list[str], budget: int = 0) -> dict[str, dict[str, int]]:
        _concurrent_commit(
            "UPDATE source_items SET size_bytes=? WHERE source_id=? AND infohash=?",
            (11 * GIB, sid, h),
        )
        return _live_stats(h)

    monkeypatch.setattr(deferred, "_send_one", fake_send)
    monkeypatch.setattr(deferred, "_probe_cached", probe_after_size_update)
    fake = _FakeQbit()
    out = asyncio.run(deferred.tick(client=fake, now=2000))
    assert out["sent"] == 0
    assert sent_rows == [] and fake.added == []
    with db.session() as conn:
        row = dict(conn.execute(
            "SELECT * FROM deferred_downloads WHERE infohash=?", (work_key,)
        ).fetchone())
    assert row["status"] == "authorized_waiting"
    assert row["attempts"] >= 1
    assert "发送前复检" in (row["error"] or "")
    assert "10 GiB" in (row["error"] or "")


def test_work_probe_to_submit_uses_rechecked_record_and_success_once(
    env: _Env, monkeypatch,
) -> None:
    work_key, h, sid, _rev = _seed_work_row(env, size=4 * GIB)
    sent_rows: list[dict[str, Any]] = []
    sent_marks: list[str] = []

    async def fake_send(client: Any, row: dict[str, Any], settings: dict[str, Any],
                        *, now: int) -> bool:
        sent_rows.append(dict(row))
        return True

    async def probe_after_size_update(hashes: list[str], budget: int = 0) -> dict[str, dict[str, int]]:
        _concurrent_commit(
            "UPDATE source_items SET size_bytes=? WHERE source_id=? AND infohash=?",
            (5 * GIB, sid, h),
        )
        return _live_stats(h)

    real_mark = deferred.mark

    def mark_wrapper(infohash: str, status: str, *args: Any, **kwargs: Any) -> None:
        if status == "sent":
            sent_marks.append(str(infohash))
        real_mark(infohash, status, *args, **kwargs)

    monkeypatch.setattr(deferred, "_send_one", fake_send)
    monkeypatch.setattr(deferred, "_probe_cached", probe_after_size_update)
    monkeypatch.setattr(deferred, "mark", mark_wrapper)
    fake = _FakeQbit()
    out = asyncio.run(deferred.tick(client=fake, now=2000))
    assert out["sent"] == 1
    assert len(sent_rows) == 1 and sent_rows[0]["size_bytes"] == 5 * GIB
    assert sent_marks == [work_key]
    assert deferred.LAST_SENT.count(h) == 1
    with db.session() as conn:
        row = dict(conn.execute(
            "SELECT status FROM deferred_downloads WHERE infohash=?", (work_key,)
        ).fetchone())
    assert row["status"] == "sent"


def test_exact_probe_to_submit_rechecks_size_before_send(env: _Env, monkeypatch) -> None:
    assert env.wait(env.jd)["ok"] is True
    sent_rows: list[dict[str, Any]] = []

    async def fake_send(client: Any, row: dict[str, Any], settings: dict[str, Any],
                        *, now: int) -> bool:
        sent_rows.append(dict(row))
        return True

    async def live(rows: list[dict[str, Any]]) -> dict[str, dict[str, int]]:
        return _live_stats(env.h, now=2000)

    def on_info(call_no: int) -> None:
        if call_no == 2:
            _concurrent_commit(
                "UPDATE source_items SET size_bytes=? WHERE source_id=? AND infohash=?",
                (11 * GIB, env.jd, env.h),
            )

    monkeypatch.setattr(deferred, "_send_one", fake_send)
    monkeypatch.setattr(selector, "live_stats", live)
    with db.session() as conn:
        conn.execute("UPDATE deferred_downloads SET next_at=1000 WHERE infohash=?", (env.h,))
    fake = _FakeQbit(on_info=on_info)
    out = asyncio.run(deferred.tick(client=fake, now=2000))
    assert out["sent"] == 0
    assert sent_rows == [] and fake.added == []
    row = env.row()
    assert row["status"] in deferred.ACTIVE_STATUSES
    assert row["policy_state"] == "blocked"
    assert "不符合当前策略" in (row.get("policy_reason") or "")
