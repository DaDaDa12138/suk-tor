from __future__ import annotations

import asyncio
import base64
import email.utils
import logging
import re
import time
from datetime import datetime, timezone
import xml.etree.ElementTree as ET
from typing import Any
from urllib.parse import parse_qs, quote, urlencode, urlsplit, urlunsplit

from selectolax.lexbor import LexborHTMLParser as HTMLParser

from . import collect_reasons as cr, config, db, mem, net, repo, selector, settings_store, sources

logger = logging.getLogger(__name__)

NS = {"nyaa": "https://sukebei.nyaa.si/xmlns/nyaa"}
TRACKERS = [
    "http://sukebei.tracker.wf:8888/announce",
    "udp://open.stealth.si:80/announce",
    "udp://tracker.opentrackr.org:1337/announce",
    "udp://exodus.desync.com:6969/announce",
    "udp://tracker.torrent.eu.org:451/announce",
    "udp://tracker.openbittorrent.com:6969/announce",
    "udp://tracker.tiny-vps.com:6969/announce",
    "udp://tracker.dler.org:6969/announce",
    "udp://tracker.qu.ax:6969/announce",
    "udp://open.demonii.com:1337/announce",
]
_SIZE_RE = re.compile(r"([\d.]+)\s*([KMGT]?i?B)", re.I)
_UNITS = {
    "B": 1,
    "KB": 1000, "KIB": 1024,
    "MB": 1000**2, "MIB": 1024**2,
    "GB": 1000**3, "GIB": 1024**3,
    "TB": 1000**4, "TIB": 1024**4,
}

_refresh_lock = asyncio.Lock()

# 采集源状态面板使用的运行时快照。全部是单进程内状态：SUK_WORKERS 目前只有
# 一个轮询 task，手动重试与轮询共用 _refresh_lock，因此不会并发抓取。
RUNNING_SOURCE_ID: int | None = None
RUNNING_SOURCE_NAME: str | None = None
RUNNING_SINCE: float = 0.0
NEXT_RUN: float = 0.0
BACKOFF_UNTIL: float = 0.0
_RETRY_INFLIGHT: int | None = None
_RETRY_TASK: asyncio.Task | None = None
_LAST_MANUAL_RETRY: dict[int, float] = {}
MANUAL_RETRY_COOLDOWN_SEC = 5
RATE_LIMIT_RETRY_COOLDOWN_SEC = 60


def parse_size(text: str | None) -> int:
    if not text:
        return 0
    match = _SIZE_RE.search(text.replace(",", ""))
    if not match:
        return 0
    value = float(match.group(1))
    unit = match.group(2).upper()
    return int(value * _UNITS.get(unit, 1))


def extra_trackers() -> list[str]:
    """设置页里手动追加的 tracker（每行一个），用来补私有/小众 tracker。"""
    try:
        from . import settings_store

        raw = str(settings_store.get("qbit.trackers") or "")
    except Exception:
        return []
    out: list[str] = []
    for line in raw.splitlines():
        line = line.strip()
        if line and (line.startswith("udp://") or line.startswith("http://") or line.startswith("https://")):
            out.append(line)
    return out[:40]


def build_magnet(infohash: str, title: str, trackers: list[str] | None = None) -> str:
    trs = list(trackers or TRACKERS)
    for extra in extra_trackers():
        if extra not in trs:
            trs.append(extra)
    parts = [f"magnet:?xt=urn:btih:{infohash}", f"dn={quote(title, safe='')}"]
    parts += [f"tr={quote(t, safe='')}" for t in trs]
    return "&".join(parts)


def _parse_pub_time(pub: str) -> tuple[int | None, str, str]:
    """Parse an RSS/Atom timestamp without ever substituting now(). Returns
    (utc_seconds_or_None, precision, source). Date-only stays day precision."""
    text = (pub or "").strip()
    if not text:
        return None, "unknown", ""
    # Date-only strings must not be promoted to a precise midnight timestamp.
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}", text):
        try:
            d = datetime.strptime(text, "%Y-%m-%d").replace(tzinfo=timezone.utc)
            return int(d.timestamp()), "day", "rss_date"
        except ValueError:
            return None, "unknown", ""
    try:
        dt = email.utils.parsedate_to_datetime(text)
        if dt.tzinfo is None:
            # RFC 2822 "-0000" means unknown offset; the configured Nyaa/Sukebei
            # feed is documented as UTC, so interpret naive values as UTC.
            dt = dt.replace(tzinfo=timezone.utc)
        # RFC 2822 always carries a clock time (date-only was handled above).
        # An explicit UTC midnight is a real second-precision instant, never a
        # date-only value; do not downgrade it based on hour/minute/second == 0.
        return int(dt.timestamp()), "second", "rss_pubdate"
    except (TypeError, ValueError, OverflowError):
        return None, "unknown", ""


def parse_rss(xml_text: str) -> list[dict[str, Any]]:
    root = ET.fromstring(xml_text)
    items: list[dict[str, Any]] = []
    for node in root.iter("item"):
        title = (node.findtext("title") or "").strip()
        link = (node.findtext("link") or "").strip()
        guid = (node.findtext("guid") or "").strip()
        pub = node.findtext("pubDate") or ""
        infohash = (node.findtext("nyaa:infoHash", namespaces=NS) or "").strip().lower()
        if not infohash or not title:
            continue
        published_ts, time_prec, time_src = _parse_pub_time(pub)
        published = published_ts or 0
        size = parse_size(node.findtext("nyaa:size", namespaces=NS))
        seeders = int(node.findtext("nyaa:seeders", namespaces=NS) or 0)
        leechers = int(node.findtext("nyaa:leechers", namespaces=NS) or 0)
        completed = int(node.findtext("nyaa:downloads", namespaces=NS) or 0)
        trusted = (node.findtext("nyaa:trusted", namespaces=NS) or "").lower() == "yes"
        remake = (node.findtext("nyaa:remake", namespaces=NS) or "").lower() == "yes"
        items.append(
            {
                "infohash": infohash,
                "title": title,
                "view_url": guid or f"{config.SITE}/view/{infohash}",
                "torrent_url": link or None,
                "magnet": build_magnet(infohash, title),
                "category_id": node.findtext("nyaa:categoryId", namespaces=NS),
                "category_name": node.findtext("nyaa:category", namespaces=NS),
                "size_bytes": size,
                "seeders": seeders,
                "leechers": leechers,
                "completed": completed,
                "published_at": published,
                "torrent_posted_at": published_ts,
                "source_published_at": published_ts,
                "time_kind": "source_published" if published_ts else "unknown",
                "time_precision": time_prec,
                "time_source": time_src,
                "trusted": trusted,
                "remake": remake,
            }
        )
    return items


_BTIH_RE = re.compile(r"urn:btih:([0-9a-zA-Z]{32,40})", re.I)


def _btih(magnet: str | None) -> str:
    """从磁力链接取 infohash；base32 形式的 32 位要转成 40 位 hex，否则去重会错。"""
    if not magnet:
        return ""
    match = _BTIH_RE.search(magnet)
    if not match:
        return ""
    raw = match.group(1)
    if len(raw) == 32:
        try:
            return base64.b32decode(raw.upper()).hex()
        except Exception:  # noqa: BLE001
            return ""
    return raw.lower()


def parse_listing(html: str) -> list[dict[str, Any]]:
    """解析列表页（?f=2&c=2_2&p=N），字段对齐 RSS，供回溯历史用。

    RSS 只给最新 75 条，翻页才是补历史的唯一入口。列顺序固定为
    分类 / 标题(colspan=2) / 链接 / 大小 / 日期 / 做种 / 下载 / 完成。
    """
    tree = HTMLParser(html)
    items: list[dict[str, Any]] = []
    for tr in tree.css("table.torrent-list tbody tr"):
        cells = tr.css("td")
        if len(cells) < 8:
            continue
        link = cells[1].css_first('a[href^="/view/"]')
        if link is None:
            continue
        title = (link.attributes.get("title") or link.text(strip=True) or "").strip()
        infohash = _btih(tr.css_first('a[href^="magnet:"]').attributes.get("href")
                         if tr.css_first('a[href^="magnet:"]') else None)
        if not title or not infohash:
            continue
        icon = cells[0].css_first("img")
        category_id = ""
        if icon is not None:
            src = (icon.attributes.get("src") or "").rsplit("/", 1)[-1]
            category_id = src[:-4] if src.endswith(".png") else ""
        try:
            published = int(cells[4].attributes.get("data-timestamp") or 0)
        except (TypeError, ValueError):
            published = 0
        published_ts = published or None
        try:
            seeders = int(cells[5].text(strip=True) or 0)
            leechers = int(cells[6].text(strip=True) or 0)
            completed = int(cells[7].text(strip=True) or 0)
        except ValueError:
            seeders = leechers = completed = 0
        items.append(
            {
                "infohash": infohash,
                "title": title,
                "view_url": f"{config.SITE}{link.attributes.get('href') or ''}",
                "torrent_url": None,
                "magnet": build_magnet(infohash, title),
                "category_id": category_id,
                "category_name": icon.attributes.get("alt") if icon is not None else None,
                "size_bytes": parse_size(cells[3].text(strip=True)),
                "seeders": seeders,
                "leechers": leechers,
                "completed": completed,
                "published_at": published,
                "torrent_posted_at": published_ts,
                "source_published_at": published_ts,
                "time_kind": "source_published" if published_ts else "unknown",
                "time_precision": "second" if published_ts else "unknown",
                "time_source": "nyaa_listing" if published_ts else "",
                "trusted": "success" in (tr.attributes.get("class") or ""),
                "remake": False,
            }
        )
    return items


def listing_url(rss_url: str, page: int) -> str | None:
    """把 RSS 地址换成列表页地址（保留 c / f 过滤条件）。没有 c 参数就无法回溯。"""
    try:
        parts = urlsplit(rss_url)
    except ValueError:
        return None
    query = {k: v[0] for k, v in parse_qs(parts.query).items()}
    if not query.get("c"):
        return None
    query.pop("page", None)
    query["p"] = str(page)
    return urlunsplit((parts.scheme or "https", parts.netloc or urlsplit(config.SITE).netloc,
                       parts.path or "/", urlencode(query), ""))


def _target_items() -> int:
    try:
        return max(0, int(settings_store.get("feed.max_items") or 0))
    except Exception:  # noqa: BLE001
        return 0


MAX_BACKFILL_PAGES = 12


async def backfill(source: dict[str, Any], target: int | None = None) -> dict[str, Any]:
    """按目标条数往回翻列表页补历史。只在库存不足时动作，且每次最多翻 12 页。"""
    target = _target_items() if target is None else target
    if target <= 0:
        return {"ok": True, "skipped": "disabled", "pages": 0, "new": 0}
    url = source.get("url") or ""
    if listing_url(url, 1) is None:
        return {"ok": True, "skipped": "no category", "pages": 0, "new": 0}
    gate = cr.get_gate("nyaa")
    if gate:
        msg = f"同站访问限制冷却中（{gate['label']}），约 {gate['remaining']} 秒后再试"
        return {"ok": False, "skipped": "site_gate", "pages": 0, "new": 0,
                "error": msg, "gate_reason": gate["reason"], "retry_after": gate["remaining"]}

    def total() -> int:
        return repo.source_item_count(int(source.get("id") or 0))

    current = total()
    if current >= target:
        return {"ok": True, "skipped": "enough", "pages": 0, "new": 0, "total": current}

    pages = 0
    added = 0
    new_hashes: list[str] = []
    stopped_by_gate: dict[str, Any] | None = None
    while current < target and pages < MAX_BACKFILL_PAGES:
        gate = cr.get_gate("nyaa")
        if gate:
            stopped_by_gate = {"gate_reason": gate["reason"], "retry_after": gate["remaining"],
                               "error": f"同站访问限制冷却中（{gate['label']}），约 {gate['remaining']} 秒后再试"}
            break
        pages += 1
        page_url = listing_url(url, pages)
        try:
            body, _ctype, _final = await asyncio.wait_for(
                net.get(page_url, delay=3.0), timeout=config.HTTP_TIMEOUT * 2 + 10
            )
        except Exception as exc:  # noqa: BLE001 - 单页失败不废掉整次回溯
            reason, retry_after = cr.classify_exception(exc)
            if reason in cr.BLOCKING_REASONS:
                cr.set_gate("nyaa", reason, retry_after=retry_after, stage="list")
                stopped_by_gate = {"gate_reason": reason, "retry_after": retry_after,
                                   "error": f"同站访问限制已触发（{cr.REASON_LABELS.get(reason, reason)}），停止回溯"}
            logger.warning("backfill %s page %d failed: %s", source.get("name"), pages,
                           str(exc) or type(exc).__name__)
            break
        items = parse_listing(body.decode("utf-8", errors="replace"))
        if not items:
            break
        fresh = repo.upsert_items(items, source_id=source.get("id"))
        added += len(fresh)
        new_hashes.extend(fresh)
        current = total()
        if len(items) < 20:  # 末页
            break
    if new_hashes:
        from . import covers, translate_worker

        covers.enqueue_many(new_hashes)
        try:
            translate_worker.enqueue_source_hashes(source.get("id"), new_hashes)
        except Exception as exc:  # noqa: BLE001
            logger.warning("translate enqueue failed: %s", exc)
    logger.info("backfill %s: %d pages, %d new, total %d/%d",
                source.get("name"), pages, added, current, target)
    if stopped_by_gate is not None:
        return {"ok": False, "skipped": "site_gate", "pages": pages, "new": added,
                "total": current, **stopped_by_gate}
    return {"ok": True, "pages": pages, "new": added, "total": current}


def item_code_key(item: dict[str, Any]) -> str | None:
    """种子的归一化番号；标题解析不出来时退回列表页给的 code（JavDB）。"""
    from .numbering import normalize_query, parse_code

    parsed = parse_code(item.get("title") or "")
    if parsed:
        return parsed[1]
    return normalize_query(str(item.get("code") or ""))


async def _fetch_nyaa_pages(
    url: str, stats_out: dict[str, Any] | None = None
) -> list[dict[str, Any]]:
    """按 feed.nyaa_pages 抓 1–3 页 RSS，按 infohash 去重。

    sukebei 一页最多 75 条；只抓第一页的话，两次轮询之间新种一多就漏，
    而漏掉的条目不会因为「后来变热」自动补回来（抓取是按发布时间倒序的）。
    跨页重叠只计入既有采集统计，不增加请求，也不改变按 hash 去重、
    短页停止与回溯预算：feed_items_dropped 保持既有泛丢弃口径（同页与
    跨页重复都算），feed_cross_page_overlap 单独记录其中跨页重叠的条目数。
    """
    try:
        pages = int(settings_store.get("feed.nyaa_pages", 2) or 2)
    except (TypeError, ValueError):
        pages = 2
    pages = max(1, min(3, pages))
    items: list[dict[str, Any]] = []
    seen: set[str] = set()
    entries_seen = 0
    cross_page_overlap = 0
    for page in range(1, pages + 1):
        page_url = url if page == 1 else f"{url}{'&' if '?' in url else '?'}p={page}"
        # 硬超时：httpx 的 timeout 管不到 getaddrinfo（本机是 fake-IP 代理，DNS 偶尔会卡住），
        # 没有这层保护的话一次卡住的解析会把整个轮询循环永久挂死。
        body, _ctype, _final = await asyncio.wait_for(
            net.get(page_url, delay=1.0), timeout=config.HTTP_TIMEOUT * 2 + 10
        )
        batch = parse_rss(body.decode("utf-8", errors="replace"))
        entries_seen += len(batch)
        previous_pages = set(seen)
        for item in batch:
            key = str(item.get("infohash") or "").lower()
            if key and key in seen:
                # 只统计落在前序页已见集合里的被丢弃条目；同页内重复仍丢弃，
                # 它计入 feed_items_dropped（泛丢弃量），但不算跨页重叠。
                if key in previous_pages:
                    cross_page_overlap += 1
                continue
            if key:
                seen.add(key)
            items.append(item)
        if len(batch) < 75:
            break
    items_dropped = max(0, entries_seen - len(items))
    if stats_out is not None:
        stats_out["feed_entries_seen"] = int(stats_out.get("feed_entries_seen") or 0) + entries_seen
        stats_out["feed_items_kept"] = int(stats_out.get("feed_items_kept") or 0) + len(items)
        stats_out["feed_items_dropped"] = int(stats_out.get("feed_items_dropped") or 0) + items_dropped
        stats_out["feed_cross_page_overlap"] = (
            int(stats_out.get("feed_cross_page_overlap") or 0) + cross_page_overlap
        )
    return items


def _drop_oversize(items: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], int]:
    """JavDB 入库前丢掉超过硬上限的版本，返回 (保留项, 丢弃数)。"""
    kept: list[dict[str, Any]] = []
    dropped = 0
    for item in items:
        size = int(item.get("size_bytes") or 0)
        if size > selector.HARD_MAX_BYTES:
            dropped += 1
            continue
        kept.append(item)
    return kept, dropped


def _failure_stage(kind: str, stats: dict[str, Any], exc: BaseException) -> str:
    """Attribute a non-CollectorStop failure to its persisted phase.

    JavDB detail work starts once a detail plan exists (or an attempt/request was
    recorded); a multi-page list timeout can have lists_scanned > 0 with no
    detail plan, so lists_scanned alone cannot identify the detail phase.
    """
    if isinstance(exc, cr.CollectorStop):
        return exc.stage
    if stats.get("items_returned"):
        return "persist"
    if kind == "javdb" and (
        int(stats.get("details_planned") or 0) > 0
        or int(stats.get("details_attempted") or 0) > 0
        or int(stats.get("detail_requests") or 0) > 0
    ):
        return "detail"
    return "list"


async def refresh_source(source: dict[str, Any]) -> dict[str, Any]:
    global RUNNING_SOURCE_ID, RUNNING_SOURCE_NAME, RUNNING_SINCE
    url = source.get("url") or config.DEFAULT_RSS
    name = source.get("name") or url
    kind = source.get("kind") or "nyaa"
    RUNNING_SOURCE_ID = source.get("id")
    RUNNING_SOURCE_NAME = name
    RUNNING_SINCE = time.time()
    stats: dict = {}
    gate = cr.get_gate(kind)
    if gate:
        stats["stop_reason"] = gate["reason"]
        stats["stop_stage"] = gate["stage"]
        stats["gate_blocked"] = 1
        cr.add_reason(stats, gate["reason"], 1)
        msg = f"同站访问限制冷却中（{gate['label']}），约 {gate['remaining']} 秒后再试"
        repo.save_feed_state(url, error=msg, count=0)
        sources.mark_run(
            source.get("id"), count=0, error=msg, stats=stats,
            round_ok=False, round_outcome="blocked",
        )
        RUNNING_SOURCE_ID = None
        RUNNING_SOURCE_NAME = None
        RUNNING_SINCE = 0.0
        return {"source": name, "ok": False, "error": msg, "items": 0, "new": 0,
                "hashes": [], "stats": stats, "code": "site_gate"}
    # feed.skip_downloaded is deprecated: history visibility is now a browse
    # filter on the feed, never an ingest skip. New versions of same code must
    # still be stored; old values are ignored and left untouched.
    blocked: set[str] = set()
    pending_success: list[dict[str, Any]] = []
    try:
        if kind == "nyaa":
            items = await _fetch_nyaa_pages(url, stats_out=stats)
        else:
            from . import sites

            # 番号站要逐条进详情页拿磁力，200 条的量级需要几分钟，单独给一笔预算
            budget = 900 if kind in ("javdb", "javbus") else config.HTTP_TIMEOUT * 2 + 20
            from . import javdb_auth

            scope = str((source.get("params") or {}).get("scope") or "censored")
            # 老片过滤：源上可单独设 min_year，没设就用全局设置（0 = 不过滤）
            min_year = int((source.get("params") or {}).get("min_year")
                           or settings_store.get("feed.javdb_min_year") or 0)
            cat_id, cat_name = (scope, sites.JD_SCOPE_LABEL.get(scope, "JavDB")) if kind == "javdb" else ("", "")
            # 判重走内存 set：列表页每条都要问一次「这个番号本源码过没」，
            # 用 DB 单查的话一轮下来是几千次往返。
            known = repo.codes_in_source(source.get("id")) if kind == "javdb" else set()
            if known:
                from .numbering import normalize_query, parse_code

                def _known(code: str) -> bool:
                    parsed = parse_code(code)
                    key = parsed[1] if parsed else normalize_query(code)
                    return bool(key) and key in known
            else:
                def _known(code: str) -> bool:
                    return False
            items = await asyncio.wait_for(
                sites.fetch(
                    kind, source, limit=200,
                    cookie=javdb_auth.stored_cookie() if kind == "javdb" else "",
                    skip_codes=blocked, min_year=min_year,
                    has_code=_known, stats_out=stats,
                    rank_cb=(
                        lambda pairs, at=None, sid=source.get("id"): repo.touch_site_ranks(
                            pairs, at, sid, cat_id, cat_name
                        )
                    ) if kind == "javdb" else None,
                ),
                timeout=budget,
            )
        if stats.get("feed_metadata_only"):
            # XML parsed, but entries had no verifiable identity: record the
            # diagnostic outcome without ingesting anything or marking success.
            msg = "订阅可解析但条目缺少可验证身份字段（仅文章元数据，未入库）"
            stats["partial_error"] = 1
            repo.save_feed_state(url, error=msg, count=0)
            sources.mark_run(
                source.get("id"), count=0, error=msg, stats=stats,
                round_ok=False, round_outcome="ok_metadata",
            )
            return {"source": name, "ok": False, "error": msg, "items": 0, "new": 0,
                    "hashes": [], "stats": stats, "outcome": "ok_metadata"}
        skipped = 0
        # Downloaded-code skip is a DISPLAY/notification filter, never an ingestion
        # filter: newer versions or differently sized releases of a downloaded work
        # must still be stored with their evidence. Old side effects (record_skip)
        # remain historical; this round makes no new skip records.
        if kind == "javdb":
            planned = int(stats.get("details_planned") or 0)
            failed = int(stats.get("details_failed") or 0)
            confirmed = int(stats.get("details_success") or 0) + int(stats.get("details_empty") or 0)
            if planned and failed > 0 and confirmed == 0 and (
                failed >= planned or stats.get("stop_reason") in cr.BLOCKING_REASONS
            ):
                reason = stats.get("stop_reason") or cr.dominant_reason(stats, "unknown_result")
                unattempted = int(stats.get("details_unattempted") or 0)
                tail = f"，未尝试 {unattempted} 个" if unattempted else ""
                raise cr.CollectorStop(
                    reason, stage="detail",
                    retry_after=int(stats.get("_stop_retry_after") or 0),
                    message=(
                        f"JavDB 详情页已尝试 {failed}/{planned} 个且全部失败{tail}，本次未确认任何版本；"
                        f"主要原因：{cr.REASON_LABELS.get(reason, reason)}"
                    ),
                )
            if failed or stats.get("stop_reason"):
                stats["partial_error"] = 1
        jb_zero_failure = False
        jb_zero_error = ""
        if kind == "javbus":
            jb_failed = int(stats.get("javbus_details_failed") or 0)
            jb_mag_failed = int(stats.get("javbus_magnets_failed") or 0)
            jb_ok = int(stats.get("javbus_details_ok") or 0)
            jb_too_many = int(stats.get("javbus_magnets_too_many") or 0)
            jb_too_large = int(stats.get("javbus_response_too_large") or 0)
            # Details whose gid/uc magnet index is absent are a version-stage
            # limitation, not a failed detail: their work metadata is persisted
            # (metadata-only) and they never become a version/send candidate.
            jb_blocked = int(stats.get("javbus_versions_blocked") or 0)
            if (jb_failed or jb_mag_failed) and not items:
                # Zero-output failure is reported honestly, but must not discard
                # works/checkpoint progress (per-work backoff, cursor advancement).
                jb_zero_failure = True
                stats["stop_reason"] = "detail_partial"
                stats["stop_stage"] = "magnet" if jb_mag_failed and not jb_failed else "detail"
                cr.add_reason(stats, "detail_partial", 1)
                extra = []
                if jb_too_many:
                    extra.append(f"磁力行数超限 {jb_too_many} 个")
                if jb_too_large:
                    extra.append(f"响应字节超限 {jb_too_large} 个")
                tail = "（" + "、".join(extra) + "）" if extra else ""
                jb_zero_error = (
                    f"JavBus API 已尝试 {jb_ok + jb_failed} 个作品，"
                    f"详情失败 {jb_failed} 个、磁力失败 {jb_mag_failed} 个{tail}，"
                    f"本次未得到可用磁力"
                )
            if jb_failed or jb_mag_failed:
                stats["partial_error"] = 1
            # jb_blocked is a settled version-stage outcome, not a partial
            # failure: metadata was persisted and the round is ok_metadata.
        oversize = 0
        # Out-of-range/unknown-size versions are stored with exclusion reasons instead of
        # being discarded here; selector enforces 1 GiB <= size < 10 GiB at recommendation
        # and send time, and other valid versions in the same work must survive.
        # Torrents + per-source relations + detail success share ONE transaction: a
        # failure cannot leave detail_state saying success while versions are missing.
        success_entries = stats.pop("_detail_success", []) if kind == "javdb" else []
        pending_success = list(success_entries or [])
        javbus_cursor = stats.pop("_javbus_cursor", None) if kind == "javbus" else None
        javbus_works = stats.pop("_javbus_works", []) if kind == "javbus" else []
        # Staged separately: neither a rolled-back checkpoint nor a failed
        # round may advertise dates. This covers returned versions only.
        javbus_share: dict[str, int] = {}
        try:
          with db.atomic():
            new_hashes = repo.upsert_items(
                items, source_id=source.get("id"), stats_out=stats,
                javbus_share_out=javbus_share if kind == "javbus" else None,
            )
            if javbus_works:
                repo.upsert_javbus_works(source.get("id"), javbus_works, stats_out=stats)
            stats["versions_new"] = len(new_hashes)
            stats.setdefault("versions_updated", 0)
            stats.setdefault("versions_unchanged", 0)
            stats["items_returned"] = len(items)
            stats["ingest_new_hashes"] = len(new_hashes)
            stats.setdefault("ingest_updated", int(stats.get("versions_updated") or 0))
            stats.setdefault("ingest_unchanged", int(stats.get("versions_unchanged") or 0))
            if not stats.get("feed_entries") and kind != "javdb":
                stats["feed_entries"] = len(items)
            if kind == "javdb":
                commit_details: dict[str, int] = {}
                stats["detail_state_committed"] = sites.javdb_commit_success(
                    source.get("id"), success_entries, details=commit_details)
                stats.update(commit_details)
            if javbus_cursor:
                # Cursor and items commit in the same SQLite transaction.  A
                # crash can therefore replay the old page (idempotent upsert)
                # or commit both; it cannot commit items and lose progress.
                from . import sites_javbus
                try:
                    cursor_saved = sites_javbus.commit_cursor(javbus_cursor)
                except Exception:
                    # Only the actual checkpoint save failure increments this
                    # counter; re-raise so the existing persist_failed rollback
                    # and round accounting paths remain unchanged.
                    stats["javbus_cursor_save_failed"] = (
                        int(stats.get("javbus_cursor_save_failed") or 0) + 1
                    )
                    raise
                if not cursor_saved:
                    stats["javbus_cursor_save_failed"] = (
                        int(stats.get("javbus_cursor_save_failed") or 0) + 1
                    )
                    raise cr.CollectorStop(
                        "persist_failed", stage="persist",
                        message="写入 JavBus 检查点失败，本轮结果未提交",
                    )
        except cr.CollectorStop:
            raise
        except Exception as exc:
            raise cr.CollectorStop("persist_failed", stage="persist",
                                   message="写入数据库失败，本轮结果未提交") from exc
        if kind == "javdb":
            # The standard counter is only published after the transaction committed;
            # detail_state_committed stays for compatibility with old source_rounds.
            stats["details_committed"] = int(stats.get("detail_state_committed") or 0)
            try:
                stats.update(sites.javdb_pending_stats(source.get("id")))
            except Exception as exc:  # noqa: BLE001
                logger.debug("javdb pending stats refresh skipped: %s", exc)
        if kind == "javdb" and not stats.get("stopped_early"):
            # Metadata backfill is a separate network pass and is counted in http_requests;
            # never hold a SQLite write transaction open across await.
            # A rate-limit/auth stop must not be followed by more same-site requests.
            try:
                await sites.backfill_meta(12, stats_out=stats)
            except Exception as exc:  # noqa: BLE001
                logger.debug("javdb meta backfill skipped: %s", exc)
        # 封面必须在这里入队：手动「抓一轮」走的就是这个函数，只在 refresh_all 里入队的话，
        # 这些条目会永远停在 pending（attempts=0），既不重试也不报错。
        if new_hashes:
            from . import covers, numbering, translate_worker

            if kind == "nyaa":
                covers.enqueue_many(new_hashes)
            else:
                # 外站没有详情页可抓，但有两类线索能补封面：
                #   1) 番号能对上 DMM 官方封面（Knaben 的 JAV 条目基本都行）
                #   2) 描述里有截图站链接（TPB 的 trafficimage 等）
                # 两条都没有的直接标 none，别让队列白跑。
                by_hash = {item.get("infohash"): item for item in items}
                hinted: list[str] = []
                blank: list[str] = []
                for infohash in new_hashes:
                    item = by_hash.get(infohash) or {}
                    code = (numbering.parse_code(item.get("title") or "") or (None, None))[0]
                    if covers.has_cover_hint(code, item.get("desc_text")):
                        hinted.append(infohash)
                    else:
                        blank.append(infohash)
                if hinted:
                    covers.enqueue_many(hinted)
                if blank:
                    repo.skip_covers(blank)
            try:
                translate_worker.enqueue_source_hashes(source.get("id"), new_hashes)
            except Exception as exc:  # noqa: BLE001
                logger.warning("translate enqueue failed: %s", exc)
        failed = int(stats.get("details_failed") or 0) if kind == "javdb" else 0
        planned = int(stats.get("details_planned") or 0) if kind == "javdb" else 0
        stop_reason = str(stats.get("stop_reason") or "")
        partial_error = None
        if kind == "javdb" and (failed or stop_reason):
            parts = []
            if failed:
                parts.append(f"部分详情页失败（{failed}/{planned}）")
            if stop_reason:
                label = cr.REASON_LABELS.get(stop_reason, stop_reason)
                unattempted = int(stats.get("details_unattempted") or 0)
                tail = f"，未尝试 {unattempted} 个详情" if unattempted else ""
                parts.append(f"同站访问限制已触发：{label}{tail}")
            partial_error = "；".join(parts) + (
                "；本次结果不完整，已保留成功抓取的版本，失败条目将在冷却后重试"
            )
        if kind == "javbus" and jb_zero_failure:
            partial_error = jb_zero_error
        if not partial_error and kind == "javbus" and (
                int(stats.get("javbus_details_failed") or 0) > 0
                or int(stats.get("javbus_magnets_failed") or 0) > 0):
            extra = []
            if int(stats.get("javbus_magnets_too_many") or 0):
                extra.append(f"磁力行数超限 {int(stats.get('javbus_magnets_too_many') or 0)} 条")
            if int(stats.get("javbus_response_too_large") or 0):
                extra.append(f"响应字节超限 {int(stats.get('javbus_response_too_large') or 0)} 条")
            tail = "；" + "、".join(extra) if extra else ""
            partial_error = ("JavBus API 部分请求失败（"
                             f"详情 {int(stats.get('javbus_details_failed') or 0)} 条、"
                             f"磁力 {int(stats.get('javbus_magnets_failed') or 0)} 条{tail}），"
                             "已保留成功解析的版本；失败条目将在后续轮次重试")
        if not partial_error and int(stats.get("feed_partial") or 0):
            partial_error = ("订阅解析不完整（部分条目缺少身份/字段，或列表被截断），"
                             "已保留可验证条目；请检查来源输出与解析证据")
        if javbus_share and not jb_zero_failure:
            stats.update(javbus_share)
        if partial_error:
            if stop_reason in cr.BLOCKING_REASONS:
                cr.set_gate(kind, stop_reason,
                            retry_after=int(stats.get("_stop_retry_after") or 0),
                            stage=str(stats.get("stop_stage") or "detail"))
            stats["partial_error"] = 1
            repo.save_feed_state(url, error=partial_error, count=len(items))
            round_outcome = "failed" if kind == "javbus" and jb_zero_failure else "partial"
            sources.mark_run(
                source.get("id"), count=len(items), error=partial_error, stats=stats,
                round_ok=False, round_outcome=round_outcome,
            )
            logger.warning("feed %s partial failure: %s", name, partial_error)
            return {"source": name, "ok": False, "error": partial_error,
                    "items": len(items), "new": len(new_hashes), "skipped": skipped,
                    "hashes": new_hashes, "stats": stats, "outcome": round_outcome}
        if not stop_reason:
            cr.clear_gate(kind)
        outcome = _round_outcome(kind, stats, len(new_hashes))
        repo.save_feed_state(url, error=None, count=len(items))
        sources.mark_run(
            source.get("id"), count=len(items), new=len(new_hashes), stats=stats,
            round_ok=True, round_outcome=outcome,
        )
        logger.info("feed %s: %d items, %d new, %d skipped, %d oversize", name,
                    len(items), len(new_hashes), skipped, oversize)
        return {"source": name, "ok": True, "items": len(items), "new": len(new_hashes),
                "skipped": skipped, "hashes": new_hashes, "stats": stats, "outcome": outcome}
    except Exception as exc:  # noqa: BLE001 - reported through feed_state
        stats.pop("javbus_share_valid", None)
        stats.pop("javbus_latest_share_ymd", None)
        # httpx 的超时/连接类异常 str() 是空的，日志会变成「failed: 」查不出是哪一步，
        # 所以没有消息时退回类名。
        detail = str(exc) or type(exc).__name__
        from .redact import sanitize_error

        reason, retry_after = cr.classify_exception(exc)
        stage = _failure_stage(kind, stats, exc)
        if isinstance(exc, cr.CollectorStop):
            retry_after = exc.retry_after or retry_after
        stats["stop_reason"] = reason
        stats["stop_stage"] = stage
        if not any(it["code"] == reason for it in cr.reasons_list(stats)):
            cr.add_reason(stats, reason, 1)
        if reason in cr.BLOCKING_REASONS:
            cr.set_gate(kind, reason, retry_after=retry_after, stage=stage)
        try:
            from . import sites as _sites
            pending = pending_success or (stats.pop("_detail_success", None) if isinstance(stats, dict) else None)
            if kind == "javdb" and pending:
                _sites.javdb_commit_failed(source.get("id"), pending)
        except Exception:  # noqa: BLE001
            pass
        safe_detail = sanitize_error(detail)
        logger.warning("feed %s failed: %s", name, safe_detail)
        repo.save_feed_state(url, error=safe_detail, count=0)
        outcome = "blocked" if reason in cr.BLOCKING_REASONS else "failed"
        sources.mark_run(
            source.get("id"), count=0, error=safe_detail, stats=stats,
            round_ok=False, round_outcome=outcome,
        )
        return {"source": name, "ok": False, "error": safe_detail, "items": 0, "new": 0,
                "hashes": [], "stats": stats, "outcome": outcome}
    finally:
        RUNNING_SOURCE_ID = None
        RUNNING_SOURCE_NAME = None
        RUNNING_SINCE = 0.0


def _round_outcome(kind: str, stats: dict[str, Any], new_count: int) -> str:
    """Classify a successful round from recorded counters; never guess from text."""
    if stats.get("feed_ok_empty"):
        return "ok_legal_empty"
    if stats.get("feed_metadata_only"):
        return "ok_metadata"
    if kind == "javbus" and int(stats.get("javbus_versions_blocked") or 0) > 0 and new_count == 0:
        return "ok_metadata"
    if kind == "javdb":
        if int(stats.get("details_success") or 0) > 0 or new_count > 0:
            return "ok_new"
        if int(stats.get("details_empty") or 0) > 0 or int(stats.get("list_empty") or 0) > 0:
            return "ok_legal_empty"
    return "ok_new" if new_count > 0 else "ok_no_new"


def _javdb_interval() -> int:
    try:
        return max(1800, min(86400, int(settings_store.get("feed.javdb_interval_sec") or 10800)))
    except (TypeError, ValueError):
        return 10800


async def refresh_all() -> dict[str, Any]:
    if _refresh_lock.locked() or _RETRY_INFLIGHT is not None:
        return {"ok": False, "error": "refresh already running", "busy": True, "results": []}
    async with _refresh_lock:
        active = sources.list_sources(only_enabled=True)
        if not active:
            # All sources disabled means zero fetch. Never bypass the disabled list
            # with the legacy feed.url/default RSS fallback.
            return {"ok": True, "skipped": "all_sources_disabled", "results": [], "hashes": []}
        results = []
        stopped_sites: set[str] = set()
        for source in active:
            source_kind = source.get("kind") or "nyaa"
            if source_kind in stopped_sites:
                results.append({
                    "ok": False, "name": source.get("name") or source_kind,
                    "source_id": source.get("id"), "items": 0, "new": 0, "hashes": [],
                    "skipped": "stopped_after_rate_limit",
                    "error": "同站上一源被限流、要求登录或权限不足，本轮不再请求该站",
                })
                continue
            site_gate = cr.get_gate(source_kind)
            if site_gate:
                results.append({
                    "ok": False, "name": source.get("name") or source_kind,
                    "source_id": source.get("id"), "items": 0, "new": 0, "hashes": [],
                    "skipped": "site_gate",
                    "error": f"同站访问限制冷却中（{site_gate['label']}），约 {site_gate['remaining']} 秒后再试",
                })
                stopped_sites.add(source_kind)
                continue
            # 番号站按自己的节奏刷新（默认 3 小时）：JavDB 翻页 + 详情很重，
            # 跟着 10 分钟的 RSS 轮询跑等于持续高频抓取，容易被风控。
            if (source.get("kind") or "nyaa") in ("javdb", "javbus"):
                gap = _javdb_interval() if (source.get("kind") or "nyaa") == "javdb" else _javbus_interval()
                last = int(source.get("last_run") or 0)
                if last and time.time() - last < gap:
                    results.append(
                        {
                            "ok": True,
                            "name": source.get("name") or "JavDB",
                            "source_id": source.get("id"),
                            "items": 0,
                            "new": 0,
                            "hashes": [],
                            "skipped": "interval",
                        }
                    )
                    continue
            result = await refresh_source(source)
            results.append(result)
            rstats = result.get("stats") or {}
            if (int(rstats.get("stopped_early") or 0) > 0
                    or rstats.get("stop_reason") in cr.BLOCKING_REASONS):
                stopped_sites.add(source_kind)
        backfills = []
        for source in active:
            if (source.get("kind") or "nyaa") != "nyaa":
                continue
            if "nyaa" in stopped_sites:
                gate = cr.get_gate("nyaa")
                backfills.append({
                    "ok": False, "source_id": source.get("id"),
                    "skipped": "site_gate", "pages": 0, "new": 0,
                    "error": (f"同站访问限制冷却中（{gate['label']}），约 {gate['remaining']} 秒后再试"
                              if gate else "本轮同站访问限制已触发，跳过回溯"),
                    **({"gate_reason": gate["reason"], "retry_after": gate["remaining"]} if gate else {}),
                })
                continue
            try:
                backfills.append(await backfill(source))
            except Exception as exc:  # noqa: BLE001 - 回溯失败不能影响轮询
                logger.warning("backfill failed: %s", exc)
        new_hashes = [h for r in results for h in r.get("hashes", [])]
        if new_hashes:
            from . import covers, rules, translate_worker

            covers.enqueue_many(new_hashes)
            for result in results:
                try:
                    translate_worker.enqueue_source_hashes(result.get("source_id"), result.get("hashes") or [])
                except Exception as exc:  # noqa: BLE001
                    logger.warning("translate enqueue failed: %s", exc)
            # 规则失败不能影响轮询本身，单独兜住
            try:
                await rules.apply_new(new_hashes)
            except Exception as exc:  # noqa: BLE001
                logger.warning("auto-download rules failed: %s", exc)
        # 折叠物化的 is_primary 由写入路径维护：upsert_items 和 set_peers_many
        # 都会重算受影响的番号。这里不再每轮全表重算——22k 行时那是一次
        # 200–500ms 的写事务，恰好卡住同时进来的首页只读查询（慢查询告警的根因）。
        # 窗口排序会临时占几十 MB，跑完把空闲堆还给内核（不影响 SQLite 自己的页缓存）
        await asyncio.to_thread(mem.trim)
        return {"ok": all(r["ok"] for r in results) if results else False,
                "results": results, "new": len(new_hashes), "backfill": backfills}




def _javdb_rate_limit_remaining(source: dict[str, Any], now: float | None = None) -> int:
    """JavDB 距下一次允许刷新还有多久；其它源为 0。"""
    if (source.get("kind") or "nyaa") != "javdb":
        return 0
    last = int(source.get("last_run") or 0)
    if not last:
        return 0
    now = time.time() if now is None else now
    return max(0, int(last + _javdb_interval() - now))


def _javbus_interval() -> int:
    try:
        return max(1800, min(86400, int(settings_store.get("feed.javbus_interval_sec") or 21600)))
    except (TypeError, ValueError):
        return 21600


def _javbus_rate_limit_remaining(source: dict[str, Any], now: float | None = None) -> int:
    """JavBus API 正式源距下一次允许刷新还有多久；其它源为 0。"""
    if (source.get("kind") or "nyaa") != "javbus":
        return 0
    last = int(source.get("last_run") or 0)
    if not last:
        return 0
    now = time.time() if now is None else now
    return max(0, int(last + _javbus_interval() - now))


def _manual_cooldown_remaining(source_id: int, now: float | None = None) -> int:
    last = _LAST_MANUAL_RETRY.get(source_id, 0.0)
    if not last:
        return 0
    now = time.time() if now is None else now
    if len(_LAST_MANUAL_RETRY) > 128:
        cutoff = now - 3600
        for key, at in list(_LAST_MANUAL_RETRY.items()):
            if at < cutoff:
                _LAST_MANUAL_RETRY.pop(key, None)
    return max(0, int(last + MANUAL_RETRY_COOLDOWN_SEC - now))


def is_busy() -> bool:
    return _refresh_lock.locked() or _RETRY_INFLIGHT is not None


def retry_block_reason(source: dict[str, Any], now: float | None = None) -> dict[str, Any]:
    """手动重试的统一闸门；健康面板和重试接口共用，保证 UI 显示与接口一致。"""
    now = time.time() if now is None else now
    if not source.get("enabled"):
        return {"allowed": False, "code": "disabled", "reason": "源已禁用，请先在设置页启用", "retry_after": 0}
    if is_busy():
        return {"allowed": False, "code": "busy", "reason": "已有抓取任务在运行，请稍后再试", "retry_after": 0}
    backoff = max(0, int(BACKOFF_UNTIL - now)) if BACKOFF_UNTIL else 0
    if backoff > 0:
        return {
            "allowed": False,
            "code": "backoff",
            "reason": f"全局退避中，约 {backoff} 秒后再试",
            "retry_after": backoff,
        }
    kind = source.get("kind") or "nyaa"
    gate = cr.get_gate(kind, now)
    if gate:
        code = "rate_limited" if gate["reason"] == "rate_limited" else (
            "auth_fail" if gate["reason"] == "auth_fail" else "permission")
        return {
            "allowed": False,
            "code": code,
            "reason": f"同站访问限制冷却中（{gate['label']}），约 {gate['remaining']} 秒后再试",
            "retry_after": gate["remaining"],
            "gate_reason": gate["reason"],
        }
    jd = _javdb_rate_limit_remaining(source, now)
    if jd > 0:
        return {
            "allowed": False,
            "code": "rate_limited",
            "reason": f"JavDB 刷新间隔未到，约 {jd} 秒后再试",
            "retry_after": jd,
        }
    jb = _javbus_rate_limit_remaining(source, now)
    if jb > 0:
        return {
            "allowed": False,
            "code": "rate_limited",
            "reason": f"JavBus API 刷新间隔未到，约 {jb} 秒后再试",
            "retry_after": jb,
        }
    from .redact import is_rate_limit_error

    if is_rate_limit_error(source.get("last_error") or ""):
        last = int(source.get("last_run") or 0)
        wait = max(0, int(last + RATE_LIMIT_RETRY_COOLDOWN_SEC - now)) if last else RATE_LIMIT_RETRY_COOLDOWN_SEC
        if wait > 0:
            return {
                "allowed": False,
                "code": "rate_limited",
                "reason": f"源最近返回限流或风控，约 {wait} 秒后再试",
                "retry_after": wait,
            }
    cooldown = _manual_cooldown_remaining(int(source.get("id") or 0), now)
    if cooldown > 0:
        return {
            "allowed": False,
            "code": "cooldown",
            "reason": f"刚刚检查过，约 {cooldown} 秒后再试",
            "retry_after": cooldown,
        }
    return {"allowed": True, "code": None, "reason": "", "retry_after": 0}


def retry_preflight(source_id: int) -> dict[str, Any]:
    source = sources.get_source(source_id)
    if not source:
        return {"ok": False, "code": "not_found", "error": "source not found", "retry_after": 0, "http": 404}
    block = retry_block_reason(source)
    if not block["allowed"]:
        status_code = 429 if block["retry_after"] else 409
        return {
            "ok": False,
            "code": block["code"],
            "error": block["reason"],
            "retry_after": block["retry_after"],
            "http": status_code,
        }
    return {"ok": True, "source": source}


def start_retry(source_id: int) -> dict[str, Any]:
    """启动单源重试。同步完成预检并占位，异步任务与轮询共用同一把抓取锁。

    不绕过全局退避、JavDB 间隔或已有抓取任务；重复提交直接返回 busy。
    """
    global _RETRY_INFLIGHT, _RETRY_TASK
    pre = retry_preflight(source_id)
    if not pre.get("ok"):
        return pre
    source = pre["source"]
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        return {"ok": False, "code": "no_loop", "error": "当前环境无法启动后台任务", "retry_after": 0, "http": 503}
    _RETRY_INFLIGHT = int(source_id)
    _LAST_MANUAL_RETRY[int(source_id)] = time.time()

    async def runner() -> None:
        global _RETRY_INFLIGHT, _RETRY_TASK
        try:
            async with _refresh_lock:
                await refresh_source(source)
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 - refresh_source 自身已兜底
            from .redact import sanitize_error

            logger.warning(
                "manual retry %s failed: %s",
                source.get("name"),
                sanitize_error(str(exc) or type(exc).__name__),
            )
        finally:
            _RETRY_INFLIGHT = None
            _RETRY_TASK = None

    _RETRY_TASK = loop.create_task(runner())
    return {"ok": True, "started": True, "source_id": int(source_id), "name": source.get("name") or ""}


async def wait_retry() -> None:
    """测试/停机路径用：等待当前手动重试任务结束。"""
    task = _RETRY_TASK
    if task is not None:
        await task

_wake = asyncio.Event()

# ---- heartbeat / observability -------------------------------------------
# /api/health 用它判断后台轮询是不是还活着：task 死了或卡住时 tick_age 会一直涨。
LAST_TICK: float = 0.0
LAST_RUN: float = 0.0
RUNS = 0
FAILS = 0
LOOP_ERROR: str | None = None


def _tick() -> None:
    global LAST_TICK
    LAST_TICK = time.time()


def status() -> dict[str, Any]:
    from .redact import sanitize_error

    now = time.time()
    return {
        # 长 JavDB 抓取可能单轮超过 120s，期间 _tick 不会更新；只要有正在运行且未超时
        # 的源，就说明循环仍然活着，避免界面误报「后台轮询已停摆」。
        "alive": (bool(LAST_TICK) and (now - LAST_TICK) < 120)
        or (RUNNING_SOURCE_ID is not None and RUNNING_SINCE > 0 and (now - RUNNING_SINCE) < 900),
        "tick_age": round(now - LAST_TICK, 1) if LAST_TICK else None,
        "last_run": int(LAST_RUN) if LAST_RUN else None,
        "runs": RUNS,
        "fails": FAILS,
        "error": sanitize_error(LOOP_ERROR) if LOOP_ERROR else None,
        "running_source_id": RUNNING_SOURCE_ID,
        "running_source_name": RUNNING_SOURCE_NAME,
        "running_since": int(RUNNING_SINCE) if RUNNING_SINCE else None,
        "next_run_at": int(NEXT_RUN) if NEXT_RUN else None,
        "backoff_until": int(BACKOFF_UNTIL) if BACKOFF_UNTIL else None,
        "backoff_remaining": max(0, int(BACKOFF_UNTIL - now)) if BACKOFF_UNTIL else 0,
        "retrying": _RETRY_INFLIGHT is not None,
    }


def wake() -> None:
    """Interrupt the poll sleep so a new interval takes effect immediately."""
    _wake.set()


async def _sleep(seconds: float) -> bool:
    try:
        await asyncio.wait_for(_wake.wait(), timeout=seconds)
    except asyncio.TimeoutError:
        return False
    _wake.clear()
    return True


def next_delay() -> int:
    """下一次轮询间隔（含失败退避），供测试与 /api/health 展示。"""
    base = _interval()
    if FAILS <= 0:
        return base
    return min(base * (2 ** min(FAILS, 5)), 3600)


def _interval() -> int:
    try:
        return max(60, int(settings_store.get("feed.interval_sec") or 600))
    except Exception:  # noqa: BLE001 - settings read must never kill the loop
        logger.warning("read feed.interval_sec failed, fallback 600s", exc_info=True)
        return 600



def _apply_result(result: dict[str, Any]) -> None:
    """把一次轮询结果写入 heartbeat 计数；busy 表示手动重试占锁，不算失败。"""
    global LAST_RUN, RUNS, FAILS, LOOP_ERROR, BACKOFF_UNTIL
    from .redact import sanitize_error

    if result.get("busy"):
        return
    LAST_RUN = time.time()
    RUNS += 1
    if not result.get("ok"):
        FAILS += 1
        LOOP_ERROR = sanitize_error(
            "; ".join(str(r.get("error")) for r in result.get("results", []) if r.get("error"))[:300]
            or "refresh failed"
        )
    else:
        # 成功即清零：否则一次失败会把之后的退避永久留在指数档上。
        FAILS = 0
        LOOP_ERROR = None
        BACKOFF_UNTIL = 0.0

async def loop() -> None:
    """Forever: refresh → sleep(interval) in 5s slices.

    每次迭代都写 heartbeat，任何异常都在这里吞掉并记日志——后台任务静默死掉
    是这类项目最典型的问题（页面看起来正常，数据却停在几小时前）。
    """
    global LAST_RUN, RUNS, FAILS, LOOP_ERROR, NEXT_RUN, BACKOFF_UNTIL
    from .redact import sanitize_error

    _tick()
    await asyncio.sleep(1.0)
    while True:
        NEXT_RUN = 0.0
        try:
            _tick()
            result = await refresh_all()
            _apply_result(result)
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 - keep the loop alive
            FAILS += 1
            LOOP_ERROR = sanitize_error(f"{type(exc).__name__}: {exc}")
            logger.exception("feed loop iteration failed")

        # 连续失败就退避：30 分钟里站点挂掉时别每 10 分钟硬打一次
        delay = _interval()
        if FAILS > 0:
            delay = min(_interval() * (2 ** min(FAILS, 5)), 3600)
            logger.info("feed backoff: %ds after %d consecutive failures", delay, FAILS)
        NEXT_RUN = time.time() + delay
        BACKOFF_UNTIL = NEXT_RUN if FAILS > 0 else 0.0
        deadline = time.monotonic() + delay
        while True:
            _tick()
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            if await _sleep(min(5.0, remaining)):
                break
        _tick()
