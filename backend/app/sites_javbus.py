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

import asyncio
import hashlib
import json
import re
import time
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import datetime
from typing import Any
from urllib.parse import quote
from zoneinfo import ZoneInfo

from . import collect_reasons as cr
from . import external_api, feedparse, safefetch, settings_store, workmeta

MAX_PAGES = 3
MAX_DETAILS = 30
# Upstream /api/magnets may return at most 200 rows; this is a response
# structure guard, not a per-work truncation.  Every valid row in the response
# is validated, deduplicated and traversable under the round budget.
MAX_MAGNETS_RESPONSE = 200
# Kept for the existing cursor fingerprint generation.  It no longer slices
# the magnet list; old v2 cursors remain readable with magnet defaults.
MAX_MAGNETS_PER_WORK = 20
MAGNET_ORDER_VERSION = 1
MAGNET_ORDER_NAME = "share_date_desc_unknown_last"
HEAD_PENDING_LIMIT = 500
RECHECK_LIMIT = 5000
SEEN_LIMIT = 5000
LANES = ("history", "head", "recheck")
MAX_BYTES = 256 * 1024
TIMEOUT = 12.0
MAX_PLAUSIBLE_SIZE = 1024 ** 4  # 1 TiB，超出视为不可信体积
CURSOR_VERSION = 2
_TZ = ZoneInfo("Asia/Shanghai")
_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{1,63}$")
_MAGNET_RE = re.compile(r"^magnet:\?xt=urn:btih:([0-9A-Za-z]{32,40})(?:&|$)", re.I)
_ISO_SHARE_CLOCK_RE = re.compile(
    r"^[0-9]{4}(?:-[0-9]{2}-[0-9]{2}|[0-9]{4}|-W[0-9]{2}(?:-[0-9])?|W[0-9]{2}[0-9]?)"
    r".(?P<clock>[0-9]{2}(?::?[0-9]{2}){0,2})(?=$|[.,+-]|[0-9][+-])",
    re.DOTALL,
)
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
    "javbus_magnets", "javbus_magnets_rejected", "javbus_magnets_duplicate",
    "javbus_magnets_failed", "javbus_magnets_too_many",
    "javbus_response_too_large", "javbus_timeouts", "javbus_items",
    "javbus_cursor_hit", "javbus_cursor_reset", "javbus_cursor_wrapped",
    "javbus_cursor_realigned", "javbus_cursor_anchor_miss",
    "javbus_cursor_save_failed",
    "javbus_magnet_realigned", "javbus_magnet_anchor_miss",
    "javbus_magnet_cursor_reset",
    "javbus_work_backoff", "javbus_backoff_skips", "javbus_recheck_rotations",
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


_ON_DEMAND_DEADLINE: ContextVar[float | None] = ContextVar(
    "javbus_on_demand_deadline", default=None
)


@contextmanager
def on_demand_deadline_at(deadline: float):
    """Bind one absolute monotonic deadline across all on-demand network stages."""
    token = _ON_DEMAND_DEADLINE.set(float(deadline))
    try:
        yield
    finally:
        _ON_DEMAND_DEADLINE.reset(token)


@contextmanager
def on_demand_deadline(seconds: float):
    """Relative convenience wrapper around the same absolute deadline."""
    with on_demand_deadline_at(time.monotonic() + max(0.0, float(seconds))):
        yield


def _record_fetch_failure(stats: dict[str, Any] | None, exc: BaseException) -> None:
    if not isinstance(exc, cr.CollectorStop) or getattr(exc, "_stats_recorded", False):
        return
    if exc.reason == "timeout":
        _bump(stats, "javbus_timeouts")
    elif exc.reason == "response_too_large":
        _bump(stats, "javbus_response_too_large")
    try:
        exc._stats_recorded = True  # type: ignore[attr-defined]
    except Exception:  # noqa: BLE001
        pass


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


async def _get_json(url: str, *, token: str, max_bytes: int = MAX_BYTES,
                    stage: str = "list", stats: dict[str, Any] | None = None) -> Any:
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
            err = cr.CollectorStop("timeout", stage=stage, message="JavBus API 请求超时")
            _record_fetch_failure(stats, err)
            raise err from exc
        if exc.code in ("network_error", "dns_error"):
            raise cr.CollectorStop("network_error", stage=stage, message="无法连接 JavBus API 源站") from exc
        if exc.code == "too_large":
            err = cr.CollectorStop("response_too_large", stage=stage,
                                   message="JavBus API 响应超过大小上限")
            _record_fetch_failure(stats, err)
            raise err from exc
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


def _magnets_url(origin: str, mid: str, gid: str, uc: str) -> str:
    """Explicit date-desc request; local validation still orders/filters rows.

    Upstream v2.1.6 defaults to size-desc and its date comparator is incomplete
    for missing values, so we ask for date order but never trust it as the only
    ordering or completeness guarantee.
    """
    return (
        f"{origin}/api/magnets/{quote(mid, safe='')}?gid={quote(gid, safe='')}"
        f"&uc={quote(uc, safe='')}&sortBy=date&sortOrder=desc"
    )


def _ordered_magnets(
    movie: dict[str, Any], detail: dict[str, Any], raw_magnets: list[Any],
    stats: dict[str, Any] | None = None,
) -> list[dict[str, Any]]:
    """Validate every row, deduplicate by infohash, then order for traversal.

    Ordering is deliberately local: provable shareDate newest first, unknown
    shareDate kept after known values in upstream order.  No row is dropped by
    a pre-validation top-N slice.
    """
    by_hash: dict[str, tuple[dict[str, Any], int]] = {}
    order: list[str] = []
    for index, raw in enumerate(raw_magnets):
        if not isinstance(raw, dict):
            _bump(stats, "javbus_magnets_rejected")
            continue
        item = _work_item(movie, detail, raw, stats)
        if item is None:
            _bump(stats, "javbus_magnets_rejected")
            continue
        h = item["infohash"]
        previous = by_hash.get(h)
        if previous is None:
            by_hash[h] = (item, index)
            order.append(h)
            continue
        _bump(stats, "javbus_magnets_duplicate")
        old, old_index = previous
        old_ts = int(old.get("source_published_at") or 0)
        new_ts = int(item.get("source_published_at") or 0)
        # Prefer the newest provable shareDate for the same hash; keep the
        # first row on ties/unknowns so traversal is deterministic.
        if (new_ts > 0 and old_ts == 0) or (new_ts > old_ts > 0):
            by_hash[h] = (item, old_index)
    unique = [by_hash[h] for h in order]
    unique.sort(key=lambda pair: (
        0 if int(pair[0].get("source_published_at") or 0) > 0 else 1,
        -int(pair[0].get("source_published_at") or 0),
        pair[1],
    ))
    return [item for item, _index in unique]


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
            ts = int(dt.timestamp())
        except (ValueError, OverflowError):
            continue
        _bump(stats, "javbus_time_ok")
        _bump(stats, f"javbus_time_{prec}")
        return ts, prec, "ok"
    iso = value[:-1] + "+00:00" if value.endswith(("Z", "z")) else value
    try:
        dt = datetime.fromisoformat(iso)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=_TZ)
        else:
            dt = dt.astimezone(_TZ)
        ts = int(dt.timestamp())
        # fromisoformat decides acceptance. The original clock fields carry
        # precision even when the seconds are zero or the offset has colons.
        match = _ISO_SHARE_CLOCK_RE.match(iso)
        prec = "day"
        if match:
            prec = "second" if len(match["clock"].replace(":", "")) == 6 else "minute"
        _bump(stats, "javbus_time_ok")
        _bump(stats, f"javbus_time_{prec}")
        return ts, prec, "ok"
    except (ValueError, OverflowError):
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


def _magnet_state_compatible(raw: Any) -> dict[str, Any]:
    if not isinstance(raw, dict):
        return {}
    try:
        version = int(raw.get("v") or 0)
    except (TypeError, ValueError):
        version = 0
    if version != MAGNET_ORDER_VERSION or str(raw.get("order") or "") != MAGNET_ORDER_NAME:
        return {}
    work_id = str(raw.get("work_id") or "")
    anchor = str(raw.get("anchor") or "")
    last_hash = str(raw.get("last_hash") or "")
    try:
        offset = max(0, int(raw.get("offset") or 0))
    except (TypeError, ValueError):
        offset = 0
    if not work_id:
        return {}
    done_raw = raw.get("done") if isinstance(raw.get("done"), list) else []
    done = [str(x) for x in done_raw if isinstance(x, str) and x][:400]
    return {"v": MAGNET_ORDER_VERSION, "order": MAGNET_ORDER_NAME,
            "work_id": work_id, "anchor": anchor,
            "last_hash": last_hash, "offset": offset,
            "done": done, "last_prefix": bool(raw.get("last_prefix"))}


def _backoff_compatible(raw: Any) -> dict[str, dict[str, Any]]:
    if not isinstance(raw, dict):
        return {}
    out: dict[str, dict[str, Any]] = {}
    for wid, entry in raw.items():
        if not isinstance(wid, str) or not wid or not isinstance(entry, dict):
            continue
        try:
            count = max(1, int(entry.get("count") or 1))
            until = max(0, int(entry.get("until") or 0))
        except (TypeError, ValueError):
            continue
        item: dict[str, Any] = {"count": count, "until": until}
        magnet = _magnet_state_compatible(entry.get("magnet"))
        if magnet:
            item["magnet"] = magnet
        out[wid[:64]] = item
        if len(out) >= 5000:
            break
    return out


def _load_cursor_full(
    key: str, fp: dict[str, Any], stats: dict[str, Any] | None
) -> dict[str, Any]:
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
        raw_magnet = raw.get("magnet")
        magnet = _magnet_state_compatible(raw_magnet)
        if raw_magnet and not magnet:
            _bump(stats, "javbus_magnet_cursor_reset")
        head = raw.get("head") if isinstance(raw.get("head"), dict) else {}
        recheck = raw.get("recheck") if isinstance(raw.get("recheck"), list) else []
        raw_recheck_magnet = raw.get("recheck_magnet")
        recheck_magnet = _magnet_state_compatible(raw_recheck_magnet)
        if raw_recheck_magnet and not recheck_magnet:
            _bump(stats, "javbus_magnet_cursor_reset")
        try:
            lane = max(0, int(raw.get("lane") or 0))
        except (TypeError, ValueError):
            lane = 0
        try:
            current_round = max(0, int(raw.get("round") or 0))
        except (TypeError, ValueError):
            current_round = 0
        backoff = _backoff_compatible(raw.get("backoff"))
        recheck_db_cursor = raw.get("recheck_db_cursor")
        recheck_db_cursor = recheck_db_cursor if isinstance(recheck_db_cursor, str) else ""
        seen = raw.get("seen") if isinstance(raw.get("seen"), list) else []
        _bump(stats, "javbus_cursor_hit")
        return {
            "page": page, "offset": offset, "wraps": max(0, wraps),
            "anchor": anchor, "last_id": last_id, "magnet": magnet,
            "head": dict(head), "recheck": [str(x) for x in recheck if isinstance(x, str) and x],
            "recheck_magnet": recheck_magnet, "lane": lane,
            "round": current_round, "backoff": backoff,
            "recheck_db_cursor": recheck_db_cursor,
            "seen": [str(x) for x in seen if isinstance(x, str) and x],
        }
    if raw is not None:
        _bump(stats, "javbus_cursor_reset")
    return {
        "page": 1, "offset": 0, "wraps": 0, "anchor": "", "last_id": "",
        "magnet": {}, "head": {}, "recheck": [], "recheck_magnet": {},
        "lane": 0, "round": 0, "backoff": {}, "recheck_db_cursor": "",
        "seen": [],
    }


def _load_cursor_state(
    key: str, fp: dict[str, Any], stats: dict[str, Any] | None
) -> tuple[int, int, int, str, str]:
    state = _load_cursor_full(key, fp, stats)
    return state["page"], state["offset"], state["wraps"], state["anchor"], state["last_id"]


def _load_cursor(key: str, fp: dict[str, Any], stats: dict[str, Any] | None) -> tuple[int, int, int]:
    state = _load_cursor_full(key, fp, stats)
    return state["page"], state["offset"], state["wraps"]


def _checkpoint(
    key: str, fp: dict[str, Any], page: int, offset: int, wraps: int,
    *, anchor: str = "", last_id: str = "",
    magnet: dict[str, Any] | None = None,
    head: dict[str, Any] | None = None,
    recheck: list[str] | None = None,
    recheck_magnet: dict[str, Any] | None = None,
    lane: int = 0,
    seen: list[str] | None = None,
    round: int = 0,
    backoff: dict[str, Any] | None = None,
    recheck_db_cursor: str = "",
) -> dict[str, Any]:
    out = {"key": key, "fp": fp, "page": int(page), "offset": int(offset),
           "wraps": int(wraps), "anchor": str(anchor or ""),
           "last_id": str(last_id or ""), "updated_at": int(time.time())}
    if magnet:
        out["magnet"] = magnet
    if head:
        out["head"] = head
    if recheck:
        out["recheck"] = list(recheck)
    if recheck_magnet:
        out["recheck_magnet"] = recheck_magnet
    if lane:
        out["lane"] = int(lane)
    if seen:
        out["seen"] = list(seen)
    if round:
        out["round"] = int(round)
    if backoff:
        out["backoff"] = backoff
    if recheck_db_cursor:
        out["recheck_db_cursor"] = str(recheck_db_cursor)
    return out


def commit_cursor(checkpoint: dict[str, Any] | None) -> bool:
    """Persist a cursor only after the feed transaction committed the items."""
    if not isinstance(checkpoint, dict) or not checkpoint.get("key"):
        return False
    key = str(checkpoint.get("key"))
    keys = ["fp", "page", "offset", "wraps", "anchor", "last_id", "updated_at"]
    for optional in ("magnet", "head", "recheck", "recheck_magnet", "lane", "seen",
                     "round", "backoff", "recheck_db_cursor"):
        if optional in checkpoint:
            keys.append(optional)
    value = {k: checkpoint.get(k) for k in keys}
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


def _find_magnet_index(items: list[dict[str, Any]], infohash: str) -> int | None:
    if not infohash:
        return None
    for idx, item in enumerate(items):
        if str(item.get("infohash") or "") == infohash:
            return idx
    return None


def _resolve_magnet_offset(
    items: list[dict[str, Any]], state: dict[str, Any],
    stats: dict[str, Any] | None,
) -> int:
    """Resume inside one work's ordered magnet list using stable infohashes.

    New head insertions move the saved next anchor; we resume at that anchor so
    old remaining magnets are never skipped.  If the anchor disappeared, fall
    back to last_hash + 1, then to the bounded positional offset.
    """
    if not items or not state:
        return 0
    try:
        offset = max(0, min(len(items), int(state.get("offset") or 0)))
    except (TypeError, ValueError):
        offset = 0
    anchor = str(state.get("anchor") or "")
    last_hash = str(state.get("last_hash") or "")
    if anchor:
        idx = _find_magnet_index(items, anchor)
        if idx is not None:
            if idx != offset:
                _bump(stats, "javbus_magnet_realigned")
            return idx
        _bump(stats, "javbus_magnet_anchor_miss")
        if last_hash:
            last_idx = _find_magnet_index(items, last_hash)
            if last_idx is not None:
                new_offset = min(len(items), last_idx + 1)
                if new_offset != offset:
                    _bump(stats, "javbus_magnet_realigned")
                return new_offset
    elif last_hash:
        last_idx = _find_magnet_index(items, last_hash)
        if last_idx is not None:
            new_offset = min(len(items), last_idx + 1)
            if new_offset != offset:
                _bump(stats, "javbus_magnet_realigned")
            return new_offset
        _bump(stats, "javbus_magnet_anchor_miss")
    return offset


def _code_norm(value: Any) -> str:
    return re.sub(r"[^A-Za-z0-9]", "", str(value or "")).upper()


def _new_magnet_state(work_id: str) -> dict[str, Any]:
    return {"v": MAGNET_ORDER_VERSION, "order": MAGNET_ORDER_NAME,
            "work_id": str(work_id), "anchor": "", "last_hash": "", "offset": 0,
            "done": [], "last_prefix": False}


def _known_source_work_ids(source: dict[str, Any]) -> list[str]:
    """Existing source-scoped works seed the persistent fair recheck queue."""
    sid = source.get("id")
    if sid in (None, ""):
        return []
    try:
        from . import db

        with db.session() as conn:
            rows = conn.execute(
                "SELECT work_id FROM source_works WHERE source_id=? "
                "ORDER BY COALESCE(attempt_at, observed_at, 0) ASC, work_id ASC",
                (int(sid),),
            ).fetchall()
        return [str(r["work_id"]) for r in rows if str(r["work_id"] or "")]
    except Exception:  # noqa: BLE001 - adapter remains usable without DB setup
        return []


def _next_source_work_id(
    source: dict[str, Any], cursor: str, exclude: set[str],
) -> tuple[str, str]:
    """Bounded keyset rotation over source_works for a full recheck queue."""
    sid = source.get("id")
    if sid in (None, ""):
        return "", cursor
    try:
        from . import db

        cur = str(cursor or "")
        wrapped = False
        with db.session() as conn:
            while True:
                rows = conn.execute(
                    "SELECT work_id FROM source_works WHERE source_id=? AND work_id > ? "
                    "ORDER BY work_id ASC LIMIT 1000",
                    (int(sid), cur),
                ).fetchall()
                if not rows:
                    if wrapped:
                        return "", cur
                    wrapped = True
                    cur = ""
                    continue
                for row in rows:
                    wid = str(row["work_id"] or "")
                    if not wid:
                        continue
                    cur = wid
                    if wid not in exclude:
                        return wid, cur
                if len(rows) < 1000:
                    if wrapped:
                        return "", cur
                    wrapped = True
                    cur = ""
    except Exception:  # noqa: BLE001 - old DB / test setup without source_works
        return "", cursor
    return "", cursor


def _persisted_source_hashes(source_id: Any, hashes: list[str]) -> set[str]:
    """Read source-scoped persisted hashes for a bounded magnet response."""
    if source_id in (None, ""):
        return set()
    clean = list(dict.fromkeys(str(h or "").lower() for h in hashes if h))
    if not clean:
        return set()
    try:
        from . import db

        found: set[str] = set()
        with db.session() as conn:
            for start in range(0, len(clean), 200):
                chunk = clean[start:start + 200]
                marks = ",".join("?" for _ in chunk)
                rows = conn.execute(
                    f"SELECT infohash FROM source_items WHERE source_id=? "
                    f"AND infohash IN ({marks})",
                    (int(source_id), *chunk),
                ).fetchall()
                found.update(str(r["infohash"]).lower() for r in rows)
        return found
    except Exception:  # noqa: BLE001 - adapter remains usable without DB setup
        return set()


async def _process_work(
    origin: str,
    token: str,
    movie: dict[str, Any],
    *,
    active_magnet: dict[str, Any],
    stats: dict[str, Any] | None,
    limit: int,
    items: list[dict[str, Any]],
    seen_hashes: set[str],
    works: list[dict[str, Any]],
    work_by_key: dict[str, dict[str, Any]],
    detail_only: bool = False,
    source_id: int | None = None,
) -> dict[str, Any]:
    """Detail + ordered magnets for one work; never advances caller cursors."""
    mid = str(movie["id"])
    _bump(stats, "javbus_details_attempted")
    try:
        detail = await _get_json(
            f"{origin}/api/movies/{quote(mid, safe='')}", token=token,
            stage="detail", stats=stats,
        )
        if not isinstance(detail, dict) or str(detail.get("id") or "") != mid:
            raise cr.CollectorStop("identity_mismatch", stage="detail",
                                    message="JavBus API 详情身份与列表不一致")
        effective = movie
        if detail_only or not _text(movie.get("title"), 1000):
            # Head/recheck lanes fetch by ID without a list row.  Never mark
            # list_tags empty from missing list data; missing is non-authoritative.
            effective = {
                **movie,
                "title": _text(detail.get("title"), 1000),
                "date": _text(detail.get("date"), 32),
                "tags": [],
                "tags_known": False,
                "img": _text(detail.get("img"), 500),
            }
        work = _work_meta(effective, detail)
        _bump(stats, "javbus_details_ok")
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
            _bump(stats, "javbus_versions_blocked")
            return {"status": "blocked", "work": work}
    except cr.CollectorStop as exc:
        _record_fetch_failure(stats, exc)
        _bump(stats, "javbus_details_failed")
        cr.add_reason(stats, exc.reason, 1)
        if exc.reason in cr.BLOCKING_REASONS or exc.reason == "identity_mismatch":
            raise
        return {"status": "detail_failed", "reason": exc.reason}

    try:
        magnets = await _get_json(
            _magnets_url(origin, mid, gid, uc), token=token,
            stage="magnet", stats=stats,
        )
        if not isinstance(magnets, list):
            raise cr.CollectorStop("detail_structure_unknown", stage="magnet",
                                    message="JavBus API 磁力响应不是数组")
        if len(magnets) > MAX_MAGNETS_RESPONSE:
            _bump(stats, "javbus_magnets_too_many")
            raise cr.CollectorStop("response_too_many", stage="magnet",
                                    message="JavBus API 磁力条目超过上限")
        _bump(stats, "javbus_magnets", len(magnets))
        ordered = _ordered_magnets(effective, detail, magnets, stats)
        state = _magnet_state_compatible(active_magnet) if active_magnet else {}
        start = _resolve_magnet_offset(ordered, state, stats) if state else 0
        if start > len(ordered):
            start = len(ordered)
        done = set(state.get("done") or [])
        persisted = _persisted_source_hashes(
            source_id, [str(it.get("infohash") or "") for it in ordered]
        )
        prefix_known = persisted | seen_hashes | done
        prefix_indices = [
            idx for idx in range(0, start)
            if ordered[idx]["infohash"] not in prefix_known
        ]
        old_indices = [
            idx for idx in range(start, len(ordered))
            if ordered[idx]["infohash"] not in done
        ]
        last_prefix = bool(state.get("last_prefix"))
        phases = (
            (("old", old_indices), ("prefix", prefix_indices))
            if last_prefix
            else (("prefix", prefix_indices), ("old", old_indices))
        )
        next_old_idx = start
        last_old_hash = str(state.get("last_hash") or "")
        last_phase = "old"
        processed_any = False
        stopped = False
        for phase_name, indices in phases:
            for idx in indices:
                if len(items) >= limit:
                    stopped = True
                    break
                item = ordered[idx]
                h = item["infohash"]
                if h in done:
                    if phase_name == "old":
                        next_old_idx = max(next_old_idx, idx + 1)
                    continue
                if phase_name == "prefix" and (h in persisted or h in seen_hashes):
                    done.add(h)
                    continue
                if h in seen_hashes:
                    done.add(h)
                    if phase_name == "old":
                        next_old_idx = max(next_old_idx, idx + 1)
                        last_old_hash = h
                    continue
                seen_hashes.add(h)
                done.add(h)
                if h not in work["hashes"]:
                    work["hashes"].append(h)
                items.append(item)
                _bump(stats, "javbus_items")
                _bump(stats, "javbus_seeders_unknown")
                processed_any = True
                last_phase = phase_name
                if phase_name == "old":
                    next_old_idx = max(next_old_idx, idx + 1)
                    last_old_hash = h
                if len(items) >= limit:
                    stopped = True
                    break
            if stopped:
                break
        while (next_old_idx < len(ordered)
               and ordered[next_old_idx]["infohash"] in done):
            next_old_idx += 1
        remaining_old = [
            idx for idx in range(next_old_idx, len(ordered))
            if ordered[idx]["infohash"] not in done
        ]
        remaining_prefix = [
            idx for idx in range(0, start)
            if ordered[idx]["infohash"] not in done
            and ordered[idx]["infohash"] not in persisted
            and ordered[idx]["infohash"] not in seen_hashes
        ]
        if not remaining_old and not remaining_prefix:
            return {"status": "ok", "work": work}
        next_old_idx = remaining_old[0] if remaining_old else len(ordered)
        if remaining_old:
            anchor = str(ordered[next_old_idx].get("infohash") or "")
            offset = next_old_idx
        else:
            anchor = ""
            offset = len(ordered)
        done_list = [
            ordered[idx]["infohash"] for idx in range(len(ordered))
            if ordered[idx]["infohash"] in done
        ]
        return {
            "status": "mid_magnet",
            "magnet": {
                "v": MAGNET_ORDER_VERSION,
                "order": MAGNET_ORDER_NAME,
                "work_id": mid,
                "anchor": anchor,
                "last_hash": last_old_hash,
                "offset": offset,
                "done": done_list,
                "last_prefix": (last_phase == "prefix") if processed_any else last_prefix,
            },
            "work": work,
        }
    except cr.CollectorStop as exc:
        _record_fetch_failure(stats, exc)
        if exc.reason in cr.BLOCKING_REASONS or exc.reason == "identity_mismatch":
            raise
        _bump(stats, "javbus_magnets_failed")
        cr.add_reason(stats, exc.reason, 1)
        return {
            "status": "magnet_failed",
            "reason": exc.reason,
            "magnet": _magnet_state_compatible(active_magnet) if active_magnet else {},
            "work": work,
        }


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

    async def _stage_json(url: str, stage: str):
        deadline = _ON_DEMAND_DEADLINE.get()
        if deadline is not None:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise asyncio.TimeoutError
            return await asyncio.wait_for(
                _get_json(url, token=token, stage=stage, stats=stats),
                timeout=remaining,
            )
        return await _get_json(url, token=token, stage=stage, stats=stats)

    try:
        data = await _stage_json(
            f"{origin}/api/movies/search?page=1&magnet=all&keyword={quote(want, safe='')}",
            "search",
        )
        movies, _pager = _movie_list(data, 1, stats)
        match = next((m for m in movies if _code_norm(m["id"]) == _code_norm(want)), None)
        if match is None:
            return {"ok": False, "reason": "no_work", "items": [], "work": None}
        mid = str(match["id"])
        detail = await _stage_json(
            f"{origin}/api/movies/{quote(mid, safe='')}", "detail",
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
    except asyncio.TimeoutError:
        _bump(stats, "javbus_timeouts")
        return {"ok": False, "reason": "timeout", "items": [], "work": None}
    except cr.CollectorStop as exc:
        _record_fetch_failure(stats, exc)
        return {"ok": False, "reason": str(exc.reason or "unavailable"),
                "items": [], "work": None}
    try:
        magnets = await _stage_json(
            _magnets_url(origin, mid, gid, uc), "magnet",
        )
    except asyncio.TimeoutError:
        _bump(stats, "javbus_timeouts")
        return {"ok": False, "reason": "timeout", "items": [], "work": work}
    except cr.CollectorStop as exc:
        # Detail/work metadata was already parsed; preserve it for metadata-only
        # fallback persistence even when the magnet stage overflows/times out.
        _record_fetch_failure(stats, exc)
        return {"ok": False, "reason": str(exc.reason or "unavailable"),
                "items": [], "work": work}
    if not isinstance(magnets, list):
        return {"ok": False, "reason": "detail_structure_unknown", "items": [], "work": work}
    if len(magnets) > MAX_MAGNETS_RESPONSE:
        if stats_out is not None:
            _bump(stats, "javbus_magnets_too_many")
        return {"ok": False, "reason": "response_too_many", "items": [], "work": work}
    if stats_out is not None:
        _bump(stats, "javbus_magnets", len(magnets))
    items = _ordered_magnets(match, detail, magnets, stats)
    for item in items:
        if item["infohash"] not in work["hashes"]:
            work["hashes"].append(item["infohash"])
    if not items:
        return {"ok": False, "reason": "no_magnet", "items": [], "work": work}
    return {"ok": True, "reason": "", "items": items, "work": work}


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
    state = _load_cursor_full(key, fp, stats_out)
    page, offset, wraps = state["page"], state["offset"], state["wraps"]
    resume_anchor, resume_last_id = state["anchor"], state["last_id"]
    resume_magnet = state.get("magnet") or {}
    current_round = int(state.get("round") or 0)
    backoff = {str(k): dict(v) for k, v in (state.get("backoff") or {}).items()
               if isinstance(v, dict)}
    recheck_db_cursor = str(state.get("recheck_db_cursor") or "")
    if page > max_pages:
        page, offset = 1, 0
        resume_anchor, resume_last_id = "", ""
        resume_magnet = {}
        _bump(stats_out, "javbus_cursor_reset")
    initial_page, initial_offset = page, offset
    initial_anchor, initial_last_id = resume_anchor, resume_last_id

    head_raw = state.get("head") if isinstance(state.get("head"), dict) else {}
    head_pending = [str(x) for x in (head_raw.get("pending") or [])
                    if isinstance(x, str) and x]
    head_meta_raw = head_raw.get("meta") if isinstance(head_raw.get("meta"), dict) else {}
    head_meta: dict[str, dict[str, Any]] = {}
    for wid, meta in head_meta_raw.items():
        if not isinstance(wid, str) or not wid or not isinstance(meta, dict):
            continue
        tags = meta.get("tags") if isinstance(meta.get("tags"), list) else []
        head_meta[wid] = {
            "title": _text(meta.get("title"), 1000),
            "date": _text(meta.get("date"), 32),
            "tags": [str(t) for t in tags if isinstance(t, str) and t][:20],
            "tags_known": bool(meta.get("tags_known", True)),
            "tags_truncated": bool(meta.get("tags_truncated")),
        }
    head_active_raw = head_raw.get("active")
    head_active = (_magnet_state_compatible(head_active_raw)
                   if isinstance(head_active_raw, dict) else {})
    recheck = list(state.get("recheck") or [])
    recheck_magnet = state.get("recheck_magnet") or {}
    seen = list(state.get("seen") or [])
    seen_set = set(seen)
    lane = int(state.get("lane") or 0)
    head_pending_set = set(head_pending)
    recheck_set = set(recheck)

    def _head_list_meta(movie: dict[str, Any]) -> dict[str, Any]:
        tags = movie.get("tags") if isinstance(movie.get("tags"), list) else []
        return {
            "title": _text(movie.get("title"), 1000),
            "date": _text(movie.get("date"), 32),
            "tags": [str(t) for t in tags if isinstance(t, str) and t][:20],
            "tags_known": bool(movie.get("tags_known", True)),
            "tags_truncated": bool(movie.get("tags_truncated")),
        }

    def _head_movie(wid: str) -> tuple[dict[str, Any], bool]:
        meta = head_meta.get(wid)
        if meta is not None:
            return ({
                "id": wid,
                "title": str(meta.get("title") or ""),
                "date": str(meta.get("date") or ""),
                "tags": list(meta.get("tags") or []),
                "tags_known": bool(meta.get("tags_known", True)),
                "tags_truncated": bool(meta.get("tags_truncated")),
            }, False)
        return ({"id": wid, "title": "", "date": "", "tags": [],
                 "tags_known": False}, True)

    def enqueue_db_known_for_recheck() -> None:
        for wid in _known_source_work_ids(source):
            if wid and wid not in recheck_set and len(recheck) < RECHECK_LIMIT:
                recheck.append(wid)
                recheck_set.add(wid)

    def enqueue_recheck(wid: str) -> None:
        if not wid or wid in recheck_set or len(recheck) >= RECHECK_LIMIT:
            return
        recheck.append(wid)
        recheck_set.add(wid)

    def enqueue_all_seen_for_recheck() -> None:
        for wid in list(seen):
            if wid in seen_codes:
                continue
            enqueue_recheck(wid)

    def admit_db_work(exclude: set[str] | None = None) -> str:
        nonlocal recheck_db_cursor
        if len(recheck) >= RECHECK_LIMIT:
            return ""
        excl = set(recheck_set)
        excl |= {wid for wid in backoff if not backoff_due(wid)}
        if exclude:
            excl |= set(exclude)
        wid, new_cursor = _next_source_work_id(source, recheck_db_cursor, excl)
        if new_cursor:
            recheck_db_cursor = new_cursor
        if wid:
            recheck.append(wid)
            recheck_set.add(wid)
            _bump(stats_out, "javbus_recheck_rotations")
            return wid
        return ""

    def release_recheck_slot(wid: str) -> None:
        was_full = len(recheck) >= RECHECK_LIMIT
        if recheck and recheck[0] == wid:
            recheck.pop(0)
        elif wid in recheck:
            recheck.remove(wid)
        recheck_set.discard(wid)
        if was_full and admit_db_work(exclude={wid}):
            return
        recheck.append(wid)
        recheck_set.add(wid)

    def backoff_due(wid: str) -> bool:
        entry = backoff.get(wid)
        if not entry:
            return True
        return current_round >= int(entry.get("until") or 0)

    def backoff_magnet(wid: str) -> dict[str, Any]:
        entry = backoff.get(wid) or {}
        return _magnet_state_compatible(entry.get("magnet")) if entry.get("magnet") else {}

    def mark_backoff(wid: str, magnet_state: dict[str, Any] | None = None) -> None:
        old = backoff.get(wid) or {}
        try:
            count = int(old.get("count") or 0) + 1
        except (TypeError, ValueError):
            count = 1
        delay = min(1 << count, 8)
        entry: dict[str, Any] = {"count": count, "until": current_round + delay}
        state = _magnet_state_compatible(magnet_state) if magnet_state else {}
        if state:
            entry["magnet"] = state
        backoff[wid] = entry
        _bump(stats_out, "javbus_work_backoff")

    def clear_backoff(wid: str) -> None:
        backoff.pop(wid, None)

    if wraps > 0:
        enqueue_db_known_for_recheck()

    items: list[dict[str, Any]] = []
    works: list[dict[str, Any]] = []
    work_by_key: dict[str, dict[str, Any]] = {}
    seen_codes: set[str] = set()
    seen_hashes: set[str] = set()
    details = 0
    pages_read = 0
    next_page, next_offset, next_wraps = page, offset, wraps
    next_magnet = resume_magnet
    last_page = 0
    last_movies: list[dict[str, Any]] | None = None
    wrapped = False
    history_aligned = False
    page_cache: dict[int, tuple[list[dict[str, Any]], dict[str, Any]]] = {}

    def remember_seen(wid: str) -> None:
        if not wid or wid in seen_set:
            return
        seen_set.add(wid)
        seen.append(wid)
        while len(seen) > SEEN_LIMIT:
            old = seen.pop(0)
            seen_set.discard(old)

    async def get_list(page_no: int):
        nonlocal pages_read
        cached = page_cache.get(page_no)
        if cached is not None:
            return cached
        if pages_read >= max_pages:
            return None
        _bump(stats_out, "javbus_lists")
        _bump(stats_out, "javbus_pages_read")
        pages_read += 1
        try:
            data = await _get_json(
                f"{origin}/api/movies?page={page_no}&magnet=all", token=token,
                stage="list", stats=stats_out,
            )
        except cr.CollectorStop as exc:
            _record_fetch_failure(stats_out, exc)
            raise
        movies, pager = _movie_list(data, page_no, stats_out)
        _bump(stats_out, "javbus_movies", len(movies))
        page_cache[page_no] = (movies, pager)
        return movies, pager

    async def run_history(budget: int) -> None:
        nonlocal page, offset, wraps, resume_anchor, resume_last_id, resume_magnet
        nonlocal next_page, next_offset, next_wraps, next_magnet
        nonlocal last_page, last_movies, wrapped, details, history_aligned
        if (budget <= 0 or wrapped or details >= max_details or len(items) >= limit):
            return
        history_used = 0
        while (page <= max_pages and (page in page_cache or pages_read < max_pages)
               and details < max_details and len(items) < limit
               and history_used < budget and not wrapped):
            fetched = await get_list(page)
            if fetched is None:
                break
            movies, pager = fetched
            last_page = page
            last_movies = movies
            if not history_aligned:
                start = _resolve_resume_offset(
                    movies, offset, resume_anchor, resume_last_id, stats_out,
                )
                history_aligned = True
            else:
                start = next_offset if next_page == page else 0
            if start > len(movies):
                start = len(movies)
            idx = start
            next_page = page
            next_offset = idx
            stop_history = False
            while (idx < len(movies) and details < max_details
                   and len(items) < limit and history_used < budget):
                movie = movies[idx]
                mid = movie["id"]
                if mid in seen_codes:
                    idx += 1
                    next_offset = idx
                    continue
                if not backoff_due(mid):
                    _bump(stats_out, "javbus_backoff_skips")
                    idx += 1
                    next_offset = idx
                    continue
                active = (resume_magnet
                          if str(resume_magnet.get("work_id") or "") == mid
                          else backoff_magnet(mid))
                if mid in seen_set and not active:
                    idx += 1
                    next_offset = idx
                    continue
                seen_codes.add(mid)
                details += 1
                history_used += 1
                result = await _process_work(
                    origin, token, movie, active_magnet=active, stats=stats_out,
                    limit=limit, items=items, seen_hashes=seen_hashes,
                    works=works, work_by_key=work_by_key, detail_only=False,
                    source_id=source.get("id"),
                )
                status = result["status"]
                if status in ("ok", "blocked"):
                    remember_seen(mid)
                    clear_backoff(mid)
                    resume_magnet = {}
                    next_magnet = {}
                    idx += 1
                    next_offset = idx
                elif status == "mid_magnet":
                    next_magnet = result["magnet"]
                    resume_magnet = next_magnet
                    remember_seen(mid)
                    clear_backoff(mid)
                    stop_history = True
                    break
                else:  # detail_failed / magnet_failed
                    mark_backoff(mid, result.get("magnet") or active)
                    resume_magnet = {}
                    next_magnet = {}
                    enqueue_recheck(mid)
                    idx += 1
                    next_offset = idx
            if stop_history:
                break
            if details >= max_details or len(items) >= limit or history_used >= budget:
                break
            if not pager.get("hasNextPage") or page >= max_pages:
                next_page, next_offset, next_wraps = 1, 0, wraps + 1
                wrapped = True
                resume_magnet = {}
                next_magnet = {}
                _bump(stats_out, "javbus_cursor_wrapped")
                break
            page += 1
            next_page, next_offset = page, 0

    async def run_head(budget: int) -> None:
        nonlocal head_active, details
        if budget <= 0 or details >= max_details or len(items) >= limit:
            return
        # Discover newly inserted head rows from page 1 (cached if history read it).
        fetched = page_cache.get(1)
        if fetched is None and pages_read < max_pages:
            fetched = await get_list(1)
        if fetched is not None:
            movies = fetched[0]
            active_history_id = str(resume_magnet.get("work_id") or "")
            active_head_id = str(head_active.get("work_id") or "")
            boundary = len(movies)
            if initial_page == 1:
                if initial_anchor or initial_last_id:
                    idx = _find_movie_index(movies, initial_anchor) if initial_anchor else None
                    if idx is None and initial_last_id:
                        last_idx = _find_movie_index(movies, initial_last_id)
                        if last_idx is not None:
                            idx = last_idx + 1
                    if idx is None:
                        # Missing anchor is left to the history lane so its
                        # anchor_miss/positional fallback stays observable.
                        boundary = 0
                    else:
                        boundary = idx
                else:
                    boundary = max(0, min(len(movies), initial_offset))
            added_head = False
            for movie in movies[:boundary]:
                wid = str(movie.get("id") or "")
                if not wid or wid in seen_set or wid in seen_codes:
                    continue
                if wid in backoff:
                    continue
                if wid in (active_history_id, active_head_id):
                    continue
                if wid in head_pending_set:
                    continue
                if len(head_pending) >= HEAD_PENDING_LIMIT:
                    break
                head_pending.append(wid)
                head_pending_set.add(wid)
                head_meta[wid] = _head_list_meta(movie)
                added_head = True
            if added_head:
                _bump(stats_out, "javbus_cursor_realigned")
        head_used = 0
        attempts = 0
        max_attempts = len(head_pending) + int(budget) + 4
        while (head_used < budget and details < max_details
               and len(items) < limit and attempts < max_attempts):
            attempts += 1
            if head_active:
                wid = str(head_active.get("work_id") or "")
                if not wid:
                    head_active = {}
                    continue
                if wid in seen_codes:
                    break
                if not backoff_due(wid):
                    _bump(stats_out, "javbus_backoff_skips")
                    head_active = {}
                    if wid not in head_pending_set:
                        head_pending.append(wid)
                        head_pending_set.add(wid)
                    continue
                active_state = head_active or backoff_magnet(wid)
                seen_codes.add(wid)
                details += 1
                head_used += 1
                movie, detail_only = _head_movie(wid)
                result = await _process_work(
                    origin, token, movie, active_magnet=active_state, stats=stats_out,
                    limit=limit, items=items, seen_hashes=seen_hashes,
                    works=works, work_by_key=work_by_key, detail_only=detail_only,
                    source_id=source.get("id"),
                )
                status = result["status"]
                if status in ("ok", "blocked"):
                    remember_seen(wid)
                    clear_backoff(wid)
                    head_active = {}
                    head_meta.pop(wid, None)
                    continue
                if status == "mid_magnet":
                    head_active = result["magnet"]
                    remember_seen(wid)
                    clear_backoff(wid)
                    break
                mark_backoff(wid, result.get("magnet") or active_state)
                head_active = {}
                if wid not in head_pending_set:
                    head_pending.append(wid)
                    head_pending_set.add(wid)
                continue
            if not head_pending:
                break
            wid = head_pending.pop(0)
            head_pending_set.discard(wid)
            if wid in seen_codes:
                continue
            if wid in seen_set and wid not in backoff:
                continue
            if not backoff_due(wid):
                _bump(stats_out, "javbus_backoff_skips")
                head_pending.append(wid)
                head_pending_set.add(wid)
                continue
            seen_codes.add(wid)
            details += 1
            head_used += 1
            active_state = backoff_magnet(wid)
            movie, detail_only = _head_movie(wid)
            result = await _process_work(
                origin, token, movie, active_magnet=active_state, stats=stats_out,
                limit=limit, items=items, seen_hashes=seen_hashes,
                works=works, work_by_key=work_by_key, detail_only=detail_only,
                source_id=source.get("id"),
            )
            status = result["status"]
            if status in ("ok", "blocked"):
                remember_seen(wid)
                clear_backoff(wid)
                head_meta.pop(wid, None)
                continue
            if status == "mid_magnet":
                head_active = result["magnet"]
                remember_seen(wid)
                clear_backoff(wid)
                break
            mark_backoff(wid, result.get("magnet") or active_state)
            if wid not in head_pending_set:
                head_pending.append(wid)
                head_pending_set.add(wid)
            continue

    async def run_recheck(budget: int) -> None:
        nonlocal recheck_magnet, details
        if (budget <= 0 or not recheck or details >= max_details
                or len(items) >= limit):
            return
        used = 0
        attempts = 0
        max_attempts = len(recheck) + int(budget) + 2
        while (used < budget and details < max_details and len(items) < limit
               and recheck and attempts < max_attempts):
            attempts += 1
            wid = recheck[0]
            active_history_id = str(resume_magnet.get("work_id") or "")
            active_head_id = str(head_active.get("work_id") or "")
            if wid in seen_codes or wid in (active_history_id, active_head_id):
                if len(recheck) > 1:
                    recheck.append(recheck.pop(0))
                    continue
                break
            if not backoff_due(wid):
                _bump(stats_out, "javbus_backoff_skips")
                if len(recheck) > 1:
                    recheck.append(recheck.pop(0))
                    continue
                break
            active = (recheck_magnet
                      if str(recheck_magnet.get("work_id") or "") == wid
                      else backoff_magnet(wid))
            if not active and recheck_magnet:
                recheck_magnet = {}
            seen_codes.add(wid)
            details += 1
            used += 1
            movie = {"id": wid, "title": "", "date": "", "tags": [],
                     "tags_known": False}
            result = await _process_work(
                origin, token, movie, active_magnet=active, stats=stats_out,
                limit=limit, items=items, seen_hashes=seen_hashes,
                works=works, work_by_key=work_by_key, detail_only=True,
                source_id=source.get("id"),
            )
            status = result["status"]
            if status in ("ok", "blocked"):
                remember_seen(wid)
                clear_backoff(wid)
                recheck_magnet = {}
                release_recheck_slot(wid)
                continue
            if status == "mid_magnet":
                recheck_magnet = result["magnet"]
                remember_seen(wid)
                clear_backoff(wid)
                break
            mark_backoff(wid, result.get("magnet") or active)
            recheck_magnet = {}
            # Release the failed slot (when full, admit an outside healthy work
            # not currently in backoff); if no replacement exists, retain wid.
            release_recheck_slot(wid)
            continue

    lane_order = list(LANES[lane % 3:] + LANES[:lane % 3])
    if max_details >= 3:
        head_q = max(1, max_details // 5)
        recheck_q = max(1, max_details // 5)
        history_q = max(1, max_details - head_q - recheck_q)
        quotas = {"history": history_q, "head": head_q, "recheck": recheck_q}
    else:
        quotas = {name: 0 for name in LANES}
        for i in range(max_details):
            quotas[lane_order[i % 3]] += 1

    async def run_lane(name: str, budget: int) -> None:
        if name == "history":
            await run_history(budget)
        elif name == "head":
            await run_head(budget)
        else:
            await run_recheck(budget)

    for name in lane_order:
        if details >= max_details or len(items) >= limit:
            break
        q = int(quotas.get(name) or 0)
        if q > 0:
            await run_lane(name, q)
    # Use leftover detail budget on the same rotated order (e.g. head had no
    # new rows); every lane already had its own fair base slot first.
    for name in lane_order:
        if details >= max_details or len(items) >= limit:
            break
        rem = max_details - details
        if rem <= 0:
            break
        await run_lane(name, rem)
    if wrapped:
        enqueue_all_seen_for_recheck()
        enqueue_db_known_for_recheck()

    anchor = ""
    last_id = ""
    if wrapped:
        anchor, last_id = "", ""
    elif last_movies is not None and next_page == last_page:
        if 0 <= next_offset < len(last_movies):
            anchor = str(last_movies[next_offset].get("id") or "")
        if 0 < next_offset <= len(last_movies):
            last_id = str(last_movies[next_offset - 1].get("id") or "")
    else:
        anchor, last_id = resume_anchor, resume_last_id
    stats_out = stats_out if stats_out is not None else {}
    next_head = {}
    if head_pending or head_active:
        keep_ids = set(head_pending)
        active_head_id = str(head_active.get("work_id") or "")
        if active_head_id:
            keep_ids.add(active_head_id)
        meta_out = {wid: head_meta[wid] for wid in keep_ids if wid in head_meta}
        next_head = {"pending": list(head_pending),
                     "active": head_active if head_active else None}
        if meta_out:
            next_head["meta"] = meta_out
    stats_out["_javbus_cursor"] = _checkpoint(
        key, fp, next_page, next_offset, next_wraps, anchor=anchor, last_id=last_id,
        magnet=next_magnet or None,
        head=next_head or None,
        recheck=list(recheck) if recheck else None,
        recheck_magnet=recheck_magnet or None,
        lane=(lane + 1) % 3,
        seen=list(seen) if seen else None,
        round=current_round + 1,
        backoff=backoff or None,
        recheck_db_cursor=recheck_db_cursor,
    )
    stats_out["_javbus_works"] = works
    return items
