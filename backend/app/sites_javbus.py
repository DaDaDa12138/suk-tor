"""JavBus API 正式采集适配器（v2026-12-23e）。

只走管理员已确认授权的固定 JSON 路径：列表 /api/movies、详情 /api/movies/{id}、
磁力 /api/magnets/{id}。每个批次有硬上限，不翻全站历史；只有带真实体积与时间的
磁力才生成可入库版本，不伪造做种数、评分或发布时间。
"""
from __future__ import annotations

import json
import re
import time
from typing import Any
from urllib.parse import quote

from . import external_api, feedparse, safefetch, settings_store
from . import collect_reasons as cr

MAX_PAGES = 3
MAX_DETAILS = 30
MAX_MAGNETS_PER_WORK = 20
MAX_BYTES = 256 * 1024
TIMEOUT = 12.0
_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{1,63}$")
_MAGNET_RE = re.compile(r"^magnet:\?xt=urn:btih:([0-9A-Za-z]{32,40})(?:&|$)", re.I)


def _bump(stats: dict[str, Any] | None, key: str, n: int = 1) -> None:
    if stats is not None:
        stats[key] = int(stats.get(key) or 0) + n


def _origin(source: dict[str, Any]) -> str:
    params = source.get("params") if isinstance(source.get("params"), dict) else {}
    raw = str(params.get("origin") or source.get("url") or "").strip().rstrip("/")
    try:
        return external_api._normalize_origin(raw)
    except ValueError as exc:
        raise cr.CollectorStop("identity_mismatch", stage="config", message="正式源源站配置无效") from exc


def _int_param(params: dict[str, Any], key: str, default: int, low: int, high: int) -> int:
    try:
        value = int(params.get(key, default))
    except (TypeError, ValueError):
        value = default
    return max(low, min(high, value))


async def _get_json(url: str, *, token: str, max_bytes: int = MAX_BYTES) -> Any:
    if not token:
        raise cr.CollectorStop("auth_fail", stage="auth", message="尚未设置正式源访问令牌")
    try:
        body, ctype, _final = await safefetch.fetch(
            url, settings_getter=settings_store.get,
            headers={"j-auth-token": token, "Accept": "application/json"},
            max_bytes=max_bytes, timeout=TIMEOUT,
            user_agent="SukTor/1.0 (javbus-source)", allow_redirects=False,
            accept="application/json", https_only=True,
        )
    except safefetch.SafeFetchError as exc:
        if exc.code == "access_restricted" and exc.status in (401, 403):
            raise cr.CollectorStop("auth_fail", stage="auth", message="JavBus API 拒绝访问（HTTP 401/403）") from exc
        if exc.code == "rate_limited":
            raise cr.CollectorStop("rate_limited", stage="list", retry_after=int(exc.retry_after or 0),
                                    message="JavBus API 返回限流（HTTP 429）") from exc
        if exc.code == "redirect_blocked":
            raise cr.CollectorStop("auth_fail", stage="auth", message="JavBus API 返回登录跳转，令牌未被接受") from exc
        if exc.code == "timeout":
            raise cr.CollectorStop("timeout", stage="list", message="JavBus API 请求超时") from exc
        if exc.code in ("network_error", "dns_error"):
            raise cr.CollectorStop("network_error", stage="list", message="无法连接 JavBus API 源站") from exc
        if exc.code == "too_large":
            raise cr.CollectorStop("parse_error", stage="list", message="JavBus API 响应超过大小上限") from exc
        if exc.code == "http_error" and (exc.status or 0) >= 500:
            raise cr.CollectorStop("unknown_result", stage="list", message=f"JavBus API 返回 HTTP {exc.status}") from exc
        raise cr.CollectorStop("network_error", stage="list", message="JavBus API 请求失败") from exc
    if "json" not in (ctype or "").lower():
        raise cr.CollectorStop("parse_error", stage="parse", message="JavBus API 响应不是 JSON")
    try:
        return json.loads(body.decode("utf-8"))
    except Exception as exc:  # noqa: BLE001
        raise cr.CollectorStop("parse_error", stage="parse", message="JavBus API 响应不是有效 JSON") from exc


def _text(value: Any, limit: int) -> str:
    return value.strip() if isinstance(value, str) and len(value) <= limit else ""


def _movie_list(data: Any, expected_page: int) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    if not isinstance(data, dict) or not isinstance(data.get("movies"), list):
        raise cr.CollectorStop("list_layout", stage="list", message="JavBus API 列表缺少 movies 数组")
    if len(data["movies"]) > 100:
        raise cr.CollectorStop("list_layout", stage="list", message="JavBus API 列表条目超过上限")
    pager = data.get("pagination")
    if not isinstance(pager, dict):
        raise cr.CollectorStop("list_layout", stage="list", message="JavBus API 列表缺少分页信息")
    current = pager.get("currentPage")
    if isinstance(current, bool) or not isinstance(current, int) or current != expected_page:
        raise cr.CollectorStop("identity_mismatch", stage="list", message="JavBus API 列表页码与请求不一致")
    if not isinstance(pager.get("hasNextPage"), bool):
        raise cr.CollectorStop("list_layout", stage="list", message="JavBus API 分页 hasNextPage 无效")
    movies: list[dict[str, Any]] = []
    for raw in data["movies"]:
        if not isinstance(raw, dict):
            continue
        mid = _text(raw.get("id"), 64)
        title = _text(raw.get("title"), 1000)
        date = _text(raw.get("date"), 32)
        if not mid or not _ID_RE.match(mid) or not title:
            continue
        tags = raw.get("tags")
        tags = [t for t in tags if isinstance(t, str) and 0 < len(t) <= 40][:20] if isinstance(tags, list) else []
        img = _text(raw.get("img"), 500)
        movies.append({"id": mid, "title": title, "date": date, "tags": tags, "img": img})
    return movies, pager


def _parse_date(text: str) -> tuple[int | None, str]:
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", text or ""):
        return None, "unknown"
    from datetime import datetime
    from zoneinfo import ZoneInfo
    try:
        dt = datetime.strptime(text, "%Y-%m-%d").replace(tzinfo=ZoneInfo("Asia/Shanghai"))
        return int(dt.timestamp()), "day"
    except ValueError:
        return None, "unknown"


def _parse_share_time(text: str) -> tuple[int | None, str]:
    value = (text or "").strip()
    if not value:
        return None, "unknown"
    for fmt, prec in (("%Y-%m-%d %H:%M:%S", "second"), ("%Y-%m-%d %H:%M", "minute")):
        try:
            from datetime import datetime
            from zoneinfo import ZoneInfo
            dt = datetime.strptime(value, fmt).replace(tzinfo=ZoneInfo("Asia/Shanghai"))
            return int(dt.timestamp()), prec
        except ValueError:
            continue
    return _parse_date(value[:10])


def _size_bytes(raw: Any) -> int:
    if isinstance(raw, str):
        text = raw.strip()
        if re.fullmatch(r"\d+(?:\.\d+)?\s*(?:TiB|TB|GiB|GB|MiB|MB|KiB|KB|B)", text, re.I):
            return int(feedparse._parse_size(text))
    return 0


def _work_item(movie: dict[str, Any], detail: dict[str, Any], magnet: dict[str, Any]) -> dict[str, Any] | None:
    link = _text(magnet.get("link"), 4000)
    if not link:
        return None
    m = _MAGNET_RE.match(link)
    if not m:
        return None
    infohash = feedparse._hash_from_magnet(link)
    if not infohash or len(infohash) != 40:
        return None
    size_bytes = _size_bytes(magnet.get("size"))
    if size_bytes <= 0:
        return None
    share_at, share_prec = _parse_share_time(str(magnet.get("shareDate") or ""))
    if not share_at:
        return None
    release_at, _release_prec = _parse_date(str(detail.get("date") or movie.get("date") or ""))
    mid = str(movie["id"])
    title = str(movie["title"])
    tags = list(dict.fromkeys([
        *[str(t) for t in (movie.get("tags") or [])],
        *[str(t) for t in (detail.get("genres") or []) if isinstance(t, str) and t],
    ]))[:30]
    desc_parts = []
    for key, label in (("director", "导演"), ("producer", "制作"), ("publisher", "发行"), ("series", "系列")):
        val = detail.get(key)
        if isinstance(val, str) and val.strip():
            desc_parts.append(f"{label}：{val.strip()}")
    if isinstance(detail.get("stars"), list):
        names = [x.strip() for x in detail["stars"] if isinstance(x, str) and x.strip()]
        if names:
            desc_parts.append("演员：" + "、".join(names[:20]))
    return {
        "infohash": infohash,
        "title": title,
        "work_title": title,
        "view_url": f"https://javbus.com/{quote(mid, safe='')}",
        "torrent_url": "",
        "magnet": link,
        "category_id": "",
        "category_name": "JavBus API",
        "tags": tags,
        "version_tags": tags,
        "version_title_raw": _text(magnet.get("title"), 500) or title,
        "quality_evidence": "",
        "size_bytes": size_bytes,
        "size_raw": str(magnet.get("size") or ""),
        "time_raw": str(magnet.get("shareDate") or ""),
        "seeders": 0, "leechers": 0, "completed": 0,
        "published_at": release_at or 0,
        "site_release_at": release_at or 0,
        "torrent_posted_at": 0,
        "source_published_at": share_at or 0,
        "time_kind": "source_published",
        "time_precision": share_prec,
        "time_source": "javbus_share_date",
        "trusted": False,
        "desc_text": "\n".join(desc_parts)[:2000],
        "site_rank": None,
        "detail_key": mid,
        "code": mid,
        "code_key": mid.upper(),
    }


async def fetch(source: dict[str, Any], limit: int = 100, *, stats_out: dict[str, Any] | None = None) -> list[dict[str, Any]]:
    params = source.get("params") if isinstance(source.get("params"), dict) else {}
    origin = _origin(source)
    token = external_api._token()
    max_pages = _int_param(params, "max_pages", 1, 1, MAX_PAGES)
    max_details = _int_param(params, "max_details", 12, 1, MAX_DETAILS)
    if stats_out is not None:
        for key in (
            "javbus_lists", "javbus_movies", "javbus_details_ok",
            "javbus_details_failed", "javbus_magnets",
            "javbus_magnets_rejected", "javbus_items",
        ):
            stats_out.setdefault(key, 0)
    items: list[dict[str, Any]] = []
    seen_codes: set[str] = set()
    seen_hashes: set[str] = set()
    details = 0
    for page in range(1, max_pages + 1):
        if details >= max_details or len(items) >= max(1, limit):
            break
        _bump(stats_out, "javbus_lists")
        data = await _get_json(f"{origin}/api/movies?page={page}&magnet=all", token=token)
        movies, pager = _movie_list(data, page)
        _bump(stats_out, "javbus_movies", len(movies))
        for movie in movies:
            if details >= max_details or len(items) >= max(1, limit):
                break
            mid = movie["id"]
            if mid in seen_codes:
                continue
            seen_codes.add(mid)
            details += 1
            try:
                detail = await _get_json(f"{origin}/api/movies/{quote(mid, safe='')}", token=token)
                if not isinstance(detail, dict) or str(detail.get("id") or "") != mid:
                    raise cr.CollectorStop("identity_mismatch", stage="detail", message="JavBus API 详情身份与列表不一致")
                gid = _text(detail.get("gid"), 120)
                uc = _text(detail.get("uc"), 120)
                if not gid or not uc:
                    raise cr.CollectorStop("detail_structure_unknown", stage="detail", message="JavBus API 详情缺少磁力索引")
                _bump(stats_out, "javbus_details_ok")
            except cr.CollectorStop as exc:
                _bump(stats_out, "javbus_details_failed")
                if exc.reason in cr.BLOCKING_REASONS or exc.reason == "identity_mismatch":
                    raise
                continue
            try:
                magnets = await _get_json(
                    f"{origin}/api/magnets/{quote(mid, safe='')}?gid={quote(gid, safe='')}&uc={quote(uc, safe='')}",
                    token=token,
                )
                if not isinstance(magnets, list):
                    raise cr.CollectorStop("detail_structure_unknown", stage="magnet", message="JavBus API 磁力响应不是数组")
                if len(magnets) > 200:
                    raise cr.CollectorStop("detail_structure_unknown", stage="magnet", message="JavBus API 磁力条目超过上限")
                _bump(stats_out, "javbus_magnets", len(magnets))
                for magnet in magnets[:MAX_MAGNETS_PER_WORK]:
                    if len(items) >= max(1, limit):
                        break
                    if not isinstance(magnet, dict):
                        _bump(stats_out, "javbus_magnets_rejected")
                        continue
                    item = _work_item(movie, detail, magnet)
                    if item is None:
                        _bump(stats_out, "javbus_magnets_rejected")
                        continue
                    if item["infohash"] in seen_hashes:
                        continue
                    seen_hashes.add(item["infohash"])
                    items.append(item)
                    _bump(stats_out, "javbus_items")
            except cr.CollectorStop as exc:
                if exc.reason in cr.BLOCKING_REASONS or exc.reason == "identity_mismatch":
                    raise
                _bump(stats_out, "javbus_details_failed")
        if not pager.get("hasNextPage"):
            break
    return items
