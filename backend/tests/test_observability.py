"""请求计时与慢查询指标。"""

from __future__ import annotations

from app import db, metrics, observability, repo
from tests.test_api import call, SEED  # 复用同一套种子数据


def test_timing_header_and_counters():
    observability.reset()
    db.init_db()
    repo.upsert_items(SEED)
    res = call("GET", "/api/feed?limit=5")
    assert res.status_code == 200
    header = res.headers.get("x-response-time")
    assert header and header.endswith("ms")
    summary = observability.summary()
    assert summary["requests"].get("2xx", 0) >= 1
    assert summary["max_seconds"] >= 0


def test_metrics_expose_http_and_slow_query_lines():
    observability.reset()
    observability.record("GET", "/api/feed", 200, 0.02)
    observability.record("GET", "/api/feed", 503, 1.4)
    text = metrics.render()
    assert 'suk_http_requests_total{status="2xx"} 1' in text
    assert 'suk_http_requests_total{status="5xx"} 1' in text
    assert "suk_http_slow_requests_total 1" in text
    assert "suk_db_slow_queries_total" in text
    assert "suk_http_request_seconds_max" in text


def test_slow_request_logs_warning(caplog):
    observability.reset()
    with caplog.at_level("WARNING", logger="app.observability"):
        observability.record("GET", "/api/feed", 200, 2.5)
    assert any("slow request" in r.message for r in caplog.records)


def test_repo_counts_slow_query(monkeypatch):
    monkeypatch.setattr(repo, "SLOW_QUERY_MS", -1.0)   # 任何查询都算慢
    before = repo.SLOW_QUERIES
    db.init_db()
    repo.list_torrents(limit=1)
    assert repo.SLOW_QUERIES == before + 1


def test_slow_query_log_never_echoes_untrusted_fields(monkeypatch, caplog):
    monkeypatch.setattr(repo, "SLOW_QUERY_MS", -1.0)
    sort_sentinel = "SYNTHETIC-SORT-SENTINEL-4f9c-NOT-REAL"
    query_sentinel = "SYNTHETIC-QUERY-SENTINEL-8b2d-NOT-REAL"
    db.init_db()
    before = repo.SLOW_QUERIES
    with caplog.at_level("WARNING", logger="app.repo"):
        rows, total = repo.list_torrents(
            sort=sort_sentinel, query=query_sentinel, page=0, limit=500,
        )
    assert isinstance(rows, list) and isinstance(total, int)
    assert repo.SLOW_QUERIES == before + 1
    messages = [r.getMessage() for r in caplog.records
                if "slow query list_torrents" in r.getMessage()]
    assert messages
    message = messages[-1]
    assert sort_sentinel not in message
    assert query_sentinel not in message
    assert "q=" not in message
    assert "sort=? page=? limit=?" in message
