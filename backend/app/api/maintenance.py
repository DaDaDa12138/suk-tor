from __future__ import annotations

from typing import Any

from fastapi import APIRouter

from .. import maintenance

router = APIRouter()


@router.get("/api/maintenance")
async def get_stats() -> dict[str, Any]:
    return maintenance.stats()


@router.post("/api/maintenance/run")
async def run_now(body: dict[str, Any] | None = None) -> dict[str, Any]:
    body = body or {}
    days = body.get("retain_days")
    return maintenance.run(
        None if days is None else int(days),
        vacuum=bool(body.get("vacuum", True)),
        dry_run=bool(body.get("dry_run", False)),
    )
