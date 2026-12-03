from __future__ import annotations

import asyncio

import pytest

from app import gallery


@pytest.mark.asyncio
async def test_worker_loop_records_failure_without_unbound_error(monkeypatch):
    async def boom(_infohash: str) -> str:
        raise RuntimeError("boom")

    monkeypatch.setattr(gallery, "process", boom)
    monkeypatch.setattr(gallery.repo, "set_gallery", lambda *args, **kwargs: None)
    gallery._queued.clear()
    while not gallery.queue.empty():
        gallery.queue.get_nowait()

    before = gallery.FAILED
    gallery.enqueue("a" * 40)
    with pytest.raises(asyncio.TimeoutError):
        await asyncio.wait_for(gallery.worker_loop(), 0.05)
    assert gallery.FAILED == before + 1
    assert gallery.LAST_ERROR == "boom"
