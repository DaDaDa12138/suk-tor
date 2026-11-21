import json

import pytest

from app import db, mihomo, settings_store
from app import proxycore


@pytest.fixture(autouse=True)
def _net_settings():
    keys = {
        "net.proxy_enabled": False,
        "net.sub_url": "",
        "net.slots": 3,
        "net.slot_port_base": 17901,
        "net.core_port": 19090,
        "net.sub_hours": 6,
        "net.node_filter": "",
        "net.core_secret": "unit-test-secret",
    }
    settings_store.set_many(keys)
    yield
    settings_store.set_many(keys)


def test_build_config_lists_slots_and_quotes_url():
    settings_store.set_many({"net.sub_url": "https://x.test/sub?token=a:b#c"})
    text = proxycore.build_config()
    assert "external-controller: 127.0.0.1:19090" in text
    assert "secret: \"unit-test-secret\"" in text
    # 订阅地址原样（JSON 引号包裹）写进去，冒号井号不会把 YAML 拆坏
    assert json.dumps("https://x.test/sub?token=a:b#c") in text
    assert "proxy-providers:" in text
    for name, port in (("suk-01", 17901), ("suk-02", 17902), ("suk-03", 17903)):
        assert f"    proxy: {name}" in text
        assert f"    port: {port}" in text
        assert f"  - name: in-{name}" in text
    assert "rules:" in text and "MATCH,DIRECT" in text
    assert "  enable: false" in text  # dns 不开，别去改宿主解析


def test_node_filter_only_when_set():
    assert "    filter:" not in proxycore.build_config()
    settings_store.set_many({"net.node_filter": "HK|TW"})
    assert '    filter: "HK|TW"' in proxycore.build_config()


def test_slots_and_ports_follow_settings():
    settings_store.set_many({"net.slots": 2, "net.slot_port_base": 18000})
    assert proxycore.slot_names() == ["suk-01", "suk-02"]
    assert proxycore.slot_ports() == [18000, 18001]


def test_clamps_bad_numbers():
    settings_store.set_many({"net.slots": 99, "net.slot_port_base": 80})
    assert proxycore.slots() == 8  # 最多 8 个
    assert proxycore.port_base() == 1024


def test_wanted_needs_binary_enabled_and_subscription(monkeypatch):
    monkeypatch.setattr(proxycore, "available", lambda: True)
    assert proxycore.wanted() is False  # 关着
    settings_store.set_many({"net.proxy_enabled": True})
    assert proxycore.wanted() is False  # 没订阅
    settings_store.set_many({"net.sub_url": "https://x.test/sub"})
    assert proxycore.wanted() is True
    monkeypatch.setattr(proxycore, "available", lambda: False)
    assert proxycore.wanted() is False  # 镜像里没内核


def test_write_config_and_status(tmp_path):
    settings_store.set_many({"net.sub_url": "https://x.test/sub", "net.slots": 2})
    path = proxycore.write_config()
    assert path.exists()
    assert "in-suk-01" in path.read_text(encoding="utf-8")
    status = proxycore.status()
    assert status["slots"] == 2
    assert status["ports"] == [17901, 17902]
    assert status["controller"] == "http://127.0.0.1:19090"
    assert status["running"] is False


def test_secret_is_generated_once_and_persisted(monkeypatch):
    settings_store.set_many({"net.core_secret": ""})
    first = proxycore.secret()
    assert len(first) == 32
    assert proxycore.secret() == first
    assert settings_store.get("net.core_secret") == first


def test_public_settings_hides_core_secret():
    from app import settings_store

    settings_store.set_many({"net.core_secret": "top-secret-value"})
    public = settings_store.public_settings()
    assert "net.core_secret" not in public
    assert public["net.core_secret_set"] is True


def test_supervise_tick_does_not_spawn_when_unwanted(monkeypatch):
    called = []
    monkeypatch.setattr(proxycore, "_spawn", lambda: called.append(1) or True)
    monkeypatch.setattr(proxycore, "running", lambda: False)
    proxycore.supervise_tick()
    assert called == []


def test_log_tail_reads_recent_lines():
    proxycore.LOG_PATH.parent.mkdir(parents=True, exist_ok=True)
    proxycore.LOG_PATH.write_text("a\n\nb\nc\n", encoding="utf-8")
    tail = proxycore.log_tail(2)
    assert tail == ["b", "c"] or tail == ["c"]  # 空行永远被过滤
    assert all(line.strip() for line in tail)


def test_supervise_tick_survives_dead_kernel(monkeypatch):
    """内核挂掉再被守护协程发现时，不能因为漏了 global 就抛 UnboundLocalError。"""
    monkeypatch.setattr(proxycore, "wanted", lambda: True)
    monkeypatch.setattr(proxycore, "running", lambda: False)
    monkeypatch.setattr(proxycore, "_started_at", 0.0)

    class Dead:
        def poll(self):
            return 1

    monkeypatch.setattr(proxycore, "_proc", Dead())
    spawned = []
    monkeypatch.setattr(proxycore, "_spawn", lambda: spawned.append(1))
    proxycore.supervise_tick()
    assert spawned == [1]
    assert proxycore._proc is None
    assert "退出码 1" in proxycore._last_exit


def test_mihomo_nodes_and_group(monkeypatch):
    async def fake_get(path):
        if path.endswith("/sub"):
            return {"proxies": [{"name": "A"}, {"name": "B"}]}
        if path.endswith("/suk-01"):
            return {"now": "A", "all": ["A", "B"]}
        return None

    monkeypatch.setattr(mihomo, "_get", fake_get)
    assert __import__("asyncio").run(mihomo.nodes()) == ["A", "B"]
    group = __import__("asyncio").run(mihomo.group("suk-01"))
    assert group == {"now": "A", "all": ["A", "B"]}


def test_provider_status_parses_iso_timestamp(monkeypatch):
    """mihomo 1.19 的 updatedAt 是 RFC3339 字符串，早先按 int() 解析会 500。"""

    async def fake_get(path):
        return {
            "proxies": [{"name": "A"}, {"name": "B"}],
            "updatedAt": "2026-11-21T16:02:42.733071065+08:00",
            "vehicleType": "HTTP",
        }

    monkeypatch.setattr(mihomo, "_get", fake_get)
    info = __import__("asyncio").run(mihomo.provider_status())
    assert info["nodes"] == 2
    assert info["vehicle"] == "HTTP"
    assert info["updated_at"] == int(
        __import__("datetime").datetime.fromisoformat(
            "2026-11-21T16:02:42.733071065+08:00"
        ).timestamp()
    )
    assert mihomo._ts("") == 0
    assert mihomo._ts("oops") == 0
    assert mihomo._ts(1700000000) == 1700000000


def test_mihomo_rotate_skips_current_node(monkeypatch):
    async def fake_get(path):
        return {"now": "A", "all": ["A", "B", "C"]}

    async def fake_put(path, body):
        chosen.append(body["name"])
        return True

    chosen: list[str] = []
    monkeypatch.setattr(mihomo, "_get", fake_get)
    monkeypatch.setattr(mihomo, "_put", fake_put)
    node = __import__("asyncio").run(mihomo.rotate("suk-01", exclude={"A"}))
    assert node == "B"
    assert chosen == ["B"]
    with db.session() as conn:
        row = conn.execute("SELECT node FROM proxy_slot WHERE slot='suk-01'").fetchone()
    assert row["node"] == "B"


def test_mihomo_rotate_returns_none_without_members(monkeypatch):
    async def fake_get(path):
        return {"now": "", "all": []}

    monkeypatch.setattr(mihomo, "_get", fake_get)
    assert __import__("asyncio").run(mihomo.rotate("suk-01")) is None


def test_net_client_is_cached_per_proxy():
    import asyncio

    from app import net

    async def run():
        direct = await net.client()
        direct2 = await net.client()
        proxied = await net.client("http://127.0.0.1:17901")
        proxied2 = await net.client("http://127.0.0.1:17901")
        other = await net.client("http://127.0.0.1:17902")
        assert direct is direct2
        assert proxied is proxied2
        assert proxied is not other
        assert proxied is not direct
        await net.close()
        # close 之后要能重新建，且不再复用旧对象
        rebuilt = await net.client("http://127.0.0.1:17901")
        assert rebuilt is not proxied
        await net.close()

    asyncio.run(run())
