import asyncio
import time

import pytest

from app import db, mihomo, proxy_pool, proxycore, settings_store


@pytest.fixture(autouse=True)
def _net_settings():
    """每个用例都从「关着、没订阅」开始，跑完还原，别把状态漏给下一个用例。"""
    keys = {
        "net.proxy_enabled": False,
        "net.sub_url": "",
        "net.slots": 3,
        "net.slot_port_base": 17901,
        "net.proxy_hosts": "javdb.com",
        "net.proxy_parallel": 3,
        "net.proxy_cooldown_sec": 60,
        "net.rotate_on_block": True,
        "net.rotate_per_min": 20,
        "net.extra_proxies": "",
        "net.sub_hours": 6,
        "net.node_filter": "",
    }
    settings_store.set_many(keys)
    with db.session() as conn:
        conn.execute("DELETE FROM proxy_slot")
        conn.execute("DELETE FROM proxy_node")
    proxy_pool._rotations.clear()
    yield
    settings_store.set_many(keys)
    with db.session() as conn:
        conn.execute("DELETE FROM proxy_slot")
        conn.execute("DELETE FROM proxy_node")


def test_matched_honours_hosts_list():
    assert proxy_pool.matched("javdb.com")
    assert proxy_pool.matched("www.javdb.com")
    assert not proxy_pool.matched("nyaa.si")
    settings_store.set_many({"net.proxy_hosts": "*.jdbstatic.com, nyaa.si"})
    assert proxy_pool.matched("c1.jdbstatic.com")
    assert proxy_pool.matched("nyaa.si")
    assert not proxy_pool.matched("javdb.com")
    settings_store.set_many({"net.proxy_hosts": "*"})
    assert proxy_pool.matched("anything.example")


def test_pick_returns_none_when_disabled_or_unmatched():
    proxy_pool.sync_slots()
    assert proxy_pool.pick("javdb.com") is None  # 开关是关的
    settings_store.set_many({"net.proxy_enabled": True})
    assert proxy_pool.pick("nyaa.si") is None  # 不在白名单
    picked = proxy_pool.pick("javdb.com")
    assert picked is not None
    slot, url = picked
    assert slot == "suk-01"
    assert url == "http://127.0.0.1:17901"


def test_pick_skips_cooling_slot_and_reports_failure():
    settings_store.set_many({"net.proxy_enabled": True})
    proxy_pool.sync_slots()
    proxy_pool.report("suk-01", ok=False, code=403)
    slot, _url = proxy_pool.pick("javdb.com")
    assert slot == "suk-02"  # 一号在冷却，换二号

    row = [item for item in proxy_pool.snapshot() if item["slot"] == "suk-01"][0]
    assert row["fails"] == 1
    assert row["cooldown"] > 0
    assert row["last_code"] == 403

    # 再失败一次，冷却时间按 2 倍涨
    proxy_pool.report("suk-01", ok=False, code=403)
    again = [item for item in proxy_pool.snapshot() if item["slot"] == "suk-01"][0]
    assert again["cooldown"] > row["cooldown"]

    proxy_pool.report("suk-01", ok=True, code=200, ms=120, ip="1.2.3.4")
    healed = [item for item in proxy_pool.snapshot() if item["slot"] == "suk-01"][0]
    assert healed["fails"] == 0 and healed["cooldown"] == 0
    assert healed["ip"] == "1.2.3.4" and healed["last_ms"] == 120


def test_all_slots_cooling_reuses_the_earliest_ready_one():
    """全在冷却时不能直接放弃：直连的出口早就被封了，换个节点才是新的额度。"""
    settings_store.set_many({"net.proxy_enabled": True})
    proxy_pool.sync_slots()
    for name in ("suk-01", "suk-02", "suk-03"):
        proxy_pool.report(name, ok=False)
    picked = proxy_pool.pick("javdb.com")
    assert picked is not None
    assert picked[0].startswith("suk-") and picked[1].startswith("http://")


def test_extra_proxies_become_slots():
    settings_store.set_many({"net.extra_proxies": "127.0.0.1:7890\nsocks5://10.0.0.2:1080"})
    proxy_pool.sync_slots()
    rows = {row["slot"]: row for row in proxy_pool.snapshot()}
    assert rows["ext-01"]["url"] == "http://127.0.0.1:7890"
    assert rows["ext-02"]["url"] == "socks5://10.0.0.2:1080"
    assert rows["ext-01"]["port"] == 0

    # 配置删掉之后，多余的槽位要从表里消失
    settings_store.set_many({"net.extra_proxies": ""})
    proxy_pool.sync_slots()
    assert not [row for row in proxy_pool.snapshot() if row["slot"].startswith("ext-")]


def test_on_block_rotates_node(monkeypatch):
    settings_store.set_many({"net.proxy_enabled": True})
    proxy_pool.sync_slots()
    calls = {}

    async def fake_group(slot):
        return {"now": "节点A", "all": ["节点A", "节点B"]}

    async def fake_rotate(slot, exclude=None):
        calls["slot"] = slot
        calls["exclude"] = exclude
        return "节点B"

    monkeypatch.setattr(mihomo, "group", fake_group)
    monkeypatch.setattr(mihomo, "rotate", fake_rotate)
    monkeypatch.setattr(proxycore, "running", lambda: True)

    node = asyncio.run(proxy_pool.on_block("suk-01", code=403))
    assert node == "节点B"
    assert calls["slot"] == "suk-01"
    assert calls["exclude"] == {"节点A"}
    row = [item for item in proxy_pool.snapshot() if item["slot"] == "suk-01"][0]
    assert row["node"] == "节点B"


def test_on_block_respects_knob_and_rate_limit(monkeypatch):
    settings_store.set_many({"net.proxy_enabled": True, "net.rotate_on_block": False})
    proxy_pool.sync_slots()
    monkeypatch.setattr(proxycore, "running", lambda: True)
    assert asyncio.run(proxy_pool.on_block("suk-01")) is None  # 开关关掉就不换

    settings_store.set_many({"net.rotate_on_block": True, "net.rotate_per_min": 1})

    async def fake_group(slot):
        return {"now": "A", "all": ["A", "B"]}

    async def fake_rotate(slot, exclude=None):
        return "B"

    monkeypatch.setattr(mihomo, "group", fake_group)
    monkeypatch.setattr(mihomo, "rotate", fake_rotate)
    first = asyncio.run(proxy_pool.on_block("suk-01"))
    second = asyncio.run(proxy_pool.on_block("suk-02"))
    assert first == "B"
    assert second is None  # 一分钟只许换一次


def test_reset_clears_cooldown():
    settings_store.set_many({"net.proxy_enabled": True})
    proxy_pool.sync_slots()
    proxy_pool.report("suk-01", ok=False)
    assert proxy_pool.stats()["cooling"] == 1
    cleared = proxy_pool.reset()
    assert cleared >= 1
    assert proxy_pool.stats()["cooling"] == 0


def test_note_node_tracks_failures():
    proxy_pool.note_node("X", ok=False)
    proxy_pool.note_node("X", ok=False)
    proxy_pool.note_node("Y", ok=True, ip="9.9.9.9")
    with db.session() as conn:
        rows = {row["node"]: dict(row) for row in conn.execute("SELECT * FROM proxy_node")}
    assert rows["X"]["fails"] == 2
    assert rows["X"]["cooldown_until"] > int(time.time())
    assert rows["Y"]["fails"] == 0 and rows["Y"]["ip"] == "9.9.9.9"


def test_warm_picks_nodes_for_empty_slots(monkeypatch):
    """select 组为空时经端口请求必然失败，所以内核起来要先选一遍。"""
    picked = []

    async def fake_rotate(slot, exclude=None, **_kw):
        picked.append(slot)
        return f"{slot}-node"

    rows = [
        {"slot": "suk-01", "node": ""},
        {"slot": "suk-02", "node": "已选中"},
        {"slot": "ext-01", "node": ""},
    ]
    monkeypatch.setattr(proxy_pool, "snapshot", lambda: rows)
    monkeypatch.setattr(mihomo, "rotate", fake_rotate)
    assert asyncio.run(proxy_pool.warm()) == 1
    assert picked == ["suk-01"]
