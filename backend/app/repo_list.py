"""种子列表查询（list_torrents）。

从 repo.py 拆出来：这一个函数 330 行、占原文件四分之一，而它和「写种子」「抓封面」
「番号台账」都不共享状态。搬走后 repo.py 只剩真正需要集中管理的写路径。

慢查询计时留在 repo.py 的包装层（这里只暴露 LAST_MS），因为计数器是 repo 的模块级
变量，metrics 与测试都直接读它。
"""
from __future__ import annotations

import hashlib
import json
import logging
import math
import os
import re
import sqlite3
import threading
import time
from typing import Any

from . import db, discovery, identity, time_evidence, workmeta
from . import history as history_facts

# 只要在 qBittorrent 里存在过就算「下过」，包括后来被删掉的（removed）。
# 与 repo.DONE_STATUSES 同源，改动要两边一起。
DONE_STATUSES = ("added", "exists", "completed", "removed")
_STATUS_SQL = "(" + ", ".join("'" + name + "'" for name in DONE_STATUSES) + ")"
_JD_SCOPES = ("ranking", "censored", "uncensored", "western", "fc2", "anime")

# The per-row overlay of the folded list. Kept in one place so the single-query
# path and the two-step grouped path (see _grouped_page) select exactly the same
# columns: the API contract must not depend on which path served the page.
_ROW_TAIL_SQL = f"""EXISTS(SELECT 1 FROM download_log d WHERE d.infohash=x.infohash
                                   AND d.status IN {_STATUS_SQL}) AS downloaded,
                       (SELECT d.status FROM download_log d
                         WHERE d.infohash = x.infohash
                         ORDER BY d.added_at DESC, d.rowid DESC LIMIT 1) AS download_status,
                       (SELECT d.finished_at FROM download_log d
                         WHERE d.infohash = x.infohash AND d.finished_at IS NOT NULL
                         ORDER BY d.added_at DESC, d.rowid DESC LIMIT 1) AS download_finished_at,
                       (SELECT MAX(COALESCE(d.progress, 0)) FROM download_log d
                         WHERE d.infohash = x.infohash) AS download_progress,
                       EXISTS(SELECT 1 FROM downloaded_codes dc
                               WHERE dc.code_key IS NOT NULL AND dc.code_key = x.code_key) AS code_downloaded,
                       (SELECT dc.status FROM downloaded_codes dc
                         WHERE dc.code_key IS NOT NULL AND dc.code_key = x.code_key) AS code_status,
                       EXISTS(SELECT 1 FROM deferred_downloads df
                               WHERE df.infohash = x.infohash AND df.status = 'waiting') AS deferred_waiting,
                       (SELECT COUNT(*) FROM torrents v
                         WHERE v.code_key IS NOT NULL AND v.code_key = x.code_key) AS variants,
                       (SELECT s.kind FROM sources s WHERE s.id = x.source_id) AS source_kind"""

# v2026-12-23r: one boolean can't carry "this hash" vs "same code, other hash".
# download_state is exact-hash only; same_code_history is a separate, explainable
# hint and never implies the current hash was sent.
DOWNLOAD_STATES = ("never", "active", "completed", "removed", "added", "unknown")


def _download_state(status: Any, progress: Any = 0) -> str:
    s = str(status or "").strip().lower()
    if not s:
        return "never"
    if s == "completed":
        return "completed"
    if s == "removed":
        return "removed"
    if s == "stalled":
        return "active"
    if s in ("added", "exists"):
        try:
            p = float(progress or 0)
        except (TypeError, ValueError):
            p = 0.0
        return "active" if 0.0 < p < 0.999 else "added"
    if s in ("uncertain", "unknown"):
        return "unknown"
    return "never"


def attach_download_semantics(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Attach exact-hash state and unified work-history facts to list rows.

    ``download_state`` / ``exact_downloaded`` describe THIS infohash only.
    ``current_hash_*`` / ``work_history_exists`` / ``known_other_hash_count`` /
    ``ledger_only`` / ``unknown_hash_history`` / ``ambiguous`` come from the
    shared :mod:`app.history` definition (verified alias groups only).
    """
    if not rows:
        return rows
    for row in rows:
        state = _download_state(row.get("download_status"), row.get("download_progress"))
        row["download_state"] = state
        row["exact_downloaded"] = state in ("completed", "removed", "added", "active")
    return history_facts.attach(rows)


def _relation_reason(reasons: list[str]) -> str:
    """Short Chinese reason for a source pill that cannot be sent as-is."""
    from . import selector

    text = selector._reason_text({"reasons": reasons})  # noqa: SLF001
    return text


def _relation_items(
    row: dict[str, Any],
    rels: list[dict[str, Any]],
    primary: int,
    threshold: int,
    now_i: int,
) -> list[dict[str, Any]]:
    """Build per-source evidence entries for one row (current hash only).

    ``can_send`` is a *static* pre-check from stored evidence (size/magnet/
    conflict/source enabled) — it is NOT a live seeder measurement; the
    client must present it as "static candidate" and the send path re-probes.
    """
    from . import selector

    h = str(row.get("infohash") or "").lower()
    items: list[dict[str, Any]] = []
    for rel in rels:
        sid = int(rel["source_id"] or 0)
        enabled = bool(rel["enabled"])
        size = int(rel["size_bytes"] or 0)
        magnet = str(rel["magnet"] or "")
        conflict = int(rel["size_conflict"] or 0)
        owner_sid = rel.get("owner_source_id")
        is_non_owner = owner_sid is None or int(owner_sid) != sid
        display = db.source_display_value(
            rel.get("source_code_key"), rel.get("version_title_raw"), rel.get("title"),
            is_non_owner=is_non_owner,
            source_code_state=rel.get("source_code_state"),
        )
        probe = {
            "infohash": h,
            "code": display or "",
            "code_key": display or "",
            "title": rel.get("title") or "",
            "size_bytes": size,
            "size_conflict": conflict,
            "magnet": magnet,
            "source_id": sid,
            "source_kind": rel.get("kind") or "",
            "source_enabled": enabled,
            "evidence_source": "source",
        }
        ev = selector.evaluate([probe], {}, threshold=threshold, now=now_i)[0]
        can_send = bool(ev.get("eligible")) or bool(ev.get("oversize_confirmable"))
        reason = ""
        if not enabled:
            reason = "来源已停用"
        elif not magnet:
            reason = "该来源没有磁链"
        elif not can_send:
            blocking = [
                r for r in (ev.get("reasons") or [])
                if r not in ("not_probed", "probe_expired", "seeders_below_threshold")
            ]
            reason = _relation_reason(blocking) if blocking else "当前不可发送"
        if conflict:
            status = "conflict"
        elif not enabled or not magnet:
            status = "unavailable"
        elif size > 0:
            status = "verified"
        else:
            status = "unknown"
        items.append({
            "source_id": sid,
            "display_name": str(rel.get("name") or f"来源 #{sid}"),
            "kind": str(rel.get("kind") or ""),
            "enabled": enabled,
            "via": "owner" if sid == primary else "relation",
            "has_magnet": bool(magnet),
            "size_bytes": size,
            "title": str(rel.get("title") or ""),
            "first_at": int(rel.get("first_at") or 0) or None,
            "posted_at": int(rel.get("posted_at") or 0) or None,
            "evidence_status": status,
            "evidence_basis": "static",
            "can_send": can_send,
            "selected": sid == primary,
            "reason": reason,
            "needs_confirmation": bool(ev.get("oversize_confirmable")),
        })
    items.sort(key=lambda x: (0 if x["selected"] else 1, -int(x["size_bytes"] or 0), int(x["source_id"])))
    return items


def _source_rows_for(conn: Any, hashes: list[str]) -> dict[str, list[dict[str, Any]]]:
    found: dict[str, list[dict[str, Any]]] = {}
    marks = ",".join("?" for _ in hashes)
    for r in conn.execute(
        f"""SELECT si.infohash AS infohash, si.source_id AS source_id,
                   si.size_bytes AS size_bytes, si.magnet AS magnet,
                   si.size_conflict AS size_conflict, si.title AS title,
                   si.source_code_key AS source_code_key,
                   si.source_code_state AS source_code_state,
                   si.version_title_raw AS version_title_raw,
                   si.first_at AS first_at, si.posted_at AS posted_at,
                   t.source_id AS owner_source_id,
                   s.name AS name, s.kind AS kind, s.enabled AS enabled
              FROM source_items si JOIN sources s ON s.id = si.source_id
              LEFT JOIN torrents t ON t.infohash = si.infohash
             WHERE si.infohash IN ({marks})""",
        tuple(hashes),
    ).fetchall():
        found.setdefault(str(r["infohash"]).lower(), []).append(dict(r))
    return found


def attach_source_relations(
    rows: list[dict[str, Any]],
    source_id: int | None = None,
    *,
    limit: int = 8,
    now: int | None = None,
) -> list[dict[str, Any]]:
    """Attach bounded per-source relations for card pills / source selectors.

    One grouped query for all rows (no per-card N+1). Every entry carries its
    own source evidence (size, magnet, conflict) and a server-side static
    ``can_send`` with a reason; the client only renders what the server decided.
    ``source_relations_total`` is the true count — the capped list is never
    presented as the total.
    """
    if not rows:
        return rows
    from . import selector

    hashes = [str(r.get("infohash") or "").lower() for r in rows]
    hashes = [h for h in dict.fromkeys(hashes) if h]
    if not hashes:
        return rows
    now_i = int(now if now is not None else time.time())
    threshold = selector.min_seeders()
    with db.session() as conn:
        found = _source_rows_for(conn, hashes)
    for row in rows:
        h = str(row.get("infohash") or "").lower()
        primary = int(source_id or row.get("source_id") or 0)
        items = _relation_items(row, found.get(h, []), primary, threshold, now_i)
        row["source_relations_total"] = len(items)
        row["source_relations_truncated"] = len(items) > limit
        row["source_relations"] = items[:limit]
    return rows


def list_source_relations(
    infohash: str,
    source_id: int | None = None,
    *,
    limit: int = 50,
    offset: int = 0,
    now: int | None = None,
) -> dict[str, Any]:
    """Bounded full relation list for one exact hash ("查看全部关系")."""
    from . import selector

    h = str(infohash or "").strip().lower()
    if not re.fullmatch(r"[0-9a-f]{40}", h):
        return {"infohash": h, "total": 0, "items": [], "limit": limit, "offset": offset}
    limit = max(1, min(int(limit or 50), 100))
    offset = max(0, int(offset or 0))
    now_i = int(now if now is not None else time.time())
    threshold = selector.min_seeders()
    with db.session() as conn:
        row = conn.execute(
            "SELECT infohash, code, code_key, title, source_id FROM torrents WHERE infohash = ?", (h,)
        ).fetchone()
        if row is None:
            return {"infohash": h, "total": 0, "items": [], "limit": limit, "offset": offset}
        rels = _source_rows_for(conn, [h]).get(h, [])
    rowd = dict(row)
    items = _relation_items(rowd, rels, int(source_id or rowd.get("source_id") or 0), threshold, now_i)
    return {
        "infohash": h,
        "total": len(items),
        "items": items[offset:offset + limit],
        "limit": limit,
        "offset": offset,
        "evidence_basis": "static",
    }


# 上一次查询耗时（毫秒）；保留给既有诊断/兼容读取。
# repo.list_torrents 使用本次调用在关联装配前写入的线程局部计时结果。
LAST_MS = 0.0
_LAST_CALL_MS = threading.local()

logger = logging.getLogger("app.repo")


class CursorInvalid(ValueError):
    """Cursor no longer matches the current sort/filter/mode signature."""
_TRACE = bool(os.environ.get("SUK_SQL_TRACE"))

LAST_BREAKDOWN: dict[str, float] = {}

SORTS = ("date", "published", "first_seen", "added", "rating", "seeders", "leechers", "size", "source_order", "discovered")


def normalize_sort(sort: str, *, code_source_id: int = 0) -> str:
    """The effective sort after applying the same fallback everywhere.

    source_order is only meaningful inside a JavDB site view. Everywhere else it
    falls back to date instead of referencing an unjoined site relation.
    """
    s = sort if sort in SORTS else "date"
    if s == "source_order" and not code_source_id:
        return "date"
    return s


def sqlite_supports_materialized_cte() -> bool:
    """Runtime SQLite capability check for ``WITH ... AS MATERIALIZED`` (3.35+).

    Older SQLite (or unusual shims without version info) must keep the original
    query path; no feature-dependent SQL is emitted unless this returns True.
    """
    try:
        return tuple(int(x) for x in sqlite3.sqlite_version_info) >= (3, 35, 0)
    except Exception:  # pragma: no cover - defensive for unusual sqlite shims
        return False


def cursor_anchor(cursor: str) -> int:
    """Extract the fixed days-window anchor from a cursor, or 0 when absent."""
    if not cursor:
        return 0
    try:
        raw = json.loads(cursor)
        if isinstance(raw, list) and len(raw) == 6 and isinstance(raw[5], int) and not isinstance(raw[5], bool):
            return int(raw[5]) if raw[5] > 0 else 0
    except (ValueError, TypeError, json.JSONDecodeError):
        return 0
    return 0


DISCOVER_CATEGORIES = discovery.DISCOVER_CATEGORIES


def discover_counts(*, days: int = 7, anchor: int = 0, source_id: int = 0) -> dict[str, Any]:
    """Distinct-hash counts for the canonical server-anchored discovery window.

    One scan with conditional COUNT(DISTINCT CASE ...) instead of five separate
    scans; the predicates are the same discovery.predicate_sql definitions used
    by the list query.
    """
    d, anchor, start = discovery.window(days, anchor)
    join = " JOIN source_items si ON si.infohash = t.infohash AND si.source_id = ?" if source_id else ""
    out: dict[str, Any] = {"anchor": anchor, "since": start, "days": d, "hashes": 0, "categories": {}}
    cats = ("all", "new_work", "new_version", "new_relation", "downloaded_new")
    cols = []
    params: list[Any] = []
    for cat in cats:
        pred, p = discovery.predicate_sql(cat, start, anchor, source_view=bool(source_id))
        cols.append(f"COUNT(DISTINCT CASE WHEN ({pred}) THEN t.infohash END) AS c_{cat}")
        params += p
    if source_id:
        # The JOIN placeholder appears after the SELECT-list predicates in SQL
        # text, so it must bind last (not first).
        params.append(source_id)
    sql = f"SELECT {', '.join(cols)} FROM torrents t{join} WHERE length(t.infohash) = 40"
    with db.session() as conn:
        row = conn.execute(sql, params).fetchone()
    out["hashes"] = int(row["c_all"] or 0)
    for cat in ("new_work", "new_version", "new_relation", "downloaded_new"):
        out["categories"][cat] = int(row["c_" + cat] or 0)
    return out


def discover_facets(
    *,
    days: int = 7,
    anchor: int = 0,
    source_id: int = 0,
    discover: str = "all",
    **filters: Any,
) -> dict[str, Any]:
    """Discovery counts in two clearly separated layers.

    - window: every new hash in the window (no feed filters).
    - filtered: hits under the current feed filters; ``categories`` keeps every
      filter including the site/resource category, varying only the discovery
      category chip, so the counts are an explicit facet of the current scope.
    All counts reuse list_torrents, never a second approximation of the filters.
    """
    d, anchor, start = discovery.window(days, anchor)
    current = discovery.normalize_discover(discover) or "all"
    out: dict[str, Any] = {
        "days": d, "anchor": anchor, "since": start,
        "window": discover_counts(days=d, anchor=anchor, source_id=source_id),
        "filtered": {"hashes": 0, "groups": 0, "categories": {}},
    }
    base = dict(filters)
    base.pop("all_versions", None)
    base.pop("cursor", None)
    base.pop("page", None)
    base.pop("limit", None)
    base.pop("sort", None)
    base.pop("discover", None)
    base["days"] = d
    base["window_anchor"] = anchor
    base["source_id"] = source_id
    for cat in ("new_work", "new_version", "new_relation", "downloaded_new"):
        facet = dict(base)
        # Preserve every current filter (including site category / source scope);
        # vary only the discovery category. The facet answer is "how many hits if
        # the user switches this one chip", never a silently widened scope.
        _, facet_total = list_torrents(
            **facet, discover=cat, all_versions=True, limit=1, page=1, sort="discovered",
            count_only=True,
        )
        out["filtered"]["categories"][cat] = int(facet_total)
    _, hashes_total = list_torrents(
        **base, discover=current, all_versions=True, limit=1, page=1, sort="discovered",
        count_only=True,
    )
    _, groups_total = list_torrents(
        **base, discover=current, all_versions=False, limit=1, page=1, sort="discovered",
        count_only=True,
    )
    out["filtered"]["hashes"] = int(hashes_total)
    out["filtered"]["groups"] = int(groups_total)
    out["filtered"]["category"] = current
    out["filtered"]["category_filter_ignored"] = False
    return out


def _grouped_page(
    conn: Any,
    *,
    join: str,
    join_params: list[Any],
    params: list[Any],
    clause: str,
    group_expr: str,
    time_expr: str,
    kind_expr: str,
    group_prec_expr: str,
    rating_cols: str,
    cursor_vals: list[Any] | None,
    limit: int,
    offset: int,
) -> tuple[list[Any], int, float, float]:
    """Two-step folded page: pick the work groups first, then their rows.

    The folded list shows one card per code ordered by the group's max time. A
    single window query has to sort *every* filtered row twice (seeders order
    for the representative, time order for the group columns) before it can
    order the page; with ~40k filtered rows that was ~0.8s. Here SQLite does one
    GROUP BY that also yields the total through ``COUNT(*) OVER ()``, and the
    window functions only see the few dozen groups on the current page.

    Ordering is ``_k1 DESC, _k2 ASC`` (the group key is unique, so the rowid
    tie-break of the single-query path can never fire between two groups).
    """
    started = time.perf_counter()
    g_cursor_where = ""
    g_cursor_params: list[Any] = []
    if cursor_vals:
        g_cursor_where = " WHERE (g._k1 < ? OR (g._k1 = ? AND g._k2 > ?))"
        g_cursor_params = [cursor_vals[0], cursor_vals[0], cursor_vals[1]]
    g_rows = conn.execute(
        f"""SELECT g._k1 AS _k1, g._k2 AS _k2, g._total AS _total FROM (
                SELECT {group_expr} AS _k2, MAX({time_expr}) AS _k1,
                       COUNT(*) OVER () AS _total
                  FROM torrents t{join}{clause}
                 GROUP BY 1) g{g_cursor_where}
             ORDER BY g._k1 DESC, g._k2 ASC LIMIT ?{"" if cursor_vals else " OFFSET ?"}""",
        [*join_params, *params, *g_cursor_params, limit, *([] if cursor_vals else [offset])],
    ).fetchall()
    count_ms = (time.perf_counter() - started) * 1000
    # ``COUNT(*) OVER ()`` is evaluated over every group *before* the cursor
    # filter, so the window value is the true total on continuation pages too.
    # v2026-12-23w: reuse it instead of paying a second full GROUP BY per
    # "next page" click. Only an empty tail page (no rows, no window value)
    # falls back to the explicit count so the caller still sees the total.
    total = int(g_rows[0]["_total"]) if g_rows else None
    if total is None:
        total = int(conn.execute(
            f"SELECT COUNT(*) AS c FROM (SELECT 1 FROM torrents t{join}{clause}"
            f" GROUP BY {group_expr})",
            join_params + params,
        ).fetchone()["c"])
    rows_started = time.perf_counter()
    rows: list[Any] = []
    if g_rows:
        gkeys = [str(r["_k2"]) for r in g_rows]
        marks = ",".join("?" for _ in gkeys)
        # When there is no WHERE yet, the group filter must open its own clause:
        # appended to the last LEFT JOIN's ON it would be a join condition and
        # filter nothing (every row still came back for an unfiltered list).
        g_in = f"{group_expr} IN ({marks})"
        inner = (
            "SELECT t.rowid AS _rid, t.infohash, t.code_key, t.source_id"
            + rating_cols
            + f""", ROW_NUMBER() OVER (
                       PARTITION BY {group_expr}
                       ORDER BY t.seeders DESC, t.size_bytes DESC, t.rowid ASC) AS _rn"""
            + f", MAX({time_expr}) OVER (PARTITION BY {group_expr}) AS _g_time"
            + f", MAX({time_expr}) OVER (PARTITION BY {group_expr}) AS _k1"
            + f", {group_expr} AS _k2"
            + f", FIRST_VALUE(t.infohash) OVER (PARTITION BY {group_expr}"
              f" ORDER BY {time_expr} DESC, t.infohash ASC) AS _g_hash"
            + f", FIRST_VALUE({kind_expr}) OVER (PARTITION BY {group_expr}"
              f" ORDER BY {time_expr} DESC, t.infohash ASC) AS _g_kind"
            + f", FIRST_VALUE({group_prec_expr}) OVER (PARTITION BY {group_expr}"
              f" ORDER BY {time_expr} DESC, t.infohash ASC) AS _g_prec"
            + ", wrel.release_at AS work_release_at"
            + f" FROM torrents t{join}{clause}"
            + (f" AND {g_in}" if clause else f" WHERE {g_in}")
        )
        fetched = conn.execute(
            f"""SELECT t2.*, x._k1 AS _k1, x._k2 AS _k2, x._rid AS _rid,
                       x.work_release_at AS work_release_at,
                       x.rating AS rating, x.rating_votes AS rating_votes,
                       x.rating_at AS rating_at, x.rating_status AS rating_status,
                       x.rating_attempt_status AS rating_attempt_status,
                       x.rating_attempted_at AS rating_attempted_at,
                       x.rating_error AS rating_error,
                       x.rating_retry_after AS rating_retry_after,
                       x._g_time AS _g_time, x._g_hash AS _g_hash,
                       x._g_kind AS _g_kind, x._g_prec AS _g_prec,
                       {_ROW_TAIL_SQL}
                FROM ({inner}) x JOIN torrents t2 ON t2.rowid = x._rid
                WHERE x._rn = 1""",
            [*join_params, *params, *gkeys],
        ).fetchall()
        order_map = {str(r["_k2"]): i for i, r in enumerate(g_rows)}
        rows = sorted(fetched, key=lambda r: order_map.get(str(r["_k2"]), len(order_map)))
    rows_ms = (time.perf_counter() - rows_started) * 1000
    return rows, total, count_ms, rows_ms


def list_torrents(
    *,
    page: int = 1,
    limit: int = 48,
    query: str = "",
    sort: str = "date",
    category: str = "",
    scope: str = "",
    min_seeders: int = 0,
    cover: str = "any",
    min_size: int = 0,
    max_size: int = 0,
    code: str = "",
    infohash: str = "",
    source_id: int = 0,
    filter_id: str = "",
    days: int = 0,
    tag: str = "",
    maker: str = "",
    min_rating: float = 0,
    max_rating: float = 0,
    unrated: bool = False,
    lang: str = "",
    hide_downloaded: bool = False,
    hide_viewed: bool = False,
    include_downloaded: bool = False,
    code_source_id: int = 0,
    all_versions: bool = False,
    min_year: int = 0,
    cursor: str = "",
    hide_before: int = 0,
    preferred: str = "",
    window_anchor: int = 0,
    candidate_mode: bool = False,
    history: str = "",
    qb_hashes: list[str] | None = None,
    discover: str = "",
    watch_user: str = "",
    watch_rev: str = "",
    work_prop: str = "",
    work_prop_mode: str = "",
    hide_exact_downloaded: bool = False,
    hide_code_history: bool = False,
    count_only: bool = False,
) -> tuple[list[dict[str, Any]], int]:
    from .selector import MAX_BYTES, MIN_BYTES

    # 本次调用的计时结果仅在关联装配前的原计时点写入；提前返回或异常
    # 不得让包装层读到上一次调用的旧值。
    _LAST_CALL_MS.value = None

    sort = normalize_sort(sort, code_source_id=code_source_id)
    discover = discovery.normalize_discover(discover)
    if discover:
        sort = "discovered"
    if preferred not in ("", "preferred", "excluded"):
        preferred = ""
    work_prop_mode = "any" if str(work_prop_mode or "").lower() == "any" else "all"
    work_tokens = sorted(dict.fromkeys(
        x.strip() for x in str(work_prop or "").split(",") if x.strip()
    ))
    if history not in ("", "no_history", "same_code_new", "in_qb", "current", "other", "unknown", "not_current"):
        history = ""
    source_view = bool(source_id or code_source_id)
    added_javdb_compat = False
    if sort == "added" and source_id and not code_source_id:
        with db.session() as conn:
            src_row = conn.execute(
                "SELECT kind FROM sources WHERE id=?", (int(source_id),)
            ).fetchone()
            added_javdb_compat = bool(src_row and str(src_row["kind"] or "") == "javdb")
    added_uses_stable_id = bool(
        sort == "added" and not code_source_id and not added_javdb_compat
    )
    eff_size = "si.size_bytes" if source_view else "t.size_bytes"
    eff_conflict = (
        "si.size_conflict" if source_view
        else "(SELECT MAX(sc.size_conflict) FROM source_items sc WHERE sc.infohash = t.infohash)"
    )
    # Source-scoped identity never falls back to the mutable global torrent key:
    # own title/version evidence wins; an existing per-source key is the final
    # source-local fallback (legacy hyphen keys / real JavBus adapter).
    raw_source_identity_expr = (
        db.source_identity_sql("si", "t")
        if source_view
        else "NULLIF(suk_code_key(t.code_key), '')"
    )
    raw_source_display_expr = (
        db.source_display_sql("si", "t")
        if source_view
        else "NULLIF(t.code_key, '')"
    )
    # The materialized source-relation CTE amortizes identity/display UDFs only
    # for whole-source list views. Highly selective index/probe calls keep the
    # original query path so they do not pay to materialize the entire source.
    # Mismatched internal ids also keep the original path, preserving its exact
    # version/variants/excluded/total/order semantics.
    selective_legacy = bool(
        infohash or code or query or all_versions or count_only or candidate_mode
        or work_tokens or history or watch_user
    )
    mismatched_source_ids = bool(
        source_id and code_source_id and int(source_id) != int(code_source_id)
    )
    optimize_source_view = bool(
        source_view
        and not selective_legacy
        and not mismatched_source_ids
        and sqlite_supports_materialized_cte()
    )
    source_identity_expr = (
        "si._src_identity" if optimize_source_view else raw_source_identity_expr
    )
    source_display_expr = (
        "si._src_display" if optimize_source_view else raw_source_display_expr
    )
    if source_view:
        _view_is_javdb = bool(code_source_id)
        _view_sc = "sc" if _view_is_javdb else None
        source_category_expr = db.source_category_id_sql("si", _view_sc, javdb=_view_is_javdb)
        source_scope_expr = db.source_scope_sql("si", _view_sc, javdb=_view_is_javdb)
    else:
        source_category_expr = "t.category_id"
        source_scope_expr = "t.source_scope"
    # Hard static eligibility shared by the preferred view: valid hash, a code,
    # an enabled source relation, a known own-source size in [1 GiB, 10 GiB),
    # and no conflicting source size evidence. Live seeders/probe are NOT part
    # of this static filter; they are shown as availability in the version modal.
    _hash_ok = "length(t.infohash) = 40 AND t.infohash NOT GLOB '*[^0-9a-f]*'"
    if source_view:
        _code_ok = f"{source_identity_expr} IS NOT NULL AND {source_identity_expr} <> ''"
    else:
        _code_ok = "t.code_key IS NOT NULL AND t.code_key <> '' AND t.code_key NOT LIKE 'h:%'"
    _size_ok = f"({eff_size} >= {int(MIN_BYTES)} AND {eff_size} < {int(MAX_BYTES)})"
    _conflict_ok = f"COALESCE({eff_conflict}, 0) = 0"
    if source_view:
        _sid = int(source_id or code_source_id)
        _rel_ok = f"EXISTS (SELECT 1 FROM sources s WHERE s.id = {_sid} AND s.enabled = 1)"
    else:
        _rel_ok = (
            "(EXISTS (SELECT 1 FROM source_items sx JOIN sources s ON s.id = sx.source_id"
            " WHERE sx.infohash = t.infohash AND s.enabled = 1)"
            " OR EXISTS (SELECT 1 FROM sources s2 WHERE s2.id = t.source_id AND s2.enabled = 1))"
        )
    preferred_expr = "(" + " AND ".join([_hash_ok, _code_ok, _size_ok, _conflict_ok, _rel_ok]) + ")"
    where: list[str] = []
    # 番号站要按「站点视图」筛：番号先被 nyaa 收录也一样要出现在 JavDB 这个源里，
    # 否则用户点开 JavDB 只看到「第一次入库时正好来自 JavDB」的那一小撮。
    # 源归属用 JOIN 而不是 WHERE EXISTS：source_items 主键是 (source_id, infohash)，
    # 一个种子在一个源里最多一行，JOIN 不会放大结果；但 SQLite 可以按主键顺序扫描
    # 这个源的全部条目，比「扫 2 万行 torrents、每行再探一次 EXISTS」快 4 倍。
    # 站点视图与普通源筛选共用这一段，语义不变。
    cte_prefix = ""
    base_join = ""
    base_params: list[Any] = []
    if code_source_id or source_id:
        base_params = [code_source_id or source_id]
        if optimize_source_view:
            cte_prefix = (
                "WITH src_si AS MATERIALIZED ("
                "SELECT si.*, "
                f"{raw_source_identity_expr} AS _src_identity, "
                f"{raw_source_display_expr} AS _src_display "
                "FROM source_items si WHERE si.source_id = ?) "
            )
            base_join = " JOIN src_si si ON si.infohash = t.infohash"
        else:
            base_join = " JOIN source_items si ON si.infohash = t.infohash AND si.source_id = ?"
    # Filter site_codes by the source's own normalized identities.  The
    # expression index idx_sc_source_norm(source_id, suk_code_key(code_key))
    # turns this into an index search instead of a full source/site_codes scan;
    # historical site rows not present in this source are never touched.
    if optimize_source_view:
        source_keys_sql = "SELECT DISTINCT _src_identity FROM src_si"
    else:
        source_keys_sql = (
            "SELECT DISTINCT " + db.source_identity_sql("si2", "t2")
            + " FROM source_items si2 LEFT JOIN torrents t2 ON t2.infohash = si2.infohash"
            + " WHERE si2.source_id = ?"
        )
    sc_join = ""
    sc_params: list[Any] = []
    source_release_join = ""
    source_release_params: list[Any] = []
    global_release_join = ""
    if source_view:
        _sid = int(code_source_id or source_id)
        if code_source_id:
            # Legacy site_codes rows may still carry a display key (e.g. SSIS-406)
            # while new rows use the canonical key (SSIS406).  Normalize both sides,
            # filter to this source's own keys (indexed), and pick one deterministic
            # row per (source, normalized code).  _max_release is computed in the
            # same pass so rank/category/release never scan site_codes twice.
            sc_join = (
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
                "    AND suk_code_key(sc.code_key) IN (" + source_keys_sql + ")"
                " ) WHERE _rn = 1 GROUP BY _norm_key"
                ") sc ON sc._norm_key = " + source_identity_expr
            )
            sc_params = [_sid] if optimize_source_view else [_sid, _sid]
            release_expr = "sc._max_release"
        else:
            source_release_join = (
                " LEFT JOIN ("
                "  SELECT suk_code_key(code_key) AS code_key, MAX(release_at) AS release_at"
                "  FROM site_codes"
                "  WHERE source_id = ? AND release_at > 0"
                "    AND suk_code_key(code_key) IN (" + source_keys_sql + ")"
                "  GROUP BY suk_code_key(code_key)"
                ") wrel ON wrel.code_key = " + source_identity_expr
            )
            source_release_params = [_sid] if optimize_source_view else [_sid, _sid]
            release_expr = "wrel.release_at"
    else:
        global_release_join = (
            " LEFT JOIN (SELECT suk_code_key(code_key) AS code_key,"
            " MAX(release_at) AS release_at FROM site_codes"
            " WHERE release_at > 0 GROUP BY suk_code_key(code_key)) wrel"
            " ON wrel.code_key = NULLIF(suk_code_key(t.code_key), '')"
        )
        release_expr = "wrel.release_at"
    cr_join = " LEFT JOIN code_ratings cr ON cr.code_key = t.code_key"
    join = base_join
    join_params: list[Any] = list(base_params)
    if source_view:
        if code_source_id:
            join += sc_join
            join_params += sc_params
        else:
            join += source_release_join
            join_params += source_release_params
    else:
        join += global_release_join
    # Explicit trusted time expressions. Never use work release date / site rank / now
    # as a torrent publish time; missing publish time falls back to first_seen proxy only
    # for the mixed default ordering.
    def _publish_expr() -> str:
        # Source view: only this source's own confirmed publish time. Never borrow
        # another source's global time; unknown stays NULL and may fall back to this
        # source's first-seen proxy only in the mixed default order.
        if source_id or code_source_id:
            return ("CASE WHEN COALESCE(si.time_kind,'') = 'source_published' "
                    "AND COALESCE(si.time_conflict,0) = 0 AND COALESCE(si.posted_at,0) > 0 "
                    "THEN si.posted_at ELSE NULL END")
        # Legacy time_kind='source' rows have no trustworthy evidence; keep them
        # historical/unknown rather than presenting an upload time as publish time.
        # Conflicting evidence is never sortable as trusted publish time.
        return ("CASE WHEN COALESCE(t.time_kind,'') = 'source_published' "
                "AND COALESCE(t.time_conflict,0) = 0 "
                "AND COALESCE(t.torrent_posted_at, t.source_published_at, 0) > 0 "
                "THEN COALESCE(t.torrent_posted_at, t.source_published_at) ELSE NULL END")

    def _first_expr() -> str:
        return "si.first_at" if (source_id or code_source_id) else "t.first_seen"

    # 观众评分按番号 JOIN 进来（1:1，不影响下面的折叠窗口函数，也不改 total 口径）。
    # 没有 code_key 的行（素人 / 无码散图）天然 JOIN 不上，也就没有评分，符合预期。
    join += cr_join
    if sort == "discovered" and not source_view and discover:
        _dart = int(window_anchor or 0) or int(time.time())
        _dstart = _dart - max(1, days or 7) * 86400
        # Aggregated once per hash instead of a correlated MAX subquery per row.
        join += (
            " LEFT JOIN (SELECT sx.infohash AS infohash, MAX(sx.first_at) AS rel_max"
            " FROM source_items sx JOIN sources s ON s.id = sx.source_id"
            " WHERE s.enabled = 1 AND sx.first_at >= ? AND sx.first_at <= ?"
            " GROUP BY sx.infohash) relwin ON relwin.infohash = t.infohash"
        )
        join_params += [_dstart, _dart]
    # Source view folds by its own normalized identity; a relation without any
    # source-local identity falls back to its hash instead of borrowing the
    # global (possibly other-source) code_key.
    group_expr = (
        f"COALESCE({source_display_expr}, 'h:' || t.infohash)"
        if source_view else "COALESCE(t.code_key, 'h:' || t.infohash)"
    )
    params: list[Any] = []
    if infohash:
        # Explicit single-hash membership probe for the smart final gate
        # (works even when the ordered scope window is truncated at 500 rows).
        where.append("t.infohash = ?")
        params.append(str(infohash).strip().lower())
    if source_view:
        _eff_zh = (
            "EXISTS (SELECT 1 FROM source_translations st JOIN sources ss ON ss.id = st.source_id"
            " WHERE st.source_id = si.source_id AND st.infohash = t.infohash"
            " AND ss.enabled = 1 AND COALESCE(json_extract(ss.params,'$.title_language'),'zh') <> 'original'"
            " AND st.status = 'ok' AND COALESCE(st.title_zh,'') != ''"
            " AND st.src_hash = suk_title_hash(si.title))"
        )
    else:
        _eff_zh = (
            "(EXISTS (SELECT 1 FROM source_translations st JOIN sources ss ON ss.id = st.source_id"
            " WHERE st.source_id = t.source_id AND st.infohash = t.infohash"
            " AND ss.enabled = 1 AND COALESCE(json_extract(ss.params,'$.title_language'),'zh') <> 'original'"
            " AND st.status = 'ok' AND COALESCE(st.title_zh,'') != ''"
            " AND st.src_hash = suk_title_hash((SELECT x.title FROM source_items x"
            "   WHERE x.source_id = t.source_id AND x.infohash = t.infohash)))"
            " OR (t.source_id IS NULL AND COALESCE(t.title_zh,'') != ''))"
        )
    if query:
        from .numbering import normalize_query

        like = f"%{query}%"
        # 用户可能把番号连写（fc2ppv5004007）或带分隔符（FC2-PPV-5004007），两种都要能命中
        code_key = normalize_query(query)
        key_like = f"%{code_key}%" if code_key else "\u0000"
        # A verified identity alias (e.g. START-679 / START679) must be
        # searchable without rewriting either stored key. Ambiguous groups
        # fail closed and keep only the requested query.
        alias_keys: list[str] = []
        ambiguous_identity = False
        if code_key:
            resolved = identity.resolve_alias(code_key)
            # Verified groups expand; a single stored variant also helps the
            # normalized query find its own key. Ambiguous groups fail closed:
            # no normalized LIKE/range and no alias expansion, only the exact
            # requested key (or a literal text match) is returned.
            if resolved.get("status") == "ambiguous":
                ambiguous_identity = True
            else:
                # Source identities are already compact. Stored aliases are
                # display keys and may contain spaces, hyphens or underscores.
                alias_keys = [code_key] if source_view else list(resolved.get("keys") or [])
        if ambiguous_identity:
            key_like = "\u0000"
        stripped = query.strip()
        if source_view:
            source_match = "si.title LIKE ?"
            params.append(like)
            # Check the normalized range first. Only its hits need the
            # guard against partial matches of a prefixed date display.
            partial_display = "si.source_code_key GLOB '*[A-Za-z]*[0-9][0-9][0-9][0-9][0-9][0-9][-_][0-9]*'"
            if code_key and not ambiguous_identity and stripped.upper() == code_key:
                # Only a retained source key can add a match: cheaply reject
                # rows missing its first or last character before computing the
                # trusted display. Allow separators anywhere in the stored key.
                source_match += (
                    " OR (si.source_code_key LIKE ? AND si.source_code_state IN ('own', 'source')"
                    f" AND UPPER(REPLACE({source_display_expr}, '-', '')) = ?)"
                )
                params += [f"%{code_key[0]}%{code_key[-1]}%", code_key]
        if db.FTS_ENABLED and len(stripped) >= 3:
            # 走 trigram 索引做子串匹配。注意不能写成
            #   rowid IN (...) OR infohash LIKE '%x%' OR code_key LIKE '%x%'
            # —— LIKE 那两个分支用不上索引，会把整表扫一遍，FTS 反而更慢。
            # 所以这里每个分支都必须能走索引：FTS 索引 / 主键等值 / code_key 范围。
            phrase = '"' + stripped.replace('"', '""') + '"'
            if source_view:
                # Source view searches the source's own title (or its effective
                # translation), never another source's global title that happens
                # to share the infohash.
                branches = [source_match]
            else:
                branches = ["t.rowid IN (SELECT rowid FROM torrents_fts WHERE torrents_fts MATCH ?)"]
                params.append(phrase)
            # Effective per-source zh title may differ from global torrents.title_zh.
            branches.append("(" + _eff_zh + " AND EXISTS (SELECT 1 FROM source_translations st2"
                            " JOIN sources s2 ON s2.id = st2.source_id"
                            " WHERE st2.infohash = t.infohash AND st2.status = 'ok'"
                            " AND st2.title_zh LIKE ?"
                            + (" AND st2.source_id = si.source_id" if source_view else " AND st2.source_id = t.source_id")
                            + "))")
            params.append(like)
            if re.fullmatch(r"[0-9a-fA-F]{40}", stripped):
                branches.append("t.infohash = ?")
                params.append(stripped.lower())
            if code_key and not ambiguous_identity:
                if source_view:
                    branches.append(f"({source_identity_expr} >= ? AND {source_identity_expr} < ?"
                                    f" AND NOT COALESCE({partial_display}, 0))")
                else:
                    branches.append("(t.code_key >= ? AND t.code_key < ?)")
                params += [code_key, code_key + "\uffff"]
            if stripped:
                if source_view:
                    branches.append(f"UPPER({source_display_expr}) = ?")
                else:
                    branches.append("UPPER(t.code_key) = ?")
                params.append(stripped.upper())
            if alias_keys:
                marks = ",".join("?" for _ in alias_keys)
                if source_view:
                    branches.append(f"{source_identity_expr} IN ({marks})")
                else:
                    branches.append(f"t.code_key IN ({marks})")
                params += alias_keys
            where.append("(" + " OR ".join(branches) + ")")
        else:
            # 短查询（<3 字，如「巨乳」）走不了 trigram，用 LIKE 兜底；译文也要能搜到
            alias_sql = ""
            if alias_keys:
                marks = ",".join("?" for _ in alias_keys)
                if source_view:
                    alias_sql = f" OR {source_identity_expr} IN ({marks})"
                else:
                    alias_sql = f" OR t.code_key IN ({marks})"
            raw_key = stripped.upper()
            if source_view:
                where.append("(" + source_match + " OR t.infohash LIKE ? OR "
                             + f"({source_identity_expr} LIKE ? AND NOT COALESCE({partial_display}, 0))"
                             + alias_sql + " OR ("
                             + _eff_zh + " AND EXISTS (SELECT 1 FROM source_translations st2"
                             " WHERE st2.infohash = t.infohash AND st2.status = 'ok' AND st2.title_zh LIKE ?"
                             " AND st2.source_id = si.source_id)))")
                params += [like, key_like]
                if alias_keys:
                    params += alias_keys
                params.append(like)
            else:
                where.append("(t.title LIKE ? OR t.title_zh LIKE ? OR t.infohash LIKE ? OR t.code_key LIKE ? OR UPPER(t.code_key) = ?"
                             + alias_sql + " OR ("
                             + _eff_zh + " AND EXISTS (SELECT 1 FROM source_translations st2"
                             " WHERE st2.infohash = t.infohash AND st2.status = 'ok' AND st2.title_zh LIKE ?"
                             " AND st2.source_id = t.source_id)))")
                params += [like, like, like, key_like, raw_key]
                if alias_keys:
                    params += alias_keys
                params.append(like)
    if filter_id == "2":
        # Trusted only：站点只给可信发布者的条目
        where.append("t.trusted = 1")
    elif filter_id == "1":
        # No remakes：排除重制版（列表页/ RSS 的 nyaa:remake）
        where.append("COALESCE(t.remake, 0) = 0")
    if preferred == "preferred":
        where.append(preferred_expr)
    elif preferred == "excluded":
        # Excluded is the complement of preferred at the *work-group* level:
        # a group with one preferred version is already in the preferred view,
        # so its other versions must not make the same card appear again.
        #
        # v2026-12-23w: compute the preferred group keys once and use NOT IN.
        # The previous correlated NOT EXISTS re-scanned the whole torrents table
        # for every outer row (EXPLAIN: SCAN t2 inside CORRELATED SCALAR SUBQUERY),
        # which is O(rows²) and timed out (>60s) on the global scope. The derived
        # set is the same definition: one grouped scan of the preferred predicate,
        # then a membership test per row. Semantics are unchanged (the group key
        # is COALESCE(code_key, 'h:'||infohash), never NULL).
        sibling_pref = preferred_expr.replace("t.", "t2.")
        gk = group_expr
        if source_view:
            sibling_pref = sibling_pref.replace("si.", "si2.")
            sibling_group = f"COALESCE({source_display_expr.replace('si.', 'si2.')}, 'h:' || t2.infohash)"
            if optimize_source_view:
                where.append(
                    f"{gk} NOT IN (SELECT {sibling_group}"
                    " FROM torrents t2 JOIN src_si si2"
                    " ON si2.infohash = t2.infohash"
                    f" WHERE {sibling_pref} GROUP BY 1)"
                )
            else:
                where.append(
                    f"{gk} NOT IN (SELECT {sibling_group}"
                    " FROM torrents t2 JOIN source_items si2"
                    " ON si2.infohash = t2.infohash AND si2.source_id = ?"
                    f" WHERE {sibling_pref} GROUP BY 1)"
                )
                params.append(int(source_id or code_source_id))
        else:
            where.append(
                f"{gk} NOT IN (SELECT COALESCE(t2.code_key, 'h:' || t2.infohash)"
                f" FROM torrents t2 WHERE {sibling_pref} GROUP BY 1)"
            )
    if watch_user:
        # Server-derived namespace only. Every list/count/candidate path shares
        # this predicate; an unfollowed work can never satisfy its own scope.
        where.append(
            "EXISTS (SELECT 1 FROM work_watchlist ww WHERE ww.user=? AND ww.code_key = t.code_key)"
        )
        params.append(str(watch_user))
    if category:
        # 站点视图里分类要用来源自己的口径（JavDB 有碼/無碼），不是种子原始来源的 nyaa 分类
        col = source_category_expr
        # 父分类（`2_0`）在站点里不会出现在条目的 categoryId 上，按前缀匹配整棵子树
        if category.endswith("_0"):
            where.append(f"{col} LIKE ?")
            params.append(category.split("_")[0] + "_%")
        else:
            where.append(f"{col} = ?")
            params.append(category)
    if scope:
        # 番号站自己的口径（有碼/無碼/歐美/FC2/動漫/榜單）走统一规范表达式，不借全局 source_scope
        where.append(f"{source_scope_expr} = ?")
        params.append(scope)
    if min_seeders > 0:
        where.append("t.seeders >= ?")
        params.append(min_seeders)
    if min_size > 0:
        where.append(f"{eff_size} >= ? AND {eff_size} > 0")
        params.append(min_size)
    if max_size > 0:
        # Unknown size (NULL/0) is NOT within an explicit upper bound.
        where.append(f"{eff_size} IS NOT NULL AND {eff_size} > 0 AND {eff_size} <= ?")
        params.append(max_size)
    if tag:
        # tags 存成 |高清|字幕|，用两侧竖线保证是整词匹配（否则「巨」会命中「巨乳」）
        where.append(("si.tags LIKE ?" if source_view else "t.tags LIKE ?"))
        params.append(f"%|{tag}|%")
    if work_tokens:
        # Work properties are source-scoped and only stable upstream property ids
        # are filterable.  A legacy string has no stable id and must not become a
        # fake global attribute.  No source => fail closed, never match globally.
        work_sid = int(source_id or code_source_id or 0)
        branches: list[str] = []
        branch_params: list[object] = []
        bad = not work_sid
        for token in work_tokens:
            role, sep, pid = token.partition(":")
            role = role.strip()
            pid = pid.strip()
            if not sep or role not in workmeta.PROPERTY_ROLES or not pid:
                bad = True
                break
            branches.append(
                """EXISTS (SELECT 1 FROM source_work_versions swv
                           JOIN source_work_properties swp
                             ON swp.source_id=swv.source_id AND swp.work_key=swv.work_key
                          WHERE swv.source_id=? AND swv.infohash=t.infohash
                            AND swp.role=? AND swp.property_id=? AND swp.legacy=0)"""
            )
            branch_params.extend([work_sid, role, pid])
        if bad:
            where.append("0 = 1")
        else:
            joiner = " OR " if work_prop_mode == "any" else " AND "
            where.append("(" + joiner.join(branches) + ")")
            params.extend(branch_params)
    if maker:
        where.append(("si.maker = ?" if source_view else "t.maker = ?"))
        params.append(maker)
    # 评分区间。cr 已经在 JOIN 里（sort=rating 用的就是它），不额外加表。
    # 「没评分的排在最后」是排序语义，这里说的是一旦要筛，没评分的就进不来。
    if min_rating > 0:
        where.append("COALESCE(cr.score, -1) >= ?")
        params.append(float(min_rating))
    if max_rating > 0:
        # Unrated rows are excluded by an explicit rating upper bound, matching
        # selector.scope_versions (Python excludes None). COALESCE(-1) wrongly kept them.
        where.append("cr.score IS NOT NULL AND cr.score <= ?")
        params.append(float(max_rating))
    if unrated:
        where.append("cr.score IS NULL")
    if code:
        # Callers pass the normalized code (e.g. from /api/feed/scope), while a
        # source may have stored its own separator form (JavBus keeps
        # ``ARSO-26213``).  Expand through the same read-only identity evidence
        # used for search: verified groups and the single stored candidate;
        # ambiguous groups fail closed to the requested key.
        raw_code = str(code).strip().upper()
        code_keys = [str(code)]
        alias_status = "ambiguous"
        try:
            resolved = identity.resolve_alias(str(code))
            alias_status = resolved["status"]
            resolved_keys = [str(k) for k in (resolved.get("keys") or []) if k]
            if resolved_keys:
                code_keys = resolved_keys
        except Exception:  # noqa: BLE001 - never fail a listing on alias lookup
            code_keys = [str(code)]
        if source_view:
            if alias_status == "ambiguous":
                where.append(f"UPPER({source_display_expr}) = ?")
                params.append(raw_code)
            else:
                norm_keys = list(dict.fromkeys(db.source_lookup_key(k) or k.upper() for k in code_keys))
                where.append(f"{source_identity_expr} IN (" + ",".join("?" for _ in norm_keys) + ")")
                params.extend(norm_keys)
        else:
            where.append("t.code_key IN (" + ",".join("?" for _ in code_keys) + ")")
            params.extend(code_keys)
    # 站点视图 / 普通源筛选只显示「这个源自己抓到的种子」：番号出现在站点列表里、
    # 但当初是别的源入库的（nyaa 先发过），要等本源的详情页抓回来再出现——否则
    # JavDB 分类里会冒出 nyaa 的标题和做种数，看起来像抓串了源。实际过滤在 JOIN 里。
    if min_year:
        # 只要这年（含）以后发售的片：JavDB/JavBus 发售日按 Asia/Shanghai 日历日解析，
        # 窗口边界也必须用同一时区，不能跟着宿主机时区漂移。
        where.append(f"{release_expr} >= ?")
        params.append(time_evidence.year_start_ts(min_year))

    anchor = int(window_anchor or 0)
    if days > 0 and anchor <= 0:
        anchor = cursor_anchor(cursor) or int(time.time())
    if days <= 0:
        anchor = 0
    if days > 0 and not discover:
        # 最近 N 天 must use the selected time dimension, never a hidden mix.
        # The frozen anchor is both the lower-bound origin and the inclusive upper bound.
        pub = _publish_expr()
        first = _first_expr()
        if sort == "first_seen":
            time_expr = first
        elif sort == "published":
            time_expr = pub
        elif sort == "added":
            if code_source_id or added_javdb_compat:
                # Single JavDB explicit added keeps its original window expression.
                time_expr = f"COALESCE({pub}, {first})"
            else:
                time_expr = first
        else:
            time_expr = f"COALESCE({pub}, {first})"
        where.append(f"({time_expr}) >= ?")
        where.append(f"({time_expr}) <= ?")
        params.extend([anchor - days * 86400, anchor])
    if discover:
        dart = anchor or int(time.time())
        dstart = dart - max(1, days or 7) * 86400
        pred, p = discovery.predicate_sql(discover, dstart, dart, source_view=source_view)
        if pred:
            where.append(pred)
            params += p
    if lang == "zh":
        where.append(_eff_zh)
    if hide_viewed:
        where.append("t.viewed_at IS NULL")
    if not include_downloaded:
        # 台账里的番号默认整条不显示（blocked=1 才算；用户解除后 blocked=0 就放出来）。
        # 没有番号的种子继续用 download_log 的 infohash 判定，避免误伤。
        dc_key_expr = source_identity_expr if source_view else "t.code_key"
        where.append(
            f"""NOT EXISTS (SELECT 1 FROM downloaded_codes dc
                            WHERE dc.blocked = 1 AND dc.code_key = {dc_key_expr}
                              AND dc.last_at < ?)
                AND ({dc_key_expr} IS NOT NULL
                     OR NOT EXISTS (SELECT 1 FROM download_log d
                                     WHERE d.infohash = t.infohash AND d.status IN """
            + _STATUS_SQL
            + """))"""
        )
        # hide_before = 打开这一页的时间：只隐藏「上次刷新之前」就下载过的番号。
        # 滚动过程中刚点的下载继续显示（带绿色「已添加」），下次刷新页面才消失——
        # 既符合直觉，也不会因为列表突然变短让后面的页错位。
        params.append(hide_before or 2**31 - 1)
    elif hide_downloaded:
        # 兼容老链接 ?hide=1：只按「自己这个种子下过」挡，不看番号
        where.append(
            f"""NOT EXISTS (SELECT 1 FROM download_log d
                            WHERE d.infohash = t.infohash AND d.status IN {_STATUS_SQL})"""
        )
    if hide_exact_downloaded or hide_code_history or history:
        with db.session() as _hconn:
            _hs = history_facts.scope(_hconn)
        _seen = _hs["seen_hashes"]
        _done = _hs["done_hashes"]
        _hkeys = _hs["history_keys"]
        _hhashes = _hs["history_hashes"]
        _unknown = _hs["unknown_keys"]
        if hide_exact_downloaded:
            # Hide versions whose exact hash has a confirmed (done) send.
            where.append("t.infohash NOT IN (SELECT value FROM json_each(?))")
            params.append(_done)
        if hide_code_history or history == "no_history":
            # Hide rows whose verified work group has any history (any hash).
            where.append(
                "(t.code_key IS NULL OR t.code_key NOT IN (SELECT value FROM json_each(?)))"
                " AND t.infohash NOT IN (SELECT value FROM json_each(?))"
            )
            params.extend([_hkeys, _hhashes])
        elif history == "same_code_new" or history == "other":
            # Work has history, but this exact hash has never been seen.
            where.append(
                "((t.code_key IS NOT NULL AND t.code_key IN (SELECT value FROM json_each(?)))"
                " OR t.infohash IN (SELECT value FROM json_each(?)))"
                " AND t.infohash NOT IN (SELECT value FROM json_each(?))"
            )
            params.extend([_hkeys, _hhashes, _seen])
        elif history == "current":
            where.append("t.infohash IN (SELECT value FROM json_each(?))")
            params.append(_seen)
        elif history == "unknown":
            where.append("t.code_key IS NOT NULL AND t.code_key IN (SELECT value FROM json_each(?))")
            params.append(_unknown)
        elif history == "not_current":
            # Legacy dls=exact: this exact hash has no confirmed (done) send.
            where.append("t.infohash NOT IN (SELECT value FROM json_each(?))")
            params.append(_done)
        elif history == "in_qb":
            clean_qb = sorted({str(h).lower() for h in (qb_hashes or [])
                               if isinstance(h, str) and re.fullmatch(r"[0-9a-f]{40}", h.lower())})
            if clean_qb:
                where.append("t.infohash IN (SELECT value FROM json_each(?))")
                params.append(json.dumps(clean_qb))
            else:
                where.append("0 = 1")
    if cover == "yes":
        where.append("t.cover_status = 'ok'")
    elif cover == "no":
        where.append("t.cover_status <> 'ok'")
    clause = (" WHERE " + " AND ".join(where)) if where else ""

    # Count queries need only the joins referenced by WHERE/grouping.  Source
    # pagination totals for rank/release filters keep their indexed sc/wrel join,
    # but plain counts and counts without those filters skip site_codes and
    # ratings entirely instead of materializing unused joins.
    sc_for_count = bool(source_view and code_source_id and (min_year or category or scope))
    release_for_count = bool(source_view and not code_source_id and min_year)
    global_release_for_count = bool(not source_view and min_year)
    cr_for_count = bool(min_rating > 0 or max_rating > 0 or unrated)
    count_join = base_join
    count_params: list[Any] = list(base_params)
    if sc_for_count:
        count_join += sc_join
        count_params += sc_params
    elif release_for_count:
        count_join += source_release_join
        count_params += source_release_params
    elif global_release_for_count:
        count_join += global_release_join
    if cr_for_count:
        count_join += cr_join

    if candidate_mode:
        # 智能发送的候选读取：只按「候选体积上界」降序取有界前缀，不读全库。
        # 源视图用本源 size_bytes（与 feed 的源视图口径一致）；全局视图取该
        # hash 所有已启用来源关系的最大 size_bytes（候选矩阵的体积上界），
        # 让截断只可能落在体积更小的一侧，绝不漏掉可能挑战当前选择的候选。
        if source_view:
            cand_order = "COALESCE(si.size_bytes, 0)"
        else:
            cand_order = (
                """COALESCE((SELECT MAX(sz) FROM (
                        SELECT si2.size_bytes AS sz
                          FROM source_items si2 JOIN sources s2 ON s2.id = si2.source_id
                         WHERE si2.infohash = t.infohash AND s2.enabled = 1
                        UNION ALL
                        SELECT t.size_bytes AS sz
                          FROM torrents t3
                         WHERE t3.infohash = t.infohash AND t3.source_id = t.source_id
                           AND EXISTS (SELECT 1 FROM sources s3
                                        WHERE s3.id = t3.source_id AND s3.enabled = 1)
                           AND NOT EXISTS (SELECT 1 FROM source_items sx
                                            WHERE sx.infohash = t3.infohash
                                              AND sx.source_id = t3.source_id)
                    ) _sizes), 0)"""
            )
        with db.session() as conn:
            total = int(conn.execute(
                f"{cte_prefix}SELECT COUNT(*) AS c FROM torrents t{count_join}{clause}",
                count_params + params,
            ).fetchone()["c"])
            rows = conn.execute(
                f"""{cte_prefix}SELECT t.infohash, t.code_key, t.code, t.title, t.work_title, t.version_tags,
                           t.version_title_raw, t.quality_evidence, t.quality_conflict, t.time_conflict,
                           t.size_bytes, t.seeders, t.source_id, t.magnet,
                           t.torrent_url, t.view_url, t.time_kind, t.time_precision,
                           t.torrent_posted_at, t.source_published_at, t.first_seen, t.published_at,
                           t.peers_at, {cand_order} AS _cand_order_size
                      FROM torrents t{join}{clause}
                     ORDER BY _cand_order_size DESC, t.infohash ASC, t.rowid ASC
                     LIMIT ?""",
                [*join_params, *params, max(1, int(limit))],
            ).fetchall()
        return [dict(r) for r in rows], total

    if count_only:
        # Facet counts do not need ordering, window numbering or wide rows. The
        # grouped count is the same "distinct work group" definition the folded
        # list uses (code_key, or h:<infohash> for codeless rows).
        with db.session() as conn:
            if all_versions:
                total = conn.execute(
                    f"{cte_prefix}SELECT COUNT(*) AS c FROM torrents t{count_join}{clause}",
                    count_params + params,
                ).fetchone()["c"]
            else:
                total = conn.execute(
                    f"{cte_prefix}SELECT COUNT(DISTINCT {group_expr}) AS c FROM torrents t{count_join}{clause}",
                    count_params + params,
                ).fetchone()["c"]
        return [], int(total)

    # 排序键 + 游标：无限滚动不能用 OFFSET——抓取一插新种子，整页就往下错位，
    # 下一页会把上一页末尾的条目再发一遍（用户看到的就是「滚动时又出现一遍」）。
    # 这里把排序用的列显式选出来（_k1/_k2/_rid），翻页时按「上一页最后一条」做
    # 字典序比较，插入/删除都不会让后面的页错位。
    group_time_cols = ""
    if sort == "added":
        if code_source_id:
            # JavDB single-source keeps its existing site-rank compatibility for
            # phase 2; this branch is intentionally unchanged.
            keys = [
                ("COALESCE(sc.site_rank_at, si.first_at, 0)", "desc"),
                ("COALESCE(sc.site_rank, 1000000)", "asc"),
                ("t.rowid", "asc"),
            ]
        elif source_id:
            if added_javdb_compat:
                # Keep direct JavDB single-source added compatibility untouched.
                keys = [
                    ("t.sort_added", "desc"),
                    ("COALESCE(t.site_rank, 1000000)", "asc"),
                    ("t.rowid", "asc"),
                ]
            else:
                # Non-JavDB source view: source first_at, stable infohash tie.
                keys = [
                    ("COALESCE(si.first_at, 0)", "desc"),
                    ("t.infohash", "asc"),
                    ("t.rowid", "asc"),
                ]
        else:
            # Mixed/global added is strictly global first_seen; JavDB site rank
            # and sample timestamps never participate. Stable infohash breaks ties.
            keys = [
                ("t.first_seen", "desc"),
                ("t.infohash", "asc"),
                ("t.rowid", "asc"),
            ]
    elif sort == "seeders":
        keys = [("t.seeders", "desc"), ("t.published_at", "desc"), ("t.rowid", "desc")]
    elif sort == "leechers":
        keys = [("t.leechers", "desc"), ("t.published_at", "desc"), ("t.rowid", "desc")]
    elif sort == "size":
        keys = [(eff_size, "desc"), ("t.rowid", "desc")]
    elif sort == "rating":
        # COALESCE(-1)：没有评分的排最后，别让 NULL 钻到前面；同分看人数，
        # 4.5/3000 人 比 4.5/3 人 更可信
        keys = [
            ("COALESCE(cr.score, -1)", "desc"),
            ("COALESCE(cr.votes, 0)", "desc"),
            ("t.rowid", "desc"),
        ]
    elif sort == "source_order":
        # Site rank is only comparable inside the owning JavDB source view. A mixed
        # or non-JavDB view has no comparable rank: put everything at the neutral end.
        # Latest completed sample rows come first by rank; historical rows retained
        # from older samples are secondary (never ahead of current sample rows).
        if code_source_id:
            current = (
                "CASE WHEN COALESCE(sc.site_rank_current, 0) = 1"
                " AND sc.site_rank IS NOT NULL AND sc.site_rank_at IS NOT NULL"
                " AND sc.site_rank_at > 0 THEN 0 ELSE 1 END"
            )
            rank = "COALESCE(sc.site_rank, 1000000)"
            keys = [(current, "asc"), (rank, "asc"), ("t.rowid", "asc")]
        else:
            rank_at = "COALESCE(si.first_at, t.first_seen, 0)"
            keys = [("1000000", "asc"), (rank_at, "desc"), ("t.rowid", "desc")]
    elif sort == "discovered":
        dart = anchor or int(time.time())
        dstart = dart - max(1, days or 7) * 86400
        # Literal ints keep the SELECT-list placeholders out of the WHERE bind order.
        relmax = "COALESCE(relwin.rel_max, 0)"
        if source_view:
            event_expr = "si.first_at"
        elif discover == "new_relation":
            event_expr = relmax
        elif discover == "all":
            event_expr = (f"MAX(CASE WHEN t.first_seen >= {int(dstart)} AND t.first_seen <= {int(dart)}"
                          f" THEN t.first_seen ELSE 0 END, {relmax})")
        else:
            event_expr = "t.first_seen"
        kind_expr = "'discovered'"
        kind_prec_expr = "'second'"
        group_prec_expr = "'second'"
        if all_versions:
            keys = [(event_expr, "desc"), ("t.infohash", "asc"), ("t.rowid", "desc")]
        else:
            keys = [
                (f"MAX({event_expr}) OVER (PARTITION BY {group_expr})", "desc"),
                (group_expr, "asc"),
                ("t.rowid", "desc"),
            ]
            group_time_cols = (
                f", MAX({event_expr}) OVER (PARTITION BY {group_expr}) AS _g_time"
                f", FIRST_VALUE(t.infohash) OVER (PARTITION BY {group_expr} ORDER BY {event_expr} DESC, t.infohash ASC) AS _g_hash"
                f", FIRST_VALUE({kind_expr}) OVER (PARTITION BY {group_expr} ORDER BY {event_expr} DESC, t.infohash ASC) AS _g_kind"
                f", FIRST_VALUE({group_prec_expr}) OVER (PARTITION BY {group_expr} ORDER BY {event_expr} DESC, t.infohash ASC) AS _g_prec"
            )
    else:
        # Default "date": trusted torrent publish time with a clearly-labeled first_seen
        # proxy for rows whose source has no publish time. published/first_seen select
        # one dimension explicitly. Folded cards use the group's max time so the card
        # time never jumps when the representative/recommended version changes.
        pub = _publish_expr()
        first = _first_expr()
        prec_expr = "si.time_precision" if (source_id or code_source_id) else "t.time_precision"
        src_expr = "si.time_source" if (source_id or code_source_id) else "t.time_source"
        # Day-precision evidence needs its source timezone for display. Encode the
        # timezone into the group precision instead of adding a second window pass
        # (the feed query is already window-heavy and must stay within its p95 budget).
        day_tz_expr = ("CASE WHEN COALESCE(" + src_expr + ",'') LIKE 'javdb%' "
                       "OR COALESCE(" + src_expr + ",'') LIKE 'javbus%' "
                       "THEN 'day@Asia/Shanghai' ELSE 'day@UTC' END")
        if sort == "published":
            # NULLs (unknown publish time) sort last and participate safely in keyset cursors.
            time_expr = f"COALESCE({pub}, -1)"
            kind_expr = f"CASE WHEN {pub} IS NOT NULL THEN 'source_published' ELSE 'unknown' END"
            kind_prec_expr = f"CASE WHEN {pub} IS NOT NULL THEN COALESCE({prec_expr}, 'unknown') ELSE 'unknown' END"
            group_prec_expr = (f"CASE WHEN {pub} IS NULL THEN 'unknown' "
                               f"WHEN {prec_expr} = 'day' THEN {day_tz_expr} "
                               f"ELSE COALESCE({prec_expr}, 'unknown') END")
        elif sort == "first_seen":
            time_expr = first
            kind_expr = "'first_seen'"
            kind_prec_expr = "'second'"
            group_prec_expr = kind_prec_expr
        else:
            time_expr = f"COALESCE({pub}, {first})"
            kind_expr = f"CASE WHEN {pub} IS NOT NULL THEN 'source_published' ELSE 'first_seen' END"
            kind_prec_expr = f"CASE WHEN {pub} IS NOT NULL THEN COALESCE({prec_expr}, 'unknown') ELSE 'second' END"
            group_prec_expr = (f"CASE WHEN {pub} IS NULL THEN 'second' "
                               f"WHEN {prec_expr} = 'day' THEN {day_tz_expr} "
                               f"ELSE COALESCE({prec_expr}, 'unknown') END")
        if all_versions:
            keys = [(time_expr, "desc"), ("t.infohash", "asc"), ("t.rowid", "desc")]
        else:
            keys = [
                (f"MAX({time_expr}) OVER (PARTITION BY {group_expr})", "desc"),
                (group_expr, "asc"),
                ("t.rowid", "desc"),
            ]
            group_time_cols = (
                f", MAX({time_expr}) OVER (PARTITION BY {group_expr}) AS _g_time"
                f", FIRST_VALUE(t.infohash) OVER (PARTITION BY {group_expr} ORDER BY {time_expr} DESC, t.infohash ASC) AS _g_hash"
                f", FIRST_VALUE({kind_expr}) OVER (PARTITION BY {group_expr} ORDER BY {time_expr} DESC, t.infohash ASC) AS _g_kind"
                f", FIRST_VALUE({group_prec_expr}) OVER (PARTITION BY {group_expr} ORDER BY {time_expr} DESC, t.infohash ASC) AS _g_prec"
            )
    dirs = [d for _e, d in keys]
    while len(keys) < 3:
        keys.append(("t.rowid", dirs[-1]))
        dirs.append(dirs[-1])
    order = ", ".join(
        f"x._{name} {d.upper()}" for name, d in zip(("k1", "k2", "rid"), dirs)
    )
    key_cols = (
        f", {keys[0][0]} AS _k1, {keys[1][0]} AS _k2, t.rowid AS _rid"
    )

    # Cursor is bound to the exact sort/filter/mode signature. A stale cursor from a
    # previous query must never be mixed into a new ordering; the API turns this into
    # an explicit cursor_invalid error and the UI reloads the first page.
    rank_sample_sig = 0
    rank_sample_needed = bool(
        (sort == "source_order" and code_source_id)
        or (sort == "added" and (code_source_id or added_javdb_compat))
    )
    rank_source_id = int(code_source_id or (source_id if added_javdb_compat else 0))
    if rank_sample_needed and rank_source_id:
        with db.session() as conn:
            row = conn.execute(
                "SELECT COALESCE(rank_sample_version, 0) AS version FROM sources WHERE id=?",
                (rank_source_id,),
            ).fetchone()
            rank_sample_sig = int(row["version"] or 0) if row else 0
    sig_payload: dict[str, Any] = {
        "time_v": 4,
        "sort": sort, "all_versions": bool(all_versions),
        "source_id": source_id, "code_source_id": code_source_id,
        "query": query, "category": category, "scope": scope,
        "min_seeders": min_seeders, "cover": cover, "min_size": min_size,
        "max_size": max_size, "code": code, "filter_id": filter_id, "preferred": preferred,
        "days": days, "tag": tag, "maker": maker, "min_rating": min_rating,
        "max_rating": max_rating, "unrated": bool(unrated), "lang": lang,
        "hide_downloaded": bool(hide_downloaded), "hide_viewed": bool(hide_viewed),
        "hide_exact_downloaded": bool(hide_exact_downloaded),
        "hide_code_history": bool(hide_code_history),
        "include_downloaded": bool(include_downloaded), "min_year": min_year,
        "hide_before": hide_before,
        "history": history, "discover": discover,
        "work_prop": work_tokens, "work_prop_mode": work_prop_mode,
        "infohash": str(infohash or "").strip().lower(),
        "watch": hashlib.sha1(watch_user.encode("utf-8")).hexdigest()[:8] if watch_user else "",
        "watch_rev": str(watch_rev or "") if watch_user else "",
        "qb_sig": hashlib.sha1(("\n".join(sorted({str(h).lower() for h in (qb_hashes or []) if h})))
                                .encode("ascii")).hexdigest()[:16] if history == "in_qb" else "",
    }
    if rank_sample_needed:
        # Finite sample-version check: every completed sample bumps the source's
        # persistent version in the same transaction as its rank rows.
        sig_payload["rank_sample"] = rank_sample_sig
    cursor_sig = hashlib.sha1(
        json.dumps(sig_payload, ensure_ascii=False, sort_keys=True).encode("utf-8")
    ).hexdigest()[:16]
    cursor_where = ""
    cursor_params: list[Any] = []
    if cursor:
        try:
            raw_vals = json.loads(cursor)
            if not isinstance(raw_vals, list) or len(raw_vals) != 6:
                raise CursorInvalid("游标格式已过期，请从第一页重新加载")
            if raw_vals[0] != "v4" or raw_vals[1] != cursor_sig:
                raise CursorInvalid("排序或筛选条件已变化，请从第一页重新加载")
            vals = raw_vals[2:5]
            anchor_val = raw_vals[5]
            if not isinstance(anchor_val, int) or isinstance(anchor_val, bool) or anchor_val < 0:
                raise ValueError
            if days > 0:
                if anchor_val != anchor:
                    raise CursorInvalid("时间窗口已变化，请从第一页重新加载")
            elif anchor_val != 0:
                raise CursorInvalid("游标无效，请从第一页重新加载")
            if sort in ("date", "published", "first_seen", "discovered") or added_uses_stable_id:
                if (not isinstance(vals[0], int) or isinstance(vals[0], bool)
                        or not isinstance(vals[1], str)
                        or not isinstance(vals[2], int) or isinstance(vals[2], bool)):
                    raise ValueError
            elif sort == "rating":
                if (isinstance(vals[0], bool) or not isinstance(vals[0], (int, float))
                        or not math.isfinite(float(vals[0]))
                        or not isinstance(vals[1], int) or isinstance(vals[1], bool)
                        or not isinstance(vals[2], int) or isinstance(vals[2], bool)):
                    raise ValueError
            else:
                if any(not isinstance(v, int) or isinstance(v, bool) for v in vals):
                    raise ValueError
        except CursorInvalid:
            raise
        except (ValueError, TypeError, json.JSONDecodeError):
            raise CursorInvalid("游标无效，请从第一页重新加载")
        if vals:
            names = ("_k1", "_k2", "_rid")
            parts = []
            for i in range(3):
                eq = [f"x.{names[j]} = ?" for j in range(i)]
                op = "<" if dirs[i] == "desc" else ">"
                parts.append("(" + " AND ".join(eq + [f"x.{names[i]} {op} ?"]) + ")")
            cursor_where = " AND (" + " OR ".join(parts) + ")"
            cursor_params = []
            for i in range(3):
                cursor_params.extend(vals[:i] + [vals[i]])

    offset = max(0, (page - 1) * limit)
    site_cols = ""
    if source_id or code_source_id:
        site_cols += f""",
                       CASE WHEN COALESCE(si.time_kind,'') = 'source_published' AND COALESCE(si.time_conflict,0)=0 AND COALESCE(si.posted_at,0)>0 THEN si.posted_at ELSE NULL END AS site_posted_at,
                       si.first_at AS site_first_at,
                       si.time_kind AS site_time_kind,
                       si.time_precision AS site_time_precision,
                       si.time_source AS site_time_source,
                       COALESCE(si.time_conflict,0) AS site_time_conflict,
                       si.source_code_key AS site_source_code_key,
                       {source_identity_expr} AS _src_identity,
                       {source_display_expr} AS _src_display,
                       si.title AS si_title,
                       si.url AS si_url,
                       si.tags AS si_tags,
                       si.maker AS si_maker,
                       si.category_id AS si_category_id,
                       si.category_name AS si_category_name,
                       si.source_scope AS si_source_scope,
                       si.category_evidence AS si_category_evidence"""
    if source_view and not code_source_id:
        site_cols += f""",
                       {release_expr} AS site_release_at"""
    if code_source_id:
        site_cols += f""",
                       sc.category_id AS site_category_id,
                       sc.category_name AS site_category_name,
                       sc.site_rank AS _sc_rank,
                       sc.site_rank_at AS _sc_rank_at,
                       sc.site_rank_current AS _sc_rank_current,
                       {release_expr} AS site_release_at"""

    # 同一个番号常有 4K / 中字 / 720p 好几个种子（不同来源各发一遍）。默认按番号
    # 折叠成一张卡：留做种最多的那条，其余在详情弹窗的「版本」里。不折叠的话，
    # 同一部片会在相邻几页反复出现，翻页时看着像「上一页又回来了」。
    # 折叠必须在过滤之后的集合里做，否则「≥5GB」这类筛选会把整部片一起筛掉
    # （做种最多的那条是大体积、但被别的过滤条件挡掉时尤其明显）。
    # 折叠成一张卡：同番号只留做种最多的一条。
    #
    # 快路径：查询没有任何「行级条件」时，直接用物化好的 is_primary（写入期由
    # db.rebuild_primary / _refresh_primary 维护）。首页默认视图就是这条路，
    # 1.4 万行从 1.0 秒降到 0.2 秒。
    #
    # 慢路径：一旦带了体积/做种/标签/关键词/封面/已读这类行级条件，折叠就必须
    # 发生在**过滤之后**——否则「≥10GB」会把代表行（做种多的那条，往往是小体积）
    # 之外的兄弟整条筛掉，用户看到空列表。这时回退窗口函数，行为与优化前一致。
    row_level = bool(
        query or category or scope or min_seeders or min_size or max_size or code
        or tag or maker or min_rating or max_rating or unrated
        or lang or days or min_year or filter_id or preferred
        or source_id or code_source_id
        or (cover and cover != "any") or hide_viewed or hide_downloaded
        or history or discover or work_tokens
        or sort in ("date", "published", "first_seen", "discovered")
    )
    fast = not all_versions and not row_level
    rn_col = ""
    if not fast:
        rn_col = f""",
                   ROW_NUMBER() OVER (
                       PARTITION BY {group_expr}
                       ORDER BY t.seeders DESC, t.size_bytes DESC, t.rowid ASC) AS _rn"""
    rating_cols = """,
                      cr.score AS rating, cr.votes AS rating_votes, cr.at AS rating_at, cr.status AS rating_status,
                      cr.attempt_status AS rating_attempt_status, cr.attempted_at AS rating_attempted_at,
                      cr.error AS rating_error, cr.retry_after AS rating_retry_after"""
    # 站点视图的慢路径要把 4 千多行按番号折叠，窗口函数会先物化整行；torrents 一行
    # 带 payload/desc 等大字段，排序时白搬几百 MB。这里只让窗口带 rowid、排序键和
    # 站点/评分列，折完再 JOIN 回 torrents 取展示字段——同一份数据从 50ms 降到 26ms。
    # The slow paths only need ids, keys, site/rating columns and window values in
    # the windowed subquery. Joining the wide torrents row back after folding keeps
    # payload/description columns out of the temp b-tree for every view (global,
    # source, all_versions), not just the JavDB site view.
    narrow = not fast
    if narrow:
        src_cols = "t.rowid AS _rid, t.infohash, t.code_key, t.source_id"
        if source_view:
            src_cols += site_cols
        src_cols += rating_cols + rn_col + group_time_cols
        src_cols += f", {keys[0][0]} AS _k1, {keys[1][0]} AS _k2, {release_expr} AS work_release_at"
        src = f"SELECT {src_cols} FROM torrents t{join}{clause}"
    else:
        src = f"SELECT t.*{site_cols}{rating_cols}{rn_col}{group_time_cols}{key_cols}, {release_expr} AS work_release_at FROM torrents t{join}{clause}"
    pick = "" if all_versions else (" AND x.is_primary = 1" if fast else " AND x._rn = 1")
    # v2026-12-23t: the folded list ordered by time can be served by two steps
    # (group keys + total first, then only the page's representatives). It needs
    # the group/time expressions built above, so it is limited to the plain list
    # views with a time sort; site views, all_versions and search stay as-is.
    grouped = (
        narrow and not all_versions and not source_view and not code_source_id
        and sort in ("date", "published", "first_seen")
    )

    row_tail_sql = _ROW_TAIL_SQL
    if source_view:
        sid_int = int(source_id or code_source_id)
        row_tail_sql = _ROW_TAIL_SQL.replace("x.code_key", "x._src_identity")
        if optimize_source_view:
            variants_sql = f"""(SELECT COUNT(*) FROM torrents v JOIN src_si siv
                         ON siv.infohash = v.infohash
                        WHERE COALESCE(siv._src_display, 'h:' || v.infohash)
                              = COALESCE(x._src_display, 'h:' || x.infohash)) AS variants"""
        else:
            variants_sql = f"""(SELECT COUNT(*) FROM torrents v JOIN source_items siv
                         ON siv.infohash = v.infohash AND siv.source_id = {sid_int}
                        WHERE COALESCE({db.source_display_sql('siv', 'v')}, 'h:' || v.infohash)
                              = COALESCE(x._src_display, 'h:' || x.infohash)) AS variants"""
        row_tail_sql = row_tail_sql.replace(
            """(SELECT COUNT(*) FROM torrents v
                         WHERE v.code_key IS NOT NULL AND v.code_key = x._src_identity) AS variants""",
            variants_sql,
        )
        row_tail_sql = row_tail_sql.replace(
            "(SELECT s.kind FROM sources s WHERE s.id = x.source_id) AS source_kind",
            f"(SELECT s.kind FROM sources s WHERE s.id = {sid_int}) AS source_kind",
        )

    started = time.perf_counter()
    with db.session() as conn:
        count_started = time.perf_counter()
        if all_versions:
            total = conn.execute(
                f"{cte_prefix}SELECT COUNT(*) AS c FROM torrents t{count_join}{clause}",
                count_params + params,
            ).fetchone()["c"]
        elif fast:
            # 默认首页没有行级条件（下载过滤是按番号整条挡的），而 is_primary
            # 保证每个番号恰好一行：直接数主行即可；GROUP BY 版要扫全表建临时
            # 分组，23k 行约 30–90ms，抓取写入期间会被放大到 500ms。
            fast_where = clause + (" AND " if clause else " WHERE ") + "t.is_primary = 1"
            total = conn.execute(
                f"{cte_prefix}SELECT COUNT(*) AS c FROM torrents t{count_join}{fast_where}",
                count_params + params,
            ).fetchone()["c"]
        elif grouped:
            grouped_rows, total, _g_count_ms, _g_rows_ms = _grouped_page(
                conn,
                join=join, join_params=join_params, params=params, clause=clause,
                group_expr=group_expr, time_expr=time_expr, kind_expr=kind_expr,
                group_prec_expr=group_prec_expr, rating_cols=rating_cols,
                cursor_vals=(vals if cursor else None), limit=limit, offset=offset,
            )
        else:
            # 折叠模式下总数 = 过滤后的番号数（没有番号的按 infohash 各算一条），
            # 比再跑一遍窗口函数快十几倍
            total = conn.execute(
                f"""{cte_prefix}SELECT COUNT(*) AS c FROM (
                        SELECT 1 FROM torrents t{count_join}{clause}
                         GROUP BY {group_expr})""",
                count_params + params,
            ).fetchone()["c"]
        count_ms = (time.perf_counter() - count_started) * 1000
        rows_started = time.perf_counter()
        if grouped:
            rows = grouped_rows
            count_ms, rows_ms = _g_count_ms, _g_rows_ms
        elif narrow:
            parts = [
                "t2.*", "x._k1 AS _k1", "x._k2 AS _k2", "x._rid AS _rid",
                "x.work_release_at AS work_release_at",
                "x.rating AS rating", "x.rating_votes AS rating_votes",
                "x.rating_at AS rating_at", "x.rating_status AS rating_status",
                "x.rating_attempt_status AS rating_attempt_status",
                "x.rating_attempted_at AS rating_attempted_at",
                "x.rating_error AS rating_error",
                "x.rating_retry_after AS rating_retry_after",
            ]
            if source_view:
                parts += [
                    "x.site_posted_at AS site_posted_at",
                    "x.site_first_at AS site_first_at",
                    "x.site_time_kind AS site_time_kind",
                    "x.site_time_precision AS site_time_precision",
                    "x.site_time_source AS site_time_source",
                    "x.site_time_conflict AS site_time_conflict",
                    "x.site_source_code_key AS site_source_code_key",
                    "x._src_identity AS _src_identity",
                    "x._src_display AS _src_display",
                    "x.si_title AS si_title",
                    "x.si_url AS si_url",
                    "x.si_tags AS si_tags",
                    "x.si_maker AS si_maker",
                    "x.si_category_id AS si_category_id",
                    "x.si_category_name AS si_category_name",
                    "x.si_source_scope AS si_source_scope",
                    "x.si_category_evidence AS si_category_evidence",
                ]
                if not code_source_id:
                    parts.append("x.site_release_at AS site_release_at")
            if code_source_id:
                parts += [
                    "x.site_category_id AS site_category_id",
                    "x.site_category_name AS site_category_name",
                    "x._sc_rank AS _sc_rank", "x._sc_rank_at AS _sc_rank_at",
                    "x._sc_rank_current AS _sc_rank_current",
                    "x.site_release_at AS site_release_at",
                ]
            if group_time_cols:
                parts += ["x._g_time AS _g_time", "x._g_hash AS _g_hash",
                          "x._g_kind AS _g_kind", "x._g_prec AS _g_prec"]
            select_cols = ", ".join(parts)
            from_sql = f"({src}) x JOIN torrents t2 ON t2.rowid = x._rid"
        else:
            select_cols = "x.*"
            from_sql = f"({src}) x"
        if not grouped:
            rows = conn.execute(
                f"""{cte_prefix}SELECT {select_cols}, {row_tail_sql}
                    FROM {from_sql} WHERE 1=1{pick}{cursor_where} ORDER BY {order} LIMIT ?{"" if cursor_where else " OFFSET ?"}""",
                [*join_params, *params, *cursor_params, limit, *([] if cursor_where else [offset])],
            ).fetchall()
            rows_ms = (time.perf_counter() - rows_started) * 1000
    rows = [dict(r) for r in rows]
    if rows:
        rows[-1]["_cursor"] = json.dumps(["v4", cursor_sig, rows[-1].get("_k1"), rows[-1].get("_k2"), rows[-1].get("_rid"), anchor])
    site_started = time.perf_counter()
    if source_view:
        # 源视图的所有展示/筛选字段都只认本源关系；不得用全局 torrents 的
        # title/tags/maker/category/scope 或别的源的身份兜底。
        sid = int(source_id or code_source_id)
        source_kind = None
        if rows:
            with db.session() as conn:
                kind_row = conn.execute(
                    "SELECT kind FROM sources WHERE id = ?", (sid,)
                ).fetchone()
                source_kind = kind_row["kind"] if kind_row else None
        converted: list[dict[str, Any]] = []
        for r in rows:
            d = dict(r)
            si_title = d.get("si_title") or ""
            si_url = d.get("si_url") or ""
            d["title"] = si_title
            d["title_original"] = si_title
            usable_url = si_url if d.get("_src_identity") else ""
            d["view_url"] = usable_url
            d["site_title"] = d.get("si_title")
            d["site_url"] = usable_url
            d["site_kind"] = source_kind
            d["source_kind"] = source_kind
            d["source_id"] = sid
            d["source_code_key"] = d.get("site_source_code_key") or ""
            d["site_source_code_key"] = d.get("site_source_code_key") or ""
            d["tags"] = d.get("si_tags") or ""
            d["maker"] = d.get("si_maker") or None
            cat_evidence = d.get("si_category_evidence")
            if str(cat_evidence or "").strip() == "site_codes" and not d.get("_src_identity"):
                cat_evidence = None
            cat_id, cat_name, scope = db.canonical_source_category(
                javdb=bool(code_source_id),
                site_category_id=d.get("site_category_id") if code_source_id else None,
                site_category_name=d.get("site_category_name") if code_source_id else None,
                si_category_id=d.get("si_category_id"),
                si_category_name=d.get("si_category_name"),
                si_source_scope=d.get("si_source_scope"),
                category_evidence=cat_evidence,
            )
            d["category_id"] = cat_id
            d["category_name"] = cat_name
            d["source_scope"] = scope
            d["code"] = d.get("_src_display") or None
            d["code_key"] = d.get("_src_display") or None
            d["_source_identity"] = d.get("_src_identity") or ""
            d["_source_display"] = d.get("_src_display") or ""
            if code_source_id:
                d["site_rank"] = d.get("_sc_rank")
                d["site_rank_at"] = d.get("_sc_rank_at")
                d["site_rank_current"] = d.get("_sc_rank_current")
            else:
                d["site_rank"] = None
                d["site_rank_at"] = None
                d["site_rank_current"] = None
            converted.append(d)
        rows = converted
    site_ms = (time.perf_counter() - site_started) * 1000
    if _TRACE:
        logger.warning(
            "site-view trace total=%.1fms count=%.1fms rows=%.1fms site_meta=%.1fms rows=%d source=%s",
            (time.perf_counter() - started) * 1000,
            count_ms,
            rows_ms,
            site_ms,
            len(rows),
            code_source_id,
        )
    # 计时交给 repo 的包装层：慢查询计数器是模块级变量，metrics 与测试直接读它，
    # 在这里自增会变成另一个变量。
    global LAST_MS, LAST_BREAKDOWN
    elapsed_ms = (time.perf_counter() - started) * 1000
    LAST_MS = elapsed_ms
    _LAST_CALL_MS.value = elapsed_ms
    LAST_BREAKDOWN = {
        "count_ms": round(count_ms, 3),
        "rows_ms": round(rows_ms, 3),
        "site_ms": round(site_ms, 3),
        "sql_ms": round(LAST_MS, 3),
    }
    rows = [dict(r) for r in rows]
    rows = attach_work_metadata(rows, source_id=(source_id or code_source_id or None))
    if not candidate_mode:
        rows = attach_download_semantics(rows)
        rows = attach_source_relations(rows, source_id=(source_id or code_source_id or None))
    return rows, int(total)


def attach_work_metadata(rows: list[dict[str, Any]], source_id: int | None = None) -> list[dict[str, Any]]:
    """Attach normalized source work metadata to list rows in bounded queries.

    Source views use the source's own code key; global views use the row's
    primary-source relation only.  There is no cross-source work merge and no
    per-row query: at most four grouped reads.
    """
    if not rows:
        return rows
    wanted: dict[tuple[int, str], list[dict[str, Any]]] = {}
    for row in rows:
        if source_id:
            sid = int(source_id)
            key = workmeta.work_key_for(
                row.get("_src_display") or row.get("_source_display")
            )
        else:
            sid = int(row.get("source_id") or 0)
            key = workmeta.work_key_for(row.get("source_code_key") or row.get("code_key"))
        if not sid or not key:
            continue
        wanted.setdefault((sid, key), []).append(row)
    if not wanted:
        return rows
    sids = sorted({sid for sid, _ in wanted})
    keys = sorted({key for _, key in wanted})
    sm = ",".join("?" for _ in sids)
    km = ",".join("?" for _ in keys)
    works: dict[tuple[int, str], dict[str, Any]] = {}
    props: dict[tuple[int, str], list[dict[str, Any]]] = {}
    tags: dict[tuple[int, str], list[str]] = {}
    similar: dict[tuple[int, str], list[str]] = {}
    counts: dict[tuple[int, str], int] = {}
    with db.session() as conn:
        for r in conn.execute(
            f"""SELECT source_id, work_key, work_id, title, title_source, release_date,
                       release_precision, duration_min, duration_status, cover_width,
                       cover_height, cover_status, metadata_status, metadata_revision,
                       observed_at FROM source_works
                 WHERE source_id IN ({sm}) AND work_key IN ({km})""",
            [*sids, *keys],
        ):
            works[(int(r["source_id"]), r["work_key"])] = dict(r)
        for r in conn.execute(
            f"""SELECT source_id, work_key, role, property_id, name, legacy
                  FROM source_work_properties
                 WHERE source_id IN ({sm}) AND work_key IN ({km})
                 ORDER BY role, name""",
            [*sids, *keys],
        ):
            props.setdefault((int(r["source_id"]), r["work_key"]), []).append(dict(r))
        for r in conn.execute(
            f"""SELECT source_id, work_key, tag FROM source_work_tags
                 WHERE source_id IN ({sm}) AND work_key IN ({km}) ORDER BY tag""",
            [*sids, *keys],
        ):
            tags.setdefault((int(r["source_id"]), r["work_key"]), []).append(str(r["tag"]))
        for r in conn.execute(
            f"""SELECT source_id, work_key, related_work_key FROM source_work_relations
                 WHERE source_id IN ({sm}) AND work_key IN ({km})
                 ORDER BY work_key, related_work_key""",
            [*sids, *keys],
        ):
            similar.setdefault((int(r["source_id"]), r["work_key"]), []).append(
                str(r["related_work_key"])
            )
        for r in conn.execute(
            f"""SELECT source_id, work_key, COUNT(*) AS c FROM source_work_versions
                 WHERE source_id IN ({sm}) AND work_key IN ({km})
                 GROUP BY source_id, work_key""",
            [*sids, *keys],
        ):
            counts[(int(r["source_id"]), r["work_key"])] = int(r["c"])
    for pair, group in wanted.items():
        raw = works.get(pair)
        if not raw:
            for row in group:
                row["work"] = None
            continue
        raw["properties"] = props.get(pair, [])
        raw["tags"] = tags.get(pair, [])
        raw["similar"] = similar.get(pair, [])
        dto = workmeta.public_work(raw, version_count=counts.get(pair, 0))
        dto["source_id"] = pair[0]
        for row in group:
            row["work"] = dto
    return rows


def _funnel(relations: int, groups: int, default_groups: int, filtered_groups: int,
            with_downloaded_groups: int, preferred_groups: int,
            selected_groups: int) -> dict[str, Any]:
    """Report only arithmetic identities that actually hold.

    Filtering is not guaranteed monotonic (explicit include_downloaded / history /
    watch / discover can add or reorder groups). A negative subtraction would be
    a contradiction, so emit None instead of hiding it with max(0, ...).
    """
    def diff(a: int, b: int) -> int | None:
        return a - b if a >= b else None

    return {
        "source_relations": relations,
        "raw_groups": groups,
        "folding_reduction": diff(relations, groups),
        "default_groups": default_groups,
        "user_filtered_groups": diff(default_groups, filtered_groups),
        "filtered_groups": filtered_groups,
        "with_downloaded_groups": with_downloaded_groups,
        "downloaded_hidden_groups": diff(with_downloaded_groups, filtered_groups),
        "preferred_groups": preferred_groups,
        "selected_groups": selected_groups,
        "preferred_excluded_groups": diff(selected_groups, preferred_groups),
        "view_excluded_groups": 0,
        "notes": [
            "体积、时间、活跃度是独立证据轴，不能相加",
            "null 表示当前筛选在该快照上不满足单调关系，不能当作 0",
        ],
    }


WORK_METADATA_STATUSES = ("detail", "partial", "list_only", "backfill_partial")


def list_source_works(source_id: int, *, query: str = "", role: str = "",
                      property_id: str = "", metadata_only: bool = False,
                      status: str = "", limit: int = 50, offset: int = 0) -> dict[str, Any]:
    """Read source-scoped works for the workbench, in one explicit snapshot.

    This is deliberately separate from version listing: a work with no known
    version is still a valid metadata-only row and is never turned into a fake
    torrent.  Raw upstream JSON, gid/uc and person profiles are not returned.
    ``status`` filters on the work-level metadata_status; the returned summary
    always covers the source scope up to the other active filters so the
    workbench tabs can show how many works sit in each metadata state.
    """
    limit = max(1, min(100, int(limit or 50)))
    offset = max(0, int(offset or 0))
    q = str(query or "").strip()
    role = str(role or "").strip()
    pid = str(property_id or "").strip()
    status = str(status or "").strip()
    if role and role not in workmeta.PROPERTY_ROLES:
        role = ""
    if status and status not in WORK_METADATA_STATUSES:
        status = ""
    base_where = ["w.source_id = ?"]
    base_params: list[Any] = [int(source_id)]
    if q:
        # Escape LIKE wildcards (and the escape character itself) so q is a
        # literal substring match rather than a user-controlled pattern.
        escaped = q.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
        pattern = f"%{escaped}%"
        base_where.append("(w.title LIKE ? ESCAPE '\\' OR w.work_id LIKE ? ESCAPE '\\')")
        base_params.extend([pattern, pattern])
    if role:
        base_where.append("""EXISTS (SELECT 1 FROM source_work_properties p
                              WHERE p.source_id=w.source_id AND p.work_key=w.work_key
                                AND p.role=?)""")
        base_params.append(role)
    if pid:
        base_where.append("""EXISTS (SELECT 1 FROM source_work_properties p
                              WHERE p.source_id=w.source_id AND p.work_key=w.work_key
                                AND p.property_id=? AND p.legacy=0)""")
        base_params.append(pid)
    if metadata_only:
        base_where.append("""NOT EXISTS (SELECT 1 FROM source_work_versions v
                                WHERE v.source_id=w.source_id AND v.work_key=w.work_key)""")
    where = list(base_where)
    params = list(base_params)
    if status:
        where.append("w.metadata_status = ?")
        params.append(status)
    clause = " WHERE " + " AND ".join(where)
    base_clause = " WHERE " + " AND ".join(base_where)
    with db.read_snapshot() as conn:
        meta = db.snapshot_info(conn)
        by_status = {k: 0 for k in WORK_METADATA_STATUSES}
        with_versions = 0
        for r in conn.execute(
            f"""SELECT w.metadata_status AS s, COUNT(*) AS c,
                       SUM(CASE WHEN EXISTS (
                           SELECT 1 FROM source_work_versions v
                            WHERE v.source_id=w.source_id AND v.work_key=w.work_key
                       ) THEN 1 ELSE 0 END) AS with_versions
                  FROM source_works w{base_clause}
                 GROUP BY w.metadata_status""", base_params,
        ):
            key = str(r["s"] or "unknown")
            by_status[key] = by_status.get(key, 0) + int(r["c"])
            with_versions += int(r["with_versions"] or 0)
        # status filters only the page and filtered_total; summary stays whole-scope.
        total = by_status.get(status, 0) if status else sum(by_status.values())
        rows = [dict(r) for r in conn.execute(
            f"""SELECT w.*, (SELECT COUNT(*) FROM source_work_versions v
                               WHERE v.source_id=w.source_id AND v.work_key=w.work_key) AS version_count
                  FROM source_works w{clause}
                 ORDER BY (w.release_at IS NULL), w.release_at DESC, w.work_key
                 LIMIT ? OFFSET ?""",
            [*params, limit, offset],
        )]
        keys = [r["work_key"] for r in rows]
        if keys:
            marks = ",".join("?" for _ in keys)
            props: dict[str, list[dict[str, Any]]] = {}
            tags: dict[str, list[str]] = {}
            similar: dict[str, list[str]] = {}
            fields: dict[str, dict[str, dict[str, Any]]] = {}
            for r in conn.execute(
                f"""SELECT work_key, role, property_id, name, legacy FROM source_work_properties
                     WHERE source_id=? AND work_key IN ({marks}) ORDER BY role, name""",
                [int(source_id), *keys],
            ):
                props.setdefault(r["work_key"], []).append(dict(r))
            for r in conn.execute(
                f"SELECT work_key, tag FROM source_work_tags WHERE source_id=? AND work_key IN ({marks}) ORDER BY tag",
                [int(source_id), *keys],
            ):
                tags.setdefault(r["work_key"], []).append(str(r["tag"]))
            for r in conn.execute(
                f"""SELECT work_key, related_work_key FROM source_work_relations
                     WHERE source_id=? AND work_key IN ({marks})
                     ORDER BY work_key, related_work_key""",
                [int(source_id), *keys],
            ):
                similar.setdefault(r["work_key"], []).append(str(r["related_work_key"]))
            for r in conn.execute(
                f"""SELECT work_key, field, status, source, reason, observed_at,
                           attempt_status, attempt_at, truncated
                      FROM source_work_fields
                     WHERE source_id=? AND work_key IN ({marks})""",
                [int(source_id), *keys],
            ):
                fields.setdefault(r["work_key"], {})[r["field"]] = {
                    "status": r["status"], "source": r["source"] or "", "reason": r["reason"] or "",
                    "observed_at": int(r["observed_at"] or 0),
                    "attempt_status": r["attempt_status"] or "",
                    "attempt_at": int(r["attempt_at"] or 0),
                    "truncated": bool(r["truncated"]),
                }
            for r in rows:
                r["properties"] = props.get(r["work_key"], [])
                r["tags"] = tags.get(r["work_key"], [])
                r["similar"] = similar.get(r["work_key"], [])
                r["fields"] = fields.get(r["work_key"], {})
        items = []
        for r in rows:
            dto = workmeta.public_work(r, version_count=int(r.get("version_count") or 0))
            dto["source_id"] = int(source_id)
            dto["fields"] = r.get("fields") or {}
            items.append(dto)
    summary = {
        "total": int(sum(by_status.values())),
        "by_status": by_status,
        "with_versions": with_versions,
        "metadata_only": int(sum(by_status.values())) - with_versions,
        "filtered_total": total,
    }
    return {
        "source_id": int(source_id), "items": items, "total": total,
        "limit": limit, "offset": offset, "as_of": meta["as_of"],
        "data_version": meta["data_version"], "status": status,
        "status_options": list(WORK_METADATA_STATUSES), "summary": summary,
    }


def get_source_work(source_id: int, work_key: str) -> dict[str, Any] | None:
    """One work with full field evidence and local version rows (read-only)."""
    key = workmeta.work_key_for(work_key)
    if not key:
        return None
    with db.read_snapshot() as conn:
        meta = db.snapshot_info(conn)
        row = conn.execute(
            "SELECT * FROM source_works WHERE source_id=? AND work_key=?",
            (int(source_id), key),
        ).fetchone()
        if row is None:
            return None
        work = dict(row)
        work["properties"] = [dict(r) for r in conn.execute(
            """SELECT role, property_id, name, legacy FROM source_work_properties
                WHERE source_id=? AND work_key=? ORDER BY role, name""",
            (int(source_id), key),
        )]
        work["tags"] = [str(r["tag"]) for r in conn.execute(
            "SELECT tag FROM source_work_tags WHERE source_id=? AND work_key=? ORDER BY tag",
            (int(source_id), key),
        )]
        work["similar"] = [str(r["related_work_key"]) for r in conn.execute(
            """SELECT related_work_key FROM source_work_relations
                WHERE source_id=? AND work_key=? AND relation='similar'
                ORDER BY related_work_key""",
            (int(source_id), key),
        )]
        fields: dict[str, dict[str, Any]] = {}
        for r in conn.execute(
            """SELECT field, status, source, reason, raw_value, observed_at, revision,
                      attempt_status, attempt_at, truncated
                 FROM source_work_fields WHERE source_id=? AND work_key=?""",
            (int(source_id), key),
        ):
            fields[str(r["field"])] = {
                "status": r["status"], "source": r["source"] or "", "reason": r["reason"] or "",
                "raw_value": r["raw_value"], "observed_at": int(r["observed_at"] or 0),
                "revision": int(r["revision"] or 1),
                "attempt_status": r["attempt_status"] or "", "attempt_at": int(r["attempt_at"] or 0),
                "truncated": bool(r["truncated"]),
            }
        # Mirror the same-source Feed trusted-time rule: conflicting evidence is
        # not exposed as source_published and keeps only its local first_at link.
        versions = [{
            "infohash": r["infohash"], "first_at": r["first_at"], "last_at": r["last_at"],
            "title": r["title"], "version_title_raw": r["version_title_raw"],
            "size_bytes": r["size_bytes"], "size_raw": r["size_raw"],
            "magnet_id": r["magnet_id"], "is_hd": r["is_hd"], "has_subtitle": r["has_subtitle"],
            "version_tags": r["version_tags"],
            "time_kind": "unknown" if int(r["time_conflict"] or 0) else r["time_kind"],
            "posted_at": None if int(r["time_conflict"] or 0) else r["posted_at"],
            "has_local_item": bool(r["has_item"]),
        } for r in conn.execute(
            """SELECT v.infohash, v.first_at, v.last_at, si.title, si.version_title_raw,
                      si.size_bytes, si.size_raw, si.magnet_id, si.is_hd, si.has_subtitle,
                      si.version_tags, si.time_kind, si.posted_at,
                      COALESCE(si.time_conflict, 0) AS time_conflict,
                      (si.infohash IS NOT NULL) AS has_item
                 FROM source_work_versions v
                 LEFT JOIN source_items si
                   ON si.source_id=v.source_id AND si.infohash=v.infohash
                WHERE v.source_id=? AND v.work_key=?
                ORDER BY v.first_at DESC, v.infohash""",
            (int(source_id), key),
        )]
    dto = workmeta.public_work(work, version_count=len(versions))
    dto["source_id"] = int(source_id)
    dto["fields"] = fields
    return {
        "source_id": int(source_id), "work": dto, "fields": fields, "versions": versions,
        "as_of": meta["as_of"], "data_version": meta["data_version"],
    }


def source_coverage(source_id: int, **filters: Any) -> dict[str, Any]:
    """Real source coverage + funnel for one source, on one explicit SQLite snapshot.

    Units are kept separate: source relations, distinct hashes, raw source/global
    work groups, verified logical groups, and the currently filtered view.
    Evidence dimensions are independent (size, time, availability); the size
    bucket is a mutually exclusive primary reason. Every query and every
    ``list_torrents`` count runs inside one ``db.read_snapshot()`` (BEGIN before
    the first read), so concurrent commits cannot mix two snapshots.
    """
    from .selector import MAX_BYTES, MIN_BYTES

    sid = int(source_id)
    clean = {k: v for k, v in filters.items()
             if k not in ("source_id", "count_only", "limit", "page", "preferred")}
    if int(clean.get("days") or 0) > 0 and not int(clean.get("window_anchor") or 0):
        # One anchor for every view in this response. The feed uses the same
        # server-side anchor when the caller does not pin one.
        clean["window_anchor"] = int(time.time())
    with db.read_snapshot() as conn:
        meta = db.snapshot_info(conn)
        row = conn.execute(
            """
            SELECT
              COUNT(*) AS relations,
              COUNT(DISTINCT si.infohash) AS distinct_hashes,
              COUNT(DISTINCT COALESCE(NULLIF(t.code_key,''), 'h:' || si.infohash)) AS groups,
              SUM(CASE WHEN t.infohash IS NULL THEN 1 ELSE 0 END) AS missing_torrents,
              SUM(CASE WHEN t.infohash IS NOT NULL AND (t.code_key IS NULL OR t.code_key='' OR t.code_key LIKE 'h:%') THEN 1 ELSE 0 END) AS identity_issue,
              SUM(CASE WHEN COALESCE(si.size_conflict,0)=1 THEN 1 ELSE 0 END) AS size_conflict,
              SUM(CASE WHEN COALESCE(si.size_conflict,0)=0 AND (si.size_bytes IS NULL OR si.size_bytes<=0) THEN 1 ELSE 0 END) AS size_unknown,
              SUM(CASE WHEN COALESCE(si.size_conflict,0)=0 AND si.size_bytes>0 AND (si.size_bytes<? OR si.size_bytes>=?) THEN 1 ELSE 0 END) AS size_out_of_range,
              SUM(CASE WHEN COALESCE(si.size_conflict,0)=0 AND si.size_bytes>=? AND si.size_bytes<? THEN 1 ELSE 0 END) AS size_in_range,
              SUM(CASE WHEN COALESCE(si.time_conflict,0)=1 THEN 1 ELSE 0 END) AS time_conflict,
              SUM(CASE WHEN COALESCE(si.time_conflict,0)=0 AND COALESCE(si.time_kind,'')='source_published' AND COALESCE(si.posted_at,0)>0 THEN 1 ELSE 0 END) AS time_trusted,
              SUM(CASE WHEN COALESCE(si.time_conflict,0)=0 AND NOT (COALESCE(si.time_kind,'')='source_published' AND COALESCE(si.posted_at,0)>0) THEN 1 ELSE 0 END) AS time_unknown,
              SUM(CASE WHEN t.infohash IS NOT NULL AND COALESCE(t.seeders_known,1)=0 THEN 1 ELSE 0 END) AS availability_unknown,
              SUM(CASE WHEN t.infohash IS NOT NULL AND COALESCE(t.seeders_known,1)=1 THEN 1 ELSE 0 END) AS availability_known
            FROM source_items si
            LEFT JOIN torrents t ON t.infohash = si.infohash
            WHERE si.source_id = ?
            """,
            (MIN_BYTES, MAX_BYTES, MIN_BYTES, MAX_BYTES, sid),
        ).fetchone()
        base = {k: int(row[k] or 0) for k in row.keys()}
        kind_row = conn.execute("SELECT kind FROM sources WHERE id=?", (sid,)).fetchone()
        code_source_id = sid if kind_row and str(kind_row["kind"]) == "javdb" else 0
        view_kwargs = {**clean, "code_source_id": code_source_id}
        code_rows = conn.execute(
            """SELECT t.code_key, COUNT(*) AS n FROM source_items si
                 JOIN torrents t ON t.infohash=si.infohash
                WHERE si.source_id=? AND t.code_key IS NOT NULL AND t.code_key<>''
                  AND t.code_key NOT LIKE 'h:%'
                GROUP BY t.code_key""",
            (sid,),
        ).fetchall()
        code_keys = [str(r["code_key"]) for r in code_rows]
        code_counts = {str(r["code_key"]): int(r["n"] or 0) for r in code_rows}
        source_display = db.source_display_sql("si", "t")
        source_groups_row = conn.execute(
            f"""SELECT COUNT(DISTINCT COALESCE({source_display}, 'h:' || si.infohash)) AS source_groups,
                      SUM(CASE WHEN {source_display} IS NOT NULL
                               AND COALESCE(t.code_key,'')<>''
                               AND {source_display}<>t.code_key THEN 1 ELSE 0 END) AS projection_changed
                 FROM source_items si
                 LEFT JOIN torrents t ON t.infohash=si.infohash
                WHERE si.source_id=?""",
            (sid,),
        ).fetchone()
        source_groups = int(source_groups_row["source_groups"] or 0)
        projection_changed = int(source_groups_row["projection_changed"] or 0)
        resolved = identity.resolve_many(code_keys, conn=conn)
        logical_code_groups = len({
            (item.get("canonical_key") if item.get("status") == "verified" else key)
            for key, item in resolved.items()
        })
        logical_groups = logical_code_groups + max(0, base["groups"] - len(code_keys))
        verified_groups = len({
            item.get("canonical_key") for item in resolved.values()
            if item.get("status") == "verified"
        })
        ambiguous_groups = len({
            key for key, item in resolved.items() if item.get("status") == "ambiguous"
        })
        unresolved_groups = len({
            key for key, item in resolved.items() if item.get("status") == "unresolved"
        })
        verified_alias_relations = sum(
            code_counts.get(key, 0) for key, item in resolved.items()
            if item.get("status") == "verified"
        )
        ambiguous_relations = sum(
            code_counts.get(key, 0) for key, item in resolved.items()
            if item.get("status") == "ambiguous"
        )

        _, default_view = list_torrents(
            source_id=sid, count_only=True, limit=1, code_source_id=code_source_id
        )
        # The funnel is sequential and uses "downloaded hidden" as a stable
        # axis, even when the caller explicitly asked to include downloaded.
        view_no_download = {**view_kwargs, "include_downloaded": False}
        _, filtered_groups = list_torrents(
            source_id=sid, count_only=True, limit=1, **view_no_download
        )
        _, view_total = list_torrents(source_id=sid, count_only=True, limit=1, **view_kwargs)
        _, view_with_downloaded = list_torrents(
            source_id=sid, count_only=True, limit=1,
            **{**view_kwargs, "include_downloaded": True},
        )
        _, view_preferred = list_torrents(
            source_id=sid, count_only=True, limit=1, preferred="preferred", **view_kwargs
        )
        _, view_excluded = list_torrents(
            source_id=sid, count_only=True, limit=1, preferred="excluded", **view_kwargs
        )
        work_row = conn.execute(
            """SELECT COUNT(*) AS works,
                      SUM(CASE WHEN NOT EXISTS (
                          SELECT 1 FROM source_work_versions v
                           WHERE v.source_id=w.source_id AND v.work_key=w.work_key
                      ) THEN 1 ELSE 0 END) AS metadata_only,
                      SUM(CASE WHEN EXISTS (
                          SELECT 1 FROM source_work_versions v
                           WHERE v.source_id=w.source_id AND v.work_key=w.work_key
                      ) THEN 1 ELSE 0 END) AS with_versions
                 FROM source_works w WHERE w.source_id=?""",
            (sid,),
        ).fetchone()
        field_counts: dict[str, dict[str, int]] = {}
        for r in conn.execute(
            """SELECT field, status, COUNT(*) AS n FROM source_work_fields
                WHERE source_id=? GROUP BY field, status""",
            (sid,),
        ):
            field_counts.setdefault(str(r["field"]), {})[str(r["status"])] = int(r["n"] or 0)
        prop_counts: dict[str, int] = {}
        for r in conn.execute(
            """SELECT role, COUNT(DISTINCT property_id) AS n FROM source_work_properties
                WHERE source_id=? AND legacy=0 AND property_id<>'' GROUP BY role""",
            (sid,),
        ):
            prop_counts[str(r["role"])] = int(r["n"] or 0)
    echo = {k: v for k, v in clean.items()
            if k not in ("watch_user", "watch_rev", "qb_hashes")}
    return {
        "source_id": sid,
        "relations": base["relations"],
        "distinct_hashes": base["distinct_hashes"],
        "groups": base["groups"],
        "source_groups": source_groups,
        "projection_changed_relations": projection_changed,
        "as_of": meta["as_of"],
        "data_version": meta["data_version"],
        "logical_groups": logical_groups,
        "verified_alias_groups": verified_groups,
        "missing_torrents": base["missing_torrents"],
        "identity_issue": base["identity_issue"],
        "size": {
            "conflict": base["size_conflict"],
            "unknown": base["size_unknown"],
            "out_of_range": base["size_out_of_range"],
            "in_range": base["size_in_range"],
        },
        "time": {
            "conflict": base["time_conflict"],
            "trusted": base["time_trusted"],
            "unknown": base["time_unknown"],
        },
        "availability": {
            "unknown": base["availability_unknown"],
            "known": base["availability_known"],
        },
        "identity": {
            "verified_alias_groups": verified_groups,
            "ambiguous_groups": ambiguous_groups,
            "unresolved_groups": unresolved_groups,
            "verified_alias_relations": verified_alias_relations,
            "ambiguous_relations": ambiguous_relations,
            "missing_code_relations": base["identity_issue"],
            "projection_changed_relations": projection_changed,
        },
        "views": {
            "default": int(default_view),
            "total": int(view_total),
            "all": int(view_total),
            "with_downloaded": int(view_with_downloaded),
            "preferred": int(view_preferred),
            "excluded": int(view_excluded),
        },
        "funnel": _funnel(
            base["relations"], base["groups"], int(default_view), int(filtered_groups),
            int(view_with_downloaded), int(view_preferred), int(view_total),
        ),
        "views_consistent": int(view_preferred) + int(view_excluded) == int(view_total),
        "metadata": {
            "works": int(work_row["works"] or 0),
            "metadata_only": int(work_row["metadata_only"] or 0),
            "with_versions": int(work_row["with_versions"] or 0),
            "fields": field_counts,
            "properties": prop_counts,
        },
        "filters": echo,
    }
