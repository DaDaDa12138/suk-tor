"""Literal substring search for /api/sources/{id}/works must escape LIKE wildcards."""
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


def test_works_list_search_treats_percent_underscore_and_backslash_literally() -> None:
    db.init_db()
    suffix = uuid.uuid4().hex
    with db.session() as conn:
        sid = int(conn.execute(
            "INSERT INTO sources(name,url,enabled,kind,params,created_at)"
            " VALUES(?,?,?,?,?,?)",
            (f"Works search fixture {suffix}", f"https://example.invalid/{suffix}",
             1, "javbus", "{}", 0),
        ).lastrowid)
    works = [
        ("W001", "W-001", "Alpha 100% Literal", "detail", 400),
        ("W002", "W_002", "Under_score Work", "list_only", 300),
        ("W003", "W%003", "Back\\slash Work", "partial", None),
        ("W004", "W-004", "1000 Percentless", "backfill_partial", 200),
        ("W005", "W-005", "Plain Title", "detail", 100),
        ("W006", "W-006", "Alpha 100% Second", "list_only", 500),
    ]
    try:
        with db.session() as conn:
            conn.executemany(
                "INSERT INTO source_works(source_id,work_key,work_id,title,release_at,"
                "metadata_status,observed_at,updated_at) VALUES(?,?,?,?,?,?,?,?)",
                [(sid, wk, wid, title, rel, status, 1, 1)
                 for wk, wid, title, status, rel in works],
            )
            conn.executemany(
                "INSERT INTO source_work_properties(source_id,work_key,role,property_id,"
                "name,name_key,legacy,observed_at,revision) VALUES(?,?,?,?,?,?,0,1,1)",
                [
                    (sid, "W001", "genre", "g1", "Action", "action"),
                    (sid, "W002", "genre", "g1", "Action", "action"),
                    (sid, "W002", "director", "d1", "Director", "director"),
                    (sid, "W003", "genre", "g2", "Drama", "drama"),
                    (sid, "W004", "genre", "g1", "Action", "action"),
                    (sid, "W005", "genre", "g2", "Drama", "drama"),
                    (sid, "W006", "genre", "g1", "Action", "action"),
                ],
            )
            conn.executemany(
                "INSERT INTO source_work_versions(source_id,work_key,infohash,first_at,last_at)"
                " VALUES(?,?,?,1,1)",
                [
                    (sid, "W001", "a1" * 20),
                    (sid, "W005", "a2" * 20),
                ],
            )
            conn.execute(
                "INSERT INTO source_work_fields(source_id,work_key,field,status,source,"
                "reason,raw_value,observed_at,revision,truncated)"
                " VALUES(?,?,?,?,?,?,?,1,1,0)",
                (sid, "W001", "title", "valid", "javbus_api", "", "Alpha 100% Literal"),
            )

        def keys(body: dict) -> list[str]:
            return [item["work_key"] for item in body["items"]]

        # Wildcards must be literal: no broad match-all behavior.
        under = _get(sid, q="_", limit=100)
        assert under["total"] == 1 and keys(under) == ["W002"]
        assert under["summary"]["filtered_total"] == 1
        assert under["summary"]["total"] == 1
        assert under["summary"]["by_status"] == {
            "detail": 0, "partial": 0, "list_only": 1, "backfill_partial": 0,
        }
        assert under["summary"]["with_versions"] == 0
        assert under["summary"]["metadata_only"] == 1

        percent = _get(sid, q="%", limit=100)
        assert percent["total"] == 3
        assert set(keys(percent)) == {"W001", "W003", "W006"}
        assert percent["summary"]["filtered_total"] == 3
        assert percent["summary"]["total"] == 3
        assert percent["summary"]["by_status"] == {
            "detail": 1, "partial": 1, "list_only": 1, "backfill_partial": 0,
        }
        assert percent["summary"]["with_versions"] == 1
        assert percent["summary"]["metadata_only"] == 2

        slash = _get(sid, q="\\", limit=100)
        assert slash["total"] == 1 and keys(slash) == ["W003"]

        literal = _get(sid, q="100%", limit=100)
        assert literal["total"] == 2 and set(keys(literal)) == {"W001", "W006"}

        # Normal substring, work_id, case-insensitive and empty-search semantics.
        plain = _get(sid, q="100", limit=100)
        assert plain["total"] == 3 and set(keys(plain)) == {"W001", "W004", "W006"}
        alpha = _get(sid, q="alpha", limit=100)
        assert alpha["total"] == 2 and set(keys(alpha)) == {"W001", "W006"}
        work_id = _get(sid, q="W_002", limit=100)
        assert work_id["total"] == 1 and keys(work_id) == ["W002"]
        all_rows = _get(sid, q="", limit=100)
        assert all_rows["total"] == 6
        whitespace = _get(sid, q="   ", limit=100)
        assert whitespace["total"] == 6

        # Existing status / metadata_only / role / property filters still compose.
        status_q = _get(sid, q="%", status="detail", limit=100)
        assert status_q["total"] == 1 and keys(status_q) == ["W001"]
        assert status_q["summary"]["filtered_total"] == 1
        assert status_q["summary"]["by_status"]["detail"] == 1
        assert status_q["summary"]["by_status"]["partial"] == 1
        meta_q = _get(sid, q="%", metadata_only="true", limit=100)
        assert meta_q["total"] == 2 and set(keys(meta_q)) == {"W003", "W006"}
        assert meta_q["summary"]["metadata_only"] == 2
        assert meta_q["summary"]["with_versions"] == 0
        prop_q = _get(sid, q="%", property_id="g1", limit=100)
        assert prop_q["total"] == 2 and set(keys(prop_q)) == {"W001", "W006"}
        role_q = _get(sid, q="_", role="director", limit=100)
        assert role_q["total"] == 1 and keys(role_q) == ["W002"]

        # Pagination and out-of-range pages keep stable totals and no duplicates.
        seen: list[str] = []
        for offset in (0, 1, 2):
            page = _get(sid, q="%", limit=1, offset=offset)
            assert page["total"] == 3
            assert len(page["items"]) == 1
            seen.extend(keys(page))
        assert len(seen) == len(set(seen)) == 3
        tail = _get(sid, q="%", limit=1, offset=99)
        assert tail["total"] == 3 and tail["items"] == []
        assert tail["summary"]["filtered_total"] == 3
        filtered_tail = _get(sid, q="%", status="detail", limit=1, offset=99)
        assert filtered_tail["total"] == 1 and filtered_tail["items"] == []
        assert filtered_tail["summary"]["filtered_total"] == 1
    finally:
        with db.session() as conn:
            for table in (
                "source_work_fields", "source_work_relations", "source_work_tags",
                "source_work_versions", "source_work_properties", "source_properties",
                "source_works",
            ):
                conn.execute(f"DELETE FROM {table} WHERE source_id=?", (sid,))
            conn.execute("DELETE FROM sources WHERE id=?", (sid,))
