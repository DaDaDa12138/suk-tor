"""订阅节点测活：慢的、死的直接进黑名单，之后选路不再考虑它们。"""

from __future__ import annotations

import asyncio
import time

import pytest

from app import db, mihomo, proxy_pool, proxycore, settings_store

KEYS = {
    "net.proxy_enabled": True,
    "net.sub_url": "https://example.com/sub?format=clash",
    "net.slots": 3,
    "net.slot_port_base": 17901,
    "net.proxy_hosts": "javdb.com",
    "net.proxy_parallel": 3,
    "net.proxy_cooldown_sec": 60,
    "net.rotate_on_block": True,
    "net.rotate_per_min": 20,
    "net.extra_proxies": "",
    "net.max_delay_ms": 3000,
    "net.sweep_limit": 10,
    "net.sweep_parallel": 4,
    "net.sweep_hours": 2,
    "net.sweep_auto": True,
    "net.sweep_url": "https://javdb.com/robots.txt",
    "net.block_after_fails": 1,
    "net.last_sweep": 0,
}


@pytest.fixture(autouse=True)
def _clean():
    settings_store.set_many(KEYS)
    with db.session() as conn:
        conn.execute("DELETE FROM proxy_slot")
        conn.execute("DELETE FROM proxy_node")
    proxy_pool._rotations.clear()
    yield
    settings_store.set_many(KEYS)
    with db.session() as conn:
        conn.execute("DELETE FROM proxy_slot")
        conn.execute("DELETE FROM proxy_node")


def _kernel(monkeypatch, delays: dict[str, int], *, running: bool = True):
    """把内核换成「体检结果就是这份字典」的假货，顺带记下读取次数。"""
    asked: list[str] = []

    async def fake_history(url=""):
        asked.append(url)
        return dict(delays)

    monkeypatch.setattr(mihomo, "node_history", fake_history)
    monkeypatch.setattr(proxycore, "running", lambda: running)
    return asked


def test_sweep_keeps_fast_and_blocks_slow_and_dead(monkeypatch):
    _kernel(monkeypatch, {"快节点": 320, "慢节点": 5200, "死节点": 0})
    result = asyncio.run(proxy_pool.sweep())

    assert result["ok"] is True
    assert result["tested"] == 3
    assert result["ok_count"] == 1
    assert result["slow"] == 1
    assert result["dead"] == 1
    assert result["blocked"] == 2

    rows = {row["node"]: row for row in proxy_pool.node_list()}
    assert rows["快节点"]["blocked"] is False
    assert rows["快节点"]["delay_ms"] == 320
    assert rows["慢节点"]["blocked"] is True
    assert "超过 3000ms" in rows["慢节点"]["blocked_reason"]
    assert rows["死节点"]["blocked"] is True
    assert rows["死节点"]["blocked_reason"] == "测活无响应"


def test_blocked_nodes_are_not_picked(monkeypatch):
    _kernel(monkeypatch, {"好": 200, "坏": 8000})
    asyncio.run(proxy_pool.sweep())
    # 只留一个槽位，看选路是否绕开黑名单
    proxy_pool.sync_slots()
    with db.session() as conn:
        conn.execute("UPDATE proxy_slot SET node=NULL")
    assert "坏" not in mihomo._order(["好", "坏"])
    assert mihomo._order(["好", "坏"]) == ["好"]


def test_order_falls_back_when_everything_blocked(monkeypatch):
    """全被拉黑时宁可慢也别没得选——不能让抓取直接断掉。"""
    proxy_pool.block_nodes(["A", "B"], reason="手动")
    assert sorted(mihomo._order(["A", "B"])) == ["A", "B"]


def test_sweep_skips_already_blocked(monkeypatch):
    proxy_pool.block_nodes(["已拉黑"], reason="之前就死了")
    asked = _kernel(monkeypatch, {"已拉黑": 100, "新的": 100})
    result = asyncio.run(proxy_pool.sweep())
    rows = {row["node"]: row for row in proxy_pool.node_list()}
    assert result["tested"] == 1
    assert rows["新的"]["delay_ms"] == 100
    assert rows["已拉黑"]["tested_at"] == 0  # 黑名单里的不重测


def test_sweep_prefers_never_tested(monkeypatch):
    now = int(time.time())
    with db.session() as conn:
        conn.execute(
            "INSERT INTO proxy_node(node, delay_ms, tested_at) VALUES('测过的', 200, ?)",
            (now - 10,),
        )
    _kernel(monkeypatch, {"测过的": 200, "没测过的": 210})
    settings_store.set_many({"net.sweep_limit": 1})
    asyncio.run(proxy_pool.sweep())
    rows = {row["node"]: row for row in proxy_pool.node_list()}
    assert rows["没测过的"]["delay_ms"] == 210
    assert rows["测过的"]["tested_at"] == now - 10


def test_unblock_brings_node_back(monkeypatch):
    _kernel(monkeypatch, {"慢": 9000})
    asyncio.run(proxy_pool.sweep())
    assert proxy_pool.node_stats()["blocked"] == 1
    assert proxy_pool.unblock_nodes(["慢"]) == 1
    assert proxy_pool.node_stats()["blocked"] == 0
    assert "慢" in mihomo._order(["慢"])


def test_unblock_all(monkeypatch):
    proxy_pool.block_nodes(["A", "B", "C"])
    assert proxy_pool.node_stats()["blocked"] == 3
    assert proxy_pool.unblock_nodes() == 3
    assert proxy_pool.node_stats()["blocked"] == 0


def test_manual_block_reason_and_idempotent():
    assert proxy_pool.block_nodes(["X", "Y"]) == 2
    assert proxy_pool.block_nodes(["X"]) == 1
    rows = {row["node"]: row for row in proxy_pool.node_list(only="blocked")}
    assert set(rows) == {"X", "Y"}
    assert rows["X"]["blocked_reason"] == "手动拉黑"


def test_node_list_filters():
    proxy_pool.note_test("快", 200)
    proxy_pool.note_test("慢", 9000)
    assert {row["node"] for row in proxy_pool.node_list(only="alive")} == {"快"}
    assert {row["node"] for row in proxy_pool.node_list(only="blocked")} == {"慢"}
    assert len(proxy_pool.node_list(only="untested")) == 0


def test_sweep_reports_reason_when_kernel_down(monkeypatch):
    _kernel(monkeypatch, {"A": 100}, running=False)
    result = asyncio.run(proxy_pool.sweep())
    assert result["ok"] is False
    assert result["reason"] == "代理内核没在跑"


def test_sweep_reports_reason_when_disabled(monkeypatch):
    _kernel(monkeypatch, {"A": 100})
    settings_store.set_many({"net.proxy_enabled": False})
    result = asyncio.run(proxy_pool.sweep())
    assert result["ok"] is False
    assert result["reason"] == "代理池没开"


def test_sweep_respects_limit(monkeypatch):
    _kernel(monkeypatch, {f"n{i}": 200 for i in range(20)})
    settings_store.set_many({"net.sweep_limit": 5})
    result = asyncio.run(proxy_pool.sweep())
    assert result["tested"] == 5


def test_sweep_due_follows_interval():
    assert proxy_pool.sweep_due() is True  # last_sweep = 0
    settings_store.set_many({"net.last_sweep": int(time.time())})
    assert proxy_pool.sweep_due() is False
    settings_store.set_many({"net.sweep_auto": False, "net.last_sweep": 0})
    assert proxy_pool.sweep_due() is False
    settings_store.set_many({"net.sweep_auto": True, "net.sweep_hours": 1,
                             "net.last_sweep": int(time.time()) - 3700})
    assert proxy_pool.sweep_due() is True


def test_note_test_recovers_blocked_node():
    """同一个节点第二次测通了，要自动从黑名单里出来。"""
    assert proxy_pool.note_test("抖动", 0) == "dead"
    assert proxy_pool.node_stats()["blocked"] == 1
    assert proxy_pool.note_test("抖动", 250) == "ok"
    stats = proxy_pool.node_stats()
    assert stats["blocked"] == 0
    assert stats["alive"] == 1


def test_block_after_fails_setting():
    """默认一次就拉黑，改成 2 就要连续两次失败。"""
    settings_store.set_many({"net.block_after_fails": 2})
    assert proxy_pool.note_test("两次", 0) == "dead"
    assert proxy_pool.node_stats()["blocked"] == 0
    assert proxy_pool.note_test("两次", 0) == "dead"
    assert proxy_pool.node_stats()["blocked"] == 1


def test_stats_expose_node_counters(monkeypatch):
    _kernel(monkeypatch, {"好": 100, "慢": 8000})
    asyncio.run(proxy_pool.sweep())
    stats = proxy_pool.stats()
    assert stats["nodes"] == 2
    assert stats["blocked"] == 1
    assert stats["slow"] == 1
    assert stats["alive"] == 1
    assert stats["last_sweep"] > 0


def test_dead_target_does_not_wipe_the_subscription(monkeypatch):
    """整份订阅一个都不通时，多半是测活目标自己挂了——一个都别拉黑。"""
    _kernel(monkeypatch, {f"n{i}": 0 for i in range(12)})
    result = asyncio.run(proxy_pool.sweep())
    assert result["ok"] is False
    assert "一个都不通" in result["reason"]
    assert proxy_pool.node_stats()["blocked"] == 0
    assert proxy_pool.node_list() == []


def test_sweep_uses_kernel_history_for_target(monkeypatch):
    asked = _kernel(monkeypatch, {"A": 120})
    asyncio.run(proxy_pool.sweep())
    assert asked == ["https://javdb.com/robots.txt"]


def test_force_triggers_kernel_recheck(monkeypatch):
    _kernel(monkeypatch, {"A": 120})
    called: list[str] = []

    async def fake_check(url, timeout=300.0):
        called.append(url)
        return True

    monkeypatch.setattr(mihomo, "healthcheck", fake_check)

    async def run():
        out = await proxy_pool.sweep(force=True)
        await asyncio.sleep(0)  # 让 create_task 跑起来
        return out

    result = asyncio.run(run())
    assert result["refreshing"] is True
    assert called == ["https://javdb.com/robots.txt"]


def test_stale_blocked_nodes_get_a_second_chance(monkeypatch):
    """拉黑太久的节点要能复检：javdb 封 IP 是临时的，只拉黑不回收等于黑名单只增不减。"""
    _kernel(monkeypatch, {"a": 100, "b": 100, "c": 100})
    now = int(time.time())
    with db.session() as conn:
        conn.execute(
            "INSERT INTO proxy_node(node, fails, blocked, blocked_at, blocked_reason, tested_at) "
            "VALUES('b', 3, 1, ?, '测活无响应', ?)",
            (now - 13 * 3600, now - 13 * 3600),
        )
        conn.execute(
            "INSERT INTO proxy_node(node, fails, blocked, blocked_at, blocked_reason, tested_at) "
            "VALUES('c', 3, 1, ?, '测活无响应', ?)",
            (now - 60, now - 60),
        )
    settings_store.set_many({"net.unblock_hours": 12, "net.sweep_limit": 10})
    out = asyncio.run(proxy_pool.sweep(limit=10, force=False))
    assert out["ok"] is True
    # a 是新节点、b 过期该复检、c 刚拉黑不碰
    assert out["tested"] == 2
    assert out["blocked"] == 1
    with db.session() as conn:
        rows = {r["node"]: dict(r) for r in conn.execute("SELECT node, blocked FROM proxy_node")}
    assert rows["b"]["blocked"] == 0
    assert rows["c"]["blocked"] == 1


def test_freshly_blocked_nodes_stay_out_of_the_queue(monkeypatch):
    """`net.unblock_hours` 调大时，刚拉黑的节点不该被立刻拉回来。"""
    _kernel(monkeypatch, {"a": 100, "b": 100})
    now = int(time.time())
    with db.session() as conn:
        conn.execute(
            "INSERT INTO proxy_node(node, fails, blocked, blocked_at, blocked_reason, tested_at) "
            "VALUES('b', 3, 1, ?, '测活无响应', ?)",
            (now - 3600, now - 3600),
        )
    settings_store.set_many({"net.unblock_hours": 24, "net.sweep_limit": 10})
    out = asyncio.run(proxy_pool.sweep(limit=10, force=False))
    assert out["tested"] == 1
    assert out["blocked"] == 1
