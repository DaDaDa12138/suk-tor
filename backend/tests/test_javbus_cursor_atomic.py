from __future__ import annotations

import asyncio
import time
from typing import Any

from app import collect_reasons as cr
from app import db, feed, repo, sites, sites_javbus, settings_store, source_health


def _source(kind: str = "javbus", name: str = "jb") -> int:
    with db.session() as conn:
        return int(conn.execute(
            "INSERT INTO sources(name,url,enabled,kind,params,created_at) VALUES(?,?,?,?,?,?)",
            (name, f"https://example.test/{kind}/{name}", 1, kind, "{}", int(time.time())),
        ).lastrowid)


def _item(infohash: str) -> dict[str, Any]:
    return {
        "infohash": infohash, "title": "TEST-001 1080p",
        "view_url": f"https://example.test/v/{infohash}",
        "magnet": "magnet:?xt=urn:btih:" + infohash,
        "size_bytes": 8 * 1024 ** 3, "seeders": 0, "leechers": 0,
        "completed": 0, "code": "TEST-001", "code_key": "TEST001",
        "tags": "1080p", "version_tags": "1080p",
        "seeders_known": False, "time_kind": "unknown",
    }


def test_javbus_cursor_is_atomic_with_items(monkeypatch) -> None:
    cr.clear_gate("javbus")
    sid = _source()
    h = "c1" * 20
    source = {"id": sid, "name": "jb", "kind": "javbus",
              "url": "https://example.test/javbus/jb", "params": {}}
    cursor_key = sites_javbus._cursor_key(source, "https://api.example.test")

    async def fake_fetch(kind, src, **kwargs):
        stats = kwargs["stats_out"]
        stats.update({"javbus_lists": 1, "javbus_movies": 1, "javbus_details_ok": 1,
                      "javbus_magnets": 1, "javbus_items": 1,
                      "javbus_cursor_save_failed": 0})
        stats["_javbus_cursor"] = {
            "key": cursor_key, "fp": {"v": 2},
            "page": 2, "offset": 0, "wraps": 0, "updated_at": int(time.time()),
        }
        return [_item(h)]

    monkeypatch.setattr(sites, "fetch", fake_fetch)
    monkeypatch.setattr(sites_javbus, "commit_cursor", lambda checkpoint: False)

    out = asyncio.run(feed.refresh_source(source))
    assert out["ok"] is False
    assert out["error"] == "写入 JavBus 检查点失败，本轮结果未提交"
    assert out["stats"].get("stop_reason") == "persist_failed"
    assert out["stats"].get("stop_stage") == "persist"
    assert out["stats"].get("javbus_cursor_save_failed") == 1
    with db.session() as conn:
        assert conn.execute("SELECT COUNT(*) FROM torrents WHERE infohash=?", (h,)).fetchone()[0] == 0
        assert conn.execute("SELECT COUNT(*) FROM source_items WHERE infohash=?", (h,)).fetchone()[0] == 0
    assert settings_store.get(cursor_key, None) is None
    latest = source_health.rounds_for_source(sid, limit=1)["items"][0]
    assert latest["ok"] is False
    assert latest["stats"].get("stop_reason") == "persist_failed"
    assert latest["stats"].get("javbus_cursor_save_failed") == 1


def test_javbus_checkpoint_write_exception_rolls_back_and_counts_once(monkeypatch) -> None:
    cr.clear_gate("javbus")
    sid = _source(name="jb-raise")
    h = "c2" * 20
    source = {"id": sid, "name": "jb-raise", "kind": "javbus",
              "url": "https://example.test/javbus/jb-raise", "params": {}}
    cursor_key = sites_javbus._cursor_key(source, "https://api.example.test")

    async def fake_fetch(kind, src, **kwargs):
        stats = kwargs["stats_out"]
        stats.update({"javbus_lists": 1, "javbus_movies": 1, "javbus_details_ok": 1,
                      "javbus_magnets": 1, "javbus_items": 1,
                      "javbus_cursor_save_failed": 0})
        stats["_javbus_cursor"] = {
            "key": cursor_key, "fp": {"v": 2},
            "page": 2, "offset": 0, "wraps": 0, "updated_at": int(time.time()),
        }
        return [_item(h)]

    def raise_after_write(checkpoint):
        # Joins the active db.atomic() transaction; rollback must remove this too.
        settings_store.set_many({cursor_key: {
            "fp": {"v": 2}, "page": 9, "offset": 9, "wraps": 0,
        }})
        raise RuntimeError("synthetic checkpoint write error")

    monkeypatch.setattr(sites, "fetch", fake_fetch)
    monkeypatch.setattr(sites_javbus, "commit_cursor", raise_after_write)

    out = asyncio.run(feed.refresh_source(source))
    assert out["ok"] is False
    assert out["error"] == "写入数据库失败，本轮结果未提交"
    assert out["stats"].get("stop_reason") == "persist_failed"
    assert out["stats"].get("stop_stage") == "persist"
    assert out["stats"].get("javbus_cursor_save_failed") == 1
    with db.session() as conn:
        assert conn.execute("SELECT COUNT(*) FROM torrents WHERE infohash=?", (h,)).fetchone()[0] == 0
        assert conn.execute("SELECT COUNT(*) FROM source_items WHERE infohash=?", (h,)).fetchone()[0] == 0
    assert settings_store.get(cursor_key, None) is None
    latest = source_health.rounds_for_source(sid, limit=1)["items"][0]
    assert latest["ok"] is False
    assert latest["stats"].get("stop_reason") == "persist_failed"
    assert latest["stats"].get("javbus_cursor_save_failed") == 1


def test_javbus_checkpoint_success_does_not_increment_save_failed(monkeypatch) -> None:
    cr.clear_gate("javbus")
    sid = _source(name="jb-ok")
    h = "c3" * 20
    source = {"id": sid, "name": "jb-ok", "kind": "javbus",
              "url": "https://example.test/javbus/jb-ok", "params": {}}
    cursor_key = sites_javbus._cursor_key(source, "https://api.example.test")

    async def fake_fetch(kind, src, **kwargs):
        stats = kwargs["stats_out"]
        stats.update({"javbus_lists": 1, "javbus_movies": 1, "javbus_details_ok": 1,
                      "javbus_magnets": 1, "javbus_items": 1,
                      "javbus_cursor_save_failed": 0})
        stats["_javbus_cursor"] = {
            "key": cursor_key, "fp": {"v": 2},
            "page": 2, "offset": 0, "wraps": 0, "updated_at": int(time.time()),
        }
        return [_item(h)]

    monkeypatch.setattr(sites, "fetch", fake_fetch)

    out = asyncio.run(feed.refresh_source(source))
    assert out["ok"] is True
    assert out["stats"].get("javbus_cursor_save_failed") == 0
    with db.session() as conn:
        assert conn.execute("SELECT COUNT(*) FROM torrents WHERE infohash=?", (h,)).fetchone()[0] == 1
        assert conn.execute("SELECT COUNT(*) FROM source_items WHERE infohash=?", (h,)).fetchone()[0] == 1
    assert settings_store.get(cursor_key, None) is not None
    stored = settings_store.get(cursor_key, None)
    assert stored["page"] == 2
    latest = source_health.rounds_for_source(sid, limit=1)["items"][0]
    assert latest["ok"] is True
    assert latest["stats"].get("javbus_cursor_save_failed") == 0


def test_javbus_unrelated_failures_do_not_increment_save_failed(monkeypatch) -> None:
    cr.clear_gate("javbus")
    sid = _source(name="jb-upsert-fail")
    h = "c4" * 20
    source = {"id": sid, "name": "jb-upsert-fail", "kind": "javbus",
              "url": "https://example.test/javbus/jb-upsert-fail", "params": {}}
    cursor_key = sites_javbus._cursor_key(source, "https://api.example.test")
    commit_calls: list[dict[str, Any]] = []

    async def fake_fetch(kind, src, **kwargs):
        stats = kwargs["stats_out"]
        stats.update({"javbus_lists": 1, "javbus_movies": 1, "javbus_details_ok": 1,
                      "javbus_magnets": 1, "javbus_items": 1,
                      "javbus_cursor_save_failed": 0})
        stats["_javbus_cursor"] = {
            "key": cursor_key, "fp": {"v": 2},
            "page": 2, "offset": 0, "wraps": 0, "updated_at": int(time.time()),
        }
        return [_item(h)]

    def fail_upsert(*args, **kwargs):
        raise RuntimeError("synthetic upsert failure")

    monkeypatch.setattr(sites, "fetch", fake_fetch)
    monkeypatch.setattr(repo, "upsert_items", fail_upsert)
    monkeypatch.setattr(
        sites_javbus, "commit_cursor",
        lambda checkpoint: commit_calls.append(checkpoint) or True,
    )

    out = asyncio.run(feed.refresh_source(source))
    assert out["ok"] is False
    assert out["stats"].get("stop_reason") == "persist_failed"
    assert out["stats"].get("javbus_cursor_save_failed") == 0
    assert commit_calls == []
    with db.session() as conn:
        assert conn.execute("SELECT COUNT(*) FROM torrents WHERE infohash=?", (h,)).fetchone()[0] == 0
        assert conn.execute("SELECT COUNT(*) FROM source_items WHERE infohash=?", (h,)).fetchone()[0] == 0
    assert settings_store.get(cursor_key, None) is None
    latest = source_health.rounds_for_source(sid, limit=1)["items"][0]
    assert latest["ok"] is False
    assert latest["stats"].get("javbus_cursor_save_failed") == 0

    # A fetch failure is also not a checkpoint save failure.
    sid2 = _source(name="jb-fetch-fail")
    source2 = {"id": sid2, "name": "jb-fetch-fail", "kind": "javbus",
               "url": "https://example.test/javbus/jb-fetch-fail", "params": {}}

    async def fail_fetch(kind, src, **kwargs):
        kwargs["stats_out"]["javbus_cursor_save_failed"] = 0
        raise RuntimeError("synthetic fetch failure")

    monkeypatch.setattr(sites, "fetch", fail_fetch)
    out2 = asyncio.run(feed.refresh_source(source2))
    assert out2["ok"] is False
    assert out2["stats"].get("stop_reason") == "unknown_result"
    assert out2["stats"].get("javbus_cursor_save_failed") == 0
    latest2 = source_health.rounds_for_source(sid2, limit=1)["items"][0]
    assert latest2["ok"] is False
    assert latest2["stats"].get("javbus_cursor_save_failed") == 0


def test_javbus_cursor_fingerprint_invalidates_on_revision(monkeypatch) -> None:
    sid = _source()
    source = {"id": sid, "kind": "javbus", "url": "https://api.example.test",
              "params": {"origin": "https://api.example.test", "max_pages": 3,
                         "max_details": 30, "min_year": 0}}
    fp = sites_javbus._cursor_fp(source, "https://api.example.test", 3, 30, 200)
    stats: dict[str, Any] = {}
    key = sites_javbus._cursor_key(source, "https://api.example.test")

    settings_store.set_many({key: {"fp": fp, "page": 2, "offset": 7, "wraps": 1}})
    assert sites_javbus._load_cursor(key, fp, stats) == (2, 7, 1)
    assert stats.get("javbus_cursor_hit") == 1

    changed = {**source, "external_credential_revision": 2}
    fp2 = sites_javbus._cursor_fp(changed, "https://api.example.test", 3, 30, 200)
    assert fp2 != fp
    stats2: dict[str, Any] = {}
    assert sites_javbus._load_cursor(key, fp2, stats2) == (1, 0, 0)
    assert stats2.get("javbus_cursor_reset") == 1


def test_javbus_fetch_resumes_from_cursor_offset(monkeypatch) -> None:
    sid = _source()
    source = {"id": sid, "kind": "javbus", "url": "https://api.example.test",
              "params": {"origin": "https://api.example.test", "max_pages": 3,
                         "max_details": 30, "min_year": 0}}
    key = sites_javbus._cursor_key(source, "https://api.example.test")
    fp = sites_javbus._cursor_fp(source, "https://api.example.test", 3, 30, 1)
    settings_store.set_many({key: {"fp": fp, "page": 1, "offset": 1, "wraps": 0}})

    seen: list[str] = []

    async def fake_json(url: str, **kwargs):
        seen.append(url)
        if url.endswith("/api/movies?page=1&magnet=all"):
            return {"movies": [
                {"id": "SSIS-406", "title": "first", "date": "2022-05-20"},
                {"id": "SSIS-407", "title": "second", "date": "2022-05-21"},
            ], "pagination": {"currentPage": 1, "hasNextPage": False, "nextPage": 1, "pages": [1]}}
        if url.endswith("/api/movies/SSIS-407"):
            return {"id": "SSIS-407", "date": "2022-05-21", "gid": "g", "uc": "u"}
        if "/api/magnets/SSIS-407" in url:
            return [{"link": "magnet:?xt=urn:btih:" + "d1" * 20, "size": "7GB",
                     "shareDate": "2022-05-21 12:00:00"}]
        raise AssertionError(url)

    monkeypatch.setattr(sites_javbus, "_get_json", fake_json)
    stats: dict[str, Any] = {}
    items = asyncio.run(sites_javbus.fetch(source, limit=1, stats_out=stats))
    assert len(items) == 1
    assert items[0]["code"] == "SSIS-407"
    assert seen == [
        "https://api.example.test/api/movies?page=1&magnet=all",
        "https://api.example.test/api/movies/SSIS-407",
        "https://api.example.test/api/magnets/SSIS-407?gid=g&uc=u&sortBy=date&sortOrder=desc",
    ]
    assert stats["javbus_cursor_hit"] == 1
    assert stats["_javbus_cursor"]["page"] == 1
    assert stats["_javbus_cursor"]["offset"] == 2


def test_javbus_magnet_checkpoint_failure_rolls_back_and_keeps_old_cursor(monkeypatch) -> None:
    cr.clear_gate("javbus")
    sid = _source(name="jb-magnet-rollback")
    h = "c5" * 20
    source = {"id": sid, "name": "jb-magnet-rollback", "kind": "javbus",
              "url": "https://example.test/javbus/jb-magnet-rollback", "params": {}}
    cursor_key = sites_javbus._cursor_key(source, "https://api.example.test")
    old = {
        "fp": {"v": 2}, "page": 1, "offset": 0, "wraps": 0,
        "anchor": "WORK-001", "last_id": "",
        "magnet": {"v": sites_javbus.MAGNET_ORDER_VERSION,
                   "order": sites_javbus.MAGNET_ORDER_NAME,
                   "work_id": "WORK-001", "anchor": "old-anchor",
                   "last_hash": "old-last", "offset": 1},
        "updated_at": 1,
    }
    settings_store.set_many({cursor_key: old})

    async def fake_fetch(kind, src, **kwargs):
        stats = kwargs["stats_out"]
        stats.update({"javbus_lists": 1, "javbus_movies": 1, "javbus_details_ok": 1,
                      "javbus_magnets": 1, "javbus_items": 1,
                      "javbus_cursor_save_failed": 0})
        stats["_javbus_cursor"] = {
            "key": cursor_key, "fp": {"v": 2},
            "page": 1, "offset": 0, "wraps": 0,
            "anchor": "WORK-001", "last_id": "",
            "magnet": {"v": sites_javbus.MAGNET_ORDER_VERSION,
                       "order": sites_javbus.MAGNET_ORDER_NAME,
                       "work_id": "WORK-001", "anchor": "new-anchor",
                       "last_hash": h, "offset": 2},
            "updated_at": int(time.time()),
        }
        return [_item(h)]

    monkeypatch.setattr(sites, "fetch", fake_fetch)
    monkeypatch.setattr(sites_javbus, "commit_cursor", lambda checkpoint: False)

    out = asyncio.run(feed.refresh_source(source))
    assert out["ok"] is False
    assert out["error"] == "写入 JavBus 检查点失败，本轮结果未提交"
    assert out["stats"].get("javbus_cursor_save_failed") == 1
    with db.session() as conn:
        assert conn.execute("SELECT COUNT(*) FROM torrents WHERE infohash=?", (h,)).fetchone()[0] == 0
        assert conn.execute("SELECT COUNT(*) FROM source_items WHERE infohash=?", (h,)).fetchone()[0] == 0
    stored = settings_store.get(cursor_key, None)
    assert stored["magnet"]["anchor"] == "old-anchor"
    assert stored["magnet"]["last_hash"] == "old-last"
    assert stored["magnet"]["offset"] == 1
