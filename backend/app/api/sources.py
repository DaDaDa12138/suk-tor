from __future__ import annotations

import asyncio
from typing import Any

from fastapi import APIRouter, HTTPException, Query
from fastapi.responses import JSONResponse

from .. import config, feed, net, preflight as preflight_mod, redact, repo_list, sites, source_health, sources

router = APIRouter()


@router.get("/api/sources/presets")
async def list_presets() -> dict[str, Any]:
    """开箱可用的站点源（前端「添加订阅源」里的推荐卡片）。"""
    return {"items": sites.PRESETS, "kinds": [{"key": k, "label": sites.KIND_LABEL[k]} for k in sites.KINDS]}


@router.post("/api/sources/presets/{key}")
async def create_from_preset(key: str) -> dict[str, Any]:
    """按推荐源建一条源；同名已存在就原样返回，不重复建。"""
    preset = next((p for p in sites.PRESETS if p["key"] == key), None)
    if not preset:
        raise HTTPException(status_code=404, detail="preset not found")
    for row in sources.list_sources():
        if row["name"] == preset["name"]:
            return {"source": sources.public_row(row), "created": False}
    created = sources.save_source(
        {
            "name": preset["name"],
            "kind": preset["kind"],
            "url": preset["url"],
            "params": dict(preset.get("params") or {}),
        }
    )
    return {"source": sources.public_row(created), "created": True}


@router.get("/api/sources/health")
async def get_source_health(refresh: bool = False) -> dict[str, Any]:
    """一次请求返回所有采集源的健康快照；不含 URL/params 等敏感配置。

    refresh 只请求在 TTL 允许时重新聚合，不触发采集、不绕过任何退避或闸门；
    TTL 内会返回 refresh_blocked=true 并附缓存版本，前端据此提示。
    """
    return source_health.snapshot_cached(refresh=refresh)


@router.get("/api/sources/health/rounds")
async def get_source_rounds(source_id: int, limit: int = 20, offset: int = 0) -> dict[str, Any]:
    """Read-only paged round evidence for one source (whitelisted counters only)."""
    if not sources.get_source(source_id):
        raise HTTPException(status_code=404, detail="source not found")
    return source_health.rounds_for_source(source_id, limit=limit, offset=offset)


@router.get("/api/sources/health/rounds/{round_id}")
async def get_source_round(round_id: int, source_id: int | None = None) -> dict[str, Any]:
    row = source_health.round_detail(round_id)
    if row is None or (source_id is not None and row.get("source_id") != int(source_id)):
        raise HTTPException(status_code=404, detail="round not found")
    return row


@router.get("/api/sources/{source_id}/coverage")
async def get_source_coverage(
    source_id: int,
    q: str = "",
    sort: str = "date",
    category: str = "",
    scope: str = "",
    min_seeders: int = 0,
    cover: str = "any",
    min_size: int = Query(0, ge=0),
    max_size: int = Query(0, ge=0),
    days: int = Query(0, ge=0, le=365),
    tag: str = "",
    maker: str = "",
    min_rating: float = Query(0, ge=0, le=5),
    max_rating: float = Query(0, ge=0, le=5),
    unrated: bool = False,
    lang: str = "",
    hide_downloaded: bool = False,
    hide_viewed: bool = False,
    include_downloaded: bool = False,
    all_versions: bool = False,
    min_year: int = Query(0, ge=0, le=2100),
    preferred: str = "",
) -> dict[str, Any]:
    """Read-only coverage for one source under the current feed filters."""
    if not sources.get_source(source_id):
        raise HTTPException(status_code=404, detail="source not found")
    cov = repo_list.source_coverage(
        source_id, query=q, sort=sort, category=category, scope=scope,
        min_seeders=min_seeders, cover=cover, min_size=min_size, max_size=max_size,
        days=days, tag=tag, maker=maker, min_rating=min_rating, max_rating=max_rating,
        unrated=unrated, lang=lang, hide_downloaded=hide_downloaded,
        hide_viewed=hide_viewed, include_downloaded=include_downloaded,
        all_versions=all_versions, min_year=min_year,
    )
    key = "preferred" if preferred == "preferred" else "excluded" if preferred == "excluded" else "total"
    cov["views"]["selected"] = cov["views"][key]
    cov["filters"]["preferred"] = preferred
    return cov


@router.get("/api/sources")
async def list_sources() -> dict[str, Any]:
    items = [sources.public_row(row) for row in sources.list_sources()]
    return {"items": items, "count": len(items)}


@router.post("/api/sources")
async def create_source(payload: dict[str, Any]) -> dict[str, Any]:
    return {"source": sources.public_row(sources.save_source(payload))}


@router.put("/api/sources/{source_id}")
async def update_source(source_id: int, payload: dict[str, Any]) -> dict[str, Any]:
    # PUT is used both for full edits and for single-toggle actions. Merge omitted
    # keys from the stored row so toggling enabled never wipes scope/query/category.
    existing = sources.get_source(source_id)
    if not existing:
        raise HTTPException(status_code=404, detail="source not found")
    merged: dict[str, Any] = {
        "name": existing.get("name"),
        "url": existing.get("url"),
        "kind": existing.get("kind"),
        "enabled": existing.get("enabled"),
        "default_category": existing.get("default_category"),
        "params": existing.get("params") or {},
    }
    merged.update(payload)
    return {"source": sources.public_row(sources.save_source(merged, source_id))}


@router.delete("/api/sources/{source_id}")
async def delete_source(source_id: int) -> dict[str, Any]:
    sources.delete_source(source_id)
    return {"ok": True}


@router.post("/api/sources/{source_id}/retry")
async def retry_source(source_id: int) -> JSONResponse:
    """异步单源重试：与轮询共用抓取锁，受全局退避与 JavDB 间隔约束。"""
    result = feed.start_retry(source_id)
    if result.get("ok"):
        return JSONResponse(status_code=202, content=result)
    error = result.get("error") or "retry blocked"
    return JSONResponse(
        status_code=int(result.get("http") or 409),
        content={
            "ok": False,
            "code": result.get("code"),
            "error": error,
            "detail": error,
            "retry_after": int(result.get("retry_after") or 0),
        },
    )


@router.post("/api/sources/preflight")
async def preflight_source(payload: dict[str, Any]) -> dict[str, Any]:
    """Read-only preflight for an unsaved or existing generic feed source.

    No database writes, no business fetch, no qBittorrent call; response
    contains only aggregate capability counts, never titles or URLs.
    """
    source_id = payload.get("id")
    data = dict(payload)
    if source_id not in (None, ""):
        try:
            sid = int(source_id)
        except (TypeError, ValueError):
            raise HTTPException(status_code=400, detail="source id invalid")
        source = sources.get_source(sid)
        if not source:
            raise HTTPException(status_code=404, detail="source not found")
        data.setdefault("url", source.get("url") or "")
        data.setdefault("kind", source.get("kind") or "rss")
    return await preflight_mod.preflight(data)


@router.post("/api/sources/{source_id}/test")
async def test_source(source_id: int) -> dict[str, Any]:
    """Read-only generic feed test. Never writes DB, covers, qB or JavDB state."""
    source = sources.get_source(source_id)
    if not source:
        raise HTTPException(status_code=404, detail="source not found")
    return await preflight_mod.preflight({"url": source.get("url") or "",
                                          "kind": source.get("kind") or "rss"},
                                         source_id=source_id)
