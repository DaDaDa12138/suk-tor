"""下载番号台账：查询、手动拉黑、解除、导出。"""
from __future__ import annotations

import csv
import io
from typing import Any

from fastapi import APIRouter, HTTPException, Query
from fastapi.responses import Response
from pydantic import BaseModel

from .. import repo
from ..numbering import normalize_query, parse_code

router = APIRouter()


class CodeBody(BaseModel):
    code: str
    note: str | None = None


def _key_of(text: str) -> tuple[str, str] | None:
    """把用户输入的番号归一成 (展示番号, code_key)。"""
    raw = (text or "").strip()
    if not raw:
        return None
    parsed = parse_code(raw)
    if parsed:
        return parsed
    key = normalize_query(raw)
    if not key:
        return None
    return raw.upper(), key


@router.get("/api/downloaded-codes")
async def list_codes(
    q: str = "",
    page: int = Query(1, ge=1),
    limit: int = Query(50, ge=1, le=200),
) -> dict[str, Any]:
    rows, total = repo.list_downloaded_codes(q.strip(), page=page, limit=limit)
    return {
        "items": rows,
        "total": total,
        "page": page,
        "pages": max(1, (total + limit - 1) // limit),
        "blocked": len(repo.code_blocked_set()),
    }


@router.get("/api/downloaded-codes/export")
async def export_codes() -> Response:
    """导出一份 CSV——用户要的「专门文档」，只读，不参与判定。"""
    rows, _total = repo.list_downloaded_codes(limit=100000)
    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(["code", "code_key", "status", "blocked", "times",
                     "first_at", "last_at", "finished_at", "title"])
    for row in rows:
        writer.writerow([
            row.get("code"), row.get("code_key"), row.get("status"),
            row.get("blocked"), row.get("times"), row.get("first_at"),
            row.get("last_at"), row.get("finished_at") or "", row.get("title") or "",
        ])
    return Response(
        content=buf.getvalue().encode("utf-8-sig"),
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": 'attachment; filename="downloaded-codes.csv"'},
    )


@router.get("/api/downloaded-codes/skips")
async def list_skips(limit: int = Query(50, ge=1, le=500)) -> dict[str, Any]:
    return {"items": repo.list_skips(limit)}


@router.post("/api/downloaded-codes")
async def add_code(body: CodeBody) -> dict[str, Any]:
    """手动拉黑一个番号（不下载也能挡住）。"""
    parsed = _key_of(body.code)
    if not parsed:
        raise HTTPException(status_code=400, detail="识别不出番号，示例：SSIS-858 / FC2-PPV-5004007")
    code, key = parsed
    repo.record_code(key, code, status="manual", title=body.note)
    return {"ok": True, "code": code, "code_key": key}


@router.post("/api/downloaded-codes/unblock-all")
async def unblock_all() -> dict[str, Any]:
    return {"ok": True, "unblocked": repo.unblock_all_codes()}


@router.delete("/api/downloaded-codes/{code_key}")
async def unblock(code_key: str) -> dict[str, Any]:
    if not repo.unblock_code(code_key):
        raise HTTPException(status_code=404, detail="code not found")
    return {"ok": True, "code_key": code_key}
