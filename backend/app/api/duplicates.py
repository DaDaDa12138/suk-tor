"""重复番号总览：哪个番号有多个版本、其中多少行其实是同一份文件。

只读接口——版本弹窗（`/api/feed/code/{code_key}`）负责单个番号的细看，
这里给个全局视角，回答「库里有 527 个多版本番号，其中 392 行是同尺寸重复」。
"""
from __future__ import annotations

from fastapi import APIRouter, Query

from .. import repo

router = APIRouter()


@router.get("/api/duplicates/codes")
def get_duplicates(
    limit: int = Query(50, ge=1, le=500),
    q: str = Query(""),
) -> dict:
    return {
        "summary": repo.duplicate_summary(),
        "items": repo.duplicate_codes(limit=limit, query=q),
    }
