from __future__ import annotations

import asyncio
import hashlib
import json
import os
import re
import sqlite3
import time
from functools import lru_cache
from datetime import datetime
from zoneinfo import ZoneInfo
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Any, Iterator

from . import config
from .defaults import DEFAULTS
from .numbering import date_title_boundary, date_title_tokens, is_date_tag, normalize_query, parse_code
from .schema import FTS_SCHEMA, SCHEMA


def _sql_title_hash(value: Any) -> str:
    """SQL mirror of repo.title_hash for translation-validity predicates."""
    text = str(value or "").strip()
    return hashlib.sha1(text.encode("utf-8")).hexdigest() if text else ""


_SIZE_RAW_RE = re.compile(r"^(\d+(?:\.\d+)?)\s*(TiB|TB|GiB|GB|MiB|MB|KiB|KB|B)$", re.I)
_SIZE_BINARY = {"b": 1, "kb": 1024, "kib": 1024, "mb": 1024**2, "mib": 1024**2,
                "gb": 1024**3, "gib": 1024**3, "tb": 1024**4, "tib": 1024**4}
_SIZE_DECIMAL = {"b": 1, "kb": 1000, "kib": 1024, "mb": 1000**2, "mib": 1024**2,
                 "gb": 1000**3, "gib": 1024**3, "tb": 1000**4, "tib": 1024**4}


_JAVBUS_TZ = ZoneInfo("Asia/Shanghai")


def _parse_javbus_share_raw(raw: Any) -> tuple[int, str] | None:
    """Parse the raw shareDate recorded on a JavBus relation (day/minute/second)."""
    value = str(raw or "").strip()
    if not value or "|" in value:
        return None
    for fmt, prec in (
        ("%Y-%m-%d %H:%M:%S", "second"),
        ("%Y-%m-%d %H:%M", "minute"),
        ("%Y-%m-%d", "day"),
        ("%Y/%m/%d %H:%M:%S", "second"),
        ("%Y/%m/%d %H:%M", "minute"),
        ("%Y/%m/%d", "day"),
    ):
        try:
            dt = datetime.strptime(value, fmt).replace(tzinfo=_JAVBUS_TZ)
            return int(dt.timestamp()), prec
        except ValueError:
            continue
    return None


def _migrate_javbus_evidence_v1(conn: sqlite3.Connection) -> None:
    """Conservative one-time audit/repair for JavBus source_items evidence.

    Older databases may lack the evidence columns entirely when this helper is
    invoked directly; add them first and read only columns that now exist.
    The migration never overwrites ``first_at``/``first_seen``, never edits raw
    evidence (``time_raw``/``size_raw``), never clears a recorded conflict, and
    never guesses missing size conflicts.  Only a clean (time_conflict=0) row
    with a single unambiguous shareDate raw value may restore its derived
    posted_at/time precision metadata.  The marker makes repeated startups
    idempotent.
    """
    tables = {
        row["name"]
        for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")
    }
    if "source_items" not in tables:
        return
    cols = {row["name"] for row in conn.execute("PRAGMA table_info(source_items)")}
    for name, ddl in (
        ("posted_at", "INTEGER"),
        ("time_kind", "TEXT"),
        ("time_precision", "TEXT"),
        ("time_source", "TEXT"),
        ("time_conflict", "INTEGER NOT NULL DEFAULT 0"),
        ("time_raw", "TEXT"),
        ("size_bytes", "INTEGER"),
        ("size_raw", "TEXT"),
        ("size_conflict", "INTEGER NOT NULL DEFAULT 0"),
    ):
        if name not in cols:
            conn.execute(f"ALTER TABLE source_items ADD COLUMN {name} {ddl}")
    if "settings" not in tables:
        return

    existing = conn.execute(
        "SELECT value FROM settings WHERE key='migration.javbus_evidence_v1'"
    ).fetchone()
    if existing:
        marker = str(existing["value"] or "")
        match = re.fullmatch(r"time=(\d+),size=(\d+)", marker)
        if match and (int(match.group(1)) or int(match.group(2))):
            already = (
                conn.execute(
                    "SELECT 1 FROM audit_events WHERE action='javbus.evidence.repair' AND result=? LIMIT 1",
                    (marker,),
                ).fetchone()
                if "audit_events" in tables else True
            )
            if not already:
                conn.execute(
                    "INSERT INTO audit_events(at, actor, action, target, result, detail) VALUES(?,?,?,?,?,?)",
                    (int(time.time()), "system", "javbus.evidence.repair", "source_items",
                     marker, json.dumps({
                         "revision": "javbus_evidence_v1",
                         "reason": "legacy_refresh_time_and_decimal_size_artifacts",
                         "scope": "sources.kind='javbus'",
                         "repaired_time": int(match.group(1)),
                         "repaired_size": int(match.group(2)),
                         "samples": [],
                         "raw_values_preserved": True,
                         "audit_recovered_from_marker": True,
                         "note": "v2026-12-23k marker did not retain per-row samples; counts are recorded only",
                     }, ensure_ascii=False)),
                )
        return

    if "sources" not in tables:
        return
    rows = conn.execute(
        """SELECT si.source_id, si.infohash, si.posted_at, si.time_conflict,
                  si.time_raw, si.time_kind, si.time_precision, si.time_source,
                  si.size_bytes, si.size_raw, si.size_conflict
             FROM source_items si JOIN sources s ON s.id=si.source_id
            WHERE s.kind='javbus'"""
    ).fetchall()
    repaired_time = 0
    samples: list[dict[str, Any]] = []
    for row in rows:
        raw_time = row["time_raw"] or ""
        # Preserve any recorded conflict and any already-combined raw evidence;
        # never infer which observation is correct in bulk.
        if int(row["time_conflict"] or 0) != 0 or "|" in raw_time:
            continue
        parsed = _parse_javbus_share_raw(raw_time)
        if not parsed:
            continue
        same = (
            int(row["posted_at"] or 0) == parsed[0]
            and str(row["time_kind"] or "") == "source_published"
            and str(row["time_precision"] or "") == parsed[1]
            and str(row["time_source"] or "") == "javbus_share_date"
        )
        if same:
            continue
        cur = conn.execute(
            """UPDATE source_items SET posted_at=?, time_kind='source_published',
                   time_precision=?, time_source='javbus_share_date'
               WHERE source_id=? AND infohash=? AND COALESCE(time_conflict,0)=0
                 AND COALESCE(time_raw,'')=?""",
            (parsed[0], parsed[1], row["source_id"], row["infohash"], raw_time),
        )
        if not cur.rowcount:
            continue
        repaired_time += 1
        if len(samples) < 40:
            samples.append({
                "source_id": int(row["source_id"]),
                "infohash": str(row["infohash"]),
                "time_before": int(row["posted_at"] or 0),
                "time_after": parsed[0],
                "time_raw": raw_time,
                "time_conflict_before": int(row["time_conflict"] or 0),
                "size_before": int(row["size_bytes"] or 0),
                "size_raw": str(row["size_raw"] or ""),
                "size_conflict_before": int(row["size_conflict"] or 0),
                "reason": "single_parseable_share_raw_clean_row",
            })
    marker = f"time={repaired_time},size=0"
    conn.execute(
        "INSERT OR REPLACE INTO settings(key, value, updated_at) VALUES(?,?,?)",
        ("migration.javbus_evidence_v1", marker, int(time.time())),
    )
    if repaired_time and "audit_events" in tables:
        conn.execute(
            "INSERT INTO audit_events(at, actor, action, target, result, detail) VALUES(?,?,?,?,?,?)",
            (int(time.time()), "system", "javbus.evidence.repair", "source_items",
             marker, json.dumps({
                 "reason": "legacy_refresh_time_clean_rows_only",
                 "scope": "sources.kind='javbus'",
                 "repaired_time": repaired_time,
                 "repaired_size": 0,
                 "samples": samples,
                 "raw_values_preserved": True,
                 "conflicts_preserved": True,
                 "note": "conflicted or combined raw evidence is never cleared or guessed",
             }, ensure_ascii=False)),
        )


def _migrate_javbus_workmeta_v2(conn: sqlite3.Connection) -> None:
    """Add merge/attempt columns for work metadata evidence (v2026-12-23aa).

    Existing rows keep their stored evidence; the new columns start NULL/0 and
    the workbench shows "not recorded" rather than inventing an attempt time.
    """
    sw = {row["name"] for row in conn.execute("PRAGMA table_info(source_works)")}
    for name, ddl in (
        ("attempt_status", "ALTER TABLE source_works ADD COLUMN attempt_status TEXT"),
        ("attempt_at", "ALTER TABLE source_works ADD COLUMN attempt_at INTEGER"),
    ):
        if name not in sw:
            conn.execute(ddl)
    sf = {row["name"] for row in conn.execute("PRAGMA table_info(source_work_fields)")}
    for name, ddl in (
        ("truncated", "ALTER TABLE source_work_fields ADD COLUMN truncated INTEGER NOT NULL DEFAULT 0"),
        ("attempt_status", "ALTER TABLE source_work_fields ADD COLUMN attempt_status TEXT"),
        ("attempt_at", "ALTER TABLE source_work_fields ADD COLUMN attempt_at INTEGER"),
    ):
        if name not in sf:
            conn.execute(ddl)


def _migrate_javbus_workmeta_v1(conn: sqlite3.Connection) -> None:
    """Backfill source-scoped work rows from existing JavBus relations.

    Only values already present in source_items are trusted.  Property ids,
    detail titles, durations, image sizes and relations cannot be recovered
    from old flattened columns and are left explicitly missing/unknown.
    """
    existing = conn.execute(
        "SELECT value FROM settings WHERE key='migration.javbus_workmeta_v1'"
    ).fetchone()
    if existing:
        return
    from . import workmeta

    rows = conn.execute(
        """SELECT si.source_id, si.infohash, si.source_code_key,
                  si.title, si.work_title, si.first_at,
                  t.code_key AS global_code_key
             FROM source_items si
             JOIN sources s ON s.id=si.source_id
             LEFT JOIN torrents t ON t.infohash=si.infohash
            WHERE s.kind='javbus'"""
    ).fetchall()
    grouped: dict[tuple[int, str], dict[str, Any]] = {}
    for row in rows:
        key = str(row["source_code_key"] or "").strip()
        if not key:
            key = str(row["global_code_key"] or "").strip()
        if not key:
            continue
        sid = int(row["source_id"])
        item = grouped.setdefault((sid, key), {
            "title": "", "first_at": 0, "hashes": [],
        })
        title = str(row["work_title"] or row["title"] or "").strip()
        if title and not item["title"]:
            item["title"] = title
        item["first_at"] = max(item["first_at"], int(row["first_at"] or 0))
        item["hashes"].append(str(row["infohash"]))
    now = int(time.time())
    works_new = 0
    versions_linked = 0
    for (sid, key), item in grouped.items():
        title = item["title"]
        fields = {
            f: {"status": "missing", "source": "backfill", "reason": "legacy structured evidence unavailable"}
            for f in workmeta.WORK_FIELDS
        }
        fields["title"] = {
            "status": "valid" if title else "missing",
            "source": "source_items",
            "reason": "" if title else "no source title",
        }
        for f in ("samples", "gid_uc", "star_profile"):
            fields[f] = {"status": "excluded", "source": "policy", "reason": "not persisted"}
        work = {
            "work_key": workmeta.work_key_for(key),
            "work_id": key,
            "title": title,
            "title_source": "source_items" if title else "",
            "release_date": None,
            "release_date_raw": "",
            "release_precision": "unknown",
            "release_at": None,
            "duration_min": None,
            "duration_status": "unknown",
            "cover_ref": None,
            "cover_width": None,
            "cover_height": None,
            "cover_status": "none",
            "sample_count": None,
            "metadata_status": "backfill_partial",
            "properties": [],
            "tags": [],
            "similar": [],
        }
        meta_hash = workmeta.canonical_hash(work)
        exists = conn.execute(
            "SELECT 1 FROM source_works WHERE source_id=? AND work_key=?",
            (sid, work["work_key"]),
        ).fetchone()
        if not exists:
            conn.execute(
                """INSERT INTO source_works
                   (source_id, work_key, work_id, title, title_source, release_date,
                    release_date_raw, release_precision, release_at, duration_min,
                    duration_status, cover_ref, cover_width, cover_height, cover_status,
                    sample_count, metadata_status, metadata_revision, metadata_hash,
                    observed_at, updated_at)
                   VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (sid, work["work_key"], work["work_id"], title,
                 work["title_source"], None, "", "unknown", None, None,
                 "unknown", None, None, None, "none", None,
                 "backfill_partial", 1, meta_hash,
                 int(item["first_at"] or now), now),
            )
            works_new += 1
            for field, evidence in fields.items():
                conn.execute(
                    """INSERT INTO source_work_fields
                       (source_id, work_key, field, status, source, reason, raw_value, observed_at, revision)
                       VALUES (?,?,?,?,?,?,?,?,?)""",
                    (sid, work["work_key"], field, evidence["status"],
                     evidence["source"], evidence["reason"], None,
                     int(item["first_at"] or now), 1),
                )
        for infohash in item["hashes"]:
            cur = conn.execute(
                """INSERT OR IGNORE INTO source_work_versions
                   (source_id, work_key, infohash, first_at, last_at)
                   VALUES (?,?,?,?,?)""",
                (sid, work["work_key"], infohash,
                 int(item["first_at"] or now), int(item["first_at"] or now)),
            )
            versions_linked += 1 if cur.rowcount else 0
    marker = f"works={works_new},versions={versions_linked}"
    conn.execute(
        "INSERT OR REPLACE INTO settings(key, value, updated_at) VALUES(?,?,?)",
        ("migration.javbus_workmeta_v1", marker, now),
    )
    if works_new or versions_linked:
        conn.execute(
            "INSERT INTO audit_events(at, actor, action, target, result, detail) VALUES(?,?,?,?,?,?)",
            (now, "system", "javbus.workmeta.backfill", "source_works", marker,
             json.dumps({
                 "revision": "javbus_workmeta_v1",
                 "works_new": works_new,
                 "versions_linked": versions_linked,
                 "trusted_fields": ["title"],
                 "unknown_fields": ["date", "video_length", "properties", "image_size"],
                 "note": "no structured evidence in legacy columns; no ids or dates invented",
             }, ensure_ascii=False)),
        )


def _migrate_javbus_size_evidence(conn: sqlite3.Connection) -> int:
    """Bounded compatibility repair for JavBus size evidence.

    v2026-12-23f and older parsed size text with decimal units. v2026-12-23g
    switched to the upstream bytes-v3 binary units. For the same raw text the
    old decimal bytes can therefore look like a conflict against the new binary
    bytes. Only repair JavBus source_items where the stored bytes are exactly
    the decimal parse of the same raw text; leave every other source and every
    genuine conflict untouched.
    """
    rows = conn.execute(
        """SELECT si.source_id, si.infohash, si.size_bytes, si.size_raw
             FROM source_items si JOIN sources s ON s.id=si.source_id
            WHERE s.kind='javbus' AND COALESCE(si.size_conflict,0)=1
              AND si.size_raw IS NOT NULL AND si.size_raw<>''"""
    ).fetchall()
    repaired = 0
    samples: list[dict[str, Any]] = []
    for row in rows:
        match = _SIZE_RAW_RE.match(str(row["size_raw"]).strip())
        if not match:
            continue
        value = float(match.group(1))
        unit = match.group(2).lower()
        decimal = int(round(value * _SIZE_DECIMAL[unit]))
        binary = int(round(value * _SIZE_BINARY[unit]))
        if binary <= 0 or int(row["size_bytes"] or 0) != decimal:
            continue
        cur = conn.execute(
            """UPDATE source_items SET size_bytes=?, size_conflict=0
                WHERE source_id=? AND infohash=? AND size_bytes=? AND size_conflict=1""",
            (binary, row["source_id"], row["infohash"], decimal),
        )
        repaired += cur.rowcount
        if cur.rowcount and len(samples) < 40:
            samples.append({
                "source_id": int(row["source_id"]),
                "infohash": str(row["infohash"]),
                "before": decimal,
                "after": binary,
                "size_raw": str(row["size_raw"]),
                "revision": "javbus_size_binary_v1",
            })
        # A torrent whose primary source is this same JavBus source must not keep
        # the old decimal value while its source evidence moves to binary units.
        # Other primary sources (e.g. JavDB) keep their own binary evidence.
        if cur.rowcount:
            conn.execute(
                """UPDATE torrents SET size_bytes=?
                    WHERE infohash=? AND size_bytes=? AND source_id=?""",
                (binary, row["infohash"], decimal, row["source_id"]),
            )
    if repaired:
        conn.execute(
            "INSERT INTO audit_events(at, actor, action, target, result, detail) VALUES(?,?,?,?,?,?)",
            (int(time.time()), "system", "javbus.size.repair", "source_items",
             f"repaired={repaired}",
             json.dumps({"revision": "javbus_size_binary_v1",
                         "reason": "decimal_legacy_units_to_bytes_v3_binary",
                         "scope": "exact source_id only", "repaired": repaired,
                         "samples": samples},
                        ensure_ascii=False)),
        )
    return repaired


_JD_SCOPES = ("ranking", "censored", "uncensored", "western", "fc2", "anime")


def _table_names(conn: sqlite3.Connection) -> set[str]:
    return {row["name"] for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}


def _ensure_source_item_evidence_columns(conn: sqlite3.Connection) -> None:
    """Add per-field observation/provenance columns to legacy source_items."""
    cols = {row["name"] for row in conn.execute("PRAGMA table_info(source_items)")}
    for name, ddl in (
        ("tags", "ALTER TABLE source_items ADD COLUMN tags TEXT"),
        ("maker", "ALTER TABLE source_items ADD COLUMN maker TEXT"),
        ("category_id", "ALTER TABLE source_items ADD COLUMN category_id TEXT"),
        ("category_name", "ALTER TABLE source_items ADD COLUMN category_name TEXT"),
        ("source_scope", "ALTER TABLE source_items ADD COLUMN source_scope TEXT"),
        ("tags_state", "ALTER TABLE source_items ADD COLUMN tags_state INTEGER"),
        ("maker_state", "ALTER TABLE source_items ADD COLUMN maker_state INTEGER"),
        ("category_evidence", "ALTER TABLE source_items ADD COLUMN category_evidence TEXT"),
        ("source_code_state", "ALTER TABLE source_items ADD COLUMN source_code_state TEXT"),
        ("meta_at", "ALTER TABLE source_items ADD COLUMN meta_at INTEGER"),
    ):
        if name not in cols:
            conn.execute(ddl)


def _source_site_category_map(conn: sqlite3.Connection) -> dict[tuple[int, str], dict[str, Any]]:
    """Best source-scoped site_codes category row per (source_id, normalized code)."""
    tables = _table_names(conn)
    if "site_codes" not in tables:
        return {}
    sc_cols = {row["name"] for row in conn.execute("PRAGMA table_info(site_codes)")}
    if not {"source_id", "code_key", "category_id"} <= sc_cols:
        return {}
    name_sql = "category_name" if "category_name" in sc_cols else "NULL"
    rank_sql = "site_rank" if "site_rank" in sc_cols else "NULL"
    at_sql = "site_rank_at" if "site_rank_at" in sc_cols else "NULL"
    cur_sql = "site_rank_current" if "site_rank_current" in sc_cols else "0"
    rows = conn.execute(
        f"""SELECT source_id, code_key, category_id, {name_sql} AS category_name,
                   {rank_sql} AS site_rank, {at_sql} AS site_rank_at,
                   {cur_sql} AS site_rank_current
              FROM site_codes"""
    ).fetchall()
    out: dict[tuple[int, str], dict[str, Any]] = {}
    scores: dict[tuple[int, str], tuple[Any, ...]] = {}
    for row in rows:
        sid = int(row["source_id"] or 0)
        raw_key = str(row["code_key"] or "")
        key = _sql_code_key(raw_key)
        cat_id = str(row["category_id"] or "").strip() or None
        cat_name = str(row["category_name"] or "").strip() or None
        if not sid or not key or (not cat_id and not cat_name):
            continue
        rank = row["site_rank"]
        rank_at = int(row["site_rank_at"] or 0)
        current = bool(int(row["site_rank_current"] or 0)) and rank is not None and rank_at > 0
        score = (
            0 if current else 1,
            0 if rank is not None else 1,
            0 if raw_key == key else 1,
            -rank_at,
            raw_key,
        )
        k = (sid, key)
        if k not in scores or score < scores[k]:
            scores[k] = score
            out[k] = {"category_id": cat_id, "category_name": cat_name}
    return out


def _repair_source_items_metadata(conn: sqlite3.Connection) -> int:
    """Correct unproven per-source category/scope and classify observation states.

    The global ``torrents`` row is never admissible evidence for a source relation:
    the owner can have an empty category while a non-owner later writes its own
    category into the global projection.  Only explicit source-scoped evidence
    (a matching ``site_codes`` row for the same source) is backfilled.  Rows with
    no evidence are cleared, including values copied by the previous erroneous
    migration.  Tags/maker are never copied from the global row.
    """
    tables = _table_names(conn)
    if "source_items" not in tables:
        return 0
    si_cols = {row["name"] for row in conn.execute("PRAGMA table_info(source_items)")}
    if not {"source_id", "infohash"} <= si_cols:
        return 0
    _ensure_source_item_evidence_columns(conn)
    si_cols = {row["name"] for row in conn.execute("PRAGMA table_info(source_items)")}
    title_sql = "title" if "title" in si_cols else "''"
    vtitle_sql = "version_title_raw" if "version_title_raw" in si_cols else "''"
    key_sql = "source_code_key" if "source_code_key" in si_cols else "''"
    src_cols = ({row["name"] for row in conn.execute("PRAGMA table_info(sources)")}
                if "sources" in tables else set())
    kind_sql = "kind" if "kind" in src_cols else "''"
    kinds = ({
        int(r["id"]): str(r["kind"] or "")
        for r in conn.execute(f"SELECT id, {kind_sql} AS kind FROM sources")
    } if "sources" in tables else {})
    site_best = _source_site_category_map(conn)
    rows = conn.execute(
        f"""SELECT source_id, infohash,
                   {title_sql} AS title, {vtitle_sql} AS version_title_raw,
                   {key_sql} AS source_code_key,
                   category_id, category_name, source_scope, category_evidence,
                   tags, tags_state, maker, maker_state
             FROM source_items"""
    ).fetchall()
    updates: list[tuple[Any, ...]] = []
    for row in rows:
        sid = int(row["source_id"])
        infohash = str(row["infohash"])
        evidence = str(row["category_evidence"] or "").strip()
        cat_id = row["category_id"]
        cat_name = row["category_name"]
        scope = row["source_scope"]
        new_evidence = row["category_evidence"]
        own = _sql_parse_code_key(row["version_title_raw"]) or _sql_parse_code_key(row["title"])
        key = str(row["source_code_key"] or "").strip()
        # ``category_evidence='source'`` is only written by the collector upsert;
        # it is the durable marker that a title-less source_code_key came from
        # this source itself rather than a legacy global backfill.  Legacy rows
        # with no own title must fail closed even when a same-source site_codes
        # row exists for the colliding key.
        collector_source = bool(evidence == "source" and key)
        trusted_key = bool(key and (own or collector_source))
        if evidence == "source":
            # Direct collector category observation: preserve its own values.
            pass
        else:
            ident = own or (_sql_code_key(key) if trusted_key else "")
            site = site_best.get((sid, ident)) if ident else None
            if site:
                cat_id = site["category_id"]
                cat_name = site["category_name"]
                scope = (cat_id if kinds.get(sid) == "javdb" and cat_id in _JD_SCOPES else None)
                new_evidence = "site_codes"
            else:
                cat_id = cat_name = scope = None
                new_evidence = None
        tags_state = row["tags_state"]
        if tags_state is None and str(row["tags"] or "").strip():
            tags_state = 1
        maker_state = row["maker_state"]
        if maker_state is None and str(row["maker"] or "").strip():
            maker_state = 1
        if (cat_id != row["category_id"] or cat_name != row["category_name"]
                or scope != row["source_scope"] or new_evidence != row["category_evidence"]
                or tags_state != row["tags_state"] or maker_state != row["maker_state"]):
            updates.append((cat_id, cat_name, scope, new_evidence, tags_state, maker_state,
                            sid, infohash))
    if updates:
        conn.executemany(
            """UPDATE source_items
                  SET category_id=?, category_name=?, source_scope=?, category_evidence=?,
                      tags_state=?, maker_state=?
                WHERE source_id=? AND infohash=?""",
            updates,
        )
    return len(updates)


def _repair_source_code_states(conn: sqlite3.Connection) -> int:
    """Classify source_code_key provenance without ever deleting stored values.

    Own title/version evidence is authoritative; an owner relation keeps its
    legacy key as source evidence; a non-owner key without own evidence is
    classified as ``legacy_global`` when it equals the mutable global projection
    and ``unverified`` otherwise.  Runtime identity lookups fail closed for both
    unverified states until real own evidence arrives.
    """
    tables = _table_names(conn)
    if "source_items" not in tables:
        return 0
    si_cols = {row["name"] for row in conn.execute("PRAGMA table_info(source_items)")}
    if not {"source_id", "infohash", "title", "version_title_raw", "source_code_key"} <= si_cols:
        return 0
    _ensure_source_item_evidence_columns(conn)
    t_cols = {row["name"] for row in conn.execute("PRAGMA table_info(torrents)")} if "torrents" in tables else set()
    if {"source_id", "code_key"} <= t_cols:
        sql = """SELECT si.source_id, si.infohash, si.title, si.version_title_raw,
                        si.source_code_key, si.source_code_state, si.category_evidence,
                        t.source_id AS global_source_id, t.code_key AS global_code_key
                   FROM source_items si LEFT JOIN torrents t ON t.infohash = si.infohash"""
    else:
        sql = """SELECT si.source_id, si.infohash, si.title, si.version_title_raw,
                        si.source_code_key, si.source_code_state, si.category_evidence,
                        NULL AS global_source_id, NULL AS global_code_key
                   FROM source_items si"""
    rows = conn.execute(sql).fetchall()
    updates: list[tuple[Any, ...]] = []
    for row in rows:
        own = _sql_parse_code_key(row["version_title_raw"]) or _sql_parse_code_key(row["title"])
        key = str(row["source_code_key"] or "").strip()
        collector = str(row["category_evidence"] or "").strip() == "source"
        if own and own == _sql_source_code_key(key, row["version_title_raw"], row["title"]):
            state: str | None = "own"
        elif not key:
            state = None
        elif collector:
            # A real collector upsert wrote both the source-local code and its
            # own category observation (or an explicit category field set).
            # Trust its title-less key even for non-owner relations; this also
            # repairs rows downgraded by the previous guard.
            state = "source"
        else:
            # Legacy/global-backfilled or otherwise unproven key: preserve the
            # stored value but keep it fail-closed.
            global_key = _sql_code_key(row["global_code_key"])
            state = ("legacy_global"
                     if global_key and _sql_code_key(key) == global_key
                     else "unverified")
        if state != row["source_code_state"]:
            updates.append((state, int(row["source_id"]), str(row["infohash"])))
    if updates:
        conn.executemany(
            "UPDATE source_items SET source_code_state=? WHERE source_id=? AND infohash=?",
            updates,
        )
    return len(updates)


def _migrate_source_items_metadata_v1(conn: sqlite3.Connection) -> None:
    """Compatibility wrapper: run the safe, idempotent metadata repair."""
    _repair_source_items_metadata(conn)


def _migrate_source_items_metadata_v2(conn: sqlite3.Connection) -> None:
    """One-time correction for v1's global category/scope backfill (idempotent)."""
    tables = _table_names(conn)
    if not {"settings", "source_items"} <= tables:
        return
    marker = conn.execute(
        "SELECT 1 FROM settings WHERE key='migration.source_items_metadata_v2'"
    ).fetchone()
    if marker:
        return
    repaired = _repair_source_items_metadata(conn)
    conn.execute(
        "INSERT OR REPLACE INTO settings(key, value, updated_at) VALUES(?,?,?)",
        ("migration.source_items_metadata_v2", str(repaired), int(time.time())),
    )


def _migrate_source_items_legacy_global_code_v1(conn: sqlite3.Connection) -> None:
    """Compatibility wrapper: classify legacy source_code_key without deleting it."""
    _repair_source_code_states(conn)


def _migrate_source_items_source_code_v2(conn: sqlite3.Connection) -> None:
    """One-time idempotent classification of legacy source_code_key provenance."""
    tables = _table_names(conn)
    if not {"settings", "source_items"} <= tables:
        return
    marker = conn.execute(
        "SELECT 1 FROM settings WHERE key='migration.source_items_source_code_v2'"
    ).fetchone()
    if marker:
        return
    repaired = _repair_source_code_states(conn)
    conn.execute(
        "INSERT OR REPLACE INTO settings(key, value, updated_at) VALUES(?,?,?)",
        ("migration.source_items_source_code_v2", str(repaired), int(time.time())),
    )


def _migrate_source_items_evidence_v3(conn: sqlite3.Connection) -> None:
    """Correct v2 databases that trusted legacy colliding source_code_key values.

    Rows created by a real collector carry ``category_evidence='source'`` and
    keep their trusted ``source_code_state='source'``; legacy rows without own
    title evidence are demoted and their derived ``site_codes`` category is
    cleared.  Reliable collector fields and all stored keys are preserved.
    """
    tables = _table_names(conn)
    if not {"settings", "source_items"} <= tables:
        return
    marker = conn.execute(
        "SELECT 1 FROM settings WHERE key='migration.source_items_evidence_v3'"
    ).fetchone()
    if marker:
        return
    _ensure_source_item_evidence_columns(conn)
    meta_repaired = _repair_source_items_metadata(conn)
    state_repaired = _repair_source_code_states(conn)
    conn.execute(
        "INSERT OR REPLACE INTO settings(key, value, updated_at) VALUES(?,?,?)",
        ("migration.source_items_evidence_v3",
         json.dumps({"metadata": meta_repaired, "states": state_repaired}),
         int(time.time())),
    )


PREFIXED_DATE = re.compile(r"(?=.{1,24}$)[A-Z]+[0-9]{6}[-_]?[0-9]{2,3}", re.ASCII | re.I)
_DATE_PART = re.compile(r"(?<![0-9])[0-9]{6}[-_]+[0-9]{2,3}(?![0-9])")
_COMPACT_DATE = re.compile(r"[0-9]{8,9}[-_]*[A-Za-z0-9]{2,7}")
_SPACED_STUDIO = re.compile(
    r"(?<![A-Za-z0-9_-])([0-9]{6}[-_]+[0-9]{2,3}) +([A-Za-z0-9]{2,7}(?:[-_]+[A-Za-z0-9]+)*)(?![A-Za-z0-9_-])"
)
_WORD_WITH_SUFFIX = re.compile(r" [A-Za-z0-9]{2,7}[-_]")
_SOURCE_TOKEN = re.compile(r"[A-Za-z0-9_-]+")
_SPLIT_SERIAL = re.compile(r"[-_][0-9]{2,5}[-_]+[0-9]")
_SIX_DIGITS = re.compile(r"[0-9](?:[-_]*[0-9]){5}")


def _without_date_tags(token: str) -> str:
    """Strip bounded title metadata only, never separators from a stored key."""
    parts = re.split(r"([-_]+)", token)
    while len(parts) >= 3 and is_date_tag(parts[-1]):
        del parts[-2:]
    return "".join(parts)


@lru_cache(maxsize=65536)
def source_lookup_key(value: Any) -> str:
    """Normalize a complete key exactly as the alias resolver does.

    A title parser can extract a *different* key from a valid alias, e.g.
    EX-121626-001 -> 121626001. Only fall back for keys normalize_query
    doesn't recognize, such as a standalone date or a short AB-12.
    """
    text = str(value or "").strip()
    if not text:
        return ""
    key = normalize_query(text)
    if key:
        return key
    if re.fullmatch(r"[0-9]{8,9}", text):
        return text
    parsed = _source_title_code(text)
    if parsed and re.sub(r"[\s_-]", "", text).upper() == parsed[0].replace("-", ""):
        return parsed[1]
    return ""


# SQL joins over stored display keys must use the same complete identity.
_sql_code_key = source_lookup_key


@lru_cache(maxsize=65536)
def _source_title_code(value: Any) -> tuple[str, str] | None:
    """An embedded date is not independent title evidence for a stored key."""
    text = str(value or "").strip()
    if not text:
        return None
    parsed = parse_code(text)
    if parsed and parsed[0][0].isdigit() and _DATE_PART.match(parsed[0]):
        match = _DATE_PART.search(text)
        if match:
            # A leading separator by itself does not turn a standalone date
            # into an embedded one. Look behind the whole separator run.
            before = text[:match.start()].rstrip("-_")
            if before and _SOURCE_TOKEN.fullmatch(before[-1]):
                return None
            if _DATE_PART.search(text, match.end()):
                normalized = date_title_tokens(text)
                for field in _SOURCE_TOKEN.finditer(normalized):
                    token = field[0]
                    if _DATE_PART.search(token) and (
                        not date_title_boundary(normalized, field.end())
                        or not _DATE_PART.match(token.lstrip("-_"))
                        or parse_code(token) != parsed
                    ):
                        return None
    elif parsed and _SPLIT_SERIAL.search(text):
        # A separator inside the digits can make the title parser stop at
        # EX-121 in EX-121-626-001. Require the full stored key below.
        for token in _SOURCE_TOKEN.findall(date_title_tokens(text)):
            norm = normalize_query(_without_date_tags(token))
            if norm and norm != parsed[1] and PREFIXED_DATE.fullmatch(norm) and parse_code(token) == parsed:
                return None
    return parsed


@lru_cache(maxsize=65536)
def _sql_parse_code_key(value: Any) -> str:
    """Strict title/version code extraction (no whole-string fuzzy fallback)."""
    parsed = _source_title_code(value)
    return parsed[1] if parsed else ""


def _source_own_code_sql(si_alias: str) -> str:
    """SQL expression for strict own title/version code extraction."""
    return (
        f"COALESCE(NULLIF(suk_parse_code_key({si_alias}.version_title_raw), ''),"
        f" NULLIF(suk_parse_code_key({si_alias}.title), ''))"
    )


def _source_key_unproven_global_sql(si_alias: str, t_alias: str) -> str:
    """A stored source_code_key is trusted only when it came from this source:
    either own title/version evidence exists or the collector marked the
    relation with source_code_state in ('own','source').  Legacy/global-copied
    keys without that provenance stay fail-closed even for the owner relation."""
    own = _source_own_code_sql(si_alias)
    return (
        f"(COALESCE({si_alias}.source_code_key,'')<>'' "
        f"AND COALESCE({si_alias}.source_code_state,'') NOT IN ('own','source') "
        f"AND {own} IS NOT suk_source_code_key({si_alias}.source_code_key,"
        f" {si_alias}.version_title_raw, {si_alias}.title))"
    )


def source_identity_sql(si_alias: str = "si", t_alias: str = "t") -> str:
    """SQL source-local normalized identity only (never global torrents.code_key).

    Own title/version evidence wins; an existing per-source source_code_key is
    the only fallback when it is not an unproven non-owner global copy.
    Unproven relations stay NULL/unknown.
    """
    unproven = _source_key_unproven_global_sql(si_alias, t_alias)
    return (
        f"CASE WHEN {unproven} THEN NULL ELSE "
        f"NULLIF(suk_source_code_key({si_alias}.source_code_key,"
        f" {si_alias}.version_title_raw, {si_alias}.title), '') END"
    )


def source_display_sql(si_alias: str = "si", t_alias: str = "t") -> str:
    """SQL source-local display identity only (no global key inference)."""
    unproven = _source_key_unproven_global_sql(si_alias, t_alias)
    return (
        f"CASE WHEN {unproven} THEN NULL ELSE "
        f"NULLIF(suk_source_code_display({si_alias}.source_code_key,"
        f" {si_alias}.version_title_raw, {si_alias}.title), '') END"
    )


def source_key_unproven(source_code_key: Any, version_title_raw: Any, title: Any,
                        *, is_non_owner: bool = False,
                        source_code_state: Any = None) -> bool:
    """Python mirror of the runtime fail-closed source key guard."""
    if not str(source_code_key or "").strip() or str(source_code_state or "").strip() in ("own", "source"):
        return False
    own = _sql_parse_code_key(version_title_raw) or _sql_parse_code_key(title)
    # A bare date parsed from a spaced display cannot prove a legacy prefix.
    return not own or own != _sql_source_code_key(source_code_key, version_title_raw, title)


def source_identity_value(source_code_key: Any, version_title_raw: Any, title: Any,
                          *, is_non_owner: bool = False,
                          source_code_state: Any = None) -> str:
    if source_key_unproven(source_code_key, version_title_raw, title,
                           is_non_owner=is_non_owner,
                           source_code_state=source_code_state):
        return ""
    return _sql_source_code_key(source_code_key, version_title_raw, title)


def source_display_value(source_code_key: Any, version_title_raw: Any, title: Any,
                         *, is_non_owner: bool = False,
                         source_code_state: Any = None) -> str:
    if source_key_unproven(source_code_key, version_title_raw, title,
                           is_non_owner=is_non_owner,
                           source_code_state=source_code_state):
        return ""
    return _sql_source_code_display(source_code_key, version_title_raw, title)


def source_detail_url_value(
    conn: sqlite3.Connection, *, url: Any, source_code_key: Any,
    version_title_raw: Any, title: Any, source_code_state: Any = None,
) -> str:
    """Return a usable source-local detail URL only with verifiable evidence.

    A stored URL is usable only when the relation has a verified source-local
    identity and the URL is not known to be another work's rating/detail page.
    """
    raw = str(url or "").strip()
    if not raw:
        return ""
    ident = source_identity_value(
        source_code_key, version_title_raw, title,
        source_code_state=source_code_state,
    )
    if not ident:
        return ""
    try:
        own = conn.execute(
            "SELECT 1 FROM code_ratings WHERE url=? "
            "AND COALESCE(suk_code_key(code_key),'')=? LIMIT 1",
            (raw, ident),
        ).fetchone()
        other = conn.execute(
            "SELECT 1 FROM code_ratings WHERE url=? "
            "AND COALESCE(suk_code_key(code_key),'')<>'' "
            "AND suk_code_key(code_key)<>? LIMIT 1",
            (raw, ident),
        ).fetchone()
    except sqlite3.OperationalError:
        return raw
    if other is not None and own is None:
        return ""
    return raw


JD_SCOPES = _JD_SCOPES


def canonical_source_category(
    *,
    javdb: bool,
    site_category_id: Any = None,
    site_category_name: Any = None,
    si_category_id: Any = None,
    si_category_name: Any = None,
    si_source_scope: Any = None,
    category_evidence: Any = None,
) -> tuple[str | None, str | None, str | None]:
    """Single canonical category/name/scope rule shared by feed, facets, detail."""
    reliable = bool(str(category_evidence or "").strip())
    si_cat_id = str(si_category_id or "").strip() if reliable else ""
    si_cat_name = str(si_category_name or "").strip() if reliable else ""
    si_scope = str(si_source_scope or "").strip() if reliable else ""
    site_cat_id = str(site_category_id or "").strip() if javdb else ""
    site_cat_name = str(site_category_name or "").strip() if javdb else ""
    if javdb:
        cat_id = site_cat_id or si_cat_id
        cat_name = site_cat_name or si_cat_name
        if site_cat_id in _JD_SCOPES:
            scope = site_cat_id
        elif si_scope in _JD_SCOPES:
            scope = si_scope
        elif si_cat_id in _JD_SCOPES:
            scope = si_cat_id
        else:
            scope = ""
    else:
        cat_id = si_cat_id
        cat_name = si_cat_name
        scope = si_scope
    return cat_id or None, cat_name or None, scope or None


def _category_evidence_trusted_sql(si_alias: str) -> str:
    """Category evidence is usable only when its source relation is reliable.

    ``category_evidence='source'`` is direct collector evidence.  Derived
    ``site_codes`` evidence requires either own title evidence or a trusted
    collector source_code_state so a legacy collision cannot borrow another
    work's category.
    """
    own = _source_own_code_sql(si_alias)
    return (
        f"(COALESCE({si_alias}.category_evidence,'')<>'' AND ("
        f"COALESCE({si_alias}.category_evidence,'')<>'site_codes' OR "
        f"COALESCE({si_alias}.source_code_state,'') IN ('own','source') OR "
        f"{own} IS NOT NULL))"
    )


def source_category_id_sql(si_alias: str = "si", sc_alias: str | None = None,
                           *, javdb: bool = False) -> str:
    trusted = _category_evidence_trusted_sql(si_alias)
    si_cat = (
        f"CASE WHEN {trusted} "
        f"THEN NULLIF({si_alias}.category_id,'') ELSE NULL END"
    )
    if javdb and sc_alias:
        return f"COALESCE(NULLIF({sc_alias}.category_id,''), {si_cat})"
    return f"({si_cat})"


def source_category_name_sql(si_alias: str = "si", sc_alias: str | None = None,
                             *, javdb: bool = False) -> str:
    trusted = _category_evidence_trusted_sql(si_alias)
    si_name = (
        f"CASE WHEN {trusted} "
        f"THEN NULLIF({si_alias}.category_name,'') ELSE NULL END"
    )
    if javdb and sc_alias:
        return f"COALESCE(NULLIF({sc_alias}.category_name,''), {si_name})"
    return f"({si_name})"


def source_scope_sql(si_alias: str = "si", sc_alias: str | None = None,
                     *, javdb: bool = False) -> str:
    scopes = "(" + ",".join("'" + s + "'" for s in _JD_SCOPES) + ")"
    trusted = _category_evidence_trusted_sql(si_alias)
    si_scope = (
        f"CASE WHEN {trusted} "
        f"THEN NULLIF({si_alias}.source_scope,'') ELSE NULL END"
    )
    si_cat = (
        f"CASE WHEN {trusted} "
        f"THEN NULLIF({si_alias}.category_id,'') ELSE NULL END"
    )
    if javdb and sc_alias:
        site = f"NULLIF({sc_alias}.category_id,'')"
        return (
            f"(CASE WHEN {site} IN {scopes} THEN {site}"
            f" WHEN {si_scope} IN {scopes} THEN {si_scope}"
            f" WHEN {si_cat} IN {scopes} THEN {si_cat} ELSE NULL END)"
        )
    if javdb:
        return (
            f"(CASE WHEN {si_scope} IN {scopes} THEN {si_scope}"
            f" WHEN {si_cat} IN {scopes} THEN {si_cat} ELSE NULL END)"
        )
    return f"({si_scope})"


@lru_cache(maxsize=65536)
def _source_codes(key: Any, version: Any, title: Any) -> tuple[str, str]:
    """Keep display and normalized identity on the same source evidence.

    A real version/title code wins. A date embedded in EX877885-123 can
    corroborate a trusted full source key, but cannot supply a missing prefix
    or prove a different key with the same suffix. The provenance guard is
    shared by the SQL and Python callers.
    """
    raw = str(key or "").strip()
    for text in (version,) if version == title else (version, title):
        own = _source_title_code(text)
        if own and raw == own[0] and not own[1].isdigit():
            return own
        if own and own[1].isdigit() and raw in own:
            # Avoid re-tokenizing every matching title during a cold scan.
            # Only a separated studio with attached tags can still conflict.
            if not _WORD_WITH_SUFFIX.search(text):
                return raw, own[1]
        if text and (not own or own[1].isdigit()):
            text = date_title_tokens(text)
        if own and own[1].isdigit() and (studio := _SPACED_STUDIO.search(text)):
            # A space is not independent proof of a studio. Accept it only
            # when the complete source key corroborates the title.
            if not date_title_boundary(text, studio.end()):
                return "", ""
            word = _without_date_tags(studio[2])
            if not is_date_tag(word) and re.fullmatch(r"[A-Za-z0-9]{2,7}", word):
                candidate = parse_code(f"{studio[1]}-{word}")
                if candidate and candidate[1] == source_lookup_key(raw):
                    return raw, candidate[1]
                if word != studio[2]:
                    return "", ""
        # Prefix corroboration below operates on whole tokens. Remove only
        # trailing quality/format fields, so EX...-1080P can match EX... but
        # neither EX...-CARIB nor a longer serial can prove it.
        if text and (not own or own[1].isdigit()) and _SIX_DIGITS.search(text):
            text = _SOURCE_TOKEN.sub(
                lambda m: _without_date_tags(m[0]) if _SIX_DIGITS.search(m[0]) else m[0], text,
            )
        # Join spaces only in a complete, bounded spelling of the stored key.
        # A title can spell EX121626001 as EX 121626-001 independently of
        # the stored separators. Never prepend arbitrary words to dates.
        if text and " " in text and (own or " " in raw):
            norm = normalize_query(raw)
            if norm and PREFIXED_DATE.fullmatch(norm) and (not own or own[1] != norm):
                pattern = r"(?<![A-Za-z0-9_-])[-_]*" + r"[-_ ]*".join(norm) + r"[-_]*(?![A-Za-z0-9_-])"
                text = re.sub(pattern, norm, text, flags=re.ASCII | re.I)
                own = _source_title_code(text)
        if own:
            stored = source_lookup_key(raw)
            if raw and stored != own[1] and _DATE_PART.match(own[0]):
                # A conflicting studio or a legacy truncated date cannot be
                # repaired by guessing. This also guards startup key repair.
                if not own[1].isdigit() or re.match(r"[0-9]{8}", stored):
                    return "", ""
                if PREFIXED_DATE.fullmatch(stored) and re.search(r"[A-Za-z]+ +[0-9]{6}[-_]", text):
                    return "", ""
            return (raw if raw and stored == own[1] else own[0]), own[1]
        if not text or not _SIX_DIGITS.search(text):
            continue
        matched = False
        for field in _SOURCE_TOKEN.finditer(text):
            token = field[0]
            norm = normalize_query(token)
            if norm and PREFIXED_DATE.fullmatch(norm):
                if norm != normalize_query(raw) or not date_title_boundary(text, field.end()):
                    return "", ""
                matched = True
            elif _COMPACT_DATE.fullmatch(token) and not token.isdigit():
                if norm != source_lookup_key(raw) or not date_title_boundary(text, field.end()):
                    return "", ""
                matched = True
            elif _DATE_PART.search(token):
                return "", ""
        if matched:
            return raw, source_lookup_key(raw)
    return raw, source_lookup_key(raw) or raw.upper()


@lru_cache(maxsize=65536)
def _sql_source_code_display(source_code_key: Any, version_title_raw: Any, title: Any) -> str:
    return _source_codes(source_code_key, version_title_raw, title)[0]


@lru_cache(maxsize=65536)
def _sql_source_code_key(source_code_key: Any, version_title_raw: Any, title: Any) -> str:
    return _source_codes(source_code_key, version_title_raw, title)[1]


def _work_release_at_value(release_at: Any, release_date: Any) -> int:
    try:
        value = int(release_at or 0)
        if value > 0:
            return value
    except (TypeError, ValueError):
        pass
    parsed = _parse_javbus_share_raw(release_date)
    if parsed and parsed[0] > 0:
        return int(parsed[0])
    return 0


def _migrate_javbus_work_release_at(conn: sqlite3.Connection) -> dict[str, int]:
    """Idempotently backfill source-scoped release dates from JavBus works.

    Only explicit ``source_works -> source_work_versions -> source_items`` links
    in the same source are considered, and the source-local item identity must
    match the work key's normalized identity.  Existing positive
    ``site_codes.release_at`` values are preserved.  Conflicting release dates
    for one source + normalized code are skipped rather than guessed.  The
    backfill writes only ``site_codes.release_at``; new rows are release-only
    (no rank, no sample time) and existing rank/first_at columns are untouched.
    """
    tables = {
        row["name"]
        for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")
    }
    required = {"source_works", "source_work_versions", "source_items",
                "site_codes", "sources"}
    if not required <= tables:
        return {"inserted": 0, "updated": 0, "skipped": 0}
    sc_cols = {row["name"] for row in conn.execute("PRAGMA table_info(site_codes)")}
    if "release_at" not in sc_cols:
        return {"inserted": 0, "updated": 0, "skipped": 0}

    rows = conn.execute(
        """SELECT sw.source_id, sw.work_key, sw.release_at, sw.release_date,
                  sw.observed_at, sw.updated_at,
                  swv.infohash, si.source_id AS item_source_id,
                  si.source_code_key, si.version_title_raw, si.title,
                  si.first_at AS item_first_at
             FROM source_works sw
             JOIN sources s ON s.id = sw.source_id AND s.kind = 'javbus'
             JOIN source_work_versions swv
               ON swv.source_id = sw.source_id AND swv.work_key = sw.work_key
             LEFT JOIN source_items si
               ON si.source_id = sw.source_id AND si.infohash = swv.infohash
            ORDER BY sw.source_id, sw.work_key, swv.infohash"""
    ).fetchall()

    works: dict[tuple[int, str], dict[str, Any]] = {}
    for row in rows:
        sid = int(row["source_id"])
        work_key = str(row["work_key"] or "").strip()
        if not work_key:
            continue
        release_at = _work_release_at_value(row["release_at"], row["release_date"])
        if release_at <= 0:
            continue
        key = (sid, work_key)
        work = works.get(key)
        if work is None:
            norm = _sql_code_key(work_key)
            work = {
                "norm": norm,
                "release_at": release_at,
                "valid": bool(norm),
                "first_at": 0,
                "observed_at": int(row["observed_at"] or 0),
                "updated_at": int(row["updated_at"] or 0),
            }
            works[key] = work
        if not work["valid"]:
            continue
        if row["item_source_id"] is None:
            work["valid"] = False
            continue
        item_norm = _sql_source_code_key(
            row["source_code_key"], row["version_title_raw"], row["title"]
        )
        if not item_norm or item_norm != work["norm"]:
            work["valid"] = False
            continue
        first_at = int(row["item_first_at"] or 0)
        if first_at > 0:
            work["first_at"] = (
                first_at if work["first_at"] <= 0 else min(work["first_at"], first_at)
            )

    candidates: dict[tuple[int, str], dict[str, Any]] = {}
    for (sid, _work_key), work in works.items():
        if not work["valid"]:
            continue
        ckey = (sid, work["norm"])
        cand = candidates.get(ckey)
        if cand is None:
            cand = {
                "release_at": set(),
                "first_at": 0,
                "observed_at": work["observed_at"],
                "updated_at": work["updated_at"],
            }
            candidates[ckey] = cand
        cand["release_at"].add(int(work["release_at"]))
        if work["first_at"] > 0:
            cand["first_at"] = (
                work["first_at"] if cand["first_at"] <= 0
                else min(cand["first_at"], work["first_at"])
            )
        cand["observed_at"] = max(cand["observed_at"], int(work["observed_at"] or 0))
        cand["updated_at"] = max(cand["updated_at"], int(work["updated_at"] or 0))

    existing: dict[int, list[tuple[str, int]]] = {}
    for row in conn.execute("SELECT source_id, code_key, release_at FROM site_codes"):
        sid = int(row["source_id"])
        existing.setdefault(sid, []).append(
            (str(row["code_key"] or ""), int(row["release_at"] or 0))
        )

    inserted = updated = skipped = 0
    for (sid, norm), cand in sorted(candidates.items()):
        dates = cand["release_at"]
        if len(dates) != 1:
            skipped += 1
            continue
        release_at = next(iter(dates))
        rows_for = [
            (code_key, rel)
            for code_key, rel in existing.get(sid, [])
            if _sql_code_key(code_key) == norm
        ]
        # An existing positive release date is authoritative and never replaced.
        if any(rel > 0 for _code_key, rel in rows_for):
            continue
        if rows_for:
            for code_key, _rel in rows_for:
                cur = conn.execute(
                    """UPDATE site_codes SET release_at=?
                        WHERE source_id=? AND code_key=?
                          AND COALESCE(release_at,0)<=0""",
                    (release_at, sid, code_key),
                )
                updated += cur.rowcount
        else:
            first_at = (
                cand["first_at"] or cand["observed_at"] or cand["updated_at"] or 0
            )
            conn.execute(
                """INSERT INTO site_codes
                   (code_key, source_id, site_rank, site_rank_at,
                    site_rank_current, first_at, release_at)
                   VALUES (?,?,NULL,NULL,0,?,?)""",
                (norm, sid, int(first_at), int(release_at)),
            )
            inserted += 1
    return {"inserted": inserted, "updated": updated, "skipped": skipped}


def connect() -> sqlite3.Connection:
    conn = sqlite3.connect(config.DB_PATH, timeout=30.0)
    conn.row_factory = sqlite3.Row
    conn.create_function("suk_title_hash", 1, _sql_title_hash, deterministic=True)
    conn.create_function("suk_code_key", 1, _sql_code_key, deterministic=True)
    conn.create_function("suk_parse_code_key", 1, _sql_parse_code_key, deterministic=True)
    conn.create_function("suk_source_code_key", 3, _sql_source_code_key, deterministic=True)
    conn.create_function("suk_source_code_display", 3, _sql_source_code_display, deterministic=True)
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA synchronous=NORMAL")
    conn.execute("PRAGMA busy_timeout=30000")
    # SQLite 默认页缓存只有 2MB，列表查询里的临时 B-TREE / 慢路径会反复读盘。
    # 32MB 是上限不是预分配；本机实测 min_size 慢路径 33.0ms→25.7ms。
    conn.execute(f"PRAGMA cache_size=-{int(config.SQLITE_CACHE_MB) * 1024}")
    return conn


_ATOMIC_CONN: ContextVar[sqlite3.Connection | None] = ContextVar("suk_atomic_conn", default=None)
_SNAPSHOT_CONN: ContextVar[sqlite3.Connection | None] = ContextVar("suk_snapshot_conn", default=None)
_SNAPSHOT_TASK: ContextVar[int | None] = ContextVar("suk_snapshot_task", default=None)
_SNAPSHOT_META: ContextVar[dict[str, Any] | None] = ContextVar("suk_snapshot_meta", default=None)


def _current_task_id() -> int | None:
    """Identify the asyncio task so a child task never reuses a parent snapshot."""
    try:
        task = asyncio.current_task()
    except RuntimeError:
        return None
    return id(task) if task is not None else None


@contextmanager
def atomic() -> Iterator[sqlite3.Connection]:
    """One real SQLite transaction across helper calls that each use session().

    Nested session() calls join this connection and do not commit early. Used so a
    batch of torrents + source relations + detail success lands atomically; a failure
    leaves the previous state and detail_state retryable.
    """
    outer = _ATOMIC_CONN.get()
    if outer is not None:
        yield outer
        return
    if _SNAPSHOT_CONN.get() is not None and _SNAPSHOT_TASK.get() == _current_task_id():
        raise RuntimeError("atomic() cannot run inside a read snapshot")
    conn = connect()
    token = _ATOMIC_CONN.set(conn)
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        _ATOMIC_CONN.reset(token)
        conn.close()


@contextmanager
def session() -> Iterator[sqlite3.Connection]:
    outer = _ATOMIC_CONN.get()
    if outer is not None:
        # Join the outer atomic transaction; commit/rollback belongs to atomic().
        yield outer
        return
    snap = _SNAPSHOT_CONN.get()
    if snap is not None and _SNAPSHOT_TASK.get() == _current_task_id():
        # Read-only callers join the snapshot; writes fail through query_only.
        yield snap
        return
    conn = connect()
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


@contextmanager
def read_snapshot() -> Iterator[sqlite3.Connection]:
    """Explicit read transaction for multi-query views.

    Unlike atomic()/session(), a pure SELECT does not start a SQLite transaction
    by itself. This opens BEGIN before the first read so every SELECT in the block
    observes one snapshot, even if another connection commits concurrently. The
    connection is query_only: accidental writes fail instead of silently leaving
    the snapshot. Nested calls in the same asyncio task share the transaction;
    a child task gets its own connection because ContextVar copies are not locks.
    """
    outer = _ATOMIC_CONN.get()
    if outer is not None:
        raise RuntimeError("read_snapshot() cannot run inside a write transaction")
    task = _current_task_id()
    current = _SNAPSHOT_CONN.get()
    if current is not None and _SNAPSHOT_TASK.get() == task:
        yield current
        return
    conn = connect()
    try:
        conn.execute("PRAGMA query_only=ON")
        conn.execute("BEGIN")
        # Establish the snapshot before the caller's first query.
        conn.execute("SELECT 1").fetchone()
        data_version = int(conn.execute("PRAGMA data_version").fetchone()[0])
    except Exception:
        conn.close()
        raise
    token = _SNAPSHOT_CONN.set(conn)
    token_task = _SNAPSHOT_TASK.set(task)
    token_meta = _SNAPSHOT_META.set({"as_of": int(time.time()), "data_version": data_version})
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        _SNAPSHOT_CONN.reset(token)
        _SNAPSHOT_TASK.reset(token_task)
        _SNAPSHOT_META.reset(token_meta)
        try:
            conn.execute("PRAGMA query_only=OFF")
        except sqlite3.Error:
            pass
        conn.close()


def snapshot_info(conn: sqlite3.Connection) -> dict[str, Any]:
    """Consistency metadata captured when this snapshot was opened."""
    meta = _SNAPSHOT_META.get()
    if meta is not None and _SNAPSHOT_TASK.get() == _current_task_id():
        return dict(meta)
    try:
        data_version = int(conn.execute("PRAGMA data_version").fetchone()[0])
    except sqlite3.Error:
        data_version = 0
    return {"as_of": int(time.time()), "data_version": data_version}


# FTS5 的 trigram 分词器要 SQLite 3.34+ 且编译了 FTS5；拿不到就退回 LIKE。
FTS_ENABLED = False


def _migrate_cover_paths(conn: sqlite3.Connection) -> None:
    """把历史封面路径从绝对路径改成文件名（幂等）。"""
    rows = conn.execute(
        "SELECT infohash, cover_path FROM torrents WHERE cover_path LIKE '/%'"
    ).fetchall()
    for row in rows:
        conn.execute(
            "UPDATE torrents SET cover_path=? WHERE infohash=?",
            (os.path.basename(row["cover_path"]), row["infohash"]),
        )
    if rows:
        conn.commit()


FTS_VERSION_KEY = "fts.v2"


def _fts_columns(conn: sqlite3.Connection) -> set[str]:
    exists = conn.execute(
        "SELECT name FROM sqlite_master WHERE type='table' AND name='torrents_fts'"
    ).fetchone()
    if not exists:
        return set()
    return {row["name"] for row in conn.execute("PRAGMA table_info(torrents_fts)")}


def _setup_fts(conn: sqlite3.Connection) -> None:
    """建 trigram 索引；v1（只有 title）升级到 v2（title + title_zh）时重建。

    trigram 只能匹配 ≥3 个字符的子串，短查询仍走 LIKE（见 repo.list_torrents）。
    """
    global FTS_ENABLED
    cols = _fts_columns(conn)
    if cols and "title_zh" not in cols:
        # FTS5 的 external content 表不能 ALTER，只能整表重建
        for trig in ("torrents_fts_ai", "torrents_fts_ad", "torrents_fts_au"):
            conn.execute(f"DROP TRIGGER IF EXISTS {trig}")
        conn.execute("DROP TABLE IF EXISTS torrents_fts")
    try:
        conn.executescript(FTS_SCHEMA)
    except sqlite3.OperationalError:
        FTS_ENABLED = False
        return
    FTS_ENABLED = True
    done = conn.execute(
        "SELECT value FROM settings WHERE key=?", (FTS_VERSION_KEY,)
    ).fetchone()
    if not done:
        conn.execute("INSERT INTO torrents_fts(torrents_fts) VALUES('rebuild')")
        conn.execute(
            "INSERT INTO settings(key, value, updated_at) VALUES(?, ?, ?) "
            "ON CONFLICT(key) DO NOTHING",
            (FTS_VERSION_KEY, json.dumps("1"), int(time.time())),
        )
        conn.commit()


def _correct_source_item_urls(conn: sqlite3.Connection, ident_expr: str) -> None:
    if not conn.execute(
        """SELECT 1 FROM source_items WHERE url IS NOT NULL
             AND source_id IN (SELECT id FROM sources WHERE kind='javdb') LIMIT 1"""
    ).fetchone():
        return

    # Index the evidence just for this migration. A URL may belong to several
    # works, and different raw keys can normalize to the same identity.
    conn.execute(
        """CREATE TEMP TABLE _rating_urls (
               url TEXT, code_key TEXT, PRIMARY KEY (url, code_key)
           ) WITHOUT ROWID"""
    )
    try:
        conn.execute(
            """INSERT OR IGNORE INTO temp._rating_urls(url, code_key)
               SELECT url, suk_code_key(code_key) FROM code_ratings
               WHERE url IS NOT NULL AND COALESCE(suk_code_key(code_key), '') <> ''"""
        )
        # With no matching identity, any nonempty key proves a different work.
        conn.execute(
            f"""UPDATE source_items SET url = NULL
                 WHERE url IS NOT NULL
                   AND source_id IN (SELECT id FROM sources WHERE kind='javdb')
                   AND {ident_expr} IS NOT NULL
                   AND {ident_expr} <> ''
                   AND EXISTS (SELECT 1 FROM temp._rating_urls r
                                WHERE r.url = source_items.url)
                   AND NOT EXISTS (SELECT 1 FROM temp._rating_urls r
                                    WHERE r.url = source_items.url AND r.code_key = {ident_expr})"""
        )
    finally:
        conn.execute("DROP TABLE temp._rating_urls")


def _migrate(conn: sqlite3.Connection) -> None:
    """轻量迁移：老库缺列就地补，并把番号回填出来。"""
    from .numbering import payload_key as make_payload_key
    conn.create_function("suk_code_key", 1, _sql_code_key, deterministic=True)
    conn.create_function("suk_parse_code_key", 1, _sql_parse_code_key, deterministic=True)
    conn.create_function("suk_source_code_key", 3, _sql_source_code_key, deterministic=True)

    cols = {row["name"] for row in conn.execute("PRAGMA table_info(torrents)")}
    if "code" not in cols:
        conn.execute("ALTER TABLE torrents ADD COLUMN code TEXT")
    if "code_key" not in cols:
        conn.execute("ALTER TABLE torrents ADD COLUMN code_key TEXT")
    if "tags" not in cols:
        conn.execute("ALTER TABLE torrents ADD COLUMN tags TEXT")
    if "maker" not in cols:
        conn.execute("ALTER TABLE torrents ADD COLUMN maker TEXT")
    if "payload_key" not in cols:
        conn.execute("ALTER TABLE torrents ADD COLUMN payload_key TEXT")
    # 同一份文件的去重键（番号 + 体积桶），见 numbering.payload_key
    conn.execute("CREATE INDEX IF NOT EXISTS idx_torrents_payload ON torrents(payload_key)")

    # 「折叠成一张卡」的物化：同番号只留做种最多的一条，其余留给详情弹窗的「版本」。
    # 原来靠窗口函数在查询期算，13907 行每次翻页都要整体排序 → 首屏 1 秒。
    # 改成写入期维护（upsert / set_peers_many 增量重算），查询直接 is_primary=1。
    if "is_primary" not in cols:
        conn.execute("ALTER TABLE torrents ADD COLUMN is_primary INTEGER NOT NULL DEFAULT 1")
    if "primary_key" not in cols:
        conn.execute("ALTER TABLE torrents ADD COLUMN primary_key TEXT")
    # 「最新入库」的排序键：COALESCE(site_rank_at, first_seen, published_at)。
    # 表达式没法走索引，改成真实列，由 upsert / touch_site_ranks 维护。
    if "sort_added" not in cols:
        conn.execute("ALTER TABLE torrents ADD COLUMN sort_added INTEGER")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_torrents_primary_key ON torrents(primary_key)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_torrents_primary ON torrents(is_primary, published_at DESC)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_torrents_primary_seen ON torrents(is_primary, first_seen DESC)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_torrents_added ON torrents(sort_added DESC)")
    # sort_added / primary_key 必须与来源列永远一致：别处（脚本、SQL 手改、测试）
    # 直接 UPDATE site_rank_at / code_key 时也要跟着变，否则排序和折叠会悄悄错位。
    # 触发器只在被监视的列出现时才跑，内部那条 UPDATE 不碰它们，不会递归。
    conn.executescript("""
        CREATE TRIGGER IF NOT EXISTS trg_torrents_sort_added
        AFTER UPDATE OF site_rank_at, first_seen, published_at ON torrents
        BEGIN
            UPDATE torrents
               SET sort_added = COALESCE(NEW.site_rank_at, NEW.first_seen, NEW.published_at)
             WHERE infohash = NEW.infohash;
        END;
        CREATE TRIGGER IF NOT EXISTS trg_torrents_primary_key
        AFTER UPDATE OF code_key ON torrents
        BEGIN
            UPDATE torrents
               SET primary_key = COALESCE(NEW.code_key, 'h:' || NEW.infohash)
             WHERE infohash = NEW.infohash;
        END;
    """)
    if "samples" not in cols:
        conn.execute("ALTER TABLE torrents ADD COLUMN samples TEXT")
    if "meta_at" not in cols:
        conn.execute("ALTER TABLE torrents ADD COLUMN meta_at INTEGER")
    if "viewed_at" not in cols:
        conn.execute("ALTER TABLE torrents ADD COLUMN viewed_at INTEGER")
    if "cover_w" not in cols:
        conn.execute("ALTER TABLE torrents ADD COLUMN cover_w INTEGER")
    if "cover_h" not in cols:
        conn.execute("ALTER TABLE torrents ADD COLUMN cover_h INTEGER")
    if "cover_hash" not in cols:
        conn.execute("ALTER TABLE torrents ADD COLUMN cover_hash TEXT")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_torrents_cover_hash ON torrents(cover_hash)")
    if "peers_at" not in cols:
        conn.execute("ALTER TABLE torrents ADD COLUMN peers_at INTEGER")
    if "source_id" not in cols:
        conn.execute("ALTER TABLE torrents ADD COLUMN source_id INTEGER")
    if "seeders_known" not in cols:
        conn.execute("ALTER TABLE torrents ADD COLUMN seeders_known INTEGER NOT NULL DEFAULT 1")
        # 有界兼容修复：只把从未实测（peers_at IS NULL）且来自 JavDB/JavBus 的
        # 旧占位 0 标为未知；实测过 0、其他来源、非零记录一律不动。
        conn.execute(
            """UPDATE torrents SET seeders_known=0
                WHERE COALESCE(seeders,0)=0 AND COALESCE(leechers,0)=0
                  AND COALESCE(completed,0)=0 AND peers_at IS NULL
                  AND (
                    EXISTS (SELECT 1 FROM sources s
                             WHERE s.id=torrents.source_id AND s.kind IN ('javdb','javbus'))
                    OR EXISTS (SELECT 1 FROM source_items si JOIN sources s ON s.id=si.source_id
                                WHERE si.infohash=torrents.infohash
                                  AND s.kind IN ('javdb','javbus'))
                  )"""
        )
    if "gallery_json" not in cols:
        conn.execute("ALTER TABLE torrents ADD COLUMN gallery_json TEXT")
    if "gallery_status" not in cols:
        conn.execute("ALTER TABLE torrents ADD COLUMN gallery_status TEXT DEFAULT 'idle'")
    if "gallery_at" not in cols:
        conn.execute("ALTER TABLE torrents ADD COLUMN gallery_at INTEGER")
    if "site_rank" not in cols:
        # 番号站列表页的位次（0 = 站点第一页第一条）与抓取到该位次的时间：
        # JavDB 的「最新」是最近更新，不是发行日期，首页要按这个位次还原站点顺序
        conn.execute("ALTER TABLE torrents ADD COLUMN site_rank INTEGER")
    if "site_rank_at" not in cols:
        conn.execute("ALTER TABLE torrents ADD COLUMN site_rank_at INTEGER")
    if "source_posted_at" not in cols:
        conn.execute("ALTER TABLE torrents ADD COLUMN source_posted_at INTEGER")
    for name, ddl in (
        ("torrent_posted_at", "ALTER TABLE torrents ADD COLUMN torrent_posted_at INTEGER"),
        ("source_published_at", "ALTER TABLE torrents ADD COLUMN source_published_at INTEGER"),
        ("version_tags", "ALTER TABLE torrents ADD COLUMN version_tags TEXT"),
        ("time_kind", "ALTER TABLE torrents ADD COLUMN time_kind TEXT"),
        ("time_precision", "ALTER TABLE torrents ADD COLUMN time_precision TEXT"),
        ("time_source", "ALTER TABLE torrents ADD COLUMN time_source TEXT"),
        ("work_title", "ALTER TABLE torrents ADD COLUMN work_title TEXT"),
        ("version_title_raw", "ALTER TABLE torrents ADD COLUMN version_title_raw TEXT"),
        ("quality_evidence", "ALTER TABLE torrents ADD COLUMN quality_evidence TEXT"),
        ("quality_conflict", "ALTER TABLE torrents ADD COLUMN quality_conflict INTEGER NOT NULL DEFAULT 0"),
        ("time_conflict", "ALTER TABLE torrents ADD COLUMN time_conflict INTEGER NOT NULL DEFAULT 0"),
        ("size_raw", "ALTER TABLE torrents ADD COLUMN size_raw TEXT"),
        ("time_raw", "ALTER TABLE torrents ADD COLUMN time_raw TEXT"),
    ):
        if name not in cols:
            conn.execute(ddl)
    conn.execute("CREATE INDEX IF NOT EXISTS idx_torrents_torrent_posted ON torrents(torrent_posted_at DESC)")
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_torrents_posted ON torrents(source_posted_at DESC)"
    )
    # 默认列表：is_primary=1 + 按源站上架时间倒序。没有这条复合索引时
    # SQLite 会先按 source_posted_at 扫再逐行过滤主行，23k 行约 50ms。
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_torrents_primary_posted "
        "ON torrents(is_primary, source_posted_at DESC)"
    )
    si_cols = {r["name"] for r in conn.execute("PRAGMA table_info(source_items)")}
    if "posted_at" not in si_cols:
        conn.execute("ALTER TABLE source_items ADD COLUMN posted_at INTEGER")
    for name, ddl in (
        ("time_kind", "ALTER TABLE source_items ADD COLUMN time_kind TEXT"),
        ("time_precision", "ALTER TABLE source_items ADD COLUMN time_precision TEXT"),
        ("time_source", "ALTER TABLE source_items ADD COLUMN time_source TEXT"),
        ("size_bytes", "ALTER TABLE source_items ADD COLUMN size_bytes INTEGER"),
        ("magnet", "ALTER TABLE source_items ADD COLUMN magnet TEXT"),
        ("version_tags", "ALTER TABLE source_items ADD COLUMN version_tags TEXT"),
        ("work_title", "ALTER TABLE source_items ADD COLUMN work_title TEXT"),
        ("size_conflict", "ALTER TABLE source_items ADD COLUMN size_conflict INTEGER NOT NULL DEFAULT 0"),
        ("version_title_raw", "ALTER TABLE source_items ADD COLUMN version_title_raw TEXT"),
        ("quality_evidence", "ALTER TABLE source_items ADD COLUMN quality_evidence TEXT"),
        ("quality_conflict", "ALTER TABLE source_items ADD COLUMN quality_conflict INTEGER NOT NULL DEFAULT 0"),
        ("time_conflict", "ALTER TABLE source_items ADD COLUMN time_conflict INTEGER NOT NULL DEFAULT 0"),
        ("size_raw", "ALTER TABLE source_items ADD COLUMN size_raw TEXT"),
        ("time_raw", "ALTER TABLE source_items ADD COLUMN time_raw TEXT"),
        ("source_code_key", "ALTER TABLE source_items ADD COLUMN source_code_key TEXT"),
        ("magnet_id", "ALTER TABLE source_items ADD COLUMN magnet_id TEXT"),
        ("is_hd", "ALTER TABLE source_items ADD COLUMN is_hd INTEGER"),
        ("has_subtitle", "ALTER TABLE source_items ADD COLUMN has_subtitle INTEGER"),
        ("tags", "ALTER TABLE source_items ADD COLUMN tags TEXT"),
        ("maker", "ALTER TABLE source_items ADD COLUMN maker TEXT"),
        ("category_id", "ALTER TABLE source_items ADD COLUMN category_id TEXT"),
        ("category_name", "ALTER TABLE source_items ADD COLUMN category_name TEXT"),
        ("source_scope", "ALTER TABLE source_items ADD COLUMN source_scope TEXT"),
        # Per-field observation/provenance state: NULL = never observed/legacy
        # unknown; 0 = explicitly observed empty/cleared; 1 = observed non-empty.
        ("tags_state", "ALTER TABLE source_items ADD COLUMN tags_state INTEGER"),
        ("maker_state", "ALTER TABLE source_items ADD COLUMN maker_state INTEGER"),
        ("category_evidence", "ALTER TABLE source_items ADD COLUMN category_evidence TEXT"),
        ("source_code_state", "ALTER TABLE source_items ADD COLUMN source_code_state TEXT"),
        ("meta_at", "ALTER TABLE source_items ADD COLUMN meta_at INTEGER"),
    ):
        if name not in si_cols:
            conn.execute(ddl)
    # Persistent expression indexes depend on Python UDFs that older images
    # do not register; any write from an older connection would fail.  Drop
    # them from migrated copies and rely only on ordinary indexes.
    conn.execute("DROP INDEX IF EXISTS idx_si_source_code_norm")
    conn.execute("DROP INDEX IF EXISTS idx_sc_source_norm")
    # Backfill/repair the source-local code key.  Only this source's own stored
    # title/version text is admissible evidence: torrents.code_key and
    # torrents.title are global and may have been overwritten by another source
    # sharing the same infohash, so they must never supply this identity.
    # - empty key + own evidence -> store own displayed form (e.g. START-679)
    # - non-empty key conflicting with own evidence -> suspicious (older global
    #   fallback); repair from own evidence
    # - non-empty key without own evidence -> leave verbatim (legacy hyphen keys
    #   and real adapter keys whose upstream title lacks a code)
    for row in conn.execute(
        """SELECT si.source_id, si.infohash, si.source_code_key,
                  si.version_title_raw, si.title
             FROM source_items si
            WHERE COALESCE(si.source_code_key,'')=''
               OR (
                 COALESCE(NULLIF(suk_parse_code_key(si.version_title_raw), ''),
                          NULLIF(suk_parse_code_key(si.title), '')) IS NOT NULL
                 AND suk_code_key(si.source_code_key) <>
                     COALESCE(NULLIF(suk_parse_code_key(si.version_title_raw), ''),
                              NULLIF(suk_parse_code_key(si.title), ''))
               )"""
    ).fetchall():
        existing = str(row["source_code_key"] or "").strip()
        parsed = _source_title_code(row["version_title_raw"]) or _source_title_code(row["title"])
        key = parsed[0] if parsed else ""
        # A partial date parse or a conflicting lower-priority title cannot
        # justify rewriting a stored source key on the next startup.
        if not key or _sql_source_code_display(existing, row["version_title_raw"], row["title"]) != key:
            continue
        if not existing or _sql_code_key(existing) != parsed[1]:
            conn.execute(
                "UPDATE source_items SET source_code_key=? WHERE source_id=? AND infohash=?",
                (key, row["source_id"], row["infohash"]),
            )
    _migrate_javbus_size_evidence(conn)
    _migrate_javbus_evidence_v1(conn)
    _migrate_javbus_workmeta_v1(conn)
    _migrate_javbus_workmeta_v2(conn)
    ds_cols = {r["name"] for r in conn.execute("PRAGMA table_info(detail_state)")}
    for name, ddl in (
        ("attempted_signal_key", "ALTER TABLE detail_state ADD COLUMN attempted_signal_key TEXT"),
        ("attempted_signal_at", "ALTER TABLE detail_state ADD COLUMN attempted_signal_at INTEGER"),
    ):
        if name not in ds_cols:
            conn.execute(ddl)
    df_cols = {r["name"] for r in conn.execute("PRAGMA table_info(deferred_downloads)")}
    for name, ddl in (
        ("auth_source_id", "ALTER TABLE deferred_downloads ADD COLUMN auth_source_id INTEGER"),
        ("evidence_rev", "ALTER TABLE deferred_downloads ADD COLUMN evidence_rev TEXT"),
    ):
        if name not in df_cols:
            conn.execute(ddl)
    conn.execute("CREATE INDEX IF NOT EXISTS idx_si_posted ON source_items(posted_at DESC)")
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_si_source_posted ON source_items(source_id, posted_at DESC)"
    )
    ww_cols = {r["name"] for r in conn.execute("PRAGMA table_info(work_watchlist)")}
    for name, ddl in (
        ("revision", "ALTER TABLE work_watchlist ADD COLUMN revision INTEGER NOT NULL DEFAULT 0"),
        ("watch_id", "ALTER TABLE work_watchlist ADD COLUMN watch_id TEXT NOT NULL DEFAULT ''"),
    ):
        if ww_cols and name not in ww_cols:
            conn.execute(ddl)
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_si_source_first ON source_items(source_id, first_at, infohash)"
    )
    sc_cols = {r["name"] for r in conn.execute("PRAGMA table_info(site_codes)")}
    if "category_id" not in sc_cols:
        conn.execute("ALTER TABLE site_codes ADD COLUMN category_id TEXT")
    if "category_name" not in sc_cols:
        conn.execute("ALTER TABLE site_codes ADD COLUMN category_name TEXT")
    rank_current_preexisting = "site_rank_current" in sc_cols
    if not rank_current_preexisting:
        # Old databases have no sample generation marker.  Be conservative:
        # existing ranks are historical until a new completed sample writes them.
        conn.execute("ALTER TABLE site_codes ADD COLUMN site_rank_current INTEGER NOT NULL DEFAULT 0")
    pn_cols = {r["name"] for r in conn.execute("PRAGMA table_info(proxy_node)")}
    for name, ddl in (
        ("delay_ms", "ALTER TABLE proxy_node ADD COLUMN delay_ms INTEGER NOT NULL DEFAULT 0"),
        ("tested_at", "ALTER TABLE proxy_node ADD COLUMN tested_at INTEGER NOT NULL DEFAULT 0"),
        ("blocked", "ALTER TABLE proxy_node ADD COLUMN blocked INTEGER NOT NULL DEFAULT 0"),
        ("blocked_at", "ALTER TABLE proxy_node ADD COLUMN blocked_at INTEGER NOT NULL DEFAULT 0"),
        ("blocked_reason", "ALTER TABLE proxy_node ADD COLUMN blocked_reason TEXT"),
    ):
        if name not in pn_cols:
            conn.execute(ddl)
    if "release_at" not in sc_cols:
        conn.execute("ALTER TABLE site_codes ADD COLUMN release_at INTEGER")
    # 番号站自己的分类口径（有碼/無碼/歐美/FC2/動漫/榜單）从 torrents.category_id 里拆出来：
    # 那一列同时被 nyaa 的 `2_2` 这种分类占着，混在一起就没法「只看有碼」而不误伤 nyaa 视图。
    if "source_scope" not in cols:
        conn.execute("ALTER TABLE torrents ADD COLUMN source_scope TEXT")
        conn.execute(
            """UPDATE torrents SET source_scope = category_id
               WHERE category_id IN ('ranking','censored','uncensored','western','fc2','anime')"""
        )
    conn.execute("CREATE INDEX IF NOT EXISTS idx_torrents_scope ON torrents(source_scope)")
    cr_cols = {r["name"] for r in conn.execute("PRAGMA table_info(code_ratings)")}
    for name, ddl in (
        ("attempt_status", "ALTER TABLE code_ratings ADD COLUMN attempt_status TEXT"),
        ("attempted_at", "ALTER TABLE code_ratings ADD COLUMN attempted_at INTEGER"),
        ("consecutive_failures", "ALTER TABLE code_ratings ADD COLUMN consecutive_failures INTEGER NOT NULL DEFAULT 0"),
        ("retry_after", "ALTER TABLE code_ratings ADD COLUMN retry_after INTEGER"),
        ("verified_detail_id", "ALTER TABLE code_ratings ADD COLUMN verified_detail_id TEXT"),
        ("attempt_url", "ALTER TABLE code_ratings ADD COLUMN attempt_url TEXT"),
        ("attempt_detail_id", "ALTER TABLE code_ratings ADD COLUMN attempt_detail_id TEXT"),
    ):
        if name not in cr_cols:
            conn.execute(ddl)
    # Existing rows: latest attempt mirrors the last stored state until superseded.
    conn.execute("UPDATE code_ratings SET attempt_status=status WHERE attempt_status IS NULL")
    conn.execute("UPDATE code_ratings SET attempted_at=at WHERE attempted_at IS NULL")
    rcols = {r["name"] for r in conn.execute("PRAGMA table_info(rules)")}
    for name, ddl in (
        ("want_tags", "ALTER TABLE rules ADD COLUMN want_tags TEXT DEFAULT ''"),
        ("exclude_tags", "ALTER TABLE rules ADD COLUMN exclude_tags TEXT DEFAULT ''"),
        ("want_maker", "ALTER TABLE rules ADD COLUMN want_maker TEXT DEFAULT ''"),
        ("min_score", "ALTER TABLE rules ADD COLUMN min_score REAL DEFAULT 0"),
        ("min_votes", "ALTER TABLE rules ADD COLUMN min_votes INTEGER DEFAULT 0"),
    ):
        if name not in rcols:
            conn.execute(ddl)
    if "title_zh" not in cols:
        conn.execute("ALTER TABLE torrents ADD COLUMN title_zh TEXT")
    if "title_zh_status" not in cols:
        conn.execute("ALTER TABLE torrents ADD COLUMN title_zh_status TEXT DEFAULT 'pending'")
    if "title_zh_at" not in cols:
        conn.execute("ALTER TABLE torrents ADD COLUMN title_zh_at INTEGER")
    if "title_zh_attempts" not in cols:
        conn.execute("ALTER TABLE torrents ADD COLUMN title_zh_attempts INTEGER DEFAULT 0")
    if "title_src_hash" not in cols:
        conn.execute("ALTER TABLE torrents ADD COLUMN title_src_hash TEXT")
    # 索引必须在补完列之后再建，否则老库 executescript(SCHEMA) 会先报 no such column
    conn.execute("CREATE INDEX IF NOT EXISTS idx_torrents_zh ON torrents(title_zh_status)")

    scols = {row["name"] for row in conn.execute("PRAGMA table_info(sources)")}
    if "rank_sample_version" not in scols:
        conn.execute("ALTER TABLE sources ADD COLUMN rank_sample_version INTEGER NOT NULL DEFAULT 0")
    # Enforce the evidence invariant on every startup: a row is current only
    # when it carries a real rank and its sample timestamp.  This keeps trusted
    # rows from the previous iteration (rank+at) while clearing release-only /
    # no-evidence DEFAULT 1 rows, regardless of whether the version column
    # already existed.  Historical rows (current=0) are left untouched.
    conn.execute(
        "UPDATE site_codes SET site_rank_current=0 "
        "WHERE COALESCE(site_rank_current,0)<>0 "
        "AND (site_rank IS NULL OR site_rank_at IS NULL OR site_rank_at <= 0)"
    )
    if "category" not in scols:
        conn.execute("ALTER TABLE sources ADD COLUMN category TEXT")
    if "filter" not in scols:
        conn.execute("ALTER TABLE sources ADD COLUMN filter TEXT")
    if "kind" not in scols:
        conn.execute("ALTER TABLE sources ADD COLUMN kind TEXT NOT NULL DEFAULT 'nyaa'")
    if "params" not in scols:
        conn.execute("ALTER TABLE sources ADD COLUMN params TEXT NOT NULL DEFAULT '{}'")
    _migrate_source_items_metadata_v2(conn)
    _migrate_source_items_source_code_v2(conn)
    _migrate_source_items_evidence_v3(conn)
    # 采集源健康面板：last_ok 是最近一次成功时间，last_new 是那次新增条数。
    # 旧库保持 NULL，面板显示「尚无记录」，不拿 last_run / last_count 假装成功。
    if "last_ok" not in scols:
        conn.execute("ALTER TABLE sources ADD COLUMN last_ok INTEGER")
    if "last_new" not in scols:
        conn.execute("ALTER TABLE sources ADD COLUMN last_new INTEGER")
    if "last_stats" not in scols:
        conn.execute("ALTER TABLE sources ADD COLUMN last_stats TEXT")
    # v2026-12-23e: formal external API source binding.
    formal_cols = {
        "external_api": "INTEGER NOT NULL DEFAULT 0",
        "external_origin": "TEXT",
        "external_contract": "TEXT",
        "external_auth_status": "TEXT DEFAULT 'unknown'",
        "external_auth_scope": "TEXT",
        "external_auth_evidence": "TEXT",
        "external_auth_verified_at": "INTEGER",
        "external_credential_revision": "INTEGER DEFAULT 0",
        "external_evidence_version": "INTEGER DEFAULT 0",
        "external_service_instance": "TEXT",
        "external_upstream_identity": "TEXT",
        "external_connection_result": "TEXT",
        "external_connection_at": "INTEGER",
        "external_connection_http": "INTEGER",
        "external_connection_message": "TEXT",
        "external_connection_credential_revision": "INTEGER DEFAULT 0",
        "external_enabled_at": "INTEGER",
    }
    for col, ddl in formal_cols.items():
        if col not in scols:
            conn.execute(f"ALTER TABLE sources ADD COLUMN {col} {ddl}")

    # 死种候补工作台：最近复检时间、做种数是否已知、发送认领与手动复检优先级。
    # 老库补列后再建索引，避免 executescript(SCHEMA) 先引用还不存在的列。
    dfcols = {row["name"] for row in conn.execute("PRAGMA table_info(deferred_downloads)")}
    if "last_check_at" not in dfcols:
        conn.execute("ALTER TABLE deferred_downloads ADD COLUMN last_check_at INTEGER")
    if "seeders_known" not in dfcols:
        conn.execute(
            "ALTER TABLE deferred_downloads ADD COLUMN seeders_known INTEGER NOT NULL DEFAULT 0"
        )
    if "claim_at" not in dfcols:
        conn.execute(
            "ALTER TABLE deferred_downloads ADD COLUMN claim_at INTEGER NOT NULL DEFAULT 0"
        )
    if "claim_owner" not in dfcols:
        conn.execute("ALTER TABLE deferred_downloads ADD COLUMN claim_owner TEXT")
    if "priority" not in dfcols:
        conn.execute(
            "ALTER TABLE deferred_downloads ADD COLUMN priority INTEGER NOT NULL DEFAULT 0"
        )
    if "policy_state" not in dfcols:
        conn.execute(
            "ALTER TABLE deferred_downloads ADD COLUMN policy_state TEXT NOT NULL DEFAULT 'legacy_review'"
        )
    if "policy_reason" not in dfcols:
        conn.execute("ALTER TABLE deferred_downloads ADD COLUMN policy_reason TEXT")
    # Explicit authorization evidence (type, time, hash, policy version, destination).
    # Only an explicit wait/requeue writes these; the immediate send path never does.
    for name, ddl in (
        ("auth_kind", "ALTER TABLE deferred_downloads ADD COLUMN auth_kind TEXT"),
        ("auth_at", "ALTER TABLE deferred_downloads ADD COLUMN auth_at INTEGER"),
        ("auth_hash", "ALTER TABLE deferred_downloads ADD COLUMN auth_hash TEXT"),
        ("auth_policy_version", "ALTER TABLE deferred_downloads ADD COLUMN auth_policy_version TEXT"),
        ("auth_savepath", "ALTER TABLE deferred_downloads ADD COLUMN auth_savepath TEXT"),
        ("auth_category", "ALTER TABLE deferred_downloads ADD COLUMN auth_category TEXT"),
    ):
        if name not in dfcols:
            conn.execute(ddl)
    # Legacy waiting rows stay recorded but are not auto-sent until explicitly reviewed.
    if "policy_state" not in dfcols:
        conn.execute(
            "UPDATE deferred_downloads SET policy_state='legacy_review', policy_reason='升级前候补，需按 1–10 GiB 与授权规则复核' WHERE status='waiting'"
        )
    # v17c auto-authorized rows carry no explicit authorization evidence. Demote
    # them once, preserving the record, so they can never be silently sent.
    conn.execute(
        """UPDATE deferred_downloads
              SET policy_state='legacy_review',
                  policy_reason=COALESCE(policy_reason, '旧授权缺少明确登记证据，需复核后重新登记')
            WHERE status='waiting' AND policy_state='authorized'
              AND (auth_kind IS NULL OR auth_kind='')"""
    )
    # v17e explicit waits carry auth_kind but no source/evidence revision. The
    # v17f contract requires both; demote once so stats and public rows agree.
    conn.execute(
        """UPDATE deferred_downloads
              SET policy_state='legacy_review',
                  policy_reason=CASE
                    WHEN policy_reason IS NULL OR policy_reason=''
                    THEN '旧授权缺少来源或证据版本，需重新选择来源版本并登记'
                    ELSE policy_reason END
            WHERE status='waiting' AND policy_state='authorized'
              AND (auth_source_id IS NULL OR COALESCE(evidence_rev,'')='')"""
    )
    conn.execute(
        """CREATE INDEX IF NOT EXISTS idx_deferred_pick
           ON deferred_downloads(status, policy_state, priority DESC, next_at, first_at, infohash)"""
    )
    dscols = {row["name"] for row in conn.execute("PRAGMA table_info(detail_state)")}
    if "signal_key" not in dscols:
        conn.execute("ALTER TABLE detail_state ADD COLUMN signal_key TEXT")
    if "signal_at" not in dscols:
        conn.execute("ALTER TABLE detail_state ADD COLUMN signal_at INTEGER")

    # Non-destructive time semantics backfill. RSS/site real times stay; legacy JavDB
    # source_posted_at was a first-seen proxy and must never be called a publish time.
    if conn.execute("SELECT 1 FROM torrents WHERE time_kind IS NOT NULL LIMIT 1").fetchone() is None:
        conn.execute(
            """UPDATE torrents SET
                   torrent_posted_at=NULL,
                   source_published_at=NULL,
                   time_kind=CASE WHEN source_id IN (SELECT id FROM sources WHERE kind='javdb') THEN 'first_seen' ELSE 'unknown' END,
                   time_precision=CASE WHEN source_id IN (SELECT id FROM sources WHERE kind='javdb') THEN 'second' ELSE 'unknown' END,
                   time_source=CASE WHEN source_id IN (SELECT id FROM sources WHERE kind='javdb') THEN 'first_seen' ELSE 'legacy_unverified' END"""
        )
        conn.execute(
            """UPDATE source_items SET
                   time_kind=CASE WHEN source_id IN (SELECT id FROM sources WHERE kind='javdb') THEN 'first_seen' ELSE 'unknown' END,
                   time_precision=CASE WHEN source_id IN (SELECT id FROM sources WHERE kind='javdb') THEN 'second' ELSE 'unknown' END,
                   time_source=CASE WHEN source_id IN (SELECT id FROM sources WHERE kind='javdb') THEN 'first_seen' ELSE 'legacy_unverified' END
               WHERE time_kind IS NULL"""
        )
        conn.execute(
            """UPDATE source_items SET posted_at=NULL
               WHERE source_id IN (SELECT id FROM sources WHERE kind='javdb')"""
        )

    # v2026-12-17c 之前把非 JavDB 的 published_at 当成了「源站发布时间」；
    # 这些旧值没有源站证据，必须降级为未知/历史，只保留 first_seen 代理，
    # 等下一轮正常采集拿到真实证据后再升级为 source_published。
    conn.execute(
        """UPDATE torrents SET torrent_posted_at=NULL, source_published_at=NULL,
               time_kind='unknown', time_precision='unknown', time_source='legacy_unverified'
           WHERE time_kind='source' AND time_source='legacy_source'"""
    )
    conn.execute(
        """UPDATE source_items SET time_kind='unknown', time_precision='unknown', time_source='legacy_unverified'
           WHERE time_kind='source' AND time_source='legacy_source'"""
    )

    # 老库回填：从 RSS 地址里把 c= / f= 解析出来，界面上就能显示「哪个分类、哪档过滤」
    from .categories import parse_rss_url

    for row in conn.execute("SELECT id, url, category, filter FROM sources").fetchall():
        parsed = parse_rss_url(row["url"] or "")
        if not parsed:
            continue
        if row["category"] != parsed["category"] or row["filter"] != parsed["filter"]:
            conn.execute(
                "UPDATE sources SET category=?, filter=? WHERE id=?",
                (parsed["category"], parsed["filter"], row["id"]),
            )

    dcols = {row["name"] for row in conn.execute("PRAGMA table_info(download_log)")}
    if "finished_at" not in dcols:
        conn.execute("ALTER TABLE download_log ADD COLUMN finished_at INTEGER")
    if "progress" not in dcols:
        # qBittorrent 把任务删掉之后就查不到进度了：完成事件必须先落库，
        # 否则「下完自动清理」永远只能显示成「已添加过」。
        conn.execute("ALTER TABLE download_log ADD COLUMN progress REAL DEFAULT 0")
    if "only_video" not in dcols:
        conn.execute("ALTER TABLE download_log ADD COLUMN only_video INTEGER DEFAULT 0")
    if "filtered_at" not in dcols:
        conn.execute("ALTER TABLE download_log ADD COLUMN filtered_at INTEGER")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_torrents_code ON torrents(code_key)")

    missing = conn.execute("SELECT COUNT(*) AS c FROM torrents WHERE code_key IS NULL").fetchone()["c"]
    if missing:
        rows = conn.execute("SELECT infohash, title FROM torrents WHERE code_key IS NULL").fetchall()
        for row in rows:
            parsed = parse_code(row["title"])
            if parsed:
                conn.execute(
                    "UPDATE torrents SET code=?, code_key=? WHERE infohash=?",
                    (parsed[0], parsed[1], row["infohash"]),
                )

    # 番号规则升级（v2：日期式带厂牌后缀）后整表重算一次，幂等
    done = conn.execute("SELECT 1 FROM settings WHERE key='migration.numbering_v2'").fetchone()
    if not done:
        for row in conn.execute("SELECT infohash, title FROM torrents").fetchall():
            parsed = parse_code(row["title"])
            conn.execute(
                "UPDATE torrents SET code=?, code_key=? WHERE infohash=?",
                (parsed[0] if parsed else None, parsed[1] if parsed else None, row["infohash"]),
            )
        conn.execute(
            "INSERT OR REPLACE INTO settings(key, value, updated_at) VALUES('migration.numbering_v2','1',?)",
            (int(time.time()),),
        )

    # 下载番号台账 v1：把历史 download_log 按番号聚合进来（幂等）
    if not conn.execute(
        "SELECT 1 FROM settings WHERE key='migration.downloaded_codes_v1'"
    ).fetchone():
        statuses = "('added','exists','completed','removed')"
        conn.execute(
            f"""
            INSERT OR IGNORE INTO downloaded_codes(
                code_key, code, infohash, title, status, blocked, times,
                first_at, last_at, finished_at)
            SELECT t.code_key,
                   COALESCE(MAX(t.code), MAX(t.code_key)),
                   (SELECT d2.infohash FROM download_log d2
                      JOIN torrents t2 ON t2.infohash = d2.infohash
                     WHERE t2.code_key = t.code_key AND d2.status IN {statuses}
                     ORDER BY d2.added_at DESC LIMIT 1),
                   MAX(t.title),
                   (SELECT d3.status FROM download_log d3
                      JOIN torrents t3 ON t3.infohash = d3.infohash
                     WHERE t3.code_key = t.code_key AND d3.status IN {statuses}
                     ORDER BY d3.added_at DESC LIMIT 1),
                   1, COUNT(*), MIN(d.added_at), MAX(d.added_at), MAX(d.finished_at)
              FROM download_log d JOIN torrents t ON t.infohash = d.infohash
             WHERE t.code_key IS NOT NULL AND d.status IN {statuses}
             GROUP BY t.code_key
            """
        )
        conn.execute(
            "INSERT OR REPLACE INTO settings(key, value, updated_at) VALUES(?,?,?)",
            ("migration.downloaded_codes_v1", "1", int(time.time())),
        )

    # FC2 的 key 统一成 FC2<数字>（`FC2-PPV-5004007` 与 `FC2-5004007` 是同一部片）。
    # 老库里存的是 FC2PPV5004007，跟站点写进 site_codes 的 FC25004007 对不上，
    # 位次和分类就挂不上去。这里把三张表的旧 key 一起改写（幂等，只跑一次）。
    if not conn.execute(
        "SELECT 1 FROM settings WHERE key='migration.fc2_key_v1'"
    ).fetchone():
        for table in ("torrents", "site_codes", "downloaded_codes"):
            conn.execute(
                f"""UPDATE OR IGNORE {table}
                       SET code_key = 'FC2' || substr(code_key, 7)
                     WHERE code_key LIKE 'FC2PPV%' AND substr(code_key, 7) != ''
                       AND substr(code_key, 7) GLOB '[0-9]*'"""
            )
        conn.execute(
            "INSERT OR REPLACE INTO settings(key, value, updated_at) VALUES(?,?,?)",
            ("migration.fc2_key_v1", "1", int(time.time())),
        )

    # `FC2-5009781` 这种写法以前抽不出番号（只认 FC2-PPV-xxxxxxx），这些行的
    # code_key 是空的：站点把位次和分类写进 site_codes 后对不上，详情里就退回
    # nyaa 的分类。这里按新规则补一遍（幂等，只跑一次）。
    if not conn.execute(
        "SELECT 1 FROM settings WHERE key='migration.fc2_short_code'"
    ).fetchone():
        rows = conn.execute(
            "SELECT infohash, title FROM torrents WHERE code_key IS NULL AND title LIKE '%FC2%'"
        ).fetchall()
        fixed = 0
        for row in rows:
            parsed = parse_code(row["title"])
            if not parsed:
                continue
            conn.execute(
                "UPDATE torrents SET code=?, code_key=? WHERE infohash=?",
                (parsed[0], parsed[1], row["infohash"]),
            )
            fixed += 1
        conn.execute(
            "INSERT OR REPLACE INTO settings(key, value, updated_at) VALUES(?,?,?)",
            ("migration.fc2_short_code", str(fixed), int(time.time())),
        )

    # source_items 补本源标题 / 详情页（站点视图不能拿 nyaa 的链接冒充 JavDB）
    cols = {r[1] for r in conn.execute("PRAGMA table_info(source_items)").fetchall()}
    if "title" not in cols:
        conn.execute("ALTER TABLE source_items ADD COLUMN title TEXT")
    if "url" not in cols:
        conn.execute("ALTER TABLE source_items ADD COLUMN url TEXT")
    # 老映射没有本源详情页：只能按本源自己的作品身份匹配评分页 URL 补齐，
    # 不能用全局 torrents.code_key（可能是另一作品）去猜本源详情地址。
    ident_expr = source_identity_sql("source_items", "t")
    if not conn.execute(
        "SELECT 1 FROM settings WHERE key='migration.source_items_url'"
    ).fetchone():
        conn.execute(
            f"""UPDATE source_items SET url = (
                   SELECT cr.url FROM code_ratings cr
                    WHERE cr.url IS NOT NULL
                      AND COALESCE(suk_code_key(cr.code_key),'') <> ''
                      AND suk_code_key(cr.code_key) = {ident_expr}
                    LIMIT 1)
               WHERE url IS NULL
                 AND source_id IN (SELECT id FROM sources WHERE kind='javdb')
                 AND {ident_expr} IS NOT NULL
                 AND {ident_expr} <> ''"""
        )
        conn.execute(
            "INSERT OR REPLACE INTO settings(key, value, updated_at) VALUES(?,?,?)",
            ("migration.source_items_url", "1", int(time.time())),
        )
    # Correct already-backfilled databases: only clear a URL when the rating
    # table proves it belongs to a different work and not to this source's
    # verified identity. Ambiguous/unverifiable historical URLs stay stored.
    if not conn.execute(
        "SELECT 1 FROM settings WHERE key='migration.source_items_url_v2'"
    ).fetchone():
        _correct_source_item_urls(conn, ident_expr)
        conn.execute(
            "INSERT OR REPLACE INTO settings(key, value, updated_at) VALUES(?,?,?)",
            ("migration.source_items_url_v2", "1", int(time.time())),
        )

    # 老库：torrents.source_id 只是「第一个见到它的源」，先按它回填一份多对多映射，
    # 之后榜单 / 标签页再抓到时映射里会多出各自的 (source_id, infohash)
    if not conn.execute(
        "SELECT 1 FROM settings WHERE key='migration.source_items'"
    ).fetchone():
        conn.execute(
            """INSERT OR IGNORE INTO source_items(source_id, infohash, first_at)
               SELECT source_id, infohash, first_seen FROM torrents WHERE source_id IS NOT NULL"""
        )
        conn.execute(
            "INSERT OR REPLACE INTO settings(key, value, updated_at) VALUES(?,?,?)",
            ("migration.source_items", "1", int(time.time())),
        )

    # site_codes 新加的 release_at（站点发售日）：老库先从「本源入库的行」补一遍。
    # JavDB 行的 published_at 本来就是站点上的日期（当地 0 点），直接搬过来即可；
    # 没被站点自己抓到的番号留空，下一轮列表刷新会补上。
    if not conn.execute(
        "SELECT 1 FROM settings WHERE key='migration.site_release_at'"
    ).fetchone():
        conn.execute(
            """UPDATE site_codes SET release_at = (
                   SELECT MAX(t.published_at) FROM torrents t
                     JOIN sources s ON s.id = t.source_id
                     JOIN source_items si ON si.infohash = t.infohash
                                         AND si.source_id = site_codes.source_id
                    WHERE t.source_id = site_codes.source_id
                      AND t.published_at > 0
                      AND s.kind IN ('javdb', 'javbus')
                      AND NULLIF(suk_source_code_key(
                            si.source_code_key, si.version_title_raw, si.title
                          ), '') = suk_code_key(site_codes.code_key))
                WHERE release_at IS NULL"""
        )
        conn.execute(
            "INSERT OR REPLACE INTO settings(key, value, updated_at) VALUES(?,?,?)",
            ("migration.site_release_at", "1", int(time.time())),
        )

    # JavBus 作品级 release_at 早已写入 source_works，但旧版本没有对应的单源
    # site_codes.release_at 关系（生产旧库甚至没有 site_codes 行）。每次启动做
    # 一次有界、幂等的同源回填；只使用显式 source_work_versions + source_items
    # 身份匹配，不碰已有有效日期，也不写种子时间或榜位。旧版本继续写入的旧格式
    # 行会在下一次启动被同样收敛。
    _migrate_javbus_work_release_at(conn)

    # 源站「发帖时间」：nyaa 的 published_at 就是上传时刻；番号站列表只有
    # 番号发售日（published_at），没有发帖时间，只能用它第一次被本源看到的时刻。
    # 绝不能用 published_at 当默认排序：老片被补种后会因为「发售日很新/很老」
    # 排到错误的位置。回填只跑一次，之后新行由 upsert 写入。
    if not conn.execute(
        "SELECT 1 FROM settings WHERE key='migration.source_posted_at'"
    ).fetchone():
        conn.execute(
            """UPDATE torrents SET source_posted_at = CASE
                   WHEN source_id IN (SELECT id FROM sources WHERE kind = 'javdb')
                        THEN COALESCE(first_seen, published_at)
                   ELSE published_at END
               WHERE source_posted_at IS NULL"""
        )
        conn.execute(
            """UPDATE source_items SET posted_at = COALESCE((
                   SELECT CASE WHEN s.kind = 'javdb'
                               THEN COALESCE(source_items.first_at, t.first_seen, t.published_at)
                               ELSE t.published_at END
                     FROM torrents t JOIN sources s ON s.id = source_items.source_id
                    WHERE t.infohash = source_items.infohash), first_at)
               WHERE posted_at IS NULL"""
        )
        conn.execute(
            "INSERT OR REPLACE INTO settings(key, value, updated_at) VALUES(?,?,?)",
            ("migration.source_posted_at", "1", int(time.time())),
        )

    # 老版本记 JavDB 位次时顺手 UPDATE 了 torrents，把 nyaa 那些行也写上了
    # 「站点第 N 位 + 抓取时间」，nyaa 视图的卡片因此显示「更新 刚刚」。
    # 位次现在只存 site_codes（按源隔离），这里把非番号站行上的残留清掉。
    if not conn.execute(
        "SELECT 1 FROM settings WHERE key='migration.clean_nyaa_site_rank'"
    ).fetchone():
        conn.execute(
            """UPDATE torrents SET site_rank = NULL, site_rank_at = NULL
                WHERE source_id IN (SELECT id FROM sources
                                     WHERE COALESCE(kind, 'nyaa') != 'javdb')"""
        )
        conn.execute(
            "INSERT OR REPLACE INTO settings(key, value, updated_at) VALUES(?,?,?)",
            ("migration.clean_nyaa_site_rank", "1", int(time.time())),
        )

    # 同一份文件只算一份：payload_key = 番号（或 infohash）+ 固定 64 MiB 粗桶。
    # v2 修正旧动态桶在 >6.25 GiB 时丢失分辨力的问题；未知体积写成 NULL。
    if not conn.execute(
        "SELECT 1 FROM settings WHERE key='migration.payload_key_v2'"
    ).fetchone():
        rows = conn.execute("SELECT infohash, code_key, size_bytes FROM torrents").fetchall()
        payload = [
            (make_payload_key(row["code_key"], row["infohash"], row["size_bytes"] or 0), row["infohash"])
            for row in rows
        ]
        if payload:
            conn.executemany("UPDATE torrents SET payload_key=? WHERE infohash=?", payload)
        conn.execute(
            "INSERT OR REPLACE INTO settings(key, value, updated_at) VALUES(?,?,?)",
            ("migration.payload_key_v2", "1", int(time.time())),
        )

    # 折叠物化的一次性回填（之后由 feed 每轮 rebuild_primary 维护）
    if not conn.execute(
        "SELECT 1 FROM settings WHERE key='migration.is_primary_v1'"
    ).fetchone():
        conn.execute(
            "UPDATE torrents SET primary_key = COALESCE(code_key, 'h:' || infohash),"
            " sort_added = COALESCE(site_rank_at, first_seen, published_at)"
        )
        _rebuild_primary(conn)
        conn.execute(
            "INSERT OR REPLACE INTO settings(key, value, updated_at) VALUES(?,?,?)",
            ("migration.is_primary_v1", "1", int(time.time())),
        )

    # v2026-12-17j：智能发送操作账本（阶段、已选版本、目标配置指纹、只读核验）。
    # 老库已有 smart_operations 表时逐列补齐，旧测试/旧数据不要求这些列有值。
    op_cols = {row["name"] for row in conn.execute("PRAGMA table_info(smart_operations)")}
    for name, ddl in (
        ("stage", "TEXT NOT NULL DEFAULT ''"),
        ("selected_json", "TEXT NOT NULL DEFAULT '{}'"),
        ("selected_infohash", "TEXT"),
        ("selected_source_id", "INTEGER"),
        ("evidence_rev", "TEXT"),
        ("target_json", "TEXT NOT NULL DEFAULT '{}'"),
        ("config_fp", "TEXT"),
        ("scope_json", "TEXT NOT NULL DEFAULT '{}'"),
        ("summary_json", "TEXT NOT NULL DEFAULT '{}'"),
        ("policy_version", "INTEGER NOT NULL DEFAULT 1"),
        ("check_at", "INTEGER"),
        ("resolved_at", "INTEGER"),
        ("last_error", "TEXT"),
        ("owner_token", "TEXT NOT NULL DEFAULT ''"),
        ("heartbeat_at", "INTEGER"),
        ("target_fp", "TEXT"),
        ("auth_fp", "TEXT"),
        # v2026-12-18c：提交许可证据（是否可能已调用 qB add），旧记录保持 '' 不自动重试
        ("submit_disposition", "TEXT NOT NULL DEFAULT ''"),
    ):
        if name not in op_cols:
            conn.execute(f"ALTER TABLE smart_operations ADD COLUMN {name} {ddl}")
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_smart_operations_unresolved "
        "ON smart_operations(status, code_key, selected_infohash)"
    )

    # ---- v2026-12-21c：按来源翻译队列、全局中文优先迁移、候补生命周期拆分 ----
    si_cols = {row["name"] for row in conn.execute("PRAGMA table_info(source_items)")}
    need_tr_backfill = "tr_updated_at" not in si_cols
    for name, ddl in (
        ("tr_status", "TEXT NOT NULL DEFAULT 'pending'"),
        ("tr_src_hash", "TEXT NOT NULL DEFAULT ''"),
        ("tr_attempts", "INTEGER NOT NULL DEFAULT 0"),
        ("tr_next_at", "INTEGER NOT NULL DEFAULT 0"),
        ("tr_updated_at", "INTEGER NOT NULL DEFAULT 0"),
    ):
        if name not in si_cols:
            conn.execute(f"ALTER TABLE source_items ADD COLUMN {name} {ddl}")
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_si_translation "
        "ON source_items(source_id, tr_status, tr_next_at, first_at, infohash)"
    )
    conn.execute(
        """CREATE TRIGGER IF NOT EXISTS source_items_tr_ai AFTER INSERT ON source_items BEGIN
             UPDATE source_items SET tr_status='pending', tr_src_hash='', tr_attempts=0,
                    tr_next_at=0, tr_updated_at=0
              WHERE source_id=NEW.source_id AND infohash=NEW.infohash;
           END"""
    )
    conn.execute("DROP TRIGGER IF EXISTS source_items_tr_au")
    conn.execute(
        """CREATE TRIGGER source_items_tr_au AFTER UPDATE OF title ON source_items
           WHEN COALESCE(NEW.title,'') <> COALESCE(OLD.title,'') BEGIN
             UPDATE source_items SET
                    tr_status=CASE WHEN COALESCE(OLD.tr_src_hash,'') <> '' OR COALESCE(OLD.tr_status,'')='stale'
                                   THEN 'stale' ELSE 'pending' END,
                    tr_attempts=0, tr_next_at=0, tr_updated_at=0
              WHERE source_id=NEW.source_id AND infohash=NEW.infohash;
           END"""
    )
    if need_tr_backfill:
        now = int(time.time())
        for row in conn.execute(
            """SELECT si.source_id, si.infohash, si.title, st.title_zh, st.status,
                      st.src_hash, st.attempts, st.updated_at
                 FROM source_items si
                 LEFT JOIN source_translations st
                   ON st.source_id = si.source_id AND st.infohash = si.infohash"""
        ).fetchall():
            current = _sql_title_hash(row["title"])
            status = (row["status"] or "").strip() or "pending"
            src_hash = str(row["src_hash"] or "")
            if status == "ok" and src_hash and current and src_hash != current:
                status = "stale"
            if status == "skip":
                status = "not_needed"
            conn.execute(
                """UPDATE source_items SET tr_status=?, tr_src_hash=?, tr_attempts=?,
                          tr_next_at=0, tr_updated_at=?
                    WHERE source_id=? AND infohash=?""",
                (status, src_hash, int(row["attempts"] or 0),
                 int(row["updated_at"] or now), row["source_id"], row["infohash"]),
            )
        conn.execute(
            "INSERT OR REPLACE INTO settings(key, value, updated_at) VALUES(?,?,?)",
            ("migration.v21c_translation_backfill",
             json.dumps({"rows": conn.execute("SELECT COUNT(*) AS c FROM source_items").fetchone()["c"]}, ensure_ascii=False),
             now),
        )

    # 全局中文优先：已启用来源只要没有显式覆盖标记，就切到 zh 并记录版本。
    # 迁移本身不发任何外部请求，只改本地配置；显式 original 覆盖保持不动。
    policy_done = conn.execute(
        "SELECT value FROM settings WHERE key='migration.v21c_title_policy'"
    ).fetchone()
    if not policy_done:
        changed = 0
        for row in conn.execute("SELECT id, enabled, params FROM sources").fetchall():
            try:
                params = json.loads(row["params"] or "{}")
            except (TypeError, ValueError):
                params = {}
            if not isinstance(params, dict):
                params = {}
            explicit = bool(params.get("title_language_explicit"))
            if int(row["enabled"] or 0) and not explicit:
                params["title_language"] = "zh"
                params["title_language_explicit"] = True
                params["title_language_config_version"] = 1
                changed += 1
                conn.execute(
                    "UPDATE sources SET params=? WHERE id=?",
                    (json.dumps(params, ensure_ascii=False, sort_keys=True), row["id"]),
                )
            elif explicit:
                params.setdefault("title_language_config_version", 1)
                conn.execute(
                    "UPDATE sources SET params=? WHERE id=?",
                    (json.dumps(params, ensure_ascii=False, sort_keys=True), row["id"]),
                )
        conn.execute(
            "INSERT OR REPLACE INTO settings(key, value, updated_at) VALUES(?,?,?)",
            ("migration.v21c_title_policy",
             json.dumps({"version": 1, "changed": changed}, ensure_ascii=False),
             int(time.time())),
        )

    # 候补生命周期拆分：旧 waiting 里只有「有效 exact_hash 授权」才留在
    # authorized_waiting；其余全部进入 review_required（不再自动发送）。
    dd_cols = {row["name"] for row in conn.execute("PRAGMA table_info(deferred_downloads)")}
    for name, ddl in (
        ("lifecycle_state", "TEXT NOT NULL DEFAULT ''"),
        ("scope", "TEXT NOT NULL DEFAULT 'exact_hash'"),
        ("auth_code_key", "TEXT"),
        ("auth_rule_version", "TEXT"),
        ("auth_sources_json", "TEXT NOT NULL DEFAULT '[]'"),
        ("auth_size_min", "INTEGER"),
        ("auth_size_max", "INTEGER"),
        ("auth_min_seeders", "INTEGER"),
        ("auth_expires_at", "INTEGER"),
        ("auth_operator", "TEXT"),
        ("archived_at", "INTEGER"),
        ("archive_reason", "TEXT"),
        ("terminal_reason", "TEXT"),
        ("last_reconcile_at", "INTEGER"),
        ("last_reconcile_reason", "TEXT"),
        ("selected_hash", "TEXT"),
        ("selected_source_id", "INTEGER"),
        ("selected_rev", "TEXT"),
        ("preview_token", "TEXT"),
        ("task_revision", "INTEGER NOT NULL DEFAULT 0"),
    ):
        if name not in dd_cols:
            conn.execute(f"ALTER TABLE deferred_downloads ADD COLUMN {name} {ddl}")
    legacy_rows = conn.execute(
        "SELECT * FROM deferred_downloads WHERE COALESCE(lifecycle_state,'')=''"
    ).fetchall()
    moved = {"authorized_waiting": 0, "review_required": 0, "sent": 0,
             "cancelled": 0, "expired": 0}
    for row in legacy_rows:
        status = str(row["status"] or "waiting")
        if status == "waiting":
            authorized = (
                str(row["policy_state"] or "") == "authorized"
                and str(row["auth_kind"] or "") in ("explicit_wait", "explicit_requeue")
                and row["auth_source_id"] is not None
                and bool(str(row["evidence_rev"] or "").strip())
                and str(row["auth_hash"] or "") == str(row["infohash"] or "")
            )
            new_status = "authorized_waiting" if authorized else "review_required"
            terminal = "" if authorized else "legacy_unauthorized"
        elif status in ("sent", "cancelled", "expired"):
            new_status = status
            terminal = "" if status == "sent" else status
        else:
            new_status = "review_required"
            terminal = "unknown_legacy_state"
        sources_json = "[]"
        if row["auth_source_id"] is not None:
            sources_json = json.dumps([int(row["auth_source_id"])])
        conn.execute(
            """UPDATE deferred_downloads
                  SET status=?, lifecycle_state=?, terminal_reason=COALESCE(terminal_reason, ?),
                      scope='exact_hash',
                      auth_sources_json=CASE WHEN auth_sources_json='[]' THEN ? ELSE auth_sources_json END
                WHERE infohash=?""",
            (new_status, new_status, terminal or None, sources_json, row["infohash"]),
        )
        moved[new_status] = moved.get(new_status, 0) + 1
    if legacy_rows:
        conn.execute(
            "INSERT OR REPLACE INTO settings(key, value, updated_at) VALUES(?,?,?)",
            ("migration.v21c_deferred_lifecycle",
             json.dumps({"moved": moved, "total": len(legacy_rows)}, ensure_ascii=False),
             int(time.time())),
        )

    # 早期版本建过一张空的分词表 t_fts，代码从来不读它，白占 schema。
    conn.execute("DROP TABLE IF EXISTS t_fts")


def _rebuild_primary(conn) -> int:
    """重算「每个番号留哪一条」。返回代表行的条数。

    原实现先 `UPDATE ... SET is_primary = 0` 全表写一遍，再写回代表行；
    22k 行时一次约 500ms，且写锁会卡住同时在跑的只读请求（慢查询 500–700ms）。
    现在先把赢家放进临时表，只更新「状态真的变了」的少数行：读仍然全表，
    但不再重写 22k 个页面，写锁时间从数百毫秒降到个位数毫秒。
    """
    conn.execute("DROP TABLE IF EXISTS temp._primary_winners")
    conn.execute("CREATE TEMP TABLE _primary_winners(rowid INTEGER PRIMARY KEY)")
    conn.execute(
        """INSERT INTO _primary_winners
           SELECT rowid FROM (
               SELECT rowid, ROW_NUMBER() OVER (
                   PARTITION BY COALESCE(primary_key, 'h:' || infohash)
                   ORDER BY seeders DESC, size_bytes DESC, rowid) AS rn
                 FROM torrents)
            WHERE rn = 1"""
    )
    winners = conn.execute("SELECT COUNT(*) AS c FROM _primary_winners").fetchone()["c"]
    conn.execute(
        """UPDATE torrents SET is_primary = 1
            WHERE is_primary <> 1
              AND rowid IN (SELECT rowid FROM _primary_winners)"""
    )
    conn.execute(
        """UPDATE torrents SET is_primary = 0
            WHERE is_primary <> 0
              AND rowid NOT IN (SELECT rowid FROM _primary_winners)"""
    )
    return winners


def rebuild_primary() -> int:
    with session() as conn:
        return _rebuild_primary(conn)


def init_db() -> None:
    with session() as conn:
        conn.executescript(SCHEMA)
        _migrate(conn)
        _migrate_cover_paths(conn)
        _setup_fts(conn)
        now = int(time.time())
        for key, value in DEFAULTS.items():
            conn.execute(
                "INSERT OR IGNORE INTO settings(key, value, updated_at) VALUES(?,?,?)",
                (key, json.dumps(value, ensure_ascii=False), now),
            )
