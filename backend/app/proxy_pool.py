"""代理池的选路与记账。

池子由两部分组成：内核展开的本地槽位（127.0.0.1:17901..）和用户手填的外部
HTTP 代理（``net.extra_proxies``，一行一条）。两者在 ``proxy_slot`` 里长得一样，
外部代理的 ``port`` 记 0、真地址放 ``note``。

选路规则只有三条：命中域名白名单、不在冷却期、最少失败且最久没用。全都在冷却
就返回 None —— 走直连，而不是让抓取失败。
"""

from __future__ import annotations

import asyncio
import logging
import time

from . import db, mihomo, proxycore, settings_store

log = logging.getLogger("suk.proxypool")

_fallback_note = ""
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
    every = [row for row in _all_slots() if proxy_url(row)]
    if not every:
        return None
    slots = [row for row in every if int(row.get("cooldown_until") or 0) <= now]
    if not slots:
        # 8 个槽位全在冷却里：退回最早解冻的那个。硬走直连只会更糟——本机出口
        # 已经被 javdb 记过一次了，而槽位换个节点就是一份新额度。
        slots = [min(every, key=lambda row: int(row.get("cooldown_until") or 0))]
        # 这条每轮抓取会命中几十次，只在「挑中的槽位变了」时记一笔，免得刷屏
        global _fallback_note
        if _fallback_note != slots[0]["slot"]:
            _fallback_note = slots[0]["slot"]
            log.info("所有槽位都在冷却里，先用最早解冻的 %s", _fallback_note)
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


async def rotate_slot(slot: str) -> str | None:
    """主动换一个节点（成功了也换）：javdb 的搜索对一个 IP 只给一两次机会。"""
    if not proxycore.running():
        return None
    if not mihomo.alive():
        return None
    if not _rotate_budget():
        return None
    node = await mihomo.rotate(slot, exclude=used_nodes(slot))
    if node:
        _rotations.append(time.time())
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
    nodes = node_stats()
    return {
        "slots": len(rows),
        "cooling": cooling,
        "fails": sum(int(row.get("fails") or 0) for row in rows),
        "parallel": parallel(),
        "nodes": nodes["total"],
        "blocked": nodes["blocked"],
        "slow": nodes["slow"],
        "alive": nodes["alive"],
        "untested": nodes["untested"],
        "last_sweep": _last_sweep(),
    }


def _int_setting(key: str, default: int, lo: int, hi: int) -> int:
    try:
        value = int(settings_store.get(key, default) or default)
    except (TypeError, ValueError):
        value = default
    return max(lo, min(hi, value))


def _last_sweep() -> int:
    return _int_setting("net.last_sweep", 0, 0, 2**40)


def _node_rows() -> dict[str, dict]:
    with db.session() as conn:
        return {
            row["node"]: dict(row)
            for row in conn.execute(
                "SELECT node, fails, delay_ms, tested_at, blocked, blocked_at, "
                "blocked_reason, ok_at, ip FROM proxy_node"
            )
            if row["node"]
        }


def node_stats() -> dict:
    """订阅节点的体检结果：库里有多少条、多少被拉黑、多少还没测过。"""
    rows = _node_rows()
    blocked = [row for row in rows.values() if int(row["blocked"] or 0)]
    slow = sum(1 for row in blocked if "延迟" in str(row.get("blocked_reason") or ""))
    tested = sum(1 for row in rows.values() if int(row["tested_at"] or 0))
    return {
        "total": len(rows),
        "blocked": len(blocked),
        "slow": slow,
        "alive": len(rows) - len(blocked),
        "untested": len(rows) - tested,
    }


def node_list(limit: int = 200, only: str = "") -> list[dict]:
    rows = sorted(
        _node_rows().values(),
        key=lambda row: (int(row["blocked"] or 0), int(row["tested_at"] or 0), -int(row["delay_ms"] or 0)),
        reverse=True,
    )
    only = (only or "").strip().lower()
    if only == "blocked":
        rows = [row for row in rows if int(row["blocked"] or 0)]
    elif only == "alive":
        rows = [row for row in rows if not int(row["blocked"] or 0) and int(row["tested_at"] or 0)]
    elif only == "untested":
        rows = [row for row in rows if not int(row["tested_at"] or 0)]
    out = []
    for row in rows[: max(1, min(3000, int(limit)))]:
        out.append(
            {
                "node": row["node"],
                "delay_ms": int(row["delay_ms"] or 0),
                "tested_at": int(row["tested_at"] or 0),
                "blocked": bool(int(row["blocked"] or 0)),
                "blocked_reason": row.get("blocked_reason") or "",
                "fails": int(row["fails"] or 0),
                "ip": row.get("ip") or "",
            }
        )
    return out


def note_test(node: str, delay_ms: int, *, error: str = "") -> str:
    """记一次测活结果，返回 ``ok`` / ``slow`` / ``dead``。

    测活是「判官」：慢（超过 ``net.max_delay_ms``）和死（拿不到延迟）都直接进
    黑名单，之后选路不再考虑它；只有抓取过程中的偶发失败才走「冷却」那种温和
    的处理。手动在面板上点「解封」可以把节点捞回来。
    """
    max_delay = _int_setting("net.max_delay_ms", 3000, 200, 60000)
    block_fails = _int_setting("net.block_after_fails", 1, 1, 10)
    now = int(time.time())
    with db.session() as conn:
        row = conn.execute("SELECT fails FROM proxy_node WHERE node = ?", (node,)).fetchone()
        fails = int(row["fails"] or 0) if row else 0
        if delay_ms > 0 and delay_ms <= max_delay:
            conn.execute(
                "INSERT INTO proxy_node(node, delay_ms, tested_at, fails, ok_at, blocked, blocked_at, blocked_reason) "
                "VALUES(?,?,?,0,?,0,0,NULL) "
                "ON CONFLICT(node) DO UPDATE SET delay_ms=excluded.delay_ms, "
                "tested_at=excluded.tested_at, fails=0, ok_at=excluded.ok_at, "
                "blocked=0, blocked_at=0, blocked_reason=NULL",
                (node, int(delay_ms), now, now),
            )
            return "ok"
        slow = delay_ms > max_delay
        fails += 1
        blocked = slow or fails >= block_fails
        reason = f"延迟 {int(delay_ms)}ms 超过 {max_delay}ms" if slow else (error or "测活无响应")
        conn.execute(
            "INSERT INTO proxy_node(node, delay_ms, tested_at, fails, blocked, blocked_at, blocked_reason) "
            "VALUES(?,?,?,?,?,?,?) "
            "ON CONFLICT(node) DO UPDATE SET delay_ms=excluded.delay_ms, "
            "tested_at=excluded.tested_at, fails=excluded.fails, blocked=excluded.blocked, "
            "blocked_at=CASE WHEN excluded.blocked=1 AND proxy_node.blocked=0 "
            "THEN excluded.blocked_at ELSE proxy_node.blocked_at END, "
            "blocked_reason=CASE WHEN excluded.blocked=1 THEN excluded.blocked_reason "
            "ELSE proxy_node.blocked_reason END",
            (
                node,
                int(delay_ms),
                now,
                fails,
                1 if blocked else 0,
                now if blocked else 0,
                reason if blocked else None,
            ),
        )
        return "slow" if slow else "dead"


def block_nodes(nodes: list[str], reason: str = "手动拉黑") -> int:
    now = int(time.time())
    count = 0
    with db.session() as conn:
        for name in nodes:
            name = str(name or "").strip()
            if not name:
                continue
            conn.execute(
                "INSERT INTO proxy_node(node, blocked, blocked_at, blocked_reason) VALUES(?,1,?,?) "
                "ON CONFLICT(node) DO UPDATE SET blocked=1, "
                "blocked_at=excluded.blocked_at, blocked_reason=excluded.blocked_reason",
                (name, now, reason),
            )
            count += 1
    return count


def unblock_nodes(nodes: list[str] | None = None) -> int:
    with db.session() as conn:
        if nodes:
            count = 0
            for name in nodes:
                count += conn.execute(
                    "UPDATE proxy_node SET blocked=0, blocked_at=0, blocked_reason=NULL, fails=0 "
                    "WHERE node = ?",
                    (str(name or "").strip(),),
                ).rowcount
            return count
        return conn.execute(
            "UPDATE proxy_node SET blocked=0, blocked_at=0, blocked_reason=NULL, fails=0 WHERE blocked=1"
        ).rowcount


async def sweep(limit: int | None = None, *, max_delay: int | None = None,
                parallel: int | None = None, url: str | None = None,
                force: bool = False) -> dict:
    """按内核的体检结果给订阅节点分流：太慢的、连不上的直接拉黑。

    成绩来自 mihomo 自己每 `net.sweep_hours` 小时跑一遍的健康检查（配置里的
    ``proxy-providers.sub.health-check``），所以这个函数本身只是「读结果 + 判黑」，
    不额外发请求；``force=True`` 时另外让内核立刻重测一遍（后台跑，不阻塞）。
    """
    max_delay = max(200, min(60000, int(max_delay or _int_setting("net.max_delay_ms", 3000, 200, 60000))))
    target = str(url or settings_store.get("net.sweep_url", "") or "https://javdb.com/robots.txt")
    result: dict = {
        "ok": False,
        "tested": 0,
        "ok_count": 0,
        "slow": 0,
        "dead": 0,
        "blocked": node_stats()["blocked"],
        "reason": "",
        "refreshing": False,
        "target": target,
    }
    if not enabled():
        result["reason"] = "代理池没开"
        return result
    if not proxycore.running():
        result["reason"] = "代理内核没在跑"
        return result

    if force:
        # 内核体检是同步接口，节点多时要几分钟，丢到后台去，别把这次请求挂住
        asyncio.create_task(_refresh(target))
        result["refreshing"] = True

    history = await mihomo.node_history(target)
    if not history:
        result["reason"] = "内核还没有体检记录（订阅刚拉下来时会空一会儿）"
        return result

    total = len(history)
    alive_all = sum(1 for ms in history.values() if 0 < ms <= max_delay)
    if total >= 8 and alive_all == 0:
        # 一个都不通：多半是测活目标自己不可达，别把整份订阅误杀
        log.warning("整份订阅 %d 个节点全不通，判定测活目标 %s 不可用，本轮不写库", total, target)
        result["reason"] = f"内核测了 {total} 个节点一个都不通，检查测活目标 {target}"
        return result

    rows = _node_rows()
    limit = max(1, min(3000, int(limit or _int_setting("net.sweep_limit", 150, 1, 2000))))
    pending = [name for name in history if not int((rows.get(name) or {}).get("blocked") or 0)]
    pending.sort(key=lambda name: int((rows.get(name) or {}).get("tested_at") or 0))
    # 拉黑太久的节点拉回来复检：javdb 封 IP 是临时的，节点本身常常还是好的，
    # 只拉黑不复检等于黑名单只增不减。排在队尾，名额够才轮到。
    stale_before = int(time.time()) - _int_setting("net.unblock_hours", 12, 1, 720) * 3600
    retry = [
        name
        for name in history
        if int((rows.get(name) or {}).get("blocked") or 0)
        and int((rows.get(name) or {}).get("blocked_at") or 0) < stale_before
    ]
    retry.sort(key=lambda name: int((rows.get(name) or {}).get("blocked_at") or 0))
    pending.extend(retry)
    batch = pending[:limit]
    if not batch:
        result.update({"ok": True, "reason": "没有可测的节点（全在拉黑名单里）"})
        return result

    tally = {"ok": 0, "slow": 0, "dead": 0}
    for name in batch:
        tally[note_test(name, history[name])] += 1

    settings_store.set_many({"net.last_sweep": int(time.time())})
    log.info(
        "节点测活：判了 %d 个（内核共测 %d 个，通 %d），本轮 通 %d / 慢 %d / 死 %d，黑名单累计 %d",
        len(batch), total, alive_all, tally["ok"], tally["slow"], tally["dead"], node_stats()["blocked"],
    )
    result.update(
        {
            "ok": True,
            "tested": len(batch),
            "ok_count": tally["ok"],
            "slow": tally["slow"],
            "dead": tally["dead"],
            "blocked": node_stats()["blocked"],
        }
    )
    return result


async def _refresh(url: str) -> None:
    """让内核把整份订阅重新体检一遍（几分钟，后台跑）。"""
    try:
        ok = await mihomo.healthcheck(url)
        log.info("内核重新体检%s（目标 %s）", "完成" if ok else "失败", url)
    except Exception as exc:  # noqa: BLE001 - 后台任务不能把异常抛给事件循环
        log.warning("内核重新体检异常：%s", exc)


def sweep_due() -> bool:
    """后台是否该跑一轮测活（`net.sweep_auto` + `net.sweep_hours`）。"""
    if not bool(settings_store.get("net.sweep_auto", True)):
        return False
    hours = _int_setting("net.sweep_hours", 2, 1, 168)
    return time.time() - _last_sweep() >= hours * 3600


def _prune_hours() -> int:
    # 0 是「不清理」，不能被 `value or default` 吃掉，所以不走 _int_setting
    try:
        hours = int(settings_store.get("net.prune_hours", 24) or 0)
    except (TypeError, ValueError):
        hours = 24
    return max(0, min(720, hours))


def _last_prune() -> int:
    return _int_setting("net.last_prune", 0, 0, 2**31 - 1)


async def prune_nodes() -> dict:
    """把「已经不在订阅里」的节点从 `proxy_node` 删掉。

    订阅每刷新一次都可能换掉一批节点，旧行留着会有两个后果：`_order()` 一直把它们
    当候选（测活队列被塞满不存在的东西），黑名单里的死节点也永远躺在表里让面板越滚越长。

    护栏：新订阅只回来不到原来一半的节点时不动手——那更可能是订阅临时拉挂了，
    真删了会把攒了几天的心跳/黑名单全丢光。
    """
    if not await mihomo.alive():
        return {"ok": False, "removed": 0, "reason": "内核没在跑"}
    fresh = await mihomo.nodes()
    if not fresh:
        return {"ok": False, "removed": 0, "reason": "内核没返回节点"}
    names = set(fresh)
    with db.session() as conn:
        old = {row["node"] for row in conn.execute("SELECT node FROM proxy_node")}
    stale = old - names
    if not stale:
        settings_store.set_many({"net.last_prune": int(time.time())})
        return {"ok": True, "removed": 0, "kept": len(names), "before": len(old)}
    if len(names) < max(20, len(old) // 2):
        return {
            "ok": False,
            "removed": 0,
            "kept": len(names),
            "before": len(old),
            "reason": f"订阅只回来 {len(names)} 个节点（原来 {len(old)} 个），先不删",
        }
    with db.session() as conn:
        conn.executemany("DELETE FROM proxy_node WHERE node = ?", [(name,) for name in sorted(stale)])
    settings_store.set_many({"net.last_prune": int(time.time())})
    log.info("清理失效节点：删 %d 个，保留 %d 个", len(stale), len(names))
    return {"ok": True, "removed": len(stale), "kept": len(names), "before": len(old)}


def prune_due() -> bool:
    """后台是否该清理一轮（`net.prune_hours`，0 = 关闭）。"""
    hours = _prune_hours()
    if hours <= 0:
        return False
    return time.time() - _last_prune() >= hours * 3600
