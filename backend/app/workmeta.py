"""Source-scoped work metadata helpers.

The upstream JavBus API is a live page projection, not a database.  This module
keeps the small, explicit work-level model that Suk-Tor actually persists and
shows.  It never accepts raw upstream JSON wholesale, internal gid/uc values,
or person-profile fields.
"""
from __future__ import annotations

import hashlib
import json
from typing import Any

PROPERTY_ROLES = ("director", "producer", "publisher", "series", "genre", "star")
WORK_STATUS_LABELS = {
    "detail": "详情资料齐全",
    "partial": "仅部分详情",
    "list_only": "仅列表资料",
    "backfill_partial": "回填（仅旧资料）",
    "unknown": "未知状态",
}

FIELD_STATUSES = (
    "valid", "missing", "invalid", "conflict", "unknown", "excluded", "not_supported",
    "empty",
)
# A field observation that may replace an older trusted value.  "empty" is an
# explicit authoritative empty list (e.g. similarMovies: []); "excluded" is a
# policy-recorded value such as the sample count.  Everything else (missing,
# invalid, unknown, conflict, not_supported) is only an attempt and must not
# erase a previously valid value.
AUTHORITATIVE_STATUSES = ("valid", "empty", "excluded")
# Every field in the JavBus work contract has an explicit disposition.  A field
# absent from this list is a contract drift, not an implicit "store everything".
WORK_FIELDS = (
    "title", "date", "video_length",
    "director", "producer", "publisher", "series", "genres", "stars",
    "list_tags", "img", "image_size", "similar_movies", "samples",
    "gid_uc", "star_profile",
)

FIELD_LABELS = {
    "title": "标题", "date": "发售日期", "video_length": "时长",
    "director": "导演", "producer": "制作", "publisher": "发行", "series": "系列",
    "genres": "类型", "stars": "公开职业署名", "list_tags": "列表标签",
    "img": "封面引用", "image_size": "封面尺寸", "similar_movies": "关联作品",
    "samples": "预览素材", "gid_uc": "内部磁力索引", "star_profile": "人物资料",
}

# Stable public route inventory.  The machine-readable copy lives under
# backend/app/javbus_field_inventory.json; this constant is the runtime
# fallback and is kept in lock-step by a contract test.
CAPABILITIES = (
    {
        "route": "GET /api/movies", "name": "作品列表", "status": "enabled",
        "scope": "已授权正式源；分页只按既有预算推进",
        "fields": ["id", "title", "date", "tags", "img", "pagination"],
    },
    {
        "route": "GET /api/movies/search", "name": "作品搜索", "status": "on_demand",
        "scope": "仅发送兜底按需调用；不参与后台默认采集；本地作品搜索仍读 source_works",
        "fields": ["keyword", "movies", "pagination"],
    },
    {
        "route": "GET /api/movies/{id}", "name": "作品详情", "status": "enabled",
        "scope": "已授权正式源；只落规范化的非敏感字段",
        "fields": ["id", "title", "img", "date", "videoLength", "director", "producer",
                   "publisher", "series", "genres", "stars", "imageSize", "samples",
                   "similarMovies", "gid", "uc"],
    },
    {
        "route": "GET /api/magnets/{movieId}", "name": "版本磁力", "status": "enabled",
        "scope": "已授权正式源；沿用版本证据与发送权限，不扩预算",
        "fields": ["id", "link", "isHD", "title", "size", "numberSize", "shareDate", "hasSubtitle"],
    },
    {
        "route": "GET /api/stars/{id}", "name": "人物资料", "status": "excluded",
        "scope": "未启用；个人画像/身体字段默认不采集",
        "fields": ["id", "name", "avatar", "birthday", "age", "height", "bust",
                   "waistline", "hipline", "birthplace", "hobby"],
    },
)


def work_key_for(value: Any) -> str:
    """Source-local work key: upstream id, upper-cased, no global-code folding."""
    if not isinstance(value, str):
        return ""
    return value.strip().upper()[:64]


def canonical_hash(work: dict[str, Any]) -> str:
    """Hash only the normalized persisted metadata, not timestamps or hashes."""
    payload = {
        "work_id": work.get("work_id") or "",
        "title": work.get("title") or "",
        "title_source": work.get("title_source") or "",
        "release_date": work.get("release_date") or "",
        "release_date_raw": work.get("release_date_raw") or "",
        "release_precision": work.get("release_precision") or "",
        "duration_min": work.get("duration_min"),
        "duration_status": work.get("duration_status") or "",
        "cover_ref": work.get("cover_ref") or "",
        "cover_width": work.get("cover_width"),
        "cover_height": work.get("cover_height"),
        "cover_status": work.get("cover_status") or "",
        "sample_count": work.get("sample_count"),
        "metadata_status": work.get("metadata_status") or "",
        "properties": sorted(
            (p.get("role") or "", p.get("property_id") or "", p.get("name") or "",
             int(p.get("legacy") or 0))
            for p in (work.get("properties") or [])
        ),
        "tags": sorted(set(work.get("tags") or [])),
        "similar": sorted(set(work.get("similar") or [])),
        # Evidence status/raw value changes must bump the revision even when the
        # displayed metadata is otherwise identical.
        "fields": sorted(
            (field, str((row or {}).get("status") or ""), str((row or {}).get("source") or ""),
             str((row or {}).get("reason") or ""), str((row or {}).get("raw_value") or ""))
            for field, row in (work.get("fields") or {}).items()
            if isinstance(row, dict)
        ),
    }
    raw = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha1(raw.encode("utf-8")).hexdigest()[:20]


def normalize_fields(fields: Any) -> dict[str, dict[str, Any]]:
    """Keep only whitelisted fields and bounded evidence text."""
    out: dict[str, dict[str, Any]] = {}
    if not isinstance(fields, dict):
        return out
    for field in WORK_FIELDS:
        row = fields.get(field)
        if not isinstance(row, dict):
            continue
        status = row.get("status")
        if status not in FIELD_STATUSES:
            status = "unknown"
        raw = row.get("raw_value")
        if raw is not None:
            raw = str(raw)[:240]
        out[field] = {
            "status": status,
            "source": str(row.get("source") or "")[:40],
            "reason": str(row.get("reason") or "")[:120],
            "raw_value": raw,
            "truncated": bool(row.get("truncated")),
        }
    return out


def property_identity(property_id: Any, name: Any, legacy: bool = False) -> dict[str, Any]:
    """Property identity shared with the Rust contract: stable id or legacy name key.

    A non-empty trimmed id is stable; an empty id or the legacy flag means no
    stable identity and the case-folded name (max 120 chars) is the key.  Never
    invents an id for a legacy entry.
    """
    pid = str(property_id or "").strip()[:80]
    clean_name = str(name or "").strip()[:120]
    if legacy or not pid:
        return {"kind": "legacy", "name_key": clean_name.casefold()[:120]}
    return {"kind": "stable", "property_id": pid}


_ROLE_FIELD = {
    "director": "director", "producer": "producer", "publisher": "publisher",
    "series": "series", "genre": "genres", "star": "stars",
}
_LIST_FIELDS = ("genres", "stars", "list_tags", "similar_movies")


def _choose(new_status: str, old_status: str) -> str:
    """Pick the value that survives a merge: trusted new value, else old."""
    if new_status in AUTHORITATIVE_STATUSES:
        return "new"
    if old_status in AUTHORITATIVE_STATUSES:
        return "old"
    return "new"


def field_merge(new_status: str, old_status: str, truncated: bool = False) -> dict[str, Any]:
    """Pure per-field merge decision shared with the Rust contract.

    Returns the winner ("new"/"old"), the stored status, whether a truncated
    valid list is unioned with the old set, and the attempt status (always the
    new observation).  Mirrors ``rust/suk-core/src/workmeta.rs::decide``.
    """
    winner = _choose(new_status, old_status)
    status = new_status if winner == "new" else old_status
    union = winner == "new" and bool(truncated) and status == "valid"
    return {"winner": winner, "status": status, "union": union,
            "attempt_status": new_status}


def merged_metadata_status(date_status: str, duration_status: str,
                           new_ms: str, old_ms: str | None) -> str:
    """Pure work-level status decision shared with the Rust contract."""
    if date_status == "valid" and duration_status == "valid":
        return "detail"
    if new_ms in ("detail", "partial") or old_ms in ("detail", "partial"):
        return "partial"
    if old_ms and new_ms in ("list_only", "unknown"):
        return old_ms
    return new_ms


def _props_of(src: dict[str, Any], role: str) -> list[dict[str, Any]]:
    return [dict(p) for p in (src.get("properties") or [])
            if isinstance(p, dict) and p.get("role") == role]


def _union_props(old: list[dict[str, Any]], new: list[dict[str, Any]]) -> list[dict[str, Any]]:
    seen: set[tuple[str, str, str, int]] = set()
    out: list[dict[str, Any]] = []
    for p in [*old, *new]:
        key = (str(p.get("role") or ""), str(p.get("property_id") or ""),
               str(p.get("name") or ""), 1 if p.get("legacy") else 0)
        if key in seen:
            continue
        seen.add(key)
        out.append(p)
    return out


def merge_work(old: dict[str, Any] | None, new: dict[str, Any], *, now: int) -> dict[str, Any]:
    """Field-accurate merge of a new observation into stored work metadata.

    Only authoritative new values replace old ones; a missing/invalid/partial
    response never erases a trusted value.  The newest attempt is recorded on
    every field (attempt_status/attempt_at) while observed_at keeps the time of
    the value that is actually stored.  Truncated lists are unioned instead of
    replacing the stored set so relations/properties are not silently dropped.
    """
    old = old or {}
    old_fields = old.get("fields") if isinstance(old.get("fields"), dict) else {}
    new_fields = normalize_fields(new.get("fields"))
    fields: dict[str, dict[str, Any]] = {}
    use_new: dict[str, bool] = {}
    union_flags: dict[str, bool] = {}
    for field in WORK_FIELDS:
        nf = new_fields.get(field) or {}
        of = old_fields.get(field) if isinstance(old_fields.get(field), dict) else {}
        ns = str(nf.get("status") or "unknown")
        os_ = str(of.get("status") or "")
        fm = field_merge(ns, os_, bool(nf.get("truncated")))
        use_new[field] = fm["winner"] == "new"
        union_flags[field] = bool(fm["union"])
        if use_new[field]:
            fields[field] = {
                "status": ns, "source": nf.get("source", ""), "reason": nf.get("reason", ""),
                "raw_value": nf.get("raw_value"), "truncated": bool(nf.get("truncated")),
                "observed_at": int(now), "revision": None,
                "attempt_status": ns, "attempt_at": int(now),
            }
        else:
            fields[field] = {
                "status": os_, "source": of.get("source", ""), "reason": of.get("reason", ""),
                "raw_value": of.get("raw_value"), "truncated": bool(of.get("truncated")),
                "observed_at": int(of.get("observed_at") or 0),
                "revision": int(of.get("revision") or 1),
                "attempt_status": ns, "attempt_at": int(now),
            }

    def keep_list(field: str, new_list: list[Any], old_list: list[Any]) -> list[Any]:
        if not use_new[field]:
            return list(old_list)
        if union_flags[field]:
            return list(dict.fromkeys([*old_list, *new_list]))
        return list(dict.fromkeys(new_list))

    if use_new["title"]:
        title = str(new.get("title") or "")
        title_source = str(new.get("title_source") or "")
    else:
        title = str(old.get("title") or "")
        title_source = str(old.get("title_source") or "")

    if use_new["date"]:
        release_date = new.get("release_date")
        release_date_raw = new.get("release_date_raw")
        release_precision = new.get("release_precision") or "unknown"
        release_at = new.get("release_at")
    else:
        release_date = old.get("release_date")
        release_date_raw = old.get("release_date_raw")
        release_precision = old.get("release_precision") or "unknown"
        release_at = old.get("release_at")

    if use_new["video_length"]:
        duration_min = new.get("duration_min")
        duration_status = new.get("duration_status") or "unknown"
    else:
        duration_min = old.get("duration_min")
        duration_status = old.get("duration_status") or "unknown"

    if use_new["img"]:
        cover_ref = new.get("cover_ref")
        cover_status = new.get("cover_status") or "none"
    else:
        cover_ref = old.get("cover_ref")
        cover_status = old.get("cover_status") or "none"

    if use_new["image_size"]:
        cover_width = new.get("cover_width")
        cover_height = new.get("cover_height")
    else:
        cover_width = old.get("cover_width")
        cover_height = old.get("cover_height")

    if use_new["samples"]:
        sample_count = new.get("sample_count")
    else:
        sample_count = old.get("sample_count")

    properties: list[dict[str, Any]] = []
    for role, field in _ROLE_FIELD.items():
        new_ps = _props_of(new, role)
        old_ps = _props_of(old, role)
        if not use_new[field]:
            properties.extend(old_ps)
        elif union_flags[field]:
            properties.extend(_union_props(old_ps, new_ps))
        else:
            properties.extend(new_ps)

    new_tags = [str(t).strip() for t in (new.get("tags") or []) if str(t).strip()]
    old_tags = [str(t) for t in (old.get("tags") or [])]
    tags = keep_list("list_tags", new_tags, old_tags)

    new_similar = [str(s).strip() for s in (new.get("similar") or []) if str(s).strip()]
    old_similar = [str(s) for s in (old.get("similar") or [])]
    similar = keep_list("similar_movies", new_similar, old_similar)

    new_ms = str(new.get("metadata_status") or "unknown")
    old_ms = str(old.get("metadata_status") or "")
    metadata_status = merged_metadata_status(
        fields["date"]["status"], fields["video_length"]["status"], new_ms, old_ms or None)

    return {
        "work_key": work_key_for(new.get("work_key") or new.get("work_id") or old.get("work_key")),
        "work_id": str(new.get("work_id") or old.get("work_id") or ""),
        "title": title, "title_source": title_source,
        "release_date": release_date, "release_date_raw": release_date_raw,
        "release_precision": release_precision, "release_at": release_at,
        "duration_min": duration_min, "duration_status": duration_status,
        "cover_ref": cover_ref, "cover_width": cover_width, "cover_height": cover_height,
        "cover_status": cover_status, "sample_count": sample_count,
        "metadata_status": metadata_status,
        "properties": properties, "tags": tags, "similar": similar,
        "fields": fields,
    }


def public_work(work: dict[str, Any], *, version_count: int = 0) -> dict[str, Any]:
    """Typed DTO for cards/details; never includes raw upstream JSON or internal ids."""
    props = []
    for p in work.get("properties") or []:
        props.append({
            "role": p.get("role") or "",
            "property_id": p.get("property_id") or "",
            "name": p.get("name") or "",
            "legacy": bool(p.get("legacy")),
        })
    return {
        "work_key": work.get("work_key") or "",
        "work_id": work.get("work_id") or "",
        "title": work.get("title") or "",
        "title_source": work.get("title_source") or "",
        "release_date": work.get("release_date"),
        "release_precision": work.get("release_precision") or "unknown",
        "duration_min": work.get("duration_min"),
        "duration_status": work.get("duration_status") or "unknown",
        "cover_width": work.get("cover_width"),
        "cover_height": work.get("cover_height"),
        "cover_status": work.get("cover_status") or "none",
        "metadata_status": work.get("metadata_status") or "unknown",
        "metadata_revision": int(work.get("metadata_revision") or 1),
        "observed_at": work.get("observed_at") or 0,
        "attempt_status": work.get("attempt_status") or "",
        "attempt_at": work.get("attempt_at") or 0,
        "properties": props,
        "tags": list(work.get("tags") or []),
        "similar": list(work.get("similar") or []),
        "version_count": int(version_count),
        "metadata_only": int(version_count) == 0,
    }
