from __future__ import annotations

import asyncio

import httpx
import pytest

from app import covers, db, feed, metrics, repo, settings_store
from app.main import app


def call(path: str, **kwargs) -> httpx.Response:
    async def run() -> httpx.Response:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            return await client.request("GET", path, **kwargs)

    return asyncio.run(run())


@pytest.fixture(autouse=True)
def _clean(monkeypatch):
    db.init_db()
    monkeypatch.setattr(settings_store, "set_many", lambda values: None)
    covers._host_fails.clear()
    covers._host_blocked_until.clear()
    yield
    covers._host_fails.clear()
    covers._host_blocked_until.clear()


def test_metrics_endpoint_returns_prometheus_text() -> None:
    response = call("/api/metrics")
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/plain")
    body = response.text
    for name in (
        "suk_up 1",
        "suk_torrents{state=\"all\"}",
        "suk_feed_runs_total",
        "suk_cover_queue",
        "suk_downloads_total",
        "suk_db_bytes",
    ):
        assert name in body
    # 每个指标都要有 HELP/TYPE，否则 Prometheus 会当成无效样本
    assert body.count("# TYPE") >= 10


def test_metrics_reflects_db_state() -> None:
    repo.upsert_items([
        {
            "infohash": "c" * 40,
            "title": "+++ METRIC-001 テスト",
            "view_url": "https://sukebei.nyaa.si/view/" + "c" * 40,
            "magnet": "magnet:?xt=urn:btih:" + "c" * 40,
            "size_bytes": 100,
            "seeders": 1,
            "published_at": 1_800_000_000,
        }
    ])
    body = metrics.render()
    total = int(
        [line for line in body.splitlines() if line.startswith('suk_torrents{state="all"}')][0].split()[
            -1
        ]
    )
    assert total >= 1


def test_feed_backoff_grows_and_caps(monkeypatch) -> None:
    monkeypatch.setattr(feed, "FAILS", 0)
    monkeypatch.setattr(feed, "_interval", lambda: 600)
    assert feed.next_delay() == 600
    monkeypatch.setattr(feed, "FAILS", 2)
    assert feed.next_delay() == 2400
    monkeypatch.setattr(feed, "FAILS", 9)
    assert feed.next_delay() == 3600  # 封顶 1 小时


def test_cover_breaker_trips_after_threshold(monkeypatch) -> None:
    monkeypatch.setattr(covers, "_BREAKER_THRESHOLD", 3)
    url = "https://img.example.com/a.jpg"
    assert covers.host_blocked(url) is False
    for _ in range(3):
        covers._host_fail(url)
    assert covers.host_blocked(url) is True
    assert covers.breaker_state()["img.example.com"]["blocked_for"] > 0
    # 别的 host 不受影响
    assert covers.host_blocked("https://other.example.com/b.jpg") is False


def test_cover_breaker_resets_on_success() -> None:
    url = "https://img2.example.com/a.jpg"
    covers._host_fail(url)
    covers._host_fail(url)
    assert covers._host_fails["img2.example.com"] == 2
    covers._host_ok(url)
    assert covers.host_blocked(url) is False
    assert covers.breaker_state().get("img2.example.com") is None


def test_blocked_host_skips_fetch(monkeypatch) -> None:
    url = "https://img3.example.com/a.jpg"
    for _ in range(covers._BREAKER_THRESHOLD):
        covers._host_fail(url)

    called = {"n": 0}

    async def fake_get(*args, **kwargs):
        called["n"] += 1
        raise AssertionError("熔断后不该再发请求")

    monkeypatch.setattr(covers.net, "get", fake_get)
    monkeypatch.setattr(covers.settings_store, "get", lambda key, default=None: False)
    assert asyncio.run(covers._fetch_candidate(url)) is None
    assert called["n"] == 0
