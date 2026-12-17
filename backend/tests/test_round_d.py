"""v2026-12-17d 回归：显式发送授权、来源证据、详情行绑定、事务持久化与排序语义。"""
from __future__ import annotations

import asyncio
import time
from typing import Any

import httpx
import pytest

from app import db, deferred, feed, repo, selector, settings_store, sites, sites_javdb
from app.api import downloads
from app.main import app

GIB = 1024**3


def _clear_tables() -> None:
    with db.session() as conn:
        for table in ("deferred_downloads", "download_log", "downloaded_codes", "source_items",
                      "torrents", "detail_state", "sources", "site_codes"):
            conn.execute(f"DELETE FROM {table}")


def _source(kind: str = "javdb", name: str = "jd") -> int:
    with db.session() as conn:
        return int(conn.execute(
            "INSERT INTO sources(name,url,enabled,kind,params,created_at) VALUES(?,?,?,?,?,?)",
            (name, f"https://example.test/{kind}/{name}", 1, kind, "{}", int(time.time())),
        ).lastrowid)


def _item(infohash: str, size: int, seeders: int = 0, title: str = "TEST-001 1080p",
          tags: str = "1080p", **extra: Any) -> dict[str, Any]:
    item = {
        "infohash": infohash, "title": title, "view_url": f"https://example.test/v/{infohash}",
        "magnet": "magnet:?xt=urn:btih:" + infohash, "size_bytes": size,
        "seeders": seeders, "leechers": 0, "completed": 0, "code": "TEST-001",
        "code_key": "TEST001", "tags": tags, "version_tags": tags,
    }
    item.update(extra)
    return item


class FakeQbit:
    def __init__(self) -> None:
        self.added: list[dict[str, Any]] = []
        self.info_error = False

    async def info(self) -> list[dict[str, Any]]:
        if self.info_error:
            raise RuntimeError("qbit info unavailable")
        return []

    async def categories(self) -> dict[str, Any]:
        return {"suk": {}}

    async def ensure_category_exists(self, name: str) -> None:
        return None

    async def add(self, magnet: str, **kwargs: Any) -> bool:
        self.added.append({"magnet": magnet, **kwargs})
        return True


def _post(path: str, payload: dict[str, Any] | None = None) -> httpx.Response:
    async def run() -> httpx.Response:
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://suk.test") as client:
            return await client.post(path, json=payload or {})

    return asyncio.run(run())


@pytest.fixture(autouse=True)
def _clean() -> None:
    db.init_db()
    _clear_tables()
    yield
    _clear_tables()


def test_immediate_insufficient_seeders_never_creates_or_authorizes_wait(monkeypatch) -> None:
    sid = _source()
    h = "a1" * 20
    repo.upsert_items([_item(h, 8 * GIB, title="TEST-001 2160p", tags="2160p")], source_id=sid)
    fake = FakeQbit()
    monkeypatch.setattr(downloads, "shared_client", lambda: fake)

    async def live(rows):
        return {h: {"seeders": 0, "leechers": 0, "completed": 0}}

    monkeypatch.setattr(selector, "live_stats", live)
    r = _post("/api/downloads", {"infohash": h})
    assert r.status_code == 409
    assert r.json()["code"] == "availability_insufficient"
    assert fake.added == []
    with db.session() as conn:
        assert conn.execute("SELECT COUNT(*) FROM deferred_downloads").fetchone()[0] == 0


def test_duplicate_check_unavailable_refuses_add(monkeypatch) -> None:
    sid = _source()
    h = "a2" * 20
    repo.upsert_items([_item(h, 8 * GIB, title="TEST-001 2160p", tags="2160p")], source_id=sid)
    fake = FakeQbit()
    fake.info_error = True
    monkeypatch.setattr(downloads, "shared_client", lambda: fake)
    r = _post("/api/downloads", {"infohash": h})
    assert r.status_code == 503
    assert r.json()["code"] == "duplicate_check_unavailable"
    assert fake.added == []


def test_explicit_wait_records_authorization_evidence_and_destination() -> None:
    sid = _source()
    h = "a3" * 20
    repo.upsert_items([_item(h, 8 * GIB, title="TEST-001 2160p", tags="2160p")], source_id=sid)
    settings_store.set_many({"qbit.savepath": "/downloads/registered", "qbit.category": "suk"})
    old_alive = deferred.LOOP_ALIVE
    deferred.LOOP_ALIVE = True
    try:
        out = asyncio.run(deferred.register_wait(repo.get(h)))
    finally:
        deferred.LOOP_ALIVE = old_alive
    assert out["ok"] is True and out["http"] == 202
    with db.session() as conn:
        row = dict(conn.execute("SELECT * FROM deferred_downloads WHERE infohash=?", (h,)).fetchone())
    assert row["policy_state"] == "authorized"
    assert row["auth_kind"] == "explicit_wait"
    assert row["auth_hash"] == h
    assert row["auth_policy_version"] == deferred.AUTH_POLICY_VERSION
    assert row["auth_savepath"] == "/downloads/registered"
    assert row["auth_category"] == "suk"

    # Settings changed later must not redirect this already authorized send.
    fake = FakeQbit()
    new_settings = {"qbit.savepath": "/downloads/changed", "qbit.category": "other"}
    asyncio.run(deferred._send_one(fake, row, new_settings, now=int(time.time())))
    assert fake.added and fake.added[0]["savepath"] == "/downloads/registered"
    assert fake.added[0]["category"] == "suk"


def test_migration_demotes_authorized_rows_without_auth_evidence() -> None:
    sid = _source()
    h = "a4" * 20
    with db.session() as conn:
        conn.execute(
            """INSERT INTO deferred_downloads(infohash, code_key, code, title, size_bytes,
                   status, policy_state, auth_kind, auth_at, attempts, first_at, last_at, next_at)
               VALUES(?,?,?,?,?,'waiting','authorized',NULL,0,0,?,?,?)""",
            (h, "TEST001", "TEST-001", "x", 8 * GIB, 100, 100, 0),
        )
    db.init_db()
    with db.session() as conn:
        row = dict(conn.execute("SELECT * FROM deferred_downloads WHERE infohash=?", (h,)).fetchone())
    assert row["policy_state"] == "legacy_review"
    assert row["auth_kind"] is None


def test_source_evidence_overlay_and_peer_semantics() -> None:
    jd = _source("javdb", "jd")
    rss = _source("nyaa", "rss")
    h = "a5" * 20
    repo.upsert_items([_item(h, 8 * GIB, title="TEST-001 2160p", tags="2160p")], source_id=jd)
    # Same hash observed by RSS with different own evidence; must not overwrite JavDB title globally.
    repo.upsert_items([_item(h, 5 * GIB, title="TEST-001 1080p", tags="1080p")], source_id=rss)
    with db.session() as conn:
        g = dict(conn.execute("SELECT title,size_bytes,seeders FROM torrents WHERE infohash=?", (h,)).fetchone())
    assert g["title"] == "TEST-001 2160p"
    assert g["size_bytes"] == 8 * GIB

    jd_rows = repo.versions_for_codes(["TEST001"], source_id=jd)
    rss_rows = repo.versions_for_codes(["TEST001"], source_id=rss)
    assert jd_rows["TEST001"][0]["size_bytes"] == 8 * GIB
    assert jd_rows["TEST001"][0]["title"] == "TEST-001 2160p"
    assert rss_rows["TEST001"][0]["size_bytes"] == 5 * GIB
    assert rss_rows["TEST001"][0]["title"] == "TEST-001 1080p"

    # JavDB zero peers never erase a known scrape count.
    repo.upsert_items([_item(h, 8 * GIB, seeders=8, title="TEST-001 2160p", tags="2160p")], source_id=jd)
    repo.upsert_items([_item(h, 8 * GIB, seeders=0, title="TEST-001 2160p", tags="2160p")], source_id=jd)
    assert repo.get(h)["seeders"] == 8
    # Non-JavDB confirmed zero is a real observation and must update.
    repo.upsert_items([_item(h, 5 * GIB, seeders=0, title="TEST-001 1080p", tags="1080p")], source_id=rss)
    assert repo.get(h)["seeders"] == 0


def test_quality_ignores_work_title_and_generic_hd_is_not_720p() -> None:
    q = selector.quality_of({"title": "TEST-001 1080p", "work_title": "TEST-001 2160p 4K",
                             "version_tags": "1080p"})
    assert q["tier"] == 3 and q["label"].startswith("1080p")
    hd = selector.quality_of({"title": "TEST-001", "version_tags": "HD"})
    assert hd["tier"] == 0 and "高清" in hd["label"]
    both = selector.quality_of({"title": "TEST-001", "version_tags": "HD|1080p"})
    assert both["tier"] == 3 and both["label"].startswith("1080p")


def test_dom_rows_bind_own_size_tags_and_time_and_prioritize_valid_among_45() -> None:
    h_good = "b1" * 20
    rows = []
    for i in range(44):
        h_big = f"{i + 100:040x}"
        rows.append(
            f'<div class="item"><div class="magnet-name" data-size="11GiB">'
            f'<a href="magnet:?xt=urn:btih:{h_big}">2160p</a></div></div>'
        )
    rows.append(
        '<div class="item"><div class="magnet-name" data-size="5GiB">'
        f'<a href="magnet:?xt=urn:btih:{h_good}">1080p</a></div>'
        '<span class="tag">1080p</span><span class="time" data-time="2026-12-01 10:00:00+08:00"></span></div>'
    )
    list_html = """<html><body><div class="movie-list"><a href="/v/GOOD1" class="box">
      <div class="video-title"><strong>GOOD-001</strong> Work</div><div class="meta">2026-10-06</div>
      </a></div></body></html>"""
    detail_html = '<html><body><h2 class="title">GOOD-001 Work</h2>' + "".join(rows) + "</body></html>"

    async def fake_get(url, **kwargs):
        return (detail_html if "/v/" in url else list_html).encode(), "text/html", url

    monkeypatch = pytest.MonkeyPatch()
    monkeypatch.setattr(sites.net, "get", fake_get)
    try:
        stats: dict[str, Any] = {}
        items = asyncio.run(sites.fetch("javdb", {"id": 901, "kind": "javdb",
                                                 "params": {"scope": "censored", "pages": 1}},
                                        stats_out=stats))
    finally:
        monkeypatch.undo()
    by_hash = {it["infohash"]: it for it in items}
    assert h_good in by_hash
    good = by_hash[h_good]
    assert good["size_bytes"] == 5 * GIB
    assert good["work_title"].startswith("GOOD-001")
    assert "1080p" in good["version_tags"]
    assert stats["anchors_total"] == 45
    assert stats["anchors_duplicate"] == 0
    assert stats["anchors_truncated"] == 5
    assert stats["anchors_submitted"] == 40
    assert stats["detail_requests"] == 1 and stats["http_requests"] == 2


def test_javdb_429_stops_remaining_details_and_counts_requests() -> None:
    list_html = """<html><body><div class="movie-list">
      <a href="/v/ONE1" class="box"><div class="video-title"><strong>ONE-001</strong> A</div><div class="meta">2026-10-06</div></a>
      <a href="/v/TWO2" class="box"><div class="video-title"><strong>TWO-002</strong> B</div><div class="meta">2026-10-07</div></a>
    </div></body></html>"""

    async def fake_get(url, **kwargs):
        if "/v/" in url:
            raise RuntimeError("429 Too Many Requests")
        return list_html.encode(), "text/html", url

    old = sites.net.get
    sites.net.get = fake_get
    try:
        stats: dict[str, Any] = {}
        items = asyncio.run(sites.fetch("javdb", {"id": 902, "kind": "javdb",
                                                 "params": {"scope": "censored", "pages": 1}},
                                        stats_out=stats))
    finally:
        sites.net.get = old
    assert items == []
    assert stats["stopped_early"] == 1
    assert stats["detail_requests"] == 1
    assert stats["http_requests"] == 2
    assert stats["details_failed"] == 1


def test_atomic_persistence_rolls_back_partial_rows_and_marks_detail_failed(monkeypatch) -> None:
    sid = _source("javdb", "jd")
    h = "b2" * 20
    with db.session() as conn:
        conn.execute(
            "INSERT INTO detail_state(source_id,detail_key,code_key,last_attempt_at,last_result) VALUES(?,?,?,?,?)",
            (sid, "/v/ROLL1", "TEST001", int(time.time()), "attempt"),
        )

    async def fake_fetch(*args, **kwargs):
        stats = kwargs.get("stats_out")
        stats["details_planned"] = 1
        stats["details_success"] = 1
        stats["_detail_success"] = [{"detail_key": "/v/ROLL1", "code_key": "TEST001", "result": "stored", "ttl": 86400}]
        return [_item(h, 8 * GIB, title="TEST-001 2160p", tags="2160p", detail_key="/v/ROLL1")]

    original_upsert = repo.upsert_items

    def boom(items, source_id=None, stats_out=None):
        original_upsert(items, source_id=source_id, stats_out=stats_out)
        raise RuntimeError("disk I/O failure")

    monkeypatch.setattr(sites, "fetch", fake_fetch)
    monkeypatch.setattr(repo, "upsert_items", boom)
    source = {"id": sid, "name": "jd", "kind": "javdb", "url": "https://example.test/jd", "params": {}}
    out = asyncio.run(feed.refresh_source(source))
    assert out["ok"] is False
    with db.session() as conn:
        assert conn.execute("SELECT COUNT(*) FROM torrents WHERE infohash=?", (h,)).fetchone()[0] == 0
        st = dict(conn.execute("SELECT * FROM detail_state WHERE source_id=? AND detail_key=?", (sid, "/v/ROLL1")).fetchone())
    assert st["last_result"] == "persist_failed"
    assert st["last_success_at"] is None
    assert st["cooldown_until"] > 0


def test_selector_65_oversized_plus_4k_and_1080p_recommends_4k_even_lower_seeders() -> None:
    sid = _source("nyaa", "n")
    items = []
    for i in range(65):
        h = f"{i:040x}"
        items.append(_item(h, 25 * GIB, seeders=100, title=f"TEST-001 2160p {i}", tags="2160p"))
    h4k, h1080 = "d1" * 20, "d2" * 20
    items.append(_item(h4k, 8 * GIB, seeders=3, title="TEST-001 2160p", tags="2160p"))
    items.append(_item(h1080, 5 * GIB, seeders=30, title="TEST-001 1080p", tags="1080p"))
    repo.upsert_items(items, source_id=sid)
    rows = selector.version_rows("TEST001")
    stats = {h4k: {"seeders": 3, "leechers": 0, "completed": 1},
             h1080: {"seeders": 30, "leechers": 0, "completed": 1}}
    out = selector.recommend(rows, stats, threshold=2)
    assert len(rows) == 67
    assert out["recommended_hash"] == h4k
    by_hash = {it["infohash"]: it for it in out["items"]}
    assert by_hash[h4k]["sendable"] is True
    assert by_hash[h1080]["sendable"] is True


def test_group_time_fields_and_cursor_signature_invalidation(monkeypatch) -> None:
    sid = _source("nyaa", "n")
    h1, h2 = "e1" * 20, "e2" * 20
    repo.upsert_items([
        _item(h1, 5 * GIB, title="TEST-001 1080p A", torrent_posted_at=1_700_000_000,
              source_published_at=1_700_000_000, time_kind="source_published", time_precision="second"),
        _item(h2, 5 * GIB, title="TEST-001 1080p B", torrent_posted_at=1_700_000_500,
              source_published_at=1_700_000_500, time_kind="source_published", time_precision="second"),
    ], source_id=sid)
    rows, total = repo.list_torrents(page=1, limit=10, source_id=sid, sort="date")
    assert total == 1
    from app.api.feed import serialize
    data = serialize(rows[0])
    assert data["group_time_at"] == 1_700_000_500
    assert data["group_time_hash"] == h2
    assert data["group_time_kind"] == "source_published"

    # Cursor issued for one sort/filter signature is rejected under another.
    rows1, _ = repo.list_torrents(page=1, limit=1, source_id=sid, sort="date")
    from app import repo_list
    cursor = rows1[-1]["_cursor"]
    with pytest.raises(repo_list.CursorInvalid):
        repo.list_torrents(page=2, limit=1, source_id=sid, sort="published", cursor=cursor)

def test_mark_run_persists_new_fetch_counters_and_drops_unknown(monkeypatch) -> None:
    from app import sources

    _clear_tables()
    sid = _source("javdb", "stats")
    sources.mark_run(sid, count=1, new=1, stats={
        "http_requests": 12, "detail_requests": 10, "detail_cache_hits": 2,
        "signal_changed": 3, "anchors_total": 80, "anchors_invalid": 4,
        "anchors_duplicate": 2, "anchors_truncated": 5, "anchors_submitted": 40,
        "stopped_early": 0, "backfill_requests": 4, "versions_unchanged": 7,
        "detail_state_committed": 9, "works_unique": 30,
        "secret_url": "https://user:pass@example.test/sub?token=x", "note": "not numeric",
    })
    with db.session() as conn:
        row = conn.execute("SELECT last_stats FROM sources WHERE id=?", (sid,)).fetchone()
    import json
    saved = json.loads(row["last_stats"])
    assert saved["http_requests"] == 12
    assert saved["detail_requests"] == 10
    assert saved["detail_cache_hits"] == 2
    assert saved["anchors_submitted"] == 40
    assert saved["detail_state_committed"] == 9
    assert saved["backfill_requests"] == 4
    assert "secret_url" not in saved and "note" not in saved


def test_feed_status_alive_while_long_source_running(monkeypatch) -> None:
    now = time.time()
    monkeypatch.setattr(feed, "LAST_TICK", now - 500)
    monkeypatch.setattr(feed, "RUNNING_SOURCE_ID", 13)
    monkeypatch.setattr(feed, "RUNNING_SINCE", now - 60)
    st = feed.status()
    assert st["alive"] is True
    assert st["running_source_id"] == 13
    # A genuinely stuck source still flips to not alive after the 900s grace.
    monkeypatch.setattr(feed, "RUNNING_SINCE", now - 1000)
    assert feed.status()["alive"] is False
    monkeypatch.setattr(feed, "RUNNING_SOURCE_ID", None)
    monkeypatch.setattr(feed, "RUNNING_SINCE", 0)
    assert feed.status()["alive"] is False
