"""Stats query equivalence and statement count for /api/sources/{id}/works."""
from __future__ import annotations

import asyncio
import uuid

import httpx

from app import db
from app.main import app


def _get(sid: int, **params) -> dict:
    async def run() -> httpx.Response:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://suk.test") as client:
            return await client.get(f"/api/sources/{sid}/works", params=params)

    resp = asyncio.run(run())
    assert resp.status_code == 200, resp.text
    return resp.json()


def _trace_get(sid: int, **params) -> tuple[dict, list[str]]:
    sqls: list[str] = []
    original = db.connect

    def traced_connect():
        conn = original()
        conn.set_trace_callback(lambda s: sqls.append(s))
        return conn

    db.connect = traced_connect
    try:
        body = _get(sid, **params)
    finally:
        db.connect = original
    return body, sqls


def test_works_list_stats_combined_query_keeps_semantics_and_reduces_scans() -> None:
    db.init_db()
    suffix = uuid.uuid4().hex
    with db.session() as conn:
        sid = int(conn.execute(
            "INSERT INTO sources(name,url,enabled,kind,params,created_at)"
            " VALUES(?,?,?,?,?,?)",
            (f"Works stats fixture A {suffix}", f"https://example.invalid/{suffix}/a",
             1, "javbus", "{}", 0),
        ).lastrowid)
        other = int(conn.execute(
            "INSERT INTO sources(name,url,enabled,kind,params,created_at)"
            " VALUES(?,?,?,?,?,?)",
            (f"Works stats fixture B {suffix}", f"https://example.invalid/{suffix}/b",
             1, "javbus", "{}", 0),
        ).lastrowid)
        empty = int(conn.execute(
            "INSERT INTO sources(name,url,enabled,kind,params,created_at)"
            " VALUES(?,?,?,?,?,?)",
            (f"Works stats fixture C {suffix}", f"https://example.invalid/{suffix}/c",
             1, "javbus", "{}", 0),
        ).lastrowid)
    works = [
        ("W001", "W-001", "Alpha 100% Literal", 400, "detail"),
        ("W002", "W_002", "Under_score Work", 300, "list_only"),
        ("W003", "W-003", "Back\\slash Null", None, None),
        ("W004", "W-004", "Empty Status Work", 100, ""),
        ("W005", "W-005", "Extra Status Work", 50, "custom_status"),
        ("W006", "W-006", "Alpha 100% Second", 500, "partial"),
    ]
    try:
        with db.session() as conn:
            conn.executemany(
                "INSERT INTO source_works(source_id,work_key,work_id,title,release_at,"
                "metadata_status,observed_at,updated_at) VALUES(?,?,?,?,?,?,1,1)",
                [(sid, wk, wid, title, rel, status)
                 for wk, wid, title, rel, status in works],
            )
            conn.execute(
                "INSERT INTO source_works(source_id,work_key,work_id,title,release_at,"
                "metadata_status,observed_at,updated_at) VALUES(?,?,?,?,?,?,1,1)",
                (other, "W001", "W-001", "Other Source Alpha", 999, "list_only"),
            )
            conn.executemany(
                "INSERT INTO source_work_properties(source_id,work_key,role,property_id,"
                "name,name_key,legacy,observed_at,revision) VALUES(?,?,?,?,?,?,0,1,1)",
                [
                    (sid, "W001", "genre", "g1", "Action", "action"),
                    (sid, "W002", "genre", "g1", "Action", "action"),
                    (sid, "W003", "genre", "g2", "Drama", "drama"),
                    (sid, "W006", "genre", "g1", "Action", "action"),
                ],
            )
            conn.executemany(
                "INSERT INTO source_work_versions(source_id,work_key,infohash,first_at,last_at)"
                " VALUES(?,?,?,1,1)",
                [
                    (sid, "W001", "a1" * 20),
                    (sid, "W003", "a3" * 20),
                ],
            )
            conn.execute(
                "INSERT INTO source_work_fields(source_id,work_key,field,status,source,"
                "reason,raw_value,observed_at,revision,truncated)"
                " VALUES(?,?,?,?,?,?,?,1,1,0)",
                (sid, "W001", "title", "valid", "javbus_api", "", "Alpha 100% Literal"),
            )

        body = _get(sid, limit=100)
        assert body["total"] == 6
        assert [item["work_key"] for item in body["items"]] == [
            "W006", "W001", "W002", "W004", "W005", "W003",
        ]
        summary = body["summary"]
        assert summary["total"] == 6 and summary["filtered_total"] == 6
        assert summary["by_status"] == {
            "detail": 1, "partial": 1, "list_only": 1, "backfill_partial": 0,
            "unknown": 2, "custom_status": 1,
        }
        assert summary["with_versions"] == 2
        assert summary["metadata_only"] == 4

        # status filters only page + filtered_total; summary remains whole scope.
        detail = _get(sid, status="detail", limit=100)
        assert detail["total"] == 1 and [x["work_key"] for x in detail["items"]] == ["W001"]
        assert detail["summary"]["total"] == 6
        assert detail["summary"]["filtered_total"] == 1
        assert detail["summary"]["by_status"] == summary["by_status"]
        assert detail["summary"]["with_versions"] == 2
        assert detail["summary"]["metadata_only"] == 4

        # status miss (partial has no matching Alpha? W006 is partial and has Alpha;
        # use backfill_partial which has no rows).
        miss = _get(sid, status="backfill_partial", q="Alpha", limit=100)
        assert miss["total"] == 0 and miss["items"] == []
        assert miss["summary"]["filtered_total"] == 0
        assert miss["summary"]["total"] == 2
        assert miss["summary"]["by_status"]["detail"] == 1
        assert miss["summary"]["by_status"]["partial"] == 1
        assert miss["summary"]["with_versions"] == 1
        assert miss["summary"]["metadata_only"] == 1

        only = _get(sid, metadata_only="true", limit=100)
        assert only["total"] == 4
        assert set(x["work_key"] for x in only["items"]) == {"W002", "W004", "W005", "W006"}
        assert only["summary"]["total"] == 4
        assert only["summary"]["with_versions"] == 0
        assert only["summary"]["metadata_only"] == 4

        # Literal search remains literal and composes with role/property/status.
        percent = _get(sid, q="%", limit=100)
        assert percent["total"] == 2
        assert set(x["work_key"] for x in percent["items"]) == {"W001", "W006"}
        underscore = _get(sid, q="_", limit=100)
        assert underscore["total"] == 1 and underscore["items"][0]["work_key"] == "W002"
        backslash = _get(sid, q="\\", limit=100)
        assert backslash["total"] == 1 and backslash["items"][0]["work_key"] == "W003"
        role = _get(sid, q="_", role="genre", property_id="g1", limit=100)
        assert role["total"] == 1 and role["items"][0]["work_key"] == "W002"
        combo = _get(sid, q="%", property_id="g1", metadata_only="true", limit=100)
        assert combo["total"] == 1 and combo["items"][0]["work_key"] == "W006"

        # Cross-source isolation and empty/out-of-range pages.
        other_body = _get(other, limit=100)
        assert other_body["total"] == 1
        assert [x["work_key"] for x in other_body["items"]] == ["W001"]
        assert other_body["summary"]["by_status"]["list_only"] == 1
        empty_body = _get(empty, limit=100)
        assert empty_body["total"] == 0 and empty_body["items"] == []
        assert empty_body["summary"]["total"] == 0
        assert empty_body["summary"]["with_versions"] == 0
        assert empty_body["summary"]["metadata_only"] == 0
        tail = _get(sid, limit=2, offset=999)
        assert tail["total"] == 6 and tail["items"] == []
        assert tail["summary"]["total"] == 6

        # One combined stats scan + one page scan, instead of four source_works scans.
        page_body, page_sql = _trace_get(sid, limit=2, offset=1)
        works_sql = [s for s in page_sql if "FROM source_works w" in s]
        assert len(works_sql) == 2
        assert sum("SUM(CASE WHEN EXISTS" in s for s in works_sql) == 1
        assert not any("SELECT COUNT(*) FROM source_works w" in s for s in works_sql)
        assert len(page_body["items"]) == 2
        assert page_body["summary"]["total"] == 6

        _, empty_sql = _trace_get(empty, limit=5)
        empty_works_sql = [s for s in empty_sql if "FROM source_works w" in s]
        assert len(empty_works_sql) == 2
        assert sum("SUM(CASE WHEN EXISTS" in s for s in empty_works_sql) == 1
    finally:
        with db.session() as conn:
            for source_id in (sid, other, empty):
                for table in (
                    "source_work_fields", "source_work_relations", "source_work_tags",
                    "source_work_versions", "source_work_properties", "source_properties",
                    "source_works",
                ):
                    conn.execute(f"DELETE FROM {table} WHERE source_id=?", (source_id,))
            conn.execute("DELETE FROM sources WHERE id IN (?,?,?)", (sid, other, empty))
