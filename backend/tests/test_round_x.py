"""v2026-12-21c: 翻译闭环、死种生命周期、按番号授权与只读对账。"""
from __future__ import annotations

import asyncio
import json
import time
from typing import Any

import pytest

from app import db, deferred, repo, selector

GIB = 1024**3


def _seed_code(code="ABC123", infohash="f1" * 20, size=6 * GIB, title="ABC-123 标题"):
    db.init_db()
    with db.session() as conn:
        conn.execute("DELETE FROM deferred_downloads")
        conn.execute("DELETE FROM torrents")
        conn.execute("DELETE FROM source_items")
        conn.execute("DELETE FROM source_translations")
        conn.execute("DELETE FROM sources")
        sid = int(conn.execute(
            "INSERT INTO sources(name,url,enabled,kind,params,created_at) VALUES(?,?,?,?,?,?)",
            ("s1", "https://example.test/rss", 1, "rss", '{"title_language":"zh"}', int(time.time())),
        ).lastrowid)
    repo.upsert_items([{
        "infohash": infohash, "title": title, "view_url": "https://example.test/v/1",
        "magnet": "magnet:?xt=urn:btih:" + infohash, "size_bytes": size,
        "seeders": 5, "code_key": code, "published_at": int(time.time()),
    }], source_id=sid)
    return sid


class FakeQ:
    def __init__(self, rows=None, fail=False):
        self.rows = rows or []
        self.fail = fail
        self.added: list[str] = []
    async def info(self):
        if self.fail:
            raise RuntimeError("qB down")
        return self.rows
    async def ensure_category(self, *a, **k):
        return None
    async def add(self, url, **kwargs):
        self.added.append(url)
        return True
    async def close(self):
        return None


def test_work_code_preview_confirm_and_no_duplicate(monkeypatch) -> None:
    sid = _seed_code()
    monkeypatch.setattr(selector, "live_stats", lambda rows: _async({str(r["infohash"]): {"seeders": 7, "leechers": 0, "completed": 0} for r in rows}))
    monkeypatch.setattr(deferred, "_enabled", lambda: True)
    monkeypatch.setattr(deferred, "LOOP_ALIVE", True)
    monkeypatch.setattr(deferred, "_min_seeders", lambda: 2)
    preview = asyncio.run(deferred.preview_work_codes(["ABC-123"]))
    assert preview["ok"] and preview["counts"].get("ready") == 1, preview
    item = preview["items"][0]
    assert item["chosen"]["infohash"] == "f1" * 20
    out = asyncio.run(deferred.confirm_work_codes([{"code": "ABC-123", "preview_token": item["preview_token"]}], operator="tester", now=2000))
    assert out["ok_count"] == 1, out
    with db.session() as conn:
        row = dict(conn.execute("SELECT * FROM deferred_downloads WHERE infohash=?", ("wc:ABC123",)).fetchone())
    assert row["scope"] == "work_code" and row["status"] == "authorized_waiting"
    assert row["auth_kind"] == "explicit_work_code"
    assert row["auth_sources_json"] == f"[{sid}]"
    assert row["selected_hash"] == "f1" * 20
    # second preview must report already_authorized, confirm must refuse
    p2 = asyncio.run(deferred.preview_work_codes(["ABC-123"]))
    assert p2["items"][0]["conclusion"] == "already_authorized"
    c2 = asyncio.run(deferred.confirm_work_codes([{"code": "ABC-123", "preview_token": p2["items"][0]["preview_token"]}], operator="tester", now=2001))
    assert c2["ok_count"] == 0 and c2["items"][0]["code_error"] == "already_authorized"
    assert c2["items"][0]["code"] == "ABC-123" and c2["items"][0]["code_key"] == "ABC123"


def test_work_code_confirm_requires_token_and_no_candidate(monkeypatch) -> None:
    _seed_code()
    monkeypatch.setattr(deferred, "_enabled", lambda: True)
    monkeypatch.setattr(deferred, "LOOP_ALIVE", True)
    out = asyncio.run(deferred.confirm_work_codes([{"code": "ABC-123", "preview_token": "bogus"}], operator="tester", now=2000))
    assert out["ok_count"] == 0 and out["items"][0]["code_error"] == "preview_required"
    assert out["items"][0]["code"] == "ABC-123" and out["items"][0]["code_key"] == "ABC123"


def test_work_code_preview_no_candidate_for_missing_code(monkeypatch) -> None:
    _seed_code()
    monkeypatch.setattr(selector, "live_stats", lambda rows: _async({}))
    p = asyncio.run(deferred.preview_work_codes(["ZZZ-999"]))
    assert p["items"][0]["conclusion"] == "no_candidate"


def test_archive_restore_roundtrip() -> None:
    _seed_code()
    with db.session() as conn:
        conn.execute(
            "INSERT INTO deferred_downloads(infohash, code_key, code, title, size_bytes, status, lifecycle_state, policy_state, first_at, last_at, next_at)"
            " VALUES(?,?,?,?,?, 'review_required','review_required','legacy_review',1,1,1)",
            ("b" * 40, "ABC123", "ABC-123", "x", GIB),
        )
    out = asyncio.run(deferred.archive_rows(["b" * 40], reason="manual_archive", now=3000))
    assert out["ok_count"] == 1
    with db.session() as conn:
        row = dict(conn.execute("SELECT * FROM deferred_downloads WHERE infohash=?", ("b" * 40,)).fetchone())
    assert row["status"] == "archived" and row["archived_at"] == 3000
    out = asyncio.run(deferred.restore_archived(["b" * 40], now=4000))
    assert out["ok_count"] == 1
    with db.session() as conn:
        row = dict(conn.execute("SELECT * FROM deferred_downloads WHERE infohash=?", ("b" * 40,)).fetchone())
    assert row["status"] == "review_required"


def test_reconcile_readonly_marks_confirmed_present_and_never_adds() -> None:
    _seed_code()
    with db.session() as conn:
        conn.execute(
            "INSERT INTO deferred_downloads(infohash, code_key, code, title, size_bytes, status, lifecycle_state, policy_state, first_at, last_at, next_at)"
            " VALUES(?,?,?,?,?, 'review_required','review_required','legacy_review',1,1,1)",
            ("c" * 40, "ABC123", "ABC-123", "x", GIB),
        )
    q = FakeQ(rows=[{"hash": "c" * 40, "name": "x", "state": "uploading", "progress": 1.0}])
    out = asyncio.run(deferred.reconcile_readonly(q, now=5000))
    assert out["ok"] and not q.added
    with db.session() as conn:
        row = dict(conn.execute("SELECT * FROM deferred_downloads WHERE infohash=?", ("c" * 40,)).fetchone())
    assert row["status"] == "confirmed_present"


def test_migration_maps_legacy_waiting_to_review_required() -> None:
    _seed_code()
    with db.session() as conn:
        conn.execute(
            "INSERT INTO deferred_downloads(infohash, code_key, code, title, size_bytes, status, policy_state, first_at, last_at, next_at)"
            " VALUES(?,?,?,?,?, 'waiting','legacy_review',1,1,1)",
            ("d" * 40, "ABC123", "ABC-123", "x", GIB),
        )
    db.init_db()
    with db.session() as conn:
        row = dict(conn.execute("SELECT * FROM deferred_downloads WHERE infohash=?", ("d" * 40,)).fetchone())
    assert row["status"] == "review_required" and row["lifecycle_state"] == "review_required"
    assert row["policy_state"] == "legacy_review"


def test_migration_94_legacy_rows_are_review_not_due() -> None:
    db.init_db()
    with db.session() as conn:
        conn.execute("DELETE FROM deferred_downloads")
        for i in range(94):
            conn.execute(
                "INSERT INTO deferred_downloads(infohash, code_key, code, title, size_bytes, status, policy_state, first_at, last_at, next_at)"
                " VALUES(?,?,?,?,?, 'waiting','legacy_review',1,1,1)",
                (f"{i:040x}", f"LEG{i:03d}", f"LEG-{i:03d}", "legacy", GIB),
            )
    db.init_db()
    db.init_db()  # idempotent rerun
    with db.session() as conn:
        rows = conn.execute("SELECT status, lifecycle_state, policy_state FROM deferred_downloads").fetchall()
    assert len(rows) == 94
    assert all(r["status"] == "review_required" and r["lifecycle_state"] == "review_required" for r in rows)
    assert all(r["policy_state"] == "legacy_review" for r in rows)
    with db.session() as conn:
        due = conn.execute(
            "SELECT COUNT(*) FROM deferred_downloads WHERE status IN ('authorized_waiting','waiting')"
        ).fetchone()[0]
    assert due == 0
    stats = deferred.stats()
    assert stats["total"] == 94
    assert stats["review_required"] == 94
    assert stats["authorized_waiting"] == 0
    assert stats["due"] == 0


def test_translation_not_needed_and_coverage(monkeypatch) -> None:
    sid = _seed_code(title="ABC-123 纯番号")
    from app import translate_worker, translator
    monkeypatch.setattr(translator, "worth_translating", lambda t: False)
    out = asyncio.run(translate_worker.translate_one("f1" * 20, source_id=sid))
    assert out["not_needed_count"] == 1
    stats = repo.source_translation_stats(sid)
    assert stats["not_needed"] == 1
    assert stats["coverage_pct"] == 100.0


def test_migration_title_policy_marks_enabled_sources(monkeypatch) -> None:
    db.init_db()
    with db.session() as conn:
        conn.execute("DELETE FROM settings WHERE key='migration.v21c_title_policy'")
        conn.execute("DELETE FROM sources")
        conn.execute("INSERT INTO sources(name,url,enabled,kind,params) VALUES('old','https://old.test/rss',1,'rss','{}')")
        conn.execute("INSERT INTO sources(name,url,enabled,kind,params) VALUES('keep','https://keep.test/rss',1,'rss',?)",
                     (json.dumps({"title_language": "original", "title_language_explicit": True}),))
    db.init_db()
    with db.session() as conn:
        old = json.loads(conn.execute("SELECT params FROM sources WHERE name='old'").fetchone()["params"])
        keep = json.loads(conn.execute("SELECT params FROM sources WHERE name='keep'").fetchone()["params"])
    assert old["title_language"] == "zh" and old["title_language_explicit"] is True
    assert keep["title_language"] == "original"


async def _async(value):
    return value
