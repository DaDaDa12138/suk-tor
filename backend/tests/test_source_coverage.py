"""Source coverage: units stay separate and the preferred/all/excluded views
are real server-side filters on the same snapshot."""
from __future__ import annotations

import asyncio
import uuid

import httpx

from app import db, identity, repo, repo_list, sources
from app.main import app

GIB = 1024 ** 3


def _source() -> int:
    suffix = uuid.uuid4().hex
    src = sources.save_source({
        "name": f"Coverage fixture {suffix}",
        "kind": "nyaa",
        "url": f"https://example.invalid/{suffix}/rss",
    })
    return int(src["id"])


def _hash() -> str:
    return uuid.uuid4().hex + "00000000"


def _item(infohash: str, code: str, size: int, *, seeders: int = 0, known: bool = True,
          conflict: int = 0) -> dict:
    return {
        "infohash": infohash,
        "title": f"{code} Synthetic",
        "code": code,
        "code_key": code,
        "size_bytes": size,
        "seeders": seeders,
        "leechers": 0,
        "completed": 0,
        "seeders_known": known,
        "size_conflict": conflict,
        "magnet": f"magnet:?xt=urn:btih:{infohash}",
        "view_url": f"https://example.invalid/view/{infohash}",
    }


def test_source_coverage_units_and_preferred_views() -> None:
    sid = _source()
    h1, h2, h3, h4 = _hash(), _hash(), _hash(), _hash()
    tag = uuid.uuid4().hex[:6]
    repo.upsert_items([
        _item(h1, f"AB{tag}-001", 8 * GIB, known=False),
        _item(h2, f"AB{tag}-001", 12 * GIB, seeders=3),
        _item(h3, f"CD{tag}-002", 4 * GIB, seeders=1, conflict=1),
        _item(h4, f"EF{tag}-003", 2 * GIB, seeders=5),
    ], source_id=sid)

    cov = repo_list.source_coverage(sid)
    assert cov["relations"] == 4
    assert cov["distinct_hashes"] == 4
    assert cov["groups"] == 3
    assert cov["size"] == {"conflict": 1, "unknown": 0, "out_of_range": 1, "in_range": 2}
    assert cov["availability"] == {"unknown": 1, "known": 3}
    # Views count work groups (folded cards), not source relations.
    assert cov["views"]["default"] == 3
    assert cov["views"]["total"] == 3
    assert cov["views"]["preferred"] == 2
    assert cov["views"]["excluded"] == 1
    assert cov["views"]["preferred"] + cov["views"]["excluded"] == cov["views"]["total"]

    cov_all = repo_list.source_coverage(sid, preferred="all")
    assert cov_all["views"]["total"] == 3
    cov_pref = repo_list.source_coverage(sid, preferred="preferred")
    assert cov_pref["views"]["preferred"] == 2
    cov_excl = repo_list.source_coverage(sid, preferred="excluded")
    assert cov_excl["views"]["excluded"] == 1


def test_coverage_api_selects_requested_view() -> None:
    sid = _source()
    h1, h2, h3 = _hash(), _hash(), _hash()
    code = f"GH{uuid.uuid4().hex[:6]}-001"
    code2 = f"GH{uuid.uuid4().hex[:6]}-002"
    repo.upsert_items([
        _item(h1, code, 8 * GIB, known=False),
        _item(h2, code, 12 * GIB, seeders=3),
        _item(h3, code2, 12 * GIB, seeders=1),
    ], source_id=sid)

    async def get(path: str) -> dict:
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://suk.test") as client:
            r = await client.get(path)
            assert r.status_code == 200, r.text
            return r.json()

    data = asyncio.run(get(f"/api/sources/{sid}/coverage?preferred=preferred"))
    assert data["relations"] == 3
    assert data["groups"] == 2
    assert data["views"]["selected"] == data["views"]["preferred"] == 1
    assert data["filters"]["preferred"] == "preferred"

    data = asyncio.run(get(f"/api/sources/{sid}/coverage?preferred=excluded"))
    assert data["views"]["selected"] == data["views"]["excluded"] == 1
    assert data["filters"]["preferred"] == "excluded"

    data = asyncio.run(get(f"/api/sources/{sid}/coverage?preferred=all&include_downloaded=false"))
    assert data["views"]["selected"] == data["views"]["total"] == 2
    assert data["views"]["preferred"] + data["views"]["excluded"] == data["views"]["total"]
    assert data["filters"]["include_downloaded"] is False
    assert "with_downloaded" in data["views"]
    assert "funnel" in data
    assert data["views_consistent"] is True
    assert data["as_of"] > 0
    assert len(data["query_signature"]) == 16

    data = asyncio.run(get(f"/api/sources/{sid}/coverage?days=7&window_anchor=123"))
    assert data["filters"]["window_anchor"] == 123


def test_code_versions_accept_hyphenated_code_key() -> None:
    """The versions modal sends the stored code_key (e.g. ABF-409) verbatim."""
    sid = _source()
    infohash = _hash()
    repo.upsert_items([_item(infohash, "ABF-409", 6 * GIB, seeders=3)], source_id=sid)

    async def run() -> httpx.Response:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://suk.test") as client:
            return await client.get("/api/codes/ABF-409")

    resp = asyncio.run(run())
    assert resp.status_code == 200
    assert resp.json()["code"] == "ABF-409"
    assert [row["infohash"] for row in resp.json()["items"]] == [infohash]


def test_coverage_identity_alias_and_explicit_false_echo() -> None:
    """A verified alias folds only the logical-group unit; raw groups stay raw.
    Explicit false filters must be echoed, not dropped as falsy."""
    sid = _source()
    h1, h2 = _hash(), _hash()
    tag = uuid.uuid4().hex[:6]
    code = f"AL{tag}-679"
    code_norm = f"AL{tag}679"
    repo.upsert_items([
        _item(h1, code, 8 * GIB, seeders=2),
        {**_item(h2, code, 8 * GIB, seeders=1), "code_key": code_norm},
    ], source_id=sid)

    cov = repo_list.source_coverage(sid, include_downloaded=False)
    assert cov["groups"] == 2
    assert cov["logical_groups"] == 1
    assert cov["verified_alias_groups"] == 1
    assert cov["filters"]["include_downloaded"] is False
    assert cov["views"]["total"] == 2
    assert cov["views"]["all"] == 2


def test_search_expands_only_verified_alias() -> None:
    sid = _source()
    h1, h2 = _hash(), _hash()
    tag = uuid.uuid4().hex[:6]
    code = f"SR{tag}-679"
    code_norm = f"SR{tag}679"
    repo.upsert_items([
        _item(h1, code, 8 * GIB, seeders=2),
        {**_item(h2, code, 8 * GIB, seeders=1), "code_key": code_norm},
    ], source_id=sid)
    rows, total = repo_list.list_torrents(
        source_id=sid, query=code_norm, count_only=False, limit=20
    )
    assert total == 2
    assert {row["infohash"] for row in rows} == {h1, h2}

    async def get_feed() -> dict:
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://suk.test") as client:
            r = await client.get(f"/api/feed?source_id={sid}&q={code_norm}&limit=10")
            assert r.status_code == 200, r.text
            return r.json()

    feed = asyncio.run(get_feed())
    assert feed["total"] == 2
    assert feed["as_of"] > 0
    assert feed["data_version"] >= 0
    assert len(feed["query_signature"]) == 16
    assert {row["identity"]["status"] for row in feed["items"]} == {"verified"}
    assert {frozenset(row["identity"]["keys"]) for row in feed["items"]} == {frozenset([code, code_norm])}

    # An ambiguous group must not silently pick a candidate.
    h3 = _hash()
    repo.upsert_items([
        {**_item(h3, f"SR{tag}-680", 8 * GIB, seeders=1), "code_key": code_norm},
    ], source_id=sid)
    resolved = identity.resolve_alias(code_norm)
    assert resolved["status"] == "ambiguous"
    rows, total = repo_list.list_torrents(
        source_id=sid, query=code_norm, count_only=False, limit=20
    )
    # Ambiguous identity must not expand to the other variant; only rows with
    # the exact requested key are returned.
    # The group is still returned once (one representative), but the other
    # variant h1 must not be pulled in.
    assert total == 1
    assert {row["infohash"] for row in rows} == {h2}
    feed2 = asyncio.run(get_feed())
    assert feed2["total"] == 1
    assert feed2["items"][0]["identity"]["status"] == "ambiguous"


def test_versions_and_live_accept_verified_alias() -> None:
    sid = _source()
    h1, h2 = _hash(), _hash()
    tag = uuid.uuid4().hex[:6]
    code = f"AL{tag}-679"
    code_norm = f"AL{tag}679"
    repo.upsert_items([
        _item(h1, code, 8 * GIB, seeders=2),
        {**_item(h2, code, 8 * GIB, seeders=1), "code_key": code_norm},
    ], source_id=sid)

    async def get(path: str) -> dict:
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://suk.test") as client:
            r = await client.get(path)
            assert r.status_code == 200, r.text
            return r.json()

    data = asyncio.run(get(f"/api/codes/{code}?source_id={sid}"))
    assert data["identity"]["status"] == "verified"
    assert {row["infohash"] for row in data["items"]} == {h1, h2}


def test_javbus_decimal_size_evidence_is_repaired_but_other_sources_are_not() -> None:
    """Legacy JavBus decimal size evidence is repaired only when the same raw
    text still equals the stored decimal bytes; a genuine conflict elsewhere is
    left untouched."""
    with db.session() as conn:
        sid = int(conn.execute(
            "INSERT INTO sources(name,url,enabled,kind,params,created_at) VALUES(?,?,?,?,?,?)",
            ("JavBus legacy fixture", "https://example.invalid/javbus", 1, "javbus", "{}", 0),
        ).lastrowid)
    h1 = _hash()
    code = f"JB{uuid.uuid4().hex[:6]}-001"
    item = _item(h1, code, 6_350_000_000, seeders=0, known=False, conflict=1)
    item["size_raw"] = "6.35GB"
    repo.upsert_items([item], source_id=sid)

    with db.session() as conn:
        before = conn.execute(
            "SELECT size_bytes, size_conflict FROM source_items WHERE source_id=? AND infohash=?",
            (sid, h1),
        ).fetchone()
        assert before["size_bytes"] == 6_350_000_000
        assert before["size_conflict"] == 1
        repaired = db._migrate_javbus_size_evidence(conn)
        after = conn.execute(
            "SELECT size_bytes, size_conflict FROM source_items WHERE source_id=? AND infohash=?",
            (sid, h1),
        ).fetchone()
        assert repaired >= 1
        assert after["size_bytes"] == int(round(6.35 * 1024 ** 3))
        assert after["size_conflict"] == 0
        torrent = conn.execute(
            "SELECT size_bytes FROM torrents WHERE infohash=?", (h1,)
        ).fetchone()
        assert torrent["size_bytes"] == int(round(6.35 * 1024 ** 3))


def test_coverage_api_rejects_invalid_filters() -> None:
    sid = _source()

    async def status(path: str) -> int:
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://suk.test") as client:
            r = await client.get(path)
            return r.status_code

    paths = [
        f"/api/sources/{sid}/coverage?preferred=maybe",
        f"/api/sources/{sid}/coverage?sort=bogus",
        f"/api/sources/{sid}/coverage?cover=maybe",
        f"/api/sources/{sid}/coverage?min_size=10&max_size=5",
        f"/api/sources/{sid}/coverage?min_rating=5&max_rating=1",
        f"/api/sources/{sid}/coverage?min_seeders=-1",
    ]
    for path in paths:
        assert asyncio.run(status(path)) in (400, 422), path


def test_search_matches_raw_hyphenated_code_key() -> None:
    sid = _source()
    h1 = _hash()
    tag = uuid.uuid4().hex[:6]
    code = f"EX{tag}-123"
    repo.upsert_items([_item(h1, code, 8 * GIB, seeders=1)], source_id=sid)
    assert identity.resolve_alias(code)["status"] == "unresolved"
    for query in (code, code.replace("-", "")):
        rows, total = repo_list.list_torrents(source_id=sid, query=query, count_only=False, limit=20)
        assert total == 1, query
        assert rows[0]["infohash"] == h1


def test_javbus_evidence_v1_preserves_conflicts_and_repairs_clean_rows() -> None:
    from datetime import datetime
    from zoneinfo import ZoneInfo

    suffix = uuid.uuid4().hex
    sid = int(sources.save_source({
        "name": f"JavBus evidence fixture {suffix}",
        "kind": "javbus",
        "url": f"https://example.invalid/{suffix}/javbus",
    }, allow_formal=True)["id"])
    h_conflict, h_clean = _hash(), _hash()
    binary = int(round(4.61 * 1024 ** 3))
    expected = int(datetime(2026, 12, 18, 0, 0, tzinfo=ZoneInfo("Asia/Shanghai")).timestamp())
    with db.session() as conn:
        conn.execute("DELETE FROM settings WHERE key='migration.javbus_evidence_v1'")
        for h, first_at, posted_at, kind, prec, src, conflict, raw in (
            (h_conflict, 111, 1798075859, "source_published", "day",
             "javbus_share_date", 1, "2026-12-17"),
            (h_clean, 222, 999, "source_published", "second",
             "legacy_source", 0, "2026-12-18"),
        ):
            conn.execute(
                """INSERT INTO source_items(source_id, infohash, first_at, posted_at, title, url,
                        time_kind, time_precision, time_source, size_bytes, magnet, version_tags,
                        work_title, version_title_raw, quality_evidence, quality_conflict,
                        time_conflict, size_raw, time_raw, size_conflict)
                   VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (sid, h, first_at, posted_at, "Synthetic", "https://example.invalid/v",
                 kind, prec, src, binary, "magnet:?xt=urn:btih:" + h,
                 "", "Synthetic", "Synthetic", "{}", 0, conflict, "4.61GB", raw, 1),
            )
        db._migrate_javbus_evidence_v1(conn)
    with db.session() as conn:
        conflict = dict(conn.execute(
            "SELECT first_at, posted_at, time_conflict, time_raw, size_bytes, size_raw, size_conflict "
            "FROM source_items WHERE source_id=? AND infohash=?", (sid, h_conflict),
        ).fetchone())
        clean = dict(conn.execute(
            "SELECT first_at, posted_at, time_kind, time_precision, time_source, time_conflict, time_raw "
            "FROM source_items WHERE source_id=? AND infohash=?", (sid, h_clean),
        ).fetchone())
        marker = conn.execute("SELECT value FROM settings WHERE key='migration.javbus_evidence_v1'").fetchone()
        assert marker["value"] == "time=1,size=0"
    # Recorded conflict and raw evidence are preserved; no bulk guessing/clearing.
    assert conflict == {
        "first_at": 111, "posted_at": 1798075859, "time_conflict": 1,
        "time_raw": "2026-12-17", "size_bytes": binary, "size_raw": "4.61GB",
        "size_conflict": 1,
    }
    # A clean single-raw row restores derived time metadata only; first_at and raw stay.
    assert clean == {
        "first_at": 222, "posted_at": expected, "time_kind": "source_published",
        "time_precision": "day", "time_source": "javbus_share_date",
        "time_conflict": 0, "time_raw": "2026-12-18",
    }
    with db.session() as conn:
        db._migrate_javbus_evidence_v1(conn)
        again = conn.execute(
            "SELECT first_at, posted_at, time_conflict, size_conflict FROM source_items "
            "WHERE source_id=? AND infohash=?", (sid, h_conflict),
        ).fetchone()
        assert dict(again) == {"first_at": 111, "posted_at": 1798075859,
                               "time_conflict": 1, "size_conflict": 1}


def test_source_code_key_survives_another_source_projection() -> None:
    """The source-local key is the source's own evidence; the global torrent key
    may change when another source updates it."""
    sid_a = _source()
    sid_b = _source()
    h = _hash()
    tag = uuid.uuid4().hex[:6]
    code = f"PR{tag}-001"
    code_norm = f"PR{tag}001"
    repo.upsert_items([_item(h, code, 8 * GIB, seeders=1)], source_id=sid_a)
    repo.upsert_items(
        [{**_item(h, code_norm, 8 * GIB, seeders=2), "code_key": code_norm}],
        source_id=sid_b,
    )
    with db.session() as conn:
        a = conn.execute(
            "SELECT source_code_key FROM source_items WHERE source_id=? AND infohash=?",
            (sid_a, h),
        ).fetchone()
        t = conn.execute("SELECT code_key FROM torrents WHERE infohash=?", (h,)).fetchone()
    assert a["source_code_key"] == code
    assert t["code_key"] == code_norm
    cov = repo_list.source_coverage(sid_a, include_downloaded=True)
    assert cov["source_groups"] == 1
    assert cov["groups"] == 1
    assert cov["projection_changed_relations"] == 1
    assert cov["identity"]["projection_changed_relations"] == 1


def test_source_coverage_uses_one_snapshot_under_concurrent_writer(monkeypatch) -> None:
    """A commit after the coverage aggregate starts must not leak into the view
    counts from the same response; the next request sees it."""
    import threading

    sid = _source()
    h1 = _hash()
    code = f"SN{uuid.uuid4().hex[:6]}-001"
    repo.upsert_items([_item(h1, code, 8 * GIB, seeders=1)], source_id=sid)
    h2 = _hash()
    original = repo_list.list_torrents
    fired = {"done": False}

    def wrapper(*args, **kwargs):
        if not fired["done"]:
            fired["done"] = True

            def write():
                repo.upsert_items([_item(h2, f"SN{uuid.uuid4().hex[:6]}-002", 8 * GIB, seeders=2)], source_id=sid)

            t = threading.Thread(target=write)
            t.start()
            t.join()
        return original(*args, **kwargs)

    monkeypatch.setattr(repo_list, "list_torrents", wrapper)
    cov = repo_list.source_coverage(sid, include_downloaded=True)
    assert fired["done"]
    assert cov["relations"] == 1
    assert cov["views"]["total"] == 1
    assert cov["views"]["with_downloaded"] == 1
    monkeypatch.setattr(repo_list, "list_torrents", original)
    cov2 = repo_list.source_coverage(sid, include_downloaded=True)
    assert cov2["relations"] == 2
    assert cov2["views"]["total"] == 2


def test_javbus_size_repair_does_not_rewrite_another_javbus_primary_source() -> None:
    """A repair is scoped to the exact source_id; a second JavBus source that
    happens to own the global torrent row keeps its own evidence."""
    import json
    suffix = uuid.uuid4().hex
    sid_a = int(sources.save_source({
        "name": f"JavBus repair A {suffix}", "kind": "javbus",
        "url": f"https://example.invalid/{suffix}/a",
    }, allow_formal=True)["id"])
    sid_b = int(sources.save_source({
        "name": f"JavBus repair B {suffix}", "kind": "javbus",
        "url": f"https://example.invalid/{suffix}/b",
    }, allow_formal=True)["id"])
    h = _hash()
    decimal = 6_350_000_000
    binary = int(round(6.35 * 1024 ** 3))
    with db.session() as conn:
        conn.execute(
            """INSERT INTO torrents(infohash,title,view_url,published_at,first_seen,last_seen,source_id,size_bytes)
               VALUES(?,?,?,?,?,?,?,?)""",
            (h, "Synthetic", "https://example.invalid/v", 1, 1, 1, sid_b, decimal),
        )
        for sid, conflict in ((sid_a, 1), (sid_b, 0)):
            conn.execute(
                """INSERT INTO source_items(source_id,infohash,title,url,size_bytes,size_raw,
                        size_conflict,version_title_raw)
                   VALUES(?,?,?,?,?,?,?,?)""",
                (sid, h, "Synthetic", "https://example.invalid/v", decimal,
                 "6.35GB", conflict, "Synthetic"),
            )
        repaired = db._migrate_javbus_size_evidence(conn)
        assert repaired == 1
        a = conn.execute(
            "SELECT size_bytes,size_conflict FROM source_items WHERE source_id=? AND infohash=?",
            (sid_a, h),
        ).fetchone()
        b = conn.execute(
            "SELECT size_bytes,size_conflict FROM source_items WHERE source_id=? AND infohash=?",
            (sid_b, h),
        ).fetchone()
        torrent = conn.execute(
            "SELECT size_bytes,source_id FROM torrents WHERE infohash=?", (h,)
        ).fetchone()
        assert a["size_bytes"] == binary and a["size_conflict"] == 0
        assert b["size_bytes"] == decimal and b["size_conflict"] == 0
        assert torrent["size_bytes"] == decimal and torrent["source_id"] == sid_b
        event = conn.execute(
            "SELECT detail FROM audit_events WHERE action='javbus.size.repair' ORDER BY id DESC LIMIT 1"
        ).fetchone()
        detail = json.loads(event["detail"])
        assert detail["scope"] == "exact source_id only"
        assert detail["revision"] == "javbus_size_binary_v1"
        assert detail["samples"][0]["before"] == decimal


def test_javbus_share_day_is_stable_across_refresh_rounds() -> None:
    from datetime import datetime
    from zoneinfo import ZoneInfo

    suffix = uuid.uuid4().hex
    sid = int(sources.save_source({
        "name": f"JavBus share fixture {suffix}",
        "kind": "javbus",
        "url": f"https://example.invalid/{suffix}/javbus",
    }, allow_formal=True)["id"])
    h = _hash()
    share = int(datetime(2026, 10, 6, 0, 0, tzinfo=ZoneInfo("Asia/Shanghai")).timestamp())
    item = {
        **_item(h, "START-679", 8 * GIB, known=False),
        "torrent_posted_at": 0,
        "source_published_at": share,
        "time_kind": "source_published",
        "time_precision": "day",
        "time_source": "javbus_share_date",
        "time_raw": "2026-10-06",
    }
    repo.upsert_items([item], source_id=sid)
    repo.upsert_items([item], source_id=sid)
    with db.session() as conn:
        si = dict(conn.execute(
            "SELECT posted_at, time_kind, time_precision, time_source, time_conflict, time_raw "
            "FROM source_items WHERE source_id=? AND infohash=?", (sid, h)).fetchone())
    assert si == {
        "posted_at": share, "time_kind": "source_published", "time_precision": "day",
        "time_source": "javbus_share_date", "time_conflict": 0, "time_raw": "2026-10-06",
    }
    # A changed share day is a genuine conflict: keep the first observation,
    # mark the conflict, and retain both raw values instead of overwriting.
    repo.upsert_items([{**item, "source_published_at": share + 86400,
                        "time_raw": "2026-10-07"}], source_id=sid)
    with db.session() as conn:
        si = dict(conn.execute(
            "SELECT posted_at, time_conflict, time_raw FROM source_items "
            "WHERE source_id=? AND infohash=?", (sid, h)).fetchone())
    assert si["posted_at"] == share
    assert si["time_conflict"] == 1
    assert "2026-10-06" in si["time_raw"] and "2026-10-07" in si["time_raw"] and "|" in si["time_raw"]


def test_javbus_legacy_marker_audit_is_recovered_once() -> None:
    import json

    with db.session() as conn:
        conn.execute("DELETE FROM settings WHERE key='migration.javbus_evidence_v1'")
        conn.execute("DELETE FROM audit_events WHERE action='javbus.evidence.repair'")
        conn.execute("INSERT OR REPLACE INTO settings(key, value, updated_at) VALUES(?,?,?)",
                     ("migration.javbus_evidence_v1", "time=3,size=2", 1))
    with db.session() as conn:
        db._migrate_javbus_evidence_v1(conn)
    with db.session() as conn:
        rows = conn.execute(
            "SELECT result, detail FROM audit_events WHERE action='javbus.evidence.repair'"
        ).fetchall()
    assert len(rows) == 1
    assert rows[0]["result"] == "time=3,size=2"
    detail = json.loads(rows[0]["detail"])
    assert detail["repaired_time"] == 3 and detail["repaired_size"] == 2
    assert detail["audit_recovered_from_marker"] is True and detail["samples"] == []
    # Second init does not duplicate the recovered audit record.
    with db.session() as conn:
        db._migrate_javbus_evidence_v1(conn)
        count = conn.execute(
            "SELECT COUNT(*) FROM audit_events WHERE action='javbus.evidence.repair'"
        ).fetchone()[0]
    assert count == 1
