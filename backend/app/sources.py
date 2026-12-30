"""订阅源：多分类 / 多关键词的 RSS 列表。

原来只有一个 `feed.url`，实际用起来不够：Real Life - Videos 之外还想跟
「同人 - 视频」「Anime - English-translated」，或者只跟某个关键词。
这里把源做成表，每条独立开关、独立名字、独立默认分类（方便自动下载规则
按源落到不同 qBittorrent 分类），轮询间隔仍是全局一个——站点 Crawl-delay
是 5 秒，多个源串行抓更礼貌，也不需要每源一个定时器。
"""

from __future__ import annotations

import time
from typing import Any

from fastapi import HTTPException

import json

from . import categories, config, db, repo, settings_store, sites

DEFAULT_NAME = "Real Life - Videos"


def _row(row: Any) -> dict[str, Any]:
    data = dict(row)
    data["enabled"] = bool(data.get("enabled"))
    data["kind"] = data.get("kind") or "nyaa"
    try:
        data["params"] = json.loads(data.get("params") or "{}")
    except (TypeError, ValueError):
        data["params"] = {}
    return data


def public_row(row: dict[str, Any]) -> dict[str, Any]:
    """API-facing source row: never echo stored cookies back to clients."""
    data = dict(row)
    params = dict(data.get("params") or {})
    if "cookie" in params:
        data["cookie_set"] = bool(params.get("cookie"))
        params.pop("cookie", None)
    data["params"] = params
    return data


def list_sources(only_enabled: bool = False) -> list[dict[str, Any]]:
    sql = "SELECT * FROM sources"
    if only_enabled:
        sql += " WHERE enabled=1"
    sql += " ORDER BY id"
    counts = repo.source_counts()
    with db.session() as conn:
        rows = [_row(r) for r in conn.execute(sql)]
    for row in rows:
        row["count"] = counts.get(int(row["id"]), 0)
    return rows


def get_source(source_id: int) -> dict[str, Any] | None:
    with db.session() as conn:
        row = conn.execute("SELECT * FROM sources WHERE id=?", (source_id,)).fetchone()
    return _row(row) if row else None


def _clean_url(url: str) -> str:
    value = (url or "").strip()
    if not value.startswith(("http://", "https://")):
        raise HTTPException(status_code=400, detail="订阅源地址必须以 http:// 或 https:// 开头")
    return value


def save_source(payload: dict[str, Any], source_id: int | None = None, *, preserve_blank_cookie: bool = True,
                allow_formal: bool = False) -> dict[str, Any]:
    kind = str(payload.get("kind") or "nyaa").strip()
    if kind not in sites.KINDS:
        raise HTTPException(status_code=400, detail=f"不支持的源类型：{kind}")
    if kind == "javbus" and not allow_formal:
        raise HTTPException(status_code=400, detail="JavBus API 只能通过外部 API 正式来源授权流程创建")
    if source_id is not None:
        with db.session() as conn:
            existing = conn.execute("SELECT external_api FROM sources WHERE id=?", (source_id,)).fetchone()
        if existing is not None and int(existing["external_api"] or 0) == 1:
            raise HTTPException(status_code=400, detail="正式 API 来源由授权流程管理，不能在此直接修改")
    raw_params = payload.get("params")
    if raw_params is None:
        raw_params = {}
    if not isinstance(raw_params, dict):
        raise HTTPException(status_code=400, detail="params 必须是对象")
    params = dict(raw_params)
    # v2026-12-21c: 全局中文优先；显式选择保留原文才写 original。
    if "title_language" in params:
        params["title_language"] = "original" if str(params.get("title_language") or "").lower() == "original" else "zh"
        params["title_language_explicit"] = True
    else:
        params.setdefault("title_language", "zh")
        params.setdefault("title_language_explicit", False)
    params["title_language_config_version"] = 1
    if kind in ("nyaa", "rss"):
        url = _clean_url(str(payload.get("url") or ""))
    else:
        # knaben / apibay 用的是固定接口，url 允许留空；给了就校验一下
        url = str(payload.get("url") or "").strip() or f"{kind}://default"
        if url.startswith("http"):
            url = _clean_url(url)
    name = str(payload.get("name") or "").strip() or url
    enabled = 1 if payload.get("enabled", True) else 0
    category = str(payload.get("default_category") or "").strip() or None
    parsed = categories.parse_rss_url(url) or {}
    site_category = parsed.get("category")
    site_filter = parsed.get("filter")
    with db.session() as conn:
        if source_id is not None:
            old_row = conn.execute("SELECT params FROM sources WHERE id=?", (source_id,)).fetchone()
            if old_row is not None:
                try:
                    old_params = json.loads(old_row["params"] or "{}")
                except (TypeError, ValueError):
                    old_params = {}
                # Blank cookie input from the settings UI means "keep the stored
                # secret unchanged". Internal callers that intentionally clear a
                # legacy cookie pass preserve_blank_cookie=False.
                if preserve_blank_cookie and old_params.get("cookie") and not str(params.get("cookie") or "").strip():
                    params = dict(params)
                    params["cookie"] = old_params["cookie"]
        params_json = json.dumps(params, ensure_ascii=False, sort_keys=True)
        # 同一个接口可以挂多条源（Knaben 一条「素人」、一条「無修正」），
        # 所以去重要连 params 一起比；RSS 这类 params 恒为空的仍然按地址去重。
        clash = None
        for row in conn.execute(
            "SELECT id, url, kind, params FROM sources WHERE id IS NOT ?", (source_id,)
        ):
            if row["url"] != url or row["kind"] != kind:
                continue
            if kind in ("knaben", "apibay", "javdb") and row["params"] != params_json:
                continue
            clash = row
            break
        if clash:
            raise HTTPException(status_code=400, detail="这个地址已经加过了")
        if source_id is None:
            cursor = conn.execute(
                """INSERT INTO sources(name, url, enabled, default_category, category, filter, kind, params, created_at)
                   VALUES(?,?,?,?,?,?,?,?,?)""",
                (name, url, enabled, category, site_category, site_filter, kind, params_json, int(time.time())),
            )
            source_id = int(cursor.lastrowid)
        else:
            if not conn.execute("SELECT 1 FROM sources WHERE id=?", (source_id,)).fetchone():
                raise HTTPException(status_code=404, detail="source not found")
            conn.execute(
                """UPDATE sources SET name=?, url=?, enabled=?, default_category=?,
                          category=?, filter=?, kind=?, params=? WHERE id=?""",
                (name, url, enabled, category, site_category, site_filter, kind, params_json, source_id),
            )
    result = get_source(int(source_id))
    assert result is not None
    _bust_health_cache()
    return result


def delete_source(source_id: int) -> None:
    with db.session() as conn:
        row = conn.execute("SELECT external_api FROM sources WHERE id=?", (source_id,)).fetchone()
        if row is not None and int(row["external_api"] or 0) == 1:
            raise HTTPException(status_code=400, detail="正式 API 来源需先撤销授权，不能直接删除")
        cur = conn.execute("DELETE FROM sources WHERE id=?", (source_id,))
        if cur.rowcount == 0:
            raise HTTPException(status_code=404, detail="source not found")
    _bust_health_cache()


_STAT_KEYS = {
    "lists_scanned", "works_scanned", "details_planned", "details_success",
    "details_failed", "details_empty", "magnets_parsed", "out_of_range",
    "unknown_size", "unknown_time", "skipped_cooldown", "skipped_budget",
    "known_rechecks", "known_recheck_success", "known_recheck_failed",
    "invalid_hash", "versions_new", "versions_updated", "items_returned",
    "versions_unchanged", "works_unique", "http_requests", "detail_requests",
    "detail_cache_hits", "signal_changed", "anchors_total", "anchors_invalid",
    "anchors_duplicate", "anchors_truncated", "anchors_submitted", "stopped_early",
    "backfill_requests", "backfill_stopped", "detail_state_committed", "partial_error",
    "details_attempted", "details_committed", "works_new", "works_signal_changed",
    "works_due", "works_unknown", "pending_total", "pending_oldest_at",
    "pending_first", "pending_changed", "pending_due", "pending_incomplete",
    "pending_unknown", "pending_redundant", "pending_cooldown", "pending_actionable",
    "pending_reconciled", "pending_age_1d", "pending_age_3d", "pending_age_7d",
    "plan_fresh", "plan_pending", "plan_due", "detail_committed",
    "detail_outqueued", "detail_missing",
    "quality_unknown", "quality_conflict", "size_conflict", "time_conflict",
    "time_trusted", "duplicate_conflict",
    "feed_entries", "feed_versions", "feed_truncated", "feed_missing_fields",
    "feed_conflicts", "feed_root_rss", "feed_root_atom", "feed_torznab",
    "feed_ok_empty", "feed_metadata_only", "feed_partial", "feed_parse_ok",
    "feed_http_requests", "list_layout", "list_empty", "identity_mismatch",
    "ingest_new_hashes", "ingest_new_relations", "ingest_existing_relations",
    "ingest_updated", "ingest_unchanged",
    "detail_structure_unknown", "detail_permission_denied",
    "identity_matched", "identity_mismatched", "identity_unreadable",
    "identity_evidence_panel_label", "identity_evidence_title_prefix",
    "identity_evidence_canonical", "identity_evidence_structured_attribute",
    "rating_saved", "rating_schema_changed", "rating_unknown_votes",
    "details_unattempted", "lists_failed", "list_permission_denied",
    "backfill_attempted", "backfill_success", "backfill_failed",
    "metadata_attempted", "metadata_success", "metadata_failed",
    "gate_blocked",
    "feed_entries_seen", "feed_items_kept", "feed_items_dropped", "feed_cross_page_overlap",
    "feed_seeders_provided", "feed_seeders_zero", "feed_seeders_missing",
    "feed_seeders_conflict", "feed_seeders_attr", "feed_seeders_field",
    "feed_seeders_description", "feed_time_source_published",
    "feed_time_article_only", "feed_time_both", "feed_time_unknown",
    "feed_time_exact_midnight", "feed_time_article_date",
    "javbus_lists", "javbus_pages_read", "javbus_movies", "javbus_movies_rejected",
    "javbus_details_attempted", "javbus_details_ok", "javbus_details_failed",
    "javbus_versions_blocked",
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
    "javbus_share_valid", "javbus_latest_share_ymd",
    "javbus_date_ok", "javbus_date_unknown", "javbus_date_invalid",
    "javbus_meta_ok", "javbus_meta_invalid", "javbus_meta_missing", "javbus_meta_legacy",
    "javbus_seeders_unknown",
}

ROUND_OUTCOMES = {
    "ok_new", "ok_no_new", "ok_legal_empty", "ok_metadata", "partial",
    "blocked", "failed", "unknown",
}


def _bust_health_cache() -> None:
    try:
        from . import source_health
        source_health.clear_cache()
    except Exception:  # noqa: BLE001
        pass


def _safe_stats(stats: dict[str, Any] | None) -> str | None:
    if not stats:
        return None
    from . import collect_reasons

    clean: dict[str, Any] = {}
    for k, v in stats.items():
        if k in _STAT_KEYS and isinstance(v, (int, float)) and not isinstance(v, bool):
            clean[k] = int(v)
        elif k == "outcome" and isinstance(v, str) and v in ROUND_OUTCOMES:
            clean[k] = v
        elif k == "stop_reason" and isinstance(v, str) and v in collect_reasons.REASONS:
            clean[k] = v
        elif k == "stop_stage" and isinstance(v, str) and v in collect_reasons.STAGES:
            clean[k] = v
        elif k == "reasons" and isinstance(v, dict):
            bucket = {}
            for code, n in v.items():
                if code in collect_reasons.REASONS and isinstance(n, (int, float)) and not isinstance(n, bool) and n > 0:
                    bucket[code] = int(n)
            if bucket:
                clean[k] = bucket
    # Only whitelisted counters/enums, never raw URLs/magnets/headers.
    return json.dumps(clean, ensure_ascii=False, sort_keys=True)


def record_round(source_id: int | None, ok: bool, stats: dict[str, Any] | None = None,
                 *, outcome: str | None = None) -> int | None:
    if source_id is None:
        return None
    payload = dict(stats or {})
    if outcome and outcome in ROUND_OUTCOMES:
        payload["outcome"] = outcome
    try:
        with db.session() as conn:
            cur = conn.execute(
                "INSERT INTO source_rounds(source_id, at, ok, stats) VALUES(?,?,?,?)",
                (int(source_id), int(time.time()), 1 if ok else 0, _safe_stats(payload) or "{}"),
            )
            round_id = int(cur.lastrowid) if cur.lastrowid is not None else None
            conn.execute(
                """DELETE FROM source_rounds WHERE source_id=? AND id NOT IN (
                       SELECT id FROM source_rounds WHERE source_id=? ORDER BY id DESC LIMIT 50)""",
                (int(source_id), int(source_id)),
            )
            round_id_out = round_id
    except Exception:  # noqa: BLE001 - coverage history must not fail a scrape
        return None
    _bust_health_cache()
    return round_id_out


def mark_run(
    source_id: int | None,
    count: int = 0,
    error: str | None = None,
    new: int | None = None,
    stats: dict[str, Any] | None = None,
) -> None:
    """记录一次抓取结果。

    last_run 是最近一次尝试（成功或失败），last_ok 只在成功时更新；失败时
    last_ok / last_new 保持上一次成功值，面板才能同时显示「最近成功」和「当前失败」。
    """
    if source_id is None:
        return
    now = int(time.time())
    with db.session() as conn:
        safe_stats = _safe_stats(stats)
        if error:
            from .redact import sanitize_error

            conn.execute(
                "UPDATE sources SET last_run=?, last_count=?, last_error=?, last_stats=? WHERE id=?",
                (now, count, sanitize_error(error), safe_stats, source_id),
            )
        else:
            conn.execute(
                """UPDATE sources SET last_run=?, last_count=?, last_error=NULL,
                          last_ok=?, last_new=?, last_stats=? WHERE id=?""",
                (now, count, now, int(new or 0), safe_stats, source_id),
            )
    _bust_health_cache()


def seed_default() -> None:
    """老库升级：把原来的单条 `feed.url` 变成一条订阅源，幂等。"""
    with db.session() as conn:
        exists = conn.execute("SELECT 1 FROM sources LIMIT 1").fetchone()
        if exists:
            return
        url = str(settings_store.get("feed.url") or config.DEFAULT_RSS)
        cursor = conn.execute(
            """INSERT INTO sources(name, url, enabled, default_category, created_at)
               VALUES(?,?,?,?,?)""",
            (DEFAULT_NAME, url, 1, None, int(time.time())),
        )
        # 单源时代入库的种子都属于这一条，顺手回填，否则按源筛选会把老数据漏掉
        conn.execute(
            "UPDATE torrents SET source_id=? WHERE source_id IS NULL", (int(cursor.lastrowid),)
        )
