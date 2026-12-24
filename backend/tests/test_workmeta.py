"""JavBus work metadata: field inventory, stable properties, tri-state flags,
metadata-only rows, local property filters and source isolation."""
from __future__ import annotations

import json
import uuid
from pathlib import Path

import pytest

from app import db, repo, repo_list, sites_javbus, workmeta

GIB = 1024 ** 3


def _cleanup_fixture_sources() -> None:
    with db.session() as conn:
        ids = [r["id"] for r in conn.execute(
            "SELECT id FROM sources WHERE name LIKE 'JavBus work fixture %'"
        )]
        for sid in ids:
            hashes = [r["infohash"] for r in conn.execute(
                "SELECT infohash FROM source_items WHERE source_id=?", (sid,)
            )]
            for table in ("source_work_fields", "source_work_relations", "source_work_tags",
                          "source_work_versions", "source_work_properties", "source_properties",
                          "source_works"):
                conn.execute(f"DELETE FROM {table} WHERE source_id=?", (sid,))
            conn.execute("DELETE FROM source_items WHERE source_id=?", (sid,))
            if hashes:
                marks = ",".join("?" for _ in hashes)
                conn.execute(f"DELETE FROM torrents WHERE infohash IN ({marks})", hashes)
            conn.execute("DELETE FROM sources WHERE id=?", (sid,))


@pytest.fixture(autouse=True)
def _workmeta_isolation():
    _cleanup_fixture_sources()
    yield
    _cleanup_fixture_sources()


def _source() -> int:
    suffix = uuid.uuid4().hex
    with db.session() as conn:
        return int(conn.execute(
            "INSERT INTO sources(name,url,enabled,kind,params,created_at) VALUES(?,?,?,?,?,?)",
            (f"JavBus work fixture {suffix}", f"https://example.invalid/{suffix}", 1,
             "javbus", "{}", 0),
        ).lastrowid)


def _hash() -> str:
    return uuid.uuid4().hex + "00000000"


def _item(h: str, code: str, *, size: int = 8 * GIB, magnet_id: str = "",
          is_hd=None, has_subtitle=None) -> dict:
    return {
        "infohash": h, "title": f"{code} Synthetic", "code": code, "code_key": code,
        "size_bytes": size, "seeders": 0, "leechers": 0, "completed": 0,
        "seeders_known": False, "magnet": f"magnet:?xt=urn:btih:{h}",
        "view_url": f"https://example.invalid/view/{h}", "version_tags": [],
        "version_title_raw": f"{code}-V1", "magnet_id": magnet_id,
        "is_hd": is_hd, "has_subtitle": has_subtitle,
    }


def _detail(mid: str, title: str) -> dict:
    return {
        "id": mid, "title": title, "img": "https://example.invalid/cover.jpg",
        "date": "2026-01-02", "videoLength": 123,
        "director": {"id": "d1", "name": "Director A"},
        "producer": "Producer B", "publisher": {"id": "p1", "name": "Publisher C"},
        "series": {"id": "s1", "name": "Series D"},
        "genres": [{"id": "g1", "name": "Genre E"}, "Legacy Genre"],
        "stars": [{"id": "st1", "name": "Performer F"}],
        "imageSize": {"width": 800, "height": 538},
        "samples": [{"id": "x1", "thumbnail": "https://example.invalid/t.jpg",
                     "src": "https://example.invalid/s.jpg", "alt": "sample"}],
        "similarMovies": [{"id": "TARGET-002", "title": "Target", "img": None}],
        "gid": "internal-gid", "uc": "internal-uc",
    }


def test_javbus_field_inventory_covers_all_public_routes() -> None:
    path = Path(__file__).resolve().parents[1] / "app" / "javbus_field_inventory.json"
    data = json.loads(path.read_text())
    assert data["contract"] == "javbus_public_api"
    assert len(data["routes"]) == 5
    assert {r["route"] for r in data["routes"]} == {
        "GET /api/movies", "GET /api/movies/search", "GET /api/movies/{id}",
        "GET /api/magnets/{movieId}", "GET /api/stars/{id}",
    }
    assert [r["route"] for r in data["routes"] if r["status"] == "excluded"] == [
        "GET /api/stars/{id}"
    ]
    caps = {c["route"]: c for c in workmeta.CAPABILITIES}
    for route in data["routes"]:
        assert caps[route["route"]]["status"] == route["status"]
        assert route["fields"], route["route"]
        for field in route["fields"]:
            assert set(data["field_keys"]) <= set(field), field
            assert field["policy"] in data["dispositions"], field
    assert data["work_fields"] == list(workmeta.WORK_FIELDS)
    # Internal indices and person profiles are never storage-backed.
    by_name = {(r["route"], f["field"]): f for r in data["routes"] for f in r["fields"]}
    assert by_name[("GET /api/movies/{id}", "gid")]["policy"] == "excluded"
    assert by_name[("GET /api/movies/{id}", "uc")]["policy"] == "excluded"
    assert by_name[("GET /api/stars/{id}", "bust")]["policy"] == "excluded"


def test_work_meta_builds_stable_properties_and_tri_state_evidence() -> None:
    movie = {"id": "WORK-001", "title": "List title", "date": "2026-01-02",
             "tags": ["Tag A"], "img": "https://example.invalid/list.jpg"}
    detail = _detail("WORK-001", "Detail title")
    work = sites_javbus._work_meta(movie, detail)
    assert work["work_key"] == "WORK-001"
    assert work["title"] == "Detail title"
    assert work["release_date"] == "2026-01-02"
    assert work["duration_min"] == 123 and work["duration_status"] == "valid"
    assert work["cover_status"] == "reference_only"
    assert work["cover_width"] == 800 and work["cover_height"] == 538
    assert work["sample_count"] == 1
    props = {(p["role"], p["property_id"], p["name"], p["legacy"]) for p in work["properties"]}
    assert ("director", "d1", "Director A", False) in props
    assert ("producer", "", "Producer B", True) in props
    assert ("publisher", "p1", "Publisher C", False) in props
    assert ("series", "s1", "Series D", False) in props
    assert ("genre", "g1", "Genre E", False) in props
    assert ("genre", "", "Legacy Genre", True) in props
    assert ("star", "st1", "Performer F", False) in props
    assert work["similar"] == ["TARGET-002"]
    assert work["fields"]["gid_uc"]["status"] == "excluded"
    assert work["fields"]["star_profile"]["status"] == "excluded"
    assert work["fields"]["samples"]["status"] == "excluded"
    assert work["fields"]["img"]["status"] == "valid"

    h = _hash()
    item = sites_javbus._work_item(
        movie, detail,
        {"id": "m-1", "link": f"magnet:?xt=urn:btih:{h}", "title": "V1",
         "size": "8GB", "numberSize": 8 * GIB, "shareDate": "2026-01-03 04:05:06",
         "isHD": False, "hasSubtitle": False},
    )
    assert item is not None
    assert item["magnet_id"] == "m-1"
    assert item["is_hd"] == 0 and item["has_subtitle"] == 0
    unknown = sites_javbus._work_item(
        movie, detail,
        {"link": f"magnet:?xt=urn:btih:{_hash()}", "title": "V2", "size": "8GB"},
    )
    assert unknown is not None
    assert unknown["is_hd"] is None and unknown["has_subtitle"] is None


def test_workmeta_persists_metadata_only_and_local_property_filter() -> None:
    sid = _source()
    h = _hash()
    target = sites_javbus._work_meta(
        {"id": "TARGET-002", "title": "Target work", "date": "2026-01-01"},
        {"id": "TARGET-002", "title": "Target work", "date": "2026-01-01"},
    )
    main = sites_javbus._work_meta(
        {"id": "WORK-001", "title": "Main work", "date": "2026-01-02", "tags": ["Tag A"]},
        _detail("WORK-001", "Main work"),
    )
    main["hashes"] = [h]
    repo.upsert_items([_item(h, "WORK-001", magnet_id="m-1", is_hd=1, has_subtitle=0)], source_id=sid)
    stats = repo.upsert_javbus_works(sid, [main, target])
    assert stats["works_new"] == 2
    assert stats["work_versions_linked"] == 1
    assert stats["work_metadata_only"] == 1
    assert stats["work_relations_local"] == 1

    with db.session() as conn:
        assert conn.execute("SELECT COUNT(*) FROM source_works WHERE source_id=?", (sid,)).fetchone()[0] == 2
        assert conn.execute("SELECT COUNT(*) FROM source_work_versions WHERE source_id=?", (sid,)).fetchone()[0] == 1
        assert conn.execute("SELECT COUNT(*) FROM torrents WHERE infohash=?", (h,)).fetchone()[0] == 1
        item = conn.execute(
            "SELECT magnet_id,is_hd,has_subtitle FROM source_items WHERE source_id=? AND infohash=?",
            (sid, h),
        ).fetchone()
        assert dict(item) == {"magnet_id": "m-1", "is_hd": 1, "has_subtitle": 0}

    only = repo_list.list_source_works(sid, metadata_only=True)
    assert only["total"] == 1
    assert only["items"][0]["work_id"] == "TARGET-002"
    assert only["items"][0]["metadata_only"] is True

    hit_items, hit_total = repo_list.list_torrents(
        source_id=sid, work_prop="genre:g1", work_prop_mode="all", limit=20
    )
    assert hit_total == 1
    assert hit_items[0]["work"]["work_id"] == "WORK-001"
    assert hit_items[0]["work"]["properties"]
    assert hit_items[0]["work"]["similar"] == ["TARGET-002"]
    miss_items, miss_total = repo_list.list_torrents(
        source_id=sid, work_prop="genre:nope", limit=20
    )
    assert miss_total == 0 and miss_items == []

    cov = repo_list.source_coverage(sid)
    assert cov["metadata"]["works"] == 2
    assert cov["metadata"]["metadata_only"] == 1
    assert cov["metadata"]["with_versions"] == 1
    assert cov["metadata"]["fields"]["title"]["valid"] == 2
    assert cov["metadata"]["properties"]["genre"] == 1
    assert cov["relations"] == 1


def test_workmeta_api_exposes_capabilities_metadata_only_and_property_filter() -> None:
    import asyncio
    import httpx
    from app.main import app

    sid = _source()
    h = _hash()
    target = sites_javbus._work_meta(
        {"id": "TARGET-002", "title": "Target work", "date": "2026-01-01"},
        {"id": "TARGET-002", "title": "Target work", "date": "2026-01-01"},
    )
    main = sites_javbus._work_meta(
        {"id": "WORK-001", "title": "Main work", "date": "2026-01-02"},
        _detail("WORK-001", "Main work"),
    )
    main["hashes"] = [h]
    repo.upsert_items([_item(h, "WORK-001")], source_id=sid)
    repo.upsert_javbus_works(sid, [main, target])

    async def get(path: str) -> httpx.Response:
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),
                                     base_url="http://suk.test") as client:
            return await client.get(path)

    works = asyncio.run(get(f"/api/sources/{sid}/works?metadata_only=true"))
    assert works.status_code == 200, works.text
    body = works.json()
    assert body["total"] == 1
    assert body["items"][0]["work_id"] == "TARGET-002"
    assert body["items"][0]["metadata_only"] is True
    assert body["items"][0]["fields"]["title"]["status"] == "valid"
    assert "capabilities" in body and len(body["capabilities"]) == 5

    feed = asyncio.run(get(f"/api/feed?source_id={sid}&work_prop=genre:g1&limit=20"))
    assert feed.status_code == 200, feed.text
    payload = feed.json()
    assert payload["total"] == 1
    assert payload["items"][0]["work"]["work_id"] == "WORK-001"
    assert payload["items"][0]["work"]["similar"] == ["TARGET-002"]

    bad = asyncio.run(get(f"/api/feed?source_id={sid}&work_prop=bad:token"))
    assert bad.status_code == 400

    # A valid property token without a source cannot be evaluated: fail closed
    # (empty result), never bind parameters to a predicate that was dropped.
    no_source = asyncio.run(get("/api/feed?work_prop=genre:g1&limit=20"))
    assert no_source.status_code == 200, no_source.text
    assert no_source.json()["total"] == 0
    assert no_source.json()["items"] == []

    cov = asyncio.run(get(f"/api/sources/{sid}/coverage?work_prop=genre:g1"))
    assert cov.status_code == 200, cov.text
    assert cov.json()["filters"]["work_prop"] == "genre:g1"
    assert cov.json()["metadata"]["works"] == 2
    assert cov.json()["metadata"]["metadata_only"] == 1
    assert cov.json()["metadata"]["capabilities"]


def test_workmeta_backfill_never_invents_property_ids_or_dates() -> None:
    sid = _source()
    h = _hash()
    with db.session() as conn:
        conn.execute(
            """INSERT INTO torrents(infohash,title,code,code_key,view_url,published_at,
                    first_seen,last_seen,source_id,size_bytes)
               VALUES(?,?,?,?,?,?,?,?,?,?)""",
            (h, "OLD-001 Synthetic", "OLD-001", "OLD001", "https://example.invalid/v",
             1, 1, 1, sid, 8 * GIB),
        )
        conn.execute(
            """INSERT INTO source_items(source_id,infohash,source_code_key,first_at,posted_at,
                    title,url,size_bytes,version_title_raw)
               VALUES(?,?,?,?,?,?,?,?,?)""",
            (sid, h, "OLD-001", 1, 1, "OLD-001 Synthetic", "https://example.invalid/v",
             8 * GIB, "OLD-001-V1"),
        )
    with db.session() as conn:
        # The test DB already ran an empty startup migration; replay the bounded
        # backfill once against this fixture.
        conn.execute("DELETE FROM settings WHERE key='migration.javbus_workmeta_v1'")
        db._migrate_javbus_workmeta_v1(conn)
        work = conn.execute(
            "SELECT work_key,work_id,title,release_date,metadata_status,cover_status FROM source_works WHERE source_id=?",
            (sid,),
        ).fetchone()
        assert dict(work) == {
            "work_key": "OLD-001", "work_id": "OLD-001", "title": "OLD-001 Synthetic",
            "release_date": None, "metadata_status": "backfill_partial", "cover_status": "none",
        }
        fields = {r["field"]: r["status"] for r in conn.execute(
            "SELECT field,status FROM source_work_fields WHERE source_id=?", (sid,)
        )}
        assert fields["title"] == "valid"
        assert fields["date"] == "missing" and fields["director"] == "missing"
        assert fields["samples"] == "excluded"
        assert conn.execute(
            "SELECT COUNT(*) FROM source_work_properties WHERE source_id=?", (sid,)
        ).fetchone()[0] == 0
        assert conn.execute(
            "SELECT COUNT(*) FROM source_work_versions WHERE source_id=?", (sid,)
        ).fetchone()[0] == 1
        marker = conn.execute(
            "SELECT value FROM settings WHERE key='migration.javbus_workmeta_v1'"
        ).fetchone()["value"]
        assert marker == "works=1,versions=1"
        event = conn.execute(
            "SELECT detail FROM audit_events WHERE action='javbus.workmeta.backfill' ORDER BY id DESC LIMIT 1"
        ).fetchone()
        assert json.loads(event["detail"])["trusted_fields"] == ["title"]
        db._migrate_javbus_workmeta_v1(conn)
        assert conn.execute(
            "SELECT COUNT(*) FROM source_works WHERE source_id=?", (sid,)
        ).fetchone()[0] == 1


def test_workmeta_revision_tracks_evidence_and_removed_relations() -> None:
    sid = _source()
    target = sites_javbus._work_meta(
        {"id": "TARGET-002", "title": "Target work", "date": "2026-01-01"},
        {"id": "TARGET-002", "title": "Target work", "date": "2026-01-01"},
    )
    main = sites_javbus._work_meta(
        {"id": "WORK-001", "title": "Main work", "date": "2026-01-02"},
        _detail("WORK-001", "Main work"),
    )
    repo.upsert_javbus_works(sid, [main, target])
    with db.session() as conn:
        assert conn.execute(
            "SELECT metadata_revision FROM source_works WHERE source_id=? AND work_key='WORK-001'",
            (sid,),
        ).fetchone()[0] == 1
        assert conn.execute(
            "SELECT COUNT(*) FROM source_work_relations WHERE source_id=? AND work_key='WORK-001'",
            (sid,),
        ).fetchone()[0] == 1

    changed = sites_javbus._work_meta(
        {"id": "WORK-001", "title": "Main work", "date": "2026-01-02"},
        {**_detail("WORK-001", "Main work"), "similarMovies": []},
    )
    repo.upsert_javbus_works(sid, [changed])
    with db.session() as conn:
        assert conn.execute(
            "SELECT metadata_revision FROM source_works WHERE source_id=? AND work_key='WORK-001'",
            (sid,),
        ).fetchone()[0] == 2
        assert conn.execute(
            "SELECT COUNT(*) FROM source_work_relations WHERE source_id=? AND work_key='WORK-001'",
            (sid,),
        ).fetchone()[0] == 0


def test_scope_versions_query_matches_code_key_that_keeps_source_separators() -> None:
    """搜索框里的 SDAM188 / SDAM-188 都要能命中库里保留来源写法的 code_key，
    否则列表找得到组、版本工作台却说当前筛选命中 0。"""
    from app import selector

    now = 1_800_000_000
    rows = [{
        "infohash": _hash(), "code": "SDAM-188", "code_key": "SDAM-188", "source_id": 1,
        "source_enabled": True, "evidence_source": "source", "evidence_rev": "r1",
        "title": "Synthetic title", "version_tags": "", "size_bytes": 4 * GIB,
        "seeders": 10, "leechers": 0, "completed": 1, "category_id": "2_2",
        "source_scope": "censored", "tags": "", "maker": "", "title_zh": "",
        "time_kind": "source_published", "time_precision": "second",
        "torrent_posted_at": now - 3600, "source_published_at": now - 3600,
        "first_seen": now - 3600,
    }]
    for q in ("SDAM188", "SDAM-188", "sdam-188"):
        scoped = selector.scope_versions(rows, query=q, now=now)
        assert len(scoped) == 1, q
    assert selector.scope_versions(rows, query="OTHER-001", now=now) == []


def test_codes_versions_expose_magnet_id_and_tristate_flags() -> None:
    """版本弹窗读 /api/codes/{code} 的行，必须拿到 magnet_id 与 HD/字幕三态；
    否则即使 source_items 有值，UI 仍显示「HD 未知 · 字幕未知」。"""
    import asyncio
    import httpx
    from app.main import app

    sid = _source()
    h = _hash()
    repo.upsert_items([_item(h, "FLAG-001", magnet_id="m-1", is_hd=True, has_subtitle=False)],
                      source_id=sid)

    async def get(path: str) -> httpx.Response:
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),
                                     base_url="http://suk.test") as client:
            return await client.get(path)

    res = asyncio.run(get(f"/api/codes/FLAG-001?source_id={sid}&include_downloaded=true"))
    assert res.status_code == 200, res.text
    rows = res.json()["items"]
    assert len(rows) == 1
    assert rows[0]["magnet_id"] == "m-1"
    assert rows[0]["is_hd"] == 1
    assert rows[0]["has_subtitle"] == 0
