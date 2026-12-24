"""下载番号台账：查询、手动拉黑、解除、导出。"""
from __future__ import annotations

import asyncio
import csv
import io
import time
import weakref
from collections import OrderedDict
from typing import Any

from fastapi import APIRouter, HTTPException, Query
from fastapi.responses import Response
from pydantic import BaseModel

from .. import identity, repo, selector
from ..numbering import normalize_query, parse_code

router = APIRouter()

# 版本活跃度是网络操作，同一个番号 5 分钟内复用结果，避免用户反复点按钮打 tracker。
# 缓存有上限并按 LRU 淘汰；同一番号的并发请求合并成一次探测，全局并发也限流。
_LIVE_TTL = 300.0
_LIVE_CACHE_MAX = 64
_LIVE_MAX_CONCURRENCY = 4
_LIVE_CACHE: "OrderedDict[str, tuple[float, dict[str, Any]]]" = OrderedDict()
_LIVE_INFLIGHT: dict[str, asyncio.Task] = {}
_LIVE_SEMAPHORES: "weakref.WeakKeyDictionary[asyncio.AbstractEventLoop, asyncio.Semaphore]" = (
    weakref.WeakKeyDictionary()
)


def _prune_live_cache(now: float) -> None:
    """清掉过期条目，再按 LRU 淘汰最久未使用的，保证缓存不会无限增长。"""
    expired = [k for k, (at, _) in _LIVE_CACHE.items() if now - at >= _LIVE_TTL]
    for k in expired:
        _LIVE_CACHE.pop(k, None)
    while len(_LIVE_CACHE) > _LIVE_CACHE_MAX:
        _LIVE_CACHE.popitem(last=False)


def _live_semaphore() -> asyncio.Semaphore:
    """每个事件循环一个信号量（测试里不同 loop 不能共用 asyncio 原语）。"""
    loop = asyncio.get_running_loop()
    sem = _LIVE_SEMAPHORES.get(loop)
    if sem is None:
        sem = asyncio.Semaphore(_LIVE_MAX_CONCURRENCY)
        _LIVE_SEMAPHORES[loop] = sem
    return sem


async def _fetch_live(code: str, key: str, source_id: int = 0,
                      alias_keys: list[str] | None = None,
                      identity_payload: dict[str, Any] | None = None) -> dict[str, Any]:
    cache_key = f"{key}|s{source_id or 0}"
    async with _live_semaphore():
        kwargs: dict[str, Any] = {"source_id": source_id or None}
        if alias_keys and len(alias_keys) > 1:
            kwargs["alias_keys"] = alias_keys
        rows = selector.version_rows(key, **kwargs)
        in_range = [r for r in rows if selector.size_eligible(r.get("size_bytes"))]
        stats = await selector.live_stats(in_range) if in_range else {}
        now = int(time.time())
        rec = selector.recommend(rows, stats, now=now)
        opts_by_hash = selector.source_options(rec["items"], stats, now=now)
        for row in rec["items"]:
            row["source_options"] = opts_by_hash.get(str(row.get("infohash") or "").lower(), [])
        items = rec["items"]
        # Best sendable first, then remaining versions; hash ascending stable tie-break.
        items.sort(key=lambda r: str(r.get("infohash") or ""))
        items.sort(key=selector.sort_key, reverse=True)
        payload = {
            "code": code,
            "code_key": key,
            "source_id": source_id or None,
            "items": items,
            "recommended_hash": rec.get("recommended_hash"),
            "threshold": rec.get("threshold"),
            "checked_at": now,
            "identity": identity_payload or {},
        }
        _LIVE_CACHE[cache_key] = (float(now), payload)
        _LIVE_CACHE.move_to_end(cache_key)
        _prune_live_cache(float(now))
        return payload

def _start_live(code: str, key: str, source_id: int = 0,
                alias_keys: list[str] | None = None,
                identity_payload: dict[str, Any] | None = None) -> asyncio.Task:
    """同一番号 + 同一来源只跑一个探测任务；后来者等待同一个 Future 的结果。"""
    cache_key = f"{key}|s{source_id or 0}"
    task = _LIVE_INFLIGHT.get(cache_key)
    if task is None or task.done():
        task = asyncio.create_task(_fetch_live(code, key, source_id, alias_keys, identity_payload))
        _LIVE_INFLIGHT[cache_key] = task

        def _cleanup(done: asyncio.Task, cache_key: str = cache_key) -> None:
            if _LIVE_INFLIGHT.get(cache_key) is done:
                _LIVE_INFLIGHT.pop(cache_key, None)
            if not done.cancelled():
                # 取走异常，避免没人等待时出现 "Task exception was never retrieved"
                done.exception()

        task.add_done_callback(_cleanup)
    return task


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


@router.get("/api/codes/{code_key}/live")
async def code_live(code_key: str, refresh: int = 0, source_id: int = 0) -> dict[str, Any]:
    """按需探测同番号版本的实时做种数，返回 1–10 GiB 规则下的排序、排除原因与推荐（手动选版本用）。"""
    parsed = _key_of(code_key)
    if not parsed:
        raise HTTPException(status_code=400, detail="识别不出番号")
    code, key = parsed
    resolved = identity.resolve_alias(key)
    identity_payload = identity.public_identity(resolved)
    alias_keys = list(resolved.get("keys") or [key])
    now = time.time()
    _prune_live_cache(now)
    cache_key = f"{key}|s{source_id or 0}"
    cached = _LIVE_CACHE.get(cache_key)
    if not refresh and cached and now - cached[0] < _LIVE_TTL:
        _LIVE_CACHE.move_to_end(cache_key)
        return {**cached[1], "cached": True, "identity": identity_payload}

    task = _start_live(code, key, source_id, alias_keys, identity_payload)
    payload = await asyncio.shield(task)
    return {**payload, "cached": False}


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
