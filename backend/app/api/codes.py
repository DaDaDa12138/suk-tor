"""下载番号台账：查询、手动拉黑、解除、导出。"""
from __future__ import annotations

import asyncio
import csv
import io
import time
import weakref
from collections import OrderedDict
from typing import Any, NamedTuple

from fastapi import APIRouter, HTTPException, Query
from fastapi.responses import Response
from pydantic import BaseModel

from .. import db, identity, repo, selector
from ..numbering import normalize_query, parse_code

router = APIRouter()

# 版本活跃度是网络操作，同一个番号 5 分钟内复用结果，避免用户反复点按钮打 tracker。
# 缓存有上限并按 LRU 淘汰；同一番号的并发请求合并成一次探测，全局并发也限流。
_LIVE_TTL = 300.0
_LIVE_CACHE_MAX = 64
_LIVE_MAX_CONCURRENCY = 4


class _LiveScope(NamedTuple):
    key: str
    source_id: int
    status: str
    aliases: tuple[str, ...]
    exact_request: str

    @property
    def cache_key(self) -> str | _LiveScope:
        if not self.source_id and self.status == "unresolved":
            return f"{self.key}|s0"
        return self


_LiveKey = str | _LiveScope
_LIVE_CACHE: OrderedDict[_LiveKey, tuple[float, dict[str, Any]]] = OrderedDict()
_LIVE_INFLIGHT: dict[_LiveKey, asyncio.Task] = {}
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


def _discard_changed_scopes(scope: _LiveScope) -> None:
    # A -> B -> A must not restore the first A's snapshot. Detach old tasks
    # without cancelling their waiters. Ambiguous siblings can coexist.
    for mapping in (_LIVE_CACHE, _LIVE_INFLIGHT):
        for old in list(mapping):
            if isinstance(old, str):
                stale = not scope.source_id and old == f"{scope.key}|s0" and old != scope.cache_key
            else:
                stale = (old.key == scope.key and old.source_id == scope.source_id
                         and (old.status != scope.status or old.aliases != scope.aliases))
            if stale:
                mapping.pop(old, None)


async def _fetch_live(scope: _LiveScope) -> dict[str, Any]:
    key, source_id, status, alias_keys, exact_request = scope
    async with _live_semaphore():
        kwargs: dict[str, Any] = {"source_id": source_id or None}
        if status == "verified":
            kwargs["alias_keys"] = list(alias_keys)
        if source_id or exact_request:
            kwargs["alias_status"] = status
        rows = selector.version_rows(exact_request or key, **kwargs)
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
            "code_key": key,
            "source_id": source_id or None,
            "items": items,
            "recommended_hash": rec.get("recommended_hash"),
            "threshold": rec.get("threshold"),
            "checked_at": now,
        }
        cache_key = scope.cache_key
        if _LIVE_INFLIGHT.get(cache_key) is asyncio.current_task():
            _LIVE_CACHE[cache_key] = (float(now), payload)
            _LIVE_CACHE.move_to_end(cache_key)
            _prune_live_cache(float(now))
        return payload


def _start_live(scope: _LiveScope) -> asyncio.Task:
    """同一来源、同一身份范围的请求共用一个探测任务。"""
    cache_key = scope.cache_key
    task = _LIVE_INFLIGHT.get(cache_key)
    if task is None or task.done():
        task = asyncio.create_task(_fetch_live(scope))
        _LIVE_INFLIGHT[cache_key] = task

        def _cleanup(done: asyncio.Task) -> None:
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
    # A source display may contain a date as a suffix. Keep the complete
    # query in both the version lookup and the source-scoped live cache.
    raw = code_key.strip()
    if source_id:
        source_key = db.source_lookup_key(raw)
        parsed = (raw.upper(), source_key) if source_key else None
    else:
        parsed = _key_of(code_key)
    if not parsed:
        raise HTTPException(status_code=400, detail="识别不出番号")
    code, key = parsed
    resolved = identity.resolve_alias(raw if source_id and normalize_query(raw) == key else key)
    identity_payload = identity.public_identity(resolved)
    status = resolved["status"]
    alias_keys = ()
    if status == "verified" or (status == "unresolved" and resolved["reason"] == "no_alias_candidate"):
        alias_keys = tuple(sorted(resolved["keys"]))
    exact_request = raw.upper() if status == "ambiguous" else ""
    scope = _LiveScope(key, source_id, status, alias_keys, exact_request)
    _discard_changed_scopes(scope)
    cache_key = scope.cache_key
    response = {"code": code, "identity": identity_payload}
    now = time.time()
    _prune_live_cache(now)
    cached = _LIVE_CACHE.get(cache_key)
    if not refresh and cached and now - cached[0] < _LIVE_TTL:
        _LIVE_CACHE.move_to_end(cache_key)
        return {**cached[1], **response, "cached": True}

    task = _start_live(scope)
    payload = await asyncio.shield(task)
    return {**payload, **response, "cached": False}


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
