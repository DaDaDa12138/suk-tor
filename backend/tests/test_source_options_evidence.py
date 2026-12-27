"""Synthetic per-source SourceOption time/release evidence regressions.

Local synthetic DB only: no production, network, credentials, or browser.
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import time
from datetime import datetime
from typing import Any
from zoneinfo import ZoneInfo

import httpx
import pytest

from app import config, db, repo, selector, settings_store
from app.main import app

GIB = 1024 ** 3
SH = ZoneInfo("Asia/Shanghai")


def _ts(y: int, m: int, d: int, h: int = 0, mi: int = 0, s: int = 0) -> int:
    return int(datetime(y, m, d, h, mi, s, tzinfo=SH).timestamp())


def _hash(code: str) -> str:
    return hashlib.sha1(code.encode()).hexdigest()


def _call(method: str, path: str) -> httpx.Response:
    async def run() -> httpx.Response:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://suk.test") as client:
            response = await client.request(method, path)
            assert response.status_code == 200, response.text
            return response

    return asyncio.run(run())


@pytest.fixture
def local_db(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "DB_PATH", tmp_path / "source-options.db")
    settings_store.invalidate()
    db.init_db()
    settings_store.set_many({"auth.enabled": False})
    settings_store.invalidate()
    yield
    settings_store.invalidate()


def _source(name: str, kind: str) -> int:
    with db.session() as conn:
        return int(conn.execute(
            "INSERT INTO sources(name,url,enabled,kind,params,created_at) VALUES(?,?,?,?,?,?)",
            (name, f"https://example.invalid/{name}", 1, kind, "{}", int(time.time())),
        ).lastrowid)


def _item(h: str, code: str, **extra: Any) -> dict[str, Any]:
    item = {
        "infohash": h,
        "title": f"{code} 1080p",
        "view_url": f"https://example.invalid/v/{h}",
        "magnet": "magnet:?xt=urn:btih:" + h,
        "size_bytes": 5 * GIB,
        "seeders": 1,
        "leechers": 0,
        "completed": 0,
        "code": code,
        "code_key": code.replace("-", ""),
        "tags": "1080p",
        "version_tags": "1080p",
        "published_at": 1_700_000_000,
    }
    item.update(extra)
    return item


def _javbus_item(h: str, code: str, raw: str, day_ts: int) -> dict[str, Any]:
    return _item(
        h, code, published_at=day_ts, torrent_posted_at=0,
        source_published_at=day_ts, time_kind="source_published",
        time_precision="day", time_source="javbus_share_date", time_raw=raw,
    )


def _nyaa_item(h: str, code: str, upload: int) -> dict[str, Any]:
    return _item(
        h, code, published_at=upload, torrent_posted_at=upload,
        source_published_at=upload, time_kind="source_published",
        time_precision="second", time_source="rss_pubdate",
        time_raw="2026-10-07 12:34:56",
    )


def test_source_option_same_hash_javbus_conflict_and_nyaa_second_precision_api(
    local_db,
) -> None:
    jb = _source("JavBus 主源", "javbus")
    ny = _source("Nyaa 镜像", "nyaa")
    code = "JBO-001"
    h = _hash(code)
    share_day = _ts(2026, 10, 6)
    upload = _ts(2026, 10, 7, 12, 34, 56)
    jb_release = _ts(2026, 9, 30)

    # Same hash: JavBus owner has conflicting day share dates; Nyaa has a
    # trusted second-precision torrent upload.  Global torrent time follows Nyaa.
    repo.upsert_items([_javbus_item(h, code, "2026-10-06", share_day)], source_id=jb)
    repo.upsert_items([_javbus_item(h, code, "2026-10-07", _ts(2026, 10, 7))], source_id=jb)
    repo.upsert_items([_nyaa_item(h, code, upload)], source_id=ny)
    with db.session() as conn:
        conn.execute(
            "UPDATE source_items SET first_at=? WHERE source_id=? AND infohash=?",
            (1111, jb, h),
        )
        conn.execute(
            "UPDATE source_items SET first_at=? WHERE source_id=? AND infohash=?",
            (2222, ny, h),
        )
        conn.execute(
            "INSERT INTO site_codes(code_key, source_id, release_at) VALUES(?,?,?)",
            ("JBO001", jb, jb_release),
        )
        conn.execute(
            """INSERT INTO source_works
               (source_id, work_key, work_id, title, release_date, release_precision,
                release_at, metadata_status, metadata_revision, observed_at, updated_at)
               VALUES (?,?,?,?,?,?,?,?,?,?,?)""",
            (jb, "JBO-001", "JBO-001", "Synthetic Work", "2026-09-30", "day",
             jb_release, "detail", 1, 100, 100),
        )
        conn.execute(
            "INSERT INTO source_work_versions(source_id, work_key, infohash, first_at, last_at) "
            "VALUES (?,?,?,?,?)",
            (jb, "JBO-001", h, 1111, 1111),
        )
        owner = conn.execute(
            "SELECT source_id FROM torrents WHERE infohash=?", (h,)
        ).fetchone()["source_id"]
        global_time = dict(conn.execute(
            "SELECT torrent_posted_at, source_published_at, time_kind, time_precision, "
            "time_source, time_raw, time_conflict FROM torrents WHERE infohash=?", (h,)
        ).fetchone())
    assert owner == jb
    assert global_time["time_source"] == "rss_pubdate"
    assert global_time["torrent_posted_at"] == upload

    opts = {
        o["source_id"]: o
        for o in selector.source_options([repo.get(h)])[h]
    }
    jb_opt, ny_opt = opts[jb], opts[ny]
    assert jb_opt["via"] == "relation"  # owner with source_items relation
    assert jb_opt["time_source"] == "javbus_share_date"
    assert jb_opt["time_kind"] == "unknown"
    assert jb_opt["time_precision"] == "unknown"
    assert jb_opt["time_conflict"] is True
    assert jb_opt["torrent_posted_at"] is None
    assert jb_opt["source_published_at"] is None
    assert jb_opt["time_date"] is None and jb_opt["time_tz"] is None
    assert jb_opt["time_raw"] == "2026-10-06 | 2026-10-07"
    assert jb_opt["time_is_proxy"] is True
    assert jb_opt["first_at"] == 1111 and jb_opt["first_seen"] == 1111
    assert jb_opt["site_release_at"] == jb_release
    assert jb_opt["release_date"] == jb_release
    assert jb_opt["work"] == {"release_date": "2026-09-30", "release_precision": "day"}

    assert ny_opt["via"] == "relation"
    assert ny_opt["time_source"] == "rss_pubdate"
    assert ny_opt["time_kind"] == "source_published"
    assert ny_opt["time_precision"] == "second"
    assert ny_opt["time_conflict"] is False
    assert ny_opt["torrent_posted_at"] == upload
    assert ny_opt["source_published_at"] == upload
    assert ny_opt["time_date"] is None and ny_opt["time_tz"] is None
    assert ny_opt["time_raw"] == "2026-10-07 12:34:56"
    assert ny_opt["time_is_proxy"] is False
    assert ny_opt["first_at"] == 2222 and ny_opt["first_seen"] == 2222
    assert ny_opt["site_release_at"] is None
    assert ny_opt["release_date"] is None and ny_opt["work"] is None

    # Actual version API and torrent detail API carry the same per-source fields.
    code_body = _call("GET", f"/api/codes/{code}").json()
    api_opts = {
        o["source_id"]: o for o in code_body["items"][0]["source_options"]
    }
    assert api_opts[jb]["time_conflict"] is True
    assert api_opts[jb]["time_source"] == "javbus_share_date"
    assert api_opts[jb]["site_release_at"] == jb_release
    assert api_opts[ny]["time_precision"] == "second"
    assert api_opts[ny]["torrent_posted_at"] == upload
    assert api_opts[ny]["first_at"] == 2222
    detail = _call("GET", f"/api/torrents/{h}").json()
    detail_opts = {o["source_id"]: o for o in detail["source_options"]}
    assert detail_opts[jb]["time_conflict"] is True
    assert detail_opts[ny]["time_source"] == "rss_pubdate"
    assert detail_opts[ny]["source_published_at"] == upload

    # Existing detail source_id contract selects the committed source's own
    # time evidence without changing the response shape.
    detail_jb = _call("GET", f"/api/torrents/{h}?source_id={jb}").json()
    assert detail_jb["source_id"] == jb
    assert detail_jb["time_source"] == "javbus_share_date"
    assert detail_jb["time_kind"] == "unknown"
    assert detail_jb["time_precision"] == "unknown"
    assert detail_jb["time_conflict"] is True
    assert detail_jb["torrent_posted_at"] is None
    assert detail_jb["source_published_at"] is None
    assert bool(detail_jb["time_is_proxy"]) is True
    assert detail_jb["time_raw"] == "2026-10-06 | 2026-10-07"
    assert {o["source_id"]: o for o in detail_jb["source_options"]}[jb]["time_conflict"] is True
    detail_ny = _call("GET", f"/api/torrents/{h}?source_id={ny}").json()
    assert detail_ny["source_id"] == ny
    assert detail_ny["time_source"] == "rss_pubdate"
    assert detail_ny["time_kind"] == "source_published"
    assert detail_ny["time_precision"] == "second"
    assert detail_ny["time_conflict"] is False
    assert detail_ny["torrent_posted_at"] == upload
    assert detail_ny["source_published_at"] == upload
    assert bool(detail_ny["time_is_proxy"]) is False
    assert detail_ny["time_date"] is None and detail_ny["time_tz"] is None
    assert {o["source_id"]: o for o in detail_ny["source_options"]}[ny]["torrent_posted_at"] == upload


def test_source_option_owner_without_relation_uses_true_missing_values(local_db) -> None:
    owner = _source("JavBus 无关系主源", "javbus")
    rel = _source("Nyaa 关联源", "nyaa")
    code = "OWN-002"
    h = _hash(code)
    upload = _ts(2026, 10, 7, 12, 34, 56)
    owner_release = _ts(2026, 9, 1)

    # Owner owns the torrent row but has no source_items relation.  Another
    # source has a relation and its explicit torrent time is global.
    repo.upsert_items([_item(h, code)], source_id=owner)
    repo.upsert_items([_nyaa_item(h, code, upload)], source_id=rel)
    with db.session() as conn:
        conn.execute("DELETE FROM source_items WHERE source_id=? AND infohash=?", (owner, h))
        conn.execute(
            "UPDATE source_items SET first_at=? WHERE source_id=? AND infohash=?",
            (3333, rel, h),
        )
        conn.execute(
            "INSERT INTO site_codes(code_key, source_id, release_at) VALUES(?,?,?)",
            ("OWN002", owner, owner_release),
        )
        conn.execute(
            "UPDATE torrents SET first_seen=9999 WHERE infohash=?", (h,)
        )
        # Even global row has trusted Nyaa time, owner option must not borrow it.
        conn.execute(
            "UPDATE torrents SET torrent_posted_at=?, source_published_at=?, "
            "time_kind='source_published', time_precision='second', "
            "time_source='rss_pubdate', time_raw='global-raw', time_conflict=0 "
            "WHERE infohash=?",
            (upload, upload, h),
        )

    opts = {o["source_id"]: o for o in selector.source_options([repo.get(h)])[h]}
    assert opts[owner]["via"] == "owner"
    owner_opt = opts[owner]
    assert owner_opt["evidence_source"] == "global"  # legacy owner marker
    assert owner_opt["time_source"] == "unknown"
    assert owner_opt["time_kind"] == "unknown"
    assert owner_opt["time_precision"] == "unknown"
    assert owner_opt["time_conflict"] is False
    assert owner_opt["torrent_posted_at"] is None
    assert owner_opt["source_published_at"] is None
    assert owner_opt["time_date"] is None and owner_opt["time_tz"] is None
    assert owner_opt["time_raw"] == ""
    assert owner_opt["time_is_proxy"] is True
    assert owner_opt["first_at"] is None and owner_opt["first_seen"] is None
    assert owner_opt["site_release_at"] is None
    assert owner_opt["release_date"] is None and owner_opt["work"] is None

    # The related Nyaa source keeps its own trusted second-precision evidence.
    rel_opt = opts[rel]
    assert rel_opt["time_source"] == "rss_pubdate"
    assert rel_opt["time_precision"] == "second"
    assert rel_opt["torrent_posted_at"] == upload
    assert rel_opt["source_published_at"] == upload
    assert rel_opt["time_is_proxy"] is False
    assert rel_opt["first_at"] == 3333

    code_body = _call("GET", f"/api/codes/{code}").json()
    api_opts = {o["source_id"]: o for o in code_body["items"][0]["source_options"]}
    assert api_opts[owner]["via"] == "owner"
    assert api_opts[owner]["source_published_at"] is None
    assert api_opts[owner]["time_is_proxy"] is True
    assert api_opts[owner]["first_at"] is None
    assert api_opts[rel]["torrent_posted_at"] == upload
