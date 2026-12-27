"""Synthetic legacy-DB tests for JavBus work release-date backfill.

No network, production DB, credentials, or real business rows.
"""
from __future__ import annotations

import asyncio
import sqlite3
import time
from typing import Any

import httpx
import pytest

from app import config, db, repo, settings_store, time_evidence
from app.main import app

GIB = 1024 ** 3


def _item(h: str, code: str, *, share_ts: int) -> dict[str, Any]:
    return {
        "infohash": h,
        "title": f"{code} synthetic",
        "view_url": f"https://example.invalid/view/{h}",
        "magnet": "magnet:?xt=urn:btih:" + h,
        "size_bytes": 5 * GIB,
        "seeders": 0,
        "leechers": 0,
        "completed": 0,
        "seeders_known": False,
        "code": code,
        "code_key": code.replace("-", ""),
        "tags": "",
        "version_tags": "",
        "published_at": share_ts,
        "torrent_posted_at": 0,
        "source_published_at": share_ts,
        "time_kind": "source_published",
        "time_precision": "day",
        "time_source": "javbus_share_date",
        "time_raw": "2026-12-20",
    }


def _call(method: str, path: str) -> httpx.Response:
    async def run() -> httpx.Response:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://suk.test") as client:
            response = await client.request(method, path)
            assert response.status_code == 200, response.text
            return response

    return asyncio.run(run())


@pytest.fixture
def legacy_db(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "DB_PATH", tmp_path / "legacy.db")
    settings_store.invalidate()
    db.init_db()
    settings_store.set_many({"auth.enabled": False})
    settings_store.invalidate()
    yield
    settings_store.invalidate()


def _source(kind: str = "javbus", name: str = "synthetic") -> int:
    with db.session() as conn:
        return int(conn.execute(
            "INSERT INTO sources(name,url,enabled,kind,params,created_at) VALUES(?,?,?,?,?,?)",
            (f"{kind}-{name}-{time.time_ns()}", f"https://example.invalid/{name}",
             1, kind, "{}", int(time.time())),
        ).lastrowid)


def _work(sid: int, work_key: str, release_at: int, *,
          release_date: str = "2026-01-01", observed_at: int = 100,
          updated_at: int = 100) -> None:
    with db.session() as conn:
        conn.execute(
            """INSERT INTO source_works
               (source_id, work_key, work_id, title, title_source, release_date,
                release_date_raw, release_precision, release_at, metadata_status,
                metadata_revision, metadata_hash, observed_at, updated_at)
               VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (sid, work_key, work_key, f"{work_key} synthetic", "detail",
             release_date, release_date, "day", release_at, "detail",
             1, f"hash-{work_key}", observed_at, updated_at),
        )


def _link(sid: int, work_key: str, infohash: str) -> None:
    with db.session() as conn:
        conn.execute(
            """INSERT INTO source_work_versions
               (source_id, work_key, infohash, first_at, last_at)
               VALUES (?,?,?,?,?)""",
            (sid, work_key, infohash, 100, 100),
        )


def test_legacy_javbus_work_release_backfills_feed_and_year(legacy_db) -> None:
    sid = _source("javbus", "positive")
    h = "a1" * 20
    share_ts = time_evidence.year_start_ts(2026) + 20 * 86400
    rel = time_evidence.year_start_ts(2026)
    repo.upsert_items([_item(h, "SSIS-406", share_ts=share_ts)], source_id=sid)
    _work(sid, "SSIS-406", rel)
    _link(sid, "SSIS-406", h)

    # Old-version state: work metadata exists, but no source release relation.
    with db.session() as conn:
        assert conn.execute(
            "SELECT COUNT(*) FROM site_codes WHERE source_id=?", (sid,)
        ).fetchone()[0] == 0
        before_si = dict(conn.execute(
            "SELECT posted_at, time_kind, time_precision, time_source, time_raw "
            "FROM source_items WHERE source_id=? AND infohash=?", (sid, h)
        ).fetchone())
        before_t = dict(conn.execute(
            "SELECT torrent_posted_at, source_published_at, time_kind, time_precision, "
            "time_source, time_raw, published_at FROM torrents WHERE infohash=?",
            (h,),
        ).fetchone())

    # This is the observed old-DB failure: release_date missing and year filter empty.
    rows, total = repo.list_torrents(limit=10, source_id=sid, all_versions=True)
    assert total == 1 and rows[0].get("site_release_at") is None
    assert repo.list_torrents(
        limit=10, source_id=sid, all_versions=True, min_year=2026
    )[1] == 0
    assert repo.versions("SSIS406", source_id=sid)[0].get("work_release_at") is None

    # Startup reconciliation is local and adds only the source release relation.
    db.init_db()
    with db.session() as conn:
        sc = dict(conn.execute(
            "SELECT code_key, release_at, site_rank, site_rank_at, site_rank_current, first_at "
            "FROM site_codes WHERE source_id=?", (sid,)
        ).fetchone())
        after_si = dict(conn.execute(
            "SELECT posted_at, time_kind, time_precision, time_source, time_raw "
            "FROM source_items WHERE source_id=? AND infohash=?", (sid, h)
        ).fetchone())
        after_t = dict(conn.execute(
            "SELECT torrent_posted_at, source_published_at, time_kind, time_precision, "
            "time_source, time_raw, published_at FROM torrents WHERE infohash=?",
            (h,),
        ).fetchone())
    assert sc["code_key"] == "SSIS406" and sc["release_at"] == rel
    assert sc["site_rank"] is None and sc["site_rank_at"] is None
    assert sc["site_rank_current"] == 0
    assert sc["first_at"] != rel  # not invented from release date
    assert after_si == before_si
    assert after_t == before_t

    rows, total = repo.list_torrents(limit=10, source_id=sid, all_versions=True)
    assert total == 1
    assert rows[0]["site_release_at"] == rel
    assert rows[0]["work_release_at"] == rel
    assert repo.list_torrents(
        limit=10, source_id=sid, all_versions=True, min_year=2026
    )[1] == 1
    assert repo.list_torrents(
        limit=10, source_id=sid, all_versions=True, min_year=2027
    )[1] == 0
    versions = repo.versions("SSIS406", source_id=sid)
    assert versions[0]["site_release_at"] == rel
    assert versions[0]["work_release_at"] == rel

    body = _call("GET", f"/api/feed?source_id={sid}&all_versions=1&limit=10").json()
    row = next(r for r in body["items"] if r["infohash"] == h)
    assert row["release_date"] == rel and row["site_release_at"] == rel
    year = _call(
        "GET", f"/api/feed?source_id={sid}&all_versions=1&min_year=2026&limit=10"
    ).json()
    assert h in {r["infohash"] for r in year["items"]}
    code_year = _call(
        "GET", f"/api/codes/SSIS406?source_id={sid}&min_year=2026"
    ).json()
    assert h in {r["infohash"] for r in code_year["items"]}


def test_release_backfill_is_source_scoped_and_rejects_missing_or_mismatched_links(legacy_db) -> None:
    rel_a = time_evidence.year_start_ts(2026)
    rel_c = time_evidence.year_start_ts(2025)

    # A: explicit same-source work link + identity -> positive.
    sid_a = _source("javbus", "scope-a")
    h_a = "b1" * 20
    repo.upsert_items([_item(h_a, "XRA-001", share_ts=rel_a + 86400)], source_id=sid_a)
    _work(sid_a, "XRA-001", rel_a)
    _link(sid_a, "XRA-001", h_a)

    # B: same normalized code on another source, but no source-work release evidence.
    sid_b = _source("javbus", "scope-b")
    h_b = "b2" * 20
    repo.upsert_items([_item(h_b, "XRA-001", share_ts=rel_a + 86400)], source_id=sid_b)

    # C: work date exists, but no explicit version/source_items link.
    sid_c = _source("javbus", "scope-c")
    h_c = "b3" * 20
    repo.upsert_items([_item(h_c, "XRC-003", share_ts=rel_c + 86400)], source_id=sid_c)
    _work(sid_c, "XRC-003", rel_c)

    # D: link exists, but source_items' own identity disagrees with work key.
    sid_d = _source("javbus", "scope-d")
    h_d = "b4" * 20
    repo.upsert_items([_item(h_d, "OTHR-004", share_ts=rel_c + 86400)], source_id=sid_d)
    _work(sid_d, "XRD-005", rel_c)
    _link(sid_d, "XRD-005", h_d)

    # E: source_work release exists but no source_work_versions row at all.
    sid_e = _source("javbus", "scope-e")
    _work(sid_e, "XRE-006", rel_c)

    # F: non-JavBus source with same code must never borrow A's date.
    sid_f = _source("nyaa", "scope-f")
    h_f = "b6" * 20
    repo.upsert_items([_item(h_f, "XRA-001", share_ts=rel_a + 86400)], source_id=sid_f)

    # Global projection was rewritten to another code; A must still use its own
    # source-local identity and never infer from torrents.code_key/title.
    with db.session() as conn:
        conn.execute(
            "UPDATE torrents SET code_key='OTHR999', title='OTHR-999 global' WHERE infohash=?",
            (h_a,),
        )

    db.init_db()
    with db.session() as conn:
        def rels(sid: int) -> dict[str, int | None]:
            return {
                r["code_key"]: r["release_at"]
                for r in conn.execute(
                    "SELECT code_key, release_at FROM site_codes WHERE source_id=?", (sid,)
                )
            }

        assert rels(sid_a) == {"XRA001": rel_a}
        assert rels(sid_b) == {}
        assert rels(sid_c) == {}
        assert rels(sid_d) == {}
        assert rels(sid_e) == {}
        assert rels(sid_f) == {}

    # B has no own date and must not inherit A's same-code date in year results.
    rows_b, total_b = repo.list_torrents(limit=10, source_id=sid_b, all_versions=True)
    assert total_b == 1 and rows_b[0].get("site_release_at") is None
    assert repo.list_torrents(
        limit=10, source_id=sid_b, all_versions=True, min_year=2026
    )[1] == 0


def test_release_backfill_preserves_existing_and_skips_conflicts_or_mixed_identity(legacy_db) -> None:
    sid = _source("javbus", "conflict")
    rel1, rel2 = time_evidence.year_start_ts(2026), time_evidence.year_start_ts(2025)
    h1, h2, h3, h4, h5, h6, h7 = [("c%d" % i) * 20 for i in range(1, 8)]

    # Same source + same normalized code with two different work dates -> skip.
    repo.upsert_items([_item(h1, "DUP-001", share_ts=rel1), _item(h2, "DUP001", share_ts=rel1)], source_id=sid)
    _work(sid, "DUP-001", rel1)
    _work(sid, "DUP001", rel2)
    _link(sid, "DUP-001", h1)
    _link(sid, "DUP001", h2)

    # Existing positive date is preserved even when work metadata says another date.
    repo.upsert_items([_item(h3, "KEEP-001", share_ts=rel1)], source_id=sid)
    _work(sid, "KEEP-001", rel1)
    _link(sid, "KEEP-001", h3)
    with db.session() as conn:
        conn.execute(
            "INSERT INTO site_codes(code_key, source_id, release_at) VALUES(?,?,?)",
            ("KEEP001", sid, 12345),
        )

    # Existing NULL date is filled while rank/first_at evidence stays untouched.
    repo.upsert_items([_item(h4, "FILL-001", share_ts=rel1)], source_id=sid)
    _work(sid, "FILL-001", rel1)
    _link(sid, "FILL-001", h4)
    with db.session() as conn:
        conn.execute(
            """INSERT INTO site_codes(code_key, source_id, site_rank, site_rank_at,
                                      site_rank_current, first_at, release_at)
               VALUES (?,?,?,?,?,?,NULL)""",
            ("FILL-001", sid, 7, 999, 1, 555),
        )

    # Mixed linked identities for one work -> whole work skipped.
    repo.upsert_items([
        _item(h5, "MIX-001", share_ts=rel1),
        _item(h6, "OTHR-002", share_ts=rel1),
    ], source_id=sid)
    _work(sid, "MIX-001", rel1)
    _link(sid, "MIX-001", h5)
    _link(sid, "MIX-001", h6)

    # Missing source-local identity on linked item -> skip.
    repo.upsert_items([_item(h7, "NONE-001", share_ts=rel1)], source_id=sid)
    with db.session() as conn:
        conn.execute(
            "UPDATE source_items SET source_code_key=NULL, title=NULL, version_title_raw=NULL "
            "WHERE source_id=? AND infohash=?", (sid, h7)
        )
    _work(sid, "NONE-001", rel1)
    _link(sid, "NONE-001", h7)

    db.init_db()
    with db.session() as conn:
        sc = {
            (r["code_key"], int(r["source_id"])): dict(r)
            for r in conn.execute(
                "SELECT code_key, source_id, release_at, site_rank, site_rank_at, "
                "site_rank_current, first_at FROM site_codes WHERE source_id=?", (sid,)
            )
        }
        before = [dict(r) for r in conn.execute(
            "SELECT * FROM site_codes WHERE source_id=? ORDER BY code_key", (sid,)
        )]
    assert ("DUP001", sid) not in sc
    assert sc[("KEEP001", sid)]["release_at"] == 12345
    fill = sc[("FILL-001", sid)]
    assert fill["release_at"] == rel1
    assert fill["site_rank"] == 7 and fill["site_rank_at"] == 999
    assert fill["site_rank_current"] == 1 and fill["first_at"] == 555
    assert ("MIX001", sid) not in sc
    assert ("NONE001", sid) not in sc

    # Second startup is a no-op and does not duplicate or rewrite rows.
    db.init_db()
    with db.session() as conn:
        after = [dict(r) for r in conn.execute(
            "SELECT * FROM site_codes WHERE source_id=? ORDER BY code_key", (sid,)
        )]
    assert after == before


def test_release_backfill_accepts_old_connection_writes_and_reconciles_on_restart(legacy_db) -> None:
    sid = _source("javbus", "old-writer")
    h = "d1" * 20
    rel = time_evidence.year_start_ts(2026)
    share_ts = rel + 86400
    repo.upsert_items([_item(h, "OLD-001", share_ts=share_ts)], source_id=sid)

    # Old connection registers none of the suk_* UDFs and writes old-style rows.
    old = sqlite3.connect(config.DB_PATH)
    old.execute(
        """INSERT INTO source_works
           (source_id, work_key, work_id, title, title_source, release_date,
            release_date_raw, release_precision, release_at, metadata_status,
            metadata_revision, metadata_hash, observed_at, updated_at)
           VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
        (sid, "OLD-001", "OLD-001", "OLD-001 synthetic", "detail",
         "2026-01-01", "2026-01-01", "day", rel, "detail", 1, "old-hash", 100, 100),
    )
    old.execute(
        "INSERT INTO source_work_versions(source_id, work_key, infohash, first_at, last_at) "
        "VALUES (?,?,?,?,?)", (sid, "OLD-001", h, 100, 100),
    )
    # Old writer can still write/update its existing site_codes row.
    old.execute(
        "INSERT INTO site_codes(code_key, source_id, site_rank, site_rank_at, first_at, release_at) "
        "VALUES (?,?,?,?,?,?)", ("OLD-002", sid, 0, 100, 100, 123),
    )
    old.execute(
        "UPDATE site_codes SET release_at=456 WHERE source_id=? AND code_key='OLD-002'", (sid,)
    )
    old.commit()
    assert old.execute(
        "SELECT release_at FROM site_codes WHERE source_id=? AND code_key='OLD-002'", (sid,)
    ).fetchone()[0] == 456
    old.close()

    db.init_db()
    with db.session() as conn:
        assert conn.execute(
            "SELECT release_at FROM site_codes WHERE source_id=? AND code_key='OLD001'", (sid,)
        ).fetchone()["release_at"] == rel
        assert conn.execute(
            "SELECT release_at FROM site_codes WHERE source_id=? AND code_key='OLD-002'", (sid,)
        ).fetchone()["release_at"] == 456
        # No persistent UDF-backed indexes/triggers were introduced.
        bad = conn.execute(
            "SELECT name FROM sqlite_master WHERE type IN ('index','trigger','view') "
            "AND COALESCE(sql,'') LIKE '%suk_%'"
        ).fetchall()
        assert bad == []
