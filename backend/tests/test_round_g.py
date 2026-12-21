"""v2026-12-17g 回归：旧授权缺来源/证据版本时必须降级，统计与公开状态一致。"""
from __future__ import annotations

import time

from app import db, deferred


def _insert(h: str, *, status: str = "waiting", policy_state: str = "authorized",
            auth_source_id=None, evidence_rev=None, auth_kind: str = "explicit_wait",
            next_at: int = 1000) -> None:
    now = 1000
    with db.session() as conn:
        conn.execute(
            """INSERT INTO deferred_downloads(
                   infohash, code_key, code, title, size_bytes, source_id, payload_key,
                   seeders, leechers, completed, status, attempts, first_at, last_at,
                   next_at, policy_state, auth_kind, auth_at, auth_hash,
                   auth_policy_version, auth_source_id, evidence_rev)
               VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (h, "TEST0001", "TEST-001", "测试", 5 * 1024**3, 1, h, 1, 0, 0,
             status, 0, now, now, next_at, policy_state, auth_kind, now, h,
             deferred.AUTH_POLICY_VERSION, auth_source_id, evidence_rev),
        )


def test_migrate_demotes_authorized_rows_without_source_or_evidence():
    db.init_db()
    with db.session() as conn:
        conn.execute("DELETE FROM deferred_downloads")
    old_hash = "a" * 40
    kept_hash = "b" * 40
    _insert(old_hash, auth_source_id=None, evidence_rev=None)
    _insert(kept_hash, auth_source_id=1, evidence_rev="rev-1")
    with db.session() as conn:
        db._migrate(conn)
        old = conn.execute(
            "SELECT policy_state, policy_reason FROM deferred_downloads WHERE infohash=?",
            (old_hash,),
        ).fetchone()
        kept = conn.execute(
            "SELECT policy_state FROM deferred_downloads WHERE infohash=?",
            (kept_hash,),
        ).fetchone()
    assert old["policy_state"] == "legacy_review"
    assert "来源或证据版本" in old["policy_reason"]
    assert kept["policy_state"] == "authorized"


def test_stats_and_due_count_only_fully_valid_authorizations(monkeypatch):
    db.init_db()
    with db.session() as conn:
        conn.execute("DELETE FROM deferred_downloads")
    invalid = "c" * 40
    valid = "d" * 40
    legacy = "e" * 40
    _insert(invalid, auth_source_id=None, evidence_rev="rev-x")
    _insert(valid, auth_source_id=1, evidence_rev="rev-y")
    _insert(legacy, policy_state="legacy_review", auth_kind=None,
            auth_source_id=1, evidence_rev="rev-z")
    monkeypatch.setattr(deferred, "_now", lambda *args: 2000)
    monkeypatch.setattr(deferred, "_min_seeders", lambda: 2)
    monkeypatch.setattr(deferred, "_enabled", lambda: True)
    st = deferred.stats()
    assert st["waiting"] == 1
    assert st["review"] == 2
    assert st["authorized_waiting"] == 1 and st["review_required"] == 2
    rows = deferred.due(now=2000)
    assert [r["infohash"] for r in rows] == [valid]
