"""代理池的选路与记账。

池子由两部分组成：内核展开的本地槽位（127.0.0.1:17901..）和用户手填的外部
HTTP 代理（``net.extra_proxies``，一行一条）。两者在 ``proxy_slot`` 里长得一样，
外部代理的 ``port`` 记 0、真地址放 ``note``。

选路规则只有三条：命中域名白名单、不在冷却期、最少失败且最久没用。全都在冷却
就返回 None —— 走直连，而不是让抓取失败。
"""

from __future__ import annotations

import logging
import time

from . import db, mihomo, proxycore, settings_store

log = logging.getLogger("suk.proxypool")

COOLDOWN_MAX = 6 * 3600
_rotations: list[float] = []


def hosts() -> list[str]:
    raw = str(settings_store.get("net.proxy_hosts", "") or "")
    return [item.strip().lower() for item in raw.replace("\n", ",").split(",") if item.strip()]


def matched(host: str) -> bool:
    host = (host or "").lower()
    if not host:
        return False
    for rule in hosts():
        if rule == "*":
            return True
        bare = rule.lstrip("*.")  # 支持 *.javdb.com 写法
        if host == bare or host.endswith("." + bare):
            return True
    return False


def enabled() -> bool:
    return bool(settings_store.get("net.proxy_enabled", False))


def _cooldown_base() -> int:
    try:
        value = int(settings_store.get("net.proxy_cooldown_sec", 1800) or 1800)
    except (TypeError, ValueError):
        value = 1800
    return max(60, min(86400, value))


def _parallel() -> int:
    try:
        value = int(settings_store.get("net.proxy_parallel", 4) or 4)
    except (TypeError, ValueError):
        value = 4
    return max(1, min(8, value))


def parallel() -> int:
    return _parallel()


def extra_proxies() -> list[str]:
    raw = str(settings_store.get("net.extra_proxies", "") or "")
    out: list[str] = []
    for line in raw.replace(",", "\n").splitlines():
        item = line.strip()
        if not item:
            continue
        if "://" not in item:
            item = "http://" + item
        out.append(item)
    return out


def sync_slots() -> None:
    """把「当前配置应该有哪几个槽位」落到表里，多出来的删掉。"""
    names = []
    rows = [(name, port, "") for name, port in zip(proxycore.slot_names(), proxycore.slot_ports())]
    for index, url in enumerate(extra_proxies(), start=1):
        rows.append((f"ext-{index:02d}", 0, url))
    with db.session() as conn:
        for name, port, note in rows:
            names.append(name)
            conn.execute(
                "INSERT INTO proxy_slot(slot, port, note) VALUES(?,?,?) "
                "ON CONFLICT(slot) DO UPDATE SET port=excluded.port, note=excluded.note",
                (name, port, note),
            )
        if names:
            marks = ",".join("?" for _ in names)
            conn.execute(f"DELETE FROM proxy_slot WHERE slot NOT IN ({marks})", names)
        else:
            conn.execute("DELETE FROM proxy_slot")


def _all_slots() -> list[dict]:
    with db.session() as conn:
        return [dict(row) for row in conn.execute("SELECT * FROM proxy_slot ORDER BY slot")]


def used_nodes(except_slot: str = "") -> set[str]:
    """别的槽位已经占着的节点，选路时要避开——否则 8 个端口同一个出口 IP。"""
    out: set[str] = set()
    for row in _all_slots():
        if row["slot"] == except_slot:
            continue
        node = str(row.get("node") or "")
        if node:
            out.add(node)
    return out


def proxy_url(row: dict) -> str:
    port = int(row.get("port") or 0)
    if port:
        return f"http://127.0.0.1:{port}"
    return str(row.get("note") or "")


def pick(host: str) -> tuple[str, str] | None:
    """返 (槽位名, 代理地址)；不该代理 / 全在冷却 → None。"""
    if not enabled() or not matched(host):
        return None
    now = int(time.time())
    slots = [
        row
        for row in _all_slots()
        if proxy_url(row) and int(row.get("cooldown_until") or 0) <= now
    ]
    if not slots:
        return None
    slots.sort(key=lambda row: (int(row.get("fails") or 0), int(row.get("ok_at") or 0), row["slot"]))
    best = slots[0]
    return best["slot"], proxy_url(best)


def report(slot: str, *, ok: bool, code: int | None = None, ms: int | None = None, ip: str | None = None) -> None:
    now = int(time.time())
    with db.session() as conn:
        row = conn.execute("SELECT fails FROM proxy_slot WHERE slot=?", (slot,)).fetchone()
        if row is None:
            return
        fails = int(row["fails"] or 0)
        if ok:
            conn.execute(
                "UPDATE proxy_slot SET fails=0, cooldown_until=0, ok_at=?, last_code=?, last_ms=?, "
                "ip=COALESCE(?, ip) WHERE slot=?",
                (now, code, ms, ip, slot),
            )
            return
        fails += 1
        until = now + min(COOLDOWN_MAX, _cooldown_base() * (2 ** (fails - 1)))
        conn.execute(
            "UPDATE proxy_slot SET fails=?, cooldown_until=?, last_code=?, last_ms=? WHERE slot=?",
            (fails, until, code, ms, slot),
        )
    if not ok:
        log.info("槽位 %s 失败 code=%s，冷却到 %s", slot, code, until)


def note_node(node: str, *, ok: bool, ip: str | None = None) -> None:
    """节点维度的记账：换节点时优先挑没失败过的。"""
    if not node:
        return
    now = int(time.time())
    with db.session() as conn:
        row = conn.execute("SELECT fails FROM proxy_node WHERE node=?", (node,)).fetchone()
        fails = int(row["fails"] or 0) if row else 0
        if ok:
            conn.execute(
                "INSERT INTO proxy_node(node, fails, cooldown_until, ip, ok_at) VALUES(?,0,0,?,?) "
                "ON CONFLICT(node) DO UPDATE SET fails=0, cooldown_until=0, ip=COALESCE(excluded.ip, ip), ok_at=excluded.ok_at",
                (node, ip, now),
            )
            return
        fails += 1
        until = now + min(COOLDOWN_MAX, _cooldown_base() * (2 ** (fails - 1)))
        conn.execute(
            "INSERT INTO proxy_node(node, fails, cooldown_until, ok_at) VALUES(?,?,?,?) "
            "ON CONFLICT(node) DO UPDATE SET fails=excluded.fails, cooldown_until=excluded.cooldown_until",
            (node, fails, until, now),
        )


def _rotate_budget() -> bool:
    """每分钟最多换 N 次节点，别把订阅里的节点全试废。"""
    try:
        limit = int(settings_store.get("net.rotate_per_min", 20) or 20)
    except (TypeError, ValueError):
        limit = 20
    limit = max(1, min(120, limit))
    now = time.time()
    _rotations[:] = [at for at in _rotations if now - at < 60]
    return len(_rotations) < limit


async def on_block(slot: str, code: int | None = None) -> str | None:
    """被封：先记账，再换节点（换完的新 IP 又是一份新额度）。"""
    report(slot, ok=False, code=code)
    if not bool(settings_store.get("net.rotate_on_block", True)):
        return None
    if not proxycore.running() or not _rotate_budget():
        return None
    info = await mihomo.group(slot)
    current = info.get("now") or ""
    note_node(current, ok=False)
    exclude = used_nodes(slot)
    if current:
        exclude.add(current)
    node = await mihomo.rotate(slot, exclude=exclude)
    if node:
        _rotations.append(time.time())
        report(slot, ok=True, code=code)
        note_node(node, ok=True)
        with db.session() as conn:
            conn.execute("UPDATE proxy_slot SET node=? WHERE slot=?", (node, slot))
    return node


async def warm() -> int:
    """给还没选节点的槽位各挑一个。

    `select` 组刚建好时 `now` 是空的，此时经该端口发请求会直接失败——
    实测就是槽位 1~4 各记了一次 `fails=1`。所以内核一起来就先选一遍。
    """
    picked = 0
    for row in snapshot():
        slot = str(row.get("slot") or "")
        if not slot.startswith("suk-") or row.get("node"):
            continue
        if await mihomo.rotate(slot, exclude=used_nodes(slot)):
            picked += 1
    if picked:
        log.info("代理池预热：%d 个槽位已选中节点", picked)
    return picked


def reset() -> int:
    with db.session() as conn:
        cur = conn.execute("UPDATE proxy_slot SET fails=0, cooldown_until=0 WHERE fails>0 OR cooldown_until>0")
        conn.execute("UPDATE proxy_node SET fails=0, cooldown_until=0 WHERE fails>0 OR cooldown_until>0")
        return cur.rowcount


def snapshot() -> list[dict]:
    now = int(time.time())
    out = []
    for row in _all_slots():
        out.append(
            {
                "slot": row["slot"],
                "port": int(row.get("port") or 0),
                "url": proxy_url(row),
                "node": row.get("node") or "",
                "ip": row.get("ip") or "",
                "fails": int(row.get("fails") or 0),
                "cooldown": max(0, int(row.get("cooldown_until") or 0) - now),
                "last_code": row.get("last_code"),
                "last_ms": row.get("last_ms"),
                "ok_at": int(row.get("ok_at") or 0),
            }
        )
    return out


def stats() -> dict:
    rows = _all_slots()
    now = int(time.time())
    cooling = sum(1 for row in rows if int(row.get("cooldown_until") or 0) > now)
    return {
        "slots": len(rows),
        "cooling": cooling,
        "fails": sum(int(row.get("fails") or 0) for row in rows),
        "parallel": parallel(),
    }
