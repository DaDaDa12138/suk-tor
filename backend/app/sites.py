"""多站点订阅源适配器。

一个「订阅源」原来只有 sukebei 的 RSS 一种形态。想加别的站时，问题不在
抓取，而在**字段对齐**：每个站的标题、体积、做种数、时间戳、磁力链接放的
位置都不一样，甚至有的站根本没有 RSS（只有 JSON 接口）。

这里把「怎么从一个站拿一页列表」收成一个函数 `fetch(kind, source, limit)`，
返回统一的 item 结构（和 `feed.parse_rss()` 完全一致），后面的入库、番号
抽取、封面队列、规则匹配都不用关心数据来自哪个站。

支持的 kind：

- `nyaa`    sukebei 的 RSS（原有逻辑，仍由 `feed.refresh_source` 处理，
            因为只有它支持列表页回溯）
- `knaben`  api.knaben.org 的聚合索引（POST JSON）。它把 1337x / TPB /
            TokyoTosho / Nyaa 等站的条目聚在一起，分类用数字 id，
            `5001000` = XXX / Video，`5005000` = XXX / Other
- `apibay`  The Pirate Bay 的 apibay.org JSON 接口，`cat=500` 是成人分类
- `javdb`   JavDB 番号站（HTML 抓取）：列表页给番号 + 官方封面 + 日期，
            详情页给磁力链（含体积）。它按「磁链更新」排序，新片每天都有，
            是唯一「既有封面又有种子」的日更源
- `rss`     任意标准 RSS：磁力链接或 infoHash 写在 `<description>` /
            `<enclosure>` 里即可（Tokyo Toshokan、多数 tracker 的 RSS 都是这种）

所有适配器都只发一两个请求、不带 Cookie、不带登录态；抓不到的站就是抓不到，
不猜、不绕。
"""

from __future__ import annotations

import asyncio
import email.utils
import html
import json
import re
import time
from datetime import timezone
from typing import Any
from urllib.parse import quote, urlencode

from selectolax.lexbor import LexborHTMLParser as HTMLParser

from . import config, net, repo
from .sites_util import hex_from_btih as _hex_from_btih, to_int as _int

KINDS = ("nyaa", "knaben", "apibay", "javdb", "javbus", "rss")

KIND_LABEL = {
    "nyaa": "Sukebei",
    "knaben": "Knaben 聚合",
    "apibay": "The Pirate Bay",
    "javdb": "JavDB 番号站",
    "javbus": "JavBus API 正式源",
    "rss": "通用 RSS",
}

#: 开箱可用的推荐源。`params` 会原样存进 sources.params，抓取时读回来。
PRESETS: list[dict[str, Any]] = [
    {
        "key": "javdb-censored",
        "name": "JavDB · 有码新片",
        "kind": "javdb",
        "url": "javdb://default",
        "params": {"scope": "censored", "pages": 2, "magnet_only": True},
        "note": "番号站：官方封面 + 磁力一次拿全，已入库的番号自动跳过详情页",
    },
    {
        "key": "javdb-today",
        "name": "JavDB · 今日新种",
        "kind": "javdb",
        "url": "javdb://default",
        "params": {"scope": "censored", "pages": 3, "magnet_only": True, "fresh_only": True},
        "note": "只收今天新出种的番号（「今日新種 / 今日首種」标签），每天几十条",
    },
    {
        "key": "javdb-uncensored",
        "name": "JavDB · 无码",
        "kind": "javdb",
        "url": "javdb://default",
        "params": {"scope": "uncensored", "pages": 2, "magnet_only": True},
        "note": "匿名看不到，需要在源卡片里填登录 Cookie",
    },
    # ---- 榜单：站点固定 60 条、没有分页（`&page=2` 与第 1 页完全一样），pages 必须写 1 ----
    {
        "key": "javdb-rank-playback",
        "name": "JavDB · 每日高分",
        "kind": "javdb",
        "url": "javdb://default",
        "params": {"scope": "ranking", "path": "/rankings/playback?p=daily&t=high_score", "pages": 1, "max_details": 60},
        "note": "播放榜（每日高分）。榜单是固定 60 条、无分页，抓一轮就全了；不需要登录",
    },
    {
        "key": "javdb-rank-movies",
        "name": "JavDB · 分类榜",
        "kind": "javdb",
        "url": "javdb://default",
        "params": {"scope": "ranking", "path": "/rankings/movies?t=censored", "pages": 1, "max_details": 60},
        "note": "有码分类榜（可改 t=uncensored/western/fc2/all）。同样 60 条无分页，不需要登录",
    },
    # ---- 标签页：40 条/页、可翻页，`c10=1` 只留「有磁力可播」的条目；匿名打开是登录页 ----
    {
        "key": "javdb-tags-censored",
        "name": "JavDB · 有码标签",
        "kind": "javdb",
        "url": "javdb://default",
        "params": {"scope": "censored", "path": "/tags?c10=1", "pages": 2, "max_details": 40},
        "note": "标签页（最近更新 + 有磁力）。第一页多是预约发售的将来日期，第二页起才是当天；需要登录",
    },
    {
        "key": "javdb-tags-uncensored",
        "name": "JavDB · 无码标签",
        "kind": "javdb",
        "url": "javdb://default",
        "params": {"scope": "uncensored", "path": "/tags/uncensored?c10=1", "pages": 2, "max_details": 40},
        "note": "无码标签页，需要登录 Cookie",
    },
    {
        "key": "javdb-tags-western",
        "name": "JavDB · 欧美标签",
        "kind": "javdb",
        "url": "javdb://default",
        "params": {"scope": "western", "path": "/tags/western?c10=1", "pages": 2, "max_details": 40},
        "note": "欧美标签页，标题没有番号（Blackedraw.2026.11.17 这类），只能按 infohash 去重",
    },
    {
        "key": "javdb-tags-fc2",
        "name": "JavDB · FC2 标签",
        "kind": "javdb",
        "url": "javdb://default",
        "params": {"scope": "fc2", "path": "/tags/fc2?c10=1", "pages": 2, "max_details": 40},
        "note": "FC2 标签页，番号形如 FC2-5009781（归一成 FC25009781 去重）",
    },
]

_TPB_CATS = {
    "500": "Porn",
    "501": "Porn / HD",
    "502": "Porn / Movies",
    "503": "Porn / Pictures",
    "504": "Porn / Games",
}

_BTIH_RE = re.compile(r"urn:btih:([0-9a-zA-Z]{32,40})", re.I)
_MAGNET_RE = re.compile(r"magnet:\?[^\"'\s<>]+", re.I)


def _magnet(infohash: str, title: str) -> str:
    from .feed import build_magnet

    return build_magnet(infohash, title)


def _iso_to_ts(value: str | None) -> int | None:
    """ISO timestamp → unix seconds; missing/invalid returns None (never now())."""
    if not value:
        return None
    try:
        from datetime import datetime

        dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return int(dt.timestamp())
    except (TypeError, ValueError):
        return None


def _rfc822_to_ts(value: str | None) -> int | None:
    if not value:
        return None
    try:
        dt = email.utils.parsedate_to_datetime(value)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return int(dt.timestamp())
    except (TypeError, ValueError):
        return None



# --------------------------------------------------------------------------- #
# Knaben
# --------------------------------------------------------------------------- #
async def _fetch_knaben(source: dict[str, Any], limit: int) -> list[dict[str, Any]]:
    params = source.get("params") or {}
    body = {
        "query": params.get("query") or "*",
        "categories": params.get("categories") or [5001000],
        "order_by": params.get("order_by") or "date",
        "order_direction": params.get("order_direction") or "desc",
        "from": 0,
        "size": min(100, max(1, int(params.get("size") or limit))),
        "hide_unsafe": False,
    }
    url = source.get("url") or "https://api.knaben.org/v1"
    raw, _ctype, _final = await net.get(
        url, delay=1.0, method="POST", json_body=body, timeout=config.HTTP_TIMEOUT
    )
    data = json.loads(raw.decode("utf-8", errors="replace") or "{}")
    items: list[dict[str, Any]] = []
    for hit in data.get("hits", [])[:limit]:
        infohash = str(hit.get("hash") or "").lower()
        title = html.unescape(str(hit.get("title") or "")).strip()
        if len(infohash) != 40 or not title:
            continue
        cats = hit.get("categoryId") or []
        published = _iso_to_ts(hit.get("date"))
        items.append(
            {
                "infohash": infohash,
                "title": title,
                "view_url": hit.get("details") or hit.get("magnetUrl") or "",
                "torrent_url": None,
                "magnet": hit.get("magnetUrl") or None,
                "category_id": str(cats[0]) if cats else None,
                "category_name": hit.get("category"),
                "size_bytes": _int(hit.get("bytes")),
                "seeders": _int(hit.get("seeders")),
                "leechers": _int(hit.get("peers")),
                "completed": _int(hit.get("grabs")),
                "published_at": published or 0,
                "torrent_posted_at": published,
                "source_published_at": published,
                "time_kind": "source_published" if published else "unknown",
                "time_precision": "second" if published else "unknown",
                "time_source": "knaben_date" if published else "",
                "trusted": False,
                "remake": False,
                # TPB / 1337x 的描述里有截图站链接（trafficimage 等），封面和图集都用得上
                "desc_text": html.unescape(str(hit.get("description") or ""))[:4000] or None,
            }
        )
    return items


# --------------------------------------------------------------------------- #
# The Pirate Bay (apibay)
# --------------------------------------------------------------------------- #
async def _fetch_apibay(source: dict[str, Any], limit: int) -> list[dict[str, Any]]:
    params = source.get("params") or {}
    query = str(params.get("query") or "porn").strip() or "porn"
    cat = str(params.get("cat") or "500")
    base = source.get("url") or "https://apibay.org/q.php"
    url = f"{base}?{urlencode({'q': query, 'cat': cat})}"
    raw, _ctype, _final = await net.get(url, delay=1.0, timeout=config.HTTP_TIMEOUT)
    rows = json.loads(raw.decode("utf-8", errors="replace") or "[]")
    items: list[dict[str, Any]] = []
    for row in rows[:limit]:
        if str(row.get("id")) == "0":  # apibay 用一行 id=0 表示「没结果」
            continue
        infohash = str(row.get("info_hash") or "").lower()
        title = html.unescape(str(row.get("name") or "")).strip()
        if len(infohash) != 40 or not title:
            continue
        added = _int(row.get("added")) or None
        items.append(
            {
                "infohash": infohash,
                "title": title,
                "view_url": f"https://thepiratebay.org/description.php?id={row.get('id')}",
                "torrent_url": None,
                "magnet": None,
                "category_id": f"tpb-{row.get('category')}",
                "category_name": _TPB_CATS.get(str(row.get("category")), "Porn"),
                "size_bytes": _int(row.get("size")),
                "seeders": _int(row.get("seeders")),
                "leechers": _int(row.get("leechers")),
                "completed": 0,
                "published_at": added or 0,
                "torrent_posted_at": added,
                "source_published_at": added,
                "time_kind": "source_published" if added else "unknown",
                "time_precision": "second" if added else "unknown",
                "time_source": "apibay_added" if added else "",
                "trusted": False,
                "remake": False,
            }
        )
    return items


# --------------------------------------------------------------------------- #
# 通用 RSS
# --------------------------------------------------------------------------- #
_SIZE_RE = re.compile(r"<size>(\d+)</size>", re.I)
_SEED_RE = re.compile(r"<(?:torrent:)?(?:seeders|seeds)>(\d+)<", re.I)
_LEECH_RE = re.compile(r"<(?:torrent:)?(?:leechers|peers)>(\d+)<", re.I)


def parse_generic_rss(xml_text: str | bytes) -> list[dict[str, Any]]:
    """Parse RSS/Atom/Torznab via the structured, safety-limited parser."""
    from .feedparse import parse_feed

    result = parse_feed(xml_text)
    return result.items if result.ok else []




# JavDB 那一大块搬到了 sites_javdb.py，这里再导出一次：feed.py、covers.py、
# ratings.py、api/javdb.py 和测试都写 `sites.xxx`，一行都不用改。
from .sites_javdb import (  # noqa: E402
    JD_SCOPE_LABEL,
    _JD_BASE,
    _JD_BOX,
    _JD_HEADERS,
    _JD_LIST_DELAY,
    _JD_MAX_DETAILS,
    _JD_SCOPE_LABEL,
    _date_to_ts,
    _detail_identity,
    _fetch_javdb,
    _parse_rating,
    _parse_rating_info,
    _parse_samples,
    _pick,
    backfill_meta,
    detail_need_decision,
    javdb_commit_failed,
    javdb_commit_success,
    javdb_pending_stats,
    search_cover,
)

async def _fetch_rss(source: dict[str, Any], limit: int, stats_out: dict[str, Any] | None = None) -> list[dict[str, Any]]:
    from . import safefetch, settings_store
    from .feedparse import MAX_BYTES, FeedFetchError, parse_feed

    url = str(source.get("url") or "")
    stats = stats_out if stats_out is not None else {}
    try:
        raw, ctype, final_url = await safefetch.fetch(
            url, settings_getter=settings_store.get, max_bytes=MAX_BYTES,
            timeout=config.HTTP_TIMEOUT, user_agent=config.USER_AGENT,
        )
    except safefetch.SafeFetchError as exc:
        kind = {"access_restricted": "access_denied", "rate_limited": "rate_limited"}.get(exc.code, "network_error")
        raise FeedFetchError(kind, exc.message) from exc
    import time as _time

    result = parse_feed(raw, ctype, observed_at=int(_time.time()))
    # Typed parser capabilities + counters travel with the result into health.
    stats["feed_entries"] = int(result.entries)
    stats["feed_versions"] = int(result.versions)
    stats["feed_truncated"] = 1 if result.truncated else 0
    stats["feed_missing_fields"] = sum(int(v) for v in (result.missing_fields or {}).values())
    stats["feed_conflicts"] = sum(int(v) for v in (result.conflicts or {}).values())
    stats["feed_root_rss"] = 1 if result.capabilities.has_rss else 0
    stats["feed_root_atom"] = 1 if result.capabilities.has_atom else 0
    stats["feed_torznab"] = 1 if result.capabilities.has_torznab else 0
    stats["feed_ok_empty"] = 1 if result.kind == "ok_empty" else 0
    stats["feed_metadata_only"] = 1 if result.kind == "metadata_only" else 0
    stats["feed_partial"] = 1 if result.kind == "partial" else 0
    stats["feed_parse_ok"] = 1 if result.ok else 0
    stats["feed_http_requests"] = 1
    for key, value in (result.evidence or {}).items():
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            stats[f"feed_{key}"] = int(value)
    if result.kind == "metadata_only":
        # Parsed diagnostics only: no identity was verifiable, so nothing is
        # ingested and the caller records a non-success outcome.
        return []
    if not result.ok:
        raise FeedFetchError(result.kind, result.message or "订阅解析失败")
    return result.items[:limit]

# --------------------------------------------------------------------------- #
# 入口
# --------------------------------------------------------------------------- #
async def fetch(
    kind: str,
    source: dict[str, Any],
    limit: int = 100,
    *,
    has_code=None,
    cookie: str = "",
    skip_codes: set[str] | None = None,
    rank_cb=None,
    min_year: int = 0,
    stats_out: dict[str, Any] | None = None,
) -> list[dict[str, Any]]:
    if kind == "knaben":
        return await _fetch_knaben(source, limit)
    if kind == "apibay":
        return await _fetch_apibay(source, limit)
    if kind == "javdb":
        from . import repo

        return await _fetch_javdb(
            source, limit, has_code=has_code or repo.has_code, cookie=cookie,
            skip_codes=skip_codes, rank_cb=rank_cb, min_year=min_year, stats_out=stats_out,
        )
    if kind == "javbus":
        from . import sites_javbus

        return await sites_javbus.fetch(source, limit, stats_out=stats_out)
    if kind == "rss":
        return await _fetch_rss(source, limit, stats_out=stats_out)
    raise ValueError(f"unsupported source kind: {kind}")


def preset_by_key(key: str) -> dict[str, Any] | None:
    for item in PRESETS:
        if item["key"] == key:
            return item
    return None
