from __future__ import annotations

import re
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


_MAX_POSITIVE_INT_DIGITS = 18


def _positive_int(value: Any, name: str, default: int | None) -> int | None:
    if value is None:
        return default
    if isinstance(value, bool):
        raise HTTPException(status_code=400, detail=f"{name} 必须是正整数")
    if isinstance(value, int):
        if value.bit_length() > 63:
            raise HTTPException(status_code=400, detail=f"{name} 必须是正整数")
        parsed = value
    elif isinstance(value, str):
        text = value.strip()
        if (len(text) > _MAX_POSITIVE_INT_DIGITS
                or not re.fullmatch(r"[0-9]+", text)):
            raise HTTPException(status_code=400, detail=f"{name} 必须是正整数")
        try:
            parsed = int(text)
        except (TypeError, ValueError, OverflowError):
            raise HTTPException(status_code=400, detail=f"{name} 必须是正整数") from None
    else:
        raise HTTPException(status_code=400, detail=f"{name} 必须是正整数")
    if parsed <= 0:
        raise HTTPException(status_code=400, detail=f"{name} 必须是正整数")
    return parsed


@router.post("/api/rules/scan")
async def scan(body: dict[str, Any] | None = None) -> dict[str, Any]:
    """按规则扫最近 N 条（默认 30），补下没下过的。"""
    body = body or {}
    limit = _positive_int(body.get("limit"), "limit", 30)
    raw_rule_id = body.get("rule_id")
    rule_id = _positive_int(raw_rule_id, "rule_id", None) if raw_rule_id is not None else None
    return await rules.scan_history(int(limit or 30), rule_id)


@router.get("/api/rules/hits")
async def list_hits(limit: int = 50) -> dict[str, Any]:
    return {"items": rules.recent_hits(max(1, min(limit, 200)))}
