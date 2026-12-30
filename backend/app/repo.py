from __future__ import annotations

import hashlib
import json
import logging
import re
import threading
import time
from datetime import datetime
from typing import Any, Iterable
from zoneinfo import ZoneInfo

from . import db, evidence, identity, time_evidence, workmeta
from .numbering import normalize_query, parse_code, payload_key as make_payload_key
# 这几条查询搬到了 repo_payload.py，这里再导出一次：`repo.versions(...)` 之类的
# 调用点（api/feed.py、covers.py、translate_worker.py、测试）一行都不用改。
# 折叠物化的重算入口挂在 db 上（迁移和后台循环共用同一份 SQL）
from .db import rebuild_primary  # noqa: E402,F401  （再导出：feed/maintenance 直接 repo.rebuild_primary）
from . import repo_list
from .repo_payload import (  # noqa: E402  （放在这里是为了让 import 顺序与旧文件一致）
    duplicate_codes,
    duplicate_summary,
    payload_key_of,
    payload_sibling_cover,
    payload_sibling_translation,
    payload_siblings,
)
# 同理：JavDB 观众评分的读写放在 repo_rating.py，调用点照旧写 repo.set_rating(...)
from .repo_rating import (  # noqa: E402
    codes_needing_rating,
    forget_rating,
    rating_of,
    rating_stats,
    ratings_for,
    set_rating,
    top_rated,
)

logger = logging.getLogger(__name__)

# 慢查询计数（>=100ms 记一次），给 /api/metrics 用
SLOW_QUERIES = 0
SLOW_QUERY_MS = 100.0
_SLOW_QUERY_LOCK = threading.Lock()
# 慢查询告警只接受已知排序标签与有限正整数，避免直接内部调用把任意输入写入日志。
_SLOW_LOG_MAX_PAGE = 1_000_000
_SLOW_LOG_MAX_LIMIT = 200
_SLOW_LOG_PLACEHOLDER = "?"


def _format_slow_query_fields(kwargs: dict[str, Any]) -> tuple[str, str, str]:
    sort = kwargs.get("sort", "date")
    if type(sort) is str and sort in repo_list.SORTS:
        sort_text = sort
    else:
        sort_text = _SLOW_LOG_PLACEHOLDER

    def _bounded_int(value: Any, low: int, high: int) -> str:
        if type(value) is not int or value < low or value > high:
            return _SLOW_LOG_PLACEHOLDER
        return str(value)

    page = _bounded_int(kwargs.get("page", 1), 1, _SLOW_LOG_MAX_PAGE)
    limit = _bounded_int(kwargs.get("limit", 48), 1, _SLOW_LOG_MAX_LIMIT)
    return sort_text, page, limit

# 只要在 qBittorrent 里存在过就算「下过」，包括后来被删掉的（removed）。
# 不然用户清理完硬盘，卡片上的「已添加」会全部消失，看起来像从来没下过。
DONE_STATUSES = ("added", "exists", "completed", "removed")


def title_hash(title: str) -> str:
    """标题指纹：标题被源站改写时，旧译文要作废重译。"""
    return hashlib.sha1(title.strip().encode("utf-8")).hexdigest()
_STATUS_SQL = "(" + ", ".join("'" + name + "'" for name in DONE_STATUSES) + ")"


def _tag_blob(tags: Any) -> str | None:
    """把标签列表存成 `|高清|字幕|`，方便用 LIKE '%|x|%' 精确匹配。"""
    if not tags:
        return None
    if isinstance(tags, str):
        tags = [t for t in tags.split("|") if t]
    cleaned = [str(t).strip() for t in tags if str(t).strip()]
    if not cleaned:
        return None
    return "|" + "|".join(dict.fromkeys(cleaned)) + "|"


def _samples_blob(value: Any) -> str | None:
    """剧照链接存成 JSON 字符串（JavDB 详情页的 tile-item 就是原图直链）。"""
    if not value:
        return None
    if isinstance(value, str):
        return value
    try:
        return json.dumps([str(v) for v in value if v], ensure_ascii=False)
    except TypeError:
        return None


def source_detail_snapshot(infohash: str, source_id: int) -> dict[str, Any]:
    """Resolve source-local detail inputs/fields without cross-source fallback.

    Returns the source's own field map plus seen fields from any source, and
    resolved desc/samples using the same legacy-owner fallback as source views.
    """
    with db.session() as conn:
        rows = conn.execute(
            "SELECT source_id, field, value FROM source_detail_fields WHERE infohash=?",
            (str(infohash),),
        ).fetchall()
        torrent = conn.execute(
            "SELECT source_id, desc_text, samples FROM torrents WHERE infohash=?",
            (str(infohash),),
        ).fetchone()
    local: dict[str, Any] = {}
    seen: set[str] = set()
    for r in rows:
        field = str(r["field"] or "")
        if not field:
            continue
        seen.add(field)
        if int(r["source_id"] or 0) == int(source_id):
            local[field] = r["value"]
    owner = int(torrent["source_id"] or 0) if torrent else 0

    def pick(field: str, default: Any) -> Any:
        if field in local:
            return local[field]
        if field in seen:
            return default
        if owner == int(source_id) and torrent is not None:
            if field == "desc_text":
                return torrent["desc_text"]
            if field == "samples":
                return torrent["samples"]
        return default

    desc = str(pick("desc_text", "") or "")
    raw_samples = pick("samples", None)
    samples: list[str] = []
    if raw_samples:
        if isinstance(raw_samples, str):
            try:
                raw_samples = json.loads(raw_samples)
            except (TypeError, ValueError):
                raw_samples = []
        if isinstance(raw_samples, list):
            samples = [str(u) for u in raw_samples if str(u).startswith("http")]
    return {
        "local": local,
        "seen": seen,
        "desc_text": desc,
        "samples": samples,
        "owner_source_id": owner,
    }


def _record_source_detail_fields(
    conn: Any, source_id: int | None, infohash: str,
    fields: dict[str, Any], now: int | None = None,
) -> None:
    """Record source-local write evidence for detail-page fields.

    Only the new provenance table is written; the shared torrents row and
    numbering/source-identity columns are untouched by this helper.
    """
    if not source_id or not fields:
        return
    at = int(now if now is not None else time.time())
    rows = [
        (
            int(source_id), str(infohash), str(field),
            None if value is None else str(value), at,
        )
        for field, value in fields.items()
    ]
    conn.executemany(
        """INSERT INTO source_detail_fields
               (source_id, infohash, field, value, updated_at)
           VALUES (?,?,?,?,?)
           ON CONFLICT(source_id, infohash, field) DO UPDATE SET
               value=excluded.value, updated_at=excluded.updated_at""",
        rows,
    )


def _refresh_primary(conn, keys: Iterable[str]) -> None:
    """只重算这几个番号的「留哪一条」，供 upsert 后立刻生效。

    全表重算 1.4 万行要 150ms，放在每个源入库后跑会拖慢轮询；
    而一批新条目通常只涉及几十个番号，按 key 过滤基本是毫秒级。
    """
    keys = [k for k in dict.fromkeys(keys) if k]
    if not keys:
        return
    marks = ",".join("?" * len(keys))
    conn.execute(f"UPDATE torrents SET is_primary = 0 WHERE primary_key IN ({marks})", keys)
    conn.execute(
        f"""UPDATE torrents SET is_primary = 1 WHERE rowid IN (
                SELECT rowid FROM (
                    SELECT rowid, ROW_NUMBER() OVER (
                        PARTITION BY primary_key
                        ORDER BY seeders DESC, size_bytes DESC, rowid) AS rn
                      FROM torrents WHERE primary_key IN ({marks}))
                 WHERE rn = 1)""",
        keys,
    )


def _sort_added(item: dict[str, Any], now: int) -> int:
    """「最新入库」的排序键：站点位次时间 > 首次见到 > 发布时刻。

    与 db._migrate 里的 COALESCE(site_rank_at, first_seen, published_at) 等价，
    改成真实列是为了能建索引（表达式排序 1.9 秒，索引后 0.0 秒）。
    """
    rank_at = item.get("site_rank_at")
    return int(rank_at or now or item.get("published_at") or 0)


_JD_SCOPES = ("ranking", "censored", "uncensored", "western", "fc2", "anime")
_TIME_RAW_LIMIT = 500
_METADATA_GENERATION = 0


def metadata_generation() -> int:
    """In-process generation for metadata-derived caches (facets etc.)."""
    return _METADATA_GENERATION


def _bump_metadata_generation() -> None:
    global _METADATA_GENERATION
    _METADATA_GENERATION += 1


def _combine_time_raw(*values: Any) -> str:
    """Deterministic de-duplicated raw evidence list (never grows on rescans)."""
    parts: list[str] = []
    for value in values:
        for piece in str(value or "").split("|"):
            piece = piece.strip()
            if piece and piece not in parts:
                parts.append(piece)
    return " | ".join(sorted(parts))[:_TIME_RAW_LIMIT]


def _result_time_raw(old_raw: str, new_raw: str, conflict: int) -> str:
    """Preserve original raw text whenever a real conflict is still active."""
    old_raw = str(old_raw or "")[:_TIME_RAW_LIMIT]
    new_raw = str(new_raw or "")[:_TIME_RAW_LIMIT]
    if conflict and old_raw and new_raw and old_raw != new_raw:
        return _combine_time_raw(old_raw, new_raw)
    if conflict and old_raw and not new_raw:
        return old_raw
    if conflict and new_raw and not old_raw:
        return new_raw
    if not conflict:
        return new_raw or old_raw
    return _combine_time_raw(old_raw, new_raw)


def _time_obs(t_post: Any, s_pub: Any, kind: Any, prec: Any, src: Any, raw: Any) -> dict[str, Any]:
    def _pos(value: Any) -> int | None:
        try:
            number = int(value or 0)
        except (TypeError, ValueError):
            number = 0
        return number if number > 0 else None

    tp = _pos(t_post)
    sp = _pos(s_pub)
    ts = int(tp or sp or 0)
    k = str(kind or "unknown")
    trusted = k == "source_published" and ts > 0
    return {
        "t_post": tp,
        "s_pub": sp,
        "ts": ts,
        "kind": k,
        "prec": str(prec or "unknown"),
        "src": str(src or "unknown"),
        "raw": str(raw or "")[:_TIME_RAW_LIMIT],
        "trusted": trusted,
        "explicit": trusted and tp is not None,
        "share": trusted and tp is None,
    }


def _pack_time(obs: dict[str, Any], conflict: int, raw: str) -> tuple[Any, Any, str, str, str, int, str]:
    return (
        obs["t_post"], obs["s_pub"], obs["kind"], obs["prec"], obs["src"],
        1 if conflict else 0, str(raw or "")[:_TIME_RAW_LIMIT],
    )


def _merge_global_time(
    exists: dict[str, Any], t_post: Any, s_pub: Any, kind: Any, prec: Any,
    src: Any, raw: Any, item_conflict: int,
) -> tuple[Any, Any, str, str, str, int, str, bool]:
    """Merge one source observation into the global torrents time evidence.

    The result is independent of collection order for the cases we can identify:
    an explicit torrent-posted timestamp (Sukebei upload / JavDB detail time)
    always wins over a single-source share-time fallback (JavBus shareDate),
    because those are different events, not contradictory evidence.  Share-only
    evidence remains a labelled fallback when no explicit torrent time exists.
    """
    old = _time_obs(
        exists.get("torrent_posted_at"), exists.get("source_published_at"),
        exists.get("time_kind"), exists.get("time_precision"),
        exists.get("time_source"), exists.get("time_raw"),
    )
    new = _time_obs(t_post, s_pub, kind, prec, src, raw)
    old_conflict = int(exists.get("time_conflict") or 0)
    new_conflict = 1 if item_conflict else 0

    if new["trusted"]:
        if not old["trusted"]:
            conflict = 1 if (old_conflict or new_conflict) else 0
            out_raw = _result_time_raw(old["raw"], new["raw"], conflict)
            return (*_pack_time(new, conflict, out_raw), True)
        if old["explicit"] != new["explicit"]:
            if new["explicit"]:
                # Explicit torrent posted replaces a share-only fallback; any
                # conflict among share fallbacks belongs to another event.
                return (*_pack_time(new, new_conflict, new["raw"]), True)
            # A later share-only observation never overwrites explicit torrent
            # posted evidence and never manufactures a cross-event conflict.
            return (*_pack_time(old, old_conflict, old["raw"]), False)
        # Same event class (both explicit torrent posted, or both share-only).
        if time_compatible(old["ts"], old["prec"], old["src"],
                           new["ts"], new["prec"], new["src"]):
            conflict = 1 if (old_conflict or new_conflict) else 0
            old_rank, new_rank = _prec_rank(old["prec"]), _prec_rank(new["prec"])
            out_raw = _result_time_raw(old["raw"], new["raw"], conflict)
            if new_rank > old_rank:
                return (*_pack_time(new, conflict, out_raw), True)
            if old_rank > new_rank:
                return (*_pack_time(old, conflict, out_raw), False)
            # Equal precision: deterministic canonical winner.
            old_key = (old["ts"], old["src"], old["raw"])
            new_key = (new["ts"], new["src"], new["raw"])
            if new_key < old_key:
                return (*_pack_time(new, conflict, out_raw), True)
            return (*_pack_time(old, conflict, out_raw), False)
        # Incompatible same-event observations: mark conflict, keep a
        # deterministic winner and both raw values (sorted for order independence).
        combined = _combine_time_raw(old["raw"], new["raw"])
        old_key = (old["ts"], old["src"], old["raw"])
        new_key = (new["ts"], new["src"], new["raw"])
        if new_key < old_key:
            return (*_pack_time(new, 1, combined), True)
        return (*_pack_time(old, 1, combined), combined != old["raw"])

    old_kind_raw = str(exists.get("time_kind") or "")
    if new["kind"] != "unknown" and not old_kind_raw:
        conflict = 1 if (old_conflict or new_conflict) else 0
        out_raw = _result_time_raw(old["raw"], new["raw"], conflict)
        return (*_pack_time(new, conflict, out_raw), True)
    conflict = 1 if (old_conflict or new_conflict) else 0
    combined = _result_time_raw(old["raw"], new["raw"], conflict) if conflict else old["raw"]
    return (*_pack_time(old, conflict, combined), combined != old["raw"])


def _posted_at(item: dict[str, Any], now: int, kind: str) -> int:
    """源站上架时间：nyaa 用 RSS 的 pubDate；番号站没有发帖时间，用首次看到它的时刻。

    JavDB 列表里的日期是番号发售日，老片被补种后会顶到首页；拿它当「最新发布」
    排序会把整页顺序排成年份，而不是站点更新顺序。这里只存第一次见到的时间，
    后续轮询不再刷新，否则每轮抓取都会把同一批条目顶到最前面。
    """
    if kind == "javdb":
        return int(now)
    return int(item.get("published_at") or now)


def _javbus_share_day(item: dict[str, Any], source_id: int, now: int) -> int | None:
    """Shanghai calendar day observed on this returned version, before storage fallbacks."""
    ts = item.get("source_published_at")
    if (item.get("source_id", source_id) != source_id or item.get("torrent_posted_at")
            or item.get("_share_status") != "ok" or item.get("time_source") != "javbus_share_date"
            or item.get("time_kind") != "source_published" or item.get("time_is_proxy")
            or item.get("time_precision") not in ("day", "minute", "second")
            or type(ts) is not int or not 0 < ts <= now):
        return None
    # Day/minute observations are already anchored at the start of their unit.
    return int(time_evidence.calendar_date(ts, "javbus_share_date").replace("-", ""))


def upsert_items(
    items: Iterable[dict[str, Any]], source_id: int | None = None,
    stats_out: dict[str, Any] | None = None,
    *, javbus_share_out: dict[str, int] | None = None,
) -> list[str]:
    """Insert new torrents, refresh volatile fields. Returns newly added hashes.

    Time columns are written explicitly: torrent_posted_at/source_published_at are only
    real source times (or NULL), while first_seen is never overwritten. A higher-trust
    explicit source time may replace a first_seen proxy, but a missing/low-precision
    value never overwrites a verified one.
    """
    items = list(items)
    now = int(time.time())
    new_hashes: list[str] = []
    updated_count = 0
    relations_before = 0
    share_days: dict[str, int] = {}
    with db.session() as conn:
        kind = ""
        if source_id:
            src = conn.execute("SELECT kind FROM sources WHERE id = ?", (source_id,)).fetchone()
            kind = str(src["kind"] or "") if src else ""
        for item in items:
            code = item.get("code") or None
            code_key = item.get("code_key") or None
            if not code or not code_key:
                parsed_code, parsed_key = parse_code(item.get("title") or "") or (None, None)
                code = code or parsed_code
                code_key = code_key or parsed_key
            thash = title_hash(item["title"])
            exists = conn.execute(
                """SELECT title, source_id, time_kind, time_precision, time_source,
                          torrent_posted_at, source_published_at, version_tags,
                          size_bytes, magnet, seeders, leechers, completed, seeders_known, work_title,
                          code_key, version_title_raw, quality_evidence,
                          quality_conflict, time_conflict, time_raw, size_raw,
                          site_rank_at, first_seen, published_at, sort_added
                     FROM torrents WHERE infohash=?""",
                (item["infohash"],),
            ).fetchone()
            if exists is not None:
                exists = dict(exists)

            t_post = item.get("torrent_posted_at")
            s_pub = item.get("source_published_at")
            if kind != "javdb":
                legacy_ts = item.get("published_at") or None
                t_post = t_post if t_post is not None else (s_pub if s_pub is not None else legacy_ts)
                s_pub = s_pub if s_pub is not None else legacy_ts
                if t_post is not None and int(t_post) <= 0:
                    t_post = None
                if s_pub is not None and int(s_pub) <= 0:
                    s_pub = None
                effective_ts = t_post if t_post is not None else s_pub
                t_kind = item.get("time_kind") or ("source_published" if effective_ts is not None else "unknown")
                t_prec = item.get("time_precision") or ("second" if effective_ts is not None else "unknown")
                t_src = item.get("time_source") or ("source" if effective_ts is not None else "unknown")
            else:
                t_post = t_post if t_post is not None else None
                s_pub = s_pub if s_pub is not None else None
                t_kind = item.get("time_kind") or ("source_published" if t_post is not None else "first_seen")
                t_prec = item.get("time_precision") or "second"
                t_src = item.get("time_source") or ("javdb_detail" if t_post is not None else "first_seen_proxy")
            t_kind = t_kind or "unknown"
            t_prec = t_prec or "unknown"
            t_src = t_src or "unknown"
            # JavDB 没有逐条可信发布时间时不写 legacy source_posted_at（保持 NULL），
            # 否则源站视图会把「首次发现」误当成种子发布时间。
            legacy_ts = s_pub or item.get("published_at")
            try:
                legacy_posted = None if kind == "javdb" or not legacy_ts else int(legacy_ts)
            except (TypeError, ValueError):
                legacy_posted = None
            if legacy_posted is not None and legacy_posted <= 0:
                legacy_posted = None
            version_tags = _tag_blob(item.get("version_tags") or [])
            # Version-level evidence (v2026-12-17m): the version's OWN label/tags,
            # never the shared work title. New writes without an explicit raw label
            # use their own item title (legacy DB rows keep NULL and stay unknown).
            if "version_title_raw" in item and item.get("version_title_raw") is not None:
                version_title_raw = str(item.get("version_title_raw"))[:300]
            else:
                version_title_raw = str(item.get("title") or "")[:300]
            q_ev = evidence.compute_quality(version_title_raw, version_tags)
            quality_evidence = evidence.dumps(q_ev)
            quality_conflict = 1 if (item.get("quality_conflict") or q_ev.get("conflict")) else 0
            item_conflict = 1 if item.get("time_conflict") else 0
            size_raw = str(item.get("size_raw") or "")[:120]
            time_raw = str(item.get("time_raw") or "")[:_TIME_RAW_LIMIT]
            incoming_known = item.get("seeders_known")
            if incoming_known is None:
                # JavDB/JavBus never reported peer counts; a missing flag on those
                # kinds means unknown, not a measured zero. An explicit positive
                # value (legacy callers/tests) is still a measured count.
                incoming_known = (1 if int(item.get("seeders") or 0) > 0 else 0) if kind == "javdb" else 1
            incoming_known = 1 if incoming_known else 0

            if not exists:
                new_hashes.append(item["infohash"])
                conn.execute(
                    """INSERT INTO torrents (
                        infohash, title, work_title, view_url, torrent_url, magnet, category_id, category_name,
                        code, code_key, size_bytes, seeders, leechers, completed, seeders_known, published_at,
                        source_posted_at, torrent_posted_at, source_published_at, version_tags,
                        version_title_raw, quality_evidence, quality_conflict, time_conflict,
                        size_raw, time_raw,
                        time_kind, time_precision, time_source,
                        trusted, remake, first_seen, last_seen, source_id,
                        desc_text, tags, maker, samples, title_src_hash, title_zh_status,
                        site_rank, site_rank_at, payload_key, primary_key, sort_added, source_scope)
                       VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                    (
                        item["infohash"], item["title"], item.get("work_title"), item["view_url"], item.get("torrent_url"),
                        item.get("magnet"), item.get("category_id"), item.get("category_name"),
                        code, code_key,
                        item.get("size_bytes", 0), item.get("seeders", 0), item.get("leechers", 0),
                        item.get("completed", 0), incoming_known, item.get("published_at") or 0,
                        legacy_posted, t_post, s_pub, version_tags,
                        version_title_raw, quality_evidence, quality_conflict, item_conflict,
                        size_raw, time_raw,
                        t_kind, t_prec, t_src,
                        1 if item.get("trusted") else 0, 1 if item.get("remake") else 0,
                        now, now, source_id, item.get("desc_text"),
                        _tag_blob(item.get("tags")), item.get("maker"), _samples_blob(item.get("samples")),
                        thash, "pending",
                        (item.get("site_rank") if item.get("site_rank_at") is not None else None),
                        item.get("site_rank_at"),
                        make_payload_key(code_key, item["infohash"], item.get("size_bytes", 0)),
                        code_key or f"h:{item['infohash']}",
                        _sort_added(item, now),
                        (item.get("category_id") or "")
                        if (item.get("category_id") or "") in ("ranking", "censored", "uncensored",
                                                              "western", "fc2", "anime")
                        else None,
                    ),
                )
            else:
                # Deterministic global time merge: explicit torrent posted wins
                # over single-source share fallback; order independent.
                (
                    new_t_post, new_s_pub, new_kind, new_prec, new_src,
                    final_conflict, new_time_raw, adopt_time,
                ) = _merge_global_time(
                    exists, t_post, s_pub, t_kind, t_prec, t_src, time_raw, item_conflict,
                )
                incoming_rank_at = item.get("site_rank_at")
                if incoming_rank_at is not None:
                    sort_added_value = int(incoming_rank_at)
                elif exists.get("site_rank_at") is not None:
                    sort_added_value = int(exists["site_rank_at"])
                else:
                    sort_added_value = int(
                        exists.get("first_seen") or exists.get("published_at")
                        or exists.get("sort_added") or 0
                    )

                same_title = (exists["title"] or "") == (item["title"] or "")
                # JavDB detail pages have no per-torrent peer counts; their 0 is
                # "unknown" and must never erase a tracker scrape. RSS/site sources
                # report real counts (including a confirmed 0).
                # Size is only filled when unknown; conflicting evidence is never
                # auto-adopted (larger/newer is not automatically more correct).
                in_size = int(item.get("size_bytes") or 0)
                if incoming_known:
                    peer_sql = "seeders=?, leechers=?, completed=?, seeders_known=1, "
                    peer_args: tuple[Any, ...] = (
                        int(item.get("seeders") or 0), int(item.get("leechers") or 0),
                        int(item.get("completed") or 0),
                    )
                else:
                    # Unknown availability never overwrites a measured value and
                    # never turns an unknown row into a fake measured zero.
                    peer_sql = (
                        "seeders=seeders, leechers=leechers, completed=completed, "
                        "seeders_known=COALESCE(seeders_known,0), "
                    )
                    peer_args = ()
                conn.execute(
                    f"""UPDATE torrents SET
                           {peer_sql}
                           size_bytes=CASE WHEN COALESCE(size_bytes,0)=0 AND ? > 0 THEN ? ELSE size_bytes END,
                           magnet=COALESCE(?, magnet),
                           work_title=COALESCE(?, work_title),
                           last_seen=?,
                           code=COALESCE(?, code), code_key=COALESCE(?, code_key),
                           desc_text=COALESCE(desc_text, ?),
                           tags=COALESCE(?, tags), maker=COALESCE(?, maker),
                           samples=COALESCE(?, samples),
                           version_tags=COALESCE(?, version_tags),
                           version_title_raw=CASE WHEN source_id = ? OR source_id IS NULL
                                                  THEN COALESCE(?, version_title_raw) ELSE version_title_raw END,
                           quality_evidence=CASE WHEN source_id = ? OR source_id IS NULL
                                                 THEN COALESCE(?, quality_evidence) ELSE quality_evidence END,
                           quality_conflict=CASE WHEN ? = 1 THEN 1 ELSE COALESCE(quality_conflict,0) END,
                           time_conflict=?,
                           size_raw=COALESCE(NULLIF(?, ''), size_raw),
                           time_raw=COALESCE(NULLIF(?, ''), time_raw),
                           published_at=CASE WHEN COALESCE(published_at,0)=0 THEN COALESCE(?,0) ELSE published_at END,
                           source_posted_at=COALESCE(source_posted_at, ?),
                           torrent_posted_at=?, source_published_at=?,
                           time_kind=?, time_precision=?, time_source=?,
                           category_id=CASE WHEN source_id = ? OR category_id IS NULL
                                            THEN COALESCE(?, category_id) ELSE category_id END,
                           category_name=CASE WHEN source_id = ? OR category_name IS NULL
                                              THEN COALESCE(?, category_name) ELSE category_name END,
                           site_rank=COALESCE(?, site_rank),
                           site_rank_at=CASE WHEN ? IS NULL THEN site_rank_at ELSE ? END,
                           source_id=COALESCE(source_id, ?),
                           title_src_hash=COALESCE(title_src_hash, ?),
                           title_zh_status=COALESCE(title_zh_status, 'pending'),
                           title_zh_attempts=COALESCE(title_zh_attempts, 0),
                           source_scope=COALESCE(?, source_scope),
                           payload_key=COALESCE(?, payload_key),
                           primary_key=COALESCE(?, primary_key),
                           sort_added=?
                       WHERE infohash=?""",
                    (
                        *peer_args,
                        in_size, in_size,
                        item.get("magnet"), item.get("work_title"),
                        now, code, code_key,
                        item.get("desc_text"), _tag_blob(item.get("tags")), item.get("maker"),
                        _samples_blob(item.get("samples")), version_tags,
                        source_id, version_title_raw,
                        source_id, quality_evidence,
                        quality_conflict, final_conflict, size_raw, new_time_raw,
                        item.get("published_at") or 0, legacy_posted,
                        new_t_post, new_s_pub, new_kind, new_prec, new_src,
                        source_id, item.get("category_id"),
                        source_id, item.get("category_name"),
                        (item.get("site_rank") if item.get("site_rank_at") is not None else None),
                        item.get("site_rank_at"), item.get("site_rank_at"),
                        source_id, thash,
                        (item.get("category_id") or "")
                        if (item.get("category_id") or "") in ("ranking", "censored", "uncensored",
                                                              "western", "fc2", "anime")
                        else None,
                        make_payload_key(code_key, item["infohash"], in_size),
                        code_key or f"h:{item['infohash']}",
                        sort_added_value,
                        item["infohash"],
                    ),
                )
                # Explicit per-field observation semantics for the shared row too:
                # absent/None preserves; []/"" clears; non-empty replaces.
                if "tags" in item and item.get("tags") is not None:
                    conn.execute(
                        "UPDATE torrents SET tags=? WHERE infohash=?",
                        (_tag_blob(item.get("tags")), item["infohash"]),
                    )
                if "maker" in item and item.get("maker") is not None:
                    maker_val = str(item.get("maker") or "").strip() or None
                    conn.execute(
                        "UPDATE torrents SET maker=? WHERE infohash=?",
                        (maker_val, item["infohash"]),
                    )
                # A source may only rewrite the shared title it owns (or a legacy row with
                # no recorded owner). Another source's title/version tags never leak across.
                owns_title = exists["source_id"] is None or source_id == exists["source_id"]
                changed = False
                if not same_title and owns_title:
                    changed = True
                    conn.execute(
                        """UPDATE torrents SET title=?, title_src_hash=?,
                               title_zh=NULL, title_zh_status='pending', title_zh_attempts=0
                           WHERE infohash=?""",
                        (item["title"], thash, item["infohash"]),
                    )
                if in_size > 0 and int(exists["size_bytes"] or 0) == 0:
                    changed = True
                if item.get("magnet") and item["magnet"] != (exists["magnet"] or ""):
                    changed = True
                if version_tags and version_tags != (exists["version_tags"] or ""):
                    changed = True
                if item.get("work_title") and item["work_title"] != (exists["work_title"] or ""):
                    changed = True
                if adopt_time:
                    changed = True
                if incoming_known and (
                        int(item.get("seeders") or 0) != int(exists["seeders"] or 0)
                        or int(item.get("leechers") or 0) != int(exists["leechers"] or 0)
                        or int(item.get("completed") or 0) != int(exists["completed"] or 0)
                        or int(exists.get("seeders_known") or 0) != 1):
                    changed = True
                if code_key and code_key != (exists["code_key"] or ""):
                    changed = True
                if changed:
                    updated_count += 1
        _refresh_primary(
            conn,
            [
                (it.get("code_key") or (parse_code(it.get("title") or "") or (None, None))[1]
                 or f"h:{it['infohash']}")
                for it in items
            ],
        )
    if source_id:
        # Multi-source relation with its own time semantics; per-row source evidence
        # is kept even when the same infohash was first discovered elsewhere.
        with db.session() as conn:
            existing_time: dict[str, dict[str, Any]] = {}
            hashes = list(dict.fromkeys(str(it.get("infohash") or "") for it in items if it.get("infohash")))
            for start in range(0, len(hashes), 400):
                chunk = hashes[start:start + 400]
                marks = ",".join("?" for _ in chunk)
                for row in conn.execute(
                    f"""SELECT infohash, posted_at, time_kind, time_precision, time_source,
                               time_conflict, time_raw
                          FROM source_items WHERE source_id=? AND infohash IN ({marks})""",
                    tuple([int(source_id)] + chunk),
                ).fetchall():
                    existing_time[str(row["infohash"])] = dict(row)
            relations_before = len(existing_time)
            rows = []
            detail_rows: list[tuple[int, str, str, str | None, int]] = []
            for item in items:
                code_key = item.get("code_key") or (parse_code(item.get("title") or "") or (None, None))[1]
                t_post = item.get("torrent_posted_at")
                s_pub = item.get("source_published_at")
                if kind != "javdb":
                    # JavBus exposes a per-magnet share date and deliberately sets
                    # torrent_posted_at=0 (no torrent-level timestamp). Treat 0 as
                    # absent so the trusted source_published_at is used; otherwise
                    # source_items.posted_at becomes the refresh time and later
                    # rounds look like conflicting day-precision evidence.
                    raw_posted = None
                    if t_post is not None and int(t_post) > 0:
                        raw_posted = t_post
                    elif s_pub is not None and int(s_pub) > 0:
                        raw_posted = s_pub
                    elif item.get("published_at"):
                        raw_posted = item.get("published_at")
                    posted = int(raw_posted) if raw_posted and int(raw_posted) > 0 else now
                    si_kind = item.get("time_kind") or ("source_published" if raw_posted and int(raw_posted) > 0 else "unknown")
                    si_prec = item.get("time_precision") or ("second" if raw_posted and int(raw_posted) > 0 else "unknown")
                    si_src = item.get("time_source") or ("source" if raw_posted and int(raw_posted) > 0 else "unknown")
                else:
                    posted = int(t_post if t_post is not None else now)
                    si_kind = item.get("time_kind") or ("source_published" if t_post is not None else "first_seen")
                    si_prec = item.get("time_precision") or "second"
                    si_src = item.get("time_source") or ("javdb_detail" if t_post is not None else "first_seen_proxy")
                # Per-item version evidence (never the loop's last row's values).
                si_tags = _tag_blob(item.get("version_tags") or [])
                if "version_title_raw" in item and item.get("version_title_raw") is not None:
                    si_vtitle = str(item.get("version_title_raw"))[:300]
                else:
                    si_vtitle = str(item.get("title") or "")[:300]
                si_q_ev = evidence.compute_quality(si_vtitle, si_tags)
                si_q_ev_json = evidence.dumps(si_q_ev)
                si_q_conflict = 1 if (item.get("quality_conflict") or si_q_ev.get("conflict")) else 0
                si_t_conflict = 1 if item.get("time_conflict") else 0
                si_size_conflict = 1 if item.get("size_conflict") else 0
                posted, si_kind, si_prec, si_src, si_t_conflict, si_time_raw = reconcile_time(
                    existing_time.get(str(item["infohash"])),
                    posted, si_kind, si_prec, si_src, si_t_conflict, str(item.get("time_raw") or ""),
                )
                # Reconciliation can retain an older day. Use it only to veto
                # conflicts, never to supply a date missing from this round.
                if kind == "javbus" and javbus_share_out is not None and not si_t_conflict:
                    day = _javbus_share_day(item, source_id, now)
                    if day is not None:
                        share_days[item["infohash"]] = day
                # Distinguish unobserved (key absent / None -> preserve) from an
                # explicit clear ([] / "" -> clear) and a real non-empty update.
                if "tags" in item and item.get("tags") is not None:
                    source_tags_blob = _tag_blob(item.get("tags"))
                    if source_tags_blob:
                        si_source_tags, si_tags_state = source_tags_blob, 1
                    else:
                        si_source_tags, si_tags_state = None, 0
                else:
                    si_source_tags, si_tags_state = None, None
                if "maker" in item and item.get("maker") is not None:
                    maker_text = str(item.get("maker") or "").strip()
                    if maker_text:
                        si_maker, si_maker_state = maker_text, 1
                    else:
                        si_maker, si_maker_state = None, 0
                else:
                    si_maker, si_maker_state = None, None
                cat_present = any(
                    key in item and item.get(key) is not None
                    for key in ("category_id", "category_name", "source_scope")
                )
                if cat_present:
                    si_category_id = str(item.get("category_id") or "").strip() or None
                    si_category_name = str(item.get("category_name") or "").strip() or None
                    si_source_scope = str(item.get("source_scope") or "").strip() or (
                        si_category_id if si_category_id in _JD_SCOPES else None
                    )
                    si_category_evidence = "source"
                else:
                    si_category_id = si_category_name = si_source_scope = None
                    si_category_evidence = None
                own_code = parse_code(si_vtitle) or parse_code(str(item.get("title") or ""))
                si_code_state = ("own" if own_code
                                 else ("source" if str(code_key or "").strip() else None))
                detail_fields: dict[str, Any] = {}
                if "samples" in item and item.get("samples") is not None:
                    detail_fields["samples"] = _samples_blob(item.get("samples"))
                if "desc_text" in item and item.get("desc_text") is not None:
                    detail_fields["desc_text"] = str(item.get("desc_text"))
                if "torrent_url" in item and item.get("torrent_url") is not None:
                    detail_fields["torrent_url"] = str(item.get("torrent_url"))
                for field, value in detail_fields.items():
                    detail_rows.append((
                        int(source_id), str(item["infohash"]), field,
                        None if value is None else str(value), now,
                    ))
                rows.append((
                    source_id, item["infohash"], now, posted,
                    item.get("title"), item.get("view_url"),
                    si_kind, si_prec, si_src,
                    int(item.get("size_bytes") or 0), item.get("magnet"),
                    si_tags, item.get("work_title"),
                    si_vtitle, si_q_ev_json, si_q_conflict, si_t_conflict,
                    str(item.get("size_raw") or "")[:120], si_time_raw,
                    si_size_conflict, code_key or "",
                    str(item.get("magnet_id") or "")[:80],
                    item.get("is_hd"), item.get("has_subtitle"),
                    si_source_tags, si_tags_state, si_maker, si_maker_state,
                    si_category_id, si_category_name, si_source_scope, si_category_evidence,
                    si_code_state,
                ))
            conn.executemany(
                """INSERT INTO source_items(source_id, infohash, first_at, posted_at, title, url,
                                            time_kind, time_precision, time_source,
                                            size_bytes, magnet, version_tags, work_title,
                                            version_title_raw, quality_evidence, quality_conflict,
                                            time_conflict, size_raw, time_raw, size_conflict,
                                            source_code_key, magnet_id, is_hd, has_subtitle,
                                            tags, tags_state, maker, maker_state,
                                            category_id, category_name, source_scope,
                                            category_evidence, source_code_state)
                   VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                   ON CONFLICT(source_id, infohash) DO UPDATE SET
                     title = COALESCE(excluded.title, source_items.title),
                     url   = COALESCE(excluded.url, source_items.url),
                     size_bytes = CASE WHEN COALESCE(source_items.size_bytes,0)=0 AND excluded.size_bytes > 0
                                       THEN excluded.size_bytes ELSE source_items.size_bytes END,
                     size_conflict = CASE WHEN COALESCE(source_items.size_conflict,0)=1
                                                OR COALESCE(excluded.size_conflict,0)=1
                                          THEN 1
                                          WHEN COALESCE(source_items.size_bytes,0)>0
                                               AND excluded.size_bytes>0
                                               AND source_items.size_bytes<>excluded.size_bytes
                                          THEN 1 ELSE 0 END,
                     magnet = COALESCE(excluded.magnet, source_items.magnet),
                     version_tags = COALESCE(excluded.version_tags, source_items.version_tags),
                     work_title = COALESCE(excluded.work_title, source_items.work_title),
                     version_title_raw = COALESCE(source_items.version_title_raw, excluded.version_title_raw),
                     quality_evidence = CASE WHEN COALESCE(source_items.quality_evidence,'')=''
                                             THEN excluded.quality_evidence ELSE source_items.quality_evidence END,
                     quality_conflict = CASE WHEN COALESCE(source_items.quality_evidence,'')<>''
                                                  AND COALESCE(excluded.quality_evidence,'')<>''
                                                  AND source_items.quality_evidence<>excluded.quality_evidence
                                             THEN 1
                                             ELSE COALESCE(source_items.quality_conflict, excluded.quality_conflict, 0) END,
                     time_conflict = excluded.time_conflict,
                     size_raw = COALESCE(NULLIF(excluded.size_raw,''), source_items.size_raw),
                     time_raw = COALESCE(NULLIF(excluded.time_raw,''), source_items.time_raw),
                     posted_at = excluded.posted_at,
                     time_kind = excluded.time_kind,
                     time_precision = excluded.time_precision,
                     time_source = excluded.time_source,
                     source_code_key = COALESCE(NULLIF(excluded.source_code_key,''), source_items.source_code_key),
                     source_code_state = COALESCE(excluded.source_code_state, source_items.source_code_state),
                     magnet_id = COALESCE(NULLIF(excluded.magnet_id,''), source_items.magnet_id),
                     is_hd = COALESCE(excluded.is_hd, source_items.is_hd),
                     has_subtitle = COALESCE(excluded.has_subtitle, source_items.has_subtitle),
                     tags = CASE WHEN excluded.tags_state IS NULL THEN source_items.tags
                                 WHEN excluded.tags_state = 0 THEN NULL
                                 ELSE excluded.tags END,
                     tags_state = COALESCE(excluded.tags_state, source_items.tags_state),
                     maker = CASE WHEN excluded.maker_state IS NULL THEN source_items.maker
                                  WHEN excluded.maker_state = 0 THEN NULL
                                  ELSE excluded.maker END,
                     maker_state = COALESCE(excluded.maker_state, source_items.maker_state),
                     category_id = CASE WHEN excluded.category_evidence IS NULL
                                        THEN source_items.category_id ELSE excluded.category_id END,
                     category_name = CASE WHEN excluded.category_evidence IS NULL
                                          THEN source_items.category_name ELSE excluded.category_name END,
                     source_scope = CASE WHEN excluded.category_evidence IS NULL
                                         THEN source_items.source_scope ELSE excluded.source_scope END,
                     category_evidence = COALESCE(excluded.category_evidence, source_items.category_evidence)
                   WHERE COALESCE(source_items.title, '') <> COALESCE(excluded.title, '')
                      OR COALESCE(source_items.url, '') <> COALESCE(excluded.url, '')
                      OR COALESCE(source_items.size_bytes, 0) <> COALESCE(excluded.size_bytes, source_items.size_bytes, 0)
                      OR COALESCE(source_items.version_tags, '') <> COALESCE(excluded.version_tags, source_items.version_tags, '')
                      OR COALESCE(source_items.work_title, '') <> COALESCE(excluded.work_title, source_items.work_title, '')
                      OR COALESCE(source_items.version_title_raw, '') <> COALESCE(excluded.version_title_raw, source_items.version_title_raw, '')
                      OR COALESCE(source_items.quality_evidence, '') <> COALESCE(excluded.quality_evidence, source_items.quality_evidence, '')
                      OR COALESCE(source_items.size_conflict,0) <> COALESCE(excluded.size_conflict,0)
                      OR (COALESCE(source_items.size_bytes,0)>0 AND excluded.size_bytes>0
                          AND source_items.size_bytes<>excluded.size_bytes AND COALESCE(source_items.size_conflict,0)=0)
                      OR COALESCE(source_items.posted_at,0) <> COALESCE(excluded.posted_at,0)
                      OR COALESCE(source_items.time_kind,'') <> COALESCE(excluded.time_kind,'')
                      OR COALESCE(source_items.time_precision,'') <> COALESCE(excluded.time_precision,'')
                      OR COALESCE(source_items.time_source,'') <> COALESCE(excluded.time_source,'')
                      OR COALESCE(source_items.time_conflict,0) <> COALESCE(excluded.time_conflict,0)
                      OR COALESCE(source_items.time_raw,'') <> COALESCE(excluded.time_raw,'')
                      OR COALESCE(source_items.source_code_key,'') <> COALESCE(excluded.source_code_key,'')
                      OR COALESCE(source_items.source_code_state,'') <> COALESCE(excluded.source_code_state, source_items.source_code_state, '')
                      OR COALESCE(source_items.magnet_id,'') <> COALESCE(excluded.magnet_id, source_items.magnet_id, '')
                      OR COALESCE(source_items.is_hd,-1) <> COALESCE(excluded.is_hd, source_items.is_hd, -1)
                      OR COALESCE(source_items.has_subtitle,-1) <> COALESCE(excluded.has_subtitle, source_items.has_subtitle, -1)
                      OR COALESCE(source_items.tags,'') <> COALESCE(excluded.tags, source_items.tags, '')
                      OR COALESCE(source_items.tags_state,-1) <> COALESCE(excluded.tags_state, source_items.tags_state, -1)
                      OR COALESCE(source_items.maker,'') <> COALESCE(excluded.maker, source_items.maker, '')
                      OR COALESCE(source_items.maker_state,-1) <> COALESCE(excluded.maker_state, source_items.maker_state, -1)
                      OR COALESCE(source_items.category_id,'') <> COALESCE(excluded.category_id, source_items.category_id, '')
                      OR COALESCE(source_items.category_name,'') <> COALESCE(excluded.category_name, source_items.category_name, '')
                      OR COALESCE(source_items.source_scope,'') <> COALESCE(excluded.source_scope, source_items.source_scope, '')
                      OR COALESCE(source_items.category_evidence,'') <> COALESCE(excluded.category_evidence, source_items.category_evidence, '')""",
                rows,
            )
            if detail_rows:
                conn.executemany(
                    """INSERT INTO source_detail_fields
                           (source_id, infohash, field, value, updated_at)
                       VALUES (?,?,?,?,?)
                       ON CONFLICT(source_id, infohash, field) DO UPDATE SET
                           value=excluded.value, updated_at=excluded.updated_at""",
                    detail_rows,
                )
    if source_id:
        release_only = []
        for item in items:
            key = item.get("code_key") or (parse_code(item.get("title") or "") or (None, None))[1]
            if not key or not item.get("site_release_at"):
                continue
            unified_key = db.source_lookup_key(key) or db._sql_parse_code_key(item.get("title")) or str(key).strip()
            # Only list sampling (touch_site_ranks) may write rank/sample time.
            # Normal/detail upserts may fill the source-scoped release date only,
            # never as a current rank row.
            release_only.append((unified_key, item.get("site_release_at"), now))
        if release_only:
            with db.session() as conn:
                conn.executemany(
                    """INSERT INTO site_codes (code_key, source_id, site_rank_current,
                                                first_at, release_at)
                       VALUES (?,?,0,?,?)
                       ON CONFLICT(code_key, source_id) DO UPDATE SET
                           release_at=COALESCE(excluded.release_at, site_codes.release_at)""",
                    [(key, source_id, at, rel) for key, rel, at in release_only],
                )
    if kind == "javbus" and javbus_share_out is not None:
        javbus_share_out["javbus_share_valid"] = len(share_days)
        if share_days:
            javbus_share_out["javbus_latest_share_ymd"] = max(share_days.values())
    if stats_out is not None:
        stats_out["versions_updated"] = updated_count
        stats_out["versions_unchanged"] = max(0, len(items) - len(new_hashes) - updated_count)
        stats_out["ingest_new_hashes"] = len(new_hashes)
        if source_id:
            relation_total = len({str(it.get("infohash") or "") for it in items if it.get("infohash")})
            stats_out["ingest_new_relations"] = max(0, relation_total - relations_before)
            stats_out["ingest_existing_relations"] = max(0, min(relation_total, relations_before))
        stats_out["ingest_updated"] = updated_count
        stats_out["ingest_unchanged"] = max(0, len(items) - len(new_hashes) - updated_count)
    _bump_metadata_generation()
    return new_hashes


def _load_work_for_merge(conn, source_id: int, work_key: str) -> dict[str, Any] | None:
    """Load the stored work (scalars + children + evidence) for a field merge."""
    row = conn.execute(
        "SELECT * FROM source_works WHERE source_id=? AND work_key=?", (source_id, work_key)
    ).fetchone()
    if row is None:
        return None
    work = dict(row)
    work["properties"] = [dict(r) for r in conn.execute(
        """SELECT role, property_id, name, legacy FROM source_work_properties
            WHERE source_id=? AND work_key=? ORDER BY role, name""", (source_id, work_key))]
    work["tags"] = [str(r["tag"]) for r in conn.execute(
        "SELECT tag FROM source_work_tags WHERE source_id=? AND work_key=? ORDER BY tag",
        (source_id, work_key))]
    work["similar"] = [str(r["related_work_key"]) for r in conn.execute(
        """SELECT related_work_key FROM source_work_relations
            WHERE source_id=? AND work_key=? AND relation='similar' ORDER BY related_work_key""",
        (source_id, work_key))]
    fields: dict[str, dict[str, Any]] = {}
    for r in conn.execute(
        """SELECT field, status, source, reason, raw_value, observed_at, revision,
                  truncated, attempt_status, attempt_at
             FROM source_work_fields WHERE source_id=? AND work_key=?""",
        (source_id, work_key),
    ):
        fields[str(r["field"])] = {
            "status": r["status"], "source": r["source"] or "", "reason": r["reason"] or "",
            "raw_value": r["raw_value"], "observed_at": int(r["observed_at"] or 0),
            "revision": int(r["revision"] or 1), "truncated": bool(r["truncated"]),
            "attempt_status": r["attempt_status"] or "", "attempt_at": int(r["attempt_at"] or 0),
        }
    work["fields"] = fields
    return work


def upsert_javbus_works(source_id: int, works: Iterable[dict[str, Any]],
                        stats_out: dict[str, Any] | None = None) -> dict[str, int]:
    """Persist normalized JavBus work metadata and its evidence.

    This is source-scoped.  A work row is never keyed by a global code_key and
    never creates a torrent/version on its own: metadata-only rows have zero
    ``source_work_versions``.  Call inside the same transaction as upsert_items
    when possible; it joins the caller's session.

    v2026-12-23aa: a new observation is merged field-accurately into the
    stored work.  Only authoritative new values replace old ones; a partial or
    invalid response never erases trusted title/date/duration/properties/tags/
    relations.  The newest attempt is recorded separately (attempt_*), the
    metadata revision is computed from the merged canonical projection, and an
    authoritative empty list still clears the stored relations.
    """
    works = [w for w in works if isinstance(w, dict) and workmeta.work_key_for(w.get("work_key") or w.get("work_id"))]
    stats = {
        "works_new": 0, "works_updated": 0, "works_unchanged": 0,
        "work_properties": 0, "work_tags": 0, "work_fields": 0,
        "work_relations_local": 0, "work_relations_missing": 0,
        "work_versions_linked": 0, "work_metadata_only": 0,
    }
    if not works:
        if stats_out is not None:
            stats_out.update(stats)
        return stats
    now = int(time.time())
    with db.session() as conn:
        src = conn.execute("SELECT kind FROM sources WHERE id=?", (source_id,)).fetchone()
        if src is None or str(src["kind"] or "") != "javbus":
            raise ValueError("upsert_javbus_works requires a javbus source")
        merged_similar: dict[str, list[str]] = {}

        for work in works:
            work_key = workmeta.work_key_for(work.get("work_key") or work.get("work_id"))
            work_id = str(work.get("work_id") or work_key)[:64]
            old_work = _load_work_for_merge(conn, source_id, work_key)
            merged = workmeta.merge_work(old_work, {**work, "work_id": work_id}, now=now)
            merged_similar[work_key] = list(merged["similar"])
            meta_hash = workmeta.canonical_hash(merged)
            old = conn.execute(
                "SELECT metadata_revision, metadata_hash FROM source_works WHERE source_id=? AND work_key=?",
                (source_id, work_key),
            ).fetchone()
            if old is None:
                revision = 1
                stats["works_new"] += 1
            elif str(old["metadata_hash"] or "") == meta_hash:
                revision = int(old["metadata_revision"] or 1)
                stats["works_unchanged"] += 1
            else:
                revision = int(old["metadata_revision"] or 1) + 1
                stats["works_updated"] += 1
            for ev in merged["fields"].values():
                if ev.get("revision") is None:
                    ev["revision"] = revision
            conn.execute(
                """INSERT INTO source_works (
                       source_id, work_key, work_id, title, title_source, release_date,
                       release_date_raw, release_precision, release_at, duration_min,
                       duration_status, cover_ref, cover_width, cover_height, cover_status,
                       sample_count, metadata_status, metadata_revision, metadata_hash,
                       observed_at, updated_at, attempt_status, attempt_at
                   ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                   ON CONFLICT(source_id, work_key) DO UPDATE SET
                       work_id=excluded.work_id,
                       title=excluded.title,
                       title_source=excluded.title_source,
                       release_date=excluded.release_date,
                       release_date_raw=excluded.release_date_raw,
                       release_precision=excluded.release_precision,
                       release_at=excluded.release_at,
                       duration_min=excluded.duration_min,
                       duration_status=excluded.duration_status,
                       cover_ref=excluded.cover_ref,
                       cover_width=excluded.cover_width,
                       cover_height=excluded.cover_height,
                       cover_status=excluded.cover_status,
                       sample_count=excluded.sample_count,
                       metadata_status=excluded.metadata_status,
                       metadata_revision=excluded.metadata_revision,
                       metadata_hash=excluded.metadata_hash,
                       observed_at=excluded.observed_at,
                       attempt_status=excluded.attempt_status,
                       attempt_at=excluded.attempt_at,
                       updated_at=CASE WHEN source_works.metadata_hash IS NOT excluded.metadata_hash
                                       THEN excluded.updated_at ELSE source_works.updated_at END""",
                (
                    source_id, work_key, work_id, merged["title"],
                    merged["title_source"], merged["release_date"],
                    merged["release_date_raw"], merged["release_precision"],
                    merged["release_at"], merged["duration_min"],
                    merged["duration_status"], merged["cover_ref"],
                    merged["cover_width"], merged["cover_height"],
                    merged["cover_status"], merged["sample_count"],
                    merged["metadata_status"], revision, meta_hash,
                    now, now, str(work.get("metadata_status") or ""), now,
                ),
            )

            # Replace the work's normalized child rows atomically with the merged set.
            conn.execute("DELETE FROM source_work_properties WHERE source_id=? AND work_key=?", (source_id, work_key))
            conn.execute("DELETE FROM source_work_tags WHERE source_id=? AND work_key=?", (source_id, work_key))
            conn.execute("DELETE FROM source_work_fields WHERE source_id=? AND work_key=?", (source_id, work_key))
            seen_props: set[tuple[str, str, str, str]] = set()
            for p in merged["properties"]:
                if not isinstance(p, dict):
                    continue
                role = str(p.get("role") or "")
                name = str(p.get("name") or "").strip()[:120]
                if role not in workmeta.PROPERTY_ROLES or not name:
                    continue
                ident = workmeta.property_identity(
                    p.get("property_id"), name, bool(p.get("legacy")))
                legacy = 1 if ident["kind"] == "legacy" else 0
                pid = str(ident.get("property_id") or "")
                name_key = str(ident.get("name_key") or "")
                key = (role, pid, name, name_key)
                if key in seen_props:
                    continue
                seen_props.add(key)
                conn.execute(
                    """INSERT INTO source_work_properties
                       (source_id, work_key, role, property_id, name, name_key, legacy, observed_at, revision)
                       VALUES (?,?,?,?,?,?,?,?,?)""",
                    (source_id, work_key, role, pid, name, name_key, legacy, now, revision),
                )
                stats["work_properties"] += 1
                if not legacy:
                    conn.execute(
                        """INSERT INTO source_properties
                           (source_id, role, property_id, name, first_seen_at, last_seen_at, updated_at)
                           VALUES (?,?,?,?,?,?,?)
                           ON CONFLICT(source_id, role, property_id) DO UPDATE SET
                               name=excluded.name, last_seen_at=excluded.last_seen_at, updated_at=excluded.updated_at""",
                        (source_id, role, pid, name, now, now, now),
                    )

            for tag in merged["tags"]:
                tag = str(tag).strip()[:80]
                if not tag:
                    continue
                conn.execute(
                    "INSERT OR IGNORE INTO source_work_tags (source_id, work_key, tag, tag_key, observed_at) VALUES (?,?,?,?,?)",
                    (source_id, work_key, tag, tag.casefold()[:80], now),
                )
                stats["work_tags"] += 1

            for field, ev in merged["fields"].items():
                conn.execute(
                    """INSERT INTO source_work_fields
                       (source_id, work_key, field, status, source, reason, raw_value,
                        observed_at, revision, truncated, attempt_status, attempt_at)
                       VALUES (?,?,?,?,?,?,?,?,?,?,?,?)""",
                    (source_id, work_key, field, ev["status"], ev["source"], ev["reason"],
                     ev["raw_value"], int(ev.get("observed_at") or now), int(ev.get("revision") or revision),
                     1 if ev.get("truncated") else 0,
                     str(ev.get("attempt_status") or ""), int(ev.get("attempt_at") or 0)),
                )
                stats["work_fields"] += 1

            for infohash in work.get("hashes") or []:
                infohash = str(infohash or "").strip().lower()
                if not infohash:
                    continue
                cur = conn.execute(
                    """INSERT OR IGNORE INTO source_work_versions
                       (source_id, work_key, infohash, first_at, last_at)
                       SELECT ?, ?, ?, ?, ?
                       WHERE EXISTS (SELECT 1 FROM source_items WHERE source_id=? AND infohash=?)""",
                    (source_id, work_key, infohash, now, now, source_id, infohash),
                )
                if cur.rowcount:
                    stats["work_versions_linked"] += 1
                else:
                    conn.execute(
                        "UPDATE source_work_versions SET last_at=? WHERE source_id=? AND work_key=? AND infohash=?",
                        (now, source_id, work_key, infohash),
                    )
        # Relations are inserted after every work row exists, so a similar id that
        # is also in this batch can link; unknown ids are never fetched.  The
        # merged set already applied the authoritative-empty / truncated-union
        # rules, so a partial list cannot wipe stored relations.
        for work in works:
            work_key = workmeta.work_key_for(work.get("work_key") or work.get("work_id"))
            conn.execute(
                "DELETE FROM source_work_relations WHERE source_id=? AND work_key=?",
                (source_id, work_key),
            )
        for work in works:
            work_key = workmeta.work_key_for(work.get("work_key") or work.get("work_id"))
            for related in merged_similar.get(work_key, []):
                rel_key = workmeta.work_key_for(related)
                if not rel_key or rel_key == work_key:
                    continue
                exists = conn.execute(
                    "SELECT 1 FROM source_works WHERE source_id=? AND work_key=?",
                    (source_id, rel_key),
                ).fetchone()
                if not exists:
                    stats["work_relations_missing"] += 1
                    continue
                conn.execute(
                    """INSERT OR IGNORE INTO source_work_relations
                       (source_id, work_key, related_work_key, relation, observed_at)
                       VALUES (?,?,?,?,?)""",
                    (source_id, work_key, rel_key, "similar", now),
                )
                stats["work_relations_local"] += 1
        stats["work_metadata_only"] = int(conn.execute(
            """SELECT COUNT(*) FROM source_works w
               WHERE w.source_id=? AND NOT EXISTS (
                   SELECT 1 FROM source_work_versions v
                   WHERE v.source_id=w.source_id AND v.work_key=w.work_key)""",
            (source_id,),
        ).fetchone()[0])
    if stats_out is not None:
        stats_out.update(stats)
    return stats


def touch_site_ranks(pairs: Iterable[tuple[str, int]], at: int | None = None,
                    source_id: int | None = None, category_id: str | None = None,
                    category_name: str | None = None) -> int:
    """记下条目在番号站列表页的位次（0 = 第一页第一条）。

    站点会不断把老条目重新顶到首页，所以「最新」不能只靠 first_seen。
    被 has_code / skip_codes 跳过、没进详情页的条目也要更新，否则它们的位次永远停在上一次。
    """
    now = int(at or time.time())
    # pairs 允许 (番号, 位次) 或 (番号, 位次, 发售日)：站点列表上那天的日期就是发售日，
    # 同一个番号先在 nyaa 入库时那行只有「上传时刻」，站点视图要靠这一列才跟站点对得上。
    rows: list[tuple[int, int, str, int | None]] = []
    seen_keys: set[str] = set()
    for pair in pairs:
        code, rank = pair[0], pair[1]
        release = pair[2] if len(pair) > 2 else None
        text = str(code or "").strip()
        if not text:
            continue
        key = db.source_lookup_key(text)
        if not key or key in seen_keys:
            continue
        try:
            rows.append((int(rank), now, key, int(release) if release else None))
        except (TypeError, ValueError):
            continue
        seen_keys.add(key)
    if not rows and not source_id:
        return 0
    with db.session() as conn:
        # 位次只写 site_codes（按源隔离）。以前顺手 UPDATE torrents 会让 nyaa 那边
        # 的同一行也带上「JavDB 第 N 位 + 刚更新」，nyaa 视图的卡片就变成「更新 刚刚」。
        if source_id and not category_name:
            # 调用方没给分类就按来源自己的 scope 补（JavDB：有碼/無碼），
            # 免得站内条目落到 nyaa 的「Real Life - Videos」上
            from .sites import JD_SCOPE_LABEL

            src = conn.execute(
                "SELECT kind, params FROM sources WHERE id = ?", (source_id,)
            ).fetchone()
            if src and src["kind"] == "javdb":
                try:
                    scope = str((json.loads(src["params"] or "{}") or {}).get("scope") or "censored")
                except ValueError:
                    scope = "censored"
                category_id = category_id or scope
                category_name = JD_SCOPE_LABEL.get(scope)
        if source_id:
            # A completed list sample becomes the new current snapshot for this
            # source; codes absent from it retain historical rank/rank_at but are
            # no longer current. Same-round duplicates were first-wins above.
            conn.execute(
                "UPDATE site_codes SET site_rank_current=0 WHERE source_id=?",
                (int(source_id),),
            )
            if rows:
                conn.executemany(
                    """INSERT INTO site_codes (code_key, source_id, site_rank, site_rank_at,
                                              site_rank_current, first_at,
                                              category_id, category_name, release_at)
                       VALUES (?,?,?,?,1,?,?,?,?)
                       ON CONFLICT(code_key, source_id) DO UPDATE SET
                           site_rank=excluded.site_rank,
                           site_rank_at=excluded.site_rank_at,
                           site_rank_current=1,
                           category_id=COALESCE(excluded.category_id, site_codes.category_id),
                           category_name=COALESCE(excluded.category_name, site_codes.category_name),
                           release_at=COALESCE(excluded.release_at, site_codes.release_at)""",
                    [
                        (key, source_id, rank, now, now, category_id or None, category_name or None, release)
                        for rank, _at, key, release in rows
                    ],
                )
            # Same transaction: every completed sample advances a persistent
            # version even when the wall-clock timestamp is unchanged (same-second swap).
            conn.execute(
                "UPDATE sources SET rank_sample_version = COALESCE(rank_sample_version, 0) + 1 "
                "WHERE id=?",
                (int(source_id),),
            )
    return len(rows)


def list_torrents(*args: Any, **kwargs: Any) -> tuple[list[dict[str, Any]], int]:
    """包装 repo_list.list_torrents：搬运后仍在这里数慢查询。

    计数器是模块级变量，metrics.py 与 test_observability 都直接读它，
    所以计数必须在 repo 这一层结算。耗时读取 repo_list 本次调用在关联装配前
    写入的线程局部结果，不再读取并发共享的 LAST_MS；告警只含非敏感字段。
    """
    global SLOW_QUERIES
    rows, total = repo_list.list_torrents(*args, **kwargs)
    elapsed_ms = getattr(repo_list._LAST_CALL_MS, "value", None)
    if elapsed_ms is not None and elapsed_ms >= SLOW_QUERY_MS:
        with _SLOW_QUERY_LOCK:
            SLOW_QUERIES += 1
        sort_text, page_text, limit_text = _format_slow_query_fields(kwargs)
        logger.warning(
            "slow query list_torrents %.0f ms (sort=%s page=%s limit=%s)",
            elapsed_ms, sort_text, page_text, limit_text,
        )
    sid = int(kwargs.get("source_id") or kwargs.get("code_source_id") or 0)
    if sid and rows:
        rows = apply_source_evidence(rows, sid)
    pairs: list[tuple[int, str]] = []
    for r in rows:
        rid = sid or int(r.get("source_id") or 0)
        if rid and r.get("infohash"):
            pairs.append((rid, str(r.get("infohash"))))
    overrides = source_title_overrides(pairs) if pairs else {}
    for r in rows:
        rid = sid or int(r.get("source_id") or 0)
        ov = overrides.get((rid, str(r.get("infohash") or "")))
        original = str(r.get("title") or "")
        if ov:
            r["title_zh"] = ov["title_zh"]
            r["title_zh_status"] = ov["title_zh_status"]
            r["title_zh_source_id"] = ov.get("translation_source_id")
            r["title_original"] = ov.get("title_original") or original
            r["translation_status"] = ov.get("translation_status") or ov["title_zh_status"]
            r["translation_source_id"] = ov.get("translation_source_id")
            r["translation_revision_valid"] = bool(ov.get("translation_revision_valid"))
        else:
            # 无来源上下文时绝不泄露另一个来源的译文。
            r["title_zh"] = None
            r["title_zh_status"] = "original"
            r["title_zh_source_id"] = None
            r["title_original"] = original
            r["translation_status"] = "original"
            r["translation_source_id"] = None
            r["translation_revision_valid"] = False
    return rows, total


def source_item_count(source_id: int) -> int:
    """某个源在 source_items 里有多少条（补历史时的进度基准）。

    这里刻意不用 list_torrents：补历史只需要「这个源已经抓了多少条」，
    而 list_torrents 要折叠版本、再算下载过滤，23k 行时一次 30–90ms，
    在抓取刚写完的冷缓存上会飙到 500ms，慢查询告警就是它自己打出来的。
    """
    with db.session() as conn:
        row = conn.execute(
            "SELECT COUNT(*) AS c FROM source_items WHERE source_id = ?",
            (source_id,),
        ).fetchone()
    return int(row["c"] if row else 0)


def source_counts() -> dict[int, int]:
    """每个订阅源在库里有多少条（首页源切换条用）。"""
    with db.session() as conn:
        rows = conn.execute(
            """SELECT si.source_id, COUNT(*) AS c FROM source_items si
                 JOIN torrents t ON t.infohash = si.infohash
                GROUP BY si.source_id"""
        ).fetchall()
    return {int(r["source_id"]): int(r["c"]) for r in rows}


def category_counts() -> dict[str, int]:
    """库里有几条属于各分类（给分类下拉显示数量）。"""
    with db.session() as conn:
        rows = conn.execute(
            "SELECT category_id, COUNT(*) AS c FROM torrents WHERE category_id IS NOT NULL GROUP BY category_id"
        ).fetchall()
    return {r["category_id"]: int(r["c"]) for r in rows}


def _prec_rank(value: Any) -> int:
    return {"second": 4, "minute": 3, "hour": 2, "day": 1}.get(str(value or ""), 0)


def _time_zone(source: Any):
    return time_evidence.source_timezone(source)


def _calendar_date(ts: int, source: Any) -> str:
    return time_evidence.calendar_date(ts, source)


def time_compatible(ts_a: Any, prec_a: Any, src_a: Any, ts_b: Any, prec_b: Any, src_b: Any) -> bool:
    """Whether two trusted publish-time observations can describe one instant.

    - same calibrated precision (>= second): exact timestamp equality;
    - day + day: same calendar date, each in its own source timezone;
    - day + more precise: the precise instant's calendar date in the day
      evidence's source timezone equals the day string.

    Unknown precision never certificates compatibility.
    """
    a, b = int(ts_a or 0), int(ts_b or 0)
    if a <= 0 or b <= 0:
        return True
    pa, pb = str(prec_a or ""), str(prec_b or "")
    if pa not in ("day", "hour", "minute", "second") or pb not in ("day", "hour", "minute", "second"):
        return False
    if pa == "day" and pb == "day":
        return _calendar_date(a, src_a) == _calendar_date(b, src_b)
    if pa == "day":
        return _calendar_date(b, src_a) == _calendar_date(a, src_a)
    if pb == "day":
        return _calendar_date(a, src_b) == _calendar_date(b, src_b)
    coarsest = pa if _prec_rank(pa) <= _prec_rank(pb) else pb
    if coarsest == "second":
        return a == b
    if coarsest == "minute":
        return a // 60 == b // 60
    if coarsest == "hour":
        return a // 3600 == b // 3600
    return False


def reconcile_time(old: dict[str, Any] | None, posted: int, kind: str, prec: str, src: str,
                   conflict: int, raw: str) -> tuple[int, str, str, str, int, str]:
    """Merge one trusted-time observation into an existing evidence record.

    Conflicting trusted evidence is never adopted over the first observation;
    only a compatible refinement of precision (day -> exact) is adopted.
    """
    posted = int(posted or 0)
    raw = str(raw or "")[:_TIME_RAW_LIMIT]
    new_trusted = kind == "source_published" and posted > 0
    if not old:
        return posted, kind, prec, src, (1 if conflict else 0), raw
    old_ts = int(old.get("posted_at") or 0)
    old_kind = str(old.get("time_kind") or "")
    old_prec = str(old.get("time_precision") or "unknown")
    old_src = str(old.get("time_source") or "unknown")
    old_raw = str(old.get("time_raw") or "")[:_TIME_RAW_LIMIT]
    old_conflict = int(old.get("time_conflict") or 0)
    old_trusted = old_kind == "source_published" and old_ts > 0
    new_conflict = 1 if conflict else 0
    adopt = False
    if new_trusted:
        if old_trusted:
            if time_compatible(old_ts, old_prec, old_src, posted, prec, src):
                if _prec_rank(prec) > _prec_rank(old_prec):
                    adopt = True
            else:
                new_conflict = 1
        elif not old_kind:
            adopt = True
        else:
            # Existing record is an untrusted proxy (first_seen/unknown): a
            # trusted source publish time supersedes it.
            adopt = True
    elif not old_kind and kind:
        adopt = True
    final_conflict = 1 if (old_conflict or new_conflict) else 0
    if adopt:
        return posted, kind, prec, src, final_conflict, _result_time_raw(
            old_raw, raw, final_conflict
        )
    if final_conflict and raw and old_raw:
        raw = _combine_time_raw(old_raw, raw)
    elif not raw:
        raw = old_raw
    if not old_kind:
        return (old_ts or posted), (kind or old_kind), prec, src, final_conflict, raw
    if old_ts <= 0 and posted > 0 and kind == "source_published":
        return posted, kind, prec, src, final_conflict, raw
    return old_ts or posted, old_kind, old_prec, old_src, final_conflict, raw


def send_evidence_rev(row: dict[str, Any], source_id: int | None = None) -> str:
    """Critical evidence for sending: identity/source/size only.

    Quality labels, time metadata, titles and tags are display-only and may
    change without invalidating a send decision.
    """
    payload = {
        "source_id": int(source_id) if source_id else None,
        "infohash": str(row.get("infohash") or "").lower(),
        "code_key": row.get("code_key") or "",
        "size_bytes": int(row.get("size_bytes") or 0),
        "size_conflict": int(row.get("size_conflict") or 0),
        "magnet": row.get("magnet") or "",
        "source_kind": row.get("source_kind") or "",
    }
    raw = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:32]


def evidence_rev(row: dict[str, Any], source_id: int | None = None) -> str:
    """Stable revision of send-critical evidence.

    Only identity/source/size matter for sending. Quality labels, time,
    titles and tags are display-only and never invalidate a send decision.
    """
    return send_evidence_rev(row, source_id)


def apply_source_evidence(rows: list[dict[str, Any]], source_id: int | None) -> list[dict[str, Any]]:
    """Overlay per-source version evidence on torrent rows (never global writes).

    Source evidence is isolated: when a source has no own size/title/tags/time, the
    field is unknown — it must not silently borrow the global/another source value.
    """
    if not rows:
        return rows
    if not source_id:
        for row in rows:
            row["evidence_source"] = "global"
            row["evidence_rev"] = evidence_rev(row, None)
        return rows
    hashes = [str(r.get("infohash") or "") for r in rows if r.get("infohash")]
    if not hashes:
        return rows
    ev: dict[str, dict[str, Any]] = {}
    computed: dict[str, tuple[str, str, bool]] = {}
    site_by_norm: dict[str, dict[str, Any]] = {}
    with db.session() as conn:
        kind_row = conn.execute("SELECT kind, enabled FROM sources WHERE id=?", (int(source_id),)).fetchone()
        kind = str(kind_row["kind"] or "") if kind_row else ""
        source_enabled = bool(kind_row and int(kind_row["enabled"] or 0))
        for start in range(0, len(hashes), 400):
            chunk = hashes[start:start + 400]
            marks = ",".join("?" for _ in chunk)
            for row in conn.execute(
                f"""SELECT si.infohash, si.first_at, si.posted_at, si.title, si.url,
                           si.time_kind, si.time_precision, si.time_source, si.size_bytes,
                           si.magnet, si.version_tags, si.work_title, si.size_conflict,
                           si.version_title_raw, si.quality_evidence, si.quality_conflict,
                           si.time_conflict, si.size_raw, si.time_raw, si.source_code_key,
                           si.magnet_id, si.is_hd, si.has_subtitle,
                           si.tags, si.tags_state, si.maker, si.maker_state,
                           si.category_id, si.category_name, si.source_scope,
                           si.category_evidence, si.source_code_state,
                           t.source_id AS global_source_id
                    FROM source_items si
                    LEFT JOIN torrents t ON t.infohash = si.infohash
                    WHERE si.source_id=? AND si.infohash IN ({marks})""",
                tuple([int(source_id)] + chunk),
            ).fetchall():
                ev[str(row["infohash"])] = dict(row)
        for h, item in ev.items():
            is_non_owner = int(item.get("global_source_id") or 0) != int(source_id)
            ident = db.source_identity_value(
                item.get("source_code_key"), item.get("version_title_raw"), item.get("title"),
                is_non_owner=is_non_owner,
                source_code_state=item.get("source_code_state"),
            )
            display = db.source_display_value(
                item.get("source_code_key"), item.get("version_title_raw"), item.get("title"),
                is_non_owner=is_non_owner,
                source_code_state=item.get("source_code_state"),
            )
            computed[h] = (ident, display, is_non_owner)
        if kind == "javdb":
            identities = sorted({ident for ident, _d, _n in computed.values() if ident})
            for start in range(0, len(identities), 400):
                chunk = identities[start:start + 400]
                marks = ",".join("?" for _ in chunk)
                for sc in conn.execute(
                    f"""SELECT code_key, category_id, category_name, site_rank,
                               site_rank_at, site_rank_current
                          FROM site_codes
                         WHERE source_id=? AND suk_code_key(code_key) IN ({marks})""",
                    tuple([int(source_id)] + chunk),
                ).fetchall():
                    norm = db._sql_code_key(sc["code_key"])
                    cat_id = str(sc["category_id"] or "").strip() or None
                    cat_name = str(sc["category_name"] or "").strip() or None
                    if not norm or (not cat_id and not cat_name):
                        continue
                    rank = sc["site_rank"]
                    rank_at = int(sc["site_rank_at"] or 0)
                    current = bool(int(sc["site_rank_current"] or 0)) and rank is not None and rank_at > 0
                    score = (
                        0 if current else 1,
                        0 if rank is not None else 1,
                        0 if str(sc["code_key"] or "") == norm else 1,
                        -rank_at,
                        str(sc["code_key"] or ""),
                    )
                    prev = site_by_norm.get(norm)
                    if prev is None or score < prev["_score"]:
                        site_by_norm[norm] = {
                            "_score": score, "category_id": cat_id, "category_name": cat_name,
                        }
    for row in rows:
        item = ev.get(str(row.get("infohash") or ""))
        row["source_id"] = int(source_id)
        row["source_enabled"] = source_enabled
        if not item:
            # No relation/evidence for this source: expose nothing from other sources.
            row["evidence_source"] = "missing"
            row["evidence_rev"] = ""
            row["source_kind"] = kind or None
            row["source_first_seen"] = None
            row["title"] = ""
            row["title_original"] = ""
            row["code"] = None
            row["code_key"] = None
            row["_source_identity"] = ""
            row["_source_display"] = ""
            row["tags"] = ""
            row["maker"] = None
            row["category_id"] = None
            row["category_name"] = None
            row["source_scope"] = None
            row["work_title"] = ""
            row["version_tags"] = ""
            row["version_title_raw"] = None
            row["quality_evidence"] = None
            row["quality_conflict"] = 0
            row["time_conflict"] = 0
            row["size_raw"] = ""
            row["time_raw"] = ""
            row["magnet"] = ""
            row["view_url"] = ""
            row["source_code_key"] = ""
            row["site_source_code_key"] = ""
            row["source_code_state"] = ""
            row["magnet_id"] = ""
            row["is_hd"] = None
            row["has_subtitle"] = None
            row["size_bytes"] = 0
            row["size_conflict"] = 0
            row["payload_key"] = None
            row["payload_count"] = 1
            row["sibling_infohashes"] = []
            row["torrent_posted_at"] = None
            row["source_published_at"] = None
            row["time_kind"] = "unknown"
            row["time_precision"] = "unknown"
            row["time_source"] = "unknown"
            continue
        row["evidence_source"] = "source"
        row["source_kind"] = kind or row.get("source_kind")
        row["size_bytes"] = int(item.get("size_bytes") or 0)
        row["size_conflict"] = int(item.get("size_conflict") or 0)
        si_title = item.get("title") or ""
        row["title"] = si_title
        row["title_original"] = si_title
        row["tags"] = item.get("tags") or ""
        row["maker"] = item.get("maker") or None
        ident, display, _is_non_owner = computed.get(
            str(row.get("infohash") or ""), ("", "", False)
        )
        site = site_by_norm.get(ident) if (kind == "javdb" and ident) else None
        cat_evidence = item.get("category_evidence")
        if str(cat_evidence or "").strip() == "site_codes" and not ident:
            cat_evidence = None
        cat_id, cat_name, scope = db.canonical_source_category(
            javdb=(kind == "javdb"),
            site_category_id=(site or {}).get("category_id"),
            site_category_name=(site or {}).get("category_name"),
            si_category_id=item.get("category_id"),
            si_category_name=item.get("category_name"),
            si_source_scope=item.get("source_scope"),
            category_evidence=cat_evidence,
        )
        row["category_id"] = cat_id
        row["category_name"] = cat_name
        row["source_scope"] = scope
        row["_source_identity"] = ident
        row["_source_display"] = display
        # DTO code_key keeps the source's own stored/display form (legacy callers
        # and exact-key send/deferred scopes expect it); normalized matching uses
        # source_identity_expr separately. Unproven legacy keys stay visible as
        # raw source_code_key evidence but never become code/code_key identity.
        row["code_key"] = display or None
        row["code"] = display or None
        row["payload_key"] = make_payload_key(
            display or None, str(row.get("infohash") or "").lower(),
            int(item.get("size_bytes") or 0),
        )
        raw_key = item.get("source_code_key") or ""
        row["source_code_key"] = raw_key
        row["site_source_code_key"] = raw_key
        row["source_code_state"] = item.get("source_code_state") or ""
        row["work_title"] = item.get("work_title") or ""
        row["version_tags"] = item.get("version_tags") or ""
        row["version_title_raw"] = item.get("version_title_raw")
        row["quality_evidence"] = item.get("quality_evidence")
        row["quality_conflict"] = int(item.get("quality_conflict") or 0)
        row["time_conflict"] = int(item.get("time_conflict") or 0)
        row["size_raw"] = item.get("size_raw") or ""
        row["time_raw"] = item.get("time_raw") or ""
        row["magnet"] = item.get("magnet") or ""
        # A source-local detail URL is usable only with verified source work
        # identity evidence; otherwise keep no usable address for this source.
        row["view_url"] = (item.get("url") or "") if ident else ""
        row["magnet_id"] = item.get("magnet_id") or ""
        row["is_hd"] = item.get("is_hd")
        row["has_subtitle"] = item.get("has_subtitle")
        # Conflicting time evidence is not trusted: keep raw evidence only.
        if int(item.get("time_conflict") or 0):
            row["torrent_posted_at"] = None
            row["source_published_at"] = None
            row["time_kind"] = "unknown"
            row["time_precision"] = "unknown"
            row["time_source"] = item.get("time_source") or "unknown"
        elif item.get("time_kind") == "source_published" and int(item.get("posted_at") or 0) > 0:
            src_name = item.get("time_source") or "unknown"
            row["source_published_at"] = int(item["posted_at"])
            row["torrent_posted_at"] = (
                None if str(src_name).startswith("javbus") else int(item["posted_at"])
            )
            row["time_kind"] = "source_published"
            row["time_precision"] = item.get("time_precision") or "unknown"
            row["time_source"] = src_name
        else:
            row["torrent_posted_at"] = None
            row["source_published_at"] = None
            row["time_kind"] = item.get("time_kind") or "unknown"
            row["time_precision"] = item.get("time_precision") or "unknown"
            row["time_source"] = item.get("time_source") or "unknown"
        row["source_first_seen"] = int(item["first_at"]) if item.get("first_at") else None
        row["evidence_rev"] = evidence_rev(row, int(source_id))
    return rows


def _normalize_code_key_list(keys: Iterable[str]) -> list[str]:
    out: dict[str, None] = {}
    for raw in keys:
        text = str(raw or "").strip()
        if not text:
            continue
        norm = db.source_lookup_key(text) or text.upper()
        out[norm] = None
    return list(out)


def versions_for_codes(code_keys: list[str], source_id: int | None = None, *, rel_start: int | None = None, rel_anchor: int | None = None) -> dict[str, list[dict[str, Any]]]:
    """Batch version rows for card recommendations (avoids one query per code).

    With source_id, only versions observed by that source participate, and that
    source's own size/title/tags/time evidence is overlaid on the shared row.
    The extra columns mirror the feed's per-row filters (rating, year, download
    ledger, enabled relation, JavDB site category) so scope_versions evaluates
    the same candidate set as list_torrents.
    """
    keys = [str(k) for k in dict.fromkeys(code_keys) if k]
    if not keys:
        return {}
    resolved = identity.resolve_many(keys)
    query_keys = sorted({key for item in resolved.values() for key in item.get("keys") or []})
    if source_id:
        # Collapse display aliases before chunking, so a group that straddles
        # two SQL batches never yields the same source relation twice.
        query_keys = _normalize_code_key_list(query_keys)
    if not query_keys:
        return {k: [] for k in keys}
    collected: list[dict[str, Any]] = []
    with db.session() as conn:
        for start in range(0, len(query_keys), 200):
            chunk = query_keys[start:start + 200]
            marks = ",".join("?" for _ in chunk)
            params: list[Any] = [rel_start, rel_start, rel_anchor, rel_anchor]
            select_extra = ""
            joins = ""
            where_sql = f" WHERE t.code_key IN ({marks})"
            if source_id:
                batch_keys = chunk
                marks_batch = ",".join("?" for _ in batch_keys)
                select_extra += """, (
                           SELECT s.kind FROM source_items si JOIN sources s ON s.id=si.source_id
                           WHERE si.infohash=t.infohash AND si.source_id=? LIMIT 1
                       ) AS source_kind"""
                params.append(int(source_id))
                joins += (
                    " JOIN source_items si_rel ON si_rel.infohash=t.infohash"
                    " AND si_rel.source_id=?"
                )
                params.append(int(source_id))
                site_code_expr = db.source_identity_sql("si_rel", "t")
                joins += (
                    " LEFT JOIN ("
                    " SELECT * FROM ("
                    "  SELECT sc.*, suk_code_key(sc.code_key) AS _norm_key,"
                    "         MAX(sc.release_at) OVER ("
                    "           PARTITION BY sc.source_id, suk_code_key(sc.code_key)"
                    "         ) AS _max_release,"
                    "         ROW_NUMBER() OVER ("
                    "           PARTITION BY sc.source_id, suk_code_key(sc.code_key)"
                    "           ORDER BY"
                    "             CASE WHEN COALESCE(sc.site_rank_current,0)=1"
                    "                       AND sc.site_rank IS NOT NULL"
                    "                       AND sc.site_rank_at IS NOT NULL"
                    "                       AND sc.site_rank_at > 0 THEN 0 ELSE 1 END,"
                    "             CASE WHEN sc.site_rank IS NOT NULL THEN 0 ELSE 1 END,"
                    "             CASE WHEN sc.code_key = suk_code_key(sc.code_key) THEN 0 ELSE 1 END,"
                    "             COALESCE(sc.site_rank_at,0) DESC,"
                    "             sc.code_key ASC"
                    "         ) AS _rn"
                    "  FROM site_codes sc"
                    "  WHERE sc.source_id = ?"
                    "    AND suk_code_key(sc.code_key) IN (" + marks_batch + ")"
                    " ) WHERE _rn = 1 GROUP BY _norm_key"
                    ") sc ON sc._norm_key = " + site_code_expr
                )
                params.append(int(source_id))
                params.extend(batch_keys)
                select_extra += (
                    ", sc.category_id AS site_category_id, sc.category_name AS site_category_name,"
                    " sc._max_release AS site_release_at, " + site_code_expr + " AS _source_code_norm"
                )
                release_expr = "sc._max_release"
                wrel_join = ""
                where_sql = f" WHERE {site_code_expr} IN ({marks_batch})"
                params.extend(batch_keys)
            else:
                select_extra += """, (
                           SELECT s.kind FROM source_items si JOIN sources s ON s.id=si.source_id
                           WHERE si.infohash=t.infohash LIMIT 1
                       ) AS source_kind"""
                release_expr = "wrel.release_at"
                wrel_join = (
                    " LEFT JOIN (SELECT suk_code_key(code_key) AS code_key,"
                    " MAX(release_at) AS release_at FROM site_codes"
                    " WHERE release_at > 0 GROUP BY suk_code_key(code_key)) wrel"
                    " ON wrel.code_key=NULLIF(suk_code_key(t.code_key), '')"
                )
                params.extend(chunk)
            rows = conn.execute(
                f"""SELECT t.*, t.title AS _global_title, t.title_zh AS _global_title_zh,
                       cr.score AS rating, cr.votes AS rating_votes, cr.at AS rating_at, cr.status AS rating_status,
                       {release_expr} AS work_release_at,
                       EXISTS(SELECT 1 FROM source_items scx WHERE scx.infohash=t.infohash
                                 AND scx.size_conflict=1) AS size_conflict,
                       (EXISTS(SELECT 1 FROM source_items sx JOIN sources s ON s.id=sx.source_id
                                WHERE sx.infohash=t.infohash AND s.enabled=1)
                        OR EXISTS(SELECT 1 FROM sources s2 WHERE s2.id=t.source_id AND s2.enabled=1)) AS _rel_enabled,
                       (SELECT MAX(dc.last_at) FROM downloaded_codes dc
                         WHERE dc.code_key=t.code_key AND dc.blocked=1) AS _dc_blocked_last_at,
                       EXISTS(SELECT 1 FROM download_log d WHERE d.infohash=t.infohash
                                 AND d.status IN {_STATUS_SQL}) AS _dl_done,
                       (SELECT MAX(sx.first_at) FROM source_items sx
                          JOIN sources s ON s.id=sx.source_id
                         WHERE sx.infohash=t.infohash AND s.enabled=1
                           AND (? IS NULL OR sx.first_at >= ?)
                           AND (? IS NULL OR sx.first_at <= ?)) AS _rel_max_at,
                       (SELECT MIN(p.first_seen) FROM torrents p
                         WHERE p.code_key IS NOT NULL AND p.code_key=t.code_key) AS _code_first_seen,
                       EXISTS(SELECT 1 FROM downloaded_codes dc
                               WHERE dc.code_key=t.code_key) AS _code_downloaded
                       {select_extra}
                    FROM torrents t
                    LEFT JOIN code_ratings cr ON cr.code_key=t.code_key
                    {wrel_join}
                    {joins}
                    {where_sql}
                    ORDER BY t.code_key, t.size_bytes DESC""",
                tuple(params),
            ).fetchall()
            collected.extend(dict(row) for row in rows)
    apply_source_evidence(collected, source_id)
    apply_effective_titles(collected, source_id)
    if source_id:
        variant_counts: dict[str, int] = {}
        for row in collected:
            vkey = str(row.get("code_key") or f"h:{row.get('infohash')}")
            variant_counts[vkey] = variant_counts.get(vkey, 0) + 1
        for row in collected:
            vkey = str(row.get("code_key") or f"h:{row.get('infohash')}")
            row["variants"] = variant_counts[vkey]
    out: dict[str, list[dict[str, Any]]] = {k: [] for k in keys}
    if source_id:
        requested_norm = {
            requested: set(_normalize_code_key_list(item.get("keys") or [requested]))
            for requested, item in resolved.items()
        }
        for row in collected:
            row_norm = str(row.pop("_source_code_norm", "") or "")
            if not row_norm:
                row_norm = str(row.get("_source_identity") or "")
            if not row_norm and row.get("code_key"):
                norms = _normalize_code_key_list([row.get("code_key")])
                row_norm = norms[0] if norms else ""
            for requested, norms in requested_norm.items():
                if row_norm and row_norm in norms:
                    if (resolved[requested]["status"] == "ambiguous"
                            and str(row.get("code_key") or "").upper() != requested.upper()):
                        continue
                    out.setdefault(requested, []).append(row)
    else:
        for row in collected:
            for requested, item in resolved.items():
                if row["code_key"] in (item.get("keys") or []):
                    out.setdefault(requested, []).append(row)
    return out

def versions(code_key: str, source_id: int | None = None, *, rel_start: int | None = None, rel_anchor: int | None = None, alias_keys: list[str] | None = None, alias_status: str | None = None) -> list[dict[str, Any]]:
    """同一番号的所有版本，按体积从大到小。带 source_id 时只取该订阅源见过的版本。

    ``alias_keys`` is an explicit, evidence-verified key group supplied by the
    read-only identity resolver.  Callers that have not verified an alias keep
    the old exact-key behavior.
    """
    if source_id and alias_status is None and normalize_query(code_key):
        alias_status = identity.resolve_alias(code_key)["status"]
    query_keys = [str(k) for k in dict.fromkeys(
        [code_key] if alias_status == "ambiguous" else alias_keys or [code_key]
    ) if k]
    marks = ",".join("?" for _ in query_keys)
    if source_id:
        batch_keys = _normalize_code_key_list(query_keys)
        marks_batch = ",".join("?" for _ in batch_keys)
        site_code_expr = db.source_identity_sql("si_rel", "t")
        rel_join = (
            " JOIN source_items si_rel ON si_rel.infohash=t.infohash AND si_rel.source_id=?"
            " LEFT JOIN ("
            "  SELECT * FROM ("
            "   SELECT sc.*, suk_code_key(sc.code_key) AS _norm_key,"
            "          MAX(sc.release_at) OVER ("
            "            PARTITION BY sc.source_id, suk_code_key(sc.code_key)"
            "          ) AS _max_release,"
            "          ROW_NUMBER() OVER ("
            "            PARTITION BY sc.source_id, suk_code_key(sc.code_key)"
            "            ORDER BY"
            "              CASE WHEN COALESCE(sc.site_rank_current,0)=1"
            "                        AND sc.site_rank IS NOT NULL"
            "                        AND sc.site_rank_at IS NOT NULL"
            "                        AND sc.site_rank_at > 0 THEN 0 ELSE 1 END,"
            "              CASE WHEN sc.site_rank IS NOT NULL THEN 0 ELSE 1 END,"
            "              CASE WHEN sc.code_key = suk_code_key(sc.code_key) THEN 0 ELSE 1 END,"
            "              COALESCE(sc.site_rank_at,0) DESC,"
            "              sc.code_key ASC"
            "          ) AS _rn"
            "   FROM site_codes sc"
            "   WHERE sc.source_id = ?"
            "     AND suk_code_key(sc.code_key) IN (" + marks_batch + ")"
            "  ) WHERE _rn = 1 GROUP BY _norm_key"
            " ) sc ON sc._norm_key = " + site_code_expr
        )
        release_cols = (
            ", sc._max_release AS site_release_at, sc._max_release AS work_release_at,"
            " sc.category_id AS site_category_id, sc.category_name AS site_category_name"
        )
        where_sql = f" WHERE {site_code_expr} IN ({marks_batch})"
        params: tuple[Any, ...] = (
            rel_start, rel_start, rel_anchor, rel_anchor,
            int(source_id), int(source_id), *batch_keys,
        )
        if alias_status == "ambiguous":
            where_sql = " WHERE UPPER(" + db.source_display_sql("si_rel", "t") + ") = ?"
            params += (code_key.strip().upper(),)
        else:
            params += tuple(batch_keys)
    else:
        rel_join = ""
        release_cols = (
            ", (SELECT MAX(sc.release_at) FROM site_codes sc"
            " WHERE suk_code_key(sc.code_key)=NULLIF(suk_code_key(t.code_key), '')"
            " AND sc.release_at > 0) AS work_release_at"
        )
        where_sql = f" WHERE t.code_key IN ({marks})"
        params = (rel_start, rel_start, rel_anchor, rel_anchor, *query_keys)
    query_select = f"""SELECT t.*, (
                       SELECT s.kind FROM source_items si JOIN sources s ON s.id=si.source_id
                       WHERE si.infohash=t.infohash AND s.kind='javdb' LIMIT 1
                   ) AS source_kind,
                   EXISTS(SELECT 1 FROM source_items sc WHERE sc.infohash=t.infohash
                             AND sc.size_conflict=1) AS size_conflict,
                   EXISTS(SELECT 1 FROM download_log d WHERE d.infohash=t.infohash
                                   AND d.status IN {_STATUS_SQL}) AS downloaded,
                       (SELECT d.status FROM download_log d
                         WHERE d.infohash = t.infohash
                         ORDER BY d.added_at DESC, d.rowid DESC LIMIT 1) AS download_status,
                       (SELECT d.finished_at FROM download_log d
                         WHERE d.infohash = t.infohash AND d.finished_at IS NOT NULL
                         ORDER BY d.added_at DESC, d.rowid DESC LIMIT 1) AS download_finished_at,
                       EXISTS(SELECT 1 FROM torrents v JOIN download_log d
                                ON d.infohash = v.infohash
                               WHERE v.code_key IS NOT NULL AND v.code_key = t.code_key
                                 AND d.status IN {_STATUS_SQL}) AS code_downloaded,
                       (SELECT MAX(sx.first_at) FROM source_items sx
                          JOIN sources s ON s.id=sx.source_id
                         WHERE sx.infohash=t.infohash AND s.enabled=1
                           AND (? IS NULL OR sx.first_at >= ?)
                           AND (? IS NULL OR sx.first_at <= ?)) AS _rel_max_at,
                       (SELECT MIN(p.first_seen) FROM torrents p
                         WHERE p.code_key IS NOT NULL AND p.code_key=t.code_key) AS _code_first_seen,
                       EXISTS(SELECT 1 FROM downloaded_codes dc
                               WHERE dc.code_key=t.code_key) AS _code_downloaded
                       {release_cols}"""
    with db.session() as conn:
        rows = conn.execute(
            f"{query_select} FROM torrents t{rel_join}{where_sql} ORDER BY t.size_bytes DESC",
            params,
        ).fetchall()
    items = apply_source_evidence([dict(row) for row in rows], source_id)
    apply_effective_titles(items, source_id)
    if source_id:
        variant_counts: dict[str, int] = {}
        for row in items:
            vkey = str(row.get("code_key") or f"h:{row.get('infohash')}")
            variant_counts[vkey] = variant_counts.get(vkey, 0) + 1
        for row in items:
            vkey = str(row.get("code_key") or f"h:{row.get('infohash')}")
            row["variants"] = variant_counts[vkey]
    # 同一个 payload_key 的行其实是同一份文件（不同站/不同人重发），
    # 前端据此把「同尺寸 ×N」收成一组，别让人以为有 N 个不同版本。
    groups: dict[str, list[str]] = {}
    for row in items:
        key = row.get("payload_key")
        if key:
            groups.setdefault(key, []).append(row["infohash"])
    for row in items:
        key = row.get("payload_key")
        mates = [h for h in groups.get(key, []) if h != row["infohash"]] if key else []
        row["sibling_infohashes"] = mates
        row["payload_count"] = len(mates) + 1 if key else 1
    return items


def get(infohash: str) -> dict[str, Any] | None:
    with db.session() as conn:
        row = conn.execute("SELECT * FROM torrents WHERE infohash=?", (infohash,)).fetchone()
        if not row:
            return None
        data = dict(row)
        if data.get("source_id"):
            kind = conn.execute(
                "SELECT kind FROM sources WHERE id=?", (data["source_id"],)
            ).fetchone()
            data["source_kind"] = kind["kind"] if kind else None
        data["downloaded"] = bool(
            conn.execute(
                f"SELECT 1 FROM download_log WHERE infohash=? AND status IN {_STATUS_SQL}",
                (infohash,),
            ).fetchone()
        )
        last = conn.execute(
            """SELECT status, finished_at FROM download_log WHERE infohash=?
               ORDER BY added_at DESC, rowid DESC LIMIT 1""",
            (infohash,),
        ).fetchone()
        data["download_status"] = last["status"] if last else None
        done = conn.execute(
            "SELECT 1 FROM download_log WHERE infohash=? AND finished_at IS NOT NULL LIMIT 1",
            (infohash,),
        ).fetchone()
        data["download_finished_at"] = 1 if done else None
        code_key = data.get("code_key")
        sibling = None
        if code_key:
            sibling = conn.execute(
                "SELECT 1 FROM downloaded_codes WHERE code_key = ? LIMIT 1", (code_key,)
            ).fetchone()
        data["code_downloaded"] = bool(sibling)
    return data


def known_hashes(hashes: Iterable[str]) -> set[str]:
    """这一批 infohash 里哪些在 torrents 表里（下载页对账用，避免逐条 get）。"""
    clean = _clean_hashes(hashes)
    out: set[str] = set()
    if not clean:
        return out
    with db.session() as conn:
        for start in range(0, len(clean), 400):
            chunk = clean[start:start + 400]
            marks = ",".join("?" * len(chunk))
            rows = conn.execute(
                f"SELECT infohash FROM torrents WHERE infohash IN ({marks})", chunk
            ).fetchall()
            out.update(str(r["infohash"]) for r in rows)
    return out


def save_detail(infohash: str, *, desc_text: str, files: list[dict[str, str]],
                magnet: str | None, submitter: str | None,
                source_id: int | None = None) -> None:
    now = int(time.time())
    files_json = json.dumps(files, ensure_ascii=False)
    with db.session() as conn:
        owner_row = conn.execute(
            "SELECT source_id FROM torrents WHERE infohash=?", (infohash,)
        ).fetchone()
        owner = int(owner_row["source_id"]) if owner_row and owner_row["source_id"] else None
        update_global = source_id is None or (owner is not None and owner == int(source_id))
        if update_global:
            conn.execute(
                """UPDATE torrents SET desc_text=?, files_json=?, magnet=COALESCE(?, magnet),
                       submitter=COALESCE(?, submitter), detail_at=? WHERE infohash=?""",
                (desc_text, files_json, magnet, submitter, now, infohash),
            )
        if source_id is not None:
            _record_source_detail_fields(
                conn, int(source_id), infohash,
                {
                    "desc_text": desc_text,
                    "files_json": files_json,
                    "submitter": submitter,
                    "detail_at": now,
                },
                now,
            )


def set_cover(infohash: str, *, url: str | None, path: str | None, status: str,
              width: int | None = None, height: int | None = None,
              cover_hash: str | None = None) -> None:
    with db.session() as conn:
        conn.execute(
            """UPDATE torrents SET cover_url=?, cover_path=?, cover_status=?,
                   cover_w=COALESCE(?, cover_w), cover_h=COALESCE(?, cover_h),
                   cover_hash=COALESCE(?, cover_hash)
               WHERE infohash=?""",
            (url, path, status, width, height, cover_hash, infohash),
        )


def set_gallery(
    infohash: str, images: list[dict[str, Any]], status: str,
    *, source_id: int | None = None, input_key: str | None = None,
) -> None:
    now = int(time.time())
    if source_id is not None:
        fields: dict[str, Any] = {
            "gallery_json": json.dumps(images, ensure_ascii=False) if images else None,
            "gallery_status": status,
            "gallery_at": now,
        }
        if input_key is not None:
            fields["gallery_input"] = input_key
        with db.session() as conn:
            _record_source_detail_fields(conn, int(source_id), infohash, fields, now)
        return
    with db.session() as conn:
        conn.execute(
            "UPDATE torrents SET gallery_json=?, gallery_status=?, gallery_at=? WHERE infohash=?",
            (json.dumps(images, ensure_ascii=False) if images else None, status, now, infohash),
        )


def set_gallery_status(
    infohash: str, status: str, *, source_id: int | None = None,
) -> None:
    if source_id is not None:
        with db.session() as conn:
            _record_source_detail_fields(
                conn, int(source_id), infohash, {"gallery_status": status},
            )
        return
    with db.session() as conn:
        conn.execute("UPDATE torrents SET gallery_status=? WHERE infohash=?", (status, infohash))


def skip_covers(hashes: Iterable[str]) -> int:
    """把一批种子的封面直接标成「没有配图」。

    非 sukebei 的源（Knaben / TPB / 通用 RSS）给的是外站详情页：要么被
    Cloudflare 拦，要么干脆是 .torrent 直链，抓不出封面。与其让队列对每条
    发两轮请求再判失败（95 条要跑半小时），不如入库时一次标掉。
    """
    rows = list(hashes)
    if not rows:
        return 0
    marks = ",".join("?" * len(rows))
    with db.session() as conn:
        cur = conn.execute(
            f"""UPDATE torrents SET cover_status='none'
                 WHERE infohash IN ({marks}) AND COALESCE(cover_status,'pending') IN ('pending','idle')""",
            rows,
        )
        return cur.rowcount


def set_cover_status(infohash: str, status: str) -> None:
    with db.session() as conn:
        conn.execute("UPDATE torrents SET cover_status=? WHERE infohash=?", (status, infohash))


def fail_cover(infohash: str) -> str:
    with db.session() as conn:
        conn.execute("UPDATE torrents SET cover_attempts=cover_attempts+1 WHERE infohash=?",
                     (infohash,))
        row = conn.execute(
            "SELECT cover_attempts FROM torrents WHERE infohash=?", (infohash,)
        ).fetchone()
        attempts = row["cover_attempts"] if row else 99
        status = "missing" if attempts >= 2 else "pending"
        conn.execute("UPDATE torrents SET cover_status=? WHERE infohash=?", (status, infohash))
    return status


def reset_covers() -> list[str]:
    """把「失败 / 确认没图」的封面打回 pending，交给封面 worker 重抓。"""
    with db.session() as conn:
        rows = conn.execute(
            "SELECT infohash FROM torrents WHERE cover_status IN ('missing','none')"
        ).fetchall()
        conn.execute(
            "UPDATE torrents SET cover_status='pending', cover_attempts=0 "
            "WHERE cover_status IN ('missing','none')"
        )
    return [r["infohash"] for r in rows]


def repend_covers(hashes: Iterable[str]) -> int:
    """把指定封面打回 pending（修封面脚本用：广告图/横版图重抓）。"""
    items = _clean_hashes(hashes)
    if not items:
        return 0
    total = 0
    with db.session() as conn:
        for start in range(0, len(items), 400):
            chunk = items[start:start + 400]
            marks = ",".join("?" for _ in chunk)
            cur = conn.execute(
                f"UPDATE torrents SET cover_status='pending', cover_attempts=0 "
                f"WHERE infohash IN ({marks})",
                chunk,
            )
            total += cur.rowcount
    return total


def pending_covers(limit: int = 200) -> list[str]:
    with db.session() as conn:
        rows = conn.execute(
            """SELECT infohash FROM torrents
               WHERE cover_status='pending' AND cover_attempts < 2
               ORDER BY published_at DESC LIMIT ?""",
            (limit,),
        ).fetchall()
    return [r["infohash"] for r in rows]


def count_pending_covers() -> int:
    with db.session() as conn:
        row = conn.execute(
            "SELECT COUNT(*) AS n FROM torrents WHERE cover_status='pending'"
        ).fetchone()
    return int(row["n"] if row else 0)


def published_map(hashes: Iterable[str]) -> dict[str, int]:
    """批量取发布时间，给封面队列排优先级用（新种子先抓）。"""
    items = [h for h in hashes if h]
    if not items:
        return {}
    marks = ",".join("?" * len(items))
    with db.session() as conn:
        rows = conn.execute(
            f"SELECT infohash, published_at FROM torrents WHERE infohash IN ({marks})",
            items,
        ).fetchall()
    return {r["infohash"]: int(r["published_at"] or 0) for r in rows}


def has_code_in_source(code: str, source_id: int) -> bool:
    """这个番号在本源里是否已经有种子（按源判重，别的源有不算）。"""
    from .numbering import normalize_query

    key = normalize_query(code)
    if not key or not source_id:
        return False
    with db.session() as conn:
        return conn.execute(
            """SELECT 1 FROM torrents t
                 JOIN source_items si ON si.infohash = t.infohash AND si.source_id = ?
                WHERE t.code_key = ? LIMIT 1""",
            (source_id, key),
        ).fetchone() is not None


def codes_in_source(source_id: int) -> set[str]:
    """该源已有的全部番号（一次取回，供列表页判重时查内存 set）。

    `has_code_in_source` 是「一条一次查询」，一页 60 条、六页就是 360 次往返；
    抓一轮 9 个 javdb 源等于几千次 DB 调用。这里一次取回整源番号，查 set 即可。
    """
    if not source_id:
        return set()
    with db.session() as conn:
        return {
            row["code_key"]
            for row in conn.execute(
                """SELECT DISTINCT t.code_key FROM torrents t
                     JOIN source_items si ON si.infohash = t.infohash AND si.source_id = ?
                    WHERE t.code_key IS NOT NULL AND t.code_key != ''""",
                (source_id,),
            )
        }


def has_code(code: str) -> bool:
    """这个番号是否已经在库里（用来避免重复抓详情页）。"""
    from .numbering import normalize_query

    key = normalize_query(code)
    if not key:
        return False
    with db.session() as conn:
        return conn.execute("SELECT 1 FROM torrents WHERE code_key=? LIMIT 1", (key,)).fetchone() is not None


def magnet_for(infohash: str) -> str | None:
    with db.session() as conn:
        row = conn.execute("SELECT magnet FROM torrents WHERE infohash=?", (infohash,)).fetchone()
    return row["magnet"] if row else None


def reset_filters() -> int:
    """把还在下/已下完的任务标回「未过滤」，让 video filter 重新套一遍。"""
    with db.session() as conn:
        cur = conn.execute(
            "UPDATE download_log SET filtered_at=NULL WHERE status IN ('added', 'exists')"
        )
        return cur.rowcount


def log_download(infohash: str, *, qbit_hash: str | None, savepath: str, category: str,
                 status: str, error: str | None = None, only_video: bool = False) -> int:
    with db.session() as conn:
        cur = conn.execute(
            """INSERT INTO download_log(
                   infohash, qbit_hash, savepath, category, added_at, status, error, only_video)
               VALUES(?,?,?,?,?,?,?,?)""",
            (infohash, qbit_hash, savepath, category, int(time.time()), status, error,
             1 if only_video else 0),
        )
        return int(cur.lastrowid or 0)


def _clean_hashes(hashes: Iterable[str]) -> list[str]:
    """去重、转小写、丢掉空值；批量 SQL 的参数上限是 999，调用方按 400 分批。"""
    return sorted({str(h or "").lower() for h in hashes if h})


def complete_downloads(infohash: Iterable[str], *, finished_at: int | None = None) -> int:
    """把一批任务标成「已下载完成」，返回真正从 added/exists/stalled 迁移的行数。

    这里刻意不走 ``record_code``：完成不是一次新的下载，不能累加 ``times``，
    也不能刷新 ``last_at``——否则下载页每 3 秒轮询一次，台账每天被写上万次，
    首页 facets 的 ``MAX(last_at)`` 缓存会一直失效。
    """
    hashes = _clean_hashes(infohash)
    if not hashes:
        return 0
    now = int(finished_at or time.time())
    marks = ",".join("?" * len(hashes))
    with db.session() as conn:
        cur = conn.execute(
            f"""UPDATE download_log SET status='completed', finished_at=?
                 WHERE infohash IN ({marks}) AND status IN ('added','exists','stalled')""",
            (now, *hashes),
        )
        # 即使 download_log 早已是 completed，也把台账补到 completed（幂等）。
        conn.execute(
            f"""UPDATE downloaded_codes
                   SET status='completed', finished_at=COALESCE(?, finished_at)
                 WHERE status <> 'completed'
                   AND (infohash IN ({marks})
                        OR code_key IN (SELECT code_key FROM torrents WHERE infohash IN ({marks})))""",
            (now, *hashes, *hashes),
        )
        return cur.rowcount or 0


def active_download_hashes() -> set[str]:
    """台账里仍在队列/下载中的 infohash（停滞哨兵用来限定作用范围）。"""
    with db.session() as conn:
        rows = conn.execute(
            "SELECT DISTINCT infohash FROM download_log WHERE status IN ('added','exists','stalled')"
        ).fetchall()
    return {str(r["infohash"]).lower() for r in rows}


def mark_stalled(infohash: str, detail: str = "") -> None:
    """把某个任务标记成停滞；只改最近一条台账，不删除历史。"""
    with db.session() as conn:
        row = conn.execute(
            "SELECT rowid AS rid FROM download_log WHERE infohash=? "
            "ORDER BY added_at DESC, rowid DESC LIMIT 1",
            (infohash,),
        ).fetchone()
        if row:
            conn.execute(
                "UPDATE download_log SET status='stalled', error=? WHERE rowid=?",
                (detail[:300] or None, row["rid"]),
            )


def mark_removed(infohash: str) -> None:
    mark_removed_many([infohash])


def mark_removed_many(infohash: Iterable[str], *, removed_at: int | None = None) -> int:
    """把一批任务标成 removed。台账不删：下过就一直挡着，要重下得手动解除。

    **不写 ``downloaded_codes.last_at``**：隐藏条件用 ``last_at < hide_before``
    （打开列表的时间），qBittorrent 自动清理任务时把 last_at 刷成 now，会让
    本该隐藏的番号在会话中途重新冒出来，下一次刷新又消失——列表忽隐忽现的根因。
    """
    hashes = _clean_hashes(infohash)
    if not hashes:
        return 0
    marks = ",".join("?" * len(hashes))
    with db.session() as conn:
        cur = conn.execute(
            f"""UPDATE download_log SET status='removed'
                 WHERE infohash IN ({marks}) AND status IN ('added','completed')""",
            hashes,
        )
        conn.execute(
            f"""UPDATE downloaded_codes SET status='removed'
                 WHERE status <> 'removed'
                   AND (infohash IN ({marks})
                        OR code_key IN (SELECT code_key FROM torrents WHERE infohash IN ({marks})))""",
            (*hashes, *hashes),
        )
        return cur.rowcount or 0


def set_download_progress(pairs: Iterable[tuple[str, float]]) -> None:
    """记录 qBittorrent 任务进度（单事务批量写，只增不减）。

    任务被 qB 自动清理后就再也查不到 progress 了；没有这一步，
    「下完 → 自动删任务」永远只能显示「已添加过」。``pairs`` 是 (infohash, 0..1)。
    """
    rows = [(float(p), str(h or "").lower()) for h, p in pairs if h]
    if not rows:
        return
    with db.session() as conn:
        conn.executemany(
            "UPDATE download_log SET progress=MAX(COALESCE(progress, 0), ?) WHERE infohash=?",
            rows,
        )


def download_progress(infohash: Iterable[str]) -> dict[str, float]:
    """取这些 hash 已落库的最大进度；任务已从 qB 消失时用它判「下完没有」。"""
    hashes = _clean_hashes(infohash)
    if not hashes:
        return {}
    out: dict[str, float] = {}
    with db.session() as conn:
        for start in range(0, len(hashes), 400):
            chunk = hashes[start : start + 400]
            marks = ",".join("?" * len(chunk))
            rows = conn.execute(
                f"""SELECT infohash, MAX(COALESCE(progress, 0)) AS p
                      FROM download_log WHERE infohash IN ({marks})
                     GROUP BY infohash""",
                chunk,
            ).fetchall()
            out.update({r["infohash"]: float(r["p"] or 0) for r in rows})
    return out


def set_cover_hash_many(pairs: Iterable[tuple[str, str]]) -> int:
    """给存量封面补 cover_hash（修图脚本用；文件本身没变，只是补上内容摘要）。"""
    rows = [(str(digest), str(h or "").lower()) for h, digest in pairs if h and digest]
    if not rows:
        return 0
    with db.session() as conn:
        conn.executemany("UPDATE torrents SET cover_hash=? WHERE infohash=?", rows)
    return len(rows)


def banner_hash(cover_hash: str, *, min_codes: int = 5) -> bool:
    """同一张图被足够多个不同番号复用 → 视为站点广告图。"""
    if not cover_hash:
        return False
    with db.session() as conn:
        row = conn.execute(
            """SELECT COUNT(DISTINCT COALESCE(code_key, 'h:' || infohash)) AS n
                 FROM torrents WHERE cover_hash=?""",
            (cover_hash,),
        ).fetchone()
    return bool(row and row["n"] >= min_codes)


def finish_code_for(infohash: str, *, finished_at: int | None = None) -> None:
    """单个 infohash 的完成写入（下载详情页等只处理一条时用）。"""
    complete_downloads([infohash], finished_at=finished_at)


def reconcile_downloads(present: set[str]) -> dict:
    """拿 qBittorrent 当前任务列表对一遍账，双向纠错。

    平时只有单向的 ``mark_removed``（qbit 里看不到就记 removed）。三个场景会让它记错：

    * qBittorrent 那一瞬间连不上，或者在「最近添加」的两分钟保护期外抖了一下；
    * 用户在 qBittorrent 里删了任务又手工加回来；
    * 早先版本按 hash 比对时大小写不一（现在已经统一 lower，但旧记录还在）。

    记错之后记录永远不会自己回来——``mark_removed`` 只把 added/completed 往下调，没有反向。
    这个函数把两个方向都过一遍：还在 qbit 里的 ``removed`` 恢复成 ``added``/``completed``，
    qbit 里确实没有的 ``added``/``completed`` 落成 ``removed``。

    ``downloaded_codes`` 的台账跟着一起纠正：它决定「下过的番号挡不挡重新下载」，
    只在 ``download_log`` 里改会让两边说法不一致。
    """
    present = {str(h or "").lower() for h in present if h}
    now = int(time.time())
    stats: dict[str, Any] = {"checked": 0, "restored": 0, "removed": 0,
                             "restored_keys": 0, "uncertain_confirmed": 0}
    confirmed_uncertain: list[str] = []
    with db.session() as conn:
        rows = conn.execute(
            "SELECT infohash, status FROM download_log "
            "WHERE status IN ('added','completed','removed','uncertain')"
        ).fetchall()
        stats["checked"] = len(rows)
        to_remove: list[str] = []
        to_restore: list[str] = []
        for row in rows:
            infohash = str(row["infohash"] or "").lower()
            status = str(row["status"] or "")
            if status == "uncertain":
                # A missing hash never proves that a post-submit attempt failed;
                # only a present exact hash may settle this row.
                if infohash in present and infohash not in confirmed_uncertain:
                    confirmed_uncertain.append(infohash)
                continue
            if status == "removed" and infohash in present:
                to_restore.append(infohash)
            elif status in ("added", "completed") and infohash not in present:
                to_remove.append(infohash)

        for infohash in to_remove:
            conn.execute(
                "UPDATE download_log SET status='removed' WHERE infohash=?", (infohash,)
            )
            conn.execute(
                """UPDATE downloaded_codes SET status='removed', last_at=?
                   WHERE infohash=? OR code_key IN (
                         SELECT code_key FROM torrents WHERE infohash=?)""",
                (now, infohash, infohash),
            )
        for infohash in to_restore:
            # 恢复时的状态按「有没有真正下完」定：台账里记过 finished_at 就算 completed
            done = conn.execute(
                """SELECT 1 FROM downloaded_codes
                   WHERE finished_at IS NOT NULL
                     AND code_key IN (SELECT code_key FROM torrents WHERE infohash=?)
                   LIMIT 1""",
                (infohash,),
            ).fetchone()
            status = "completed" if done else "added"
            conn.execute(
                "UPDATE download_log SET status=? WHERE infohash=?", (status, infohash)
            )
            cur = conn.execute(
                """UPDATE downloaded_codes SET status=?, last_at=?
                   WHERE status='removed'
                     AND (infohash=? OR code_key IN (
                           SELECT code_key FROM torrents WHERE infohash=?))""",
                (status, now, infohash, infohash),
            )
            stats["restored_keys"] += cur.rowcount or 0
        for infohash in confirmed_uncertain:
            cur = conn.execute(
                """UPDATE download_log
                      SET status='exists', qbit_hash=?,
                          error='qBittorrent 对账确认已存在'
                    WHERE infohash=? AND status='uncertain'""",
                (infohash, infohash),
            )
            if not cur.rowcount:
                continue
            stats["uncertain_confirmed"] += 1
            trow = conn.execute(
                "SELECT code, code_key, title FROM torrents WHERE infohash=?", (infohash,)
            ).fetchone()
            if trow:
                key = trow["code_key"] or normalize_query(trow["code"] or "")
                if key:
                    conn.execute(
                        """INSERT INTO downloaded_codes(
                               code_key, code, infohash, title, status, blocked, times,
                               first_at, last_at, finished_at)
                           VALUES(?,?,?,?,?,1,1,?,?,NULL)
                           ON CONFLICT(code_key) DO UPDATE SET
                               code        = COALESCE(NULLIF(excluded.code, ''), code),
                               infohash    = COALESCE(excluded.infohash, infohash),
                               title       = COALESCE(excluded.title, title),
                               status      = excluded.status,
                               blocked     = 1,
                               times       = times + 1,
                               last_at     = excluded.last_at""",
                        (str(key), str(trow["code"] or key), infohash,
                         str(trow["title"] or ""), "exists", now, now),
                    )
        stats["removed"] = len(to_remove)
        stats["restored"] = len(to_restore)
        stats["confirmed_uncertain"] = confirmed_uncertain
    return stats


def adopt_download(infohash: str, *, savepath: str = "", category: str = "",
                   status: str = "added") -> bool:
    """qBittorrent 里已经有这个任务、但我们没记过（用户手动加的）——补一条记录。

    只对库里存在的种子调用，避免把别人的任务算进本项目。
    """
    with db.session() as conn:
        exists = conn.execute(
            "SELECT 1 FROM download_log WHERE infohash=? LIMIT 1", (infohash,)
        ).fetchone()
        if exists:
            return False
        conn.execute(
            """INSERT INTO download_log(
                   infohash, qbit_hash, savepath, category, added_at, status, error, only_video)
               VALUES(?,?,?,?,?,?,?,?)""",
            (infohash, infohash, savepath, category, int(time.time()), status, None, 0),
        )
    record_code_for(infohash, status=status)
    return True


def record_code(code_key: str, code: str, *, infohash: str | None = None,
                title: str | None = None, status: str = "added",
                finished_at: int | None = None) -> None:
    """把「这个番号发去下载了」写进台账。

    同一个番号再次发送只累加 times / 刷新 last_at，并把 blocked 重置为 1
    （用户可能先解除过、后来又下了一次）。title 只留作人工核对，不参与匹配。
    """
    if not code_key:
        return
    now = int(time.time())
    with db.session() as conn:
        conn.execute(
            """INSERT INTO downloaded_codes(
                   code_key, code, infohash, title, status, blocked, times,
                   first_at, last_at, finished_at)
               VALUES(?,?,?,?,?,1,1,?,?,?)
               ON CONFLICT(code_key) DO UPDATE SET
                   code        = COALESCE(NULLIF(excluded.code, ''), code),
                   infohash    = COALESCE(excluded.infohash, infohash),
                   title       = COALESCE(excluded.title, title),
                   status      = excluded.status,
                   blocked     = 1,
                   times       = times + 1,
                   last_at     = excluded.last_at,
                   finished_at = COALESCE(excluded.finished_at, finished_at)""",
            (code_key, code or code_key, infohash, title, status, now, now, finished_at),
        )


def codes_for_hashes(hashes: Iterable[str]) -> dict[str, dict[str, str]]:
    """批量取 infohash 对应的番号（下载任务搜索/展示用），查不到就不返回。"""
    clean = _clean_hashes(hashes)
    if not clean:
        return {}
    found: dict[str, dict[str, str]] = {}
    with db.session() as conn:
        for i in range(0, len(clean), 400):
            part = clean[i:i + 400]
            marks = ",".join("?" * len(part))
            rows = conn.execute(
                f"SELECT infohash, code, code_key FROM torrents WHERE infohash IN ({marks})",
                part,
            ).fetchall()
            for row in rows:
                found[str(row["infohash"]).lower()] = {
                    "code": str(row["code"] or ""),
                    "code_key": str(row["code_key"] or ""),
                }
            missing = [h for h in part if h not in found]
            if missing:
                marks2 = ",".join("?" * len(missing))
                rows = conn.execute(
                    f"""SELECT infohash, code, code_key FROM downloaded_codes
                         WHERE infohash IN ({marks2})""",
                    missing,
                ).fetchall()
                for row in rows:
                    found[str(row["infohash"]).lower()] = {
                        "code": str(row["code"] or ""),
                        "code_key": str(row["code_key"] or ""),
                    }
    return found


def record_code_for(infohash: str, *, status: str = "added",
                    finished_at: int | None = None) -> None:
    """按 infohash 查库里的番号再写台账（没有番号就跳过，交给 infohash 兜底）。"""
    from .numbering import normalize_query

    with db.session() as conn:
        row = conn.execute(
            "SELECT code, code_key, title FROM torrents WHERE infohash=?", (infohash,)
        ).fetchone()
    if not row:
        return
    key = row["code_key"] or normalize_query(row["code"] or "")
    if not key:
        return
    record_code(
        str(key), str(row["code"] or key), infohash=infohash, title=row["title"],
        status=status, finished_at=finished_at,
    )


def touch_code_status(code_key: str, status: str, *, finished_at: int | None = None) -> None:
    """只更新状态，不累加次数（完成监听、任务被删时用）。"""
    if not code_key:
        return
    with db.session() as conn:
        conn.execute(
            """UPDATE downloaded_codes
                  SET status=?, last_at=?,
                      finished_at=COALESCE(?, finished_at)
                WHERE code_key=?""",
            (status, int(time.time()), finished_at, code_key),
        )


def unblock_code(code_key: str) -> bool:
    """解除拦截：行保留（还知道下过），只是抓取时不再跳过。"""
    with db.session() as conn:
        cur = conn.execute(
            "UPDATE downloaded_codes SET blocked=0 WHERE code_key=?", (code_key,)
        )
        return cur.rowcount > 0


def unblock_all_codes() -> int:
    with db.session() as conn:
        cur = conn.execute("UPDATE downloaded_codes SET blocked=0 WHERE blocked=1")
        return cur.rowcount


def sync_site_categories() -> int:
    """把 site_codes 的分类补成来源自己的口径（JavDB：有碼 / 無碼）。

    老数据里同一个番号可能是 nyaa 先入库的，torrents.category_name 是
    「Real Life - Videos」，直接显示在 JavDB 源的详情里就串味了。
    """
    from .sites import JD_SCOPE_LABEL

    total = 0
    with db.session() as conn:
        sources = conn.execute(
            "SELECT id, params FROM sources WHERE kind = 'javdb'"
        ).fetchall()
        for src in sources:
            try:
                params = json.loads(src["params"] or "{}")
            except ValueError:
                params = {}
            scope = str(params.get("scope") or "censored")
            label = JD_SCOPE_LABEL.get(scope)
            if not label:
                continue
            cur = conn.execute(
                """UPDATE site_codes SET category_id = ?, category_name = ?
                    WHERE source_id = ? AND (category_name IS NULL OR category_name = '')""",
                (scope, label, int(src["id"])),
            )
            total += cur.rowcount or 0
            # 源自己名下的种子也顺手对齐：老数据里混进过 nyaa 的 2_2「Real Life - Videos」
            cur = conn.execute(
                """UPDATE torrents SET category_id = ?, category_name = ?
                    WHERE source_id = ? AND (category_id IS NULL OR category_id != ?)""",
                (scope, label, int(src["id"]), scope),
            )
            total += cur.rowcount or 0
        # 反过来：nyaa 名下的条目被 JavDB 的详情覆盖过分类（同一个 infohash 两边都有），
        # 这里按 nyaa 的口径纠回来——否则 nyaa 源里会冒出「無碼」这种不属于它的分类。
        cur = conn.execute(
            """UPDATE torrents SET category_id = '2_2', category_name = 'Real Life - Videos'
                WHERE source_id IN (SELECT id FROM sources WHERE kind = 'nyaa')
                  AND category_id IN ('censored', 'uncensored', 'fc2', 'western', 'anime')"""
        )
        total += cur.rowcount or 0
    return total


def code_blocked_set() -> set[str]:
    """抓取前一次性取出所有要跳过的番号。"""
    with db.session() as conn:
        rows = conn.execute(
            "SELECT code_key FROM downloaded_codes WHERE blocked=1"
        ).fetchall()
    return {str(r["code_key"]) for r in rows if r["code_key"]}


def code_downloaded(code_key: str) -> bool:
    if not code_key:
        return False
    with db.session() as conn:
        return conn.execute(
            "SELECT 1 FROM downloaded_codes WHERE code_key=? LIMIT 1", (code_key,)
        ).fetchone() is not None


def list_downloaded_codes(query: str = "", page: int = 1, limit: int = 50
                          ) -> tuple[list[dict[str, Any]], int]:
    where, params = "", []
    if query:
        where = " WHERE code LIKE ? OR code_key LIKE ? OR title LIKE ?"
        like = f"%{query.strip()}%"
        params = [like, like, like]
    offset = max(0, (page - 1) * limit)
    with db.session() as conn:
        total = conn.execute(
            f"SELECT COUNT(*) AS c FROM downloaded_codes{where}", params
        ).fetchone()["c"]
        rows = conn.execute(
            f"""SELECT * FROM downloaded_codes{where}
                ORDER BY last_at DESC LIMIT ? OFFSET ?""",
            [*params, limit, offset],
        ).fetchall()
    return [dict(r) for r in rows], int(total)


def record_skip(code_key: str, *, code: str = "", title: str = "", infohash: str = "",
                source_id: int | None = None, source_name: str = "") -> None:
    """抓取时被台账挡下的一条，用于设置页解释「为什么没出现」。"""
    with db.session() as conn:
        conn.execute(
            """INSERT INTO ingest_skips(
                   code_key, code, title, infohash, source_id, source_name, seen_at)
               VALUES(?,?,?,?,?,?,?)
               ON CONFLICT(code_key, infohash) DO UPDATE SET
                   seen_at=excluded.seen_at, source_name=excluded.source_name""",
            (code_key, code, title, infohash, source_id, source_name, int(time.time())),
        )


def list_skips(limit: int = 50) -> list[dict[str, Any]]:
    with db.session() as conn:
        rows = conn.execute(
            "SELECT * FROM ingest_skips ORDER BY seen_at DESC LIMIT ?", (limit,)
        ).fetchall()
    return [dict(r) for r in rows]


def prune_skips(days: int = 30) -> int:
    if days <= 0:
        return 0
    cutoff = int(time.time()) - days * 86400
    with db.session() as conn:
        cur = conn.execute("DELETE FROM ingest_skips WHERE seen_at < ?", (cutoff,))
        return cur.rowcount


def mark_viewed(infohash: str) -> None:
    """用户点开过详情页。只记第一次，后续打开不刷新时间。"""
    with db.session() as conn:
        conn.execute(
            "UPDATE torrents SET viewed_at = COALESCE(viewed_at, ?) WHERE infohash = ?",
            (int(time.time()), infohash.lower()),
        )


def mark_viewed_many(hashes: Iterable[str]) -> int:
    """批量标记「已浏览」：一次「已读至此」会把这一屏以上的几百条一起写掉。

    只写 `viewed_at IS NULL` 的，重复点不会刷新时间——否则排序/统计会跟着抖。
    """
    clean = [h.lower() for h in hashes if h]
    if not clean:
        return 0
    now = int(time.time())
    total = 0
    with db.session() as conn:
        for i in range(0, len(clean), 400):
            chunk = clean[i:i + 400]
            marks = ",".join("?" * len(chunk))
            cur = conn.execute(
                # 只认「还没标过」的行：SQLite 的 rowcount 会把值没变的行也算上，
                # 不加这个条件，重复点「已读至此」会一直报「已读 N 条」
                f"UPDATE torrents SET viewed_at = ? WHERE infohash IN ({marks}) AND viewed_at IS NULL",
                (now, *chunk),
            )
            total += cur.rowcount
    return total


def clear_cover_files(hashes: Iterable[str]) -> int:
    """封面文件删掉之后同步数据库：`cover_status='none'` 让列表回退到灰色占位砖，
    以后想找回来在「数据维护 → 重抓封面」里点一下就会重新排队（`reset_covers` 认 none）。"""
    clean = [h.lower() for h in hashes if h]
    if not clean:
        return 0
    total = 0
    with db.session() as conn:
        for i in range(0, len(clean), 400):
            chunk = clean[i:i + 400]
            marks = ",".join("?" * len(chunk))
            cur = conn.execute(
                "UPDATE torrents SET cover_path = NULL, cover_status = 'none' "
                f"WHERE infohash IN ({marks})",
                tuple(chunk),
            )
            total += cur.rowcount
    return total


def set_peers_many(items: Iterable[tuple[str, int, int, int]]) -> int:
    """批量回填 tracker 抓到的做种/下载人数。

    seeders 决定同番号里显示哪一条，所以写完必须重算受影响番号的 primary；
    逐条调用时这里是全表最热的写路径之一（peers 一轮 800 条），因此批量
    executemany + 一次 `_refresh_primary`，不要退回逐条 UPDATE。
    """
    rows = [
        (max(0, int(seeders)), max(0, int(leechers)), max(0, int(completed)),
         int(time.time()), str(infohash))
        for infohash, seeders, leechers, completed in items
        if infohash
    ]
    if not rows:
        return 0
    hashes = [row[-1] for row in rows]
    with db.session() as conn:
        conn.executemany(
            "UPDATE torrents SET seeders = ?, leechers = ?, completed = MAX(COALESCE(completed, 0), ?), seeders_known = 1, peers_at = ? WHERE infohash = ?",
            rows,
        )
        marks = ",".join("?" * len(hashes))
        keys = [
            r["primary_key"]
            for r in conn.execute(
                f"SELECT DISTINCT COALESCE(primary_key, 'h:' || infohash) AS primary_key FROM torrents WHERE infohash IN ({marks})",
                hashes,
            )
        ]
        _refresh_primary(conn, keys)
    return len(rows)


def set_peers(infohash: str, *, seeders: int, leechers: int, completed: int = 0) -> None:
    """回填单个种子的做种/下载人数（小批量调用；批量走 set_peers_many）。"""
    set_peers_many([(infohash, seeders, leechers, completed)])


def apply_source_scope(scope: str, label: str, source_id: int) -> int:
    """把某个番号站来源下的老条目补上口径（有碼/無碼…）。

    2026-11-24n 起写 `source_scope` 而不是 `category_id`：后者同时被 nyaa 的
    `2_2`/`1_1` 占着，两套语义挤在一列里，「只看有碼」和「只看 Real Life」会互相干扰。
    显式来源配置是本源证据：同步写入本源关系，且不覆盖已有来源证据。
    """
    with db.session() as conn:
        cur = conn.execute(
            """UPDATE torrents SET source_scope = ?
               WHERE source_id = ? AND (source_scope IS NULL OR source_scope != ?)""",
            (scope, source_id, scope),
        )
        conn.execute(
            """UPDATE source_items
                  SET category_id = CASE WHEN COALESCE(category_evidence,'')='' THEN ? ELSE category_id END,
                      category_name = CASE WHEN COALESCE(category_evidence,'')='' THEN ? ELSE category_name END,
                      source_scope = ?,
                      category_evidence = CASE WHEN COALESCE(category_evidence,'')=''
                                               THEN 'source' ELSE category_evidence END
                WHERE source_id = ?
                  AND (COALESCE(source_scope,'') <> ? OR COALESCE(category_evidence,'')='')""",
            (scope, label, scope, int(source_id), scope),
        )
        _bump_metadata_generation()
        return cur.rowcount or 0


def mark_meta_scanned(infohash: str, *, source_id: int | None = None) -> None:
    """把「抓过但什么都没有」的条目打个标记，避免回填任务反复请求同一页。"""
    now = int(time.time())
    with db.session() as conn:
        if source_id:
            conn.execute(
                "UPDATE source_items SET meta_at=? WHERE source_id=? AND infohash=?",
                (now, int(source_id), infohash),
            )
            conn.execute(
                """UPDATE torrents SET tags=COALESCE(tags,''), samples=COALESCE(samples,'[]'), meta_at=?
                    WHERE infohash=? AND source_id=?""",
                (now, infohash, int(source_id)),
            )
        else:
            conn.execute(
                "UPDATE torrents SET tags=COALESCE(tags,''), samples=COALESCE(samples,'[]'), meta_at=? WHERE infohash=?",
                (now, infohash),
            )


def rows_missing_meta(kind: str = "javdb", limit: int = 60) -> list[dict[str, Any]]:
    """旧番号站关系里还没解析过标签/片商的条目（按本源关系补录）。"""
    display_expr = db.source_display_sql("si", "t")
    with db.session() as conn:
        rows = conn.execute(
            f"""
            SELECT si.source_id AS source_id, si.infohash AS infohash,
                   {display_expr} AS code_key,
                   COALESCE(
                       NULLIF(si.url, ''),
                       CASE WHEN t.source_id = si.source_id THEN t.view_url ELSE NULL END
                   ) AS view_url
              FROM source_items si
              JOIN sources s ON s.id = si.source_id
              LEFT JOIN torrents t ON t.infohash = si.infohash
             WHERE s.kind = ? AND COALESCE(si.meta_at, 0) = 0
               AND (si.tags_state IS NULL OR si.maker_state IS NULL)
               AND {display_expr} IS NOT NULL
               AND (
                   COALESCE(si.url, '') LIKE '%javdb%'
                   OR (t.source_id = si.source_id AND COALESCE(t.view_url, '') LIKE '%javdb%')
               )
             ORDER BY COALESCE(t.published_at, si.first_at, 0) DESC LIMIT ?
            """,
            (kind, limit),
        ).fetchall()
    return [dict(row) for row in rows]


_UNSET = object()


def set_meta(
    infohash: str,
    *,
    tags: Any = _UNSET,
    maker: Any = _UNSET,
    category_id: Any = _UNSET,
    category_name: Any = _UNSET,
    samples: Any = _UNSET,
    source_id: int | None = None,
) -> None:
    """Write metadata with explicit observation semantics.

    ``None``/omitted means unobserved (preserve existing); ``[]`` / ``""`` means
    explicitly observed empty (clear); non-empty values update.  With source_id
    the per-source relation is updated, and the global row is only touched when
    the selected source owns it (or no source_id is supplied).
    """
    tags_provided = tags is not _UNSET and tags is not None
    tags_blob = _tag_blob(tags) if tags_provided else None
    tags_state = (1 if tags_blob else 0) if tags_provided else None
    maker_provided = maker is not _UNSET and maker is not None
    maker_text = str(maker or "").strip() if maker_provided else ""
    maker_val = maker_text or None
    maker_state = (1 if maker_text else 0) if maker_provided else None
    cat_provided = ((category_id is not _UNSET and category_id is not None)
                    or (category_name is not _UNSET and category_name is not None))
    cat_id_val = (str(category_id or "").strip() or None
                  if category_id is not _UNSET and category_id is not None else None)
    cat_name_val = (str(category_name or "").strip() or None
                    if category_name is not _UNSET and category_name is not None else None)
    scope_val = cat_id_val if cat_id_val in _JD_SCOPES else None
    samples_provided = samples is not _UNSET
    samples_blob = _samples_blob(samples) if samples_provided and samples else None
    now = int(time.time())
    with db.session() as conn:
        owner = None
        target_source: int | None = int(source_id) if source_id else None
        if source_id:
            rel = conn.execute(
                "SELECT 1 FROM source_items WHERE source_id=? AND infohash=?",
                (int(source_id), infohash),
            ).fetchone()
            if rel is None:
                return
        else:
            owner_row = conn.execute(
                """SELECT t.source_id AS source_id, s.kind AS kind FROM torrents t
                     LEFT JOIN sources s ON s.id=t.source_id WHERE t.infohash=?""",
                (infohash,),
            ).fetchone()
            if owner_row and owner_row["source_id"] and str(owner_row["kind"] or "") == "javdb":
                rel = conn.execute(
                    "SELECT 1 FROM source_items WHERE source_id=? AND infohash=?",
                    (int(owner_row["source_id"]), infohash),
                ).fetchone()
                if rel is not None:
                    target_source = int(owner_row["source_id"])
        if target_source:
            owner_row = conn.execute(
                "SELECT source_id FROM torrents WHERE infohash=?", (infohash,)
            ).fetchone()
            owner = int(owner_row["source_id"]) if owner_row and owner_row["source_id"] else None
            sets = ["meta_at=?"]
            args: list[Any] = [now]
            if tags_provided:
                sets.append("tags=CASE WHEN ?=0 THEN NULL ELSE ? END")
                sets.append("tags_state=?")
                args += [tags_state, tags_blob, tags_state]
            if maker_provided:
                sets.append("maker=CASE WHEN ?=0 THEN NULL ELSE ? END")
                sets.append("maker_state=?")
                args += [maker_state, maker_val, maker_state]
            if cat_provided:
                sets += ["category_id=?", "category_name=?", "source_scope=?",
                         "category_evidence='source'"]
                args += [cat_id_val, cat_name_val, scope_val]
            conn.execute(
                f"UPDATE source_items SET {', '.join(sets)} WHERE source_id=? AND infohash=?",
                [*args, target_source, infohash],
            )
            if samples_provided:
                _record_source_detail_fields(
                    conn, target_source, infohash, {"samples": samples_blob}, now,
                )
        update_global = (source_id is None
                         or (target_source is not None and owner == target_source))
        if update_global:
            sets = []
            args = []
            if tags_provided:
                sets.append("tags=CASE WHEN ?=0 THEN NULL ELSE ? END")
                args += [tags_state, tags_blob]
            if maker_provided:
                sets.append("maker=CASE WHEN ?=0 THEN NULL ELSE ? END")
                args += [maker_state, maker_val]
            if cat_provided:
                sets += ["category_id=?", "category_name=?"]
                args += [cat_id_val, cat_name_val]
            if samples_provided:
                sets.append("samples=?")
                args.append(samples_blob)
            sets.append("meta_at=?")
            args.append(now)
            conn.execute(
                f"UPDATE torrents SET {', '.join(sets)} WHERE infohash=?",
                [*args, infohash],
            )
    _bump_metadata_generation()


# ---------- 标题翻译 ----------

def set_translation(
    infohash: str, title_zh: str | None, *, status: str = "ok", src_hash: str = ""
) -> bool:
    """Write a translation only if it belongs to the current title fingerprint.

    A late response for an older title must never overwrite a newer translation
    or reset its status. Legacy rows without a fingerprint are allowed once.
    """
    with db.session() as conn:
        cur = conn.execute(
            """UPDATE torrents SET title_zh=?, title_zh_status=?, title_zh_at=?, title_src_hash=?
               WHERE infohash=?
                 AND (title_src_hash IS NULL OR ? = '' OR title_src_hash = ?)""",
            (title_zh, status, int(time.time()), src_hash or None, infohash,
             src_hash, src_hash),
        )
        return bool(cur.rowcount)


def mark_translation_failed(infohash: str, *, status: str = "failed") -> int:
    """记一次失败；返回累计失败次数。"""
    with db.session() as conn:
        conn.execute(
            """UPDATE torrents SET title_zh_status=?, title_zh_attempts=COALESCE(title_zh_attempts,0)+1,
                   title_zh_at=? WHERE infohash=?""",
            (status, int(time.time()), infohash),
        )
        row = conn.execute(
            "SELECT COALESCE(title_zh_attempts,0) AS n FROM torrents WHERE infohash=?", (infohash,)
        ).fetchone()
    return int(row["n"]) if row else 0


def translation_targets(hashes: Iterable[str]) -> list[dict[str, Any]]:
    """给定 hash 里还需要翻译的那些（含标题与出版时间，供队列排序）。"""
    hashes = [h for h in hashes if h]
    if not hashes:
        return []
    out: list[dict[str, Any]] = []
    with db.session() as conn:
        for i in range(0, len(hashes), 400):
            chunk = hashes[i : i + 400]
            marks = ",".join("?" * len(chunk))
            rows = conn.execute(
                f"""SELECT infohash, title, published_at, title_src_hash FROM torrents
                    WHERE infohash IN ({marks})
                      AND title_zh IS NULL
                      AND COALESCE(title_zh_status,'pending') IN ('pending','failed')
                      AND COALESCE(title_zh_attempts,0) < 5""",
                chunk,
            ).fetchall()
            out.extend(dict(row) for row in rows)
    return out


def rows_missing_translation(limit: int = 200) -> list[dict[str, Any]]:
    with db.session() as conn:
        rows = conn.execute(
            """SELECT infohash, title, published_at, title_src_hash FROM torrents
               WHERE title_zh IS NULL
                 AND COALESCE(title_zh_status,'pending') IN ('pending','failed')
                 AND COALESCE(title_zh_attempts,0) < 5
               ORDER BY published_at DESC LIMIT ?""",
            (limit,),
        ).fetchall()
    return [dict(row) for row in rows]


def translation_stats() -> dict[str, int]:
    with db.session() as conn:
        rows = conn.execute(
            "SELECT COALESCE(title_zh_status,'pending') AS st, COUNT(*) AS n FROM torrents GROUP BY 1"
        ).fetchall()
    stats = {"done": 0, "pending": 0, "skip": 0, "failed": 0, "giveup": 0, "ok": 0}
    for row in rows:
        stats[row["st"]] = stats.get(row["st"], 0) + int(row["n"])
    stats["done"] = stats.get("ok", 0)
    return stats


def recent_translations(limit: int = 10) -> list[dict[str, Any]]:
    with db.session() as conn:
        rows = conn.execute(
            """SELECT infohash, title, title_zh FROM torrents
               WHERE title_zh IS NOT NULL AND title_zh != ''
               ORDER BY title_zh_at DESC LIMIT ?""",
            (limit,),
        ).fetchall()
    return [dict(row) for row in rows]


def facet_counts(kind: str = "javdb", source_id: int = 0) -> dict[str, Any]:
    """番号站条目的本地分面：分类（有码/无码…）、标签、片商，各带条数。"""
    # 指定了番号源就按「站点视图」统计：番号先被 nyaa 收录的那些也要算进有碼/無碼，
    # 否则 chip 上写 754、点进去却有 805 条（差的正是别的源先收到的同番号条目）。
    # 注意这时不能用 `JOIN sources ON s.id = t.source_id`——那会把别人的条目按 nyaa 过滤掉。
    if source_id and kind == "javdb":
        with db.session() as conn:
            kind_row = conn.execute("SELECT kind FROM sources WHERE id=?", (int(source_id),)).fetchone()
        is_javdb_source = bool(kind_row and str(kind_row["kind"] or "") == "javdb")
        source_keys_sql = (
            "SELECT DISTINCT " + db.source_identity_sql("si3", "t3")
            + " FROM source_items si3 LEFT JOIN torrents t3 ON t3.infohash = si3.infohash"
            + " WHERE si3.source_id = ?"
        )
        source_expr = db.source_identity_sql("si", "t")
        source_group = (
            f"COALESCE({db.source_display_sql('si', 't')}, 'h:' || t.infohash)"
        )
        sc_sql = (
            "SELECT * FROM ("
            " SELECT sc.*, suk_code_key(sc.code_key) AS _norm_key,"
            "        ROW_NUMBER() OVER ("
            "          PARTITION BY sc.source_id, suk_code_key(sc.code_key)"
            "          ORDER BY"
            "            CASE WHEN COALESCE(sc.site_rank_current,0)=1"
            "                      AND sc.site_rank IS NOT NULL"
            "                      AND sc.site_rank_at IS NOT NULL"
            "                      AND sc.site_rank_at > 0 THEN 0 ELSE 1 END,"
            "            CASE WHEN sc.site_rank IS NOT NULL THEN 0 ELSE 1 END,"
            "            CASE WHEN sc.code_key = suk_code_key(sc.code_key) THEN 0 ELSE 1 END,"
            "            COALESCE(sc.site_rank_at,0) DESC,"
            "            sc.code_key ASC"
            "        ) AS _rn"
            " FROM site_codes sc"
            " WHERE sc.source_id = ?"
            "   AND suk_code_key(sc.code_key) IN (" + source_keys_sql + ")"
            ") WHERE _rn = 1 GROUP BY _norm_key"
        )
        # Precompute source-group/identity and one representative hash per group
        # instead of running the correlated dedupe subquery once per outer row
        # (that rescanned all source_items of the source for every row).
        facet_cte = f"""
        WITH src_rows AS (
            SELECT t.rowid AS _t_rid, t.infohash AS _infohash,
                   {source_expr} AS _src_identity,
                   {source_group} AS _src_group,
                   t.seeders AS _seeders, t.size_bytes AS _size_bytes
              FROM torrents t
              JOIN source_items si ON si.infohash = t.infohash AND si.source_id = ?
        ),
        ranked AS (
            SELECT _t_rid, _infohash, _src_identity, _src_group,
                   ROW_NUMBER() OVER (
                       PARTITION BY _src_group
                       ORDER BY _seeders DESC, _size_bytes DESC, _infohash ASC
                   ) AS _rn
              FROM src_rows
        ),
        reps AS (
            SELECT _src_group, _infohash AS _rep_infohash
              FROM ranked WHERE _rn = 1
        ),
        sc AS ({sc_sql})
        """
        from_sql = (
            "torrents t"
            " JOIN source_items si ON si.infohash = t.infohash AND si.source_id = ?"
            " JOIN ranked r ON r._t_rid = t.rowid"
            " JOIN reps rp ON rp._src_group = r._src_group"
            " LEFT JOIN sc ON sc._norm_key = r._src_identity"
        )
        # 口径必须和列表一致：只算「本源真的抓到过」的种子；JOIN si 已保证。
        where_sql = (
            # 跟列表同一个口径：默认隐藏已下载番号，否则 chip 写 40、点进去只有 34
            "NOT EXISTS(SELECT 1 FROM downloaded_codes dc"
            " WHERE dc.blocked = 1 AND dc.code_key = r._src_identity)"
        )
        params0: list[Any] = [source_id, source_id, source_id, source_id]
        cat_id = db.source_category_id_sql("si", "sc", javdb=is_javdb_source)
        cat_name = db.source_category_name_sql("si", "sc", javdb=is_javdb_source)
        # 同番号只算一条，按本源自己的身份挑代表行，不借全局 code_key。
        dedupe = (
            "(r._src_group = 'h:' || t.infohash"
            " OR t.infohash = rp._rep_infohash)"
        )
    else:
        facet_cte = ""
        from_sql = "torrents t JOIN sources s ON s.id = t.source_id"
        where_sql = (
            "s.kind = ?" + (" AND t.source_id = ?" if source_id else "")
            + " AND NOT EXISTS(SELECT 1 FROM downloaded_codes dc"
              " WHERE dc.blocked = 1 AND dc.code_key = t.code_key)"
        )
        params0 = [kind, source_id] if source_id else [kind]
        cat_id = "t.category_id"
        cat_name = "t.category_name"
        dedupe = "1"
    tag_col = "si.tags" if (source_id and kind == "javdb") else "t.tags"
    maker_col = "si.maker" if (source_id and kind == "javdb") else "t.maker"
    with db.session() as conn:
        cats = conn.execute(
            f"""
            {facet_cte}
            SELECT {cat_id} AS key, {cat_name} AS label, COUNT(*) AS count
            FROM {from_sql}
            WHERE {where_sql} AND {cat_id} IS NOT NULL AND {dedupe}
            GROUP BY 1, 2 ORDER BY count DESC
            """,
            params0,
        ).fetchall()
        rows = conn.execute(
            f"""
            {facet_cte}
            SELECT {tag_col} AS tags FROM {from_sql}
            WHERE {where_sql} AND {tag_col} IS NOT NULL AND {dedupe}
            """,
            params0,
        ).fetchall()
        makers = conn.execute(
            f"""
            {facet_cte}
            SELECT {maker_col} AS maker, COUNT(*) AS count
            FROM {from_sql}
            WHERE {where_sql} AND {maker_col} IS NOT NULL AND {maker_col} != '' AND {dedupe}
            GROUP BY 1 ORDER BY count DESC LIMIT 40
            """,
            params0,
        ).fetchall()
    tally: dict[str, int] = {}
    for row in rows:
        for tag in str(row["tags"]).strip("|").split("|"):
            if tag:
                tally[tag] = tally.get(tag, 0) + 1
    tags = [{"tag": tag, "count": count} for tag, count in tally.items()]
    tags.sort(key=lambda item: (-item["count"], item["tag"]))
    return {
        "categories": [dict(row) for row in cats],
        "tags": tags[:60],
        "makers": [dict(row) for row in makers],
    }


def downloaded_hashes() -> list[str]:
    with db.session() as conn:
        rows = conn.execute(
            f"SELECT DISTINCT infohash FROM download_log WHERE status IN {_STATUS_SQL}"
        ).fetchall()
    return [r["infohash"] for r in rows]


def feed_state(source: str) -> dict[str, Any] | None:
    with db.session() as conn:
        row = conn.execute("SELECT * FROM feed_state WHERE source=?", (source,)).fetchone()
    return dict(row) if row else None


def save_feed_state(source: str, *, error: str | None, count: int) -> None:
    now = int(time.time())
    with db.session() as conn:
        conn.execute(
            """INSERT INTO feed_state(source, last_run, last_ok, last_error, item_count)
               VALUES(?,?,?,?,?)
               ON CONFLICT(source) DO UPDATE SET last_run=excluded.last_run,
                 last_ok=CASE WHEN excluded.last_error IS NULL THEN excluded.last_run ELSE feed_state.last_ok END,
                 last_error=excluded.last_error, item_count=excluded.item_count""",
            (source, now, now if error is None else None, error, count),
        )


def stats() -> dict[str, Any]:
    with db.session() as conn:
        total = conn.execute("SELECT COUNT(*) c FROM torrents").fetchone()["c"]
        with_cover = conn.execute(
            "SELECT COUNT(*) c FROM torrents WHERE cover_status='ok'"
        ).fetchone()["c"]
        pending = conn.execute(
            "SELECT COUNT(*) c FROM torrents WHERE cover_status='pending'"
        ).fetchone()["c"]
        newest = conn.execute("SELECT MAX(published_at) m FROM torrents").fetchone()["m"]
    return {
        "total": int(total),
        "with_cover": int(with_cover),
        "pending_cover": int(pending),
        "newest": int(newest or 0),
    }


def _source_title_hash(title: Any) -> str:
    text = str(title or "").strip()
    return title_hash(text) if text else ""


def _source_zh_preferred(params_raw: Any) -> bool:
    """v2026-12-21c: 默认中文优先；只有显式选择保留原文的来源才显示原文。"""
    try:
        params = json.loads(params_raw or "{}") if isinstance(params_raw, str) else (params_raw or {})
    except (TypeError, ValueError):
        return True
    if not isinstance(params, dict):
        return True
    return str(params.get("title_language") or "zh").lower() != "original"


def _source_language(params_raw: Any) -> str:
    return "zh" if _source_zh_preferred(params_raw) else "original"


def _source_translation_status(status: str, current: str, stored_hash: str, title_zh: Any) -> str:
    """Normalize one row to the v2026-12-21c display/queue states."""
    status = (status or "pending").strip()
    if status == "skip":
        status = "not_needed"
    if status == "stale":
        return "stale"
    if status == "ok":
        if not current or stored_hash != current or not str(title_zh or "").strip():
            return "stale"
        return "ok"
    if status in ("not_needed", "giveup"):
        return status if (not current or stored_hash == current) else "stale"
    if status == "failed":
        return status if (not current or stored_hash == current) else "stale"
    if status == "pending" and stored_hash and stored_hash != current:
        return "stale"
    return "pending"


def _source_translation_row(row: Any) -> dict[str, Any] | None:
    """Classify one source_items row against its own current title revision."""
    title = str(row["title"] or "")
    current = _source_title_hash(title)
    if not current:
        return None
    stored = str(row["tr_src_hash"] or "")
    status = _source_translation_status(str(row["tr_status"] or ""), current, stored, row["st_title_zh"] if "st_title_zh" in row.keys() else None)
    attempts = int(row["tr_attempts"] or 0)
    if status == "ok" or status == "not_needed" or status == "giveup":
        return None
    if attempts >= 5:
        return None
    return {
        "infohash": row["infohash"], "title": title,
        "published_at": row["first_at"], "title_src_hash": current,
        "status": status, "needs_translation": True,
    }


_SOURCE_TRANSLATION_SELECT = """SELECT si.source_id, si.infohash, si.title, si.first_at,
       si.tr_status, si.tr_src_hash, si.tr_attempts, si.tr_next_at,
       st.title_zh AS st_title_zh, st.status AS st_status,
       st.src_hash AS st_src_hash, COALESCE(st.attempts,0) AS st_attempts
  FROM source_items si
  LEFT JOIN source_translations st
    ON st.source_id = si.source_id AND st.infohash = si.infohash"""


def source_translation_targets(source_id: int, hashes: Iterable[str]) -> list[dict[str, Any]]:
    """Rows of one source that still need a translation for its own title revision."""
    hashes = [h for h in hashes if h]
    if not hashes:
        return []
    out: list[dict[str, Any]] = []
    with db.session() as conn:
        for i in range(0, len(hashes), 400):
            chunk = hashes[i : i + 400]
            marks = ",".join("?" * len(chunk))
            rows = conn.execute(
                f"""{_SOURCE_TRANSLATION_SELECT}
                     WHERE si.source_id = ? AND si.infohash IN ({marks})""",
                [source_id, *chunk],
            ).fetchall()
            for row in rows:
                target = _source_translation_row(row)
                if target:
                    out.append(target)
    return out


def rows_missing_source_translation(source_id: int, limit: int = 200) -> list[dict[str, Any]]:
    """Bounded, index-backed queue scan for one source.

    Uses the denormalized tr_* columns so a 40k-row source never needs a full
    Python-side classification pass. Failed rows wait for tr_next_at and stop
    after five attempts (giveup); 429 requeues do not consume attempts.
    """
    out: list[dict[str, Any]] = []
    if limit <= 0:
        return out
    now = int(time.time())
    with db.session() as conn:
        rows = conn.execute(
            f"""{_SOURCE_TRANSLATION_SELECT}
                 JOIN sources s ON s.id = si.source_id
                 WHERE si.source_id = ? AND s.enabled = 1
                   AND COALESCE(json_extract(s.params,'$.title_language'),'zh') <> 'original'
                   AND TRIM(COALESCE(si.title,'')) <> ''
                   AND si.tr_next_at <= ?
                   AND (
                        si.tr_status = 'pending'
                     OR si.tr_status = 'stale'
                     OR (si.tr_status = 'failed' AND si.tr_attempts < 5)
                     OR (si.tr_status = 'ok' AND si.tr_src_hash <> suk_title_hash(si.title))
                   )
                 ORDER BY si.first_at DESC, si.infohash ASC
                 LIMIT ?""",
            (source_id, now, int(limit)),
        ).fetchall()
        for row in rows:
            target = _source_translation_row(row)
            if target:
                out.append(target)
    return out


def source_item_revisions(source_id: int, hashes: Iterable[str]) -> dict[str, dict[str, Any]]:
    """Current source-item title and its revision hash (no global fallback)."""
    hashes = [h for h in hashes if h]
    out: dict[str, dict[str, Any]] = {}
    if not hashes:
        return out
    with db.session() as conn:
        for i in range(0, len(hashes), 400):
            chunk = hashes[i : i + 400]
            marks = ",".join("?" * len(chunk))
            rows = conn.execute(
                f"""SELECT infohash, title, first_at FROM source_items
                     WHERE source_id = ? AND infohash IN ({marks})""",
                [source_id, *chunk],
            ).fetchall()
            for row in rows:
                title = str(row["title"] or "")
                out[str(row["infohash"])] = {
                    "title": title, "src_hash": _source_title_hash(title),
                    "published_at": int(row["first_at"] or 0),
                }
    return out


def _empty_translation_counts() -> dict[str, Any]:
    return {"total": 0, "ok": 0, "not_needed": 0, "pending": 0, "stale": 0,
            "failed": 0, "giveup": 0, "skip": 0, "complete": 0,
            "coverage_pct": 0.0}


def source_translation_stats_many(source_ids: Iterable[int]) -> dict[int, dict[str, Any]]:
    """Batched counts by display state; one indexed GROUP BY for all sources."""
    ids = list(dict.fromkeys(int(x) for x in source_ids))
    out = {sid: _empty_translation_counts() for sid in ids}
    if not ids:
        return out
    marks = ",".join("?" * len(ids))
    with db.session() as conn:
        rows = conn.execute(
            f"""SELECT source_id, tr_status, COUNT(*) AS c FROM source_items
                 WHERE source_id IN ({marks}) AND TRIM(COALESCE(title,'')) <> ''
                 GROUP BY source_id, tr_status""",
            ids,
        ).fetchall()
    for row in rows:
        sid = int(row["source_id"])
        counts = out.get(sid)
        if counts is None:
            continue
        n = int(row["c"] or 0)
        counts["total"] += n
        status = str(row["tr_status"] or "").strip()
        if status == "skip":
            status = "not_needed"
        if status in ("ok", "not_needed", "pending", "stale", "failed", "giveup"):
            counts[status] += n
        else:
            counts["pending"] += n
    for counts in out.values():
        counts["skip"] = counts["not_needed"]
        counts["complete"] = counts["ok"] + counts["not_needed"]
        if counts["total"]:
            counts["coverage_pct"] = round(counts["complete"] * 100.0 / counts["total"], 1)
    return out


def source_translation_stats(source_id: int) -> dict[str, Any]:
    """Counts by display state for one source; used by health/settings."""
    return source_translation_stats_many([int(source_id)])[int(source_id)]


def translation_overview() -> dict[str, Any]:
    """Enabled-source translation coverage for the settings panel."""
    with db.session() as conn:
        sources = conn.execute(
            "SELECT id, name, enabled, params FROM sources WHERE enabled=1 ORDER BY id"
        ).fetchall()
    items: list[dict[str, Any]] = []
    totals = {"total": 0, "ok": 0, "not_needed": 0, "pending": 0, "stale": 0,
              "failed": 0, "giveup": 0, "skip": 0, "complete": 0}
    stats_by_source = source_translation_stats_many(int(src["id"]) for src in sources)
    for src in sources:
        stats = stats_by_source[int(src["id"])]
        pref = _source_language(src["params"])
        for key in totals:
            totals[key] += int(stats.get(key, 0))
        items.append({
            "source_id": int(src["id"]), "name": src["name"],
            "title_language": pref, "explicit": bool(
                _source_params(src["params"]).get("title_language_explicit")
            ),
            "counts": stats,
        })
    totals["coverage_pct"] = round(totals["complete"] * 100.0 / totals["total"], 1) if totals["total"] else 0.0
    return {"totals": totals, "sources": items, "source_count": len(items)}


def _source_params(params_raw: Any) -> dict[str, Any]:
    try:
        params = json.loads(params_raw or "{}") if isinstance(params_raw, str) else (params_raw or {})
    except (TypeError, ValueError):
        return {}
    return params if isinstance(params, dict) else {}


def set_source_translation(source_id: int, infohash: str, title_zh: str | None, *, status: str = "ok",
                           src_hash: str = "", expected_src_hash: str | None = None) -> bool:
    """Write a translation only for the source title revision it came from."""
    if status == "skip":
        status = "not_needed"
    with db.session() as conn:
        if not conn.in_transaction:
            conn.execute("BEGIN IMMEDIATE")
        item = conn.execute(
            "SELECT si.title, s.enabled, s.params AS source_params"
            " FROM source_items si JOIN sources s ON s.id=si.source_id"
            " WHERE si.source_id=? AND si.infohash=?",
            (source_id, infohash),
        ).fetchone()
        if not item or not int(item["enabled"] or 0) or not _source_zh_preferred(item["source_params"]):
            return False
        current = _source_title_hash(item["title"])
        if expected_src_hash is not None:
            if not current or current != str(expected_src_hash or ""):
                return False
        if not src_hash:
            src_hash = expected_src_hash or current
        if current and str(src_hash or "") != current:
            return False
        guard = ""
        if expected_src_hash is not None and status == "ok":
            guard = (" WHERE NOT (source_translations.status='ok'"
                     " AND COALESCE(source_translations.src_hash,'') = COALESCE(excluded.src_hash,''))")
        now = int(time.time())
        cur = conn.execute(
            """INSERT INTO source_translations(source_id, infohash, title_zh, status, src_hash, attempts, updated_at)
               VALUES(?,?,?,?,?,0,?)
               ON CONFLICT(source_id, infohash) DO UPDATE SET
                   title_zh=excluded.title_zh, status=excluded.status, src_hash=excluded.src_hash,
                   attempts=0, updated_at=excluded.updated_at""" + guard,
            (source_id, infohash, title_zh, status, src_hash or None, now),
        )
        if cur.rowcount:
            conn.execute(
                """UPDATE source_items SET tr_status=?, tr_src_hash=?, tr_attempts=0,
                          tr_next_at=0, tr_updated_at=?
                    WHERE source_id=? AND infohash=?""",
                (status, src_hash or "", now, source_id, infohash),
            )
        return bool(cur.rowcount)


def reschedule_source_translation(source_id: int, infohash: str, *, src_hash: str = "",
                                  delay_sec: float = 0.0) -> bool:
    """Requeue without consuming an attempt (used for 429 / provider pause)."""
    now = int(time.time())
    with db.session() as conn:
        cur = conn.execute(
            """UPDATE source_items SET tr_status='pending', tr_next_at=?, tr_updated_at=?
                WHERE source_id=? AND infohash=?
                  AND COALESCE(tr_src_hash,'') = COALESCE(?, tr_src_hash)""",
            (now + max(0, int(delay_sec)), now, source_id, infohash, src_hash or None),
        )
        return bool(cur.rowcount)


def _translation_backoff(attempts: int) -> int:
    """Bounded exponential backoff with jitter (30s → 1h max, ±30%)."""
    import random
    base = min(3600, 30 * (2 ** max(0, attempts - 1)))
    return max(5, int(base * random.uniform(0.7, 1.3)))


def mark_source_translation_failed(source_id: int, infohash: str, *, status: str = "failed",
                                   src_hash: str = "", expected_src_hash: str | None = None) -> int:
    """Failure counter reset whenever the source title revision changes."""
    with db.session() as conn:
        if not conn.in_transaction:
            conn.execute("BEGIN IMMEDIATE")
        item = conn.execute(
            "SELECT si.title, s.enabled, s.params AS source_params"
            " FROM source_items si JOIN sources s ON s.id=si.source_id"
            " WHERE si.source_id=? AND si.infohash=?",
            (source_id, infohash),
        ).fetchone()
        if not item or not int(item["enabled"] or 0) or not _source_zh_preferred(item["source_params"]):
            return 0
        current = _source_title_hash(item["title"])
        if expected_src_hash is not None and (not current or current != str(expected_src_hash or "")):
            return 0
        if current and src_hash and str(src_hash) != current:
            return 0
        now = int(time.time())
        conn.execute(
            """INSERT INTO source_translations(source_id, infohash, status, src_hash, attempts, updated_at)
               VALUES(?,?,?,?,1,?)
               ON CONFLICT(source_id, infohash) DO UPDATE SET
                   status=excluded.status,
                   title_zh=CASE
                       WHEN COALESCE(source_translations.src_hash,'') <> COALESCE(excluded.src_hash,'')
                       THEN NULL ELSE source_translations.title_zh END,
                   src_hash=COALESCE(NULLIF(excluded.src_hash,''), source_translations.src_hash),
                   attempts=CASE
                       WHEN COALESCE(source_translations.src_hash,'') <> COALESCE(excluded.src_hash,'')
                       THEN 1 ELSE COALESCE(source_translations.attempts,0)+1 END,
                   updated_at=excluded.updated_at
               WHERE NOT (source_translations.status='ok'
                          AND COALESCE(source_translations.src_hash,'') = COALESCE(excluded.src_hash,''))
                 AND (? IS NULL OR COALESCE(source_translations.src_hash,'') = ?)""",
            (source_id, infohash, status, src_hash or None, now,
             expected_src_hash, expected_src_hash),
        )
        row = conn.execute(
            "SELECT attempts, status, src_hash FROM source_translations WHERE source_id=? AND infohash=?",
            (source_id, infohash),
        ).fetchone()
        if row:
            attempts = int(row["attempts"] or 0)
            final_status = "giveup" if attempts >= 5 else "failed"
            if attempts >= 5:
                conn.execute(
                    "UPDATE source_translations SET status='giveup' WHERE source_id=? AND infohash=?",
                    (source_id, infohash),
                )
            conn.execute(
                """UPDATE source_items SET tr_status=?, tr_src_hash=?, tr_attempts=?,
                          tr_next_at=?, tr_updated_at=?
                    WHERE source_id=? AND infohash=?""",
                (final_status, str(row["src_hash"] or src_hash or current), attempts,
                 now + _translation_backoff(attempts), now, source_id, infohash),
            )
            return attempts
    return 0


def source_title_overrides(pairs: list[tuple[int, str]]) -> dict[tuple[int, str], dict[str, Any]]:
    """Effective per-source title, batched and respecting source preference.

    - Enabled sources default to 中文优先; only an explicit title_language=original
      keeps the source title.
    - A translation is valid only when status='ok' and src_hash matches the
      current source_items.title revision. Never falls back to global title_zh.
    """
    clean = list(dict.fromkeys((int(s or 0), str(h or "").lower()) for s, h in pairs if s and h))
    out: dict[tuple[int, str], dict[str, Any]] = {}
    if not clean:
        return out
    with db.session() as conn:
        for start in range(0, len(clean), 150):
            chunk = clean[start:start + 150]
            cond = " OR ".join("(si.source_id=? AND si.infohash=?)" for _ in chunk)
            params: list[Any] = []
            for sid, h in chunk:
                params += [sid, h]
            rows = conn.execute(
                f"""SELECT si.source_id, si.infohash, si.title AS item_title,
                           s.enabled, s.params AS source_params,
                           si.tr_status, si.tr_src_hash,
                           st.title_zh, st.status AS st_status, st.src_hash AS st_src_hash
                      FROM source_items si
                      JOIN sources s ON s.id=si.source_id
                      LEFT JOIN source_translations st
                        ON st.source_id=si.source_id AND st.infohash=si.infohash
                     WHERE {cond}""",
                params,
            ).fetchall()
            for row in rows:
                sid = int(row["source_id"])
                h = str(row["infohash"]).lower()
                original = str(row["item_title"] or "")
                base = {
                    "title_original": original,
                    "translation_source_id": None,
                    "translation_revision_valid": False,
                }
                pref = _source_language(row["source_params"])
                if not int(row["enabled"] or 0) or pref != "zh":
                    out[(sid, h)] = {
                        **base, "title_zh": None, "title_zh_status": "original",
                        "translation_status": "original",
                    }
                    continue
                current = _source_title_hash(original)
                if not current:
                    out[(sid, h)] = {
                        **base, "title_zh": None, "title_zh_status": "pending",
                        "translation_status": "pending",
                    }
                    continue
                status = _source_translation_status(
                    str(row["tr_status"] or row["st_status"] or ""), current,
                    str(row["tr_src_hash"] or row["st_src_hash"] or ""), row["title_zh"],
                )
                if status == "ok":
                    out[(sid, h)] = {
                        **base, "title_zh": row["title_zh"], "title_zh_status": "ok",
                        "translation_status": "ok", "translation_source_id": sid,
                        "translation_revision_valid": True,
                    }
                else:
                    out[(sid, h)] = {
                        **base, "title_zh": None, "title_zh_status": status,
                        "translation_status": status,
                    }
    return out


def apply_effective_titles(rows: list[dict[str, Any]], source_id: int | None = None) -> list[dict[str, Any]]:
    """Attach the explainable effective title for the selected/owner source."""
    pairs: list[tuple[int, str]] = []
    for r in rows:
        sid = int(source_id or r.get("source_id") or 0)
        h = str(r.get("infohash") or "").lower()
        if sid and h:
            pairs.append((sid, h))
    overrides = source_title_overrides(pairs) if pairs else {}
    for r in rows:
        sid = int(source_id or r.get("source_id") or 0)
        h = str(r.get("infohash") or "").lower()
        ov = overrides.get((sid, h)) if sid and h else None
        original = str(r.get("title") or "")
        if ov:
            r["title_zh"] = ov["title_zh"]
            r["title_zh_status"] = ov["title_zh_status"]
            r["title_zh_source_id"] = ov.get("translation_source_id")
            r["title_original"] = ov.get("title_original") or original
            r["translation_status"] = ov.get("translation_status") or ov["title_zh_status"]
            r["translation_source_id"] = ov.get("translation_source_id")
            r["translation_revision_valid"] = bool(ov.get("translation_revision_valid"))
        else:
            r["title_zh"] = None
            r["title_zh_status"] = "original"
            r["title_zh_source_id"] = None
            r["title_original"] = original
            r["translation_status"] = "original"
            r["translation_source_id"] = None
            r["translation_revision_valid"] = False
    return rows
