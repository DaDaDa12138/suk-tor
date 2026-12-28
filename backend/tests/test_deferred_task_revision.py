"""Same-second user actions must retain their own immediate recheck."""
from __future__ import annotations

import asyncio

import pytest

from app import db, deferred, selector
from test_deferred_correctness import _Env, _FakeQbit, env


@pytest.mark.parametrize("action", ["switch_back", "retry_again", "requeue_again", "unchanged"])
@pytest.mark.parametrize("seeders", [1, 5])
def test_same_second_actions_get_a_fresh_probe(env: _Env, monkeypatch, action, seeders):
    now = 10_000
    original_now = deferred._now
    monkeypatch.setattr(deferred, "_now", lambda value=None: original_now(now if value is None else value))
    assert env.wait(env.jd)["started"]
    client = _FakeQbit()
    source = env.suk if action == "switch_back" else env.jd

    async def requeue():
        assert (await deferred.cancel(env.h))["ok"]
        assert (await deferred.retry(env.h, "requeue", env.jd, env.rev_j))["started"]

    async def switch(sid, rev):
        result = await deferred.register_wait({"infohash": env.h}, sid, rev)
        assert result["started"] and result["item"]["source_id"] == sid

    def assert_processed(result, task, at):
        row = env.row()
        assert row["last_check_at"] == at and row["seeders_known"] == 1
        assert (row["seeders"], row["leechers"], row["completed"]) == (seeders, 3, 7)
        assert row["auth_source_id"] == source and row["priority"] == 0
        with db.session() as conn:
            ledger = [r["status"] for r in conn.execute(
                "SELECT status FROM download_log WHERE infohash=?", (env.h,))]
        if seeders < 2:
            assert result["sent"] == 0 and not client.added and not ledger and not deferred.LAST_SENT
            assert row["status"] == "authorized_waiting" and "低于阈值" in row["error"]
            assert row["attempts"] == task["attempts"] + 1
            assert row["next_at"] == at + deferred._delay(row["attempts"])
        else:
            assert result["sent"] == 1 and len(client.added) == 1 and ledger == ["added"]
            assert row["status"] == "sent" and deferred.LAST_SENT == [env.h]

    async def scenario():
        if action == "switch_back":
            await switch(env.suk, env.rev_s)
        elif action == "requeue_again":
            await requeue()
        else:
            assert (await deferred.retry(env.h))["started"]
        first = env.row()
        assert (first["priority"], first["next_at"]) == (1, now)

        entered, resume = asyncio.Event(), asyncio.Event()
        probes = []

        async def live(rows):
            assert [(r["infohash"], r["source_id"]) for r in rows] == [(env.h, source)]
            probes.append(source)
            if len(probes) == 1:
                entered.set()
                await resume.wait()
            return {env.h: {"seeders": seeders, "leechers": 3, "completed": 7}}

        monkeypatch.setattr(selector, "live_stats", live)
        old_tick = asyncio.create_task(deferred.tick(client=client))
        try:
            await asyncio.wait_for(entered.wait(), 2)
            if action == "switch_back":
                await switch(env.jd, env.rev_j)
                await switch(env.suk, env.rev_s)
            elif action == "retry_again":
                assert (await deferred.retry(env.h))["started"]
            elif action == "requeue_again":
                await requeue()
            latest = env.row()
            assert {k: v for k, v in latest.items() if k != "task_revision"} == {
                k: v for k, v in first.items() if k != "task_revision"
            }
        finally:
            resume.set()
            result = await asyncio.wait_for(old_tick, 2)
        assert result["checked"] == 1 and probes == [source]

        if action != "unchanged":
            assert result["sent"] == 0 and not client.added and not deferred.LAST_SENT
            assert env.row() == latest
            assert [r["infohash"] for r in deferred.due(now=now)] == [env.h]
            assert latest["task_revision"] > first["task_revision"]
            result = await deferred.tick(client=client)
            assert result["checked"] == 1 and probes == [source, source]
        assert_processed(result, latest, now)
        assert (await deferred.tick(client=client))["checked"] == 0
        assert len(client.added) == int(seeders >= 2)

    asyncio.run(scenario())


def test_upgrade_preserves_waiting_row_and_revision_on_reinit(env: _Env):
    assert env.wait(env.jd)["started"]
    expected = env.row()
    with db.session() as conn:
        # Simulate the immediately preceding schema, keeping the populated row.
        columns = {r["name"] for r in conn.execute("PRAGMA table_info(deferred_downloads)")}
        if "task_revision" in columns:
            conn.execute("ALTER TABLE deferred_downloads DROP COLUMN task_revision")
    db.init_db()
    upgraded = env.row()
    assert upgraded["task_revision"] == 0
    assert {k: v for k, v in upgraded.items() if k != "task_revision"} == {
        k: v for k, v in expected.items() if k != "task_revision"
    }
    assert asyncio.run(deferred.retry(env.h))["started"]
    updated = env.row()
    assert updated["task_revision"] == 1
    db.init_db()
    db.init_db()
    assert env.row() == updated


def test_retry_during_tick_leaves_wake_for_next_iteration(env: _Env):
    assert env.wait(env.jd)["started"]

    async def scenario():
        # The same loop that handles a retry will wait after its in-flight tick.
        assert (await deferred.retry(env.h))["started"]
        await asyncio.wait_for(deferred._wait_for_wake(60), timeout=0.25)
        assert not deferred._wake_event().is_set()

    asyncio.run(scenario())
