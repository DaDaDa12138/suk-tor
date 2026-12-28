from __future__ import annotations

import asyncio
import hashlib
import json
import time
from datetime import datetime
from typing import Any
from urllib.parse import quote
from zoneinfo import ZoneInfo

from fastapi import APIRouter, HTTPException, Query, Request, Response
from fastapi.responses import JSONResponse
from pydantic import BaseModel

from .. import auth, covers, db, detail, discovery, feed, gallery, identity, repo, repo_list, settings_store, sources, time_evidence, watchlist, workmeta
from .. import history as history_facts

router = APIRouter()

# Hash-level fields allowed to pass through from the global row in a source-scoped
# detail response. Source-page metadata (description, submitter, torrent page URL,
# gallery/samples) is NOT shared and is only returned for the owning source.
SOURCE_DETAIL_SHARED_FIELDS = frozenset({
    "infohash", "files", "files_json", "cover", "cover_url", "cover_path",
    "cover_status", "cover_w", "cover_h", "cover_hash", "downloaded",
    "download_status", "download_finished_at", "download_progress",
    "download_state", "exact_downloaded", "viewed_at", "viewed",
    "source_options", "source_relations", "source_relations_total",
    "source_relations_truncated",
})

# Source-page fields kept in the shared torrents row but only exposed on a
# source view when that source has write evidence for the field (or a legacy
# owner fallback when no provenance row exists at all).
SOURCE_DETAIL_SOURCE_FIELDS = {
    "desc_text": "",
    "submitter": None,
    "torrent_url": None,
    "gallery_json": None,
    "samples": None,
    "gallery_status": "idle",
    "gallery_at": None,
}
SOURCE_DETAIL_GALLERY_FIELDS = frozenset({
    "gallery_json", "gallery_status", "gallery_at",
})


def _apply_source_detail_fields(row: dict[str, Any], sid: int,
                                global_source_id: int) -> dict[str, Any]:
    """Overlay source-local detail fields without mutating the global row.

    ``files_json`` remains an explicitly hash-shared field: a source-local
    value wins when present, otherwise the shared global value passes through.
    """
    infohash = str(row.get("infohash") or "").lower()
    local: dict[str, Any] = {}
    seen: set[str] = set()
    with db.session() as conn:
        for r in conn.execute(
            "SELECT source_id, field, value FROM source_detail_fields WHERE infohash=?",
            (infohash,),
        ).fetchall():
            field = str(r["field"] or "")
            if not field:
                continue
            seen.add(field)
            if int(r["source_id"] or 0) == int(sid):
                local[field] = r["value"]
    for field, empty_value in SOURCE_DETAIL_SOURCE_FIELDS.items():
        if field in local:
            value = local[field]
            if field == "gallery_at":
                try:
                    value = int(value) if value not in (None, "") else None
                except (TypeError, ValueError):
                    value = None
            row[field] = value
        elif field in SOURCE_DETAIL_GALLERY_FIELDS:
            # Derived gallery images/status require recorded source generation
            # evidence; never fall back to an unattributed global gallery.
            row[field] = empty_value
        elif field in seen:
            row[field] = empty_value
        elif global_source_id != int(sid):
            row[field] = empty_value
    gallery_input = local.get("gallery_input") if "gallery_input" in local else None
    if row.get("gallery_status") in ("ok", "empty"):
        urls = gallery.source_urls(row.get("desc_text"), row.get("samples"))
        if gallery_input is None or gallery.input_key(urls) != gallery_input:
            row["gallery_json"] = None
            row["gallery_status"] = "idle" if urls else "empty"
            row["gallery_at"] = None
    if "files_json" in local:
        row["files_json"] = local["files_json"]
    if "detail_at" in local:
        try:
            row["detail_at"] = (
                int(local["detail_at"]) if local["detail_at"] not in (None, "") else None
            )
        except (TypeError, ValueError):
            row["detail_at"] = None
    return row


def _calendar_date(ts: Any, precision: Any, source: Any) -> tuple[str | None, str | None]:
    """Calendar date in the evidence's source timezone for day-precision time."""
    if not ts or str(precision or "") != "day":
        return None, None
    tz_name = time_evidence.source_timezone_name(source)
    return datetime.fromtimestamp(int(ts), tz=ZoneInfo(tz_name)).date().isoformat(), tz_name


def serialize(row: dict[str, Any]) -> dict[str, Any]:
    cover_ok = row.get("cover_status") == "ok"
    site_kind = row.get("site_kind")
    site_url = row.get("site_url")
    view_url = row.get("view_url") or site_url or ""
    if site_kind == "javdb" and not site_url:
        # 老数据没存本源详情页：至少不要把人带回 nyaa。
        # 有些标题解析不出番号（MURIKURI 这类），退到标题首词搜索。
        term = row.get("code") or row.get("code_key") or (str(row.get("title") or "").split() or [""])[0]
        if term:
            view_url = f"https://javdb.com/search?q={quote(term)}&f=all"
    source_view = row.get("site_first_at") is not None or "source_first_seen" in row
    if source_view:
        time_source = (row.get("site_time_source") if row.get("site_first_at") is not None else row.get("time_source")) or ""
        if row.get("site_first_at") is not None:
            s_published = row.get("site_posted_at")
            # JavBus shareDate is a source share time, not a torrent-level
            # posted timestamp; keep it in source_published_at only.
            t_posted = None if str(time_source).startswith("javbus") else row.get("site_posted_at")
        else:
            t_posted = row.get("torrent_posted_at")
            s_published = row.get("source_published_at")
        time_kind = (row.get("site_time_kind") if row.get("site_first_at") is not None else row.get("time_kind")) or ("source_published" if (t_posted or s_published) else "unknown")
        time_precision = (row.get("site_time_precision") if row.get("site_first_at") is not None else row.get("time_precision")) or ("second" if (t_posted or s_published) else "unknown")
        first_seen = int(row.get("site_first_at") if row.get("site_first_at") is not None else (row.get("source_first_seen") or 0))
        conflict = int((row.get("site_time_conflict") if row.get("site_first_at") is not None else row.get("time_conflict")) or 0)
    else:
        t_posted = row.get("torrent_posted_at")
        s_published = row.get("source_published_at")
        time_kind = row.get("time_kind") or ("source_published" if t_posted else "unknown")
        time_precision = row.get("time_precision") or ("second" if t_posted else "unknown")
        time_source = row.get("time_source") or ""
        first_seen = int(row.get("first_seen") or 0)
        conflict = int(row.get("time_conflict") or 0)
    # Incompatible trusted publish-time evidence is never exposed as trusted:
    # keep raw evidence/time_conflict for the UI, but no effective publish time.
    if conflict or time_kind != "source_published":
        if conflict:
            t_posted = None
            s_published = None
            time_kind = "unknown"
            time_precision = "unknown"
            time_source = time_source or "unknown"
    elif time_kind != "source_published":
        t_posted = None
        s_published = None
    if not t_posted:
        t_posted = None
    if not s_published:
        s_published = None
    effective_time = t_posted or s_published
    time_is_proxy = conflict or time_kind in ("first_seen", "unknown") or not effective_time
    time_date, time_tz = (
        _calendar_date(effective_time, time_precision, time_source)
        if not time_is_proxy else (None, None)
    )
    group_time_at = int(row.get("_g_time")) if row.get("_g_time") not in (None, -1) else None
    group_kind = row.get("_g_kind") if group_time_at is not None else None
    group_prec = row.get("_g_prec") if group_time_at is not None else None
    group_date = None
    group_tz = None
    if isinstance(group_prec, str) and group_prec.startswith("day@"):
        group_tz = group_prec[4:]
        group_prec = "day"
        if group_time_at is not None and group_kind == "source_published" and group_tz:
            group_date = datetime.fromtimestamp(group_time_at, tz=ZoneInfo(group_tz)).date().isoformat()
    raw_rank_current = row.get("site_rank_current")
    has_rank_evidence = (
        row.get("site_rank") is not None
        and row.get("site_rank_at") is not None
        and int(row.get("site_rank_at") or 0) > 0
    )
    if raw_rank_current is None or not has_rank_evidence:
        rank_current = False
        rank_state = "none"
    else:
        rank_current = bool(int(raw_rank_current))
        rank_state = "current" if rank_current else "historical"
    group_key = f"c:{row['code_key']}" if row.get("code_key") else f"h:{row['infohash']}"
    rating_votes_raw = row.get("rating_votes")
    try:
        rating_votes = None if rating_votes_raw is None or int(rating_votes_raw) < 0 else int(rating_votes_raw)
    except (TypeError, ValueError):
        rating_votes = None
    return {
        "infohash": row["infohash"],
        # Stable group identity used by the frontend's silent-refresh merge: a
        # representative hash change inside a code group must not duplicate or
        # jump the card.
        "group_key": group_key,
        "source_code_key": (row.get("site_source_code_key")
                            if row.get("site_first_at") is not None
                            else row.get("source_code_key")) or "",
        "work": row.get("work"),
        "projection_changed": bool(
            (row.get("site_source_code_key") if row.get("site_first_at") is not None else row.get("source_code_key"))
            and row.get("code_key")
            and (row.get("site_source_code_key") if row.get("site_first_at") is not None else row.get("source_code_key")) != row.get("code_key")
        ),
        # Folded time-sorted groups expose the exact group time used for ordering,
        # which version supplied it, and its semantic type. -1 is the SQL NULL sort
        # sentinel for "published time unknown" and must not be displayed as a time.
        "group_time_at": group_time_at,
        "group_time_hash": (row.get("_g_hash") if group_time_at is not None else None),
        "group_time_kind": group_kind,
        "group_time_precision": group_prec,
        "group_time_date": group_date,
        "group_time_tz": group_tz,
        "title": row.get("title") or row.get("site_title") or "",
        "title_zh": row.get("title_zh"),
        "title_zh_status": row.get("title_zh_status") or "pending",
        "title_original": row.get("title_original") or row.get("title") or row.get("site_title") or "",
        "translation_status": row.get("translation_status") or row.get("title_zh_status") or "pending",
        "translation_source_id": row.get("translation_source_id") or row.get("title_zh_source_id"),
        "translation_revision_valid": bool(row.get("translation_revision_valid")),
        "view_url": view_url,
        "size_bytes": row.get("size_bytes") or 0,
        "seeders": row.get("seeders") or 0,
        "leechers": row.get("leechers") or 0,
        "completed": row.get("completed") or 0,
        # false = source never reported peer counts (unknown), true = measured
        # or source-reported (including a real zero).
        "seeders_known": bool(row.get("seeders_known", 1)),
        "peers_at": row.get("peers_at") or 0,
        "published_at": row.get("published_at") or 0,
        # Explicit time dimensions. torrent_posted_at/source_published_at are only
        # real source timestamps (NULL = unknown); first_seen is our first sighting
        # and is never overwritten. release_date is the work's release date only.
        "torrent_posted_at": t_posted,
        "source_published_at": s_published,
        "time_kind": time_kind,
        "time_precision": time_precision,
        "time_source": time_source,
        "time_conflict": bool(conflict),
        "time_raw": str(row.get("time_raw") or ""),
        "time_date": time_date,
        "time_tz": time_tz,
        # Work release date only; never fall back to torrent upload/first-seen time.
        "release_date": row.get("site_release_at") or row.get("work_release_at") or 0,
        "time_is_proxy": time_is_proxy,
        "source_view": source_view,
        "global_first_seen_at": row.get("first_seen") or 0,
        "source_first_seen_at": row.get("site_first_at") if row.get("site_first_at") is not None else row.get("source_first_seen"),
        # Legacy compatibility: trusted publish time, else clearly-proxy first_seen.
        "posted_at": t_posted or s_published or first_seen or 0,
        # First sighting (global, or this source when a source filter/view is active).
        "first_seen": first_seen,
        "source_kind": site_kind or row.get("source_kind"),
        "source_options": row.get("source_options") or [],
        # 手动发送撞到死种后，后台已登记候补；卡片按钮显示「已登记」并禁用。
        "deferred": bool(row.get("deferred_waiting")),
        # 番号站列表页的位次与抓取时间：首页按它还原站点顺序，卡片用它算「更新多久前」
        "site_rank": row.get("site_rank"),
        "site_rank_at": row.get("site_rank_at"),
        **(
            {"site_rank_current": rank_current, "site_rank_state": rank_state}
            if source_view or row.get("site_rank_current") is not None else {}
        ),
        # 站点列表上写的发售日（JavDB 只有日期）。同一个种子常在 nyaa 先入库，
        # 那行的 published_at 是上传时刻；站点视图的「发行」要用这一列才跟站点一致。
        "site_release_at": row.get("site_release_at"),
        "category_id": row.get("category_id"),
        "category_name": row.get("category_name"),
        # 番号站自己的口径（有碼/無碼/歐美/FC2/動漫/榜單），跟 category_id 是两套体系
        "source_scope": row.get("source_scope"),
        "tags": [t for t in str(row.get("tags") or "").strip("|").split("|") if t],
        "maker": row.get("maker"),
        "trusted": bool(row.get("trusted")),
        "remake": bool(row.get("remake")),
        # 相对路径：子路径部署（<base href="/suk/">）时也能取到图
        "cover": f"covers/{row['infohash']}.webp?v={(row.get('cover_hash') or '')[:8]}" if cover_ok else None,
        "cover_status": row.get("cover_status") or "pending",
        "code": row.get("code"),
        "code_key": row.get("code_key"),
        # 版本级证据：磁力记录 id、HD / 字幕三态（1/0/NULL，NULL=来源没说过）
        "magnet_id": row.get("magnet_id") or "",
        "is_hd": row.get("is_hd"),
        "has_subtitle": row.get("has_subtitle"),
        # 同一份文件（同番号 + 同体积桶）的其它种子：详情页把它们收成「同尺寸 ×N」
        "payload_key": row.get("payload_key"),
        "payload_count": int(row.get("payload_count") or 1),
        "sibling_infohashes": row.get("sibling_infohashes") or [],
        "variants": int(row.get("variants") or 0),
        # JavDB 观众评分（按番号存一份，同一番号的所有版本共享）；没抓到就是 None
        "rating": row.get("rating"),
        "rating_votes": rating_votes,
        "rating_at": row.get("rating_at"),
        "rating_status": row.get("rating_status"),
        "rating_attempt_status": row.get("rating_attempt_status"),
        "rating_attempted_at": row.get("rating_attempted_at"),
        "rating_error": row.get("rating_error"),
        "rating_retry_after": row.get("rating_retry_after"),
        "rating_state": _rating_state(row),
        "downloaded": bool(row.get("downloaded")),
        # added / exists = 在 qBittorrent 里；completed = 下完了；removed = 加过但后来删了
        "download_status": row.get("download_status"),
        "download_finished_at": row.get("download_finished_at"),
        # qB 自动清理任务后，这是「到底下完没有」的唯一证据（0..1）
        "download_progress": float(row.get("download_progress") or 0) or None,
        # 同一番号的其它版本下过（4K 下过、720p 也会亮标）
        "code_downloaded": bool(row.get("code_downloaded")),
        # v2026-12-23r: exact-hash state is separate from same-code history.
        # `downloaded`/`code_downloaded` stay for old clients; new UI must use
        # download_state + same_code_history instead of one shared badge.
        "download_state": row.get("download_state") or "never",
        "exact_downloaded": bool(row.get("exact_downloaded")),
        "same_code_history": row.get("same_code_history") or {
            "exists": False, "count": 0, "current_hash_in_history": False,
            "last_at": 0, "ambiguous": False,
        },
        # v2026-12-23t: unified download-history facts (same verified identity
        # mapping as the list SQL predicates, versions modal and history API).
        "current_hash_seen": bool(row.get("current_hash_seen")),
        "current_hash_confirmed": bool(row.get("current_hash_confirmed")),
        "current_hash_completed": bool(row.get("current_hash_completed")),
        "current_hash_state": row.get("current_hash_state") or row.get("download_state") or "never",
        "work_history_exists": bool(row.get("work_history_exists")),
        "known_other_hash_count": int(row.get("known_other_hash_count") or 0),
        "ledger_only": bool(row.get("ledger_only")),
        "unknown_hash_history": bool(row.get("unknown_hash_history")),
        "ambiguous": bool(row.get("ambiguous")),
        # v2026-12-23r: bounded per-source relations for the card pill / selector.
        # v2026-12-23t: the true total and a truncation flag — the capped list
        # is never presented as the complete set of relations.
        "source_relations": row.get("source_relations") or [],
        "source_relations_total": int(row.get("source_relations_total") or 0),
        "source_relations_truncated": bool(row.get("source_relations_truncated")),
        # 番号维度台账的最终状态：completed / added / removed
        "code_status": row.get("code_status"),
        # JavDB 的预售条目：发行日期在未来，展示层标一下，别让人以为时间错了
        "upcoming": bool(row.get("published_at") and row["published_at"] > int(time.time()) + 86400),
        # 点开过详情页（首页可据此隐藏已浏览）
        "viewed": bool(row.get("viewed_at")),
        "cover_w": row.get("cover_w"),
        "cover_h": row.get("cover_h"),
        "source_id": row.get("source_id"),
        "evidence_source": row.get("evidence_source"),
        "evidence_rev": row.get("evidence_rev") or "",
        "size_conflict": bool(row.get("size_conflict")),
        "version_tags": row.get("version_tags") or "",
        "work_title": row.get("work_title") or "",
    }


def _rating_state(row: dict[str, Any]) -> str:
    """Derive one display state without conflating last valid score and last attempt.

    rated: a valid >0 score exists (even when the latest refresh failed).
    none: fetched and confirmed no score. unfetched: never attempted.
    rate_limited: latest attempt failed and a retry cooldown is still active.
    error/login: latest attempt failed without a valid score; never shown as 0.
    """
    try:
        score = float(row.get("rating") or 0)
    except (TypeError, ValueError):
        score = 0.0
    if score > 0:
        return "rated"
    attempt = str(row.get("rating_attempt_status") or "")
    try:
        retry_after = int(row.get("rating_retry_after") or 0)
    except (TypeError, ValueError):
        retry_after = 0
    if attempt in ("error", "login"):
        if retry_after > int(time.time()):
            return "rate_limited"
        return "login" if attempt == "login" else "error"
    if attempt == "missing" or str(row.get("rating_status") or "") == "missing":
        return "none"
    return "unfetched"


def _etag_for(body: bytes) -> str:
    """弱 ETag：同一个 JSON 得到同一个值，gzip 之后也算同一份内容。"""
    return 'W/"' + hashlib.md5(body).hexdigest()[:32] + '"'


def _etag_matches(header: str | None, etag: str) -> bool:
    if not header:
        return False
    header = header.strip()
    if header == "*":
        return True
    target = etag[2:] if etag.startswith("W/") else etag
    for part in header.split(","):
        part = part.strip()
        if part.startswith("W/"):
            part = part[2:]
        if part == target:
            return True
    return False


@router.get("/api/feed")
async def get_feed(
    request: Request,
    page: int = Query(1, ge=1),
    limit: int = Query(48, ge=1, le=200),
    q: str = "",
    sort: str = "date",
    category: str = "",
    scope: str = "",
    min_seeders: int = 0,
    cover: str = "any",
    min_size: int = Query(0, ge=0),
    max_size: int = Query(0, ge=0),
    code: str = "",
    source_id: int = 0,
    filter: str = "",
    days: int = Query(0, ge=0, le=365),
    tag: str = "",
    maker: str = "",
    min_rating: float = Query(0, ge=0, le=5),
    max_rating: float = Query(0, ge=0, le=5),
    unrated: bool = False,
    lang: str = "",
    hide_downloaded: bool = False,
    hide_exact_downloaded: bool = False,
    hide_code_history: bool = False,
    hide_viewed: bool = False,
    include_downloaded: bool = False,
    all_versions: bool = False,
    min_year: int = Query(0, ge=0, le=2100),
    cursor: str = "",
    hide_before: int = Query(0, ge=0),
    preferred: str = "",
    window_anchor: int = Query(0, ge=0),
    history: str = "",
    discover: str = "",
    watch: bool = False,
    work_prop: str = "",
    work_prop_mode: str = "all",
) -> Response:
    if work_prop_mode not in ("all", "any"):
        return JSONResponse(status_code=400, content={
            "ok": False, "code": "work_prop_invalid", "error": "invalid work_prop_mode", "detail": "invalid work_prop_mode",
        })
    work_prop = work_prop.strip()
    if work_prop:
        for token in [x.strip() for x in work_prop.split(",") if x.strip()]:
            role, sep, pid = token.partition(":")
            if not sep or role not in workmeta.PROPERTY_ROLES or not pid.strip():
                return JSONResponse(status_code=400, content={
                    "ok": False, "code": "work_prop_invalid", "error": "invalid work_prop", "detail": "invalid work_prop",
                })
    history = history if history in ("no_history", "same_code_new", "in_qb", "current", "other", "unknown", "not_current") else ""
    watch_user = (auth.current_user(request) or "local") if watch else ""
    watch_keys = watchlist.watch_codes(watch_user) if watch else None
    watch_rev = watchlist.watch_revision(watch_user) if watch else ""
    # Library-discovery mode: discovery time is torrents.first_seen / source_items.first_at,
    # never a source upload time. Invalid values fail loudly instead of silently widening.
    try:
        discover = discovery.normalize_discover(discover)
    except ValueError as exc:
        return JSONResponse(status_code=400, content={
            "ok": False, "code": "discover_invalid", "error": str(exc), "detail": str(exc),
        })
    discover_days = 0
    if discover:
        discover_days = max(1, min(int(days or 7), 30))
    query_days = discover_days if discover else int(days)
    qb_hashes: list[str] | None = None
    if history == "in_qb":
        from . import downloads as downloads_api

        qb_hashes, qb_error = await downloads_api.qb_readonly_snapshot()
        if qb_hashes is None:
            return JSONResponse(status_code=503, content={
                "ok": False, "code": "qb_unavailable",
                "error": "无法读取 qBittorrent 当前任务，不能确认「当前 qB 中」；列表保留上次结果，请稍后重试。",
                "detail": qb_error,
            })

    def _work() -> Response:
        with db.read_snapshot() as snap_conn:
            meta = db.snapshot_info(snap_conn)
            return _work_read(meta)

    def _work_read(meta: dict[str, int]) -> Response:
        # 番号站的源按「站点视图」（site_codes）筛：番号先被别的源收录，也要能在这里看到，
        # 否则首页永远缺一块，看起来就像「没有更新」。
        code_source_id = 0
        if source_id:
            from .. import sources as sources_mod

            src = sources_mod.get_source(source_id)
            if src and (src.get("kind") or "nyaa") == "javdb":
                code_source_id = source_id
        eff_sort = repo_list.normalize_sort(sort, code_source_id=code_source_id)
        sort_fallback = eff_sort != sort
        eff_anchor = 0
        if discover:
            eff_sort = "discovered"
            sort_fallback = False
        days = query_days
        if days > 0:
            eff_anchor = repo_list.cursor_anchor(cursor) or int(window_anchor or 0) or int(time.time())
        try:
            rows, total = repo.list_torrents(
                page=page, limit=limit, query=q.strip(), sort=eff_sort,
                    code_source_id=code_source_id,
                category=category, scope=scope, min_seeders=min_seeders, cover=cover,
                min_size=min_size, max_size=max_size, code=code.strip(), source_id=source_id,
                hide_downloaded=hide_downloaded,
                hide_exact_downloaded=hide_exact_downloaded,
                hide_code_history=hide_code_history,
                hide_viewed=hide_viewed,
                include_downloaded=include_downloaded,
                all_versions=all_versions,
                min_year=min_year,
                cursor=cursor,
                hide_before=hide_before,
                filter_id=filter if filter in ("0", "1", "2") else "",
                days=days,
                tag=tag.strip()[:40],
                maker=maker.strip()[:80],
                min_rating=min_rating,
                max_rating=max_rating,
                unrated=unrated,
                lang=lang if lang in ("zh", "src") else "",
                preferred=preferred if preferred in ("preferred", "excluded") else "",
                window_anchor=eff_anchor,
                history=history,
                qb_hashes=qb_hashes,
                discover=discover,
                watch_user=watch_user,
                watch_rev=watch_rev,
                work_prop=work_prop,
                work_prop_mode=work_prop_mode,
            )
        except repo_list.CursorInvalid as exc:
            return JSONResponse(status_code=400, content={"ok": False, "code": "cursor_invalid", "error": str(exc), "detail": str(exc)})
        # 游标：拿最后一条的排序键做下一页的起点。无限滚动用游标，不再用 page/offset，
        # 抓取插入新条目时也不会让后面的页重复或漏条。
        next_cursor = ""
        if rows and len(rows) >= limit:
            last = rows[-1]
            next_cursor = last.get("_cursor") or ""
        from .. import selector

        if source_id:
            rows = repo.apply_source_evidence(rows, source_id)
        opts_by_hash = selector.source_options(rows)
        code_keys = [r["code_key"] for r in rows if r.get("code_key")]
        if discover:
            _dd, _da, _ds = discovery.window(days, eff_anchor)
            versions_by_code = repo.versions_for_codes(
                code_keys, source_id=source_id or None, rel_start=_ds, rel_anchor=_da
            ) if code_keys else {}
        else:
            versions_by_code = repo.versions_for_codes(code_keys, source_id=source_id or None) if code_keys else {}
        if versions_by_code:
            _vrows = [v for vs in versions_by_code.values() for v in vs]
            if _vrows:
                history_facts.attach(_vrows)
        items = []
        pref_view = preferred if preferred in ("preferred", "excluded") else ""
        identities = identity.resolve_many(code_keys) if code_keys else {}
        for r in rows:
            r["source_options"] = opts_by_hash.get(str(r.get("infohash") or "").lower(), [])
            data = serialize(r)
            ident = identities.get(str(r.get("code_key") or ""))
            if ident:
                data["identity"] = ident
            versions = versions_by_code.get(r.get("code_key")) if r.get("code_key") else None
            data["version_count"] = len(versions) if versions else 1
            if all_versions:
                # 全版本模式展示的是当前 hash 自身属性：绝不把同番号另一 hash
                # 的推荐大小/做种/质量混进这张卡。
                data["recommended_version"] = None
                data["scoped_version_count"] = 0
                data["quality_label"] = selector.quality_of(r).get("label")
            elif versions:
                scoped = selector.scope_versions(
                    versions,
                    preferred=pref_view,
                    min_size=min_size,
                    max_size=max_size,
                    min_seeders=min_seeders,
                    category=category,
                    scope=scope,
                    tag=tag.strip()[:40],
                    maker=maker.strip()[:80],
                    query=q.strip(),
                    filter_id=filter if filter in ("0", "1", "2") else "",
                    days=days,
                    lang=lang if lang in ("zh", "src") else "",
                    sort=eff_sort,
                    source_id=source_id or None,
                    cover=cover,
                    min_rating=min_rating,
                    max_rating=max_rating,
                    unrated=unrated,
                    hide_downloaded=hide_downloaded,
                    hide_viewed=hide_viewed,
                    include_downloaded=include_downloaded,
                    hide_before=hide_before,
                    min_year=min_year,
                    code=code.strip(),
                    window_anchor=eff_anchor,
                    history=history,
                    qb_hashes=qb_hashes,
                    discover=discover,
                    watch_keys=watch_keys,
                )
                data["recommended_version"] = selector.static_best(scoped) if scoped else None
                data["scoped_version_count"] = len(scoped)
                if discover:
                    d_days, d_anchor, d_start = discovery.window(days, eff_anchor)
                    def _cnt(cat: str) -> int:
                        return sum(1 for v in versions if discovery.membership(
                            v, cat, d_start, d_anchor, source_view=bool(source_id),
                            source_enabled=bool(v.get("source_enabled")) if source_id else None,
                        ))
                    window_rows = [v for v in versions if discovery.membership(
                        v, "all", d_start, d_anchor, source_view=bool(source_id),
                        source_enabled=bool(v.get("source_enabled")) if source_id else None,
                    )]
                    events = [discovery.event_at(v, "all", d_start, d_anchor, source_view=bool(source_id)) for v in window_rows]
                    data["discover_summary"] = {
                        "window_count": len(window_rows),
                        "new_version_count": _cnt("new_version"),
                        "new_relation_count": _cnt("new_relation"),
                        "all_count": len(versions),
                        "latest_event_at": max(events) if events else 0,
                    }
            else:
                data["recommended_version"] = None
                data["scoped_version_count"] = 0
            items.append(data)
        payload = {
            "items": items,
            "total": total,
            "page": page,
            "pages": max(1, (total + limit - 1) // limit),
            "next_cursor": next_cursor,
            "sort_applied": eff_sort,
            "sort_fallback": sort_fallback,
            "window_anchor": eff_anchor,
            "history": history,
            "as_of": meta.get("as_of", 0),
            "data_version": meta.get("data_version", 0),
        }
        sig_payload = {
            "source_id": source_id, "q": q.strip(), "page": page, "limit": limit,
            "sort": eff_sort, "days": days, "window_anchor": eff_anchor,
            "preferred": preferred if preferred in ("preferred", "excluded") else "",
            "history": history, "discover": discover, "watch": watch,
            "include_downloaded": include_downloaded,
            "hide_downloaded": hide_downloaded, "hide_viewed": hide_viewed,
            "hide_exact_downloaded": hide_exact_downloaded,
            "hide_code_history": hide_code_history,
            "all_versions": all_versions, "code": code.strip(),
            "category": category, "scope": scope, "tag": tag.strip()[:40],
            "maker": maker.strip()[:80], "min_rating": min_rating,
            "max_rating": max_rating, "unrated": unrated,
            "lang": lang if lang in ("zh", "src") else "",
            "min_seeders": min_seeders, "cover": cover,
            "min_size": min_size, "max_size": max_size, "min_year": min_year,
            "filter": filter if filter in ("0", "1", "2") else "",
            "hide_before": hide_before, "cursor": cursor,
            "work_prop": work_prop, "work_prop_mode": work_prop_mode,
        }
        payload["query_signature"] = hashlib.sha256(
            json.dumps(sig_payload, sort_keys=True, ensure_ascii=False, default=str).encode("utf-8")
        ).hexdigest()[:16]
        if discover:
            counts = repo_list.discover_facets(
                days=days, anchor=eff_anchor, source_id=source_id, discover=discover,
                query=q.strip(), category=category, scope=scope,
                min_seeders=min_seeders, cover=cover, min_size=min_size, max_size=max_size,
                code=code.strip(), filter_id=filter if filter in ("0", "1", "2") else "",
                tag=tag.strip()[:40], maker=maker.strip()[:80], min_rating=min_rating,
                max_rating=max_rating, unrated=unrated, lang=lang if lang in ("zh", "src") else "",
                hide_downloaded=hide_downloaded, hide_viewed=hide_viewed,
                hide_exact_downloaded=hide_exact_downloaded,
                hide_code_history=hide_code_history,
                include_downloaded=include_downloaded, min_year=min_year,
                hide_before=hide_before, preferred=preferred if preferred in ("preferred", "excluded") else "",
                history=history, qb_hashes=qb_hashes, code_source_id=code_source_id,
                watch_user=watch_user, watch_rev=watch_rev,
                work_prop=work_prop, work_prop_mode=work_prop_mode,
            )
            payload["discover"] = {
                "category": discover,
                "label": discovery.DISCOVER_LABELS.get(discover, ""),
                "counts": counts,
            }
            payload["discover_anchor"] = eff_anchor
            payload["discover_days"] = days
        body = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        # as_of is the snapshot open time, not data identity; keep it out of the
        # ETag so unchanged reads still revalidate to 304.
        etag_payload = {k: v for k, v in payload.items() if k != "as_of"}
        etag = _etag_for(json.dumps(etag_payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8"))
        headers = {
            "ETag": etag,
            # 每次都回来问一句，但内容没变就只有 304 的头
            "Cache-Control": "no-cache",
        }
        if _etag_matches(request.headers.get("if-none-match"), etag):
            return Response(status_code=304, headers=headers)
        return Response(content=body, media_type="application/json", headers=headers)

    return await asyncio.to_thread(_work)


@router.get("/api/codes/{code_key}")
async def get_code(
    code_key: str,
    request: Request,
    source_id: int = 0,
    discover: str = "",
    days: int = 0,
    window_anchor: int = 0,
    sort: str = "date",
    q: str = "",
    category: str = "",
    scope: str = "",
    min_seeders: int = 0,
    cover: str = "any",
    min_size: int = Query(0, ge=0),
    max_size: int = Query(0, ge=0),
    filter: str = "",
    tag: str = "",
    maker: str = "",
    min_rating: float = Query(0, ge=0, le=5),
    max_rating: float = Query(0, ge=0, le=5),
    unrated: bool = False,
    lang: str = "",
    hide_downloaded: bool = False,
    hide_exact_downloaded: bool = False,
    hide_code_history: bool = False,
    hide_viewed: bool = False,
    include_downloaded: bool = False,
    min_year: int = Query(0, ge=0, le=2100),
    hide_before: int = Query(0, ge=0),
    preferred: str = "",
    history: str = "",
    watch: bool = False,
) -> dict[str, Any]:
    """版本工作台的三层明确范围：命中 / 发现窗口 / 全部已知。"""
    try:
        disc = discovery.normalize_discover(discover)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    history = history if history in ("no_history", "same_code_new", "in_qb", "current", "other", "unknown", "not_current") else ""
    pref_view = preferred if preferred in ("preferred", "excluded") else ""
    lang_view = lang if lang in ("zh", "src") else ""
    filter_view = filter if filter in ("0", "1", "2") else ""
    watch_user = (auth.current_user(request) or "local") if watch else ""
    watch_keys = watchlist.watch_codes(watch_user) if watch else None
    watch_rev = watchlist.watch_revision(watch_user) if watch else ""
    code_source_id = 0
    if source_id:
        from .. import sources as sources_mod
        src = sources_mod.get_source(source_id)
        if src and (src.get("kind") or "nyaa") == "javdb":
            code_source_id = source_id
    eff_sort = repo_list.normalize_sort(sort, code_source_id=code_source_id)
    if disc:
        eff_sort = "discovered"

    qb_hashes: list[str] | None = None
    if history == "in_qb":
        from . import downloads as downloads_api

        qb_hashes, qb_error = await downloads_api.qb_readonly_snapshot()
        if qb_hashes is None:
            return JSONResponse(status_code=503, content={
                "ok": False, "code": "qb_unavailable",
                "error": "无法读取 qBittorrent 当前任务，不能确认「当前 qB 中」；版本范围保留上次结果，请稍后重试。",
                "detail": qb_error,
            })

    def _work() -> dict[str, Any]:
        from ..numbering import normalize_query

        raw_key = code_key.strip().upper()
        key = raw_key
        resolved = identity.resolve_alias(code_key)
        identity_payload = identity.public_identity(resolved)
        alias_keys = list(resolved.get("keys") or [key])
        from .. import selector

        d_days, d_anchor, d_start = discovery.window(days or 7, window_anchor or int(time.time()))
        # Discovery windows use the same normalized days as discovery.window
        # (default 7 when omitted); non-discover mode keeps its existing range.
        eff_days = d_days if disc else max(0, min(int(days or 0), 365))
        # Ordinary (non-discover) time windows share the exact feed semantics:
        # server anchor, normalized sort, same filters and watch membership.
        eff_anchor = d_anchor if disc else (int(window_anchor or 0) or int(time.time()) if eff_days > 0 else 0)
        source_view = bool(source_id)
        rows = repo.versions(
            key, source_id=source_id or None,
            rel_start=d_start if disc else None,
            rel_anchor=d_anchor if disc else None,
            alias_keys=alias_keys,
        )
        if not rows:
            raise HTTPException(status_code=404, detail="code not found")
        rows = repo_list.attach_download_semantics(rows)
        rows = repo_list.attach_source_relations(rows, source_id=source_id or None)
        now = int(time.time())
        evaluated_all = selector.evaluate(rows, {}, now=now)
        opts_by_hash = selector.source_options(evaluated_all)
        scope_kwargs = dict(
            preferred=pref_view, min_size=min_size, max_size=max_size,
            min_seeders=min_seeders, category=category, scope=scope,
            tag=tag.strip()[:40], maker=maker.strip()[:80], query=q.strip(),
            filter_id=filter_view, days=eff_days, lang=lang_view,
            sort=eff_sort, source_id=source_id or None,
            now=now, cover=cover, min_rating=min_rating, max_rating=max_rating,
            unrated=unrated, hide_downloaded=hide_downloaded,
            hide_exact_downloaded=hide_exact_downloaded,
            hide_code_history=hide_code_history,
            hide_viewed=hide_viewed,
            include_downloaded=include_downloaded, hide_before=hide_before,
            min_year=min_year, code=key, code_keys=set(alias_keys), window_anchor=eff_anchor,
            history=history, qb_hashes=qb_hashes, discover=disc,
            watch_keys=watch_keys,
        )
        hit_rows = selector.scope_versions(evaluated_all, **scope_kwargs)
        if disc:
            window_rows = [
                row for row in evaluated_all
                if discovery.membership(
                    row, "all", d_start, d_anchor, source_view=source_view,
                    source_enabled=bool(row.get("source_enabled")) if source_view else None,
                )
            ]
        else:
            window_rows = []
        rec = selector.recommend(hit_rows, {}, now=now) if hit_rows else {}

        def _ser(row: dict[str, Any]) -> dict[str, Any]:
            row["source_options"] = opts_by_hash.get(str(row.get("infohash") or "").lower(), [])
            data = serialize(row)
            for field in (
                "quality_label", "quality_tier", "quality_evidence", "quality_confidence",
                "eligible", "sendable", "availability", "checked_at", "reasons", "reason_text",
                "recommended", "wait_candidate",
            ):
                data[field] = row.get(field)
            if disc:
                src_enabled = row.get("source_enabled") if source_view else None
                data["discovery_categories"] = [
                    cat for cat in discovery.DISCOVER_CATEGORIES if cat
                    if discovery.membership(
                        row, cat, d_start, d_anchor,
                        source_view=source_view,
                        source_enabled=bool(src_enabled) if source_view else None,
                    )
                ]
                data["discovered_at"] = discovery.event_at(
                    row, "all", d_start, d_anchor, source_view=source_view
                )
            return data

        items = [_ser(row) for row in hit_rows]
        all_items = [_ser(row) for row in evaluated_all]
        window_items = [_ser(row) for row in window_rows]
        payload: dict[str, Any] = {
            "code": rows[0].get("code") or key,
            "code_key": key,
            "identity": identity_payload,
            "source_id": source_id or None,
            "items": items,
            "hit_items": items,
            "window_items": window_items,
            "all_items": all_items,
            "hit_count": len(items),
            "window_count": len(window_items),
            "all_count": len(all_items),
            "recommended_hash": rec.get("recommended_hash"),
            "threshold": rec.get("threshold"),
            "probed": False,
            "scope": {
                "source_id": source_id or None,
                "discover": disc or None,
                "days": d_days if disc else (eff_days or None),
                "anchor": eff_anchor or None,
                "window_anchor": eff_anchor,
                "sort": eff_sort,
                "q": q.strip(), "category": category, "scope": scope,
                "min_seeders": min_seeders, "cover": cover,
                "min_size": min_size, "max_size": max_size,
                "filter": filter_view, "tag": tag.strip()[:40], "maker": maker.strip()[:80],
                "min_rating": min_rating, "max_rating": max_rating, "unrated": unrated,
                "lang": lang_view, "preferred": pref_view, "history": history,
                "watch": bool(watch), "watch_user": watch_user or None,
                "watch_rev": watch_rev or None,
                "hide_downloaded": hide_downloaded, "hide_viewed": hide_viewed,
                "include_downloaded": include_downloaded,
                "min_year": min_year, "hide_before": hide_before,
            },
        }
        if disc:
            payload["discover"] = {
                "category": disc, "days": d_days, "anchor": d_anchor, "since": d_start,
            }
        return payload

    return await asyncio.to_thread(_work)


@router.get("/api/torrents/{infohash}")
async def get_torrent(infohash: str, refresh: bool = False, source_id: int | None = None) -> dict[str, Any]:
    infohash = infohash.lower()
    validated_sid: int | None = None
    if source_id is not None:
        validated_sid = int(source_id)
        if validated_sid <= 0 or not sources.get_source(validated_sid):
            raise HTTPException(status_code=404, detail="source not found")
        with db.session() as conn:
            relation = conn.execute(
                "SELECT 1 FROM source_items WHERE source_id=? AND infohash=?",
                (validated_sid, infohash),
            ).fetchone()
        if relation is None:
            raise HTTPException(status_code=404, detail="source relation not found")
    row = await detail.fetch_detail(
        infohash, force=refresh, source_id=validated_sid,
    )
    if not row:
        raise HTTPException(status_code=404, detail="torrent not found")
    from .. import selector

    global_source_id = int(row.get("source_id") or 0)
    if validated_sid is not None:
        sid = validated_sid
        rows = repo.apply_source_evidence([dict(row)], sid)
        row = rows[0]
        rows = repo.apply_effective_titles(rows, source_id=sid)
        row = rows[0]
        display = str(row.get("code_key") or "")
        with db.session() as conn:
            if display:
                display_expr = db.source_display_sql("siv", "v")
                variants = conn.execute(
                    f"""SELECT COUNT(*) AS c FROM torrents v
                          JOIN source_items siv ON siv.infohash=v.infohash AND siv.source_id=?
                         WHERE COALESCE({display_expr}, 'h:' || v.infohash) = ?""",
                    (sid, display),
                ).fetchone()["c"]
            else:
                variants = 1
            if display:
                ledger = conn.execute(
                    "SELECT status FROM downloaded_codes WHERE code_key=? ORDER BY last_at DESC LIMIT 1",
                    (display,),
                ).fetchone()
            else:
                ledger = None
        row["variants"] = int(variants or 1)
        row["payload_key"] = repo.make_payload_key(display or None, infohash.lower(),
                                                   int(row.get("size_bytes") or 0))
        row["payload_count"] = 1
        row["sibling_infohashes"] = []
        row["code_downloaded"] = ledger is not None
        row["code_status"] = ledger["status"] if ledger else None
        row = repo_list.attach_download_semantics([row])[0]
        row = repo_list.attach_source_relations([row], source_id=sid)[0]
        row = _apply_source_detail_fields(row, sid, global_source_id)
    else:
        rows = repo.apply_effective_titles([row], source_id=row.get("source_id"))
        row = rows[0]
    data = serialize(row)
    data["source_options"] = selector.source_options([row]).get(str(row.get("infohash") or "").lower(), [])
    data.update(
        {
            "desc_text": row.get("desc_text") or "",
            "files": json.loads(row["files_json"]) if row.get("files_json") else [],
            "magnet": row.get("magnet"),
            "magnet_id": row.get("magnet_id") or "",
            "is_hd": row.get("is_hd"),
            "has_subtitle": row.get("has_subtitle"),
            "submitter": row.get("submitter"),
            "torrent_url": row.get("torrent_url"),
            "images": json.loads(row["gallery_json"]) if row.get("gallery_json") else [],
            "samples": json.loads(row["samples"]) if row.get("samples") else [],
            "gallery_status": row.get("gallery_status") or "idle",
        }
    )
    return data


@router.get("/api/torrents/{infohash}/relations")
async def get_torrent_relations(
    infohash: str,
    source_id: int | None = None,
    limit: int = 50,
    offset: int = 0,
) -> dict[str, Any]:
    """Bounded full source-relation list for one exact hash (read-only).

    The card payload keeps at most 8 entries; this endpoint is the explicit
    "查看全部关系" entry.  ``can_send`` is a static evidence pre-check, not a
    live seeder measurement.
    """
    return await asyncio.to_thread(
        repo_list.list_source_relations, infohash, source_id, limit=limit, offset=offset
    )


@router.post("/api/covers/retry")
async def retry_covers() -> dict[str, Any]:
    """把失败 / 没图的封面重新排队（图床换了策略、描述被作者补了图之后用得上）。"""
    count = covers.requeue_failed()
    return {"ok": True, "requeued": count}


@router.post("/api/torrents/{infohash}/gallery")
async def build_gallery(infohash: str, refresh: bool = False,
                        source_id: int | None = None) -> dict[str, Any]:
    """把描述里的图入队。前端点开详情后调用，抓完再轮询详情即可。"""
    infohash = infohash.lower()
    validated_sid: int | None = None
    if source_id is not None:
        validated_sid = int(source_id)
        if validated_sid <= 0 or not sources.get_source(validated_sid):
            raise HTTPException(status_code=404, detail="source not found")
        with db.session() as conn:
            relation = conn.execute(
                "SELECT 1 FROM source_items WHERE source_id=? AND infohash=?",
                (validated_sid, infohash),
            ).fetchone()
        if relation is None:
            raise HTTPException(status_code=404, detail="source relation not found")
    row = repo.get(infohash)
    if not row:
        raise HTTPException(status_code=404, detail="torrent not found")
    if not settings_store.get("gallery.enabled"):
        return {"ok": False, "status": "disabled"}
    if validated_sid is not None:
        state = gallery.source_gallery_state(infohash, validated_sid)
        if not refresh and state["status"] in ("ok", "empty"):
            return {"ok": True, "status": state["status"]}
        if (not state["snapshot"].get("desc_text")
                and not state["snapshot"].get("samples")
                and not row.get("detail_at")):
            row = await detail.fetch_detail(infohash, force=False, source_id=validated_sid)
            if not row:
                raise HTTPException(status_code=404, detail="torrent not found")
        repo.set_gallery_status(infohash, "pending", source_id=validated_sid)
        queued = gallery.enqueue(infohash, validated_sid)
        return {"ok": True, "status": "pending", "queued": queued}
    if not refresh and row.get("gallery_status") in ("ok", "empty"):
        return {"ok": True, "status": row["gallery_status"]}
    if not row.get("desc_text"):
        # 详情还没抓过，先抓一次再入队
        row = await detail.fetch_detail(infohash, force=False)
        if not row:
            raise HTTPException(status_code=404, detail="torrent not found")
    repo.set_gallery_status(row["infohash"], "pending")
    queued = gallery.enqueue(row["infohash"])
    return {"ok": True, "status": "pending", "queued": queued}


@router.post("/api/torrents/{infohash}/viewed")
async def mark_viewed(infohash: str) -> dict[str, Any]:
    """前端点开详情页时调用：记成「已浏览」，供首页的隐藏已浏览使用。"""
    if not repo.get(infohash.lower()):
        raise HTTPException(status_code=404, detail="torrent not found")
    repo.mark_viewed(infohash)
    return {"ok": True}


class ReadUptoBody(BaseModel):
    """「已读至此」：把这一屏以上的种子一次性记成已浏览。

    传 infohash 列表而不是「截止到第几条」，是因为前端列表可能被折叠（同番号留一条）、
    被筛选过，位置对服务端没有意义；hash 是唯一能对上的东西。
    """

    hashes: list[str] = []
    purge_covers: bool = True


@router.post("/api/feed/read-upto")
async def read_upto(body: ReadUptoBody) -> dict[str, Any]:
    clean = [h.strip().lower() for h in body.hashes if h and len(h.strip()) == 40][:2000]
    if not clean:
        raise HTTPException(status_code=400, detail="hashes 不能为空")

    def _work() -> tuple[int, int, int]:
        viewed = repo.mark_viewed_many(clean)
        purged = 0
        freed = 0
        if body.purge_covers:
            # 封面是本机磁盘上的 webp，几百张就是几十 MB；既然不再显示，顺手删掉
            purged, freed = covers.purge(clean)
        return viewed, purged, freed

    viewed, purged, freed = await asyncio.to_thread(_work)
    return {"ok": True, "viewed": viewed, "purged": purged, "freed_bytes": freed}


@router.post("/api/torrents/{infohash}/refresh")
async def refresh_torrent(infohash: str) -> dict[str, Any]:
    row = await detail.fetch_detail(infohash.lower(), force=True)
    if not row:
        raise HTTPException(status_code=404, detail="torrent not found")
    covers.enqueue(row["infohash"])
    return {"ok": True}


@router.post("/api/refresh")
async def refresh_feed() -> dict[str, Any]:
    return await feed.refresh_all()
