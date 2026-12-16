"""自动下载规则。

一条规则 = 「匹配条件 + 交付参数」。新种子进库后按 `priority, id` 顺序逐条试，
第一条命中的规则负责把它交给 qBittorrent（同一轮里一条规则最多下 `max_per_run` 个）。

设计取舍：

- 规则只作用于**本轮新出现**的种子。开规则时不会把历史 78 条一次性拉下来 ——
  这是新手最容易踩的坑，历史回填要显式点「按规则扫描历史」。
- `dry_run` 只写 `rule_hits` 不真的加种，方便先观察几天正则写得对不对。
- 命中判定是纯函数 `matches()`，边界（体积/做种/排除词）全部在这里，方便单测。
"""

from __future__ import annotations

import logging
import re
import time
from typing import Any, Iterable

from . import db, notify, qbit, repo, selector, settings_store
from .numbering import normalize_query

logger = logging.getLogger(__name__)

FIELDS = (
    "name", "enabled", "priority", "pattern", "exclude", "min_size", "max_size",
    "min_seeders", "category", "savepath", "tags", "start_paused", "dry_run", "max_per_run",
    "want_tags", "exclude_tags", "want_maker", "min_score", "min_votes",
)

_SQL_COLS = """
    id, name, enabled, priority, pattern, exclude, min_size, max_size, min_seeders,
    category, savepath, tags, start_paused, dry_run, max_per_run,
    want_tags, exclude_tags, want_maker, min_score, min_votes, created_at, last_match
"""


def _row(row: Any) -> dict[str, Any]:
    data = dict(row)
    for key in ("enabled", "dry_run"):
        data[key] = bool(data.get(key))
    if data.get("start_paused") is not None:
        data["start_paused"] = bool(data["start_paused"])
    return data


def list_rules() -> list[dict[str, Any]]:
    with db.session() as conn:
        rows = conn.execute(f"SELECT {_SQL_COLS} FROM rules ORDER BY priority, id").fetchall()
    return [_row(r) for r in rows]


def get_rule(rule_id: int) -> dict[str, Any] | None:
    with db.session() as conn:
        row = conn.execute(f"SELECT {_SQL_COLS} FROM rules WHERE id=?", (rule_id,)).fetchone()
    return _row(row) if row else None


def save_rule(payload: dict[str, Any], rule_id: int | None = None) -> dict[str, Any]:
    data: dict[str, Any] = {}
    for key in FIELDS:
        if key in payload:
            data[key] = payload[key]
    if "name" in data:
        data["name"] = str(data["name"]).strip()[:80] or "未命名规则"
    if "start_paused" in data and data["start_paused"] is not None:
        data["start_paused"] = 1 if data["start_paused"] else 0
    for key in ("enabled", "dry_run"):
        if key in data:
            data[key] = 1 if data[key] else 0

    with db.session() as conn:
        if rule_id is None:
            data.setdefault("name", "未命名规则")
            data.setdefault("enabled", 1)
            data.setdefault("priority", 100)
            data.setdefault("pattern", "")
            data.setdefault("exclude", "")
            data.setdefault("created_at", int(time.time()))
            cols = ", ".join(data)
            marks = ", ".join("?" * len(data))
            cur = conn.execute(f"INSERT INTO rules ({cols}) VALUES ({marks})", list(data.values()))
            rule_id = int(cur.lastrowid)
        else:
            if not conn.execute("SELECT 1 FROM rules WHERE id=?", (rule_id,)).fetchone():
                raise KeyError(rule_id)
            if data:
                sets = ", ".join(f"{k}=?" for k in data)
                conn.execute(f"UPDATE rules SET {sets} WHERE id=?", [*data.values(), rule_id])
    return get_rule(rule_id)  # type: ignore[return-value]


def delete_rule(rule_id: int) -> bool:
    with db.session() as conn:
        cur = conn.execute("DELETE FROM rules WHERE id=?", (rule_id,))
        return cur.rowcount > 0


# ---- 匹配 -----------------------------------------------------------------

def _tokens(text: str | None) -> list[str]:
    return [t for t in re.split(r"[\s,，;；]+", (text or "").strip()) if t]


def _tag_set(raw: str | None) -> set[str]:
    """把 `torrents.tags` 拆成小写集合。

    库里的写法是 `|高清|巨乳|`（竖线包裹，见 README「标签是怎么存的」），
    但历史数据和手填的规则都可能写成逗号或空格分隔，所以两种都认。
    """
    text = (raw or "").strip()
    if not text:
        return set()
    if text.startswith("|"):
        parts = text.strip("|").split("|")
    else:
        parts = re.split(r"[\s,，;；|]+", text)
    return {p.strip().lower() for p in parts if p.strip()}


def _meta_of(infohashes: Iterable[str]) -> dict[str, dict[str, Any]]:
    """批量取「规则要用、但不在 torrents 主表查询里」的字段：标签、片商、评分。

    为什么要有这一步：`apply_new()` 拿到的是刚入库的种子，标签和片商要等
    `sites.backfill_meta()` 补、评分要等 `ratings` 抓 —— 那一刻 item 上通常一个都没有。
    不补的话「按标签/评分自动下载」等于永远不命中。
    """
    hashes = [h for h in infohashes if h]
    if not hashes:
        return {}
    out: dict[str, dict[str, Any]] = {}
    with db.session() as conn:
        for i in range(0, len(hashes), 400):
            chunk = hashes[i:i + 400]
            marks = ", ".join("?" * len(chunk))
            rows = conn.execute(
                f"""SELECT t.infohash, t.tags, t.maker, cr.score, cr.votes
                    FROM torrents t
                    LEFT JOIN code_ratings cr ON cr.code_key = t.code_key
                    WHERE t.infohash IN ({marks})""",
                chunk,
            ).fetchall()
            for row in rows:
                out[row["infohash"]] = {
                    "tags": row["tags"],
                    "maker": row["maker"],
                    "score": row["score"],
                    "votes": row["votes"],
                }
    return out


def matches(item: dict[str, Any], rule: dict[str, Any]) -> bool:
    """单条规则是否命中该种子。纯函数，无 IO。"""
    title = (item.get("title") or "").lower()
    size = int(item.get("size_bytes") or 0)
    seeders = int(item.get("seeders") or 0)
    code_key = (item.get("code_key") or "").upper()

    if rule.get("min_size") and size and size < int(rule["min_size"]):
        return False
    if rule.get("max_size") and size and size > int(rule["max_size"]):
        return False
    if rule.get("min_seeders") and seeders < int(rule["min_seeders"]):
        return False

    for token in _tokens(rule.get("exclude")):
        if token.lower() in title:
            return False

    # 标签 / 片商 / 评分：都是「有值才判」，没配就当没这条条件
    have_tags = _tag_set(item.get("tags"))
    want_tags = {t.lower() for t in _tokens(rule.get("want_tags"))}
    if want_tags and not (want_tags & have_tags):
        return False
    for token in _tokens(rule.get("exclude_tags")):
        if token.lower() in have_tags:
            return False

    want_maker = (rule.get("want_maker") or "").strip().lower()
    if want_maker and want_maker not in (item.get("maker") or "").lower():
        return False

    min_score = float(rule.get("min_score") or 0)
    if min_score:
        score = item.get("score")
        if score is None or float(score) < min_score:
            return False
    min_votes = int(rule.get("min_votes") or 0)
    if min_votes and int(item.get("votes") or 0) < min_votes:
        return False

    tokens = _tokens(rule.get("pattern"))
    if not tokens:
        # 只设了体积/做种条件时，pattern 为空表示「全都匹配」
        return True

    for token in tokens:
        key = normalize_query(token)
        if key and code_key and (code_key == key or code_key.startswith(key)):
            return True
        if key and key in title.replace("-", "").replace("_", "").upper():
            return True
        if token.lower() in title:
            return True
    return False


def match_rule(item: dict[str, Any], rules: Iterable[dict[str, Any]]) -> dict[str, Any] | None:
    for rule in rules:
        if not rule.get("enabled"):
            continue
        if matches(item, rule):
            return rule
    return None


# ---- 执行 -----------------------------------------------------------------

def log_hit(rule_id: int, infohash: str, title: str, action: str, detail: str = "") -> None:
    with db.session() as conn:
        conn.execute(
            """INSERT INTO rule_hits(rule_id, infohash, title, action, detail, created_at)
               VALUES(?,?,?,?,?,?)""",
            (rule_id, infohash, title[:300], action, detail[:500], int(time.time())),
        )
        if action in ("added", "dry"):
            conn.execute("UPDATE rules SET last_match=? WHERE id=?", (int(time.time()), rule_id))


def recent_hits(limit: int = 50) -> list[dict[str, Any]]:
    with db.session() as conn:
        rows = conn.execute(
            """SELECT h.*, r.name AS rule_name FROM rule_hits h
               LEFT JOIN rules r ON r.id = h.rule_id
               ORDER BY h.id DESC LIMIT ?""",
            (limit,),
        ).fetchall()
    return [dict(r) for r in rows]


# 2026-12 策略：规则只做匹配与记录，不再自动向 qBittorrent 加种。
# 只有用户在页面点「下载」才会写 qB；这里保留常量是为了让测试能显式打开
# 旧的投递路径，生产默认永远为 False。
AUTO_DELIVER = False


async def _deliver(item: dict[str, Any], rule: dict[str, Any]) -> tuple[str, str]:
    """把一条种子交给 qBittorrent；返回 (action, detail)。"""
    if not AUTO_DELIVER:
        return "dry", "自动发送已关闭，仅记录命中"
    settings = settings_store.get_all()
    savepath = str(rule.get("savepath") or settings.get("qbit.savepath") or "")
    category = str(rule.get("category") or settings.get("qbit.category") or "")
    tags = str(rule.get("tags") or settings.get("qbit.tags") or "")
    start_paused = rule.get("start_paused")
    if start_paused is None:
        start_paused = bool(settings.get("qbit.start_paused"))

    if rule.get("dry_run"):
        return "dry", f"{category or '-'} / {savepath or '-'}"

    client = qbit.client_from_settings()
    try:
        if category:
            await client.ensure_category(category, savepath or None)
        magnet = _magnet_for(item)
        added = await client.add(
            magnet,
            savepath=savepath or None,
            category=category or None,
            tags=tags or None,
            start_paused=bool(start_paused),
        )
        repo.log_download(
            item["infohash"], qbit_hash=None, savepath=savepath, category=category,
            status="added" if added else "exists",
            only_video=bool(settings_store.get("qbit.only_video")),
        )
        repo.record_code_for(item["infohash"], status="added" if added else "exists")
        return ("added" if added else "exists"), f"{category or '-'} / {savepath or '-'}"
    except Exception as exc:  # noqa: BLE001 - 规则不能因为一次失败就把轮询打断
        repo.log_download(
            item["infohash"], qbit_hash=None, savepath=savepath, category=category,
            status="error", error=str(exc)[:300],
        )
        return "error", str(exc)[:300]
    finally:
        await client.close()


def _magnet_for(item: dict[str, Any]) -> str:
    """取磁力；JavDB 的裸链补上公共 tracker。

    JavDB 详情页给的是 `magnet:?xt=...&dn=...`，没有 `tr=`。只靠 DHT 时 qB
    经常连不上人，尤其是新种。补上 feed 里的公共 tracker 后，qB 至少能通过
    tracker 拿到 peer 列表；这不改变 infohash，也不影响已存在的任务。
    """
    magnet = repo.magnet_for(str(item.get("infohash") or "")) or ""
    if not magnet or item.get("source_kind") != "javdb" or "tr=" in magnet:
        return magnet
    from . import feed

    return feed.build_magnet(
        str(item["infohash"]), str(item.get("title") or item["infohash"])
    )


async def _apply_javdb(
    groups: dict[str, list[dict[str, Any]]],
    rules: list[dict[str, Any]],
    already: set[str],
    budget: dict[int, int],
) -> list[dict[str, Any]]:
    """同番号聚合：先实时 scrape，再把唯一最优的活种交给 qB。"""
    candidates: dict[str, list[dict[str, Any]]] = {}
    for key, items in groups.items():
        rows = selector.candidate_rows(key)
        candidates[key] = rows or items

    flat: dict[str, dict[str, Any]] = {}
    for rows in candidates.values():
        for row in rows:
            flat[str(row["infohash"])] = row
    metas = _meta_of(flat)
    for infohash, row in flat.items():
        row.update(metas.get(infohash) or {})
    stats = await selector.live_stats(flat.values())
    for infohash, row in flat.items():
        stat = stats.get(infohash)
        if stat:
            # 规则里的 min_seeders 必须按实时值判断，否则库里是 0 的 JavDB
            # 条目会被「≥5 个做种」这类条件直接挡掉。
            row["seeders"] = stat["seeders"]
            row["leechers"] = stat["leechers"]
            row["completed"] = stat["completed"]

    results: list[dict[str, Any]] = []
    for key, items in groups.items():
        # 这里不能用新条目的库内 seeders 预判规则：JavDB 入库时就是 0，
        # 带 min_seeders 的规则会误判成「不匹配」。规则放到实时 stats 之后再套。
        fallback_rule = next((r for item in items if (r := match_rule(item, rules))), None)
        title = str((items[0].get("title") if items else "") or key)
        if repo.code_downloaded(key):
            rid = fallback_rule["id"] if fallback_rule else 0
            log_hit(rid, items[0]["infohash"], title, "dup", "同番号已下过")
            results.append({"infohash": items[0]["infohash"], "rule": fallback_rule["name"] if fallback_rule else "",
                            "action": "dup", "title": title})
            continue

        ranked = selector.rank(candidates.get(key, []), stats)
        if not ranked:
            detail = "没有 1–20GiB 且当前有做种的候选"
            rid = fallback_rule["id"] if fallback_rule else 0
            log_hit(rid, items[0]["infohash"], title, "dead", detail)
            results.append({"infohash": items[0]["infohash"], "rule": fallback_rule["name"] if fallback_rule else "",
                            "action": "dead", "detail": detail, "title": title})
            continue

        for row in ranked:
            rule = match_rule(row, rules)
            if not rule:
                continue
            limit = int(rule.get("max_per_run") or 0)
            if limit and budget.get(rule["id"], 0) >= limit:
                log_hit(rule["id"], row["infohash"], row["title"], "limit", f"本轮已达上限 {limit}")
                results.append({"infohash": row["infohash"], "rule": rule["name"], "action": "limit"})
                break
            if row["infohash"] in already:
                continue
            budget[rule["id"]] = budget.get(rule["id"], 0) + 1
            action, detail = await _deliver(dict(row), rule)
            log_hit(rule["id"], row["infohash"], row["title"], action, detail)
            logger.info("rule %s -> %s %s (%s)", rule["name"], action, row["infohash"][:8], detail)
            results.append({"infohash": row["infohash"], "rule": rule["name"], "action": action,
                            "detail": detail, "title": row["title"]})
            if action == "added":
                already.add(row["infohash"])
                await notify.notify_new([dict(row)], rule["name"])
            break
    return results


async def apply_new(hashes: list[str]) -> list[dict[str, Any]]:
    """对新入库的种子跑一遍规则。返回每条的处理结果，异常不外抛。"""
    if not hashes:
        return []
    rules = list_rules()
    if not any(r.get("enabled") for r in rules):
        return []

    already = set(repo.downloaded_hashes())
    budget: dict[int, int] = {}
    results: list[dict[str, Any]] = []
    metas = _meta_of(hashes)

    items: list[dict[str, Any]] = []
    for infohash in hashes:
        row = repo.get(infohash)
        if not row:
            continue
        item = dict(row)
        item.update(metas.get(infohash) or {})
        items.append(item)

    # JavDB 同番号往往有多个版本：先按番号聚合，统一探测活跃度，只发最优的一条。
    groups: dict[str, list[dict[str, Any]]] = {}
    plain: list[dict[str, Any]] = []
    for item in items:
        if item.get("source_kind") == "javdb":
            # 没有番号的 JavDB 行也要走选种：用 h:<infohash> 单独成组，
            # 至少能做体积过滤和实时活种检查，不能退回「直接发裸磁力」。
            key = str(item.get("code_key") or f"h:{item['infohash']}").upper()
            groups.setdefault(key, []).append(item)
        else:
            plain.append(item)
    if groups:
        results.extend(await _apply_javdb(groups, rules, already, budget))

    for item in plain:
        infohash = str(item["infohash"])
        rule = match_rule(item, rules)
        if not rule:
            continue
        limit = int(rule.get("max_per_run") or 0)
        if limit and budget.get(rule["id"], 0) >= limit:
            log_hit(rule["id"], infohash, item["title"], "limit", f"本轮已达上限 {limit}")
            results.append({"infohash": infohash, "rule": rule["name"], "action": "limit"})
            continue
        if infohash in already:
            log_hit(rule["id"], infohash, item["title"], "dup")
            results.append({"infohash": infohash, "rule": rule["name"], "action": "dup"})
            continue

        budget[rule["id"]] = budget.get(rule["id"], 0) + 1
        action, detail = await _deliver(dict(item), rule)
        log_hit(rule["id"], infohash, item["title"], action, detail)
        logger.info("rule %s -> %s %s (%s)", rule["name"], action, infohash[:8], detail)
        results.append({"infohash": infohash, "rule": rule["name"], "action": action,
                        "detail": detail, "title": item["title"]})
        if action == "added":
            already.add(infohash)
            await notify.notify_new([dict(item)], rule["name"])
    return results


async def scan_history(limit: int = 30, rule_id: int | None = None) -> dict[str, Any]:
    """按规则扫一遍最近的种子（显式触发，只补没下过的）。"""
    rules = [r for r in list_rules() if r.get("enabled") and (rule_id is None or r["id"] == rule_id)]
    if not rules:
        return {"ok": False, "error": "没有启用的规则", "results": []}

    with db.session() as conn:
        rows = conn.execute(
            """SELECT infohash FROM torrents ORDER BY published_at DESC LIMIT ?""",
            (max(1, min(limit, 500)),),
        ).fetchall()
    hashes = [r["infohash"] for r in rows]
    results = await apply_new(hashes)
    return {"ok": True, "scanned": len(hashes), "results": results}


def preview(rule: dict[str, Any], limit: int = 20) -> dict[str, Any]:
    """用最近的种子试跑规则（不发种），给前端「看看会下哪些」。"""
    with db.session() as conn:
        rows = conn.execute(
            """SELECT infohash, title, size_bytes, seeders, leechers, code_key, published_at
               FROM torrents ORDER BY published_at DESC LIMIT 500"""
        ).fetchall()
    metas = _meta_of([r["infohash"] for r in rows])
    items = []
    for row in rows:
        item = dict(row)
        item.update(metas.get(row["infohash"]) or {})
        items.append(item)
    hits = [item for item in items if matches(item, rule)]
    return {"matched": len(hits), "sample": hits[:limit], "scanned": len(rows)}
