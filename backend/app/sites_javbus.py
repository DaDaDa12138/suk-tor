"""JavBus API 正式采集适配器（v2026-12-23g）。

只走管理员已确认授权的固定 JSON 路径：列表 /api/movies、详情 /api/movies/{id}、
磁力 /api/magnets/{id}。每个批次有硬上限，不翻全站历史。

数据契约：
- Property{id,name} 提取 name；旧版字符串格式按兼容证据记录；错误类型不猜测。
- 体积同时核验 size 文本与 numberSize；上游 bytes v3 对 KB/MB/GB/TB 使用 1024
  进制，文本与结构化值不一致时记录冲突且不择优。
- 时间按完整字符串解析（秒/分/日/ISO），不截断；无法解析保留条目并标为未知，
  由现有浏览/发送规则处理，不伪造可信发布时间。
- 上游没有 seeders/leechers/completed；写 seeders_known=0，绝不写成实测 0。
- 批次进度通过 settings 中的持久化游标保存，绑定来源、凭据修订、授权状态与配置；
  游标只在本轮结果成功入库后由 feed 提交。
"""
from __future__ import annotations

import hashlib
import json
import re
import time
from datetime import datetime
from typing import Any
from urllib.parse import quote
from zoneinfo import ZoneInfo

from . import collect_reasons as cr
from . import external_api, feedparse, safefetch, settings_store, workmeta

MAX_PAGES = 3
MAX_DETAILS = 30
MAX_MAGNETS_PER_WORK = 20
MAX_BYTES = 256 * 1024
TIMEOUT = 12.0
MAX_PLAUSIBLE_SIZE = 1024 ** 4  # 1 TiB，超出视为不可信体积
CURSOR_VERSION = 2
_TZ = ZoneInfo("Asia/Shanghai")
_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{1,63}$")
_MAGNET_RE = re.compile(r"^magnet:\?xt=urn:btih:([0-9A-Za-z]{32,40})(?:&|$)", re.I)
_SIZE_TEXT_RE = re.compile(r"^(\d+(?:\.\d+)?)\s*(TiB|TB|GiB|GB|MiB|MB|KiB|KB|B)$", re.I)
_SIZE_UNITS = {
    "b": 1,
    "kb": 1024, "kib": 1024,
    "mb": 1024 ** 2, "mib": 1024 ** 2,
    "gb": 1024 ** 3, "gib": 1024 ** 3,
    "tb": 1024 ** 4, "tib": 1024 ** 4,
}
_STAT_KEYS = (
    "javbus_lists", "javbus_pages_read", "javbus_movies", "javbus_movies_rejected",
    "javbus_details_attempted", "javbus_details_ok", "javbus_details_failed",
    "javbus_magnets", "javbus_magnets_rejected", "javbus_magnets_failed", "javbus_items",
    "javbus_cursor_hit", "javbus_cursor_reset", "javbus_cursor_wrapped",
    "javbus_cursor_realigned", "javbus_cursor_anchor_miss",
    "javbus_cursor_save_failed",
    "javbus_size_text_ok", "javbus_size_text_invalid", "javbus_size_missing",
    "javbus_size_number_invalid", "javbus_size_consistent", "javbus_size_mismatch",
    "javbus_size_text_only", "javbus_size_number_only", "javbus_size_unknown",
    "javbus_time_ok", "javbus_time_unknown", "javbus_time_invalid",
    "javbus_time_day", "javbus_time_minute", "javbus_time_second",
    "javbus_date_ok", "javbus_date_unknown", "javbus_date_invalid",
    "javbus_meta_ok", "javbus_meta_invalid", "javbus_meta_missing", "javbus_meta_legacy",
    "javbus_seeders_unknown",
)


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


async def _get_json(url: str, *, token: str, max_bytes: int = MAX_BYTES, stage: str = "list") -> Any:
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
            raise cr.CollectorStop("rate_limited", stage=stage, retry_after=int(exc.retry_after or 0),
                                    message="JavBus API 返回限流（HTTP 429）") from exc
        if exc.code == "redirect_blocked":
            raise cr.CollectorStop("auth_fail", stage="auth", message="JavBus API 返回登录跳转，令牌未被接受") from exc
        if exc.code in ("redirect_invalid", "redirect_limit"):
            raise cr.CollectorStop("auth_fail", stage="auth", message="JavBus API 重定向不符合授权路径") from exc
        if exc.code == "timeout":
            raise cr.CollectorStop("timeout", stage=stage, message="JavBus API 请求超时") from exc
        if exc.code in ("network_error", "dns_error"):
            raise cr.CollectorStop("network_error", stage=stage, message="无法连接 JavBus API 源站") from exc
        if exc.code == "too_large":
            raise cr.CollectorStop("parse_error", stage="parse", message="JavBus API 响应超过大小上限") from exc
        if exc.code in ("blocked_address", "blocked_port", "invalid_url", "invalid_scheme",
                        "credentials_in_url", "invalid_port"):
            raise cr.CollectorStop("address_rejected", stage="config", message="JavBus API 地址被安全策略拒绝") from exc
        if exc.code == "http_error" and (exc.status or 0) >= 500:
            raise cr.CollectorStop("unknown_result", stage=stage, message=f"JavBus API 返回 HTTP {exc.status}") from exc
        raise cr.CollectorStop("network_error", stage=stage, message="JavBus API 请求失败") from exc
    if "json" not in (ctype or "").lower():
        raise cr.CollectorStop("parse_error", stage="parse", message="JavBus API 响应不是 JSON")
    try:
        return json.loads(body.decode("utf-8"))
    except Exception as exc:  # noqa: BLE001
        raise cr.CollectorStop("parse_error", stage="parse", message="JavBus API 响应不是有效 JSON") from exc


def _text(value: Any, limit: int) -> str:
    return value.strip() if isinstance(value, str) and len(value) <= limit else ""


def _prop_item(value: Any, stats: dict[str, Any] | None, *, bump: bool = True) -> dict[str, Any] | None:
    """Property{id,name} -> normalized item; legacy strings keep no stable id."""
    def note(key: str) -> None:
        if bump:
            _bump(stats, key)
    if value is None:
        note("javbus_meta_missing")
        return None
    if isinstance(value, str):
        name = value.strip()
        if not name or len(name) > 120:
            note("javbus_meta_invalid")
            return None
        note("javbus_meta_legacy")
        return {"property_id": "", "name": name, "legacy": True}
    if isinstance(value, dict):
        name = value.get("name")
        pid = value.get("id")
        if not isinstance(name, str) or not name.strip() or len(name) > 120:
            note("javbus_meta_invalid")
            return None
        if pid is not None and (not isinstance(pid, str) or len(pid) > 80):
            note("javbus_meta_invalid")
            return None
        note("javbus_meta_ok")
        return {"property_id": pid.strip() if isinstance(pid, str) else "",
                "name": name.strip(), "legacy": not bool(pid)}
    note("javbus_meta_invalid")
    return None


def _prop_name(value: Any, stats: dict[str, Any] | None) -> str:
    item = _prop_item(value, stats)
    return item["name"] if item else ""


def _prop_items(value: Any, stats: dict[str, Any] | None, limit: int = 40, *,
                bump: bool = True) -> list[dict[str, Any]]:
    if value is None:
        if bump:
            _bump(stats, "javbus_meta_missing")
        return []
    if not isinstance(value, list):
        if bump:
            _bump(stats, "javbus_meta_invalid")
        return []
    out: list[dict[str, Any]] = []
    seen: set[tuple[str, str]] = set()
    for raw in value[:limit]:
        item = _prop_item(raw, stats, bump=bump)
        if not item:
            continue
        key = (item["property_id"], item["name"])
        if key in seen:
            continue
        seen.add(key)
        out.append(item)
    return out


def _prop_list(value: Any, stats: dict[str, Any] | None, limit: int = 40) -> list[str]:
    return [p["name"] for p in _prop_items(value, stats, limit=limit)]


def _movie_list(data: Any, expected_page: int, stats: dict[str, Any] | None = None) -> tuple[list[dict[str, Any]], dict[str, Any]]:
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
            _bump(stats, "javbus_movies_rejected")
            continue
        mid = _text(raw.get("id"), 64)
        title = _text(raw.get("title"), 1000)
        date = _text(raw.get("date"), 32)
        if not mid or not _ID_RE.match(mid) or not title:
            _bump(stats, "javbus_movies_rejected")
            continue
        raw_tags = raw.get("tags")
        tags_known = isinstance(raw_tags, list)
        clean_tags = ([t for t in raw_tags if isinstance(t, str) and 0 < len(t) <= 40]
                      if tags_known else [])
        tags = clean_tags[:20]
        img = _text(raw.get("img"), 500)
        movies.append({"id": mid, "title": title, "date": date, "tags": tags, "img": img,
                       "tags_known": tags_known, "tags_truncated": len(clean_tags) > 20})
    return movies, pager


def _parse_date(text: Any, stats: dict[str, Any] | None = None) -> tuple[int | None, str]:
    value = text.strip() if isinstance(text, str) else ""
    if not value:
        _bump(stats, "javbus_date_unknown")
        return None, "missing"
    for fmt in ("%Y-%m-%d", "%Y/%m/%d"):
        try:
            dt = datetime.strptime(value, fmt).replace(tzinfo=_TZ)
            _bump(stats, "javbus_date_ok")
            return int(dt.timestamp()), "ok"
        except ValueError:
            continue
    _bump(stats, "javbus_date_invalid")
    return None, "invalid"


def _parse_share_time(text: Any, stats: dict[str, Any] | None = None) -> tuple[int | None, str, str]:
    """Return (timestamp, precision, status); never truncates the input string."""
    value = text.strip() if isinstance(text, str) else ""
    if not value:
        _bump(stats, "javbus_time_unknown")
        return None, "unknown", "missing"
    for fmt, prec in (
        ("%Y-%m-%d %H:%M:%S", "second"),
        ("%Y-%m-%d %H:%M", "minute"),
        ("%Y-%m-%d", "day"),
        ("%Y/%m/%d %H:%M:%S", "second"),
        ("%Y/%m/%d %H:%M", "minute"),
        ("%Y/%m/%d", "day"),
    ):
        try:
            dt = datetime.strptime(value, fmt).replace(tzinfo=_TZ)
            _bump(stats, "javbus_time_ok")
            _bump(stats, f"javbus_time_{prec}")
            return int(dt.timestamp()), prec, "ok"
        except ValueError:
            continue
    iso = value[:-1] + "+00:00" if value.endswith(("Z", "z")) else value
    try:
        dt = datetime.fromisoformat(iso)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=_TZ)
        else:
            dt = dt.astimezone(_TZ)
        if re.search(r":\d{2}:\d{2}", value):
            prec = "second"
        elif ":" in value:
            prec = "minute"
        else:
            prec = "day"
        _bump(stats, "javbus_time_ok")
        _bump(stats, f"javbus_time_{prec}")
        return int(dt.timestamp()), prec, "ok"
    except ValueError:
        pass
    _bump(stats, "javbus_time_invalid")
    return None, "unknown", "invalid"


def _parse_size_text(raw: Any) -> int:
    if not isinstance(raw, str):
        return 0
    m = _SIZE_TEXT_RE.match(raw.strip())
    if not m:
        return 0
    value = float(m.group(1))
    unit = m.group(2).lower()
    size = int(round(value * _SIZE_UNITS[unit]))
    return size if 0 < size <= MAX_PLAUSIBLE_SIZE else 0


def _size_evidence(magnet: dict[str, Any], stats: dict[str, Any] | None = None) -> tuple[int, int]:
    """Validate size text and numberSize. Returns (bytes, conflict)."""
    raw = magnet.get("size")
    text_bytes = 0
    text_ok = False
    if raw is None:
        _bump(stats, "javbus_size_missing")
    elif not isinstance(raw, str):
        _bump(stats, "javbus_size_text_invalid")
    elif not raw.strip():
        _bump(stats, "javbus_size_missing")
    else:
        text_bytes = _parse_size_text(raw)
        if text_bytes > 0:
            text_ok = True
            _bump(stats, "javbus_size_text_ok")
        else:
            _bump(stats, "javbus_size_text_invalid")

    number = magnet.get("numberSize")
    number_ok = False
    number_bytes = 0
    if isinstance(number, bool) or (number is not None and not isinstance(number, (int, float))):
        _bump(stats, "javbus_size_number_invalid")
    elif isinstance(number, (int, float)):
        number_bytes = int(round(number))
        if 0 < number_bytes <= MAX_PLAUSIBLE_SIZE:
            number_ok = True
        else:
            _bump(stats, "javbus_size_number_invalid")
    else:
        _bump(stats, "javbus_size_missing")

    if text_ok and number_ok:
        if abs(text_bytes - number_bytes) <= max(1.0, text_bytes * 0.005):
            _bump(stats, "javbus_size_consistent")
            return number_bytes, 0
        _bump(stats, "javbus_size_mismatch")
        return 0, 1
    if text_ok:
        _bump(stats, "javbus_size_text_only")
        return text_bytes, 0
    if number_ok:
        _bump(stats, "javbus_size_number_only")
        return number_bytes, 0
    _bump(stats, "javbus_size_unknown")
    return 0, 0


def _work_item(movie: dict[str, Any], detail: dict[str, Any], magnet: dict[str, Any],
               stats: dict[str, Any] | None = None) -> dict[str, Any] | None:
    link = _text(magnet.get("link"), 4000)
    if not link:
        return None
    m = _MAGNET_RE.match(link)
    if not m:
        return None
    infohash = feedparse._hash_from_magnet(link)
    if not infohash or len(infohash) != 40:
        return None

    size_bytes, size_conflict = _size_evidence(magnet, stats)
    share_at, share_prec, share_status = _parse_share_time(magnet.get("shareDate"), stats)
    release_at, _release_status = _parse_date(detail.get("date") or movie.get("date"), stats)

    mid = str(movie["id"])
    title = str(movie["title"])
    movie_tags = [str(t) for t in (movie.get("tags") or []) if isinstance(t, str) and t.strip()]
    genres = _prop_list(detail.get("genres"), stats)
    tags = list(dict.fromkeys([*movie_tags, *genres]))[:30]
    version_tags: list[str] = []
    if magnet.get("isHD") is True:
        version_tags.append("HD")
    if magnet.get("hasSubtitle") is True:
        version_tags.append("字幕")
    magnet_id = _text(magnet.get("id"), 80)
    is_hd = 1 if magnet.get("isHD") is True else (0 if magnet.get("isHD") is False else None)
    has_subtitle = 1 if magnet.get("hasSubtitle") is True else (
        0 if magnet.get("hasSubtitle") is False else None)

    desc_parts: list[str] = []
    names: dict[str, str] = {}
    for key, label in (("director", "导演"), ("producer", "制作"), ("publisher", "发行"), ("series", "系列")):
        val = _prop_name(detail.get(key), stats)
        names[key] = val
        if val:
            desc_parts.append(f"{label}：{val}")
    stars = _prop_list(detail.get("stars"), stats, limit=20)
    if stars:
        desc_parts.append("演员：" + "、".join(stars[:20]))
    maker = names.get("publisher") or names.get("producer") or names.get("director") or ""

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
        "version_tags": version_tags,
        "version_title_raw": _text(magnet.get("title"), 500) or title,
        "magnet_id": magnet_id,
        "is_hd": is_hd,
        "has_subtitle": has_subtitle,
        "quality_evidence": "",
        "size_bytes": size_bytes,
        "size_raw": str(magnet.get("size") or ""),
        "size_conflict": size_conflict,
        "time_raw": str(magnet.get("shareDate") or ""),
        "seeders": 0, "leechers": 0, "completed": 0,
        "seeders_known": False,
        "published_at": release_at or 0,
        "site_release_at": release_at or 0,
        "torrent_posted_at": 0,
        "source_published_at": share_at or 0,
        "time_kind": "source_published" if share_at else "unknown",
        "time_precision": share_prec,
        "time_source": "javbus_share_date",
        "trusted": False,
        "desc_text": "\n".join(desc_parts)[:2000],
        "maker": maker,
        "site_rank": None,
        "detail_key": mid,
        "code": mid,
        "code_key": mid.upper(),
        "_share_status": share_status,
    }


def _work_meta(movie: dict[str, Any], detail: dict[str, Any]) -> dict[str, Any]:
    """Build normalized work metadata from one list row + matching detail.

    The source's own movie id is the work identity.  Missing/invalid fields get
    explicit evidence; raw upstream JSON, gid/uc and person-profile values are
    never persisted.
    """
    mid = str(movie.get("id") or "").strip()
    detail_ok = bool(detail) and str(detail.get("id") or "") == mid
    detail = detail if detail_ok else {}
    fields: dict[str, dict[str, Any]] = {
        f: {"status": "unknown", "source": "javbus_api", "reason": "", "raw_value": None}
        for f in workmeta.WORK_FIELDS
    }

    def mark(field: str, status: str, reason: str = "", raw: Any = None) -> None:
        fields[field] = {"status": status, "source": "javbus_api",
                         "reason": reason, "raw_value": raw, "truncated": False}

    title = _text(detail.get("title"), 1000) or _text(movie.get("title"), 1000)
    title_source = "detail" if detail_ok and _text(detail.get("title"), 1000) else "list"
    mark("title", "valid" if title else "missing", "", title or None)

    raw_date = detail.get("date") or movie.get("date")
    raw_date_text = raw_date.strip() if isinstance(raw_date, str) else ""
    date_at, date_status = _parse_date(raw_date, None)
    release_date = None
    release_precision = "unknown"
    if date_status == "ok" and date_at is not None:
        release_date = datetime.fromtimestamp(date_at, _TZ).strftime("%Y-%m-%d")
        release_precision = "day"
        mark("date", "valid", "", raw_date_text)
    elif date_status == "invalid":
        mark("date", "invalid", "日期格式无效", raw_date_text)
    else:
        mark("date", "missing", "", raw_date_text or None)

    raw_vl = detail.get("videoLength")
    duration_min = None
    duration_status = "unknown"
    if raw_vl is None:
        duration_status = "missing"
        mark("video_length", "missing")
    elif isinstance(raw_vl, bool) or not isinstance(raw_vl, (int, float)) or not (0 < raw_vl <= 1000):
        duration_status = "invalid"
        mark("video_length", "invalid", "时长不是有效分钟数", raw_vl)
    else:
        duration_min = int(round(raw_vl))
        duration_status = "valid"
        mark("video_length", "valid", "", duration_min)

    properties: list[dict[str, Any]] = []
    for role in ("director", "producer", "publisher", "series"):
        raw = detail.get(role)
        item = _prop_item(raw, None, bump=False)
        items = [item] if item else []
        if raw is None:
            mark(role, "missing")
        elif item:
            mark(role, "valid", "", item["name"])
        else:
            mark(role, "invalid", "属性结构无效", None)
        for item in items:
            properties.append({"role": role, **item})

    for role, raw_key, limit in (("genre", "genres", 40), ("star", "stars", 20)):
        raw = detail.get(raw_key)
        items = _prop_items(raw, None, limit=limit, bump=False)
        field = "genres" if role == "genre" else "stars"
        if raw is None:
            mark(field, "missing")
        elif not isinstance(raw, list):
            mark(field, "invalid", "属性列表结构无效", None)
        elif raw == []:
            mark(field, "empty", "", 0)
        elif items:
            mark(field, "valid", "", len(items))
            if len(raw) > limit:
                fields[field]["truncated"] = True
        else:
            mark(field, "invalid", "属性列表无有效条目", None)
        for item in items:
            properties.append({"role": role, **item})

    movie_tags = [str(t).strip() for t in (movie.get("tags") or [])
                  if isinstance(t, str) and t.strip()][:20]
    tags = list(dict.fromkeys(movie_tags))
    if not movie.get("tags_known", True):
        mark("list_tags", "missing")
    elif not tags:
        mark("list_tags", "empty", "", 0)
    else:
        mark("list_tags", "valid", "", len(tags))
        if movie.get("tags_truncated"):
            fields["list_tags"]["truncated"] = True

    raw_img = detail.get("img") or movie.get("img")
    img_url = _text(raw_img, 500)
    cover_ref = ""
    cover_status = "none"
    if raw_img is None or raw_img == "":
        mark("img", "missing")
    elif not img_url:
        mark("img", "invalid", "封面引用不是有效字符串", None)
    else:
        cover_ref = hashlib.sha1(img_url.encode("utf-8")).hexdigest()[:20]
        cover_status = "reference_only"
        mark("img", "valid", "仅保存不透明引用；未授权不展示第三方图片", "reference_only")

    raw_size = detail.get("imageSize")
    cover_w = cover_h = None
    if raw_size is None:
        mark("image_size", "missing")
    elif (not isinstance(raw_size, dict)
          or isinstance(raw_size.get("width"), bool)
          or isinstance(raw_size.get("height"), bool)
          or not isinstance(raw_size.get("width"), int)
          or not isinstance(raw_size.get("height"), int)
          or not (0 < raw_size["width"] <= 10000)
          or not (0 < raw_size["height"] <= 10000)):
        mark("image_size", "invalid", "封面尺寸无效", None)
    else:
        cover_w, cover_h = int(raw_size["width"]), int(raw_size["height"])
        mark("image_size", "valid", "", f"{cover_w}x{cover_h}")

    raw_similar = detail.get("similarMovies")
    similar: list[str] = []
    if raw_similar is None:
        mark("similar_movies", "missing")
    elif not isinstance(raw_similar, list):
        mark("similar_movies", "invalid", "关联作品结构无效", None)
    elif raw_similar == []:
        mark("similar_movies", "empty", "", 0)
    else:
        for entry in raw_similar[:40]:
            if not isinstance(entry, dict):
                continue
            key = workmeta.work_key_for(entry.get("id"))
            if key:
                similar.append(key)
        similar = list(dict.fromkeys(similar))
        if similar:
            mark("similar_movies", "valid", "仅关联本地已存在作品", len(similar))
            if len(raw_similar) > 40:
                fields["similar_movies"]["truncated"] = True
        else:
            mark("similar_movies", "invalid", "关联作品无有效 ID", None)

    raw_samples = detail.get("samples")
    sample_count = None
    if raw_samples is None:
        mark("samples", "missing")
    elif not isinstance(raw_samples, list):
        mark("samples", "invalid", "预览素材结构无效", None)
    else:
        sample_count = len(raw_samples)
        mark("samples", "excluded", "仅登记数量，不下载/不展示", sample_count)

    gid = _text(detail.get("gid"), 120)
    uc = _text(detail.get("uc"), 120)
    mark("gid_uc", "excluded" if gid and uc else "missing",
         "仅用于本轮磁力请求，不持久化" if gid and uc else "详情未提供内部索引")
    mark("star_profile", "excluded", "未调用 /api/stars；人物画像不采集")

    metadata_status = "list_only"
    if detail_ok:
        metadata_status = "detail" if fields["date"]["status"] == "valid" and fields["video_length"]["status"] == "valid" else "partial"
    return {
        "work_key": workmeta.work_key_for(mid),
        "work_id": mid,
        "title": title,
        "title_source": title_source,
        "release_date": release_date,
        "release_date_raw": raw_date_text or None,
        "release_precision": release_precision,
        "release_at": date_at,
        "duration_min": duration_min,
        "duration_status": duration_status,
        "cover_ref": cover_ref or None,
        "cover_width": cover_w,
        "cover_height": cover_h,
        "cover_status": cover_status,
        "sample_count": sample_count,
        "metadata_status": metadata_status,
        "properties": properties,
        "tags": tags,
        "similar": similar,
        "fields": fields,
        "hashes": [],
    }


def _cursor_key(source: dict[str, Any], origin: str) -> str:
    sid = source.get("id")
    if sid not in (None, ""):
        return f"javbus.cursor.v{CURSOR_VERSION}.{int(sid)}"
    return "javbus.cursor.v%d.%s" % (CURSOR_VERSION, hashlib.sha1(origin.encode("utf-8")).hexdigest()[:16])


def _cursor_fp(source: dict[str, Any], origin: str, max_pages: int, max_details: int, limit: int) -> dict[str, Any]:
    params = source.get("params") if isinstance(source.get("params"), dict) else {}
    params_hash = hashlib.sha1(
        json.dumps(params, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    ).hexdigest()[:16]
    return {
        "v": CURSOR_VERSION,
        "source_id": source.get("id"),
        "origin": origin,
        "enabled": bool(source.get("enabled", 1)),
        "external_api": int(source.get("external_api") or 0),
        "credential_revision": int(source.get("external_credential_revision") or 0),
        "auth_status": str(source.get("external_auth_status") or ""),
        "contract": str(source.get("external_contract") or ""),
        "params": params_hash,
        "max_pages": max_pages,
        "max_details": max_details,
        "limit": int(limit),
        "max_magnets": MAX_MAGNETS_PER_WORK,
    }


def _load_cursor_state(
    key: str, fp: dict[str, Any], stats: dict[str, Any] | None
) -> tuple[int, int, int, str, str]:
    raw = settings_store.get(key, None)
    if isinstance(raw, dict) and raw.get("fp") == fp:
        try:
            page = int(raw.get("page") or 1)
            offset = int(raw.get("offset") or 0)
            wraps = int(raw.get("wraps") or 0)
        except (TypeError, ValueError):
            page, offset, wraps = 1, 0, 0
        if page < 1:
            page = 1
        if offset < 0:
            offset = 0
        anchor = raw.get("anchor")
        last_id = raw.get("last_id")
        anchor = anchor if isinstance(anchor, str) else ""
        last_id = last_id if isinstance(last_id, str) else ""
        _bump(stats, "javbus_cursor_hit")
        return page, offset, max(0, wraps), anchor, last_id
    if raw is not None:
        _bump(stats, "javbus_cursor_reset")
    return 1, 0, 0, "", ""


def _load_cursor(key: str, fp: dict[str, Any], stats: dict[str, Any] | None) -> tuple[int, int, int]:
    page, offset, wraps, _anchor, _last_id = _load_cursor_state(key, fp, stats)
    return page, offset, wraps


def _checkpoint(
    key: str, fp: dict[str, Any], page: int, offset: int, wraps: int,
    *, anchor: str = "", last_id: str = "",
) -> dict[str, Any]:
    return {"key": key, "fp": fp, "page": int(page), "offset": int(offset),
            "wraps": int(wraps), "anchor": str(anchor or ""),
            "last_id": str(last_id or ""), "updated_at": int(time.time())}


def commit_cursor(checkpoint: dict[str, Any] | None) -> bool:
    """Persist a cursor only after the feed transaction committed the items."""
    if not isinstance(checkpoint, dict) or not checkpoint.get("key"):
        return False
    key = str(checkpoint.get("key"))
    value = {k: checkpoint.get(k) for k in (
        "fp", "page", "offset", "wraps", "anchor", "last_id", "updated_at",
    )}
    try:
        settings_store.set_many({key: value})
        return True
    except Exception:  # noqa: BLE001 - a cursor failure must not fail the feed
        return False


def _find_movie_index(movies: list[dict[str, Any]], movie_id: str) -> int | None:
    if not movie_id:
        return None
    for idx, movie in enumerate(movies):
        if str(movie.get("id") or "") == movie_id:
            return idx
    return None


def _resolve_resume_offset(
    movies: list[dict[str, Any]], offset: int, anchor: str, last_id: str,
    stats: dict[str, Any] | None,
) -> int:
    """Align a saved page position using stable work IDs observed on this page.

    Only IDs actually found on the current page are treated as reliable
    evidence of a positional shift.  When neither the next expected anchor nor
    the last processed ID is present, keep the old positional offset: no
    extra request, no reset to zero, no guarantee about unknown upstream
    ordering or complete capture.
    """
    if offset < 0 or not movies:
        return offset
    if anchor:
        idx = _find_movie_index(movies, anchor)
        if idx is not None:
            if idx != offset:
                _bump(stats, "javbus_cursor_realigned")
            return idx
        _bump(stats, "javbus_cursor_anchor_miss")
        if last_id:
            last_idx = _find_movie_index(movies, last_id)
            if last_idx is not None:
                new_offset = last_idx + 1
                if new_offset != offset:
                    _bump(stats, "javbus_cursor_realigned")
                return new_offset
        return offset
    if last_id:
        last_idx = _find_movie_index(movies, last_id)
        if last_idx is not None:
            new_offset = last_idx + 1
            if new_offset != offset:
                _bump(stats, "javbus_cursor_realigned")
            return new_offset
        _bump(stats, "javbus_cursor_anchor_miss")
    return offset


def _code_norm(value: Any) -> str:
    return re.sub(r"[^A-Za-z0-9]", "", str(value or "")).upper()


async def fetch_work(source: dict[str, Any], code_key: str, *,
                     stats_out: dict[str, Any] | None = None) -> dict[str, Any]:
    """On-demand lookup of ONE work via the already-authorized JSON paths.

    Used only by the send fallback: search -> detail -> magnets.  Nothing is
    persisted here; the caller validates identity and stores rows idempotently
    under this source.  Returns ``{"ok": bool, "reason": str, "items": [...],
    "work": {...}|None}``.
    """
    origin = _origin(source)
    if int(source.get("external_api") or 0) == 1:
        auth = str(source.get("external_auth_status") or "")
        if auth == "revoked":
            return {"ok": False, "reason": "authorization_revoked", "items": [], "work": None}
        if auth and auth != "verified":
            return {"ok": False, "reason": "auth_fail", "items": [], "work": None}
    token = external_api._token()
    want = str(code_key or "").strip()
    if not want or not _ID_RE.match(want):
        return {"ok": False, "reason": "invalid_code", "items": [], "work": None}
    stats: dict[str, Any] = stats_out if stats_out is not None else {}
    try:
        data = await _get_json(
            f"{origin}/api/movies/search?page=1&magnet=all&keyword={quote(want, safe='')}",
            token=token, stage="search",
        )
        movies, _pager = _movie_list(data, 1, stats)
        match = next((m for m in movies if _code_norm(m["id"]) == _code_norm(want)), None)
        if match is None:
            return {"ok": False, "reason": "no_work", "items": [], "work": None}
        mid = str(match["id"])
        detail = await _get_json(
            f"{origin}/api/movies/{quote(mid, safe='')}", token=token, stage="detail",
        )
        if not isinstance(detail, dict) or str(detail.get("id") or "") != mid:
            return {"ok": False, "reason": "identity_mismatch", "items": [], "work": None}
        # Work metadata is valid on its own: the gid/uc magnet index is a
        # version-stage precondition (upstream allows null), not a reason to
        # discard an otherwise valid detail.  Keep the work and classify the
        # version stage separately.
        work = _work_meta(match, detail)
        gid = _text(detail.get("gid"), 120)
        uc = _text(detail.get("uc"), 120)
        if not gid or not uc:
            return {"ok": False, "reason": "detail_structure_unknown", "items": [], "work": work}
        magnets = await _get_json(
            f"{origin}/api/magnets/{quote(mid, safe='')}?gid={quote(gid, safe='')}&uc={quote(uc, safe='')}",
            token=token, stage="magnet",
        )
        if not isinstance(magnets, list) or len(magnets) > 200:
            return {"ok": False, "reason": "detail_structure_unknown", "items": [], "work": work}
        items: list[dict[str, Any]] = []
        seen: set[str] = set()
        for magnet in magnets[:MAX_MAGNETS_PER_WORK]:
            if not isinstance(magnet, dict):
                continue
            item = _work_item(match, detail, magnet, stats)
            if item is None or item["infohash"] in seen:
                continue
            seen.add(item["infohash"])
            if item["infohash"] not in work["hashes"]:
                work["hashes"].append(item["infohash"])
            items.append(item)
        if not items:
            return {"ok": False, "reason": "no_magnet", "items": [], "work": work}
        return {"ok": True, "reason": "", "items": items, "work": work}
    except cr.CollectorStop as exc:
        return {"ok": False, "reason": str(exc.reason or "unavailable"), "items": [], "work": None}


async def fetch(source: dict[str, Any], limit: int = 100, *, stats_out: dict[str, Any] | None = None) -> list[dict[str, Any]]:
    params = source.get("params") if isinstance(source.get("params"), dict) else {}
    origin = _origin(source)
    if int(source.get("external_api") or 0) == 1:
        auth = str(source.get("external_auth_status") or "")
        if auth == "revoked":
            raise cr.CollectorStop("authorization_revoked", stage="auth",
                                    message="正式源授权已撤销，禁止继续采集")
        if auth and auth != "verified":
            raise cr.CollectorStop("auth_fail", stage="auth",
                                    message="正式源授权尚未确认，禁止继续采集")
    token = external_api._token()
    max_pages = _int_param(params, "max_pages", 1, 1, MAX_PAGES)
    max_details = _int_param(params, "max_details", 12, 1, MAX_DETAILS)
    limit = max(1, int(limit))
    if stats_out is not None:
        for key in _STAT_KEYS:
            stats_out.setdefault(key, 0)
    key = _cursor_key(source, origin)
    fp = _cursor_fp(source, origin, max_pages, max_details, limit)
    page, offset, wraps, resume_anchor, resume_last_id = _load_cursor_state(key, fp, stats_out)
    if page > max_pages:
        page, offset = 1, 0
        resume_anchor, resume_last_id = "", ""
        _bump(stats_out, "javbus_cursor_reset")

    items: list[dict[str, Any]] = []
    works: list[dict[str, Any]] = []
    work_by_key: dict[str, dict[str, Any]] = {}
    seen_codes: set[str] = set()
    seen_hashes: set[str] = set()
    details = 0
    pages_read = 0
    next_page, next_offset, next_wraps = page, offset, wraps
    stop_round = False
    last_page = 0
    last_movies: list[dict[str, Any]] | None = None
    wrapped = False

    while (page <= max_pages and pages_read < max_pages and details < max_details
           and len(items) < limit and not stop_round):
        _bump(stats_out, "javbus_lists")
        _bump(stats_out, "javbus_pages_read")
        pages_read += 1
        data = await _get_json(f"{origin}/api/movies?page={page}&magnet=all", token=token, stage="list")
        movies, pager = _movie_list(data, page, stats_out)
        _bump(stats_out, "javbus_movies", len(movies))
        last_page = page
        last_movies = movies
        if pages_read == 1:
            start = _resolve_resume_offset(
                movies, offset, resume_anchor, resume_last_id, stats_out,
            )
        else:
            start = 0
        if start > len(movies):
            start = len(movies)
        idx = start
        next_offset = start
        while idx < len(movies) and details < max_details and len(items) < limit and not stop_round:
            movie = movies[idx]
            mid = movie["id"]
            if mid in seen_codes:
                idx += 1
                next_offset = idx
                continue
            seen_codes.add(mid)
            details += 1
            _bump(stats_out, "javbus_details_attempted")
            try:
                detail = await _get_json(
                    f"{origin}/api/movies/{quote(mid, safe='')}", token=token, stage="detail",
                )
                if not isinstance(detail, dict) or str(detail.get("id") or "") != mid:
                    raise cr.CollectorStop("identity_mismatch", stage="detail",
                                            message="JavBus API 详情身份与列表不一致")
                # Work metadata is valid even when the detail has no magnet
                # index (upstream gid/uc are nullable).  Persist the work
                # first; the version stage is settled separately below.
                work = _work_meta(movie, detail)
                _bump(stats_out, "javbus_details_ok")
                if work["work_key"]:
                    existing = work_by_key.get(work["work_key"])
                    if existing is not None:
                        work = existing
                    else:
                        work_by_key[work["work_key"]] = work
                        works.append(work)
                gid = _text(detail.get("gid"), 120)
                uc = _text(detail.get("uc"), 120)
                if not gid or not uc:
                    # Valid work metadata, but this detail cannot be turned
                    # into versions: count it separately and move on.  Never
                    # guess an index, never fabricate a version.
                    _bump(stats_out, "javbus_versions_blocked")
                    idx += 1
                    next_offset = idx
                    continue
            except cr.CollectorStop as exc:
                _bump(stats_out, "javbus_details_failed")
                if exc.reason in cr.BLOCKING_REASONS or exc.reason == "identity_mismatch":
                    raise
                idx += 1
                next_offset = idx
                continue
            try:
                magnets = await _get_json(
                    f"{origin}/api/magnets/{quote(mid, safe='')}?gid={quote(gid, safe='')}&uc={quote(uc, safe='')}",
                    token=token, stage="magnet",
                )
                if not isinstance(magnets, list):
                    raise cr.CollectorStop("detail_structure_unknown", stage="magnet",
                                            message="JavBus API 磁力响应不是数组")
                if len(magnets) > 200:
                    raise cr.CollectorStop("detail_structure_unknown", stage="magnet",
                                            message="JavBus API 磁力条目超过上限")
                _bump(stats_out, "javbus_magnets", len(magnets))
                limit_hit = False
                for magnet in magnets[:MAX_MAGNETS_PER_WORK]:
                    if len(items) >= limit:
                        limit_hit = True
                        break
                    if not isinstance(magnet, dict):
                        _bump(stats_out, "javbus_magnets_rejected")
                        continue
                    item = _work_item(movie, detail, magnet, stats_out)
                    if item is None:
                        _bump(stats_out, "javbus_magnets_rejected")
                        continue
                    if item["infohash"] in seen_hashes:
                        continue
                    seen_hashes.add(item["infohash"])
                    if item["infohash"] not in work["hashes"]:
                        work["hashes"].append(item["infohash"])
                    items.append(item)
                    _bump(stats_out, "javbus_items")
                    _bump(stats_out, "javbus_seeders_unknown")
                if limit_hit:
                    # Limit reached in the middle of this work's magnets: keep the
                    # cursor on this work so the next round can finish it.
                    stop_round = True
                    break
                idx += 1
                next_offset = idx
            except cr.CollectorStop as exc:
                if exc.reason in cr.BLOCKING_REASONS or exc.reason == "identity_mismatch":
                    raise
                _bump(stats_out, "javbus_magnets_failed")
                # Do not advance past a failed magnet request; the next round
                # retries this work instead of silently skipping it.
                stop_round = True
                break
        if stop_round:
            break
        if details >= max_details or len(items) >= limit:
            break
        if not pager.get("hasNextPage") or page >= max_pages:
            next_page, next_offset, next_wraps = 1, 0, wraps + 1
            wrapped = True
            _bump(stats_out, "javbus_cursor_wrapped")
            break
        page += 1
        next_page, next_offset = page, 0

    anchor = ""
    last_id = ""
    if not wrapped and last_movies is not None and next_page == last_page:
        if 0 <= next_offset < len(last_movies):
            anchor = str(last_movies[next_offset].get("id") or "")
        if 0 < next_offset <= len(last_movies):
            last_id = str(last_movies[next_offset - 1].get("id") or "")
    stats_out = stats_out if stats_out is not None else {}
    stats_out["_javbus_cursor"] = _checkpoint(
        key, fp, next_page, next_offset, next_wraps, anchor=anchor, last_id=last_id,
    )
    stats_out["_javbus_works"] = works
    return items
