"""A completed probe may only update the candidate task it evaluated."""
from __future__ import annotations

import asyncio

import pytest

from app import deferred, selector
from test_deferred_correctness import _Env, _FakeQbit, env


@pytest.mark.parametrize("change", ["switch", "retry", "cancel", "requeue", "unchanged"])
@pytest.mark.parametrize("outcome", ["low", "missing"])
def test_exact_low_probe_preserves_intervening_task_changes(env: _Env, monkeypatch, change, outcome):
    clock = 10_000
    original_now = deferred._now
    monkeypatch.setattr(deferred, "_now", lambda now=None: original_now(clock if now is None else now))
    assert env.wait(env.jd)["started"]
    due_at = env.row()["next_at"]
    client = _FakeQbit()

    async def scenario():
        nonlocal clock
        entered, resume = asyncio.Event(), asyncio.Event()

        async def live(rows):
            assert [(row["infohash"], row["source_id"]) for row in rows] == [(env.h, env.jd)]
            entered.set()
            await resume.wait()
            return {env.h: {"seeders": 1, "leechers": 3, "completed": 7}} if outcome == "low" else {}

        monkeypatch.setattr(selector, "live_stats", live)
        tick = asyncio.create_task(deferred.tick(client=client, now=due_at))
        try:
            await asyncio.wait_for(entered.wait(), 2)
            clock = due_at + 1
            if change == "switch":
                result = await deferred.register_wait({"infohash": env.h}, env.suk, env.rev_s)
                assert result["started"] and result["item"]["source_id"] == env.suk
            elif change == "retry":
                assert (await deferred.retry(env.h))["started"]
            elif change in ("cancel", "requeue"):
                assert (await deferred.cancel(env.h))["ok"]
                if change == "requeue":
                    assert (await deferred.retry(env.h, "requeue", env.jd, env.rev_j))["started"]
            before = env.row()
        finally:
            resume.set()
            result = await asyncio.wait_for(tick, 2)
        return before, result, env.row()

    before, result, after = asyncio.run(scenario())
    assert result["checked"] == 1 and result["sent"] == 0
    assert not client.added and not deferred.LAST_SENT
    if change != "unchanged":
        if change != "cancel":
            assert (before["priority"], before["next_at"]) == (1, due_at + 1)
        fields = ("priority", "next_at", "attempts")
        assert tuple(after[k] for k in fields) == tuple(before[k] for k in fields)
        assert after == before  # Includes source, authorization and probe metadata.
    else:
        assert after["auth_source_id"] == env.jd and after["evidence_rev"] == env.rev_j
        assert after["status"] == "authorized_waiting" and after["priority"] == 0
        assert after["attempts"] == before["attempts"] + 1
        assert after["next_at"] == due_at + deferred._delay(after["attempts"])
        assert after["last_check_at"] == due_at and after["seeders_known"] == (outcome == "low")
        expected_stats = (1, 3, 7) if outcome == "low" else (0, 0, 0)
        assert (after["seeders"], after["leechers"], after["completed"]) == expected_stats
        assert ("低于阈值" if outcome == "low" else "未探测到") in after["error"]


@pytest.mark.parametrize("outcome", ["qbit_error", "enough_seeders"])
def test_exact_probe_cannot_retry_or_send_after_switch(env: _Env, monkeypatch, outcome):
    assert env.wait(env.jd)["started"]
    due_at = env.row()["next_at"]
    snapshots = []

    class FakeQbit(_FakeQbit):
        async def info(self):
            rows = await super().info()
            if outcome == "qbit_error":
                raise RuntimeError("synthetic qB unavailable")
            return rows

    client = FakeQbit()

    async def live(rows):
        assert [(row["infohash"], row["source_id"]) for row in rows] == [(env.h, env.jd)]
        assert (await deferred.register_wait({"infohash": env.h}, env.suk, env.rev_s))["started"]
        snapshots.append(env.row())
        return {env.h: {"seeders": 5, "leechers": 1, "completed": 2}}

    monkeypatch.setattr(selector, "live_stats", live)
    result = asyncio.run(deferred.tick(client=client, now=due_at))
    assert result["sent"] == 0 and not client.added and not deferred.LAST_SENT
    assert env.row() == snapshots[0]
