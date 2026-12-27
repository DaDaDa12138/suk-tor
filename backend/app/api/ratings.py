"""JavDB 观众评分的对外接口：看统计、手动补一批、单个番号现取、忘掉重抓。

补抓是「慢且贵」的操作（搜索端点连打几次就 403），所以这两个写接口都是
**手动触发一次小批量**：默认 `rating.batch`（15 个），上限 200，且仍然受
每日预算与全局退避约束——超额时返回 `blocked=True` 和一句能直接显示的理由。
"""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel

from .. import ratings, repo
from ..numbering import normalize_query

router = APIRouter()


class BackfillBody(BaseModel):
    limit: int | None = None


@router.get("/api/ratings")
def get_ratings(limit: int = Query(20, ge=1, le=100)) -> dict:
    """覆盖度 + 队列状态 + 前 N 个待抓番号。"""
    return {
        "summary": ratings.status(),
        "pending": repo.codes_needing_rating(limit),
        "top": repo.top_rated(min(limit, 10)),
    }


@router.post("/api/ratings/backfill")
async def post_backfill(body: BackfillBody | None = None) -> dict:
    """立刻跑一小批（同步等待，最慢也就 limit × 4 秒）。"""
    limit = (body.limit if body else None) or 0
    try:
        result = await ratings.backfill(limit or None)
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(status_code=500, detail=f"补抓失败：{exc}") from exc
    return {"ok": not result.get("blocked"), **result}


@router.post("/api/ratings/{code_key}")
async def post_one(code_key: str, url: str | None = Query(None, description="已知的 JavDB 详情页")) -> dict:
    """现取一个番号（详情弹窗「现在取分」）。"""
    key = normalize_query(code_key) or code_key.strip()
    if not key:
        raise HTTPException(status_code=400, detail="缺少番号")
    try:
        one: dict[str, Any] = await ratings.fetch_one(key, url)
    except ratings.Blocked as exc:
        wait = max(1, int(getattr(exc, "retry_after", 0) or 0), ratings.blocked_remaining())
        raise HTTPException(status_code=429, detail=f"JavDB 正在限流，{wait} 秒后再试") from exc
    except ratings.BudgetExhausted as exc:
        raise HTTPException(status_code=429, detail=str(exc)) from exc
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(status_code=500, detail=f"取分失败：{exc}") from exc
    if one["status"] == "missing" and not one.get("url"):
        raise HTTPException(status_code=404, detail=f"JavDB 上没有找到 {key}")
    return {"ok": one["status"] == "ok", **one}


@router.delete("/api/ratings/{code_key}")
def delete_one(code_key: str) -> dict:
    """忘掉一条记录，让它在下一轮重新排队。"""
    key = normalize_query(code_key) or code_key.strip()
    if not repo.forget_rating(key):
        raise HTTPException(status_code=404, detail="没有这条评分记录")
    return {"ok": True}
