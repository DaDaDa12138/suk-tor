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
FIELD_STATUSES = (
    "valid", "missing", "invalid", "conflict", "unknown", "excluded", "not_supported",
)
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
        "route": "GET /api/movies/search", "name": "作品搜索", "status": "fixture_only",
        "scope": "本地搜索已授权元数据；真实上游搜索待管理员确认范围",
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
        }
    return out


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
        "properties": props,
        "tags": list(work.get("tags") or []),
        "similar": list(work.get("similar") or []),
        "version_count": int(version_count),
        "metadata_only": int(version_count) == 0,
    }
