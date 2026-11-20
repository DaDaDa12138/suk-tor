"""并发与节奏：封面多 worker、host 起跑间隔、图集两跳的间隔上限。"""

from __future__ import annotations

import asyncio
import time

import pytest

from app import covers, gallery, net, settings_store


def test_slot_allows_two_in_flight_but_spaces_starts():
    async def main() -> tuple[int, list[float]]:
        throttle = net.HostThrottle(concurrency=2)
        peak = 0
        inside = 0
        starts: list[float] = []
        lock = asyncio.Lock()

        async def job() -> None:
            nonlocal peak, inside
            async with throttle.slot("img.example", 0.05):
                async with lock:
                    inside += 1
                    peak = max(peak, inside)
                    starts.append(time.monotonic())
                await asyncio.sleep(0.2)
                async with lock:
                    inside -= 1

        await asyncio.gather(*(job() for _ in range(4)))
        return peak, starts

    peak, starts = asyncio.run(main())
    assert peak == 2, "同一 host 最多两个请求同时在飞"
    gaps = [b - a for a, b in zip(starts, starts[1:])]
    assert min(gaps) >= 0.04, f"起跑间隔应该被拉开，实际 {min(gaps):.3f}s"


def test_worker_count_is_clamped(monkeypatch):
    for raw, expected in [("0", 1), ("9", 6), ("3", 3), (None, 3), ("abc", 3)]:
        monkeypatch.setattr(settings_store, "get", lambda key, default=None, _v=raw: _v if key == "cover.workers" else default)
        assert covers.worker_count() == expected


def test_gallery_hop_delay_is_capped(monkeypatch):
    delays: list[float] = []

    async def fake_get(url, *, delay=0.0, max_bytes=None):
        delays.append(delay)
        if url.endswith(".jpg"):
            return b"jpeg-bytes", "image/jpeg", url
        html = b'<html><head><meta property="og:image" content="https://img.example/x.jpg"></head></html>'
        return html, "text/html; charset=utf-8", url

    monkeypatch.setattr(net, "get", fake_get)
    body = asyncio.run(gallery._fetch_image("https://img.example/page.jpg", 2.0))
    assert body == b"jpeg-bytes"
    assert delays and max(delays) <= 0.6, f"图集两跳不该按封面的 2 秒节奏排，实际 {delays}"
