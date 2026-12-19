"""Canonical library-discovery scope.

A single definition of "new in the window" shared by the feed query, card
recommendation, version list and smart-send scope.  Discovery is about library
events (a hash first entered the library, or an old hash got a new enabled
source relation), never about source publish timestamps.
"""
from __future__ import annotations

import time
from typing import Any

DISCOVER_CATEGORIES = ("", "all", "new_work", "new_version", "new_relation", "downloaded_new")
DISCOVER_LABELS = {
    "all": "全部新发现",
    "new_work": "新番号",
    "new_version": "新版本",
    "new_relation": "新来源",
    "downloaded_new": "已下载番号的新版本",
}


def normalize_discover(value: Any) -> str:
    """Return a canonical category, '' for off, or raise ValueError.

    Invalid non-empty values must fail loudly: silently treating a typo as
    "no discovery" widens the user's scope.
    """
    if value is None:
        return ""
    raw = str(value).strip().lower()
    if raw in ("", "0", "false", "off", "none"):
        return ""
    if raw in ("1", "true", "on", "all"):
        return "all"
    if raw in DISCOVER_CATEGORIES:
        return raw
    raise ValueError("discover must be one of: all, new_work, new_version, new_relation, downloaded_new")


def validate_discover(value: Any) -> str:
    try:
        return normalize_discover(value)
    except ValueError:
        return ""


def window(days: Any, anchor: Any = 0, now: int | None = None) -> tuple[int, int, int]:
    """Server-anchored window. Returns (days, anchor, start)."""
    try:
        d = max(1, min(int(days or 7), 30))
    except (TypeError, ValueError):
        d = 7
    try:
        a = int(anchor or 0)
    except (TypeError, ValueError):
        a = 0
    if a <= 0:
        a = int(now if now is not None else time.time())
    return d, a, a - d * 86400


def relation_window_sql(start: int, anchor: int, *, alias: str = "sx") -> tuple[str, list[Any]]:
    """Enabled source relation whose first_at is inside the window."""
    sql = (
        f"EXISTS (SELECT 1 FROM source_items {alias} JOIN sources s ON s.id = {alias}.source_id"
        f" WHERE {alias}.infohash = t.infohash AND s.enabled = 1"
        f" AND {alias}.first_at >= ? AND {alias}.first_at <= ?)"
    )
    return sql, [start, anchor]


def _new_hash_sql() -> str:
    return "(t.first_seen >= ? AND t.first_seen <= ?)"


def _code_sql() -> str:
    return "(t.code_key IS NOT NULL AND t.code_key <> '' AND t.code_key NOT LIKE 'h:%')"


def _prior_code_sql() -> str:
    return (
        "(EXISTS (SELECT 1 FROM torrents p WHERE p.code_key = t.code_key"
        " AND p.infohash <> t.infohash AND p.first_seen < ?))"
    )


def _no_prior_code_sql() -> str:
    return (
        "(t.code_key IS NULL OR t.code_key = '' OR t.code_key LIKE 'h:%'"
        " OR NOT EXISTS (SELECT 1 FROM torrents p WHERE p.code_key = t.code_key"
        " AND p.infohash <> t.infohash AND p.first_seen < ?))"
    )


def _downloaded_code_sql() -> str:
    return (
        "EXISTS (SELECT 1 FROM downloaded_codes dc WHERE dc.code_key = t.code_key)"
    )


def source_predicate_sql(category: str, start: int, anchor: int) -> tuple[str, list[Any]]:
    """SQL predicate for a source-scoped view (si JOIN already applied).

    All categories require the selected source's own relation event
    (si.first_at) in the window.  Global new-hash categories additionally
    require t.first_seen in the window; old-hash new relations require
    t.first_seen before the window.
    """
    if category not in DISCOVER_CATEGORIES:
        raise ValueError("invalid discover category")
    if not category:
        return "", []
    base = "si.first_at >= ? AND si.first_at <= ?"
    base_p: list[Any] = [start, anchor]
    if category == "all":
        return base, base_p
    if category == "new_relation":
        return f"{base} AND t.first_seen < ?", base_p + [start]
    new_hash = _new_hash_sql()
    if category == "new_work":
        return f"{base} AND {new_hash} AND {_no_prior_code_sql()}", base_p + [start, anchor, start]
    if category == "new_version":
        return (
            f"{base} AND {new_hash} AND {_code_sql()} AND {_prior_code_sql()}",
            base_p + [start, anchor, start],
        )
    if category == "downloaded_new":
        return (
            f"{base} AND {new_hash} AND {_code_sql()} AND {_downloaded_code_sql()}",
            base_p + [start, anchor],
        )
    return "", []


def global_predicate_sql(category: str, start: int, anchor: int) -> tuple[str, list[Any]]:
    """SQL predicate for the global library view."""
    if category not in DISCOVER_CATEGORIES:
        raise ValueError("invalid discover category")
    if not category:
        return "", []
    rel_sql, rel_p = relation_window_sql(start, anchor)
    new_hash = _new_hash_sql()
    if category == "all":
        return f"(({new_hash}) OR ({rel_sql}))", [start, anchor] + rel_p
    if category == "new_work":
        return f"({new_hash} AND {_no_prior_code_sql()})", [start, anchor, start]
    if category == "new_version":
        return (
            f"({new_hash} AND {_code_sql()} AND {_prior_code_sql()})",
            [start, anchor, start],
        )
    if category == "new_relation":
        return f"(t.first_seen < ? AND {rel_sql})", [start] + rel_p
    if category == "downloaded_new":
        return (
            f"({new_hash} AND {_code_sql()} AND {_downloaded_code_sql()})",
            [start, anchor],
        )
    return "", []


def predicate_sql(category: str, start: int, anchor: int, *, source_view: bool) -> tuple[str, list[Any]]:
    if source_view:
        return source_predicate_sql(category, start, anchor)
    return global_predicate_sql(category, start, anchor)


def relation_max_sql(start: int, anchor: int) -> tuple[str, list[Any]]:
    """MAX enabled source first_at inside the window, or 0 when none."""
    return (
        """COALESCE((SELECT MAX(sx.first_at) FROM source_items sx
                     JOIN sources s ON s.id = sx.source_id
                    WHERE sx.infohash = t.infohash AND s.enabled = 1
                      AND sx.first_at >= ? AND sx.first_at <= ?), 0)""",
        [start, anchor],
    )


def event_expr_sql(category: str, start: int, anchor: int, *, source_view: bool) -> tuple[str, list[Any]]:
    """Sorting/display event time for discovery rows."""
    if source_view:
        return "si.first_at", []
    rel_sql, rel_p = relation_max_sql(start, anchor)
    if category in ("new_relation",):
        return rel_sql, rel_p
    if category in ("all",):
        new_sql = f"CASE WHEN t.first_seen >= ? AND t.first_seen <= ? THEN t.first_seen ELSE 0 END"
        return f"MAX({new_sql}, {rel_sql})", [start, anchor] + rel_p
    return "t.first_seen", []


def _int(value: Any) -> int:
    try:
        return int(value or 0)
    except (TypeError, ValueError):
        return 0


def _prior_before(row: dict[str, Any], start: int) -> bool:
    first = _int(row.get("_code_first_seen"))
    return first > 0 and first < start


def membership(
    row: dict[str, Any],
    category: str,
    start: int,
    anchor: int,
    *,
    source_view: bool,
    source_enabled: bool | None = None,
) -> bool:
    """Python mirror of predicate_sql for already fetched version rows."""
    if not category:
        return True
    if category not in DISCOVER_CATEGORIES:
        raise ValueError("invalid discover category")
    if source_view and source_enabled is False:
        return False
    first = _int(row.get("first_seen"))
    new_hash = start <= first <= anchor
    prior = _prior_before(row, start)
    code = str(row.get("code_key") or "")
    has_code = bool(code) and not code.startswith("h:")
    if source_view:
        src_first = _int(row.get("source_first_seen") if "source_first_seen" in row else first)
        if not (start <= src_first <= anchor):
            return False
        if category == "all":
            return True
        if category == "new_relation":
            return first < start
        if not new_hash:
            return False
        if category == "new_work":
            return not prior
        if category == "new_version":
            return has_code and prior
        if category == "downloaded_new":
            return has_code and bool(row.get("code_downloaded") or row.get("_code_downloaded"))
        return False
    relmax = _int(row.get("_rel_max_at"))
    rel_in = start <= relmax <= anchor
    if category == "all":
        return new_hash or rel_in
    if category == "new_relation":
        return first < start and rel_in
    if not new_hash:
        return False
    if category == "new_work":
        return not prior
    if category == "new_version":
        return has_code and prior
    if category == "downloaded_new":
        return has_code and bool(row.get("code_downloaded") or row.get("_code_downloaded"))
    return False


def event_at(row: dict[str, Any], category: str, start: int, anchor: int, *, source_view: bool) -> int:
    if source_view:
        return _int(row.get("source_first_seen") if "source_first_seen" in row else row.get("first_seen"))
    first = _int(row.get("first_seen"))
    relmax = _int(row.get("_rel_max_at"))
    if category == "new_relation":
        return relmax if start <= relmax <= anchor else 0
    if category == "all":
        in_new = first if start <= first <= anchor else 0
        in_rel = relmax if start <= relmax <= anchor else 0
        return max(in_new, in_rel)
    return first if start <= first <= anchor else 0
