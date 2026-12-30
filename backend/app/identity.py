"""Evidence-driven, read-only work identity aliases.

The library keeps each source's original ``code_key``.  Some sources write
``START-679`` while another writes ``START679``; both are the same work.  This
module never rewrites, merges or deletes rows.  It only answers whether the
stored evidence is strong enough to present a *read-only* alias group.

Status vocabulary (kept deliberately small so the API and UI agree):

``verified``
    Two or more stored keys normalize to the same code, every candidate's
    display ``code`` normalizes to that same value, and every candidate has at
    least one title containing the display code.
``ambiguous``
    Multiple candidates exist but at least one piece of evidence conflicts or
    is missing.  Callers must stay on the requested key and show a hint.
``unresolved``
    Only one stored key exists (or the input is not a code).  Nothing to alias.

The resolver is read-only and uses the existing SQLite connection/session.
It never touches authorization, watch scope or download policy.
"""
from __future__ import annotations

import re
from typing import Any

from . import db
from .numbering import normalize_query

_CODE_SPLIT = re.compile(r"^([A-Z]+)(\d+)$")


def _norm(value: Any) -> str:
    return normalize_query(str(value or "")) or ""


def _key_variants(key: str) -> set[str]:
    raw = str(key or "").strip()
    if not raw:
        return set()
    normalized = _norm(raw) or raw.upper()
    out = {raw, raw.upper(), normalized}
    match = _CODE_SPLIT.match(normalized)
    if match:
        letters, digits = match.group(1), match.group(2)
        out.update({f"{letters}-{digits}", f"{letters}_{digits}", f"{letters} {digits}"})
    return out


def _candidate_rows(conn: Any, keys: list[str]) -> dict[str, list[dict[str, Any]]]:
    if not keys:
        return {}
    marks = ",".join("?" for _ in keys)
    rows = conn.execute(
        f"SELECT code_key, code, title FROM torrents WHERE code_key IN ({marks})",
        tuple(keys),
    ).fetchall()
    out: dict[str, list[dict[str, Any]]] = {key: [] for key in keys}
    for row in rows:
        out.setdefault(str(row["code_key"]), []).append(dict(row))
    return out


def _all_keys(conn: Any) -> list[str]:
    return [
        str(row["code_key"])
        for row in conn.execute(
            "SELECT DISTINCT code_key FROM torrents WHERE code_key IS NOT NULL"
        ).fetchall()
    ]


# normalize_query strips leading whitespace and removes these separators.
# Use BINARY index ranges to cover every possible first character without
# loading (or normalizing in Python) unrelated library keys.
_LEADING_SEPARATORS = "\t\n\v\f\r\x1c\x1d\x1e\x1f -_\x85\xa0\u1680\u2000\u2001\u2002\u2003\u2004\u2005\u2006\u2007\u2008\u2009\u200a\u2028\u2029\u202f\u205f\u3000"


def _lookup_keys(conn: Any, code_key: str) -> list[str]:
    key = _norm(code_key)
    if not key:
        return _all_keys(conn)
    starts = {ord(key[0]), ord(key[0].lower()), *map(ord, _LEADING_SEPARATORS)}
    spans: list[tuple[int, int]] = []
    for n in sorted(starts):
        if spans and n == spans[-1][1]:
            spans[-1] = (spans[-1][0], n + 1)
        else:
            spans.append((n, n + 1))
    # Filter in SQLite before Python's authoritative normalize_query check.
    # Once a leading separator has been stripped, normalization keeps every
    # letter/digit (FC2PPV is the only special spelling).
    compact = "UPPER(REPLACE(REPLACE(REPLACE(TRIM(code_key, ?), ' ', ''), '-', ''), '_', ''))"
    forms = (key, "FC2PPV" + key[3:] if key.startswith("FC2") else key)
    # Drive the join from the small range table. DISTINCT with OR over all
    # intervals can otherwise make SQLite scan the entire ordered index.
    values = ",".join(["(?, ?)"] * len(spans))
    bounds = [chr(n) for span in spans for n in span]
    rows = conn.execute(
        f"WITH spans(lo, hi) AS (VALUES {values}) "
        "SELECT DISTINCT code_key FROM spans CROSS JOIN torrents "
        f"WHERE code_key >= lo AND code_key < hi AND {compact} IN (?, ?)",
        (*bounds, _LEADING_SEPARATORS, *forms),
    )
    return [str(row["code_key"]) for row in rows]


def _resolve_with(
    conn: Any, code_key: str, all_keys: list[str],
    norm_map: dict[str, str] | None = None,
    index: tuple[set[str], dict[str, list[str]]] | None = None,
) -> dict[str, Any]:
    raw = str(code_key or "").strip()
    if not raw or raw.startswith("h:"):
        return {
            "status": "unresolved",
            "requested_key": raw,
            "keys": [raw] if raw else [],
            "canonical_key": _norm(raw) or raw.upper(),
            "reason": "not_a_code",
            "evidence": {},
        }
    normalized = _norm(raw) or raw.upper()
    variants = _key_variants(raw)
    # normalize_query() is regex-heavy; resolve_many() precomputes the
    # per-key norm once so a batch does not re-normalize every stored key
    # for every requested row (O(rows x keys)).
    if index is not None:
        # resolve_many() builds this once per batch: normalized value -> stored
        # keys.  Without it every requested row scanned all ~17k stored keys,
        # which is what made the folded feed pay ~0.25s per page for identity.
        keys_set, by_norm = index
        candidates = sorted(set(by_norm.get(normalized, ())) | (variants & keys_set))
    else:
        candidates = sorted(
            k for k in all_keys
            if k in variants or (norm_map[k] if norm_map is not None else _norm(k)) == normalized
        )
    if not candidates:
        return {
            "status": "unresolved",
            "requested_key": raw,
            "keys": [raw],
            "canonical_key": normalized,
            "reason": "no_stored_key",
            "evidence": {"candidates": 0},
        }
    if len(candidates) == 1:
        return {
            "status": "unresolved",
            "requested_key": raw,
            "keys": candidates,
            "canonical_key": normalized,
            "reason": "no_alias_candidate",
            "evidence": {"candidates": 1},
        }
    if len(candidates) > 50:
        return {
            "status": "ambiguous",
            "requested_key": raw,
            "keys": [raw],
            "canonical_key": normalized,
            "reason": "too_many_candidates",
            "evidence": {"candidates": len(candidates)},
        }
    rows_by_key = _candidate_rows(conn, candidates)
    code_values: dict[str, str] = {}
    titles_match: dict[str, bool] = {}
    for key in candidates:
        rows = rows_by_key.get(key) or []
        codes = {_norm(row.get("code")) for row in rows if row.get("code")}
        code_values[key] = sorted(codes)[0] if len(codes) == 1 else ""
        display = next((str(row.get("code") or "") for row in rows if row.get("code")), "")
        needles = {display.upper(), display.replace("-", "").upper(), normalized}
        needles.discard("")
        titles_match[key] = bool(needles) and any(
            any(needle in str(row.get("title") or "").upper() for needle in needles)
            for row in rows
        )
    codes_ok = all(value == normalized for value in code_values.values())
    titles_ok = all(titles_match.values())
    if codes_ok and titles_ok:
        ordered = [raw] if raw in candidates else []
        ordered.extend(k for k in candidates if k != raw)
        return {
            "status": "verified",
            "requested_key": raw,
            "keys": ordered,
            "canonical_key": normalized,
            "reason": "same_code_and_title_evidence",
            "evidence": {
                "candidates": len(candidates),
                "code_values": code_values,
                "titles_match": titles_match,
            },
        }
    return {
        "status": "ambiguous",
        "requested_key": raw,
        "keys": [raw],
        "canonical_key": normalized,
        "reason": "code_or_title_evidence_conflict",
        "evidence": {
            "candidates": len(candidates),
            "code_values": code_values,
            "titles_match": titles_match,
        },
    }


def resolve_alias(code_key: str, *, conn: Any | None = None) -> dict[str, Any]:
    """Return the alias resolution for one requested code key.

    ``keys`` contains every stored key that belongs to the verified group; for
    ``ambiguous``/``unresolved`` it contains only the requested (or single)
    stored key so callers fail closed instead of guessing.
    """
    if conn is not None:
        return _resolve_with(conn, code_key, _lookup_keys(conn, code_key))
    with db.session() as connection:
        return _resolve_with(connection, code_key, _lookup_keys(connection, code_key))


def resolve_many(code_keys: list[str], *, conn: Any | None = None) -> dict[str, dict[str, Any]]:
    """Resolve a batch with one distinct-key scan; keys are the requested strings."""
    requested = [str(k) for k in dict.fromkeys(code_keys) if k]
    if not requested:
        return {}
    if conn is not None:
        return _resolve_many_with(conn, requested)
    with db.session() as connection:
        return _resolve_many_with(connection, requested)


def _resolve_many_with(conn: Any, requested: list[str]) -> dict[str, dict[str, Any]]:
    all_keys = _all_keys(conn)
    norm_map = {k: _norm(k) for k in all_keys}
    by_norm: dict[str, list[str]] = {}
    for key in all_keys:
        by_norm.setdefault(norm_map[key], []).append(key)
    index = (set(all_keys), by_norm)
    return {key: _resolve_with(conn, key, all_keys, norm_map, index) for key in requested}


def keys_for(code_key: str, *, conn: Any | None = None) -> list[str]:
    """Keys safe to use for a browse query: verified group, else requested key."""
    return list(resolve_alias(code_key, conn=conn).get("keys") or [code_key])


def public_identity(resolved: dict[str, Any]) -> dict[str, Any]:
    """Small, serializable identity hint for API payloads."""
    return {
        "status": resolved.get("status", "unresolved"),
        "requested_key": resolved.get("requested_key", ""),
        "keys": list(resolved.get("keys") or []),
        "canonical_key": resolved.get("canonical_key", ""),
        "reason": resolved.get("reason", ""),
    }
