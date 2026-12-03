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
