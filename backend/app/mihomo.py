"""mihomo 控制面客户端（内部回环，不对外暴露）。

只做四件事：查节点、查槽位、换节点、热加载配置。所有调用 4 秒超时、
异常一律吞掉返回 None —— 内核是加速器，它出问题不能把抓取主流程拖死。
"""

from __future__ import annotations

import logging
import time
from datetime import datetime

import httpx

from . import db, proxycore

log = logging.getLogger("suk.mihomo")

TIMEOUT = 4.0
PROVIDER = "sub"


def _base() -> str:
    return f"http://127.0.0.1:{proxycore.controller_port()}"


def _headers() -> dict[str, str]:
    return {"Authorization": f"Bearer {proxycore.secret()}"}


async def _get(path: str) -> dict | list | None:
    try:
        async with httpx.AsyncClient(timeout=TIMEOUT, trust_env=False) as client:
            resp = await client.get(f"{_base()}{path}", headers=_headers())
            if resp.status_code != 200:
                return None
            return resp.json()
    except (httpx.HTTPError, ValueError, OSError):
        return None


async def _put(path: str, body: dict) -> bool:
    try:
        async with httpx.AsyncClient(timeout=TIMEOUT, trust_env=False) as client:
            resp = await client.put(f"{_base()}{path}", headers=_headers(), json=body)
            return resp.status_code in (200, 204)
    except (httpx.HTTPError, OSError):
        return False


async def alive() -> bool:
    data = await _get("/version")
    return isinstance(data, dict) and bool(data.get("version"))


async def version() -> str:
    data = await _get("/version")
    return str(data.get("version") or "") if isinstance(data, dict) else ""


async def nodes() -> list[str]:
    """订阅里的节点名列表。"""
    data = await _get(f"/providers/proxies/{PROVIDER}")
    if not isinstance(data, dict):
        return []
    items = data.get("proxies") or []
    names: list[str] = []
    for item in items:
        name = item.get("name") if isinstance(item, dict) else item
        if name:
            names.append(str(name))
    return names


def _ts(value: object) -> int:
    """把内核返回的时间戳统一成 epoch 秒。

    mihomo 1.19 起 `updatedAt` 是 RFC3339 字符串（`2026-11-21T16:02:42.7+08:00`），
    老版本是数字；两种都要吃，解析不出来就当 0 而不是抛 500。
    """
    if isinstance(value, (int, float)):
        return int(value)
    text = str(value or "").strip()
    if not text:
        return 0
    try:
        return int(float(text))
    except ValueError:
        pass
    try:
        return int(datetime.fromisoformat(text.replace("Z", "+00:00")).timestamp())
    except ValueError:
        return 0


async def provider_status() -> dict:
    data = await _get(f"/providers/proxies/{PROVIDER}")
    if not isinstance(data, dict):
        return {"nodes": 0, "updated_at": 0, "vehicle": ""}
    return {
        "nodes": len(data.get("proxies") or []),
        "updated_at": _ts(data.get("updatedAt")),
        "vehicle": str(data.get("vehicleType") or ""),
    }


async def group(slot: str) -> dict:
    data = await _get(f"/proxies/{slot}")
    if not isinstance(data, dict):
        return {"now": "", "all": []}
    return {"now": str(data.get("now") or ""), "all": [str(n) for n in (data.get("all") or [])]}


def _order(candidates: list[str]) -> list[str]:
    """最少失败、最久没用的节点优先：把订阅当成一个 LRU 队列来消耗。"""
    if not candidates:
        return []
    with db.session() as conn:
        rows = {
            row["node"]: row
            for row in conn.execute("SELECT node, fails, ok_at, cooldown_until FROM proxy_node")
            if row["node"]
        }
    now = int(time.time())

    def key(name: str) -> tuple[int, int, int]:
        row = rows.get(name)
        if not row:
            return (0, 0, 0)
        cooled = 1 if int(row["cooldown_until"] or 0) > now else 0
        return (cooled, int(row["fails"] or 0), int(row["ok_at"] or 0))

    return sorted(candidates, key=key)


async def rotate(slot: str, *, exclude: set[str] | None = None) -> str | None:
    """把槽位切到一个新节点（新出口 IP），返回节点名。"""
    info = await group(slot)
    members = info.get("all") or []
    if not members:
        return None
    skip = set(exclude or ())
    skip.add(info.get("now") or "")
    pool = [name for name in _order(members) if name not in skip]
    if not pool:
        pool = [name for name in _order(members) if name != (info.get("now") or "")]
    if not pool:
        return None
    for name in pool[:5]:
        if await _put(f"/proxies/{slot}", {"name": name}):
            with db.session() as conn:
                conn.execute(
                    "INSERT INTO proxy_slot(slot, node) VALUES(?, ?) "
                    "ON CONFLICT(slot) DO UPDATE SET node=excluded.node",
                    (slot, name),
                )
            log.info("槽位 %s 切到节点 %s", slot, name)
            return name
    return None


async def delay(slot: str, url: str = "https://www.gstatic.com/generate_204", timeout_ms: int = 5000) -> int:
    data = await _get(f"/proxies/{slot}/delay?url={url}&timeout={timeout_ms}")
    if isinstance(data, dict):
        try:
            return int(data.get("delay") or 0)
        except (TypeError, ValueError):
            return 0
    return 0


async def reload(path: str) -> bool:
    return await _put("/configs", {"path": path})
