"""v2026-12-23aa: JavBus work metadata is decoupled from version preconditions,
and a partial detail observation must never erase trusted stored metadata."""
from __future__ import annotations

import asyncio
import json
import uuid

import pytest

from app import db, repo, repo_list, sites_javbus, workmeta

GIB = 1024 ** 3


def _cleanup_fixture_sources() -> None:
    with db.session() as conn:
        ids = [r["id"] for r in conn.execute(
            "SELECT id FROM sources WHERE name LIKE 'JavBus merge fixture %'"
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
def _merge_isolation():
    _cleanup_fixture_sources()
    yield
    _cleanup_fixture_sources()


def _source() -> int:
    suffix = uuid.uuid4().hex
    with db.session() as conn:
        return int(conn.execute(
            "INSERT INTO sources(name,url,enabled,kind,params,created_at) VALUES(?,?,?,?,?,?)",
            (f"JavBus merge fixture {suffix}", f"https://example.invalid/{suffix}", 1,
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
        "samples": [{"id": "x1", "thumbnail": "https://example.invalid/t.jpg"}],
        "similarMovies": [{"id": "TARGET-002", "title": "Target"}],
        "gid": "internal-gid", "uc": "internal-uc",
    }


def _movie(mid: str, title: str) -> dict:
    return {"id": mid, "title": title, "date": "2026-01-02", "tags": ["Tag A"]}


def _work(mid: str, title: str, detail: dict | None = None) -> dict:
    return sites_javbus._work_meta(_movie(mid, title), detail if detail is not None else _detail(mid, title))


def _rows(sid: int, work_key: str) -> dict:
    with db.session() as conn:
        work = dict(conn.execute(
            "SELECT * FROM source_works WHERE source_id=? AND work_key=?", (sid, work_key)
        ).fetchone())
        fields = {r["field"]: dict(r) for r in conn.execute(
            "SELECT * FROM source_work_fields WHERE source_id=? AND work_key=?", (sid, work_key)
        )}
        props = [dict(r) for r in conn.execute(
            "SELECT role, property_id, name, legacy FROM source_work_properties WHERE source_id=? AND work_key=? ORDER BY role, name",
            (sid, work_key),
        )]
        tags = [r["tag"] for r in conn.execute(
            "SELECT tag FROM source_work_tags WHERE source_id=? AND work_key=? ORDER BY tag",
            (sid, work_key),
        )]
        sim = [r["related_work_key"] for r in conn.execute(
            "SELECT related_work_key FROM source_work_relations WHERE source_id=? AND work_key=?",
            (sid, work_key),
        )]
    return {"work": work, "fields": fields, "props": props, "tags": tags, "similar": sim}


def test_fetch_work_keeps_metadata_when_magnet_index_missing(monkeypatch) -> None:
    seen: list[str] = []

    async def fake_fetch(url, **kwargs):
        seen.append(url)
        if "/api/movies/search?" in url:
            body = {"movies": [{"id": "SSIS-900", "title": "No index work", "date": "2026-01-02",
                                "tags": [], "img": ""}],
                    "pagination": {"currentPage": 1, "hasNextPage": False}}
            return json.dumps(body).encode(), "application/json", url
        if url.endswith("/api/movies/SSIS-900"):
            body = {"id": "SSIS-900", "title": "No index work", "date": "2026-01-02",
                    "videoLength": 100, "genres": [], "gid": None, "uc": None}
            return json.dumps(body).encode(), "application/json", url
        raise AssertionError(url)

    monkeypatch.setattr(sites_javbus.external_api, "_token", lambda: "test-token")
    monkeypatch.setattr(sites_javbus.safefetch, "fetch", fake_fetch)
    src = {"url": "https://api.example.test", "params": {"origin": "https://api.example.test"}}
    res = asyncio.run(sites_javbus.fetch_work(src, "SSIS-900"))
    assert res["ok"] is False
    assert res["reason"] == "detail_structure_unknown"
    assert res["items"] == []
    assert res["work"] is not None
    assert res["work"]["work_id"] == "SSIS-900"
    assert res["work"]["title"] == "No index work"
    assert res["work"]["duration_min"] == 100
    # Never called the magnet route without an index.
    assert all("/api/magnets/" not in u for u in seen)


def test_fetch_counts_blocked_versions_separately_and_keeps_work(monkeypatch) -> None:
    async def fake_fetch(url, **kwargs):
        if "/api/movies?page=1" in url:
            body = {"movies": [{"id": "SSIS-901", "title": "Blocked work", "date": "2026-01-02",
                                "tags": [], "img": ""}],
                    "pagination": {"currentPage": 1, "hasNextPage": False}}
            return json.dumps(body).encode(), "application/json", url
        if url.endswith("/api/movies/SSIS-901"):
            body = {"id": "SSIS-901", "title": "Blocked work", "date": "2026-01-02",
                    "videoLength": 90, "gid": None, "uc": "u"}
            return json.dumps(body).encode(), "application/json", url
        raise AssertionError(url)

    monkeypatch.setattr(sites_javbus.external_api, "_token", lambda: "test-token")
    monkeypatch.setattr(sites_javbus.safefetch, "fetch", fake_fetch)
    stats: dict = {}
    items = asyncio.run(sites_javbus.fetch(
        {"url": "https://api.example.test",
         "params": {"origin": "https://api.example.test", "max_pages": 1, "max_details": 5}},
        10, stats_out=stats,
    ))
    assert items == []
    assert stats["javbus_versions_blocked"] == 1
    assert stats["javbus_details_ok"] == 1
    assert stats["javbus_details_failed"] == 0
    works = stats["_javbus_works"]
    assert len(works) == 1 and works[0]["work_id"] == "SSIS-901"
    sid = _source()
    out = repo.upsert_javbus_works(sid, works)
    assert out["works_new"] == 1 and out["work_versions_linked"] == 0
    rows = _rows(sid, "SSIS-901")
    assert rows["work"]["metadata_status"] == "detail"
    assert rows["fields"]["date"]["status"] == "valid"
    assert rows["fields"]["gid_uc"]["status"] == "missing"
    assert rows["similar"] == []


def _target(sid: int, key: str) -> None:
    repo.upsert_javbus_works(sid, [sites_javbus._work_meta(
        {"id": key, "title": key, "date": "2026-01-01"},
        {"id": key, "title": key, "date": "2026-01-01"},
    )])


def test_partial_detail_never_erases_trusted_metadata() -> None:
    sid = _source()
    _target(sid, "TARGET-002")
    repo.upsert_javbus_works(sid, [_work("WORK-010", "Full title")])
    base = _rows(sid, "WORK-010")
    assert base["work"]["metadata_revision"] == 1
    assert base["work"]["metadata_status"] == "detail"
    assert base["fields"]["date"]["status"] == "valid"
    assert any(p["role"] == "genre" for p in base["props"])
    assert base["tags"] == ["Tag A"]
    assert base["similar"] == ["TARGET-002"]

    # A matched detail that is missing almost everything (nullable upstream fields).
    partial = sites_javbus._work_meta(
        {"id": "WORK-010", "title": "", "date": "", "tags": [], "tags_known": False},
        {"id": "WORK-010", "title": "", "date": None, "videoLength": None,
         "genres": None, "stars": None, "director": None, "producer": None,
         "publisher": None, "series": None, "img": None, "imageSize": None,
         "samples": None, "similarMovies": None},
    )
    out = repo.upsert_javbus_works(sid, [partial])
    assert out["works_unchanged"] == 1
    rows = _rows(sid, "WORK-010")
    # Trusted values survive.
    assert rows["work"]["title"] == "Full title"
    assert rows["work"]["release_date"] == "2026-01-02"
    assert rows["work"]["duration_min"] == 123
    assert rows["work"]["metadata_status"] == "detail"
    assert rows["work"]["cover_ref"] is not None
    assert rows["work"]["sample_count"] == 1
    assert len(rows["props"]) == len(base["props"])
    assert rows["tags"] == ["Tag A"]
    assert rows["similar"] == ["TARGET-002"]
    assert rows["work"]["metadata_revision"] == 1

    # The incomplete attempt is recorded separately, not substituted for the value.
    date_ev = rows["fields"]["date"]
    assert date_ev["status"] == "valid"
    assert date_ev["reason"] == ""
    assert date_ev["attempt_status"] == "missing"
    assert date_ev["attempt_at"] > 0
    assert rows["fields"]["genres"]["status"] == "valid"
    assert rows["fields"]["genres"]["attempt_status"] == "missing"
    assert rows["fields"]["title"]["attempt_status"] == "missing"

    # A complete new observation with a changed title bumps the revision once.
    changed = _work("WORK-010", "Brand new title")
    out = repo.upsert_javbus_works(sid, [changed])
    assert out["works_updated"] == 1
    rows = _rows(sid, "WORK-010")
    assert rows["work"]["title"] == "Brand new title"
    assert rows["work"]["metadata_revision"] == 2
    assert rows["fields"]["date"]["status"] == "valid"
    assert rows["fields"]["date"]["attempt_status"] == "valid"


def test_explicit_empty_clears_but_missing_keeps_relations_and_props() -> None:
    sid = _source()
    _target(sid, "TARGET-002")
    repo.upsert_javbus_works(sid, [_work("WORK-020", "More title")])
    # A detail with genuine empty arrays: authoritative deletion.
    emptied = sites_javbus._work_meta(
        _movie("WORK-020", "More title"),
        {**_detail("WORK-020", "More title"), "genres": [], "stars": [],
         "similarMovies": [], "date": "2026-01-02", "videoLength": 123},
    )
    assert emptied["fields"]["similar_movies"]["status"] == "empty"
    assert emptied["fields"]["genres"]["status"] == "empty"
    out = repo.upsert_javbus_works(sid, [emptied])
    assert out["works_updated"] == 1
    rows = _rows(sid, "WORK-020")
    assert rows["similar"] == []
    assert not any(p["role"] in ("genre", "star") for p in rows["props"])
    assert any(p["role"] == "director" for p in rows["props"])
    assert rows["fields"]["genres"]["status"] == "empty"


def test_truncated_lists_are_unioned_not_replaced() -> None:
    sid = _source()
    _target(sid, "OLD-REL")
    first = sites_javbus._work_meta(
        _movie("WORK-030", "Trunc title"),
        {**_detail("WORK-030", "Trunc title"),
         "genres": [{"id": "old-g", "name": "Old Genre"}],
         "similarMovies": [{"id": "OLD-REL"}]},
    )
    repo.upsert_javbus_works(sid, [first])
    for i in range(45):
        _target(sid, f"REL-{i}")
    many_genres = [{"id": f"g{i}", "name": f"Genre {i}"} for i in range(45)]
    many_similar = [{"id": f"REL-{i}"} for i in range(45)]
    truncated = sites_javbus._work_meta(
        _movie("WORK-030", "Trunc title"),
        {**_detail("WORK-030", "Trunc title"), "genres": many_genres,
         "similarMovies": many_similar},
    )
    assert truncated["fields"]["genres"]["truncated"] is True
    assert truncated["fields"]["similar_movies"]["truncated"] is True
    repo.upsert_javbus_works(sid, [truncated])
    rows = _rows(sid, "WORK-030")
    names = {p["name"] for p in rows["props"] if p["role"] == "genre"}
    assert "Old Genre" in names
    assert "Genre 0" in names
    # Old similar relation survives the truncated replace (union), not deleted.
    assert "OLD-REL" in rows["similar"]
    assert len(rows["similar"]) > 40 or "OLD-REL" in rows["similar"]


def test_repeated_identical_observation_does_not_bump_revision() -> None:
    sid = _source()
    w = _work("WORK-040", "Stable title")
    repo.upsert_javbus_works(sid, [w])
    for _ in range(3):
        out = repo.upsert_javbus_works(sid, [w])
        assert out["works_unchanged"] == 1
    rows = _rows(sid, "WORK-040")
    assert rows["work"]["metadata_revision"] == 1


def test_work_metadata_is_source_scoped_for_same_work_key() -> None:
    sid_a, sid_b = _source(), _source()
    repo.upsert_javbus_works(sid_a, [_work("SAME-001", "Source A title")])
    repo.upsert_javbus_works(sid_b, [sites_javbus._work_meta(
        {"id": "SAME-001", "title": "Source B title", "date": "2026-02-02", "tags": ["Tag B"]},
        {**_detail("SAME-001", "Source B title"), "date": "2026-02-02"},
    )])
    a = _rows(sid_a, "SAME-001")
    b = _rows(sid_b, "SAME-001")
    assert a["work"]["title"] == "Source A title"
    assert b["work"]["title"] == "Source B title"
    assert a["tags"] == ["Tag A"] and b["tags"] == ["Tag B"]
    listing = repo_list.list_source_works(sid_b, query="SAME-001")
    assert listing["total"] == 1
    assert listing["items"][0]["title"] == "Source B title"
    assert listing["items"][0]["source_id"] == sid_b


def test_workmeta_merge_helper_keeps_old_observed_at() -> None:
    old = {
        "work_id": "W-1", "title": "Old", "title_source": "detail",
        "metadata_status": "detail",
        "properties": [{"role": "director", "property_id": "d1", "name": "D", "legacy": False}],
        "tags": ["t"], "similar": ["R-1"],
        "fields": {
            "title": {"status": "valid", "source": "javbus_api", "reason": "",
                      "raw_value": "Old", "observed_at": 1000, "revision": 3},
            "date": {"status": "valid", "source": "javbus_api", "reason": "",
                     "raw_value": "2026-01-02", "observed_at": 1000, "revision": 3},
            "video_length": {"status": "valid", "source": "javbus_api", "reason": "",
                             "raw_value": "123", "observed_at": 1000, "revision": 3},
            "list_tags": {"status": "valid", "source": "javbus_api", "reason": "",
                          "raw_value": "1", "observed_at": 1000, "revision": 3},
            "similar_movies": {"status": "valid", "source": "javbus_api", "reason": "",
                               "raw_value": "1", "observed_at": 1000, "revision": 3},
        },
    }
    new = {
        "work_id": "W-1", "title": "New", "title_source": "detail",
        "metadata_status": "list_only", "properties": [], "tags": [], "similar": [],
        "fields": {
            "title": {"status": "missing", "source": "javbus_api", "reason": "", "raw_value": None},
            "date": {"status": "missing", "source": "javbus_api", "reason": "", "raw_value": None},
            "list_tags": {"status": "missing", "source": "javbus_api", "reason": "", "raw_value": None},
            "similar_movies": {"status": "missing", "source": "javbus_api", "reason": "", "raw_value": None},
        },
    }
    merged = workmeta.merge_work(old, new, now=5000)
    assert merged["title"] == "Old"
    assert merged["fields"]["title"]["status"] == "valid"
    assert merged["fields"]["title"]["observed_at"] == 1000
    assert merged["fields"]["title"]["revision"] == 3
    assert merged["fields"]["title"]["attempt_status"] == "missing"
    assert merged["fields"]["title"]["attempt_at"] == 5000
    assert merged["tags"] == ["t"] and merged["similar"] == ["R-1"]
    assert merged["metadata_status"] == "detail"


def _get(path: str):
    import asyncio
    import httpx
    from app.main import app

    async def run():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),
                                     base_url="http://suk.test") as client:
            return await client.get(path)
    return asyncio.run(run())


def test_works_api_exposes_status_summary_and_attempt_evidence() -> None:
    sid = _source()
    _target(sid, "TARGET-002")
    repo.upsert_javbus_works(sid, [_work("WORK-050", "Status work")])
    partial = sites_javbus._work_meta(
        {"id": "WORK-050", "title": "", "date": "", "tags": [], "tags_known": False},
        {"id": "WORK-050", "title": "", "date": None, "videoLength": None,
         "genres": None, "stars": None, "director": None, "producer": None,
         "publisher": None, "series": None, "img": None, "imageSize": None,
         "samples": None, "similarMovies": None},
    )
    repo.upsert_javbus_works(sid, [partial])
    # A work that only ever had list-level metadata.
    repo.upsert_javbus_works(sid, [sites_javbus._work_meta(
        {"id": "WORK-051", "title": "List only", "date": "2026-01-01"},
        {},
    )])

    res = _get(f"/api/sources/{sid}/works?limit=10")
    assert res.status_code == 200, res.text
    body = res.json()
    assert body["total"] == 3
    assert body["summary"]["by_status"]["detail"] == 1
    assert body["summary"]["by_status"]["partial"] == 1
    assert body["summary"]["by_status"]["list_only"] == 1
    assert body["summary"]["metadata_only"] == 3
    assert body["summary"]["with_versions"] == 0
    assert body["status_options"] == ["detail", "partial", "list_only", "backfill_partial"]
    assert body["status_labels"]["detail"] == "详情资料齐全"
    work = next(i for i in body["items"] if i["work_id"] == "WORK-050")
    ev = work["fields"]["date"]
    assert ev["status"] == "valid" and ev["observed_at"] > 0
    assert ev["attempt_status"] == "missing" and ev["attempt_at"] > 0
    assert "raw_value" not in ev  # list route stays evidence-light
    assert body["field_labels"]["date"] == "发售日期"

    only_list = _get(f"/api/sources/{sid}/works?status=list_only")
    assert only_list.status_code == 200, only_list.text
    assert only_list.json()["total"] == 1
    assert only_list.json()["items"][0]["work_id"] == "WORK-051"
    # Tabs still show the whole scope while filtered.
    assert only_list.json()["summary"]["by_status"]["detail"] == 1

    bad = _get(f"/api/sources/{sid}/works?status=bogus")
    assert bad.status_code == 400


def test_work_detail_api_returns_field_evidence_and_local_versions() -> None:
    sid = _source()
    _target(sid, "TARGET-002")
    h = _hash()
    main = _work("WORK-060", "Detail API work")
    main["hashes"] = [h]
    repo.upsert_items([_item(h, "WORK-060")], source_id=sid)
    repo.upsert_javbus_works(sid, [main])

    res = _get(f"/api/sources/{sid}/works/WORK-060")
    assert res.status_code == 200, res.text
    body = res.json()
    assert body["work"]["work_id"] == "WORK-060"
    assert body["work"]["metadata_status"] == "detail"
    assert body["work"]["version_count"] == 1
    assert body["fields"]["date"]["status"] == "valid"
    assert body["fields"]["title"]["observed_at"] > 0
    assert body["fields"]["title"]["attempt_status"] == "valid"
    assert body["fields"]["gid_uc"]["status"] == "excluded"
    assert len(body["versions"]) == 1
    v = body["versions"][0]
    assert v["infohash"] == h and v["has_local_item"] is True
    assert "magnet" not in v  # no raw magnet link in evidence
    assert body["field_labels"]["title"] == "标题"
    assert len(body["capabilities"]) == 5

    missing = _get(f"/api/sources/{sid}/works/NOPE-999")
    assert missing.status_code == 404
    no_source = _get("/api/sources/999999/works/WORK-060")
    assert no_source.status_code == 404
