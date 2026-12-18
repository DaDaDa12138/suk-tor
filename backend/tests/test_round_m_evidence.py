"""v2026-12-17m P0-A/B/C 回归：版本级证据、严格解析、规范候选集、漏斗与目标配置门禁。"""
from __future__ import annotations

import asyncio
import json
import time
from typing import Any

import httpx
import pytest

from app import db, evidence, repo, repo_list, selector, settings_store, sites, smart
from app.api import downloads
from app.main import app

GIB = 1024**3


class FakeQbit:
    def __init__(self) -> None:
        self.added: list[str] = []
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
        self.added.append(magnet)
        return True


@pytest.fixture(autouse=True)
def _clean():
    db.init_db()
    smart.reset_probe_cache()
    tables = ("smart_operations", "deferred_downloads", "download_log", "downloaded_codes",
              "source_items", "torrents", "sources", "source_rounds", "detail_state",
              "detail_pending", "code_ratings")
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


def _mint(mode: str, code_key: str, infohash: str = "", **params: Any) -> str:
    import urllib.parse
    q = {"mode": mode, "code_key": code_key, **{k: v for k, v in params.items() if v is not None}}
    if infohash:
        q["infohash"] = infohash
    r = _call("GET", "/api/feed/scope?" + urllib.parse.urlencode(q))
    assert r.status_code == 200, r.text
    return r.json()["scope_token"]


def _live(mapping: dict[str, int]):
    async def fn(rows):
        return {h: {"seeders": s, "leechers": 0, "completed": 0} for h, s in mapping.items()}
    return fn


def _source(name: str = "jd", kind: str = "javdb") -> int:
    with db.session() as conn:
        return int(conn.execute(
            "INSERT INTO sources(name,url,enabled,kind,params,created_at) VALUES(?,?,?,?,?,?)",
            (name, f"https://example.test/{name}", 1, kind, "{}", int(time.time())),
        ).lastrowid)


def _item(h: str, code: str, size: int, title: str, **kw: Any) -> dict[str, Any]:
    item = {
        "infohash": h, "title": title, "view_url": f"https://example.test/v/{h}",
        "magnet": "magnet:?xt=urn:btih:" + h, "size_bytes": size, "seeders": 1,
        "leechers": 0, "completed": 0, "code": code, "code_key": code.replace("-", ""),
        "tags": "1080p", "version_tags": ["1080p"],
    }
    item.update(kw)
    return item


# ---------- P0-A: version-level evidence, strict size/time parsing ----------

LIST_HTML = """
<html><body><div class="movie-list">
  <a href="/v/SSIS-858" class="box" title="first">
    <div class="cover"><img src="https://c0.jdbstatic.com/covers/aa/SSIS-858.jpg"></div>
    <div class="video-title"><strong>SSIS-858</strong> タイトル one</div>
    <div class="meta">2026-10-06</div>
    <div class="tags has-addons"><span class="tag is-success">含磁鏈</span></div>
  </a>
</div></body></html>
"""


def _fetch_detail(monkeypatch, rows_html: str) -> list[dict[str, Any]]:
    from app import sites_javdb
    sites_javdb._DETAIL_CACHE.clear()
    detail = f'<html><body><h2 class="title">SSIS-858 4K 完整作品标题</h2>{rows_html}</body></html>'

    async def fake_get(url, **kwargs):
        if "/v/" in url:
            return detail.encode(), "text/html", url
        return LIST_HTML.encode(), "text/html", url

    monkeypatch.setattr(sites.net, "get", fake_get)
    return asyncio.run(sites.fetch("javdb", {"kind": "javdb", "params": {"scope": "censored", "pages": 1}}))


def _row(h: str, *, size_html: str = "", tags: list[str] | None = None,
         label: str = "", time_html: str = "", attrs: str = "") -> str:
    tag_html = "".join(f'<span class="tag">{t}</span>' for t in (tags or []))
    return (
        f'<div class="item" {attrs}>{tag_html}{size_html}{time_html}'
        f'<div class="magnet-name"><a href="magnet:?xt=urn:btih:{h}">{label}</a></div></div>'
    )


def test_quality_comes_only_from_version_evidence_not_shared_work_title() -> None:
    # Shared work title contains "4K" but the version row has no own evidence.
    row = {
        "title": "ABC-001 4K 完整作品标题", "work_title": "ABC-001 4K 完整作品标题",
        "version_tags": "", "version_title_raw": "", "quality_evidence": None,
        "infohash": "a" * 40, "code_key": "ABC001", "size_bytes": 5 * GIB,
        "evidence_source": "source", "evidence_rev": "rev",
    }
    q = selector.quality_of(row)
    assert q["tier"] == 0 and q["confidence"] == "unknown"

    # Same title in a legacy row (no version_title_raw) must stay unknown too.
    legacy = {**row}
    legacy.pop("version_title_raw")
    legacy.pop("quality_evidence")
    ql = selector.quality_of(legacy)
    assert ql["tier"] == 0 and ql["confidence"] == "unknown"

    # Own version label / own tags do count.
    own = {**row, "version_title_raw": "1080p", "version_tags": ""}
    assert selector.quality_of(own)["tier"] == 3 and selector.quality_of(own)["label"] == "1080p"
    tagged = {**row, "version_title_raw": "", "version_tags": "2160p"}
    assert selector.quality_of(tagged)["tier"] == 4 and selector.quality_of(tagged)["label"] == "4K"


def test_resolution_families_do_not_collapse_360_and_480() -> None:
    c = evidence.compute_quality("360p 480p", "")
    assert c["conflict"] is True and c["tier"] == 0 and c["confidence"] == "conflict"
    c2 = evidence.compute_quality("4K 2160p", "")
    assert c2["tier"] == 4 and c2["conflict"] is False and c2["label"] == "4K"
    c3 = evidence.compute_quality("HD", "")
    assert c3["tier"] == 0 and c3["confidence"] == "low" and c3["conflict"] is False
    c4 = evidence.compute_quality("SD", "")
    assert c4["tier"] == 0 and c4["conflict"] is False
    c5 = evidence.compute_quality("1080p 720p", "")
    assert c5["conflict"] is True and c5["tier"] == 0


def test_parser_size_is_strict_and_uses_source_semantics(monkeypatch) -> None:
    rows = [
        _row("1" * 40, size_html='<span class="size">8 GB</span>'),
        _row("2" * 40, size_html='<span class="size">8 GiB</span>'),
        _row("3" * 40, size_html='<span class="size">8</span>'),
        _row("4" * 40, size_html='<span class="size">-8 GB</span>'),
        _row("5" * 40, size_html='<span class="size">NaN GB</span>'),
        _row("6" * 40, size_html='<span class="size">8 GB extra</span>'),
        _row("7" * 40, size_html='<span class="size">8.5 GiB</span>'),
        _row("8" * 40, size_html='<span class="size">8 TB</span>'),
        _row("9" * 40, size_html='<span class="size">Infinity GiB</span>'),
        _row("a" * 40, attrs='data-size="4951"'),
    ]
    items = _fetch_detail(monkeypatch, "".join(rows))
    by = {it["infohash"]: it for it in items}
    assert by["1" * 40]["size_bytes"] == 8 * GIB
    assert by["2" * 40]["size_bytes"] == 8 * GIB
    assert by["3" * 40]["size_bytes"] == 0  # bare text number rejected
    assert by["4" * 40]["size_bytes"] == 0
    assert by["5" * 40]["size_bytes"] == 0
    assert by["6" * 40]["size_bytes"] == 0
    assert by["7" * 40]["size_bytes"] == int(8.5 * GIB)
    assert by["8" * 40]["size_bytes"] == 8 * 1024**4
    assert by["9" * 40]["size_bytes"] == 0
    # Bare data-size attribute keeps JavDB's own MiB semantics.
    assert by["a" * 40]["size_bytes"] == 4951 * 1024 * 1024


def test_parser_time_requires_confirmed_absolute_value_with_precision(monkeypatch) -> None:
    rows = [
        _row("1" * 40, size_html='<span class="size">5 GiB</span>',
             time_html='<time>2026-10-06T10:00:00+08:00</time>'),
        _row("2" * 40, size_html='<span class="size">5 GiB</span>',
             time_html='<time>2026-10-06</time>'),
        _row("3" * 40, size_html='<span class="size">5 GiB</span>',
             time_html='<time>2026-10-06 10:00:00</time>'),
        _row("4" * 40, size_html='<span class="size">5 GiB</span>',
             time_html='<time>1793552748</time>'),
        _row("5" * 40, size_html='<span class="size">5 GiB</span>',
             time_html='<time>2099-01-01</time>'),
    ]
    items = _fetch_detail(monkeypatch, "".join(rows))
    by = {it["infohash"]: it for it in items}
    assert by["1" * 40]["time_kind"] == "source_published"
    assert by["1" * 40]["time_precision"] == "second"
    assert by["1" * 40]["torrent_posted_at"] == 1791252000  # 2026-10-06 10:00 +08:00
    assert by["2" * 40]["time_kind"] == "source_published"
    assert by["2" * 40]["time_precision"] == "day"
    for h in ("3" * 40, "4" * 40, "5" * 40):
        assert by[h]["torrent_posted_at"] is None
        assert by[h]["time_kind"] == "first_seen"


def test_parser_row_container_must_be_unique_hash(monkeypatch) -> None:
    mixed = (
        '<div class="item" data-size="8000">'
        f'<div class="magnet-name"><a href="magnet:?xt=urn:btih:{"a" * 40}">x</a></div>'
        f'<div class="magnet-name"><a href="magnet:?xt=urn:btih:{"b" * 40}">y</a></div>'
        '</div>'
    )
    items = _fetch_detail(monkeypatch, mixed)
    by = {it["infohash"]: it for it in items}
    assert set(by) == {"a" * 40, "b" * 40}
    # Shared container size must not be borrowed by either hash.
    assert by["a" * 40]["size_bytes"] == 0
    assert by["b" * 40]["size_bytes"] == 0


def test_parser_duplicate_same_hash_merges_without_first_win(monkeypatch) -> None:
    same = "c" * 40
    rows = [
        _row(same, size_html='<span class="size">8 GiB</span>', tags=["2160p"],
             time_html='<time>2026-10-06T10:00:00+08:00</time>'),
        _row(same, size_html='<span class="size">6 GiB</span>', tags=["1080p"],
             time_html='<time>2026-10-07T10:00:00+08:00</time>'),
    ]
    items = _fetch_detail(monkeypatch, "".join(rows))
    assert len(items) == 1
    it = items[0]
    assert it["size_conflict"] == 1
    assert it["quality_conflict"] == 1
    assert it["time_conflict"] == 1
    q = evidence.loads(it["quality_evidence"])
    assert q["conflict"] is True and q["tier"] == 0

    # Non-conflicting duplicate fills missing fields without conflict.
    rows2 = [
        _row("d" * 40, tags=["1080p"]),
        _row("d" * 40, size_html='<span class="size">6 GiB</span>', tags=["1080p"]),
    ]
    items2 = _fetch_detail(monkeypatch, "".join(rows2))
    assert len(items2) == 1
    it2 = items2[0]
    assert it2["size_bytes"] == 6 * GIB
    assert not it2["size_conflict"] and not it2["quality_conflict"]


def test_source_health_reports_evidence_counters_and_unknown_as_none(monkeypatch) -> None:
    from app import source_health
    sid = _source("jd-ev", "javdb")
    ev_stats = {"works_scanned": 10, "quality_unknown": 3, "quality_conflict": 1,
                "size_conflict": 2, "time_conflict": 0, "duplicate_conflict": 5,
                "anchors_truncated": 4, "unknown_size": 6, "unknown_time": 7}
    with db.session() as conn:
        conn.execute(
            "INSERT INTO source_rounds(source_id, at, ok, stats) VALUES(?,?,?,?)",
            (sid, 100, 1, json.dumps(ev_stats)),
        )
        conn.execute("UPDATE sources SET last_stats=?, last_run=?, last_ok=? WHERE id=?",
                     (json.dumps(ev_stats), 100, 100, sid))
    snap = source_health.snapshot(now=1000)
    item = [i for i in snap["items"] if i["id"] == sid][0]
    ev = item["coverage"]["evidence"]
    assert ev["quality_unknown"] == 3 and ev["quality_conflict"] == 1
    assert ev["time_conflict"] == 0 and ev["truncated"] == 4
    assert item["latest_round"] and item["latest_round"]["at"] == 100
    assert snap["summary"]["evidence"]["quality_unknown"]["sum"] == 3
    # Old rounds missing the counters stay None, not zero.
    with db.session() as conn:
        conn.execute("DELETE FROM source_rounds WHERE source_id=?", (sid,))
        conn.execute("UPDATE sources SET last_stats=? WHERE id=?",
                     (json.dumps({"works_scanned": 10}), sid))
    snap2 = source_health.snapshot(now=1000)
    item2 = [i for i in snap2["items"] if i["id"] == sid][0]
    assert item2["latest_round"] is None
    assert item2["coverage"]["evidence"]["quality_unknown"] is None


# ---------- P0-B: one canonical candidate set, funnel, final gate ----------

def test_max_rating_and_max_size_match_between_sql_and_python() -> None:
    sid = _source()
    repo.upsert_items([
        _item("a" * 40, "ABC-001", 5 * GIB, "ABC-001 1080p", version_title_raw="1080p",
              version_tags=["1080p"]),
        _item("b" * 40, "ABC-002", 0, "ABC-002 1080p", version_title_raw="1080p",
              version_tags=["1080p"]),
    ], source_id=sid)
    with db.session() as conn:
        conn.execute(
            "INSERT INTO code_ratings(code_key, score, votes, status) VALUES(?,?,?,?)",
            ("ABC001", 3.0, 1, "ok"),
        )
    # ABC002 stays unrated.
    sql_rows, _total = repo_list.list_torrents(max_rating=4, all_versions=True, include_downloaded=True, limit=50)
    sql_keys = {str(r.get("code_key")) for r in sql_rows}
    all_rows = [r for rs in repo.versions_for_codes(["ABC001", "ABC002"]).values() for r in rs]
    py_rows = selector.scope_versions(all_rows, max_rating=4, include_downloaded=True)
    assert "ABC001" in sql_keys and "ABC002" not in sql_keys
    assert {str(r.get("code_key")) for r in py_rows} == sql_keys

    sql2, _ = repo_list.list_torrents(max_size=6 * GIB, all_versions=True, include_downloaded=True, limit=50)
    assert {str(r.get("infohash")) for r in sql2} == {"a" * 40}
    py2 = selector.scope_versions(all_rows, max_size=6 * GIB, include_downloaded=True)
    assert {str(r.get("infohash")) for r in py2} == {"a" * 40}


def test_source_overlay_uses_selected_source_own_evidence() -> None:
    sid_a = _source("src-a", "javdb")
    sid_b = _source("src-b", "javdb")
    repo.upsert_items([
        _item("a" * 40, "ABC-001", 8 * GIB, "ABC-001 2160p", version_title_raw="2160p",
              version_tags=["2160p"]),
    ], source_id=sid_a)
    repo.upsert_items([
        _item("a" * 40, "ABC-001", 6 * GIB, "ABC-001 1080p", version_title_raw="1080p",
              version_tags=["1080p"]),
    ], source_id=sid_b)
    rows_a = repo.versions_for_codes(["ABC001"], source_id=sid_a)["ABC001"]
    rows_b = repo.versions_for_codes(["ABC001"], source_id=sid_b)["ABC001"]
    assert rows_a[0]["size_bytes"] == 8 * GIB and selector.quality_of(rows_a[0])["tier"] == 4
    assert rows_b[0]["size_bytes"] == 6 * GIB and selector.quality_of(rows_b[0])["tier"] == 3
    assert rows_a[0]["evidence_rev"] != rows_b[0]["evidence_rev"]


def test_sort_prefers_seeders_before_confidence_tiebreak() -> None:
    base = {
        "infohash": "a" * 40, "code_key": "ABC001", "size_bytes": 5 * GIB,
        "seeders": 20, "completed": 0, "evidence_source": "source", "evidence_rev": "r1",
        "source_id": 1, "source_enabled": 1,
        "version_title_raw": "1080p", "version_tags": "",
    }
    rows = [
        {**base, "infohash": "b" * 40, "version_title_raw": "1080p", "version_tags": "1080p",
         "seeders": 5, "evidence_rev": "r2"},  # high confidence, fewer seeders
        {**base, "version_title_raw": "FHD", "version_tags": "", "seeders": 20,
         "evidence_rev": "r3"},  # medium confidence, more seeders
    ]
    evs = selector.evaluate(rows, {"b" * 40: {"seeders": 5, "checked_at": int(time.time())},
                                   "a" * 40: {"seeders": 20, "checked_at": int(time.time())}})
    assert all(e["sendable"] for e in evs)
    ordered = sorted(evs, key=selector.sort_key, reverse=True)
    assert ordered[0]["infohash"] == "a" * 40
    assert selector.static_best(rows)["infohash"] == "a" * 40


def test_funnel_identities_and_reason_distribution() -> None:
    cand = {
        "infohash": "x" * 40, "source_id": 1, "static_ok": False,
        "ev": {"reasons": ["size_out_of_range", "quality_unknown"]},
    }
    cand2 = {
        "infohash": "y" * 40, "source_id": 1, "static_ok": False,
        "ev": {"reasons": ["quality_conflict"]},
    }
    rs = smart._reason_stats([cand, cand2], set())
    assert rs["primary_reasons"] == {"size_out_of_range": 1, "quality_conflict": 1}
    summary = smart._summary(
        eligible={"a" * 40, "b" * 40}, all_hashes={"a" * 40, "b" * 40, "c" * 40, "d" * 40},
        probed={"a" * 40}, available={"a" * 40}, unknown={"c" * 40},
        truncated=True, verified={"a" * 40}, reason_stats=rs,
    )
    assert summary["unique_hashes"] == 4
    assert summary["included"] + summary["excluded"] == 4
    assert summary["verified"] == 1 and summary["below"] == 0
    assert summary["unknown"] == 0  # not verified -> never counted as unknown
    assert summary["unprobed"] == 1  # eligible but never in the bounded pool
    assert summary["truncated"] is True


def test_chosen_version_out_of_scope_is_not_submitted_and_no_auto_switch(monkeypatch) -> None:
    sid = _source()
    repo.upsert_items([
        _item("a" * 40, "ABC-001", 8 * GIB, "ABC-001 2160p", version_title_raw="2160p",
              version_tags=["2160p"]),
        _item("b" * 40, "ABC-001", 6 * GIB, "ABC-001 1080p", version_title_raw="1080p",
              version_tags=["1080p"]),
    ], source_id=sid)
    fake = FakeQbit()
    monkeypatch.setattr(downloads, "shared_client", lambda: fake)

    def live_mutating(mapping: dict[str, int]):
        async def fn(rows):
            # During probing the chosen 4K version's evidence changes (size 0),
            # so at the final gate the actual chosen hash is out of scope.
            with db.session() as conn:
                conn.execute("UPDATE torrents SET size_bytes=0 WHERE infohash=?", ("a" * 40,))
            return {h: {"seeders": s, "leechers": 0, "completed": 0} for h, s in mapping.items()}
        return fn

    monkeypatch.setattr(selector, "live_stats", live_mutating({"a" * 40: 30, "b" * 40: 40}))
    token = _mint("work", "ABC001", min_size=7 * GIB)
    body = _call("POST", "/api/downloads/smart", json={
        "request_id": "req-m5-0001", "mode": "work", "code_key": "ABC001", "scope_token": token,
    }).json()
    assert body["status"] == "scope_changed", body
    assert "不会自动改用其他候选" in body.get("error", "")
    assert fake.add_calls == 0


def test_config_rotation_at_final_gate_aborts_without_add(monkeypatch) -> None:
    sid = _source()
    repo.upsert_items([
        _item("a" * 40, "ABC-001", 8 * GIB, "ABC-001 2160p", version_title_raw="2160p",
              version_tags=["2160p"]),
    ], source_id=sid)
    fake = FakeQbit()
    monkeypatch.setattr(downloads, "shared_client", lambda: fake)

    async def info_rotates_password() -> list[dict[str, Any]]:
        # qB read succeeds, then the authoritative settings change before add.
        settings_store.set_many({"qbit.savepath": "/changed-during-finalize"})
        return []

    fake.info = info_rotates_password  # type: ignore[method-assign]
    monkeypatch.setattr(selector, "live_stats", _live({"a" * 40: 30}))
    token = _mint("work", "ABC001")
    body = _call("POST", "/api/downloads/smart", json={
        "request_id": "req-m6-0001", "mode": "work", "code_key": "ABC001", "scope_token": token,
    }).json()
    assert body["status"] == "target_changed", body
    assert fake.add_calls == 0


def test_qbit_config_snapshot_normalizes_url_and_hides_secrets() -> None:
    settings_store.set_many({"qbit.savepath": "/downloads", "qbit.category": "suk"})
    snap = settings_store.qbit_config_snapshot()
    assert snap["url"].endswith(":8080") and not snap["url"].endswith("/")
    # Fingerprints never embed the secret values.
    raw = json.dumps({k: snap[k] for k in ("target_fp", "auth_fp", "config_fp")})
    for secret in (snap["password"], snap["api_key"]):
        if secret:
            assert secret not in raw
    # Trailing slash / host case differences normalize to the same target.
    class C:
        base_url = "HTTP://127.0.0.1:8080/"
        username = "admin"
        password = ""
        api_key = ""
        auth_mode = "password"
    assert settings_store.normalize_qbit_url(C.base_url) == snap["url"]
