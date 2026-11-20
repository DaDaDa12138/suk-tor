from __future__ import annotations

from typing import Any

from fastapi import APIRouter, HTTPException

from .. import rules

router = APIRouter()


@router.get("/api/rules")
async def list_rules() -> dict[str, Any]:
    return {"items": rules.list_rules(), "hits": rules.recent_hits(30)}


@router.post("/api/rules")
async def create_rule(body: dict[str, Any]) -> dict[str, Any]:
    return {"ok": True, "rule": rules.save_rule(body)}


@router.put("/api/rules/{rule_id}")
async def update_rule(rule_id: int, body: dict[str, Any]) -> dict[str, Any]:
    try:
        return {"ok": True, "rule": rules.save_rule(body, rule_id)}
    except KeyError as exc:
        raise HTTPException(status_code=404, detail="rule not found") from exc


@router.delete("/api/rules/{rule_id}")
async def delete_rule(rule_id: int) -> dict[str, Any]:
    if not rules.delete_rule(rule_id):
        raise HTTPException(status_code=404, detail="rule not found")
    return {"ok": True}


@router.post("/api/rules/preview")
async def preview_rule(body: dict[str, Any]) -> dict[str, Any]:
    """试跑：不真的加种，只返回会命中多少条（拿最近的 500 条扫）。"""
    return rules.preview(body)


@router.post("/api/rules/scan")
async def scan(body: dict[str, Any] | None = None) -> dict[str, Any]:
    """按规则扫最近 N 条（默认 30），补下没下过的。"""
    body = body or {}
    limit = int(body.get("limit") or 30)
    rule_id = body.get("rule_id")
    return await rules.scan_history(limit, int(rule_id) if rule_id else None)


@router.get("/api/rules/hits")
async def list_hits(limit: int = 50) -> dict[str, Any]:
    return {"items": rules.recent_hits(max(1, min(limit, 200)))}
