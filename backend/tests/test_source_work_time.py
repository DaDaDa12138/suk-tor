"""Source workbench version time evidence must follow same-source conflict rules."""
from __future__ import annotations

import asyncio
import uuid

import httpx

from app import db, repo, sites_javbus
from app.main import app

GIB = 1024 ** 3


def _call(path: str) -> dict:
    async def run() -> httpx.Response:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://suk.test") as client:
            return await client.get(path)

    resp = asyncio.run(run())
    assert resp.status_code == 200, resp.text
    return resp.json()


def _hash() -> str:
    return uuid.uuid4().hex + "00000000"


def _source(label: str) -> int:
    suffix = uuid.uuid4().hex
    with db.session() as conn:
        return int(conn.execute(
            "INSERT INTO sources(name,url,enabled,kind,params,created_at)"
            " VALUES(?,?,?,?,?,?)",
            (f"Work time fixture {label} {suffix}", f"https://example.invalid/{suffix}",
             1, "javbus", "{}", 0),
        ).lastrowid)


def _time_item(h: str, code: str, *, ts: int = 0, kind: str = "unknown",
               precision: str = "unknown", source: str = "unknown", raw: str = "") -> dict:
    return {
        "infohash": h,
        "title": f"{code} Synthetic",
        "code": code,
        "code_key": code,
        "size_bytes": 8 * GIB,
        "seeders": 0,
        "leechers": 0,
        "completed": 0,
        "seeders_known": False,
        "magnet": f"magnet:?xt=urn:btih:{h}",
        "view_url": f"https://example.invalid/view/{h}",
        "version_tags": [],
        "version_title_raw": f"{code}-V1",
        "published_at": ts or 0,
        "torrent_posted_at": 0,
        "source_published_at": ts or 0,
        "time_kind": kind,
        "time_precision": precision,
        "time_source": source,
        "time_raw": raw,
        "time_conflict": 0,
    }


def _work(work_id: str, title: str) -> dict:
    movie = {"id": work_id, "title": title, "date": "2026-01-02", "tags": []}
    detail = {"id": work_id, "title": title, "date": "2026-01-02"}
    return sites_javbus._work_meta(movie, detail)


def test_workbench_versions_degrade_source_time_conflict_and_keep_isolation() -> None:
    db.init_db()
    sid_a = _source("A")
    sid_b = _source("B")
    work_key = "WTIME-001"
    h_conflict, h_trusted, h_unknown = _hash(), _hash(), _hash()
    t1, t2, t3, t4 = 1_790_000_000, 1_790_000_120, 1_790_003_600, 1_790_007_200
    first_a_conflict = 1_700_000_001
    first_a_trusted = 1_700_000_002
    first_a_unknown = 1_700_000_003
    first_b_conflict = 1_700_000_101
    try:
        # Same-source incompatible observations are persisted via the real write
        # path: the first timestamp stays, time_conflict=1 and both raws remain.
        repo.upsert_items([_time_item(
            h_conflict, work_key, ts=t1, kind="source_published",
            precision="second", source="javbus_share_date",
            raw="2026-10-06 10:30:45",
        )], source_id=sid_a)
        repo.upsert_items([_time_item(
            h_conflict, work_key, ts=t2, kind="source_published",
            precision="second", source="javbus_share_date",
            raw="2026-10-06 10:32:45",
        )], source_id=sid_a)
        # Same hash in source B has independent trusted evidence.
        repo.upsert_items([_time_item(
            h_conflict, work_key, ts=t3, kind="source_published",
            precision="second", source="javbus_share_date",
            raw="2026-10-06 11:30:45",
        )], source_id=sid_b)
        repo.upsert_items([_time_item(
            h_trusted, "WTIME-002", ts=t4, kind="source_published",
            precision="second", source="javbus_share_date",
            raw="2026-10-06 12:30:45",
        )], source_id=sid_a)
        repo.upsert_items([_time_item(h_unknown, "WTIME-003")], source_id=sid_a)

        with db.session() as conn:
            si_a = dict(conn.execute(
                "SELECT posted_at, time_kind, time_conflict, time_raw FROM source_items"
                " WHERE source_id=? AND infohash=?",
                (sid_a, h_conflict),
            ).fetchone())
            si_b = dict(conn.execute(
                "SELECT posted_at, time_kind, time_conflict FROM source_items"
                " WHERE source_id=? AND infohash=?",
                (sid_b, h_conflict),
            ).fetchone())
            si_unknown = dict(conn.execute(
                "SELECT posted_at, time_kind, time_conflict FROM source_items"
                " WHERE source_id=? AND infohash=?",
                (sid_a, h_unknown),
            ).fetchone())
        assert si_a["time_conflict"] == 1
        assert si_a["time_kind"] == "source_published" and si_a["posted_at"] == t1
        assert "2026-10-06 10:30:45" in si_a["time_raw"]
        assert "2026-10-06 10:32:45" in si_a["time_raw"]
        assert si_b["time_conflict"] == 0 and si_b["posted_at"] == t3
        assert si_unknown["time_kind"] == "unknown"

        work_a = _work(work_key, "Work A")
        work_a["hashes"] = [h_conflict, h_trusted, h_unknown]
        repo.upsert_javbus_works(sid_a, [work_a])
        work_b = _work(work_key, "Work B")
        work_b["hashes"] = [h_conflict]
        repo.upsert_javbus_works(sid_b, [work_b])
        with db.session() as conn:
            for sid, h, first_at in (
                (sid_a, h_conflict, first_a_conflict),
                (sid_a, h_trusted, first_a_trusted),
                (sid_a, h_unknown, first_a_unknown),
                (sid_b, h_conflict, first_b_conflict),
            ):
                conn.execute(
                    "UPDATE source_work_versions SET first_at=?"
                    " WHERE source_id=? AND work_key=? AND infohash=?",
                    (first_at, sid, work_key, h),
                )

        body_a = _call(f"/api/sources/{sid_a}/works/{work_key}")
        versions_a = {v["infohash"]: v for v in body_a["versions"]}
        assert set(versions_a) == {h_conflict, h_trusted, h_unknown}
        assert set(versions_a[h_conflict]) == {
            "infohash", "first_at", "last_at", "title", "version_title_raw",
            "size_bytes", "size_raw", "magnet_id", "is_hd", "has_subtitle",
            "version_tags", "time_kind", "posted_at", "has_local_item",
        }
        conflict_a = versions_a[h_conflict]
        assert conflict_a["time_kind"] == "unknown"
        assert conflict_a["posted_at"] is None
        assert conflict_a["posted_at"] != t3  # never borrows source B's trusted time
        assert conflict_a["first_at"] == first_a_conflict
        assert conflict_a["has_local_item"] is True

        trusted_a = versions_a[h_trusted]
        assert trusted_a["time_kind"] == "source_published"
        assert trusted_a["posted_at"] == t4
        assert trusted_a["first_at"] == first_a_trusted

        unknown_a = versions_a[h_unknown]
        assert unknown_a["time_kind"] == "unknown"
        assert unknown_a["posted_at"] == si_unknown["posted_at"]
        assert unknown_a["first_at"] == first_a_unknown

        body_b = _call(f"/api/sources/{sid_b}/works/{work_key}")
        conflict_b = next(v for v in body_b["versions"] if v["infohash"] == h_conflict)
        assert conflict_b["time_kind"] == "source_published"
        assert conflict_b["posted_at"] == t3
        assert conflict_b["first_at"] == first_b_conflict
    finally:
        with db.session() as conn:
            for sid in (sid_a, sid_b):
                for table in (
                    "source_work_fields", "source_work_relations", "source_work_tags",
                    "source_work_versions", "source_work_properties", "source_properties",
                    "source_works",
                ):
                    conn.execute(f"DELETE FROM {table} WHERE source_id=?", (sid,))
                conn.execute("DELETE FROM source_items WHERE source_id=?", (sid,))
            conn.execute(
                "DELETE FROM torrents WHERE infohash IN (?,?,?)",
                (h_conflict, h_trusted, h_unknown),
            )
            conn.execute("DELETE FROM sources WHERE id IN (?,?)", (sid_a, sid_b))
