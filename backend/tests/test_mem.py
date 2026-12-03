from __future__ import annotations

import asyncio

import httpx
import pytest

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


@pytest.mark.asyncio
async def test_maintenance_loop_trims_without_name_error(monkeypatch):
    from app import maintenance

    called = []
    monkeypatch.setattr(maintenance.mem, "trim", lambda: called.append(1))
    monkeypatch.setattr(maintenance.settings_store, "get", lambda key: 0)

    async def stop(_seconds):
        raise asyncio.CancelledError

    monkeypatch.setattr(maintenance.asyncio, "sleep", stop)
    with pytest.raises(asyncio.CancelledError):
        await maintenance.daily_loop()
    assert called == [1]
