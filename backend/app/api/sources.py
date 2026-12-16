from __future__ import annotations

import asyncio
from typing import Any

from fastapi import APIRouter, HTTPException
from fastapi.responses import JSONResponse

from .. import config, feed, net, redact, sites, source_health, sources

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
            return {"source": row, "created": False}
    created = sources.save_source(
        {
            "name": preset["name"],
            "kind": preset["kind"],
            "url": preset["url"],
            "params": dict(preset.get("params") or {}),
        }
    )
    return {"source": created, "created": True}


@router.get("/api/sources/health")
async def get_source_health() -> dict[str, Any]:
    """一次请求返回所有采集源的健康快照；不含 URL/params 等敏感配置。"""
    return source_health.snapshot()


@router.get("/api/sources")
async def list_sources() -> dict[str, Any]:
    items = sources.list_sources()
    return {"items": items, "count": len(items)}


@router.post("/api/sources")
async def create_source(payload: dict[str, Any]) -> dict[str, Any]:
    return {"source": sources.save_source(payload)}


@router.put("/api/sources/{source_id}")
async def update_source(source_id: int, payload: dict[str, Any]) -> dict[str, Any]:
    return {"source": sources.save_source(payload, source_id)}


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


@router.post("/api/sources/{source_id}/test")
async def test_source(source_id: int) -> dict[str, Any]:
    """抓一次并解析，不落库（不改种子、不动封面队列）。"""
    source = sources.get_source(source_id)
    if not source:
        raise HTTPException(status_code=404, detail="source not found")
    try:
        if (source.get("kind") or "nyaa") == "nyaa":
            body, _ctype, _final = await asyncio.wait_for(
                net.get(source["url"], delay=1.0), timeout=config.HTTP_TIMEOUT * 2 + 10
            )
            items = feed.parse_rss(body.decode("utf-8", errors="replace"))
        else:
            items = await asyncio.wait_for(
                sites.fetch(source.get("kind") or "rss", source, limit=20),
                timeout=config.HTTP_TIMEOUT * 2 + 20,
            )
    except Exception as exc:  # noqa: BLE001
        detail = str(exc) or type(exc).__name__
        return {
            "ok": False,
            "error": redact.sanitize_error(detail),
            "advice": redact.advice_for_error(detail),
        }
    sample = [
        {"title": i["title"][:70], "size": i.get("size_bytes", 0), "seeders": i.get("seeders", 0)}
        for i in items[:3]
    ]
    return {"ok": True, "count": len(items), "sample": sample}
