"""Source isolation regressions: per-source metadata, legacy keys, scope, detail contract."""
from __future__ import annotations

import asyncio
import json
import sqlite3
import time
import uuid
from typing import Any, Iterator

import httpx
import pytest

from app import db, deferred, repo, repo_list, selector, sources
from app.api import downloads as downloads_api
from app.main import app

GIB = 1024 ** 3


def _call(method: str, path: str, **kwargs: Any) -> httpx.Response:
    async def run() -> httpx.Response:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://suk.test") as client:
            return await client.request(method, path, **kwargs)
    return asyncio.run(run())


def _hash() -> str:
    return uuid.uuid4().hex + "00000000"


def _source(kind: str, *, params: dict[str, Any] | None = None) -> int:
    suffix = uuid.uuid4().hex
    if kind == "javdb":
        url = "javdb://default"
    else:
        url = f"https://example.invalid/{kind}/{suffix}/rss"
    row = sources.save_source({
        "name": f"Source isolation {kind} {suffix}",
        "kind": kind,
        "url": url,
        "params": params or ({"scope": "censored"} if kind == "javdb" else {}),
        "enabled": True,
    })
    return int(row["id"])


def _item(h: str, code: str, title: str, *, size: int = 4 * GIB, seeders: int = 5,
          category_id: str | None = "2_2", category_name: str | None = "Real Life - Videos",
          tags: Any = "|SUKTag|", maker: str | None = "SUK Maker",
          code_key: str | None = None) -> dict[str, Any]:
    return {
        "infohash": h,
        "title": title,
        "code": code,
        "code_key": code_key if code_key is not None else code.replace("-", ""),
        "view_url": f"https://example.invalid/view/{h}",
        "magnet": f"magnet:?xt=urn:btih:{h}",
        "category_id": category_id,
        "category_name": category_name,
        "tags": tags,
        "version_tags": tags if isinstance(tags, list) else [],
        "maker": maker,
        "size_bytes": size,
        "seeders": seeders,
        "leechers": 0,
        "completed": 0,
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
        self.source_ids: list[int] = []
        self.hashes: list[str] = []

    def source(self, kind: str, **kwargs: Any) -> int:
        sid = _source(kind, **kwargs)
        self.source_ids.append(sid)
        return sid

    def upsert(self, items: list[dict[str, Any]], source_id: int) -> None:
        self.hashes.extend(str(i["infohash"]) for i in items)
        repo.upsert_items(items, source_id=source_id)


@pytest.fixture
def env() -> Iterator[_Env]:
    e = _Env()
    yield e
    with db.session() as conn:
        for sid in e.source_ids:
            conn.execute("DELETE FROM source_items WHERE source_id=?", (sid,))
            conn.execute("DELETE FROM site_codes WHERE source_id=?", (sid,))
        for h in dict.fromkeys(e.hashes):
            conn.execute("DELETE FROM torrents WHERE infohash=?", (h,))
        for sid in e.source_ids:
            conn.execute("DELETE FROM sources WHERE id=?", (sid,))


def test_dual_source_metadata_filters_facets_and_detail_are_source_scoped(env: _Env) -> None:
    jd = env.source("javdb")
    suk = env.source("nyaa")
    h_dual = _hash()
    h_dual_rev = _hash()
    h_jd_only = _hash()
    h_suk_only = _hash()
    h_null = _hash()

    # SUK first, JavDB later: JavDB must not inherit SUK metadata.
    env.upsert([_item(h_dual, "DUAL-001", "DUAL-001 SUK title",
                      tags=["SUKTag"], maker="SUK Maker", size=4 * GIB)], suk)
    env.upsert([_item(h_dual, "DUAL-001", "DUAL-001 JavDB title",
                      category_id="censored", category_name="有碼",
                      tags=["JDTag"], maker="JavDB Maker", size=5 * GIB)], jd)
    # JavDB first, SUK later: JavDB must keep its own metadata after SUK overwrites global tags/maker.
    env.upsert([_item(h_dual_rev, "DUAL-002", "DUAL-002 JavDB title",
                      category_id="censored", category_name="有碼",
                      tags=["JDTag"], maker="JavDB Maker", size=5 * GIB)], jd)
    env.upsert([_item(h_dual_rev, "DUAL-002", "DUAL-002 SUK title",
                      tags=["SUKTag"], maker="SUK Maker", size=4 * GIB)], suk)
    env.upsert([_item(h_jd_only, "JAV-001", "JAV-001 JavDB only",
                      category_id="censored", category_name="有碼",
                      tags=["高清", "中字"], maker="JavDB Maker", size=4 * GIB)], jd)
    env.upsert([_item(h_suk_only, "SUK-001", "SUK-001 SUK only",
                      tags=["素人"], maker="SUK Maker", size=4 * GIB)], suk)
    # JavDB relation with NULL/empty metadata must not borrow SUK/global metadata.
    env.upsert([_item(h_null, "NULL-001", "NULL-001 JavDB unknown metadata",
                      category_id=None, category_name=None, tags=[], maker=None, size=4 * GIB)], jd)

    jd_body = _call("GET", "/api/feed", params={
        "source_id": jd, "preferred": "", "include_downloaded": 1, "limit": 50,
    }).json()
    assert jd_body["total"] == 4
    jd_rows = {r["infohash"]: r for r in jd_body["items"]}
    assert set(jd_rows) == {h_dual, h_dual_rev, h_jd_only, h_null}
    assert jd_rows[h_dual]["title"] == "DUAL-001 JavDB title"
    assert jd_rows[h_dual]["tags"] == ["JDTag"]
    assert jd_rows[h_dual]["maker"] == "JavDB Maker"
    assert jd_rows[h_dual]["category_id"] == "censored"
    assert jd_rows[h_dual]["category_name"] == "有碼"
    assert jd_rows[h_dual]["source_scope"] == "censored"
    assert jd_rows[h_dual]["size_bytes"] == 5 * GIB
    assert jd_rows[h_dual_rev]["tags"] == ["JDTag"]
    assert jd_rows[h_dual_rev]["maker"] == "JavDB Maker"
    assert jd_rows[h_null]["tags"] == []
    assert jd_rows[h_null]["maker"] is None
    assert jd_rows[h_null]["category_id"] is None
    assert jd_rows[h_null]["category_name"] is None
    assert jd_rows[h_null]["source_scope"] is None

    suk_body = _call("GET", "/api/feed", params={
        "source_id": suk, "preferred": "", "include_downloaded": 1, "limit": 50,
    }).json()
    assert suk_body["total"] == 3
    suk_rows = {r["infohash"]: r for r in suk_body["items"]}
    assert set(suk_rows) == {h_dual, h_dual_rev, h_suk_only}
    assert suk_rows[h_dual]["title"] == "DUAL-001 SUK title"
    assert suk_rows[h_dual]["tags"] == ["SUKTag"]
    assert suk_rows[h_dual]["maker"] == "SUK Maker"
    assert suk_rows[h_dual]["category_id"] == "2_2"
    assert suk_rows[h_dual]["source_scope"] is None
    assert suk_rows[h_dual_rev]["tags"] == ["SUKTag"]
    assert suk_rows[h_dual_rev]["maker"] == "SUK Maker"

    # Source-scoped tag/maker/category/scope filters never match another source's fields.
    assert _call("GET", "/api/feed", params={"source_id": jd, "tag": "SUKTag", "preferred": ""}).json()["total"] == 0
    assert _call("GET", "/api/feed", params={"source_id": jd, "tag": "JDTag", "preferred": ""}).json()["total"] == 2
    assert _call("GET", "/api/feed", params={"source_id": jd, "maker": "SUK Maker", "preferred": ""}).json()["total"] == 0
    assert _call("GET", "/api/feed", params={"source_id": jd, "maker": "JavDB Maker", "preferred": ""}).json()["total"] == 3
    assert _call("GET", "/api/feed", params={"source_id": jd, "category": "2_2", "preferred": ""}).json()["total"] == 0
    assert _call("GET", "/api/feed", params={"source_id": jd, "category": "censored", "preferred": ""}).json()["total"] == 3
    assert _call("GET", "/api/feed", params={"source_id": jd, "scope": "censored", "preferred": ""}).json()["total"] == 3
    assert _call("GET", "/api/feed", params={"source_id": suk, "scope": "censored", "preferred": ""}).json()["total"] == 0

    jd_facets = _call("GET", "/api/javdb/facets", params={"source_id": jd}).json()
    assert {c["key"] for c in jd_facets["categories"]} == {"censored"}
    assert {t["tag"] for t in jd_facets["tags"]} == {"JDTag", "高清", "中字"}
    assert {m["maker"] for m in jd_facets["makers"]} == {"JavDB Maker"}
    suk_facets = _call("GET", "/api/javdb/facets", params={"source_id": suk}).json()
    assert {c["key"] for c in suk_facets["categories"]} == {"2_2"}
    assert {t["tag"] for t in suk_facets["tags"]} == {"SUKTag", "素人"}
    assert {m["maker"] for m in suk_facets["makers"]} == {"SUK Maker"}

    jd_detail = _call("GET", f"/api/torrents/{h_dual}", params={"source_id": jd}).json()
    assert jd_detail["title"] == "DUAL-001 JavDB title"
    assert jd_detail["tags"] == ["JDTag"]
    assert jd_detail["maker"] == "JavDB Maker"
    assert jd_detail["category_id"] == "censored"
    assert jd_detail["source_scope"] == "censored"
    suk_detail = _call("GET", f"/api/torrents/{h_dual}", params={"source_id": suk}).json()
    assert suk_detail["title"] == "DUAL-001 SUK title"
    assert suk_detail["tags"] == ["SUKTag"]
    assert suk_detail["maker"] == "SUK Maker"
    assert suk_detail["category_id"] == "2_2"

    jd_code = _call("GET", "/api/codes/DUAL001", params={"source_id": jd}).json()
    jd_code_row = next(r for r in jd_code["items"] if r["infohash"] == h_dual)
    assert jd_code_row["title"] == "DUAL-001 JavDB title"
    assert jd_code_row["tags"] == ["JDTag"]
    assert jd_code_row["maker"] == "JavDB Maker"
    assert jd_code_row["category_id"] == "censored"
    suk_code = _call("GET", "/api/codes/DUAL001", params={"source_id": suk}).json()
    suk_code_row = next(r for r in suk_code["items"] if r["infohash"] == h_dual)
    assert suk_code_row["title"] == "DUAL-001 SUK title"
    assert suk_code_row["tags"] == ["SUKTag"]
    assert suk_code_row["maker"] == "SUK Maker"


def test_legacy_javdb_relation_missing_title_does_not_borrow_global_or_suk(env: _Env) -> None:
    jd = env.source("javdb")
    suk = env.source("nyaa")
    h = _hash()
    env.upsert([_item(h, "SUK-777", "SUK-777 SUK owner title",
                      tags=["SUKTag"], maker="SUK Maker", size=4 * GIB)], suk)
    with db.session() as conn:
        conn.execute(
            """INSERT INTO source_items(source_id, infohash, source_code_key, first_at)
               VALUES(?,?,?,?)""",
            (jd, h, "SUK-777", int(time.time())),
        )
        db._migrate_source_items_legacy_global_code_v1(conn)
        stored = conn.execute(
            "SELECT source_code_key FROM source_items WHERE source_id=? AND infohash=?",
            (jd, h),
        ).fetchone()
        # The historical global-copied value is never deleted; it is only marked untrusted.
        assert stored["source_code_key"] == "SUK-777"

    body = _call("GET", "/api/feed", params={
        "source_id": jd, "preferred": "", "include_downloaded": 1, "limit": 50,
    }).json()
    assert body["total"] == 1
    row = body["items"][0]
    assert row["infohash"] == h
    assert row["source_id"] == jd and row["source_kind"] == "javdb"
    assert row["title"] == "" and row["title_original"] == ""
    assert row["code"] is None and row["code_key"] is None
    assert row["group_key"] == f"h:{h}"
    assert row["variants"] == 1
    assert row["source_code_key"] == "SUK-777"  # retained for display only
    assert row["tags"] == [] and row["maker"] is None
    assert row["category_id"] is None and row["category_name"] is None and row["source_scope"] is None
    assert row["size_bytes"] == 0

    # Legacy row remains visible in all/excluded but is not preferred (no fake identity/size).
    assert _call("GET", "/api/feed", params={"source_id": jd, "preferred": "preferred"}).json()["total"] == 0
    assert _call("GET", "/api/feed", params={"source_id": jd, "preferred": "excluded"}).json()["total"] == 1
    assert _call("GET", "/api/codes/SUK777", params={"source_id": jd}).status_code == 404
    detail = _call("GET", f"/api/torrents/{h}", params={"source_id": jd}).json()
    assert detail["title"] == "" and detail["title_original"] == ""
    assert detail["code_key"] is None and detail["source_code_key"] == "SUK-777"
    assert detail["tags"] == [] and detail["maker"] is None
    assert detail["category_id"] is None and detail["source_scope"] is None

    # SUK owner view is unchanged.
    suk_body = _call("GET", "/api/feed", params={
        "source_id": suk, "preferred": "", "include_downloaded": 1, "limit": 50,
    }).json()
    suk_row = next(r for r in suk_body["items"] if r["infohash"] == h)
    assert suk_row["title"] == "SUK-777 SUK owner title"
    assert suk_row["tags"] == ["SUKTag"]
    assert suk_row["maker"] == "SUK Maker"
    assert suk_row["category_id"] == "2_2"


def test_real_non_owner_legacy_key_is_preserved_but_fail_closed_until_own_evidence(env: _Env) -> None:
    jd = env.source("javdb")
    suk = env.source("nyaa")
    h = _hash()
    env.upsert([_item(h, "SUK-111", "SUK-111 SUK owner title",
                      tags=["SUKTag"], maker="SUK Maker", size=4 * GIB)], suk)
    with db.session() as conn:
        conn.execute(
            """INSERT INTO source_items(source_id, infohash, source_code_key, first_at)
               VALUES(?,?,?,?)""",
            (jd, h, "JAV-111", int(time.time())),
        )
        db._migrate_source_items_legacy_global_code_v1(conn)
        stored = conn.execute(
            "SELECT source_code_key, source_code_state FROM source_items WHERE source_id=? AND infohash=?",
            (jd, h),
        ).fetchone()
        assert stored["source_code_key"] == "JAV-111"
        assert stored["source_code_state"] == "unverified"
        # Restart / repeated migration is idempotent and never deletes the value.
        db._migrate_source_items_legacy_global_code_v1(conn)
        assert conn.execute(
            "SELECT source_code_key FROM source_items WHERE source_id=? AND infohash=?",
            (jd, h),
        ).fetchone()["source_code_key"] == "JAV-111"

    body = _call("GET", "/api/feed", params={
        "source_id": jd, "preferred": "", "include_downloaded": 1, "limit": 50,
    }).json()
    row = body["items"][0]
    assert row["title"] == "" and row["title_original"] == ""
    assert row["code"] is None and row["code_key"] is None
    assert row["group_key"] == f"h:{h}" and row["variants"] == 1
    assert row["source_code_key"] == "JAV-111"
    # Search, code filter, codes API, versions, exact pools and send preflight all fail closed.
    assert _call("GET", "/api/feed", params={"source_id": jd, "q": "JAV111", "preferred": ""}).json()["total"] == 0
    assert _call("GET", "/api/feed", params={"source_id": jd, "code": "JAV111", "preferred": ""}).json()["total"] == 0
    assert _call("GET", "/api/codes/JAV111", params={"source_id": jd}).status_code == 404
    assert repo.versions("JAV111", source_id=jd) == []
    assert (repo.versions_for_codes(["JAV111"], source_id=jd).get("JAV111") or []) == []
    assert selector.version_rows("JAV111", source_id=jd, exact_key="JAV111") == []
    assert selector.resolve_candidate(h, jd).get("ok") is False
    assert deferred._work_candidate_pool("JAV111", [jd], exact=True) == []
    opts = {o["source_id"]: o for o in selector.source_options([repo.get(h)])[h]}
    assert opts[jd]["eligible"] is False
    assert "source_or_code_mismatch" in (opts[jd].get("reasons") or [])

    # Real own title/version evidence restores the source-local identity everywhere.
    with db.session() as conn:
        conn.execute(
            "UPDATE source_items SET title=?, size_bytes=? WHERE source_id=? AND infohash=?",
            ("JAV-111 JavDB title", 4 * GIB, jd, h),
        )
    body = _call("GET", "/api/feed", params={
        "source_id": jd, "preferred": "", "include_downloaded": 1, "limit": 50,
    }).json()
    row = body["items"][0]
    assert row["title"] == "JAV-111 JavDB title"
    assert row["code"] == "JAV-111" and row["code_key"] == "JAV-111"
    assert row["group_key"] == "c:JAV-111"
    assert _call("GET", "/api/feed", params={"source_id": jd, "q": "JAV111", "preferred": ""}).json()["total"] == 1
    code_body = _call("GET", "/api/codes/JAV111", params={"source_id": jd}).json()
    assert {r["infohash"] for r in code_body["items"]} == {h}
    resolved = selector.resolve_candidate(h, jd)
    assert resolved["ok"] is True
    assert {r["infohash"] for r in selector.version_rows("JAV111", source_id=jd, exact_key="JAV-111")} == {h}
    pool = deferred._work_candidate_pool("JAV-111", [jd], exact=True)
    assert {c["row"]["infohash"] for c in pool} == {h}


def test_metadata_migration_never_copies_global_category_and_corrects_v1() -> None:
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.executescript("""
        CREATE TABLE settings (key TEXT PRIMARY KEY, value TEXT NOT NULL, updated_at INTEGER NOT NULL);
        CREATE TABLE sources (id INTEGER PRIMARY KEY, kind TEXT);
        CREATE TABLE torrents (infohash TEXT PRIMARY KEY, source_id INTEGER,
            category_id TEXT, category_name TEXT, tags TEXT, maker TEXT, code_key TEXT);
        CREATE TABLE site_codes (code_key TEXT NOT NULL, source_id INTEGER NOT NULL,
            category_id TEXT, category_name TEXT, site_rank INTEGER, site_rank_at INTEGER,
            site_rank_current INTEGER NOT NULL DEFAULT 0, PRIMARY KEY (code_key, source_id));
        CREATE TABLE source_items (source_id INTEGER NOT NULL, infohash TEXT NOT NULL,
            title TEXT, version_title_raw TEXT, source_code_key TEXT,
            category_id TEXT, category_name TEXT, source_scope TEXT,
            tags TEXT, maker TEXT, first_at INTEGER,
            PRIMARY KEY (source_id, infohash));
        INSERT INTO settings(key, value, updated_at)
            VALUES('migration.source_items_metadata_v1', '1', 1);
        INSERT INTO sources(id, kind) VALUES(1, 'javdb'), (2, 'nyaa');
        INSERT INTO torrents(infohash, source_id, category_id, category_name, tags, maker, code_key)
            VALUES('aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa', 1, '2_2', 'Real Life - Videos',
                   '|SUKTag|', 'SUK Maker', 'SUK777'),
                  ('bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb', 1, '2_2', 'Real Life - Videos',
                   '|SUKTag|', 'SUK Maker', 'JAV222');
        -- Already wrongly backfilled by v1: both relations carry the global non-owner category.
        INSERT INTO source_items(source_id, infohash, title, version_title_raw, source_code_key,
                                 category_id, category_name, source_scope, first_at)
            VALUES(1, 'aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa', 'JAV-111 title', NULL, 'JAV111',
                   '2_2', 'Real Life - Videos', '2_2', 1),
                  (2, 'aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa', 'SUK-777 title', NULL, 'SUK777',
                   '2_2', 'Real Life - Videos', NULL, 1),
                  (1, 'bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb', 'JAV-222 title', NULL, 'JAV222',
                   '2_2', 'Real Life - Videos', '2_2', 1);
        -- Source-scoped evidence exists only for JAV222 on JavDB.
        INSERT INTO site_codes(code_key, source_id, category_id, category_name, site_rank,
                               site_rank_at, site_rank_current)
            VALUES('JAV222', 1, 'censored', '有碼', 0, 100, 1);
    """)
    db._migrate_source_items_metadata_v2(conn)
    rows = {
        (r["source_id"], r["infohash"]): dict(r)
        for r in conn.execute(
            "SELECT source_id, infohash, category_id, category_name, source_scope, tags, maker "
            "FROM source_items"
        )
    }
    h1 = "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"
    h2 = "bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb"
    # No global value is copied to owner or non-owner; tags/maker are never copied.
    assert rows[(1, h1)] == {
        "source_id": 1, "infohash": h1, "category_id": None, "category_name": None,
        "source_scope": None, "tags": None, "maker": None,
    }
    assert rows[(2, h1)]["category_id"] is None and rows[(2, h1)]["source_scope"] is None
    # Only explicit source-scoped site_codes evidence is backfilled.
    assert rows[(1, h2)] == {
        "source_id": 1, "infohash": h2, "category_id": "censored", "category_name": "有碼",
        "source_scope": "censored", "tags": None, "maker": None,
    }
    db._migrate_source_items_metadata_v2(conn)
    db._migrate_source_items_metadata_v1(conn)
    assert conn.execute("SELECT COUNT(*) FROM source_items").fetchone()[0] == 3
    assert conn.execute(
        "SELECT category_id FROM source_items WHERE source_id=1 AND infohash=?", (h1,)
    ).fetchone()[0] is None
    conn.close()


def test_metadata_migration_both_upsert_orders_never_copy_global_category(env: _Env) -> None:
    jd = env.source("javdb")
    suk = env.source("nyaa")
    h_owner_empty = _hash()
    h_nonowner_empty = _hash()
    # Owner (JavDB) first with empty category, non-owner SUK later writes its category.
    env.upsert([_item(h_owner_empty, "ORD-001", "ORD-001 JavDB title",
                      category_id=None, category_name=None, tags=[], maker=None)], jd)
    env.upsert([_item(h_owner_empty, "ORD-001", "ORD-001 SUK title",
                      category_id="2_2", category_name="Real Life - Videos")], suk)
    # Non-owner first, owner later with empty category; global still keeps SUK category.
    env.upsert([_item(h_nonowner_empty, "ORD-002", "ORD-002 SUK title",
                      category_id="2_2", category_name="Real Life - Videos")], suk)
    env.upsert([_item(h_nonowner_empty, "ORD-002", "ORD-002 JavDB title",
                      category_id=None, category_name=None, tags=[], maker=None)], jd)
    with db.session() as conn:
        global_cats = {
            r["infohash"]: (r["category_id"], r["category_name"])
            for r in conn.execute(
                "SELECT infohash, category_id, category_name FROM torrents WHERE infohash IN (?,?)",
                (h_owner_empty, h_nonowner_empty),
            )
        }
    assert global_cats[h_owner_empty] == ("2_2", "Real Life - Videos")
    assert global_cats[h_nonowner_empty] == ("2_2", "Real Life - Videos")

    # Simulate old relations with empty source-local metadata and a v1 marker.
    with db.session() as conn:
        conn.execute(
            "UPDATE source_items SET category_id=NULL, category_name=NULL, source_scope=NULL, "
            "category_evidence=NULL WHERE source_id=? AND infohash IN (?,?)",
            (jd, h_owner_empty, h_nonowner_empty),
        )
        conn.execute("DELETE FROM settings WHERE key='migration.source_items_metadata_v2'")
        db._migrate_source_items_metadata_v2(conn)
        jd_rows = {
            r["infohash"]: dict(r)
            for r in conn.execute(
                "SELECT infohash, category_id, category_name, source_scope FROM source_items "
                "WHERE source_id=? AND infohash IN (?,?)",
                (jd, h_owner_empty, h_nonowner_empty),
            )
        }
    assert {k: {x: v for x, v in d.items() if x != "infohash"} for k, d in jd_rows.items()} == {
        h_owner_empty: {"category_id": None, "category_name": None, "source_scope": None},
        h_nonowner_empty: {"category_id": None, "category_name": None, "source_scope": None},
    }


def test_source_scope_conflict_is_canonical_across_feed_facets_and_detail(env: _Env) -> None:
    jd = env.source("javdb")
    suk = env.source("nyaa")
    h = _hash()
    h_none = _hash()
    env.upsert([_item(h, "JAV-333", "JAV-333 JavDB title",
                      category_id="uncensored", category_name="無碼",
                      tags=["JDTag"], maker="JavDB Maker", size=4 * GIB)], jd)
    env.upsert([_item(h_none, "JAV-444", "JAV-444 JavDB no category",
                      category_id=None, category_name=None, tags=[], maker=None, size=4 * GIB)], jd)
    now = int(time.time())
    with db.session() as conn:
        # Source-scoped site list evidence conflicts with the relation's own scope.
        conn.execute(
            "INSERT INTO site_codes(code_key, source_id, category_id, category_name, site_rank, "
            "site_rank_at, site_rank_current, first_at) VALUES(?,?,?,?,?,?,?,?)",
            ("JAV333", jd, "censored", "有碼", 0, now, 1, now),
        )
        # Another source's site_codes row must never affect JavDB.
        conn.execute(
            "INSERT INTO site_codes(code_key, source_id, category_id, category_name, site_rank, "
            "site_rank_at, site_rank_current, first_at) VALUES(?,?,?,?,?,?,?,?)",
            ("JAV333", suk, "2_2", "Real Life - Videos", 0, now, 1, now),
        )
        # Global source_scope is not source-local evidence for JAV-444.
        conn.execute("UPDATE torrents SET source_scope='uncensored' WHERE infohash=?", (h_none,))

    body = _call("GET", "/api/feed", params={
        "source_id": jd, "preferred": "", "include_downloaded": 1, "all_versions": 1, "limit": 50,
    }).json()
    rows = {r["infohash"]: r for r in body["items"]}
    assert rows[h]["category_id"] == "censored"
    assert rows[h]["category_name"] == "有碼"
    assert rows[h]["source_scope"] == "censored"
    assert rows[h_none]["category_id"] is None and rows[h_none]["source_scope"] is None

    assert _call("GET", "/api/feed", params={"source_id": jd, "scope": "censored", "preferred": ""}).json()["total"] == 1
    assert _call("GET", "/api/feed", params={"source_id": jd, "scope": "uncensored", "preferred": ""}).json()["total"] == 0
    assert _call("GET", "/api/feed", params={"source_id": jd, "category": "censored", "preferred": ""}).json()["total"] == 1
    assert _call("GET", "/api/feed", params={"source_id": jd, "category": "uncensored", "preferred": ""}).json()["total"] == 0

    facets = _call("GET", "/api/javdb/facets", params={"source_id": jd}).json()
    assert {(c["key"], c["label"], c["count"]) for c in facets["categories"]} == {("censored", "有碼", 1)}

    detail = _call("GET", f"/api/torrents/{h}", params={"source_id": jd}).json()
    assert detail["category_id"] == "censored"
    assert detail["category_name"] == "有碼"
    assert detail["source_scope"] == "censored"
    code_body = _call("GET", "/api/codes/JAV333", params={"source_id": jd}).json()
    code_row = next(r for r in code_body["items"] if r["infohash"] == h)
    assert code_row["category_id"] == "censored" and code_row["source_scope"] == "censored"


def test_javdb_metadata_preserves_unobserved_clears_explicit_and_writes_source_items(env: _Env) -> None:
    jd = env.source("javdb")
    suk = env.source("nyaa")
    h = _hash()
    env.upsert([_item(h, "JAV-555", "JAV-555 JavDB title",
                      category_id="censored", category_name="有碼",
                      tags=["A"], maker="MakerA", size=4 * GIB)], jd)
    with db.session() as conn:
        si = dict(conn.execute(
            "SELECT tags, tags_state, maker, maker_state, category_id, category_evidence "
            "FROM source_items WHERE source_id=? AND infohash=?", (jd, h)
        ).fetchone())
    assert si == {
        "tags": "|A|", "tags_state": 1, "maker": "MakerA", "maker_state": 1,
        "category_id": "censored", "category_evidence": "source",
    }

    # Missing/None fields are unobserved and preserve the stored source metadata.
    item = _item(h, "JAV-555", "JAV-555 JavDB title",
                 category_id="censored", category_name="有碼", size=4 * GIB)
    item.pop("tags")
    item.pop("maker")
    env.upsert([item], jd)
    item2 = _item(h, "JAV-555", "JAV-555 JavDB title",
                  category_id="censored", category_name="有碼", tags=None, maker=None, size=4 * GIB)
    env.upsert([item2], jd)
    with db.session() as conn:
        si = dict(conn.execute(
            "SELECT tags, tags_state, maker, maker_state FROM source_items "
            "WHERE source_id=? AND infohash=?", (jd, h)
        ).fetchone())
    assert si == {"tags": "|A|", "tags_state": 1, "maker": "MakerA", "maker_state": 1}

    # Explicit empty list/string clears.
    env.upsert([_item(h, "JAV-555", "JAV-555 JavDB title",
                      category_id="censored", category_name="有碼",
                      tags=[], maker="", size=4 * GIB)], jd)
    with db.session() as conn:
        si = dict(conn.execute(
            "SELECT tags, tags_state, maker, maker_state FROM source_items "
            "WHERE source_id=? AND infohash=?", (jd, h)
        ).fetchone())
    assert si == {"tags": None, "tags_state": 0, "maker": None, "maker_state": 0}
    feed = _call("GET", "/api/feed", params={"source_id": jd, "preferred": "", "include_downloaded": 1}).json()
    row = next(r for r in feed["items"] if r["infohash"] == h)
    assert row["tags"] == [] and row["maker"] is None
    assert _call("GET", "/api/feed", params={"source_id": jd, "tag": "A", "preferred": ""}).json()["total"] == 0
    assert _call("GET", "/api/feed", params={"source_id": jd, "maker": "MakerA", "preferred": ""}).json()["total"] == 0
    facets = _call("GET", "/api/javdb/facets", params={"source_id": jd}).json()
    assert facets["tags"] == [] and facets["makers"] == []

    # Real non-empty update replaces.
    env.upsert([_item(h, "JAV-555", "JAV-555 JavDB title",
                      category_id="censored", category_name="有碼",
                      tags=["B"], maker="MakerB", size=4 * GIB)], jd)
    feed = _call("GET", "/api/feed", params={"source_id": jd, "preferred": "", "include_downloaded": 1}).json()
    row = next(r for r in feed["items"] if r["infohash"] == h)
    assert row["tags"] == ["B"] and row["maker"] == "MakerB"
    facets = _call("GET", "/api/javdb/facets", params={"source_id": jd}).json()
    assert {t["tag"] for t in facets["tags"]} == {"B"}
    assert {m["maker"] for m in facets["makers"]} == {"MakerB"}

    # Old JavDB backfill writes to the selected source relation, not the SUK owner row.
    h2 = _hash()
    env.upsert([_item(h2, "SUK-556", "SUK-556 SUK owner title",
                      tags=["SUKTag"], maker="SUK Maker", size=4 * GIB)], suk)
    with db.session() as conn:
        conn.execute(
            """INSERT INTO source_items(source_id, infohash, source_code_key, first_at, title,
                                        url, size_bytes)
               VALUES(?,?,?,?,?,?,?)""",
            (jd, h2, "JAV556", int(time.time()), "JAV-556 JavDB old title",
             f"https://javdb.com/v/{h2}", 4 * GIB),
        )
    missing = repo.rows_missing_meta("javdb", 50)
    missing_row = next(r for r in missing if r["infohash"] == h2)
    assert missing_row["source_id"] == jd
    assert missing_row["view_url"] == f"https://javdb.com/v/{h2}"
    repo.set_meta(h2, tags=["JDBack"], maker="JDBackMaker",
                  category_id="censored", category_name="有碼", samples=[], source_id=jd)
    with db.session() as conn:
        si = dict(conn.execute(
            "SELECT tags, tags_state, maker, maker_state, category_id, category_evidence, meta_at "
            "FROM source_items WHERE source_id=? AND infohash=?", (jd, h2)
        ).fetchone())
        glob = dict(conn.execute(
            "SELECT tags, maker FROM torrents WHERE infohash=?", (h2,)
        ).fetchone())
    assert si["tags"] == "|JDBack|" and si["tags_state"] == 1
    assert si["maker"] == "JDBackMaker" and si["maker_state"] == 1
    assert si["category_id"] == "censored" and si["category_evidence"] == "source"
    assert si["meta_at"]
    assert glob == {"tags": "|SUKTag|", "maker": "SUK Maker"}
    feed = _call("GET", "/api/feed", params={"source_id": jd, "preferred": "", "include_downloaded": 1}).json()
    row = next(r for r in feed["items"] if r["infohash"] == h2)
    assert row["tags"] == ["JDBack"] and row["maker"] == "JDBackMaker"
    assert _call("GET", "/api/feed", params={"source_id": jd, "tag": "JDBack", "preferred": ""}).json()["total"] == 1
    facets = _call("GET", "/api/javdb/facets", params={"source_id": jd}).json()
    assert "JDBack" in {t["tag"] for t in facets["tags"]}
    assert "JDBackMaker" in {m["maker"] for m in facets["makers"]}
    assert h2 not in {r["infohash"] for r in repo.rows_missing_meta("javdb", 50)}

    # set_meta also distinguishes unobserved None from explicit clear.
    repo.set_meta(h2, tags=None, maker=None, source_id=jd)
    with db.session() as conn:
        si = dict(conn.execute(
            "SELECT tags, maker FROM source_items WHERE source_id=? AND infohash=?", (jd, h2)
        ).fetchone())
    assert si == {"tags": "|JDBack|", "maker": "JDBackMaker"}
    repo.set_meta(h2, tags=[], maker="", source_id=jd)
    with db.session() as conn:
        si = dict(conn.execute(
            "SELECT tags, tags_state, maker, maker_state FROM source_items "
            "WHERE source_id=? AND infohash=?", (jd, h2)
        ).fetchone())
    assert si == {"tags": None, "tags_state": 0, "maker": None, "maker_state": 0}
    feed = _call("GET", "/api/feed", params={"source_id": jd, "preferred": "", "include_downloaded": 1}).json()
    row = next(r for r in feed["items"] if r["infohash"] == h2)
    assert row["tags"] == [] and row["maker"] is None


class _FakeQbit:
    def __init__(self) -> None:
        self.added: list[str] = []

    async def info(self) -> list[dict[str, Any]]:
        return []

    async def categories(self) -> dict[str, Any]:
        return {}

    async def ensure_category_exists(self, name: str) -> None:
        return None

    async def add(self, magnet: str, **kwargs: Any) -> bool:
        self.added.append(magnet)
        return True


def test_dual_code_same_hash_preflight_deferred_candidates_and_recheck(env: _Env, monkeypatch) -> None:
    jd = env.source("javdb")
    suk = env.source("nyaa")
    h = _hash()
    # JavDB first (owner), SUK later overwrites the global projection code_key.
    env.upsert([_item(h, "JAV-333", "JAV-333 JavDB title",
                      category_id="censored", category_name="有碼",
                      tags=["JDTag"], maker="JavDB Maker", size=5 * GIB)], jd)
    env.upsert([_item(h, "SUK-333", "SUK-333 SUK title",
                      tags=["SUKTag"], maker="SUK Maker", size=4 * GIB)], suk)
    with db.session() as conn:
        assert conn.execute("SELECT code_key FROM torrents WHERE infohash=?", (h,)).fetchone()[0] == "SUK333"

    # Manual exact-hash preflight selects the chosen source's own exact key.
    assert selector.resolve_candidate(h, jd)["ok"] is True
    assert selector.resolve_candidate(h, suk)["ok"] is True
    assert selector.resolve_candidate(h, jd)["row"]["code_key"] == "JAV333"
    assert selector.resolve_candidate(h, suk)["row"]["code_key"] == "SUK333"
    assert selector.resolve_candidate(h)["error_code"] == "source_required"

    # Deferred candidate pool is per-source exact: SUK-only never sees JAV-333 and vice versa.
    assert deferred._work_candidate_pool("JAV333", [suk], exact=False) == []
    assert deferred._work_candidate_pool("JAV333", [suk], exact=True) == []
    assert {c["row"]["infohash"] for c in deferred._work_candidate_pool("SUK333", [suk], exact=True)} == {h}
    assert {c["row"]["infohash"] for c in deferred._work_candidate_pool("JAV333", [jd], exact=True)} == {h}
    both_jav = deferred._work_candidate_pool("JAV333", [jd, suk], exact=True)
    both_suk = deferred._work_candidate_pool("SUK333", [jd, suk], exact=True)
    assert {c["source_id"] for c in both_jav} == {jd}
    assert {c["source_id"] for c in both_suk} == {suk}

    async def live(rows):
        return {str(r["infohash"]): {"seeders": 7, "leechers": 0, "completed": 0} for r in rows}

    monkeypatch.setattr(selector, "live_stats", live)
    monkeypatch.setattr(deferred, "_enabled", lambda: True)
    monkeypatch.setattr(deferred, "LOOP_ALIVE", True)
    monkeypatch.setattr(deferred, "_min_seeders", lambda: 2)
    preview_jav = asyncio.run(deferred.preview_work_codes(["JAV-333"]))
    item_jav = preview_jav["items"][0]
    assert item_jav["chosen"]["source_id"] == jd
    assert item_jav["chosen"]["code_key"] == "JAV333"
    assert all(int(c["source_id"]) == jd for c in item_jav["candidates"])
    out = asyncio.run(deferred.confirm_work_codes(
        [{"code": "JAV-333", "preview_token": item_jav["preview_token"]}], operator="tester", now=2000,
    ))
    assert out["ok_count"] == 1, out
    with db.session() as conn:
        row = dict(conn.execute(
            "SELECT * FROM deferred_downloads WHERE infohash=?", (f"wc:JAV333",)
        ).fetchone())
    assert row["auth_code_key"] == "JAV333"
    assert row["selected_hash"] == h and int(row["selected_source_id"]) == jd
    # Pre-submit recheck uses the selected source exact key.
    fresh = selector.version_rows(row["auth_code_key"], limit=1000,
                                  source_id=int(row["selected_source_id"]),
                                  exact_key=row["auth_code_key"])
    assert {r["infohash"] for r in fresh} == {h}
    assert deferred._work_candidate_pool(row["auth_code_key"], [jd], exact=True)
    assert deferred._work_candidate_pool(row["auth_code_key"], [suk], exact=True) == []

    # /api/downloads preflight by hash must not reject JavDB because global code_key is SUK's.
    fake = _FakeQbit()
    monkeypatch.setattr(downloads_api, "shared_client", lambda: fake)
    r_jd = _call("POST", "/api/downloads", json={"infohash": h, "source_id": jd})
    assert r_jd.status_code == 200, r_jd.text
    assert r_jd.json()["ok"] is True
    r_suk = _call("POST", "/api/downloads", json={"infohash": h, "source_id": suk})
    assert r_suk.status_code == 200, r_suk.text
    assert len(fake.added) == 2
    # Smart scope minting uses the selected source's exact key, not the global one.
    scope_jd = _call("GET", "/api/feed/scope", params={
        "mode": "exact", "infohash": h, "code_key": "JAV333", "source_id": jd,
    })
    assert scope_jd.status_code == 200, scope_jd.text
    scope_bad = _call("GET", "/api/feed/scope", params={
        "mode": "exact", "infohash": h, "code_key": "JAV333", "source_id": suk,
    })
    assert scope_bad.status_code == 400


def test_detail_source_contract_missing_relation_invalid_source_and_shared_whitelist(env: _Env) -> None:
    jd = env.source("javdb")
    suk = env.source("nyaa")
    other = env.source("nyaa")
    h = _hash()
    h_only_suk = _hash()
    env.upsert([_item(h, "SUK-777", "SUK-777 SUK title",
                      tags=["SUKTag"], maker="SUK Maker", size=4 * GIB)], suk)
    env.upsert([_item(h, "JAV-777", "JAV-777 JavDB title",
                      category_id="censored", category_name="有碼",
                      tags=["JDTag"], maker="JavDB Maker", size=5 * GIB)], jd)
    env.upsert([_item(h_only_suk, "SUK-778", "SUK-778 SUK only",
                      tags=["SUKTag"], maker="SUK Maker", size=4 * GIB)], suk)
    with db.session() as conn:
        conn.execute(
            """UPDATE torrents SET desc_text=?, submitter=?, torrent_url=?, files_json=?,
                      gallery_json=?, samples=?, gallery_status='ok', cover_status='ok',
                      cover_hash='abcd1234', cover_w=640, cover_h=480
                WHERE infohash=?""",
            ("SUK secret description", "suk_uploader", "https://suk.example/torrent",
             json.dumps([{"name": "suk.bin", "size": "1 GiB"}]),
             json.dumps([{"url": "https://suk.example/img"}]),
             json.dumps(["https://suk.example/sample"]), h),
        )

    detail = _call("GET", f"/api/torrents/{h}", params={"source_id": jd})
    assert detail.status_code == 200
    body = detail.json()
    assert body["source_id"] == jd
    assert body["title"] == "JAV-777 JavDB title"
    assert body["tags"] == ["JDTag"] and body["maker"] == "JavDB Maker"
    assert body["category_id"] == "censored" and body["source_scope"] == "censored"
    assert body["code_key"] == "JAV777"
    assert body["group_key"] == "c:JAV777"
    # Non-shared source-page fields from the SUK owner must not leak into JavDB detail.
    assert body["desc_text"] == ""
    assert body["submitter"] is None
    assert body["torrent_url"] is None
    assert body["images"] == []
    assert body["samples"] == []
    assert body["gallery_status"] != "ok"
    # Explicit shared whitelist fields remain hash-level shared.
    assert body["infohash"] == h
    assert body["files"] == [{"name": "suk.bin", "size": "1 GiB"}]
    assert body["cover_status"] == "ok" and body["cover_w"] == 640
    assert isinstance(body["source_options"], list) and body["source_options"]
    assert "SUK" not in str(body.get("payload_key") or "")

    # The global owner source is not "another source": its own detail fields are allowed.
    owner_detail = _call("GET", f"/api/torrents/{h}", params={"source_id": suk}).json()
    assert owner_detail["title"] == "SUK-777 SUK title"
    assert owner_detail["desc_text"] == "SUK secret description"
    assert owner_detail["submitter"] == "suk_uploader"

    # Global detail without source_id remains the legacy mixed view.
    global_detail = _call("GET", f"/api/torrents/{h}").json()
    assert global_detail["desc_text"] == "SUK secret description"
    assert global_detail["submitter"] == "suk_uploader"

    # Unknown source id, unrelated source without a relation, and missing relation are explicit 404s.
    assert _call("GET", f"/api/torrents/{h}", params={"source_id": 99999999}).status_code == 404
    assert _call("GET", f"/api/torrents/{h}", params={"source_id": other}).status_code == 404
    assert _call("GET", f"/api/torrents/{h_only_suk}", params={"source_id": jd}).status_code == 404
    assert _call("GET", f"/api/torrents/{h}", params={"source_id": "abc"}).status_code == 422


def test_empty_source_and_existing_source_apis(env: _Env) -> None:
    jd = env.source("javdb")
    body = _call("GET", "/api/feed", params={"source_id": jd, "preferred": ""}).json()
    assert body["total"] == 0 and body["items"] == []
    facets = _call("GET", "/api/javdb/facets", params={"source_id": jd}).json()
    assert facets == {"categories": [], "tags": [], "makers": []}
    coverage = _call("GET", f"/api/sources/{jd}/coverage")
    assert coverage.status_code == 200
    cov = coverage.json()
    assert cov["source_id"] == jd and cov["views"]["total"] == 0
    works = _call("GET", f"/api/sources/{jd}/works")
    assert works.status_code == 200
    assert works.json()["items"] == []
    listed = _call("GET", "/api/sources").json()
    assert any(row["id"] == jd and row["kind"] == "javdb" for row in listed["items"])
