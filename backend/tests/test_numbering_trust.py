"""Source-code trust and migration-category regressions (synthetic only)."""
from __future__ import annotations

import asyncio
import json
import sqlite3
import time
from typing import Any, Iterator

import httpx
import pytest

from app import config, db, deferred, repo, schema, selector, settings_store, sources
from app.api import downloads as downloads_api
from app.main import app

GIB = 1024 ** 3
NOW = 1_790_000_000


def _call(method: str, path: str, **kwargs: Any) -> httpx.Response:
    async def run() -> httpx.Response:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://suk.test") as client:
            return await client.request(method, path, **kwargs)
    return asyncio.run(run())


def _source(kind: str, name: str | None = None) -> int:
    suffix = f"{time.time_ns()}"
    payload = {
        "name": name or f"Trust source {kind} {suffix}",
        "kind": kind,
        "url": "javdb://default" if kind == "javdb" else f"https://example.invalid/{kind}/{suffix}/rss",
        "params": {"scope": "censored"} if kind == "javdb" else {},
        "enabled": True,
    }
    if kind == "javbus":
        # JavBus is a formal external API source in production; insert the
        # synthetic row directly so this test stays offline and focused.
        with db.session() as conn:
            cur = conn.execute(
                "INSERT INTO sources(name,url,enabled,kind,params,created_at) VALUES(?,?,?,?,?,?)",
                (payload["name"], payload["url"], 1, kind,
                 json.dumps(payload["params"]), int(time.time())),
            )
            return int(cur.lastrowid)
    row = sources.save_source(payload)
    return int(row["id"])


class _FakeQbit:
    def __init__(self, hashes: list[str]) -> None:
        self.hashes = hashes
        self.info_calls = 0
        self.added: list[str] = []

    async def info(self) -> list[dict[str, Any]]:
        self.info_calls += 1
        return [{"hash": h} for h in self.hashes]

    async def categories(self) -> dict[str, Any]:
        return {}

    async def ensure_category_exists(self, name: str) -> None:
        raise AssertionError("ensure_category_exists must not be called")

    async def add(self, magnet: str, **kwargs: Any) -> bool:
        self.added.append(magnet)
        raise AssertionError("add must not be called")


def _item(h: str, code: str, title: str, *, size: int = 5 * GIB,
          category_id: str | None = "", category_name: str | None = "JavBus API",
          tags: list[str] | None = None, maker: str | None = "Maker",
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
        "tags": tags if tags is not None else ["Tag"],
        "version_tags": [],
        "maker": maker,
        "size_bytes": size,
        "seeders": 5,
        "leechers": 1,
        "completed": 2,
        "seeders_known": 1,
        "published_at": NOW - 60,
        "torrent_posted_at": NOW - 60,
        "source_published_at": NOW - 60,
        "time_kind": "source_published",
        "time_precision": "second",
        "time_source": "synthetic",
        "trusted": True,
    }


@pytest.fixture
def fresh_db(tmp_path, monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    monkeypatch.setattr(config, "DB_PATH", tmp_path / "trust.db")
    db.init_db()
    settings_store.set_many({"auth.enabled": False})
    yield


def test_no_title_upsert_source_key_is_trusted_across_orders_and_restarts(fresh_db, monkeypatch) -> None:
    jd = _source("javdb", "Trust JavDB")
    jb = _source("javbus", "Trust JavBus")
    suk = _source("nyaa", "Trust SUK")

    h_c_first = "11" * 20   # SUK first, JavBus later (non-owner relation)
    h_b_first = "22" * 20   # JavBus first (owner), SUK later overwrites global projection
    repo.upsert_items([
        _item(h_c_first, "SUK-111", "SUK-111 SUK owner title", size=4 * GIB,
              category_id="2_2", category_name="Real Life - Videos", tags=["SUKTag"], maker="SUK"),
    ], source_id=suk)
    repo.upsert_items([
        _item(h_c_first, "TRUST-101", "", size=5 * GIB, code_key="TRUST-101"),
    ], source_id=jb)
    repo.upsert_items([
        _item(h_b_first, "TRUST-202", "", size=5 * GIB, code_key="TRUST-202"),
    ], source_id=jb)
    repo.upsert_items([
        _item(h_b_first, "SUK-222", "SUK-222 SUK later title", size=4 * GIB,
              category_id="2_2", category_name="Real Life - Videos", tags=["SUKTag"], maker="SUK"),
    ], source_id=suk)

    with db.session() as conn:
        for h, key in ((h_c_first, "TRUST-101"), (h_b_first, "TRUST-202")):
            row = dict(conn.execute(
                "SELECT source_code_key, source_code_state, title, version_title_raw "
                "FROM source_items WHERE source_id=? AND infohash=?", (jb, h)
            ).fetchone())
            assert row["source_code_key"] == key
            assert row["source_code_state"] == "source"
            assert row["title"] == "" and row["version_title_raw"] == ""

    # Restart twice: one-time migration and startup repair must not downgrade it.
    db.init_db()
    db.init_db()
    with db.session() as conn:
        for h, key in ((h_c_first, "TRUST-101"), (h_b_first, "TRUST-202")):
            row = dict(conn.execute(
                "SELECT source_code_key, source_code_state FROM source_items "
                "WHERE source_id=? AND infohash=?", (jb, h)
            ).fetchone())
            assert row == {"source_code_key": key, "source_code_state": "source"}

    body = _call("GET", "/api/feed", params={
        "source_id": jb, "preferred": "", "include_downloaded": 1, "all_versions": 1, "limit": 50,
    }).json()
    rows = {r["infohash"]: r for r in body["items"]}
    assert set(rows) == {h_c_first, h_b_first}
    for h, code in ((h_c_first, "TRUST-101"), (h_b_first, "TRUST-202")):
        row = rows[h]
        assert row["source_id"] == jb
        assert row["code"] == code and row["code_key"] == code
        assert row["source_code_key"] == code
        assert row["group_key"] == f"c:{code}"
        assert row["variants"] == 1
        assert row["title"] == ""

        assert _call("GET", "/api/feed", params={
            "source_id": jb, "q": code.replace("-", ""), "preferred": "",
            "include_downloaded": 1, "limit": 50,
        }).json()["total"] == 1
        assert _call("GET", "/api/feed", params={
            "source_id": jb, "code": code.replace("-", ""), "preferred": "",
            "include_downloaded": 1, "limit": 50,
        }).json()["total"] == 1
        codes = _call("GET", f"/api/codes/{code.replace('-', '')}", params={"source_id": jb})
        assert codes.status_code == 200, codes.text
        assert {r["infohash"] for r in codes.json()["items"]} == {h}
        detail = _call("GET", f"/api/torrents/{h}", params={"source_id": jb}).json()
        assert detail["source_id"] == jb
        assert detail["code"] == code and detail["code_key"] == code
        assert detail["group_key"] == f"c:{code}"
        assert detail["variants"] == 1
        assert {r["infohash"] for r in selector.version_rows(
            code, source_id=jb, exact_key=code)} == {h}
        resolved = selector.resolve_candidate(h, jb)
        assert resolved["ok"] is True, resolved
        assert resolved["code_key"] == code
        assert resolved["row"]["code_key"] == code
        assert {c["row"]["infohash"] for c in deferred._work_candidate_pool(
            code, [jb], exact=True)} == {h}

    # Download preflight resolves the trusted non-owner/owner source keys.
    fake = _FakeQbit([h_c_first, h_b_first])
    monkeypatch.setattr(downloads_api, "shared_client", lambda: fake)
    for h in (h_c_first, h_b_first):
        resp = _call("POST", "/api/downloads", json={"infohash": h, "source_id": jb})
        assert resp.status_code == 200, resp.text
        assert resp.json()["ok"] is True and resp.json().get("already") is True
    assert fake.added == []

    # Existing source filtering and global view stay available.
    suk_body = _call("GET", "/api/feed", params={
        "source_id": suk, "preferred": "", "include_downloaded": 1, "all_versions": 1, "limit": 50,
    }).json()
    assert {r["infohash"] for r in suk_body["items"]} == {h_c_first, h_b_first}
    global_body = _call("GET", "/api/feed", params={
        "include_downloaded": 1, "all_versions": 1, "limit": 50,
    }).json()
    assert {h_c_first, h_b_first} <= {r["infohash"] for r in global_body["items"]}


def _build_legacy_collision_db(path) -> None:
    conn = sqlite3.connect(path)
    conn.executescript(schema.SCHEMA)
    t_cols = {r[1] for r in conn.execute("PRAGMA table_info(torrents)")}
    if "source_id" not in t_cols:
        conn.execute("ALTER TABLE torrents ADD COLUMN source_id INTEGER")
    conn.execute(
        "INSERT INTO sources(id,name,url,enabled,kind,params,created_at) VALUES(?,?,?,?,?,?,?)",
        (201, "Legacy JavDB A", "javdb://legacy-a", 1, "javdb", json.dumps({"scope": "censored"}), NOW),
    )
    conn.execute(
        "INSERT INTO sources(id,name,url,enabled,kind,params,created_at) VALUES(?,?,?,?,?,?,?)",
        (202, "Legacy SUK B", "https://legacy.invalid/b/rss", 1, "nyaa", "{}", NOW),
    )

    def torrent(h: str, title: str, code: str, key: str) -> None:
        conn.execute(
            """INSERT INTO torrents(infohash,title,view_url,code,code_key,size_bytes,
                   seeders,leechers,completed,published_at,first_seen,last_seen,
                   source_id,trusted,time_kind,time_precision,time_source)
               VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (h, title, f"https://legacy.invalid/view/{h}", code, key, 4 * GIB,
             5, 1, 1, NOW - 60, NOW - 60, NOW - 60, 201, 1,
             "source_published", "second", "synthetic"),
        )

    def source_item(h: str, title: str | None, vtitle: str | None, key: str) -> None:
        conn.execute(
            """INSERT INTO source_items(source_id,infohash,source_code_key,first_at,posted_at,
                   title,url,size_bytes,magnet,version_title_raw,time_kind,time_precision,time_source)
               VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (201, h, key, NOW - 60, NOW - 60, title,
             f"https://legacy.invalid/view/{h}", 4 * GIB,
             f"magnet:?xt=urn:btih:{h}", vtitle, "source_published", "second", "synthetic"),
        )

    h_real = "55" * 20
    h_legacy = "33" * 20
    h_title = "44" * 20
    h_unparseable = "99" * 20
    torrent(h_real, "BBB-002 JavDB real title", "BBB-002", "BBB002")
    source_item(h_real, "BBB-002 JavDB real title", "BBB-002 JavDB real title", "BBB-002")
    torrent(h_legacy, "BBB-002 global overwritten title", "BBB-002", "BBB002")
    source_item(h_legacy, None, None, "BBB002")
    torrent(h_title, "AAA-111 JavDB own title", "AAA-111", "AAA111")
    source_item(h_title, "AAA-111 JavDB own title", "AAA-111 JavDB own title", "BBB002")
    torrent(h_unparseable, "Totally unrelated text", "BBB-002", "BBB002")
    source_item(h_unparseable, "Totally unrelated text", "Totally unrelated text", "BBB002")
    for key, cat, name in (("BBB002", "censored", "有碼"),
                           ("AAA111", "uncensored", "無碼")):
        conn.execute(
            """INSERT INTO site_codes(code_key,source_id,site_rank,site_rank_at,
                   site_rank_current,first_at,category_id,category_name)
               VALUES(?,?,?,?,?,?,?,?)""",
            (key, 201, 0, NOW, 1, NOW, cat, name),
        )
    conn.commit()
    conn.close()


def test_legacy_collision_and_unparseable_title_never_get_trusted_identity_or_category(tmp_path, monkeypatch) -> None:
    db_path = tmp_path / "legacy.db"
    monkeypatch.setattr(config, "DB_PATH", db_path)
    _build_legacy_collision_db(db_path)
    db.init_db()
    settings_store.set_many({"auth.enabled": False})
    db.init_db()  # restart idempotent

    h_real, h_legacy, h_title, h_unparseable = "55" * 20, "33" * 20, "44" * 20, "99" * 20
    with db.session() as conn:
        rows = {
            r["infohash"]: dict(r)
            for r in conn.execute(
                """SELECT infohash, source_code_key, source_code_state, category_id,
                          category_name, source_scope, category_evidence
                     FROM source_items WHERE source_id=201"""
            )
        }
    # Unknown old keys remain stored verbatim, but are not trusted source evidence.
    for h in (h_legacy, h_unparseable):
        assert rows[h]["source_code_key"] == "BBB002"
        assert rows[h]["source_code_state"] not in ("source", "own")
        assert rows[h]["category_id"] is None
        assert rows[h]["category_name"] is None
        assert rows[h]["source_scope"] is None
        assert rows[h]["category_evidence"] in (None, "")
    # Reliable own evidence survives, including collision resolution from own title.
    assert rows[h_real]["source_code_key"] == "BBB-002"
    assert rows[h_real]["source_code_state"] == "own"
    assert rows[h_real]["category_id"] == "censored"
    assert rows[h_real]["category_evidence"] == "site_codes"
    assert rows[h_title]["source_code_key"] == "AAA-111"
    assert rows[h_title]["source_code_state"] == "own"
    assert rows[h_title]["category_id"] == "uncensored"
    assert rows[h_title]["source_scope"] == "uncensored"

    feed = _call("GET", "/api/feed", params={
        "source_id": 201, "preferred": "", "include_downloaded": 1, "all_versions": 1, "limit": 50,
    }).json()
    by_h = {r["infohash"]: r for r in feed["items"]}
    assert set(by_h) == {h_real, h_legacy, h_title, h_unparseable}
    for h in (h_legacy, h_unparseable):
        row = by_h[h]
        assert row["source_code_key"] == "BBB002"
        assert row["code"] is None and row["code_key"] is None
        assert row["group_key"] == f"h:{h}" and row["variants"] == 1
        assert row["category_id"] is None and row["source_scope"] is None
    assert by_h[h_legacy]["title"] == ""
    assert by_h[h_unparseable]["title"] == "Totally unrelated text"
    assert by_h[h_real]["code_key"] == "BBB-002"
    assert by_h[h_title]["code_key"] == "AAA-111"

    q = _call("GET", "/api/feed", params={
        "source_id": 201, "q": "BBB002", "preferred": "", "include_downloaded": 1, "limit": 50,
    }).json()
    assert {r["infohash"] for r in q["items"]} == {h_real}
    # Partial code-like query must not resurrect the untrusted collision row.
    q_partial = _call("GET", "/api/feed", params={
        "source_id": 201, "q": "BBB", "preferred": "", "include_downloaded": 1, "limit": 50,
    }).json()
    assert {r["infohash"] for r in q_partial["items"]} == {h_real}
    code_filter = _call("GET", "/api/feed", params={
        "source_id": 201, "code": "BBB002", "preferred": "", "include_downloaded": 1,
        "all_versions": 1, "limit": 50,
    }).json()
    assert {r["infohash"] for r in code_filter["items"]} == {h_real}
    codes_bbb = _call("GET", "/api/codes/BBB002", params={"source_id": 201}).json()
    assert {r["infohash"] for r in codes_bbb["items"]} == {h_real}
    codes_aaa = _call("GET", "/api/codes/AAA111", params={"source_id": 201}).json()
    assert {r["infohash"] for r in codes_aaa["items"]} == {h_title}
    for h in (h_legacy, h_unparseable):
        detail = _call("GET", f"/api/torrents/{h}", params={"source_id": 201}).json()
        assert detail["code"] is None and detail["code_key"] is None
        assert detail["source_code_key"] == "BBB002"
        assert detail["category_id"] is None and detail["source_scope"] is None
        assert selector.resolve_candidate(h, 201)["ok"] is False
        assert selector.version_rows("BBB002", source_id=201, exact_key="BBB002") == []
        pool = deferred._work_candidate_pool("BBB002", [201], exact=True)
        assert h not in {c["row"]["infohash"] for c in pool}

    fake = _FakeQbit([h_real, h_legacy, h_title, h_unparseable])
    monkeypatch.setattr(downloads_api, "shared_client", lambda: fake)
    ok_real = _call("POST", "/api/downloads", json={"infohash": h_real, "source_id": 201})
    assert ok_real.status_code == 200 and ok_real.json().get("already") is True, ok_real.text
    ok_title = _call("POST", "/api/downloads", json={"infohash": h_title, "source_id": 201})
    assert ok_title.status_code == 200 and ok_title.json().get("already") is True, ok_title.text
    info_before = fake.info_calls
    for h in (h_legacy, h_unparseable):
        bad = _call("POST", "/api/downloads", json={"infohash": h, "source_id": 201})
        assert bad.status_code == 409, bad.text
        assert bad.json().get("code") == "source_mismatch"
    assert fake.info_calls == info_before
    assert fake.added == []


def test_already_v2_db_correction_preserves_reliable_fields_and_is_idempotent(tmp_path, monkeypatch) -> None:
    db_path = tmp_path / "v2.db"
    monkeypatch.setattr(config, "DB_PATH", db_path)
    db.init_db()  # create full current schema/columns
    settings_store.set_many({"auth.enabled": False})
    with db.session() as conn:
        conn.execute("DELETE FROM settings WHERE key='migration.source_items_evidence_v3'")
        for marker in (
            "migration.source_items_metadata_v1",
            "migration.source_items_metadata_v2",
            "migration.source_items_legacy_global_code_v1",
            "migration.source_items_source_code_v2",
        ):
            conn.execute(
                "INSERT OR REPLACE INTO settings(key,value,updated_at) VALUES(?,?,?)",
                (marker, "1", NOW),
            )
        conn.executemany(
            "INSERT INTO sources(id,name,url,enabled,kind,params,created_at) VALUES(?,?,?,?,?,?,?)",
            [
                (201, "V2 JavDB A", "javdb://v2-a", 1, "javdb", json.dumps({"scope": "censored"}), NOW),
                (202, "V2 JavBus B", "https://v2.invalid/b", 1, "javbus", "{}", NOW),
            ],
        )

        def add_torrent(h: str, title: str, code: str, key: str, source_id: int) -> None:
            conn.execute(
                """INSERT INTO torrents(infohash,title,view_url,code,code_key,size_bytes,
                       seeders,leechers,completed,published_at,first_seen,last_seen,
                       source_id,trusted,time_kind,time_precision,time_source)
                   VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (h, title, f"https://v2.invalid/view/{h}", code, key, 4 * GIB,
                 5, 1, 1, NOW - 60, NOW - 60, NOW - 60, source_id, 1,
                 "source_published", "second", "synthetic"),
            )

        def add_item(h: str, source_id: int, *, title: str | None, vtitle: str | None,
                     key: str, state: str | None, quality: str | None,
                     category_id: str | None, category_name: str | None,
                     scope: str | None, evidence: str | None) -> None:
            conn.execute(
                """INSERT INTO source_items(source_id,infohash,source_code_key,first_at,posted_at,
                       title,url,size_bytes,magnet,version_title_raw,quality_evidence,
                       tags_state,maker_state,category_id,category_name,source_scope,
                       category_evidence,source_code_state)
                   VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (source_id, h, key, NOW - 60, NOW - 60, title, f"https://v2.invalid/view/{h}",
                 4 * GIB, f"magnet:?xt=urn:btih:{h}", vtitle, quality, 0, 0,
                 category_id, category_name, scope, evidence, state),
            )

        h_bad = "33" * 20
        h_real = "55" * 20
        h_title = "44" * 20
        h_trust = "66" * 20
        h_downgraded = "77" * 20
        add_torrent(h_bad, "BBB-002 global overwritten title", "BBB-002", "BBB002", 201)
        add_item(h_bad, 201, title=None, vtitle=None, key="BBB002", state="source",
                 quality=None, category_id="censored", category_name="有碼",
                 scope="censored", evidence="site_codes")
        add_torrent(h_real, "BBB-002 JavDB real title", "BBB-002", "BBB002", 201)
        add_item(h_real, 201, title="BBB-002 JavDB real title",
                 vtitle="BBB-002 JavDB real title", key="BBB-002", state="own",
                 quality=None, category_id="censored", category_name="有碼",
                 scope="censored", evidence="site_codes")
        add_torrent(h_title, "AAA-111 JavDB own title", "AAA-111", "AAA111", 201)
        add_item(h_title, 201, title="AAA-111 JavDB own title",
                 vtitle="AAA-111 JavDB own title", key="BBB002", state="own",
                 quality=None, category_id="uncensored", category_name="無碼",
                 scope="uncensored", evidence="site_codes")
        add_torrent(h_trust, "", "TRUST-303", "TRUST-303", 202)
        add_item(h_trust, 202, title="", vtitle="", key="TRUST-303", state="source",
                 quality='{"label":"清晰度未知"}', category_id=None,
                 category_name="JavBus API", scope=None, evidence="source")
        add_torrent(h_downgraded, "", "TRUST-404", "TRUST-404", 202)
        add_item(h_downgraded, 202, title="", vtitle="", key="TRUST-404", state="unverified",
                 quality='{"label":"清晰度未知"}', category_id=None,
                 category_name="JavBus API", scope=None, evidence="source")
        conn.executemany(
            """INSERT INTO site_codes(code_key,source_id,site_rank,site_rank_at,
                   site_rank_current,first_at,category_id,category_name)
               VALUES(?,?,?,?,?,?,?,?)""",
            [
                ("BBB002", 201, 0, NOW, 1, NOW, "censored", "有碼"),
                ("AAA111", 201, 0, NOW, 1, NOW, "uncensored", "無碼"),
            ],
        )

    db.init_db()
    with db.session() as conn:
        rows = {
            r["infohash"]: dict(r)
            for r in conn.execute(
                """SELECT infohash, source_code_key, source_code_state, category_id,
                          category_name, source_scope, category_evidence,
                          quality_evidence, url, size_bytes
                     FROM source_items"""
            )
        }
    h_bad, h_real, h_title, h_trust, h_downgraded = (
        "33" * 20, "55" * 20, "44" * 20, "66" * 20, "77" * 20,
    )
    assert rows[h_bad]["source_code_key"] == "BBB002"
    assert rows[h_bad]["source_code_state"] not in ("source", "own")
    assert rows[h_bad]["category_id"] is None and rows[h_bad]["category_evidence"] in (None, "")
    assert rows[h_real]["source_code_state"] == "own"
    assert rows[h_real]["category_id"] == "censored"
    assert rows[h_real]["category_evidence"] == "site_codes"
    assert rows[h_title]["source_code_state"] == "own"
    assert rows[h_title]["source_code_key"] == "AAA-111"
    assert rows[h_title]["category_id"] == "uncensored"
    for h in (h_trust, h_downgraded):
        assert rows[h]["source_code_state"] == "source"
        assert rows[h]["source_code_key"] == ("TRUST-303" if h == h_trust else "TRUST-404")
        assert rows[h]["category_name"] == "JavBus API"
        assert rows[h]["category_evidence"] == "source"
        assert rows[h]["quality_evidence"] == '{"label":"清晰度未知"}'
        assert rows[h]["url"] == f"https://v2.invalid/view/{h}"
        assert rows[h]["size_bytes"] == 4 * GIB

    before = json.dumps(rows, sort_keys=True, ensure_ascii=False)
    db.init_db()
    with db.session() as conn:
        again = {
            r["infohash"]: dict(r)
            for r in conn.execute(
                """SELECT infohash, source_code_key, source_code_state, category_id,
                          category_name, source_scope, category_evidence,
                          quality_evidence, url, size_bytes
                     FROM source_items"""
            )
        }
    assert json.dumps(again, sort_keys=True, ensure_ascii=False) == before

    for h, code in ((h_trust, "TRUST-303"), (h_downgraded, "TRUST-404")):
        resolved = selector.resolve_candidate(h, 202)
        assert resolved["ok"] is True, resolved
        assert resolved["code_key"] == code
        codes = _call("GET", f"/api/codes/{code.replace('-', '')}", params={"source_id": 202})
        assert codes.status_code == 200, codes.text
        assert {r["infohash"] for r in codes.json()["items"]} == {h}
    bad_feed = _call("GET", "/api/feed", params={
        "source_id": 201, "preferred": "", "include_downloaded": 1, "all_versions": 1, "limit": 50,
    }).json()
    bad_row = next(r for r in bad_feed["items"] if r["infohash"] == h_bad)
    assert bad_row["code"] is None and bad_row["code_key"] is None
    assert bad_row["category_id"] is None and bad_row["source_scope"] is None
