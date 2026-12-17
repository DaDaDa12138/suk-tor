"""JavDB 番号站的抓取与解析。

从 sites.py 拆出来：整块 480 行（列表页 / 详情页 / 评分 / 预览图 / 分集 / 元数据
回填 / 代理选路），而它跟 nyaa、knaben、apibay、通用 RSS 没有任何共享状态，
只是共用 `fetch()` 的分发入口。

外部调用点（feed.py、covers.py、ratings.py、api/javdb.py、测试）仍然写
`sites.xxx` —— sites.py 把这几个名字再导出了一次。
"""
from __future__ import annotations

import asyncio
import html
import json
import logging
import re
import time
from typing import Any
from urllib.parse import quote

from selectolax.lexbor import LexborHTMLParser as HTMLParser

from . import config, net, repo
from .sites_util import hex_from_btih as _hex_from_btih, to_int as _int

logger = logging.getLogger(__name__)



_JD_BOX = "div.movie-list a.box"
_JD_BASE = "https://javdb.com"
# 请求节奏：JavDB 对高频抓取有风控（账号被 ban 过一次）。这里把并发压到 1，
# 相邻请求间隔拉到 2 秒以上 —— 一个番号 3 次请求，一分钟最多 20 来个页面。
_JD_LIST_DELAY = 2.0
_JD_DETAIL_DELAY = 2.5
_JD_MAX_DETAILS = 60
#: JavDB 会按 UA 切中英文界面（中文的日期是 `2026-10-06`，英文是 `10/06/2026`，
#: 「含磁鏈」也会变成「DL」）。这里固定用浏览器 UA，拿中文界面省掉一堆格式分支。
_JD_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
    ),
    "Accept-Language": "zh-CN,zh;q=0.9,ja;q=0.8",
}


def _parse_rating(detail: Any) -> tuple[float | None, int]:
    """详情页「評分:」那一行的分数与人次。

    结构（中英两种文案，同一节点）：:

        <div class="panel-block"><strong>評分:</strong>
          <span class="value"><span class="score-stars"><i class="icon-star"></i>…</span>
            &nbsp;4.53分, 由620人評價</span></div>

    英文界面同样的位置是 ``4.4, by 143 users``。所以文本取 ``span.score-stars`` 的
    父节点整段，分数取第一个浮点，人次取「由 N 人」或「by N users」。

    「0分, 由0人評價」等于还没有人评分，返回 ``(None, 0)`` —— 写成 0.0 会让
    「按评分排序」把没人看的片顶到最前面。
    """
    node = detail.css_first("span.score-stars")
    if node is None or node.parent is None:
        return None, 0
    text = node.parent.text(strip=True)
    # 星星本身也带文字（「×4」），粘在分数前面会变成 44.53：按它的原文前缀切掉
    stars_text = node.text(strip=True) or ""
    if stars_text and text.startswith(stars_text):
        text = text[len(stars_text):].lstrip()
    elif stars_text:
        text = text.replace(stars_text, " ", 1)
    match = re.search(r"(\d+(?:\.\d+)?)", text)
    if not match:
        return None, 0
    try:
        score = float(match.group(1))
    except ValueError:
        return None, 0
    votes = re.search(r"(?:由|by)\s*(\d+)\s*(?:人|users?)", text, re.I)
    count = int(votes.group(1)) if votes else 0
    if score <= 0:
        return None, count
    return round(score, 2), count


def _parse_samples(detail: Any, limit: int = 20) -> list[str]:
    """详情页顶部的「剧照」：`div.preview-images a.tile-item` 的 href 就是原图直链
    （`https://c0.jdbstatic.com/samples/xx/ID_l_0.jpg`），img 是同一张的 `_s_` 小图。
    这些是 jdbstatic CDN 的静态图，不需要两跳，直接下就行。"""
    out: list[str] = []
    for a in detail.css("div.preview-images a.tile-item"):
        href = (a.attributes.get("href") or "").strip()
        if not href.startswith("http"):
            continue
        if href not in out:
            out.append(href)
        if len(out) >= limit:
            break
    return out


def _parse_meta(detail: Any, *, scope: str = "") -> dict[str, Any]:
    """从详情页抠出「類別」标签、片商、磁力块标签。"""
    genres = [
        a.text(strip=True)
        for a in detail.css('a[href^="/tags?c"]')
        if a.text(strip=True) and a.attributes.get("href") != "/tags?c10=1"
    ]
    maker = ""
    for block in detail.css("div.panel-block"):
        label = block.css_first("strong")
        if label and label.text(strip=True).startswith("片商"):
            link = block.css_first('a[href^="/makers/"]')
            if link:
                maker = link.text(strip=True)
            break
    magnet_tags = [t.text(strip=True) for t in detail.css("div.magnet-name span.tag") if t.text(strip=True)]
    tags = list(dict.fromkeys(magnet_tags + genres))
    rating, rating_votes = _parse_rating(detail)
    return {
        "tags": tags,
        "maker": maker or None,
        "samples": _parse_samples(detail),
        "category_id": scope or None,
        "category_name": JD_SCOPE_LABEL.get(scope) if scope else None,
        # 评分不是 torrents 的列，调用方（backfill_meta）会先 pop 掉再写台账
        "rating": rating,
        "rating_votes": rating_votes,
    }


def _pick(url: str) -> tuple[str | None, str | None]:
    """代理池开着、且这个域名在白名单里，才返回 ``(代理地址, 槽位)``；否则直连。

    关掉开关时 ``pick`` 直接返回 None —— 行为和没有这个功能时一模一样。
    """
    from . import proxy_pool
    from urllib.parse import urlparse

    picked = proxy_pool.pick(urlparse(url).hostname or "")
    if not picked:
        return None, None
    slot, proxy = picked
    return proxy, slot


async def backfill_meta(limit: int = 40) -> int:
    """给已经入库、但还没有标签的 JavDB 条目补一次详情页元数据。"""
    # 先把「分類」对齐：老条目入库时 category_id 还是 'javdb'，按来源的 scope 补成 有碼/無碼
    for source in _javdb_sources():
        scope = str((source.get("params") or {}).get("scope") or "censored")
        repo.apply_source_scope(scope, JD_SCOPE_LABEL.get(scope, "JavDB"), int(source["id"]))
    rows = repo.rows_missing_meta("javdb", min(limit, 30))
    if not rows:
        return 0
    # 详情页是公开的；带登录 Cookie 反而可能被判定为「会话失效」返回登录页
    # （实测：带 Cookie 32915 字节 / 无 panel-block，不带 71219 字节 / 11 个 panel-block）
    async def one(row: dict[str, Any]) -> int:
        meta: dict[str, Any] = {}
        proxy, slot = _pick(row["view_url"])
        for headers in (dict(_JD_HEADERS), {}):
            try:
                raw, _c, _f = await net.get(
                    row["view_url"], delay=_JD_DETAIL_DELAY,
                    headers=headers or None, timeout=config.HTTP_TIMEOUT,
                    proxy=proxy, slot=slot,
                )
            except Exception:  # noqa: BLE001
                continue
            detail = HTMLParser(raw.decode("utf-8", errors="replace"))
            meta = _parse_meta(detail)
            if meta["tags"] or meta["maker"]:
                break
        if not meta or (not meta["tags"] and not meta["maker"] and not meta.get("samples")):
            # 详情页啥都没解析到（页面删了/结构变了）：打个已扫描标记，别每轮重试同一批
            repo.mark_meta_scanned(row["infohash"])
            return 0
        score = meta.pop("rating", None)
        votes = meta.pop("rating_votes", 0)
        repo.set_meta(row["infohash"], **meta)
        if score and row.get("code_key"):
            repo.set_rating(row["code_key"], score, votes, url=row.get("view_url"))
        return 1

    # 逐条抓，别并发：补数据不值得把账号搭进去
    total = 0
    for row in rows:
        total += await one(row)
    return total


def _javdb_sources() -> list[dict[str, Any]]:
    try:
        from . import sources

        return [row for row in sources.list_sources() if (row.get("kind") or "") == "javdb"]
    except Exception:  # noqa: BLE001
        return []


JD_SCOPE_LABEL = {
    "ranking": "榜單",
    "censored": "有碼",
    "uncensored": "無碼",
    "western": "歐美",
    "fc2": "FC2",
    "anime": "動漫",
}


_JD_SCOPE_LABEL = JD_SCOPE_LABEL


async def _fetch_javdb(source: dict[str, Any], limit: int, *, has_code=None, cookie: str = "",
                       skip_codes: set[str] | None = None, rank_cb=None,
                       min_year: int = 0, stats_out: dict[str, Any] | None = None) -> list[dict[str, Any]]:
    """JavDB list + detail with per-magnet multi-version parsing and bounded incremental rechecks.

    Permanent has_code / skip_codes skips are gone: downloaded or known codes can still
    expose a new version. Detail identity is deduped across lists/categories and governed
    by detail_state TTL/cooldown + a bounded budget (new works first, budget reserved for
    known rechecks).
    """
    from selectolax.lexbor import LexborHTMLParser as HTMLParser
    from . import db, settings_store
    from .numbering import normalize_query, parse_code
    from datetime import datetime, timezone
    from zoneinfo import ZoneInfo

    params = source.get("params") or {}
    scope = str(params.get("scope") or "censored")
    if scope not in ("censored", "uncensored", "western", "fc2", "ranking"):
        scope = "censored"
    path = str(params.get("path") or "").strip()
    if path and not path.startswith("/"):
        path = "/" + path
    if not path:
        path = f"/{scope}"
    pages = max(1, min(20, int(params.get("pages") or 1)))
    max_details = max(1, min(200, int(params.get("max_details") or _JD_MAX_DETAILS)))
    magnet_only = bool(params.get("magnet_only", False))
    fresh_only = bool(params.get("fresh_only", False))
    cookie = str(cookie or params.get("cookie") or "").strip()
    headers = dict(_JD_HEADERS)
    if cookie:
        headers["Cookie"] = cookie
    rank_at = int(time.time())
    source_id = int(source.get("id") or 0)
    stats = stats_out if stats_out is not None else {}
    stats.setdefault("lists_scanned", 0)
    stats.setdefault("works_scanned", 0)
    stats.setdefault("details_planned", 0)
    stats.setdefault("details_success", 0)
    stats.setdefault("details_failed", 0)
    stats.setdefault("details_empty", 0)
    stats.setdefault("magnets_parsed", 0)
    stats.setdefault("out_of_range", 0)
    stats.setdefault("unknown_size", 0)
    stats.setdefault("unknown_time", 0)
    stats.setdefault("skipped_cooldown", 0)
    stats.setdefault("skipped_budget", 0)
    stats.setdefault("known_rechecks", 0)
    stats.setdefault("known_recheck_success", 0)
    stats.setdefault("known_recheck_failed", 0)
    stats.setdefault("invalid_hash", 0)

    async def collect(use_headers: dict[str, str]) -> tuple[list[dict[str, Any]], int, list[tuple[str, int, int | None]]]:
        found: list[dict[str, Any]] = []
        ranks: list[tuple[str, int, int | None]] = []
        boxes = 0
        seen = 0
        for page in range(1, pages + 1):
            if len(found) >= max(limit * 2, limit + 20):
                break
            sep = "&" if "?" in path else "?"
            url = f"{_JD_BASE}{path}{sep}page={page}"
            list_proxy, list_slot = _pick(url)
            raw, _ctype, _final = await net.get(
                url, delay=_JD_LIST_DELAY, headers=use_headers, timeout=config.HTTP_TIMEOUT,
                proxy=list_proxy, slot=list_slot,
            )
            stats["lists_scanned"] += 1
            tree = HTMLParser(raw.decode("utf-8", errors="replace"))
            nodes = tree.css(_JD_BOX)
            boxes += len(nodes)
            for node in nodes:
                rank = seen
                seen += 1
                href = node.attributes.get("href") or ""
                if not href.startswith("/v/"):
                    continue
                code_node = node.css_first("div.video-title strong")
                code = code_node.text(strip=True) if code_node else ""
                if not code:
                    continue
                meta = node.css_first("div.meta")
                date_text = meta.text(strip=True) if meta else ""
                ranks.append((code, rank, _date_ts_or_none(date_text)))
                if min_year:
                    year = _year_of(date_text)
                    if year and year < min_year:
                        continue
                tags = {t.text(strip=True) for t in node.css("div.tags span.tag")}
                if magnet_only and not ({"含磁鏈", "含磁链", "DL"} & tags):
                    continue
                if fresh_only and not ({"今日新種", "今日首種", "Today", "New"} & tags):
                    continue
                parsed = parse_code(code)
                code_key = parsed[1] if parsed else normalize_query(code)
                if not code_key:
                    continue
                img = node.css_first("div.cover img")
                cover = (img.attributes.get("src") or "") if img else ""
                title_node = node.css_first("div.video-title")
                title = html.unescape(title_node.text(strip=True)) if title_node else code
                found.append({
                    "view_url": _JD_BASE + href,
                    "code": code,
                    "code_key": code_key,
                    "title": title,
                    "cover": cover,
                    "date_text": date_text,
                    "site_rank": rank,
                    "site_rank_at": rank_at,
                })
        return found, boxes, ranks

    candidates, boxes, ranks = await collect(headers)
    if boxes == 0 and cookie:
        candidates, boxes, ranks = await collect(dict(_JD_HEADERS))
    if boxes == 0:
        raise RuntimeError(
            "JavDB 列表页一条都没解析到：登录态可能已失效，或列表路径/分类不可用（检查设置页的账号与列表路径）"
        )
    if rank_cb is not None and ranks:
        try:
            rank_cb(ranks, rank_at)
        except Exception as exc:  # noqa: BLE001
            logger.warning("javdb rank write failed: %s", exc)

    # Dedupe detail identity across pages/categories within this run.
    unique: dict[str, dict[str, Any]] = {}
    for cand in candidates:
        unique.setdefault(cand["code_key"], cand)
    stats["works_scanned"] = len(candidates)

    try:
        ttl = max(3600, min(7 * 86400, int(settings_store.get("feed.javdb_recheck_ttl_sec") or 86400)))
    except Exception:  # noqa: BLE001
        ttl = 86400
    now = int(time.time())
    states: dict[str, dict[str, Any]] = {}
    if source_id:
        try:
            with db.session() as conn:
                for row in conn.execute(
                    "SELECT * FROM detail_state WHERE source_id=?", (source_id,)
                ).fetchall():
                    states[str(row["detail_key"])] = dict(row)
        except Exception:  # noqa: BLE001
            states = {}

    new_cands: list[dict[str, Any]] = []
    due_known: list[dict[str, Any]] = []
    for key, cand in unique.items():
        state = states.get(key)
        if not state or not state.get("last_attempt_at"):
            new_cands.append(cand)
            continue
        next_at = int(state.get("next_recheck_at") or 0)
        cooldown = int(state.get("cooldown_until") or 0)
        if max(next_at, cooldown) <= now:
            due_known.append(cand)
        else:
            stats["skipped_cooldown"] += 1

    # New works first, but reserve a quarter of the budget for known-code rechecks.
    reserve = min(max(1, max_details // 4), max_details)
    new_quota = max(0, max_details - reserve)
    plan = new_cands[:new_quota] + due_known[:reserve]
    plan += new_cands[new_quota:] + due_known[reserve:]
    plan = plan[:max_details]
    planned_keys = {c["code_key"] for c in plan}
    stats["details_planned"] = len(plan)
    stats["skipped_budget"] = sum(
        1 for c in new_cands + due_known if c["code_key"] not in planned_keys
    )

    def _state_write(key: str, **values: Any) -> None:
        if not source_id:
            return
        try:
            with db.session() as conn:
                conn.execute(
                    """INSERT INTO detail_state(source_id, detail_key, code_key, last_attempt_at,
                           last_success_at, next_recheck_at, last_result, fail_count, cooldown_until)
                       VALUES(?,?,?,?,?,?,?,?,?)
                       ON CONFLICT(source_id, detail_key) DO UPDATE SET
                           last_attempt_at=excluded.last_attempt_at,
                           last_success_at=COALESCE(excluded.last_success_at, detail_state.last_success_at),
                           next_recheck_at=excluded.next_recheck_at,
                           last_result=excluded.last_result,
                           fail_count=excluded.fail_count,
                           cooldown_until=excluded.cooldown_until""",
                    (
                        source_id, key, values.get("code_key"),
                        values.get("last_attempt_at"), values.get("last_success_at"),
                        values.get("next_recheck_at", 0), values.get("last_result"),
                        values.get("fail_count", 0), values.get("cooldown_until", 0),
                    ),
                )
        except Exception as exc:  # noqa: BLE001
            logger.warning("detail_state write failed: %s", exc)

    _ABS_TIME_RE = re.compile(
        r"^(\d{4})[-/](\d{1,2})[-/](\d{1,2})(?:[ T](\d{1,2}):(\d{2})(?::(\d{2}))?)?(Z|[+-]\d{2}:?\d{2})?$"
    )
    SRC_TZ = ZoneInfo("Asia/Shanghai")

    def _parse_abs_time(text: str) -> tuple[int | None, str, str]:
        raw = (text or "").strip()
        if not raw or len(raw) > 40:
            return None, "unknown", ""
        m = _ABS_TIME_RE.match(raw)
        if not m:
            return None, "unknown", ""
        y, mo, d = int(m.group(1)), int(m.group(2)), int(m.group(3))
        hh = int(m.group(4) or 0)
        mm = int(m.group(5) or 0)
        ss = int(m.group(6) or 0)
        tz = m.group(7)
        try:
            if tz:
                if tz == "Z":
                    tzi = timezone.utc
                else:
                    sign = 1 if tz[0] == "+" else -1
                    tz = tz[1:].replace(":", "")
                    tzi = timezone(sign * __import__("datetime").timedelta(hours=int(tz[:2]), minutes=int(tz[2:])))
            else:
                tzi = SRC_TZ
            dt = datetime(y, mo, d, hh, mm, ss, tzinfo=tzi)
            precision = "day" if m.group(4) is None else "second"
            return int(dt.timestamp()), precision, "javdb_detail"
        except Exception:  # noqa: BLE001
            return None, "unknown", ""

    def _parse_size(raw: str, row_text: str = "") -> int:
        text = (raw or "").strip()
        candidates = [text]
        if row_text:
            candidates.append(row_text)
        unit_re = re.compile(r"(\d+(?:\.\d+)?)\s*(TiB|TB|GiB|GB|MiB|MB|KiB|KB|B)\b", re.I)
        for candidate in candidates:
            if not candidate:
                continue
            m = unit_re.search(candidate)
            if m:
                value = float(m.group(1))
                unit = m.group(2).lower()
                mult = {
                    "tib": 1024**4, "tb": 1024**4, "gib": 1024**3, "gb": 1024**3,
                    "mib": 1024**2, "mb": 1024**2, "kib": 1024, "kb": 1024, "b": 1,
                }[unit]
                return int(round(value * mult))
            try:
                value = float(candidate)
            except ValueError:
                continue
            if value > 0:
                # Legacy JavDB data-size is a plain number in MiB.
                return int(round(value * 1024 * 1024))
        return 0

    def _row_time(row: Any) -> str:
        # ONLY a time that is actually present in this confirmed detail DOM row.
        for attr in ("data-time", "data-timestamp", "data-created-at"):
            if row.attributes.get(attr):
                return str(row.attributes.get(attr))
        for sel in ("time", "span.time", "span[data-time]", ".time"):
            node = row.css_first(sel)
            if node is not None:
                raw = node.attributes.get("datetime") or node.attributes.get("data-time") or node.text(strip=True)
                if raw:
                    return str(raw)
        return ""

    async def _detail(cand: dict[str, Any]) -> tuple[list[dict[str, Any]], str, dict[str, int]]:
        d_proxy, d_slot = _pick(cand["view_url"])
        detail_raw = None
        try:
            detail_raw, _c, _f = await net.get(
                cand["view_url"], delay=_JD_DETAIL_DELAY, headers=headers,
                timeout=config.HTTP_TIMEOUT, proxy=d_proxy, slot=d_slot,
            )
        except Exception as exc:  # noqa: BLE001
            low = str(exc).lower()
            if "429" in low:
                return [], "rate_limited", {"fail": 1}
            if "timeout" in low or "timed out" in low:
                return [], "timeout", {"fail": 1}
            if "401" in low or "403" in low or "login" in low:
                return [], "auth_fail", {"fail": 1}
            return [], "network_error", {"fail": 1}
        detail = HTMLParser(detail_raw.decode("utf-8", errors="replace"))
        anchors = detail.css("div.magnet-name a[href^=magnet]")
        if not anchors and headers.get("Cookie"):
            try:
                detail_raw, _c, _f = await net.get(
                    cand["view_url"], delay=_JD_DETAIL_DELAY, headers=_JD_HEADERS,
                    timeout=config.HTTP_TIMEOUT,
                )
                detail = HTMLParser(detail_raw.decode("utf-8", errors="replace"))
                anchors = detail.css("div.magnet-name a[href^=magnet]")
            except Exception:  # noqa: BLE001
                pass
        has_page = detail.css_first("h2.title") is not None or detail.css_first("div.panel-block") is not None
        if not anchors:
            return [], ("no_magnet" if has_page else "parse_error"), {"empty": 1, "fail": 0 if has_page else 1}

        detail_title = detail.css_first("h2.title")
        full_title = html.unescape(detail_title.text(strip=True)) if detail_title else cand["title"]
        code = cand["code"]
        if code and not full_title.startswith(code):
            full_title = f"{code} {full_title}"
        elif code and len(full_title) > len(code) and not full_title[len(code)].isspace():
            full_title = f"{code} {full_title[len(code):]}"

        genres = [
            a.text(strip=True) for a in detail.css('a[href^="/tags?c"]')
            if a.text(strip=True) and a.attributes.get("href") != "/tags?c10=1"
        ]
        maker = ""
        for block in detail.css("div.panel-block"):
            label = block.css_first("strong")
            if label and label.text(strip=True).startswith("片商"):
                link = block.css_first('a[href^="/makers/"]')
                if link:
                    maker = link.text(strip=True)
                break
        samples = _parse_samples(detail)
        rating, rating_votes = _parse_rating(detail)
        if rating:
            try:
                key = cand.get("code_key")
                if key:
                    repo.set_rating(key, rating, rating_votes, url=cand["view_url"])
            except Exception as exc:  # noqa: BLE001
                logger.warning("save rating failed for %s: %s", code, exc)

        release_ts = _date_ts_or_none(cand["date_text"])
        counts = {"parsed": 0, "out_of_range": 0, "unknown_size": 0, "unknown_time": 0, "invalid_hash": 0}
        items: list[dict[str, Any]] = []
        # Bounded storage per work: DOM order, at most 40 rows; never random-drop.
        for anchor in anchors[:40]:
            href = html.unescape(anchor.attributes.get("href") or "")
            row = anchor.parent
            size_node = None
            row_node = anchor.parent
            while row is not None:
                if row.attributes.get("data-size") or "magnet-name" in (row.attributes.get("class") or ""):
                    size_node = row
                    if row.attributes.get("data-size"):
                        break
                row = row.parent
            size_raw = ""
            if size_node is not None:
                size_raw = size_node.attributes.get("data-size") or ""
            row_node = anchor.parent
            row_text = row_node.text(strip=True) if row_node is not None else ""
            # Prefer the immediate row for size text; fall back to a small parent scope.
            size_bytes = _parse_size(size_raw, row_text)
            if not size_bytes and row_node is not None and row_node.parent is not None:
                size_bytes = _parse_size("", row_node.parent.text(strip=True)[:200])
            match = re.search(r"urn:btih:([0-9a-zA-Z]{32,40})", href, re.I)
            if not match:
                counts["invalid_hash"] += 1
                continue
            infohash = _hex_from_btih(match.group(1))
            if not infohash or not re.fullmatch(r"[0-9a-f]{40}", infohash):
                counts["invalid_hash"] += 1
                continue
            version_tags = [
                t.text(strip=True) for t in anchor.parent.css("span.tag") if t.text(strip=True)
            ] if anchor.parent is not None else []
            anchor_label = html.unescape(anchor.text(strip=True)) if anchor is not None else ""
            version_title = full_title
            if anchor_label and anchor_label.lower() not in full_title.lower():
                version_title = f"{full_title} [{anchor_label[:80]}]"
            time_raw = _row_time(row_node) if row_node is not None else ""
            t_post, t_prec, t_source = _parse_abs_time(time_raw)
            if t_post is None:
                counts["unknown_time"] += 1
            if size_bytes <= 0:
                counts["unknown_size"] += 1
            elif not (1 * 1024**3 <= size_bytes < 10 * 1024**3):
                counts["out_of_range"] += 1
            counts["parsed"] += 1
            items.append({
                "infohash": infohash,
                "title": version_title,
                "view_url": cand["view_url"],
                "torrent_url": None,
                "magnet": href,
                "category_id": scope,
                "category_name": JD_SCOPE_LABEL.get(scope, "JavDB"),
                "tags": list(dict.fromkeys(version_tags + genres)),
                "version_tags": version_tags,
                "code": code,
                "code_key": cand.get("code_key"),
                "maker": maker or None,
                "samples": samples,
                "size_bytes": size_bytes,
                "seeders": 0,
                "leechers": 0,
                "completed": 0,
                "published_at": release_ts or 0,
                "site_release_at": release_ts,
                "torrent_posted_at": t_post,
                "source_published_at": t_post,
                "time_kind": "source_published" if t_post is not None else "first_seen",
                "time_precision": t_prec if t_post is not None else "second",
                "time_source": t_source if t_post is not None else "first_seen_proxy",
                "trusted": True,
                "remake": False,
                "desc_text": f'<p><img src="{cand["cover"]}" alt="{code}"></p>' if cand["cover"] else None,
                "site_rank": cand.get("site_rank"),
                "site_rank_at": cand.get("site_rank_at"),
                "detail_key": cand["code_key"],
                "work_title": full_title,
            })
        result = "stored" if items else ("all_out_of_range" if counts["parsed"] else "no_valid_versions")
        return items, result, counts

    out: list[dict[str, Any]] = []
    for cand in plan:
        key = cand["code_key"]
        state = states.get(key) or {}
        known = bool(state.get("last_attempt_at"))
        if known:
            stats["known_rechecks"] += 1
        fail_count = int(state.get("fail_count") or 0)
        _state_write(key, code_key=key, last_attempt_at=now, last_result="attempt",
                     next_recheck_at=now + ttl, fail_count=fail_count, cooldown_until=0)
        items, result, counts = await _detail(cand)
        stats["magnets_parsed"] += counts.get("parsed", 0)
        stats["out_of_range"] += counts.get("out_of_range", 0)
        stats["unknown_size"] += counts.get("unknown_size", 0)
        stats["unknown_time"] += counts.get("unknown_time", 0)
        stats["invalid_hash"] += counts.get("invalid_hash", 0)
        if result in ("rate_limited", "timeout", "auth_fail", "network_error", "parse_error"):
            fail_count += 1
            backoff = min(6 * 3600, 300 * (2 ** min(fail_count - 1, 6)))
            stats["details_failed"] += 1
            if known:
                stats["known_recheck_failed"] += 1
            _state_write(key, code_key=key, last_attempt_at=now, last_result=result,
                         next_recheck_at=now + backoff, fail_count=fail_count,
                         cooldown_until=now + backoff)
            continue
        if not items:
            stats["details_empty"] += 1
        else:
            stats["details_success"] += 1
        if known:
            stats["known_recheck_success"] += 1
        _state_write(key, code_key=key, last_attempt_at=now, last_success_at=now,
                     last_result=result, next_recheck_at=now + ttl, fail_count=0, cooldown_until=0)
        out.extend(items)
    return out

def _year_of(text: str) -> int:
    """从 `2026-10-06` / `10/07/2026` 这类列表日期里取年份，取不到返回 0。"""
    match = re.match(r"\s*(\d{4})[-/]", text or "") or re.search(r"[-/](\d{4})\s*$", text or "")
    return int(match.group(1)) if match else 0


def _date_ts_or_none(text: str) -> int | None:
    """Date-only work release date -> UTC seconds at 00:00 Asia/Shanghai.
    Never depends on the host timezone; parse failure stays None (unknown)."""
    part = (text or "").strip()[:10]
    if not part:
        return None
    from datetime import datetime
    from zoneinfo import ZoneInfo

    for fmt in ("%Y-%m-%d", "%m/%d/%Y", "%Y/%m/%d"):
        try:
            dt = datetime.strptime(part, fmt).replace(tzinfo=ZoneInfo("Asia/Shanghai"))
            return int(dt.timestamp())
        except ValueError:
            continue
    return None


def _date_to_ts(text: str) -> int:
    """`2026-10-06` → UTC 秒（按 JST/上海所在的东八区当天 0 点算，足够排序用）。"""
    return _date_ts_or_none(text) or int(time.time())

async def search_cover(code: str) -> str | None:
    """按番号在 JavDB 搜索页找第一张封面（只读搜索页，不进详情）。

    用于补抓「DMM 没有、描述里也没有图」的番号（FC2、素人系列大多属于这类）。
    搜索结果第一屏就有 ``div.item div.cover img``，一次请求就够，节奏按
    ``_JD_LIST_DELAY`` 走——JavDB 对高频抓取会 ban 账号。
    """
    code = (code or "").strip()
    if not code:
        return None
    url = f"{_JD_BASE}/search?q={quote(code)}&f=all"
    from . import javdb_auth  # 延迟导入：javdb_auth → sources → sites 会绕回来

    headers = dict(_JD_HEADERS)
    cookie = javdb_auth.stored_cookie()
    if cookie:
        # 没 Cookie 的搜索页 403；正式源的 Cookie 是带 Cloudflare 放行的那一份
        headers["Cookie"] = cookie
    try:
        # 搜索补图是「一条一条慢慢补」的后台活，别跟列表抓取共用 2s 节奏：
        # 2026-11-25 批量补封面时把账号刷进了临时停用，恢复要 24h。
        body, _ctype, _final = await net.get(url, delay=max(5.0, _JD_LIST_DELAY), headers=headers)
    except Exception:  # noqa: BLE001 - 单条失败不能拖垮整批补抓
        return None
    tree = HTMLParser(body)
    want = code.upper().replace("_", "-")
    for item in tree.css("div.item"):
        title_node = item.css_first("div.video-title")
        if title_node is None:
            continue
        if want not in title_node.text().upper().replace("_", "-"):
            continue
        img = item.css_first("div.cover img") or item.css_first("img")
        src = (img.attributes.get("src") or "") if img is not None else ""
        if src.startswith("//"):
            return "https:" + src
        if src.startswith("http"):
            return src
    return None
