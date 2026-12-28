from __future__ import annotations

import asyncio
import hashlib
import json
import sqlite3
from typing import Any

from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.responses import JSONResponse

from .. import auth, config, discovery, feed, net, preflight as preflight_mod, redact, repo_list, sites, smart, source_health, sources, watchlist, workmeta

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
    try:
        row = source_health.round_detail(round_id)
    except sqlite3.Error as exc:
        raise HTTPException(status_code=503, detail="round temporarily unavailable") from exc
    if row is None or (source_id is not None and row.get("source_id") != int(source_id)):
        raise HTTPException(status_code=404, detail="round not found")
    return row


@router.get("/api/sources/{source_id}/coverage")
async def get_source_coverage(
    source_id: int,
    request: Request,
    q: str = "",
    sort: str = "date",
    category: str = "",
    scope: str = "",
    min_seeders: int = Query(0, ge=0),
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
    filter: str = "",
    code: str = "",
    infohash: str = "",
    window_anchor: int = Query(0, ge=0),
    history: str = "",
    discover: str = "",
    watch: bool = False,
    work_prop: str = "",
    work_prop_mode: str = "all",
) -> dict[str, Any]:
    """Read-only coverage for one source under the current feed filters.

    The same query contract, same server-side anchor and one SQLite snapshot
    as the feed. Explicit false/0 values are echoed back, not dropped.
    """
    if not sources.get_source(source_id):
        raise HTTPException(status_code=404, detail="source not found")
    if preferred not in ("", "all", "preferred", "excluded"):
        raise HTTPException(status_code=400, detail="invalid preferred view")
    if sort not in repo_list.SORTS:
        raise HTTPException(status_code=400, detail="invalid sort")
    if cover not in ("any", "yes", "no"):
        raise HTTPException(status_code=400, detail="invalid cover filter")
    if min_size and max_size and min_size > max_size:
        raise HTTPException(status_code=400, detail="min_size must not exceed max_size")
    if min_rating and max_rating and min_rating > max_rating:
        raise HTTPException(status_code=400, detail="min_rating must not exceed max_rating")
    if work_prop_mode not in ("all", "any"):
        raise HTTPException(status_code=400, detail="invalid work_prop_mode")
    work_prop = work_prop.strip()
    if work_prop:
        for token in [x.strip() for x in work_prop.split(",") if x.strip()]:
            role, sep, pid = token.partition(":")
            if not sep or role not in workmeta.PROPERTY_ROLES or not pid.strip():
                raise HTTPException(status_code=400, detail="invalid work_prop")
    history = history if history in smart.HISTORY_FILTERS else ""
    try:
        discover = discovery.normalize_discover(discover)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    watch_user = (auth.current_user(request) or "local") if watch else ""
    watch_rev = watchlist.watch_revision(watch_user) if watch else ""
    qb_hashes = None
    if history == "in_qb":
        from . import downloads as downloads_api
        qb_hashes, qb_error = await downloads_api.qb_readonly_snapshot()
        if qb_hashes is None:
            return JSONResponse(status_code=503, content={
                "ok": False, "code": "qb_unavailable",
                "error": "无法读取 qBittorrent 当前任务，不能确认「当前 qB 中」。",
                "detail": qb_error,
            })
    cov = await asyncio.to_thread(
        repo_list.source_coverage,
        source_id,
        query=q,
        sort=sort,
        category=category,
        scope=scope,
        min_seeders=min_seeders,
        cover=cover,
        min_size=min_size,
        max_size=max_size,
        days=days,
        tag=tag,
        maker=maker,
        min_rating=min_rating,
        max_rating=max_rating,
        unrated=unrated,
        lang=lang if lang in ("zh", "src") else "",
        hide_downloaded=hide_downloaded,
        hide_viewed=hide_viewed,
        include_downloaded=include_downloaded,
        all_versions=all_versions,
        min_year=min_year,
        filter_id=filter if filter in ("0", "1", "2") else "",
        code=code.strip(),
        infohash=infohash.strip().lower(),
        window_anchor=window_anchor,
        history=history,
        discover=discover,
        watch_user=watch_user,
        watch_rev=watch_rev,
        qb_hashes=qb_hashes,
        work_prop=work_prop,
        work_prop_mode=work_prop_mode,
    )
    key = "preferred" if preferred == "preferred" else "excluded" if preferred == "excluded" else "total"
    selected = cov["views"][key]
    cov["views"]["selected"] = selected
    cov["funnel"]["selected_groups"] = selected
    cov["funnel"]["view_excluded_groups"] = max(0, cov["views"]["total"] - selected)
    cov["filters"]["preferred"] = preferred
    cov["filters"]["watch"] = bool(watch)
    cov["filters"]["window_anchor"] = cov["filters"].get("window_anchor", window_anchor)
    cov["filters"]["work_prop"] = work_prop
    cov["filters"]["work_prop_mode"] = work_prop_mode
    cov["metadata"]["capabilities"] = list(workmeta.CAPABILITIES)
    cov["metadata"]["field_labels"] = workmeta.FIELD_LABELS
    sig_payload = {"source_id": source_id, "filters": cov["filters"],
                   "selected": selected, "view": key}
    cov["query_signature"] = hashlib.sha256(
        json.dumps(sig_payload, sort_keys=True, ensure_ascii=False, default=str).encode("utf-8")
    ).hexdigest()[:16]
    return cov

@router.get("/api/sources/{source_id}/works")
async def list_source_works(
    source_id: int,
    q: str = "",
    role: str = "",
    property_id: str = "",
    metadata_only: bool = False,
    status: str = "",
    limit: int = Query(50, ge=1, le=100),
    offset: int = Query(0, ge=0),
) -> dict[str, Any]:
    """Source-scoped work metadata, including metadata-only rows.

    The route never fetches upstream data and never creates a version.  It is
    the read-only entry used by the workbench and local property filters.
    ``status`` filters the work-level metadata_status; the summary covers the
    active source/filter scope so tabs can show all metadata states.
    """
    if not sources.get_source(source_id):
        raise HTTPException(status_code=404, detail="source not found")
    if role and role not in workmeta.PROPERTY_ROLES:
        raise HTTPException(status_code=400, detail="invalid property role")
    status = str(status or "").strip()
    if status and status not in repo_list.WORK_METADATA_STATUSES:
        raise HTTPException(status_code=400, detail="invalid work status")
    data = await asyncio.to_thread(
        repo_list.list_source_works, source_id,
        query=q, role=role, property_id=property_id,
        metadata_only=metadata_only, status=status, limit=limit, offset=offset,
    )
    data["capabilities"] = list(workmeta.CAPABILITIES)
    data["field_labels"] = workmeta.FIELD_LABELS
    data["status_labels"] = workmeta.WORK_STATUS_LABELS
    return data


@router.get("/api/sources/{source_id}/works/{work_key}")
async def get_source_work(source_id: int, work_key: str) -> dict[str, Any]:
    """One work's metadata, field evidence and local version rows (read-only)."""
    if not sources.get_source(source_id):
        raise HTTPException(status_code=404, detail="source not found")
    data = await asyncio.to_thread(repo_list.get_source_work, source_id, work_key)
    if data is None:
        raise HTTPException(status_code=404, detail="work not found")
    data["capabilities"] = list(workmeta.CAPABILITIES)
    data["field_labels"] = workmeta.FIELD_LABELS
    data["status_labels"] = workmeta.WORK_STATUS_LABELS
    return data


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
