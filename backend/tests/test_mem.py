from __future__ import annotations

import asyncio

import httpx

from app import health, mem, metrics
from app.main import app


def test_mem_snapshot_reports_rss_and_pid() -> None:
    snap = mem.snapshot()
    assert snap["pid"] > 0
    assert snap["rss_mb"] > 0
    assert snap["hwm_mb"] >= snap["rss_mb"]
    assert mem.rss_mb() > 0
    assert mem.hwm_mb() >= mem.rss_mb()


def test_health_includes_process_memory() -> None:
    data = asyncio.run(health.snapshot())
    assert data["process"]["rss_mb"] > 0
    assert data["process"]["pid"] > 0


def test_metrics_exports_process_memory() -> None:
    body = metrics.render()
    assert "suk_process_rss_bytes" in body
    assert "suk_process_hwm_bytes" in body


def test_health_endpoint_is_public_and_has_process() -> None:
    async def run() -> httpx.Response:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            return await client.get("/api/health")

    response = asyncio.run(run())
    assert response.status_code == 200
    assert response.json()["process"]["rss_mb"] > 0
