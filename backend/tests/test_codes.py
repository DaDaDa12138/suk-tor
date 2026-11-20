import asyncio
import time

import httpx
import pytest

from app import db, numbering, repo
from app.main import app


def call(method: str, path: str, **kw):
    async def run():
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://t") as client:
            return await client.request(method, path, **kw)

    return asyncio.run(run())


def _seed(infohash: str, title: str, *, code: str, key: str, published: int | None = None) -> None:
    now = published or int(time.time())
    with db.session() as conn:
        conn.execute(
            """INSERT OR REPLACE INTO torrents(
                   infohash, title, view_url, size_bytes, seeders, leechers, published_at,
                   first_seen, last_seen, code, code_key)
               VALUES(?,?,?,?,?,?,?,?,?,?,?)""",
            (infohash, title, "https://example/view/1", 1024, 1, 0, now, now, now, code, key),
        )


def test_record_code_accumulates_and_reblocks() -> None:
    repo.record_code("SSIS858", "SSIS-858", infohash="a" * 40, title="t1")
    repo.record_code("SSIS858", "SSIS-858", infohash="b" * 40, title="t2", status="exists")
    rows, total = repo.list_downloaded_codes()
    assert total == 1
    row = rows[0]
    assert row["times"] == 2
    assert row["status"] == "exists"
    assert row["infohash"] == "b" * 40
    assert row["blocked"] == 1

    repo.unblock_code("SSIS858")
    assert repo.code_blocked_set() == set()
    assert repo.code_downloaded("SSIS858") is True  # 解除只是不再挡，还知道下过

    repo.record_code("SSIS858", "SSIS-858", status="added")
    assert repo.code_blocked_set() == {"SSIS858"}
    assert repo.list_downloaded_codes()[0][0]["times"] == 3


def test_unblock_all_and_search() -> None:
    repo.record_code("SSIS858", "SSIS-858")
    repo.record_code("ABW249", "ABW-249")
    assert len(repo.code_blocked_set()) == 2
    assert repo.list_downloaded_codes("abw")[1] == 1
    assert repo.unblock_all_codes() == 2
    assert repo.code_blocked_set() == set()


def test_api_add_export_and_delete() -> None:
    r = call("POST", "/api/downloaded-codes", json={"code": "FC2-PPV-5004007"})
    assert r.status_code == 200, r.text
    key = r.json()["code_key"]
    assert key == numbering.parse_code("FC2-PPV-5004007")[1]

    body = call("GET", "/api/downloaded-codes").json()
    assert body["total"] == 1
    assert body["blocked"] == 1
    assert body["items"][0]["code"] == "FC2-PPV-5004007"

    csv_resp = call("GET", "/api/downloaded-codes/export")
    assert csv_resp.status_code == 200
    assert "code_key" in csv_resp.text
    assert key in csv_resp.text

    assert call("POST", "/api/downloaded-codes", json={"code": "??"}).status_code == 400
    assert call("DELETE", f"/api/downloaded-codes/{key}").status_code == 200
    assert call("DELETE", "/api/downloaded-codes/NOPE").status_code == 404
    assert repo.code_blocked_set() == set()


def test_migration_backfills_from_download_log() -> None:
    _seed("c" * 40, "+++ SSIS-858 4K", code="SSIS-858", key="SSIS858")
    with db.session() as conn:
        conn.execute("DELETE FROM downloaded_codes")
        conn.execute("DELETE FROM settings WHERE key LIKE 'migration.downloaded_codes%'")
        conn.execute(
            "INSERT INTO download_log(infohash, added_at, status, finished_at) VALUES(?,?,?,?)",
            ("c" * 40, 1000, "completed", 2000),
        )
        db._migrate(conn)
        row = conn.execute("SELECT * FROM downloaded_codes WHERE code_key='SSIS858'").fetchone()
    assert row is not None
    assert row["status"] == "completed"
    assert row["finished_at"] == 2000
    assert row["blocked"] == 1


def test_record_code_for_skips_items_without_code() -> None:
    _seed("d" * 40, "no code here", code=None, key=None)
    repo.record_code_for("d" * 40, status="added")
    assert repo.list_downloaded_codes()[1] == 0


def test_mark_removed_keeps_code_blocked() -> None:
    _seed("e" * 40, "+++ ABW-249", code="ABW-249", key="ABW249")
    repo.log_download("e" * 40, qbit_hash="e" * 40, savepath="/d", category="suk", status="added")
    repo.record_code_for("e" * 40, status="added")
    repo.mark_removed("e" * 40)
    row = repo.list_downloaded_codes()[0][0]
    assert row["status"] == "removed"
    assert row["blocked"] == 1
