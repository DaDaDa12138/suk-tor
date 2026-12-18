"""v2026-12-18d 回归：可信发布时间兼容性、冲突降级与智能发送去向证据。"""
from __future__ import annotations

import asyncio
import json
import time
import urllib.parse
from datetime import datetime
from typing import Any
from zoneinfo import ZoneInfo

import httpx
import pytest

from app import db, repo, selector, settings_store, smart
from app.api import downloads
from app.api.feed import serialize
from app.main import app

GIB = 1024**3
TZ = ZoneInfo("Asia/Shanghai")
DAY_06 = int(datetime(2026, 10, 6, 0, 0, tzinfo=TZ).timestamp())
PRECISE_06 = int(datetime(2026, 10, 6, 10, 0, tzinfo=TZ).timestamp())
DAY_07 = int(datetime(2026, 10, 7, 0, 0, tzinfo=TZ).timestamp())


class FakeQbit:
    def __init__(self) -> None:
        self.add_calls = 0
        self.tasks: list[dict[str, Any]] = []
        self.base_url = "http://127.0.0.1:8080"
        self.username = ""
        self.password = ""
        self.api_key = ""

    async def info(self) -> list[dict[str, Any]]:
        return list(self.tasks)

    async def add(self, magnet: str, **kwargs: Any) -> bool:
        self.add_calls += 1
        return True


@pytest.fixture(autouse=True)
def _clean():
    db.init_db()
    smart.reset_probe_cache()
    tables = ("smart_operations", "deferred_downloads", "download_log", "downloaded_codes",
              "source_items", "torrents", "sources", "source_rounds", "site_codes")
    with db.session() as conn:
        for t in tables:
            conn.execute(f"DELETE FROM {t}")
    old_save = settings_store.get("qbit.savepath")
    old_cat = settings_store.get("qbit.category")
    yield
    with db.session() as conn:
        for t in tables:
            conn.execute(f"DELETE FROM {t}")
    settings_store.set_many({"qbit.savepath": old_save or "", "qbit.category": old_cat or ""})
    smart.reset_probe_cache()


def _call(method: str, path: str, **kwargs: Any) -> httpx.Response:
    async def run() -> httpx.Response:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://suk.test") as client:
            return await client.request(method, path, **kwargs)
    return asyncio.run(run())


def _source(name: str = "jd", kind: str = "javdb") -> int:
    with db.session() as conn:
        return int(conn.execute(
            "INSERT INTO sources(name,url,enabled,kind,params,created_at) VALUES(?,?,?,?,?,?)",
            (name, f"https://example.test/{name}", 1, kind, "{}", int(time.time())),
        ).lastrowid)


def _item(h: str, code: str = "TEST-001", size: int = 6 * GIB, **kw: Any) -> dict[str, Any]:
    item = {
        "infohash": h, "title": f"{code} 1080p", "view_url": f"https://example.test/v/{h}",
        "magnet": "magnet:?xt=urn:btih:" + h, "size_bytes": size, "seeders": 1,
        "leechers": 0, "completed": 0, "code": code, "code_key": code.replace("-", ""),
        "tags": "1080p", "version_tags": ["1080p"],
    }
    item.update(kw)
    return item


def _publish(ts: int, precision: str = "second", source: str = "javdb_detail") -> dict[str, Any]:
    return {"torrent_posted_at": ts, "source_published_at": ts,
            "time_kind": "source_published", "time_precision": precision,
            "time_source": source, "time_raw": f"{precision}:{ts}"}


def _mint(mode: str, code_key: str) -> str:
    q = {"mode": mode, "code_key": code_key}
    r = _call("GET", "/api/feed/scope?" + urllib.parse.urlencode(q))
    assert r.status_code == 200, r.text
    return r.json()["scope_token"]


def _live(mapping: dict[str, int]):
    async def fn(rows):
        return {h: {"seeders": s, "leechers": 0, "completed": 0} for h, s in mapping.items()}
    return fn


def test_time_compatibility_matrix() -> None:
    assert repo.time_compatible(DAY_06, "day", "javdb_detail", DAY_06 + 3600, "day", "javdb_detail") is True
    assert repo.time_compatible(DAY_06, "day", "javdb_detail", DAY_07, "day", "javdb_detail") is False
    # Day evidence refines to an exact instant on the same source calendar date.
    assert repo.time_compatible(DAY_06, "day", "javdb_detail", PRECISE_06, "second", "javdb_detail") is True
    assert repo.time_compatible(DAY_06, "day", "javdb_detail", PRECISE_06 + 86400, "second", "javdb_detail") is False
    # Same calendar date in a different source timezone is still checked in the
    # day evidence's timezone.
    utc_late = int(datetime(2026, 10, 6, 23, 30, tzinfo=ZoneInfo("UTC")).timestamp())
    # 23:30 UTC on Oct 6 is already Oct 7 in Asia/Shanghai.
    assert repo.time_compatible(DAY_06, "day", "javdb_detail", utc_late, "second", "javdb_detail") is False
    assert repo.time_compatible(DAY_07, "day", "javdb_detail", utc_late, "second", "javdb_detail") is True
    assert repo.time_compatible(PRECISE_06, "second", "javdb_detail", PRECISE_06, "second", "javdb_detail") is True
    assert repo.time_compatible(PRECISE_06, "second", "javdb_detail", PRECISE_06 + 1, "second", "javdb_detail") is False
    assert repo.time_compatible(DAY_06, "unknown", "javdb_detail", DAY_06, "day", "javdb_detail") is False


def test_same_source_day_then_precise_refines_without_conflict() -> None:
    sid = _source()
    h = "a" * 40
    repo.upsert_items([_item(h, **_publish(DAY_06, "day"))], source_id=sid)
    repo.upsert_items([_item(h, **_publish(PRECISE_06, "second"))], source_id=sid)
    with db.session() as conn:
        si = dict(conn.execute("SELECT * FROM source_items WHERE infohash=? AND source_id=?", (h, sid)).fetchone())
        t = dict(conn.execute("SELECT * FROM torrents WHERE infohash=?", (h,)).fetchone())
    assert si["time_conflict"] == 0 and si["posted_at"] == PRECISE_06
    assert si["time_precision"] == "second"
    assert t["time_conflict"] == 0 and t["torrent_posted_at"] == PRECISE_06


def test_same_source_incompatible_publish_times_are_not_trusted() -> None:
    sid = _source()
    h = "b" * 40
    repo.upsert_items([_item(h, **_publish(DAY_06, "day"))], source_id=sid)
    repo.upsert_items([_item(h, **_publish(DAY_07, "second"))], source_id=sid)
    with db.session() as conn:
        si = dict(conn.execute("SELECT * FROM source_items WHERE infohash=? AND source_id=?", (h, sid)).fetchone())
        t = dict(conn.execute("SELECT * FROM torrents WHERE infohash=?", (h,)).fetchone())
    assert si["time_conflict"] == 1 and t["time_conflict"] == 1
    assert "|" in (si["time_raw"] or "") and "|" in (t["time_raw"] or "")
    rows, _ = repo.list_torrents(page=1, limit=10, source_id=sid, sort="published")
    data = serialize(rows[0])
    assert data["time_conflict"] is True
    assert bool(data["time_is_proxy"]) is True and data["time_kind"] == "unknown"
    assert data["torrent_posted_at"] is None and data["source_published_at"] is None
    assert data["time_date"] is None


def test_global_conflict_hides_time_but_source_view_keeps_own_evidence() -> None:
    jd, nyaa = _source("jd", "javdb"), _source("ny", "nyaa")
    h = "c" * 40
    # Same hash, two sources with incompatible publish evidence.
    repo.upsert_items([_item(h, **_publish(DAY_06, "day"))], source_id=jd)
    repo.upsert_items([_item(h, **_publish(DAY_07, "second", "nyaa_feed"))], source_id=nyaa)
    with db.session() as conn:
        t = dict(conn.execute("SELECT * FROM torrents WHERE infohash=?", (h,)).fetchone())
    assert t["time_conflict"] == 1
    rows, _ = repo.list_torrents(page=1, limit=10, sort="published")
    data = serialize(rows[0])
    assert data["time_conflict"] is True and data["time_kind"] == "unknown"
    assert data["torrent_posted_at"] is None and bool(data["time_is_proxy"]) is True
    # Per-source view uses only that source's own row and does not inherit the
    # global conflict or the other source's timestamp.
    rows_jd, _ = repo.list_torrents(page=1, limit=10, source_id=jd, sort="published")
    data_jd = serialize(rows_jd[0])
    assert data_jd["time_conflict"] is False and data_jd["time_kind"] == "source_published"
    assert data_jd["torrent_posted_at"] == DAY_06 and data_jd["time_precision"] == "day"
    assert data_jd["time_date"] == "2026-10-06"
    rows_ny, _ = repo.list_torrents(page=1, limit=10, source_id=nyaa, sort="published")
    data_ny = serialize(rows_ny[0])
    assert data_ny["time_conflict"] is False and data_ny["torrent_posted_at"] == DAY_07
    # A hash that only exists in another source never leaks into this source's view.
    other = "d" * 40
    repo.upsert_items([_item(other, code="OTHER-002", **_publish(DAY_06, "second"))], source_id=nyaa)
    rows_jd2, total_jd = repo.list_torrents(page=1, limit=10, source_id=jd, sort="date")
    assert total_jd == 1 and all(r["infohash"] != other for r in rows_jd2)


def test_published_sort_puts_unknown_last_and_group_ignores_conflict() -> None:
    sid = _source()
    known, conflict, newer_conflict = "e" * 40, "f" * 40, "1" * 40
    now = int(time.time())
    repo.upsert_items([_item(known, code="GRP-001", **_publish(now - 100, "second"))], source_id=sid)
    repo.upsert_items([_item(conflict, code="GRP-001", **_publish(DAY_06, "day"))], source_id=sid)
    repo.upsert_items([_item(conflict, code="GRP-001", **_publish(DAY_07, "second"))], source_id=sid)
    # Second work: only conflicting evidence; published sort must still include it last.
    repo.upsert_items([_item(newer_conflict, code="GRP-002", **_publish(DAY_06, "day"))], source_id=sid)
    repo.upsert_items([_item(newer_conflict, code="GRP-002", **_publish(DAY_07, "second"))], source_id=sid)
    rows, total = repo.list_torrents(page=1, limit=10, source_id=sid, sort="published")
    assert total == 2
    first = serialize(rows[0])
    assert first["code_key"] == "GRP001"
    assert first["group_time_at"] == now - 100 and first["group_time_hash"] == known
    assert first["group_time_kind"] == "source_published"
    second = serialize(rows[1])
    assert second["code_key"] == "GRP002"
    assert second["group_time_at"] is None and second["group_time_hash"] is None
    assert second["time_conflict"] is True


def test_source_health_reports_time_trusted_counter() -> None:
    from app import source_health
    sid = _source("jd-ev", "javdb")
    stats = {"works_scanned": 5, "time_trusted": 4, "time_conflict": 1, "unknown_time": 0}
    with db.session() as conn:
        conn.execute("INSERT INTO source_rounds(source_id, at, ok, stats) VALUES(?,?,?,?)",
                     (sid, 100, 1, json.dumps(stats)))
        conn.execute("UPDATE sources SET last_stats=?, last_run=?, last_ok=? WHERE id=?",
                     (json.dumps(stats), 100, 100, sid))
    snap = source_health.snapshot(now=1000)
    item = [i for i in snap["items"] if i["id"] == sid][0]
    assert item["coverage"]["evidence"]["time_trusted"] == 4
    assert snap["summary"]["evidence"]["time_trusted"]["sum"] == 4


def test_submit_disposition_requires_trusted_stage_evidence() -> None:
    assert smart._submit_disposition("in_progress", "before_submit") == "not_attempted"
    assert smart._submit_disposition("in_progress", "") == ""
    assert smart._submit_disposition("unknown", "") == ""
    assert smart._submit_disposition("in_progress", "submitting") == "may_have_submitted"
    assert smart._submit_disposition("uncertain", "uncertain") == "may_have_submitted"
    assert smart._submit_disposition("failed", "") == ""
    assert smart._submit_disposition("failed", "done") == ""
    assert smart._submit_disposition("not_sent", "done") == ""
    assert smart._submit_disposition("no_live", "done") == "not_attempted"
    assert smart._submit_disposition("not_sent", "not_sent") == "confirmed_not_sent"
    assert smart._submit_disposition("failed", "before_submit") == "not_attempted"


def test_legacy_terminal_rows_without_disposition_stay_unknown() -> None:
    with db.session() as conn:
        for rid, status, stage in (("legacy-failed", "failed", "done"),
                                   ("legacy-notsent", "not_sent", "done"),
                                   ("legacy-unknown", "unknown", "")):
            conn.execute(
                "INSERT INTO smart_operations(request_id,user,fingerprint,mode,code_key,infohash,status,stage,result_json,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                (rid, "anonymous", "fp", "work", "LEG-001", "", status, stage, "{}", 1, 1),
            )
        rows = {r["request_id"]: smart._op_public(dict(r)) for r in conn.execute(
            "SELECT * FROM smart_operations").fetchall()}
    assert rows["legacy-failed"]["submit_disposition"] == ""
    assert rows["legacy-notsent"]["submit_disposition"] == ""
    assert rows["legacy-unknown"]["submit_disposition"] == ""


def test_stale_empty_stage_is_not_settled_as_not_sent() -> None:
    with db.session() as conn:
        conn.execute(
            "INSERT INTO smart_operations(request_id,user,fingerprint,mode,code_key,infohash,status,stage,result_json,created_at,updated_at,owner_token,heartbeat_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
            ("empty-stage", "anonymous", "fp", "work", "LEG-001", "", "in_progress", "", "{}", 1, 1, "dead", 1),
        )
    assert smart._op_settle_stale("empty-stage", "dead", int(time.time()) + 3600) is False
    with db.session() as conn:
        row = dict(conn.execute("SELECT * FROM smart_operations WHERE request_id=?", ("empty-stage",)).fetchone())
    assert row["status"] == "in_progress" and row["submit_disposition"] in (None, "")


def test_ownership_lost_never_claims_not_sent_while_in_progress() -> None:
    with db.session() as conn:
        conn.execute(
            "INSERT INTO smart_operations(request_id,user,fingerprint,mode,code_key,infohash,status,stage,result_json,created_at,updated_at,owner_token,heartbeat_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
            ("lost-owner", "anonymous", "fp", "work", "LEG-001", "", "in_progress", "submitting", "{}", 1, 1, "other", 1),
        )
    out = smart._ownership_lost("lost-owner", "写入失败")
    assert out["status"] == "unknown" and out["submit_disposition"] == ""
    missing = smart._ownership_lost("no-such-row", "写入失败")
    assert missing["status"] == "unknown" and missing["submit_disposition"] == ""


def test_config_unavailable_replay_returns_prior_ledger_not_not_attempted(monkeypatch) -> None:
    sid = _source()
    h = "9" * 40
    repo.upsert_items([_item(h, code="CFG-001", **_publish(int(time.time()), "second"))], source_id=sid)
    settings_store.set_many({"qbit.savepath": "/downloads", "qbit.category": "suk"})
    fake = FakeQbit()
    monkeypatch.setattr(downloads, "shared_client", lambda: fake)
    monkeypatch.setattr(selector, "live_stats", _live({h: 5}))
    token = _mint("work", "CFG001")
    payload = {"request_id": "req-cfg-ok", "mode": "work", "code_key": "CFG001", "scope_token": token}
    sent = _call("POST", "/api/downloads/smart", json=payload).json()
    assert sent["status"] == "sent" and sent["submit_disposition"] == "confirmed_present", sent
    assert fake.add_calls == 1

    # qBittorrent configuration becomes unavailable on replay: the ledger is
    # consulted first and the stored sent result is returned.
    def broken():
        raise RuntimeError("qBittorrent 配置不可用")

    monkeypatch.setattr(downloads, "shared_client", broken)
    replay = _call("POST", "/api/downloads/smart", json=payload).json()
    assert replay["replayed"] is True and replay["status"] == "sent", replay
    assert replay["submit_disposition"] == "confirmed_present"
    assert fake.add_calls == 1

    fresh = _call("POST", "/api/downloads/smart", json={**payload, "request_id": "req-cfg-new"}).json()
    assert fresh["status"] == "unknown" and fresh["submit_disposition"] == "not_attempted", fresh
    assert fake.add_calls == 1
