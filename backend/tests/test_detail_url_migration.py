"""Old-DB migration must not fill a JavDB source URL from another work's rating URL."""
from __future__ import annotations

import asyncio
import json
import sqlite3
import time
from typing import Any, Iterator

import httpx
import pytest

from app import config, db, net, repo, schema, settings_store
from app.main import app

NOW = 1_790_000_000
GIB = 1024 ** 3
HASH = "1" * 40
RATING_BBB = "https://rating.invalid/BBB002"
RATING_AAA = "https://rating.invalid/AAA111"


def _call(method: str, path: str, **kwargs: Any) -> httpx.Response:
    async def run() -> httpx.Response:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://suk.test") as client:
            return await client.request(method, path, **kwargs)
    return asyncio.run(run())


def _legacy_db(
    path,
    *,
    source_title: str | None = "AAA-111 local",
    source_key: str | None = "AAA111",
    source_url: str | None = None,
    rating_key: str = "BBB002",
    rating_url: str | None = RATING_BBB,
    url_marker: bool = False,
) -> None:
    conn = sqlite3.connect(path)
    conn.executescript(schema.SCHEMA)
    t_cols = {r[1] for r in conn.execute("PRAGMA table_info(torrents)")}
    if "source_id" not in t_cols:
        conn.execute("ALTER TABLE torrents ADD COLUMN source_id INTEGER")
    conn.execute(
        "INSERT INTO sources(id,name,url,enabled,kind,params,created_at) VALUES(?,?,?,?,?,?,?)",
        (201, "JavDB legacy", "javdb://legacy", 1, "javdb", json.dumps({"scope": "censored"}), NOW),
    )
    conn.execute(
        "INSERT INTO sources(id,name,url,enabled,kind,params,created_at) VALUES(?,?,?,?,?,?,?)",
        (202, "SUK owner", "https://suk.invalid/rss", 1, "nyaa", "{}", NOW),
    )
    conn.execute(
        """INSERT INTO torrents(infohash,title,view_url,code,code_key,size_bytes,
               seeders,leechers,completed,published_at,first_seen,last_seen,
               source_id,desc_text,samples,detail_at,trusted,time_kind,time_precision,time_source)
           VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
        (HASH, "BBB-002 owner", "https://owner.invalid/view", "BBB-002", "BBB002",
         4 * GIB, 1, 1, 1, NOW - 60, NOW - 60, NOW - 60, 202,
         "old global desc", json.dumps(["old global sample"]), NOW, 1,
         "source_published", "second", "synthetic"),
    )
    conn.execute(
        """INSERT INTO source_items(source_id,infohash,source_code_key,first_at,posted_at,
               title,url,size_bytes,magnet,version_title_raw,time_kind,time_precision,time_source)
           VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)""",
        (201, HASH, source_key, NOW - 60, NOW - 60, source_title, source_url,
         4 * GIB, f"magnet:?xt=urn:btih:{HASH}", source_title,
         "source_published", "second", "synthetic"),
    )
    if rating_url is not None:
        conn.execute(
            "INSERT INTO code_ratings(code_key,status,url) VALUES(?,?,?)",
            (rating_key, "ok", rating_url),
        )
    if url_marker:
        conn.execute(
            "INSERT INTO settings(key,value,updated_at) VALUES('migration.source_items_url','1',?)",
            (NOW,),
        )
    conn.commit()
    conn.close()


@pytest.fixture
def fresh_db(tmp_path, monkeypatch: pytest.MonkeyPatch) -> Iterator[list[str]]:
    monkeypatch.setattr(config, "DB_PATH", tmp_path / "detail-url.db")
    calls: list[str] = []

    async def fake_get(url: str, *args: Any, **kwargs: Any) -> tuple[bytes, str, str]:
        calls.append(str(url))
        body = f"<html><body><div id='torrent-description'>{url}</div></body></html>"
        return body.encode("utf-8"), "text/html", str(url)

    monkeypatch.setattr(net, "get", fake_get)
    yield calls


def _snapshot() -> dict[str, Any]:
    with db.session() as conn:
        torrent = dict(conn.execute(
            """SELECT infohash, source_id, code, code_key, view_url, desc_text, samples, detail_at
                 FROM torrents WHERE infohash=?""", (HASH,)
        ).fetchone())
        items = [dict(r) for r in conn.execute(
            """SELECT source_id, infohash, source_code_key, source_code_state, title, url,
                      category_id, category_name, source_scope
                 FROM source_items WHERE infohash=? ORDER BY source_id""", (HASH,)
        ).fetchall()]
    return {"torrent": torrent, "source_items": items}


def _init() -> None:
    db.init_db()
    settings_store.set_many({"auth.enabled": False})


def _detail(h: str, source_id: int | None = None, *, refresh: bool = False) -> dict[str, Any]:
    params: dict[str, Any] = {}
    if source_id is not None:
        params["source_id"] = source_id
    if refresh:
        params["refresh"] = "true"
    res = _call("GET", f"/api/torrents/{h}", params=params)
    assert res.status_code == 200, res.text
    return res.json()


def test_new_legacy_migration_does_not_fill_other_work_rating_url(
    fresh_db, monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls = fresh_db
    _legacy_db(config.DB_PATH, source_url=None, rating_key="BBB002", rating_url=RATING_BBB)
    _init()
    snap = _snapshot()
    jd = next(r for r in snap["source_items"] if r["source_id"] == 201)
    assert jd["url"] is None
    assert jd["source_code_key"] == "AAA111"
    before = _snapshot()
    _init()
    assert _snapshot() == before
    # Source detail refresh must not borrow global BBB002 rating URL.
    out = _detail(HASH, 201, refresh=True)
    assert calls == []
    assert out["source_id"] == 201
    assert out["code_key"] == "AAA111"
    assert out["view_url"] == ""
    assert out["desc_text"] == ""
    # Global projection remains readable and unchanged.
    assert _snapshot()["torrent"] == before["torrent"]
    global_view = _detail(HASH)
    assert global_view["desc_text"] == "old global desc"
    assert global_view["samples"] == ["old global sample"]
    assert calls == []


def test_new_legacy_migration_fills_only_verified_source_identity_url(
    fresh_db, monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls = fresh_db
    _legacy_db(config.DB_PATH, source_url=None, rating_key="AAA111", rating_url=RATING_AAA)
    _init()
    snap = _snapshot()
    jd = next(r for r in snap["source_items"] if r["source_id"] == 201)
    assert jd["url"] == RATING_AAA
    before = _snapshot()
    _init()
    assert _snapshot() == before
    out = _detail(HASH, 201, refresh=True)
    assert calls == [RATING_AAA]
    assert out["source_id"] == 201 and out["code_key"] == "AAA111"
    assert out["view_url"] == RATING_AAA
    assert out["desc_text"] == RATING_AAA
    # Source refresh never overwrites the shared global detail row.
    assert _snapshot()["torrent"] == before["torrent"]
    assert _detail(HASH)["desc_text"] == "old global desc"
    assert calls == [RATING_AAA]


def test_already_backfilled_wrong_url_is_corrected_and_not_refreshed(
    fresh_db, monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls = fresh_db
    _legacy_db(
        config.DB_PATH, source_url=RATING_BBB, rating_key="BBB002",
        rating_url=RATING_BBB, url_marker=True,
    )
    _init()
    snap = _snapshot()
    jd = next(r for r in snap["source_items"] if r["source_id"] == 201)
    assert jd["url"] is None
    assert jd["source_code_key"] == "AAA111"
    before = _snapshot()
    _init()
    assert _snapshot() == before
    out = _detail(HASH, 201, refresh=True)
    assert calls == []
    assert out["code_key"] == "AAA111" and out["view_url"] == ""
    assert out["desc_text"] == ""
    assert _snapshot()["torrent"] == before["torrent"]
    assert _detail(HASH)["desc_text"] == "old global desc"


def test_already_backfilled_reliable_source_url_is_preserved_and_used(
    fresh_db, monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls = fresh_db
    reliable = "https://collected.invalid/view/AAA111"
    _legacy_db(
        config.DB_PATH, source_url=reliable, rating_key="AAA111",
        rating_url=RATING_AAA, url_marker=True,
    )
    _init()
    snap = _snapshot()
    jd = next(r for r in snap["source_items"] if r["source_id"] == 201)
    assert jd["url"] == reliable
    before = _snapshot()
    _init()
    assert _snapshot() == before
    out = _detail(HASH, 201, refresh=True)
    assert calls == [reliable]
    assert out["view_url"] == reliable and out["code_key"] == "AAA111"
    assert out["desc_text"] == reliable
    assert _snapshot()["torrent"] == before["torrent"]


def test_ambiguous_old_url_without_source_identity_is_kept_but_not_used(
    fresh_db, monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls = fresh_db
    old_url = "https://legacy.invalid/view/unknown"
    _legacy_db(
        config.DB_PATH, source_title=None, source_key="BBB002",
        source_url=old_url, rating_key="BBB002", rating_url=RATING_BBB,
        url_marker=True,
    )
    _init()
    snap = _snapshot()
    jd = next(r for r in snap["source_items"] if r["source_id"] == 201)
    # Historical raw value is not deleted when ownership cannot be verified.
    assert jd["url"] == old_url
    before = _snapshot()
    _init()
    assert _snapshot() == before
    # Without verifiable source identity, no address is usable for refresh/display.
    out = _detail(HASH, 201, refresh=True)
    assert calls == []
    assert out["view_url"] == ""
    assert _snapshot()["torrent"] == before["torrent"]


def test_trusted_titleless_source_identity_keeps_reliable_url(
    fresh_db, monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls = fresh_db
    _init()
    with db.session() as conn:
        conn.execute(
            "INSERT INTO sources(id,name,url,enabled,kind,params,created_at) VALUES(?,?,?,?,?,?,?)",
            (301, "JavDB trust", "javdb://trust", 1, "javdb", "{}", NOW),
        )
        conn.execute(
            """INSERT INTO source_items(source_id,infohash,source_code_key,source_code_state,
                   first_at,title,url,size_bytes,magnet,time_kind,time_precision,time_source)
               VALUES(?,?,?,?,?,?,?,?,?,?,?,?)""",
            (301, HASH, "TRUST-101", "source", NOW - 60, "", RATING_AAA,
             4 * GIB, f"magnet:?xt=urn:btih:{HASH}", "source_published", "second", "synthetic"),
        )
        conn.execute(
            """INSERT INTO torrents(infohash,title,view_url,code,code_key,size_bytes,
                   published_at,first_seen,last_seen,source_id,desc_text,samples,detail_at)
               VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (HASH, "TRUST-101 owner", "https://owner.invalid/view", "TRUST-101", "TRUST101",
             4 * GIB, NOW - 60, NOW - 60, NOW - 60, 202, "old global desc",
             json.dumps(["old global sample"]), NOW),
        )
    before = _snapshot()
    _init()
    assert _snapshot() == before
    out = _detail(HASH, 301, refresh=True)
    assert calls == [RATING_AAA]
    assert out["view_url"] == RATING_AAA
    assert out["code_key"] == "TRUST-101"
