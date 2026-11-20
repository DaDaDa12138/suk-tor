import asyncio

from app import feed
from app.main import _supervise


def test_feed_status_reports_dead_before_start():
    state = feed.status()
    assert state["alive"] is False
    assert state["tick_age"] is None


def test_supervise_restarts_after_crash():
    calls = {"n": 0}

    async def factory():
        calls["n"] += 1
        if calls["n"] < 3:
            raise RuntimeError("boom")

    async def run():
        task = asyncio.create_task(_supervise("test", factory, initial_backoff=0.01))
        for _ in range(200):
            await asyncio.sleep(0.05)
            if calls["n"] >= 3:
                break
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass

    asyncio.run(run())
    assert calls["n"] >= 3
