"""v2026-12-21a：采集失败证据、同站停止闸门与只读轮次 API。"""
from __future__ import annotations

import asyncio
import json
import time

import httpx
import pytest

from app import collect_reasons as cr, db, feed, ratings, settings_store, sources, sites, sites_javdb
from app.main import app


def _reset_feed() -> None:
    feed.RUNNING_SOURCE_ID = None
    feed.RUNNING_SOURCE_NAME = None
    feed.RUNNING_SINCE = 0.0
    feed.NEXT_RUN = 0.0
    feed.BACKOFF_UNTIL = 0.0
    feed._RETRY_INFLIGHT = None
    feed._RETRY_TASK = None
    feed._LAST_MANUAL_RETRY.clear()
    feed.LAST_TICK = 0.0
    feed.LAST_RUN = 0.0
    feed.RUNS = 0
    feed.FAILS = 0
    feed.LOOP_ERROR = None
    feed._refresh_lock = asyncio.Lock()


def _source(name: str, kind: str = "javdb") -> int:
    params = {"scope": "censored", "pages": 1} if kind == "javdb" else {}
    return sources.save_source({
        "name": name, "kind": kind, "url": f"javdb://{name}" if kind == "javdb" else "https://example.test/rss",
        "params": params,
    })["id"]


def _http_error(status: int, headers: dict[str, str] | None = None) -> httpx.HTTPStatusError:
    req = httpx.Request("GET", "https://example.test/x")
    resp = httpx.Response(status, headers=headers or {}, request=req)
    return httpx.HTTPStatusError(f"{status} error", request=req, response=resp)


def _list_html(n: int) -> str:
    rows = []
    for i in range(n):
        code = f"TST-{i + 1:03d}"
        rows.append(
            f'<a href="/v/TST{i + 1:03d}" class="box"><div class="video-title"><strong>{code}</strong> W</div>'
            '<div class="meta">2026-10-06</div></a>'
        )
    return '<html><body><div class="movie-list">' + "".join(rows) + "</div></body></html>"


@pytest.fixture()
def clean():
    db.init_db()
    with db.session() as conn:
        for table in ("source_rounds", "sources", "torrents", "source_items", "site_codes", "detail_state"):
            conn.execute(f"DELETE FROM {table}")
    settings_store.set_many({"collect.site_gates": {}})
    _reset_feed()
    yield
    settings_store.set_many({"collect.site_gates": {}})
    _reset_feed()


def call(method: str, path: str):
    async def run():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t") as c:
            return await c.request(method, path)
    return asyncio.run(run())


@pytest.mark.parametrize("status,reason", [(429, "rate_limited"), (401, "auth_fail"), (403, "auth_fail")])
def test_list_http_errors_counted_and_stop_whole_site(clean, monkeypatch, status, reason) -> None:
    first = _source("jd1")
    second = _source("jd2")
    calls: list[str] = []

    async def fake_get(url, **kwargs):
        calls.append(url)
        if status == 429:
            raise _http_error(429, {"Retry-After": "90"})
        raise _http_error(status)

    monkeypatch.setattr(sites.net, "get", fake_get)
    res = asyncio.run(feed.refresh_source(sources.get_source(first)))
    assert res["ok"] is False
    stats = res["stats"]
    assert stats["lists_failed"] == 1
    assert stats["http_requests"] == 1
    assert stats["stop_reason"] == reason and stats["stop_stage"] == "list"
    assert stats["reasons"][reason] >= 1
    assert len(calls) == 1
    gate = cr.get_gate("javdb")
    assert gate and gate["reason"] == reason and gate["remaining"] > 0

    # 同一站其它源：整轮跳过，不请求网络；直接刷新也记 blocked 轮次。
    out = asyncio.run(feed.refresh_all())
    assert out["results"][0]["skipped"] == "site_gate"
    assert len(calls) == 1
    res2 = asyncio.run(feed.refresh_source(sources.get_source(second)))
    assert res2["ok"] is False and res2["code"] == "site_gate"
    assert len(calls) == 1
    # 手动重试被统一闸门拦截。
    blocked = feed.retry_block_reason(sources.get_source(second))
    assert blocked["allowed"] is False and blocked["retry_after"] > 0
    # 评分与元数据补抓同样不绕过。
    monkeypatch.setattr(ratings.net, "get", fake_get)
    rb = asyncio.run(ratings.backfill(limit=5))
    assert rb["blocked"] is True and "同站访问限制冷却中" in rb["reason"]
    assert len(calls) == 1
    bf = asyncio.run(sites_javdb.backfill_meta(limit=5))
    assert bf == 0 and len(calls) == 1

    with db.session() as conn:
        rows = conn.execute(
            "SELECT ok, stats FROM source_rounds WHERE source_id=? ORDER BY id DESC LIMIT 1", (second,)
        ).fetchall()
    assert rows and rows[0]["ok"] == 0
    st = json.loads(rows[0]["stats"])
    assert st["outcome"] == "blocked"
    assert st["stop_reason"] == reason and st["stop_stage"] == "list" and st["reasons"][reason] == 1


def test_detail_permission_denied_stops_and_conserves_counts(clean, monkeypatch) -> None:
    sid = _source("jd")
    calls: list[str] = []

    async def fake_get(url, **kwargs):
        calls.append(url)
        if "/v/" in url:
            return "<html><body><h2>請先登入</h2></body></html>".encode(), "text/html", url
        return _list_html(40).encode(), "text/html", url

    monkeypatch.setattr(sites.net, "get", fake_get)
    res = asyncio.run(feed.refresh_source(sources.get_source(sid)))
    assert res["ok"] is False
    stats = res["stats"]
    planned = stats["details_planned"]
    assert planned == 40
    assert stats["details_attempted"] == 1
    assert stats["details_failed"] == 1
    assert stats["details_unattempted"] == planned - 1
    assert stats["details_planned"] == stats["details_attempted"] + stats.get("detail_cache_hits", 0) + stats["details_unattempted"]
    assert stats["stop_reason"] == "detail_permission_denied"
    assert stats["stop_stage"] == "detail"
    assert stats["reasons"]["detail_permission_denied"] == 1
    assert len(calls) == 2  # 列表 1 次 + 详情 1 次，之后不再请求
    assert "1/40" in res["error"] and "60/60" not in res["error"]
    assert "权限" in res["error"] or "登录" in res["error"] or "访问" in res["error"]
    assert cr.get_gate("javdb")["reason"] == "detail_permission_denied"
    with db.session() as conn:
        row = conn.execute("SELECT stats FROM source_rounds WHERE source_id=? ORDER BY id DESC LIMIT 1", (sid,)).fetchone()
    assert json.loads(row["stats"])["outcome"] == "blocked"


def test_partial_detail_failure_is_typed_and_commits_success(clean, monkeypatch) -> None:
    sid = _source("jd")
    good_detail = (
        '<html><body><h2 class="title">TST-001 W</h2><div class="magnet-name" data-size="5GiB">'
        '<a href="magnet:?xt=urn:btih:' + "a" * 40 + '">1080p</a></div></body></html>'
    )

    async def fake_get(url, **kwargs):
        if "/v/TST001" in url:
            return good_detail.encode(), "text/html", url
        if "/v/" in url:
            raise _http_error(503)
        return _list_html(2).encode(), "text/html", url

    monkeypatch.setattr(sites.net, "get", fake_get)
    res = asyncio.run(feed.refresh_source(sources.get_source(sid)))
    stats = res["stats"]
    assert res["ok"] is False and res["items"] >= 1
    assert stats["details_failed"] == 1
    assert stats["details_attempted"] == 2 and stats["details_unattempted"] == 0
    assert not stats.get("stop_reason")
    assert stats["reasons"].get("network_error", 0) >= 1
    with db.session() as conn:
        row = conn.execute("SELECT stats FROM source_rounds WHERE source_id=? ORDER BY id DESC LIMIT 1", (sid,)).fetchone()
    stored = json.loads(row["stats"])
    assert stored["outcome"] == "partial"
    assert "network_error" in stored["reasons"]


def test_rounds_api_auth_validation_and_whitelist(clean) -> None:
    sid = _source("jd")
    other = _source("jd-other")
    rid = sources.record_round(sid, False, {
        "details_attempted": 1, "details_planned": 40, "details_unattempted": 39,
        "stop_reason": "detail_permission_denied", "stop_stage": "detail",
        "reasons": {"detail_permission_denied": 1}, "url": "https://user:pass@secret.test/x",
        "cookie": "session=secret", "error": "raw secret", "headers": {"Cookie": "x"},
    }, outcome="blocked")
    assert rid
    # 测试环境认证关闭；认证开启时的 401 由既有认证测试覆盖。
    resp = call("GET", f"/api/sources/health/rounds?source_id={sid}&limit=5")
    assert resp.status_code == 200
    body = resp.json()
    assert body["total"] >= 1 and body["source_id"] == sid
    item = next(x for x in body["items"] if x["id"] == rid)
    assert item["stop_reason"] == "detail_permission_denied"
    assert item["stop_stage"] == "detail"
    assert item["stop_stage_label"] == "详情页"
    assert item["reasons"][0]["code"] == "detail_permission_denied"
    assert item["stats"]["details_unattempted"] == 39
    assert "url" not in item["stats"] and "cookie" not in item["stats"] and "error" not in item["stats"]
    raw = json.dumps(body)
    assert "secret.test" not in raw and "session=secret" not in raw
    assert call("GET", "/api/sources/health/rounds?source_id=999999").status_code == 404
    assert call("GET", f"/api/sources/health/rounds/{rid}?source_id={sid}").status_code == 200
    assert call("GET", f"/api/sources/health/rounds/{rid}?source_id={other}").status_code == 404
    assert call("GET", "/api/sources/health/rounds/999999").status_code == 404


def test_legacy_round_without_reasons_marked_missing_evidence(clean) -> None:
    sid = _source("jd")
    with db.session() as conn:
        conn.execute(
            "INSERT INTO source_rounds(source_id, at, ok, stats) VALUES(?,?,?,?)",
            (sid, int(time.time()) - 50, 0, json.dumps({"details_failed": 3})),
        )
    snap = _snapshot()
    item = next(x for x in snap["items"] if x["id"] == sid)
    assert item["evidence_quality"] == "missing"
    assert item["latest_round_id"] is not None
    assert item["outcome"] in ("failed", "unknown")
    # 新轮次带明确原因后变为 recorded。
    sources.record_round(sid, False, {"stop_reason": "timeout", "stop_stage": "detail", "reasons": {"timeout": 1}}, outcome="failed")
    snap = _snapshot()
    item = next(x for x in snap["items"] if x["id"] == sid)
    assert item["evidence_quality"] == "recorded"
    assert item["stop_reason"] == "timeout" and item["stop_stage"] == "detail"


def _snapshot():
    from app import source_health
    return source_health.snapshot()
