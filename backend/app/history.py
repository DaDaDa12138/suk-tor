"""Unified download-history facts (v2026-12-23t).

One read-only definition of "what do we know about download history", shared by
list SQL predicates, candidate filtering, the versions modal, the history API,
filter chips and card badges.  Every surface uses the same *verified* identity
mapping from :mod:`app.identity` — an ambiguous alias group is never merged.

Vocabulary (facts about the CURRENT row unless stated):

``current_hash_seen``
    This exact infohash appears in ``download_log`` (any status) or in the
    ledger (``downloaded_codes``) for its work group.
``current_hash_confirmed``
    This exact infohash has a done status (added/exists/completed/removed) in
    ``download_log``.
``current_hash_completed``
    This exact infohash has a ``completed`` row.
``current_hash_state``
    Same enum as the list's ``download_state`` (never/active/completed/
    removed/added/unknown) — exact hash only.
``work_history_exists``
    The verified work group (alias keys) has any download history at all.
``known_other_hash_count``
    Distinct OTHER hashes in the work group's history.
``ledger_only``
    History exists only in the ledger (no ``download_log`` rows for the group).
``unknown_hash_history``
    The ledger has a row with an empty/unknown infohash for the group.
``ambiguous``
    Identity is ambiguous — the group is not merged.

``scope(conn)`` builds bounded global sets used by SQL predicates
(``json_each`` parameters), so filtering stays in SQL instead of post-filtering
pages in Python.  ``attach(rows)`` computes the per-row facts from the page's
own keys only (bounded), using the same rules.
"""
from __future__ import annotations

import json
from typing import Any

from . import db, identity

DONE_STATUSES = ("added", "exists", "completed", "removed")


def _h(value: Any) -> str:
    return str(value or "").strip().lower()


def _groups_for(conn: Any, keys: list[str]) -> tuple[dict[str, tuple[str, ...]], set[str]]:
    """key -> verified group tuple (or (key,)); plus ambiguous keys."""
    groups: dict[str, tuple[str, ...]] = {}
    ambiguous: set[str] = set()
    if not keys:
        return groups, ambiguous
    resolved = identity.resolve_many(sorted(set(keys)), conn=conn)
    for k in keys:
        info = resolved.get(k) or {}
        status = str(info.get("status") or "")
        if status == "verified":
            groups[k] = tuple(sorted({str(x) for x in (info.get("keys") or [k])}))
        else:
            groups[k] = (k,)
            if status == "ambiguous":
                ambiguous.add(k)
    return groups, ambiguous


def _load_groups(conn: Any, groups: list[tuple[str, ...]]) -> dict[str, Any]:
    """History rows for a bounded set of group keys."""
    all_keys = sorted({k for g in groups for k in g if k})
    log_hashes: dict[str, set[str]] = {}
    done_hashes: dict[str, set[str]] = {}
    last_at: dict[str, int] = {}
    ledger_hashes: dict[str, set[str]] = {}
    ledger_last: dict[str, int] = {}
    ledger_empty: set[str] = set()
    if not all_keys:
        return {"log": log_hashes, "done": done_hashes, "last": last_at,
                "ledger": ledger_hashes, "ledger_last": ledger_last, "empty": ledger_empty}
    marks = ",".join("?" for _ in all_keys)
    done_sql = "(" + ",".join("'" + x + "'" for x in DONE_STATUSES) + ")"
    for r in conn.execute(
        "SELECT t.code_key AS code_key, d.infohash AS h, d.status AS st,"
        " COALESCE(d.added_at, 0) AS at FROM download_log d"
        " JOIN torrents t ON t.infohash = d.infohash"
        f" WHERE t.code_key IN ({marks})",
        all_keys,
    ):
        k = str(r["code_key"] or "")
        h = _h(r["h"])
        if not h:
            continue
        log_hashes.setdefault(k, set()).add(h)
        if str(r["st"] or "").strip().lower() in DONE_STATUSES:
            done_hashes.setdefault(k, set()).add(h)
        at = int(r["at"] or 0)
        if at > last_at.get(k, 0):
            last_at[k] = at
    for r in conn.execute(
        f"SELECT code_key, infohash, COALESCE(last_at, 0) AS at FROM downloaded_codes WHERE code_key IN ({marks})",
        all_keys,
    ):
        k = str(r["code_key"] or "")
        h = _h(r["infohash"])
        at = int(r["at"] or 0)
        if h:
            ledger_hashes.setdefault(k, set()).add(h)
            if at > ledger_last.get(k, 0):
                ledger_last[k] = at
        else:
            ledger_empty.add(k)
    return {"log": log_hashes, "done": done_hashes, "last": last_at,
            "ledger": ledger_hashes, "ledger_last": ledger_last, "empty": ledger_empty}


def attach(rows: list[dict[str, Any]], conn: Any | None = None) -> list[dict[str, Any]]:
    """Attach unified history facts to list/version rows (bounded, read-only)."""
    if not rows:
        return rows
    keys = [str(r.get("code_key") or "") for r in rows if r.get("code_key")]
    if conn is None:
        with db.session() as c:
            return attach(rows, c)
    groups, ambiguous = _groups_for(conn, keys)
    uniq_groups = sorted(set(groups.values()))
    data = _load_groups(conn, uniq_groups)
    log_hashes = data["log"]
    done_hashes = data["done"]
    ledger_hashes = data["ledger"]
    ledger_empty = data["empty"]
    for r in rows:
        h = _h(r.get("infohash"))
        key = str(r.get("code_key") or "")
        group = groups.get(key, (key,) if key else ())
        logs: set[str] = set()
        dones: set[str] = set()
        leds: set[str] = set()
        last = 0
        has_empty = False
        for k in group:
            logs.update(log_hashes.get(k, set()))
            dones.update(done_hashes.get(k, set()))
            leds.update(ledger_hashes.get(k, set()))
            last = max(last, int(data["last"].get(k, 0)), int(data["ledger_last"].get(k, 0)))
            has_empty = has_empty or (k in ledger_empty)
        known = logs | leds
        seen = bool(h and h in known)
        r["current_hash_seen"] = seen
        r["current_hash_confirmed"] = bool(h and h in dones)
        r["current_hash_completed"] = bool(r.get("download_state") == "completed")
        r["current_hash_state"] = r.get("download_state") or "never"
        r["work_history_exists"] = bool(known or has_empty)
        r["known_other_hash_count"] = len(known - {h}) if h else len(known)
        r["ledger_only"] = bool((leds or has_empty) and not logs)
        r["unknown_hash_history"] = bool(has_empty)
        r["ambiguous"] = bool(key and key in ambiguous)
        r["same_code_history"] = {
            "exists": bool(r["work_history_exists"]),
            "count": int(r["known_other_hash_count"]),
            "current_hash_in_history": bool(seen),
            "last_at": int(last),
            "ambiguous": bool(r["ambiguous"]),
        }
    return rows


def scope(conn: Any) -> dict[str, str]:
    """Global bounded sets for SQL predicates (JSON arrays for json_each)."""
    log_rows = conn.execute(
        "SELECT d.infohash AS h, d.status AS st, t.code_key AS ck"
        " FROM download_log d LEFT JOIN torrents t ON t.infohash = d.infohash"
    ).fetchall()
    ledger_rows = conn.execute("SELECT code_key, infohash FROM downloaded_codes").fetchall()
    seen: set[str] = set()
    done: set[str] = set()
    raw_keys: set[str] = set()
    for r in log_rows:
        h = _h(r["h"])
        st = str(r["st"] or "").strip().lower()
        if h:
            seen.add(h)
            if st in DONE_STATUSES:
                done.add(h)
        ck = str(r["ck"] or "")
        if ck:
            raw_keys.add(ck)
    for r in ledger_rows:
        h = _h(r["infohash"])
        if h:
            seen.add(h)
        if r["code_key"]:
            raw_keys.add(str(r["code_key"]))
    groups, ambiguous = _groups_for(conn, sorted(raw_keys))
    hist_keys: set[str] = set()
    unknown_keys: set[str] = set()
    # Ambiguous identities are "待核实" even before any history exists: the
    # verified map is global (bounded ~tens of thousands of keys, in-memory
    # after the shared normalization cache), never a per-card scan.
    all_keys = [str(r[0]) for r in conn.execute(
        "SELECT DISTINCT code_key FROM torrents WHERE code_key IS NOT NULL AND code_key <> ''"
    ).fetchall()]
    resolved_all = identity.resolve_many(all_keys, conn=conn)
    for k, info in resolved_all.items():
        if str(info.get("status") or "") == "ambiguous":
            ambiguous.add(k)
            unknown_keys.add(k)
    for k, group in groups.items():
        hist_keys.update(group)
        if k in ambiguous:
            unknown_keys.update(group)
    data = _load_groups(conn, sorted(set(groups.values())))
    for k, group in groups.items():
        logs = set()
        leds = set()
        empty = False
        for gk in group:
            logs.update(data["log"].get(gk, set()))
            leds.update(data["ledger"].get(gk, set()))
            empty = empty or (gk in data["empty"])
        if (leds or empty) and not logs:
            unknown_keys.update(group)
        if empty:
            unknown_keys.update(group)
    hist_hashes = set(seen)
    for hs in data["log"].values():
        hist_hashes.update(hs)
    for hs in data["ledger"].values():
        hist_hashes.update(hs)
    return {
        "seen_hashes": json.dumps(sorted(seen)),
        "done_hashes": json.dumps(sorted(done)),
        "history_keys": json.dumps(sorted(hist_keys)),
        "history_hashes": json.dumps(sorted(hist_hashes)),
        "unknown_keys": json.dumps(sorted(unknown_keys)),
    }


def has_history(row: dict[str, Any]) -> bool:
    if "work_history_exists" in row:
        return bool(row.get("work_history_exists"))
    return bool(row.get("code_downloaded")) or bool(row.get("_dl_done"))


def current_seen(row: dict[str, Any]) -> bool:
    if "current_hash_seen" in row:
        return bool(row.get("current_hash_seen"))
    return bool(row.get("_dl_done"))


def current_confirmed(row: dict[str, Any]) -> bool:
    if "current_hash_confirmed" in row:
        return bool(row.get("current_hash_confirmed"))
    return bool(row.get("_dl_done"))


def is_unknown(row: dict[str, Any]) -> bool:
    if "work_history_exists" in row:
        return (
            bool(row.get("ambiguous"))
            or bool(row.get("ledger_only"))
            or bool(row.get("unknown_hash_history"))
        )
    return False


# ---------------------------------------------------------------------------
# R1 contract mirrors (rust/suk-core/src/history.rs, contracts/history-fixtures.json)
# ---------------------------------------------------------------------------

HISTORY_VERDICTS = ("known", "none", "unverified", "ambiguous")
SEND_READINESS = ("static_candidate", "needs_probe", "needs_confirmation", "unavailable")
CONFIRMATION_NEEDS = ("none", "oversize")
OVERSIZE_THRESHOLD_BYTES = 10 * 1024 ** 3


def verdict(facts: dict[str, Any]) -> str:
    """One-word history answer shared with the Rust contract."""
    if facts.get("ambiguous"):
        return "ambiguous"
    if facts.get("ledger_only") or facts.get("unknown_hash_history"):
        return "unverified"
    if facts.get("work_history_exists") or facts.get("current_hash_seen"):
        return "known"
    return "none"


def send_readiness(*, can_send: bool, needs_confirmation: bool, probe_fresh: bool) -> str:
    """Static send readiness — never a live seeder proof and never a submit."""
    if not can_send:
        return "unavailable"
    if needs_confirmation:
        return "needs_confirmation"
    if not probe_fresh:
        return "needs_probe"
    return "static_candidate"


def confirmation_need(size_bytes: Any) -> str:
    """`>= 10 GiB` needs the token-bound second confirmation (matches MAX_BYTES)."""
    try:
        size = int(size_bytes or 0)
    except (TypeError, ValueError):
        size = 0
    return "oversize" if size >= OVERSIZE_THRESHOLD_BYTES else "none"
