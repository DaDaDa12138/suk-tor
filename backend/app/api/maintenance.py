from __future__ import annotations

import asyncio
from typing import Any

from fastapi import APIRouter, HTTPException

from .. import maintenance

router = APIRouter()


@router.get("/api/maintenance")
async def get_stats() -> dict[str, Any]:
    return await asyncio.to_thread(maintenance.stats)


@router.get("/api/maintenance/overview")
async def get_overview(refresh: bool = False) -> dict[str, Any]:
    """Read-only data & maintenance workbench snapshot (bounded cache)."""
    return await asyncio.to_thread(maintenance.overview, None, refresh)


@router.post("/api/maintenance/run")
async def run_now(body: dict[str, Any] | None = None) -> dict[str, Any]:
    body = body or {}
    days = body.get("retain_days")
    return await asyncio.to_thread(
        maintenance.run,
        None if days is None else int(days),
        vacuum=bool(body.get("vacuum", True)),
        dry_run=bool(body.get("dry_run", False)),
    )


@router.get("/api/backup")
async def list_backups() -> dict[str, Any]:
    return await asyncio.to_thread(maintenance.backup_list)


@router.post("/api/backup")
async def create_backup(body: dict[str, Any] | None = None) -> dict[str, Any]:
    body = body or {}
    keep = body.get("keep")
    media = body.get("media")
    try:
        return await asyncio.to_thread(
            maintenance.run_backup,
            None if keep is None else int(keep),
            None if media is None else bool(media),
        )
    except FileNotFoundError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except OSError as exc:
        raise HTTPException(status_code=500, detail=f"写备份失败：{exc}") from exc


@router.post("/api/backup/verify")
async def verify_backup(body: dict[str, Any]) -> dict[str, Any]:
    name = str(body.get("name") or "").strip()
    if not name:
        raise HTTPException(status_code=400, detail="缺少备份文件名")
    try:
        return await asyncio.to_thread(maintenance.verify_backup, name)
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=f"找不到备份：{name}") from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
