"""代理池的运维接口。

六个动作：看状态、换订阅、测出口、换节点、清冷却、重启内核。全部只动
本地回环，不碰外部服务（测试出口除外，那是用户主动点的）。
"""

from __future__ import annotations

import asyncio
import json
import logging
import time
from typing import Any

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from .. import mihomo, net, proxy_pool, proxycore, settings_store

log = logging.getLogger("suk.api.net")
router = APIRouter(prefix="/api/net", tags=["net"])

IP_URL = "https://api.ipify.org?format=json"
CHECK_URL = "https://javdb.com/"


class SubscriptionBody(BaseModel):
    url: str = ""
    enabled: bool | None = None


class SlotsBody(BaseModel):
    slots: list[str] = Field(default_factory=list)
    url: str = ""


async def _probe(slot: str, url: str) -> dict[str, Any]:
    started = time.monotonic()
    try:
        proxy = _proxy_of(slot)
        body, _ctype, _final = await net.get(url, timeout=12.0, proxy=proxy or None, slot=slot)
    except Exception as exc:  # noqa: BLE001 - 出口探测失败就是失败，原样回报
        proxy_pool.report(slot, ok=False, ms=int((time.monotonic() - started) * 1000))
        return {
            "slot": slot,
            "ok": False,
            "error": f"{exc.__class__.__name__}",
            "ms": int((time.monotonic() - started) * 1000),
        }
    ms = int((time.monotonic() - started) * 1000)
    text = body.decode("utf-8", errors="replace")
    ip = ""
    try:
        ip = str(json.loads(text).get("ip") or "")
    except (ValueError, AttributeError):
        ip = ""
    proxy_pool.report(slot, ok=True, ms=ms, ip=ip or None)
    return {"slot": slot, "ok": True, "ip": ip, "ms": ms, "bytes": len(body)}


def _proxy_of(slot: str) -> str:
    for row in proxy_pool.snapshot():
        if row["slot"] == slot:
            return row["url"]
    return ""


def _state() -> dict[str, Any]:
    core = proxycore.status()
    provider = {"nodes": 0, "updated_at": 0, "vehicle": ""}
    if core.get("running"):
        provider = {"nodes": 0, "updated_at": 0, "vehicle": ""}
    data = {
        "core": core,
        "provider": provider,
        "pool": proxy_pool.stats(),
        "slots": proxy_pool.snapshot(),
        "settings": {
            "enabled": proxy_pool.enabled(),
            "sub_url": settings_store.get("net.sub_url", ""),
            "sub_hours": settings_store.get("net.sub_hours", 6),
            "slots": settings_store.get("net.slots", 4),
            "proxy_hosts": settings_store.get("net.proxy_hosts", ""),
            "proxy_parallel": settings_store.get("net.proxy_parallel", 4),
            "proxy_cooldown_sec": settings_store.get("net.proxy_cooldown_sec", 1800),
            "rotate_on_block": settings_store.get("net.rotate_on_block", True),
            "rotate_per_min": settings_store.get("net.rotate_per_min", 20),
            "node_filter": settings_store.get("net.node_filter", ""),
            "extra_proxies": settings_store.get("net.extra_proxies", ""),
            "slot_port_base": settings_store.get("net.slot_port_base", proxycore.DEFAULT_PORT_BASE),
            "core_port": settings_store.get("net.core_port", proxycore.DEFAULT_CONTROLLER_PORT),
            "max_delay_ms": settings_store.get("net.max_delay_ms", 3000),
            "sweep_limit": settings_store.get("net.sweep_limit", 150),
            "sweep_parallel": settings_store.get("net.sweep_parallel", 16),
            "sweep_hours": settings_store.get("net.sweep_hours", 2),
            "sweep_auto": settings_store.get("net.sweep_auto", True),
            "sweep_url": settings_store.get("net.sweep_url", ""),
            "block_after_fails": settings_store.get("net.block_after_fails", 1),
            "unblock_hours": settings_store.get("net.unblock_hours", 12),
            "prune_hours": settings_store.get("net.prune_hours", 24),
        },
        "log": proxycore.log_tail(20),
    }
    return data


@router.get("/status")
async def get_status() -> dict[str, Any]:
    data = _state()
    if data["core"].get("running"):
        data["provider"] = await mihomo.provider_status()
    return data


@router.post("/subscription")
async def post_subscription(body: SubscriptionBody) -> dict[str, Any]:
    url = body.url.strip()
    values: dict[str, Any] = {}
    if url and not url.startswith(("http://", "https://")):
        raise HTTPException(status_code=400, detail="订阅链接要以 http:// 或 https:// 开头")
    if url:
        values["net.sub_url"] = url
    if body.enabled is not None:
        values["net.proxy_enabled"] = bool(body.enabled)
    if values:
        settings_store.set_many(values)
    proxy_pool.sync_slots()
    restarted = False
    if proxycore.wanted():
        restarted = proxycore.restart()
    return {"ok": True, "restarted": restarted, **_state()}


@router.post("/test")
async def post_test(body: SlotsBody) -> dict[str, Any]:
    proxy_pool.sync_slots()
    rows = proxy_pool.snapshot()
    wanted = body.slots or [row["slot"] for row in rows]
    targets = [row for row in rows if row["slot"] in wanted and row["cooldown"] == 0]
    if not targets:
        raise HTTPException(status_code=400, detail="没有可测试的槽位（都还在冷却里）")
    url = body.url.strip() or IP_URL
    sem = asyncio.Semaphore(4)

    async def run(slot: str) -> dict[str, Any]:
        async with sem:
            return await _probe(slot, url)

    results = await asyncio.gather(*(run(row["slot"]) for row in targets))
    ok = [item for item in results if item.get("ok")]
    return {
        "ok": bool(ok),
        "tested": len(results),
        "passed": len(ok),
        "unique_ips": len({item.get("ip") for item in ok if item.get("ip")}),
        "items": results,
        "pool": proxy_pool.stats(),
    }


@router.post("/rotate")
async def post_rotate(body: SlotsBody) -> dict[str, Any]:
    proxy_pool.sync_slots()
    rows = proxy_pool.snapshot()
    wanted = body.slots or [row["slot"] for row in rows]
    out = []
    for row in rows:
        if row["slot"] not in wanted:
            continue
        node = await mihomo.rotate(row["slot"], exclude=proxy_pool.used_nodes(row["slot"]))
        out.append({"slot": row["slot"], "node": node or ""})
    proxy_pool.reset()
    return {"ok": True, "items": out, "slots": proxy_pool.snapshot()}


@router.post("/prune")
async def prune() -> dict:
    """把订阅里已经没有的节点从表里删掉（护栏：订阅突然变少时不动手）。"""
    return await proxy_pool.prune_nodes()


@router.post("/reset")
async def post_reset() -> dict[str, Any]:
    cleared = proxy_pool.reset()
    return {"ok": True, "cleared": cleared, "slots": proxy_pool.snapshot()}


@router.post("/restart")
async def post_restart() -> dict[str, Any]:
    proxy_pool.sync_slots()
    started = proxycore.restart()
    await asyncio.sleep(1.5)
    return {"ok": started, **_state()}


class SweepBody(BaseModel):
    limit: int | None = None
    max_delay: int | None = None
    force: bool = False


class NodesBody(BaseModel):
    nodes: list[str] = Field(default_factory=list)
    limit: int = 200
    only: str = ""


@router.get("/nodes")
async def get_nodes(limit: int = 200, only: str = "") -> dict[str, Any]:
    """订阅节点的体检结果（按先黑名单、后最近测过排序）。"""
    return {
        "stats": proxy_pool.node_stats(),
        "items": proxy_pool.node_list(limit=limit, only=only),
        "max_delay": settings_store.get("net.max_delay_ms", 3000),
        "last_sweep": settings_store.get("net.last_sweep", 0),
    }


@router.post("/sweep")
async def post_sweep(body: SweepBody) -> dict[str, Any]:
    """给订阅节点测活：慢的、死的直接拉黑，之后选路不再考虑。"""
    result = await proxy_pool.sweep(limit=body.limit, max_delay=body.max_delay, force=body.force)
    return {**result, "slots": proxy_pool.snapshot()}


@router.post("/nodes/block")
async def post_block_nodes(body: NodesBody) -> dict[str, Any]:
    if not body.nodes:
        raise HTTPException(status_code=400, detail="缺少节点名")
    count = proxy_pool.block_nodes(body.nodes)
    return {"ok": True, "blocked": count, "stats": proxy_pool.node_stats()}


@router.post("/nodes/unblock")
async def post_unblock_nodes(body: NodesBody) -> dict[str, Any]:
    """不给 nodes 就是全部解封；给了就只解封这几个。"""
    count = proxy_pool.unblock_nodes(body.nodes or None)
    return {"ok": True, "unblocked": count, "stats": proxy_pool.node_stats()}
