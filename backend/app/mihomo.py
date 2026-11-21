"""mihomo 控制面客户端（内部回环，不对外暴露）。

只做四件事：查节点、查槽位、换节点、热加载配置。所有调用 4 秒超时、
异常一律吞掉返回 None —— 内核是加速器，它出问题不能把抓取主流程拖死。
"""

from __future__ import annotations

import logging
import time
from datetime import datetime
from urllib.parse import quote

import httpx

from . import db, proxycore

log = logging.getLogger("suk.mihomo")

TIMEOUT = 4.0
PROVIDER = "sub"


def _base() -> str:
    return f"http://127.0.0.1:{proxycore.controller_port()}"


def _headers() -> dict[str, str]:
    return {"Authorization": f"Bearer {proxycore.secret()}"}


async def _get(path: str, timeout: float | None = None) -> dict | list | None:
    try:
        async with httpx.AsyncClient(timeout=timeout or TIMEOUT, trust_env=False) as client:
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
    """没被拉黑 → 不在冷却 → 失败少 → 最久没用 → 延迟小的先上。

    把订阅当成一个 LRU 队列来消耗；测活判定为「死」或「太慢」的节点
    （``proxy_node.blocked = 1``）直接跳过，不参与排序。
    """
    if not candidates:
        return []
    with db.session() as conn:
        rows = {
            row["node"]: row
            for row in conn.execute(
                "SELECT node, fails, ok_at, cooldown_until, blocked, delay_ms FROM proxy_node"
            )
            if row["node"]
        }
    now = int(time.time())
    blocked = {name for name, row in rows.items() if int(row["blocked"] or 0)}
    pool = [name for name in candidates if name not in blocked]
    if not pool:
        # 全被拉黑了：宁可慢也别没得选，退回原列表并留一条日志
        log.warning("订阅里 %d 个节点全在拉黑名单里，本轮不过滤", len(candidates))
        pool = list(candidates)

    def key(name: str) -> tuple[int, int, int, int]:
        row = rows.get(name)
        if not row:
            # 没测过的节点排在「已知活的」后面，但还在「已知死的」前面
            return (0, 0, 0, 10000)
        cooled = 1 if int(row["cooldown_until"] or 0) > now else 0
        delay = int(row["delay_ms"] or 0)
        return (
            cooled,
            int(row["fails"] or 0),
            int(row["ok_at"] or 0),
            # 0 表示「没测过 / 挂了」，不能因为数字小就排到最前面
            delay if delay > 0 else 99999,
        )

    return sorted(pool, key=key)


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


async def delay(name: str, url: str = "https://www.gstatic.com/generate_204", timeout_ms: int = 5000) -> int:
    """测一个节点（或一个组）的延迟，单位毫秒；0 表示不通。

    节点名里常有中文、空格、`@`、`|`，必须整段百分号编码，否则 URL 会被
    httpx 拆坏（实测 `关注@flymaf TG频道` 这类名字不编码直接 400）。
    """
    path = f"/proxies/{quote(str(name), safe='')}/delay?url={quote(url, safe='')}&timeout={int(timeout_ms)}"
    # httpx 自己的等待时间要长于内核给我的超时，否则慢节点会被本地先掐断、误判成「死」
    data = await _get(path, timeout=max(TIMEOUT, timeout_ms / 1000 + 3.0))
    if isinstance(data, dict):
        try:
            return int(data.get("delay") or 0)
        except (TypeError, ValueError):
            return 0
    return 0


async def reload(path: str) -> bool:
    return await _put("/configs", {"path": path})

async def node_history(url: str = "") -> dict[str, int]:
    """读内核给每个节点打的体检成绩：``{节点名: 延迟毫秒}``（0 = 不通）。

    mihomo 会把健康检查结果挂在 `/providers/proxies/<provider>` 的每个节点上，
    结构是 ``history: [{time, delay}]``；指定了 ``url`` 时优先读 ``extra[url]``，
    因为同一份订阅可能被不同目标测过（gstatic 的 204 和 javdb 的 robots.txt
    成绩不能混为一谈）。
    """
    data = await _get(f"/providers/proxies/{PROVIDER}", timeout=25.0)
    if not isinstance(data, dict):
        return {}
    out: dict[str, int] = {}
    for item in data.get("proxies") or []:
        if not isinstance(item, dict):
            continue
        name = item.get("name")
        if not name:
            continue
        delay = 0
        found = False
        extra = item.get("extra")
        if url and isinstance(extra, dict):
            entry = extra.get(url)
            history = entry.get("history") if isinstance(entry, dict) else None
            if history:
                delay = int(history[-1].get("delay") or 0)
                found = True
        if not found:
            history = item.get("history") or []
            if history:
                delay = int(history[-1].get("delay") or 0)
                found = True
        # 没测过的节点不进结果：内核还没给它打分，不能当成「死」
        if found:
            out[str(name)] = delay
    return out


async def healthcheck(url: str, timeout: float = 300.0) -> bool:
    """让内核把整份订阅重新体检一遍（同步接口，节点多时要几分钟）。"""
    path = f"/providers/proxies/{PROVIDER}/healthcheck?url={quote(url, safe='')}"
    try:
        ok = await _get(path, timeout=timeout)
    except Exception:  # noqa: BLE001 - 体检失败不该冒泡到调用方
        return False
    return ok is not None
