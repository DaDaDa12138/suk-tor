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

KINDS = ("nyaa", "knaben", "apibay", "javdb", "rss")

KIND_LABEL = {
    "nyaa": "Sukebei",
    "knaben": "Knaben 聚合",
    "apibay": "The Pirate Bay",
    "javdb": "JavDB 番号站",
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


def _iso_to_ts(value: str | None) -> int:
    """`2026-10-30T09:09:02+00:00` → unix 秒；解析不了就用当前时间。"""
    if not value:
        return int(time.time())
    try:
        from datetime import datetime

        dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return int(dt.timestamp())
    except (TypeError, ValueError):
        return int(time.time())


def _rfc822_to_ts(value: str | None) -> int:
    if not value:
        return int(time.time())
    try:
        dt = email.utils.parsedate_to_datetime(value)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return int(dt.timestamp())
    except (TypeError, ValueError):
        return int(time.time())


def _int(value: Any) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return 0


def _hex_from_btih(raw: str) -> str | None:
    """32 位 base32 的 btih 转 40 位 hex；已经是 hex 就小写返回。"""
    if len(raw) == 40:
        return raw.lower()
    if len(raw) == 32:
        from .feed import _btih

        try:
            return _btih(f"magnet:?xt=urn:btih:{raw}")
        except Exception:  # noqa: BLE001
            return None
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
        items.append(
            {
                "infohash": infohash,
                "title": title,
                "view_url": hit.get("details") or hit.get("magnetUrl") or "",
                "torrent_url": None,
                "magnet": hit.get("magnetUrl") or _magnet(infohash, title),
                "category_id": str(cats[0]) if cats else None,
                "category_name": hit.get("category"),
                "size_bytes": _int(hit.get("bytes")),
                "seeders": _int(hit.get("seeders")),
                "leechers": _int(hit.get("peers")),
                "completed": _int(hit.get("grabs")),
                "published_at": _iso_to_ts(hit.get("date")),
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
        items.append(
            {
                "infohash": infohash,
                "title": title,
                "view_url": f"https://thepiratebay.org/description.php?id={row.get('id')}",
                "torrent_url": None,
                "magnet": _magnet(infohash, title),
                "category_id": f"tpb-{row.get('category')}",
                "category_name": _TPB_CATS.get(str(row.get("category")), "Porn"),
                "size_bytes": _int(row.get("size")),
                "seeders": _int(row.get("seeders")),
                "leechers": _int(row.get("leechers")),
                "completed": 0,
                "published_at": _int(row.get("added")) or int(time.time()),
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


def parse_generic_rss(xml_text: str) -> list[dict[str, Any]]:
    """任意 RSS：只要条目里能挖出 infohash（磁力 / `<torrent:infoHash>`）就收。"""
    import xml.etree.ElementTree as ET

    try:
        root = ET.fromstring(xml_text)
    except ET.ParseError:
        return []
    items: list[dict[str, Any]] = []
    for node in root.iter("item"):
        title = html.unescape((node.findtext("title") or "").strip())
        if not title:
            continue
        blob = " ".join(
            filter(
                None,
                [
                    node.findtext("description") or "",
                    node.findtext("link") or "",
                    node.findtext("guid") or "",
                ],
            )
        )
        enclosure = node.find("enclosure")
        if enclosure is not None and enclosure.get("url"):
            blob += " " + enclosure.get("url", "")
        infohash = None
        for match in _BTIH_RE.finditer(blob):
            infohash = _hex_from_btih(match.group(1))
            if infohash:
                break
        if not infohash:
            continue
        magnet_match = _MAGNET_RE.search(blob)
        size = _SIZE_RE.search(blob)
        seeds = _SEED_RE.search(blob)
        leech = _LEECH_RE.search(blob)
        link = (node.findtext("link") or "").strip()
        items.append(
            {
                "infohash": infohash,
                "title": title,
                "view_url": link or "",
                "torrent_url": link if link.endswith(".torrent") else None,
                "magnet": html.unescape(magnet_match.group(0)) if magnet_match else _magnet(infohash, title),
                "category_id": None,
                "category_name": (node.findtext("category") or "").strip() or None,
                "size_bytes": _int(size.group(1)) if size else 0,
                "seeders": _int(seeds.group(1)) if seeds else 0,
                "leechers": _int(leech.group(1)) if leech else 0,
                "completed": 0,
                "published_at": _rfc822_to_ts(node.findtext("pubDate")),
                "trusted": False,
                "remake": False,
            }
        )
    return items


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
                       min_year: int = 0) -> list[dict[str, Any]]:
    """JavDB 列表页 + 详情页。

    列表页（`/censored?page=N`）每条就有：番号（`div.video-title strong`）、
    官方封面（`div.cover img`，jdbstatic CDN）、发布日期（`div.meta`）、
    以及「含磁鏈 / 今日新種 / 今日首種」标签。详情页的磁力表里才有
    infohash 和体积（`data-size` 单位 MB）。

    所以每条新片要两次请求：一次列表（共享）、一次详情。为了不把请求量打满，
    已经入过库的番号直接跳过详情页（`has_code` 回调）。
    """
    from selectolax.lexbor import LexborHTMLParser as HTMLParser

    params = source.get("params") or {}
    scope = str(params.get("scope") or "censored")
    if scope not in ("censored", "uncensored", "western", "fc2", "ranking"):
        scope = "censored"
    # 允许直接给任意列表路径：/makers/<id>、/series/<id>、/actors/<id>、/tags?c10=1 …
    path = str(params.get("path") or "").strip()
    if path and not path.startswith("/"):
        path = "/" + path
    if not path:
        path = f"/{scope}"
    pages = max(1, min(20, int(params.get("pages") or 1)))
    # 单轮最多进多少个详情页：翻 20 页可能有两三百个番号，全抓会像 CC 攻击
    max_details = max(1, min(200, int(params.get("max_details") or _JD_MAX_DETAILS)))
    # 默认不再要求列表页的「含磁鏈」标签：实测没有该标签的条目详情页照样有磁力
    magnet_only = bool(params.get("magnet_only", False))
    fresh_only = bool(params.get("fresh_only", False))
    # 无码 / FC2 分类要登录才看得到。Cookie 的优先级：设置页账号登录拿到的全局
    # Cookie（会自动续期）> 源上手填的 params.cookie（手动兜底）。
    # 反过来写会有个隐蔽的坑：全局 Cookie 续期后，源里那份旧 Cookie 仍然优先，
    # 站点判定会话失效 → 列表页回登录页 → 解析出 0 条，日志里却只是一句「0 items」。
    cookie = str(cookie or params.get("cookie") or "").strip()
    headers = dict(_JD_HEADERS)
    if cookie:
        headers["Cookie"] = cookie

    # 这一轮抓取的「站点快照时间」：位次和 item 都用同一个时间戳，
    # 否则新插入的行会因为 upsert 晚几十秒而排到整批前面去。
    rank_at = int(time.time())

    async def collect(use_headers: dict[str, str]) -> tuple[list[dict[str, str]], int, list[tuple[str, int, int | None]]]:
        found: list[dict[str, str]] = []
        ranks: list[tuple[str, int, int | None]] = []
        boxes = 0
        seen = 0
        for page in range(1, pages + 1):
            if len(found) >= limit:
                break
            sep = "&" if "?" in path else "?"
            url = f"{_JD_BASE}{path}{sep}page={page}"
            list_proxy, list_slot = _pick(url)
            raw, _ctype, _final = await net.get(
                url, delay=_JD_LIST_DELAY, headers=use_headers, timeout=config.HTTP_TIMEOUT,
                proxy=list_proxy, slot=list_slot,
            )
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
                # rank 是站点列表的位次（0 = 第一页第一条）。JavDB 的「最新」是最近更新，
                # 老条目会被重新顶上来；不记位次的话首页永远按「第一次见到的时间」排。
                # 每个 box 的位次都要回写：新条目走详情页、老条目只更新位次，
                # 如果只给老条目记位次，新条目就只剩「入库时间」，两种时间混在一起排，
                # 首页顺序就会变成「上次刷新见过的排在前面」——这正是站点最新对不齐的原因。
                # 列表页的日期就是发售日：老片（2022/2015…）被重新补种后也会顶到第一页，
                # 想只要新片就在这里丢掉，连详情页都不用请求。
                meta = node.css_first("div.meta")
                date_text = meta.text(strip=True) if meta else ""
                # 位次和发售日一起回写：同一个番号可能先在 nyaa 入库，那行的
                # published_at 是上传时刻，站点视图得靠 release_at 才对得上站点
                ranks.append((code, rank, _date_ts_or_none(date_text)))
                if min_year:
                    year = _year_of(date_text)
                    if year and year < min_year:
                        continue
                tags = {t.text(strip=True) for t in node.css("div.tags span.tag")}
                # 站点按 UA 返回中文或英文界面：中文「含磁鏈」/英文「DL」都表示已有种子
                if magnet_only and not ({"含磁鏈", "含磁链", "DL"} & tags):
                    continue
                if fresh_only and not ({"今日新種", "今日首種", "Today", "New"} & tags):
                    continue
                if has_code is not None and has_code(code):
                    # 已知番号不进详情页，位次上面已经记过
                    continue
                # 已下载过的番号连详情页都不进：这一步省的是最贵的一跳
                if skip_codes:
                    from .numbering import normalize_query, parse_code

                    parsed = parse_code(code)
                    key = parsed[1] if parsed else normalize_query(code)
                    if key and key in skip_codes:
                        continue
                img = node.css_first("div.cover img")
                cover = (img.attributes.get("src") or "") if img else ""
                title_node = node.css_first("div.video-title")
                title = html.unescape(title_node.text(strip=True)) if title_node else code
                found.append(
                    {
                        "view_url": _JD_BASE + href,
                        "code": code,
                        "title": title,
                        "cover": cover,
                        "date_text": date_text,
                        "site_rank": rank,
                        "site_rank_at": rank_at,
                    }
                )
        return found, boxes, ranks

    candidates, boxes, ranks = await collect(headers)
    if boxes == 0 and cookie:
        # Cookie 失效时站点会回登录页（0 个 .box），换匿名再试一次
        candidates, boxes, ranks = await collect(dict(_JD_HEADERS))
    if boxes == 0:
        raise RuntimeError(
            "JavDB 列表页一条都没解析到：登录态可能已失效，或列表路径/分类不可用（检查设置页的账号与列表路径）"
        )

    if rank_cb is not None and ranks:
        # 位次一次性批量回写：被 has_code / skip_codes 跳过的条目也算在内
        try:
            rank_cb(ranks, rank_at)
        except Exception as exc:  # noqa: BLE001
            logger.warning("javdb rank write failed: %s", exc)

    async def _detail(cand: dict[str, str]) -> dict[str, Any] | None:
        d_proxy, d_slot = _pick(cand["view_url"])
        try:
            detail_raw, _c, _f = await net.get(
                cand["view_url"],
                delay=_JD_DETAIL_DELAY,
                headers=headers,
                timeout=config.HTTP_TIMEOUT,
                proxy=d_proxy, slot=d_slot,
            )
        except Exception:
            return None
        detail = HTMLParser(detail_raw.decode("utf-8", errors="replace"))
        if not detail.css("div.magnet-name a[href^=magnet]") and headers.get("Cookie"):
            # Cookie 失效时站点会回登录页（磁力块为空）→ 用匿名请求再试一次
            try:
                detail_raw, _c, _f = await net.get(
                    cand["view_url"], delay=_JD_DETAIL_DELAY,
                    headers=_JD_HEADERS, timeout=config.HTTP_TIMEOUT,
                )
                detail = HTMLParser(detail_raw.decode("utf-8", errors="replace"))
            except Exception:  # noqa: BLE001
                pass
        # 一个番号常挂 3~20 条磁力（HD / 4K / 中字…），取体积最大的那条
        best: tuple[int, str, Any] | None = None
        for anchor in detail.css("div.magnet-name a[href^=magnet]"):
            href = html.unescape(anchor.attributes.get("href") or "")
            row = anchor.parent
            size_mb = 0
            node = anchor.parent
            while row is not None:
                raw_size = row.attributes.get("data-size")
                if raw_size:
                    try:
                        size_mb = int(float(raw_size))
                    except ValueError:
                        size_mb = 0
                    node = row
                    break
                row = row.parent
            if best is None or size_mb > best[0]:
                best = (size_mb, href, node)
        if best is None:
            return None
        size_bytes = best[0] * 1024 * 1024
        magnet = best[1]
        magnet_tags = [
            t.text(strip=True)
            for t in best[2].css("span.tag")
            if t.text(strip=True)
        ]
        match = re.search(r"urn:btih:([0-9a-zA-Z]{32,40})", magnet, re.I)
        if not match:
            return None
        infohash = _hex_from_btih(match.group(1))
        if not infohash:
            return None

        code = cand["code"]
        detail_title = detail.css_first("h2.title")
        full_title = html.unescape(detail_title.text(strip=True)) if detail_title else cand["title"]
        if code and not full_title.startswith(code):
            full_title = f"{code} {full_title}"
        elif code and len(full_title) > len(code) and not full_title[len(code)].isspace():
            # 详情页标题常写成 "AED-265近親相姦…"，补个空格更好读
            full_title = f"{code} {full_title[len(code):]}"

        # 详情页「類別」一行：<a href="/tags?c4=17">巨乳</a>, <a href="/tags?c7=28">單體作品</a>…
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
        tags = list(dict.fromkeys(magnet_tags + genres))
        samples = _parse_samples(detail)
        rating, rating_votes = _parse_rating(detail)
        if rating:
            # 详情页已经在手上，评分是一分钱不用多花的副产品：顺手存进台账，
            # 同一番号的其它种子（4K / 中字 / 720p）立刻共享这一个分。
            try:
                from .numbering import normalize_query, parse_code

                parsed = parse_code(code) if code else None
                key = parsed[1] if parsed else normalize_query(code)
                if key:
                    repo.set_rating(key, rating, rating_votes, url=cand["view_url"])
            except Exception as exc:  # noqa: BLE001
                logger.warning("save rating failed for %s: %s", code, exc)

        return {
            "infohash": infohash,
            "title": full_title,
            "view_url": cand["view_url"],
            "torrent_url": None,
            "magnet": magnet,
            "category_id": scope,
            "category_name": JD_SCOPE_LABEL.get(scope, "JavDB"),
            "tags": tags,
            "maker": maker or None,
            "samples": samples,
            "size_bytes": size_bytes,
            "seeders": 0,
            "leechers": 0,
            "completed": 0,
            "published_at": _date_to_ts(cand["date_text"]),
            # 站点上写的发售日（只有日期）；nyaa 那边同一条是上传时刻，两个都留着
            "site_release_at": _date_ts_or_none(cand["date_text"]),
            "trusted": True,
            "remake": False,
            # 封面直接塞进描述里，复用现有封面管线（两跳 + 转 WebP）
            "desc_text": f'<p><img src="{cand["cover"]}" alt="{code}"></p>' if cand["cover"] else None,
            "site_rank": cand.get("site_rank"),
            "site_rank_at": cand.get("site_rank_at"),
        }

    if not candidates:
        return []
    # 串行抓详情：并发 1 + 每跳 2.5 秒。慢一点无所谓，被封号才是真的没法更新。
    out: list[dict[str, Any]] = []
    for cand in candidates[:max_details]:
        item = await _detail(cand)
        if item:
            out.append(item)
        if len(out) >= limit:
            break
    return out


def _year_of(text: str) -> int:
    """从 `2026-10-06` / `10/07/2026` 这类列表日期里取年份，取不到返回 0。"""
    match = re.match(r"\s*(\d{4})[-/]", text or "") or re.search(r"[-/](\d{4})\s*$", text or "")
    return int(match.group(1)) if match else 0


def _date_ts_or_none(text: str) -> int | None:
    """`2026-10-06` → unix 秒（当地 0 点）；解析不出返回 None，别拿「现在」冒充发售日。"""
    part = (text or "").strip()[:10]
    if not part:
        return None
    for fmt in ("%Y-%m-%d", "%m/%d/%Y", "%Y/%m/%d"):
        try:
            return int(time.mktime(time.strptime(part, fmt)))
        except ValueError:
            continue
    return None


def _date_to_ts(text: str) -> int:
    """`2026-10-06` → UTC 秒（按 JST/上海所在的东八区当天 0 点算，足够排序用）。"""
    return _date_ts_or_none(text) or int(time.time())


async def _fetch_rss(source: dict[str, Any], limit: int) -> list[dict[str, Any]]:
    raw, _ctype, _final = await net.get(source["url"], delay=1.5, timeout=config.HTTP_TIMEOUT)
    return parse_generic_rss(raw.decode("utf-8", errors="replace"))[:limit]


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
) -> list[dict[str, Any]]:
    if kind == "knaben":
        return await _fetch_knaben(source, limit)
    if kind == "apibay":
        return await _fetch_apibay(source, limit)
    if kind == "javdb":
        from . import repo

        return await _fetch_javdb(
            source, limit, has_code=has_code or repo.has_code, cookie=cookie,
            skip_codes=skip_codes, rank_cb=rank_cb, min_year=min_year,
        )
    if kind == "rss":
        return await _fetch_rss(source, limit)
    raise ValueError(f"unsupported source kind: {kind}")


def preset_by_key(key: str) -> dict[str, Any] | None:
    for item in PRESETS:
        if item["key"] == key:
            return item
    return None
