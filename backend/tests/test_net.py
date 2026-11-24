"""`net.get` 在代理失败后的走向。

这一段的行为很具体：节点连不上时先换节点、**用新节点再试一次**，只有换不到
才退回直连。退直连意味着用本机出口去撞站点，那台机器早就被记过了。
"""

from __future__ import annotations

import asyncio

import httpx

from app import net, proxy_pool


class _Resp:
    status_code = 200
    content = b"ok"
    headers = {"content-type": "text/plain"}
    url = "https://javdb.com/"

    def raise_for_status(self) -> None:
        return None


def _patch_client(monkeypatch, failures: int):
    """前 ``failures`` 次请求抛 ConnectError，之后成功。返回调用过的出口列表。"""
    calls: list[str | None] = []

    async def fake_client(proxy=None):
        class _Client:
            async def request(self, method, url, **kw):
                calls.append(proxy)
                if len(calls) <= failures:
                    raise httpx.ConnectError("boom")
                return _Resp()

        return _Client()

    async def noop_drop(proxy=None):
        return None

    monkeypatch.setattr(net, "client", fake_client)
    monkeypatch.setattr(net, "drop", noop_drop)
    return calls


def test_transport_error_retries_on_new_node(monkeypatch):
    calls = _patch_client(monkeypatch, failures=1)
    rotated: list[str] = []

    async def fake_on_block(slot, code=0):
        rotated.append(slot)
        return "node-b"

    monkeypatch.setattr(proxy_pool, "on_block", fake_on_block)
    body, _, _ = asyncio.run(net.get("https://javdb.com/v/x", proxy="http://127.0.0.1:17901",
                                     slot="suk-01"))
    assert body == b"ok"
    assert rotated == ["suk-01"]
    # 两次都走代理：换到新节点后重试，**没有**退成直连
    assert calls == ["http://127.0.0.1:17901", "http://127.0.0.1:17901"]


def test_falls_back_to_direct_only_when_no_node_left(monkeypatch):
    calls = _patch_client(monkeypatch, failures=1)

    async def fake_on_block(slot, code=0):
        return None          # 换不到节点

    monkeypatch.setattr(proxy_pool, "on_block", fake_on_block)
    body, _, _ = asyncio.run(net.get("https://example.com/", proxy="http://127.0.0.1:17901",
                                     slot="suk-01"))
    assert body == b"ok"
    assert calls == ["http://127.0.0.1:17901", None]     # 第二次是直连
