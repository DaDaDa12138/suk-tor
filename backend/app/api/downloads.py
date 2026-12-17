from __future__ import annotations

import asyncio
import hashlib
import json
import re
import time
from typing import Any

from fastapi import APIRouter, HTTPException, Request, Response
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict

from .. import deferred, feed, notify, qbit, redact, repo, selector, settings_store

router = APIRouter()

_shared: qbit.QbitClient | None = None
_shared_key: tuple[str, str, str] | None = None
_recent: dict[str, float] = {}
_CACHE_TTL = 5.0
_cache: dict[str, Any] = {"key": None, "at": 0.0, "rows": None}


def invalidate_cache() -> None:
    _cache["at"] = 0.0
    _cache["rows"] = None


def shared_client() -> qbit.QbitClient:
    global _shared, _shared_key
    key = settings_store.qbit_credentials()
    if _shared is None or _shared_key != key:
        if _shared is not None:
            asyncio.create_task(_shared.close())
        _shared = qbit.QbitClient(*key)
        _shared_key = key
    return _shared


def reset_shared() -> None:
    global _shared, _shared_key
    if _shared is not None:
        asyncio.create_task(_shared.close())
    _shared = None
    _shared_key = None


class DownloadRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    infohash: str
    savepath: str | None = None
    category: str | None = None


class RetryRequest(BaseModel):
    action: str = "retry"


_HASH_RE = re.compile(r"^[0-9a-f]{40}$")


def _safe_detail(value: Any) -> str:
    return redact.sanitize_error(value, limit=240)


async def _find_duplicate(client: qbit.QbitClient, row: dict[str, Any]) -> str:
    """Tri-state duplicate check: present / absent / unknown.

    Only the exact same infohash is a strong duplicate. Approximate-size siblings
    are hints, never a block. A failed read must never fall through to submit.
    """
    try:
        rows = await client.info()
    except Exception:  # noqa: BLE001
        return "unknown"
    target = (row.get("infohash") or "").lower()
    return "present" if target in {
        str(item.get("hash") or "").lower() for item in rows
    } else "absent"


def _err(status: int, code: str, error: str, **extra: Any) -> JSONResponse:
    content: dict[str, Any] = {"ok": False, "code": code, "error": error, "detail": error}
    content.update(extra)
    return JSONResponse(status_code=status, content=content)


def _policy_error(item: dict[str, Any]) -> JSONResponse:
    reason = item.get("reason_text") or "该版本不符合发送策略"
    code = "policy_rejected"
    reasons = item.get("reasons") or []
    if "size_unknown" in reasons:
        code = "size_unknown"
    elif "size_out_of_range" in reasons:
        code = "size_out_of_range"
    elif "source_or_code_mismatch" in reasons:
        code = "source_mismatch"
    return _err(400, code, reason)


def _possible_duplicates(row: dict[str, Any]) -> list[dict[str, Any]]:
    try:
        return repo.payload_siblings(row.get("payload_key"), str(row.get("infohash") or "").lower())
    except Exception:  # noqa: BLE001
        return []


@router.post("/api/downloads")
async def add_download(body: DownloadRequest) -> Any:
    """Explicit one-shot submit of an exact infohash.

    A failed immediate send NEVER creates or updates an authorized deferred
    record. Waiting for a version is a separate, explicit user choice via
    POST /api/deferred/wait. Machine-readable codes let the UI branch without
    matching localized prose.
    """
    infohash = str(body.infohash or "").strip().lower()
    if not _HASH_RE.fullmatch(infohash):
        return _err(400, "invalid_infohash", "infohash 无效")
    row = repo.get(infohash)
    if not row:
        return _err(404, "not_found", "torrent not found")

    settings = settings_store.get_all()
    savepath = body.savepath if body.savepath is not None else str(settings.get("qbit.savepath") or "")
    category = body.category if body.category is not None else str(settings.get("qbit.category") or "")

    prescreen = selector.recommend([row], {}, threshold=selector.min_seeders())
    item = prescreen["items"][0]
    if not item.get("eligible"):
        return _policy_error(item)

    magnet = row.get("magnet") or ""
    if not magnet or "tr=" not in magnet:
        magnet = feed.build_magnet(infohash, row.get("title") or infohash)
    client = shared_client()

    async with deferred.mutation_lock():
        # Re-read inside the shared mutation boundary: a source may have been
        # removed or metadata corrected between the request and this point.
        row = repo.get(infohash)
        if not row:
            return _err(404, "not_found", "torrent not found")
        duplicate = await _find_duplicate(client, row)
        if duplicate == "unknown":
            return _err(503, "duplicate_check_unavailable",
                        "暂时无法读取 qBittorrent 任务列表，未提交种子；请稍后重试")
        if duplicate == "present":
            reason = "已在 qBittorrent 任务列表里"
            repo.log_download(
                infohash, qbit_hash=infohash, savepath=savepath, category=category,
                status="exists", error=reason,
            )
            repo.record_code_for(infohash, status="exists")
            deferred.mark(infohash, "sent", error=reason)
            return {"ok": True, "infohash": infohash, "name": row.get("title"),
                    "already": True, "reason": reason}

        try:
            stats = await selector.live_stats([row])
        except Exception:  # noqa: BLE001 - probe failure is unknown, not "0 seeders"
            stats = {}
        stat = stats.get(infohash)
        if stat is None:
            return _err(409, "probe_unknown",
                        "未确认到该版本的 tracker 做种信息，未提交种子；可明确选择等待此版本并发送")
        decision = selector.recommend([row], stats, threshold=selector.min_seeders())
        decided = decision["items"][0]
        if not decided.get("eligible"):
            return _policy_error(decided)
        if not decided.get("sendable"):
            reason = decided.get("reason_text") or "当前未确认足够做种"
            return _err(409, "availability_insufficient",
                        f"{reason}；未提交种子，也未自动登记候补。可明确选择等待此版本并发送")

        try:
            if category:
                await client.ensure_category_exists(category)
            added = await client.add(magnet, savepath=savepath, category=category)
        except Exception as exc:  # noqa: BLE001 - timeout may already have delivered; verify read-only
            safe = _safe_detail(str(exc))
            try:
                current = await client.info()
                present = {str(x.get("hash") or "").lower() for x in current}
            except Exception:  # noqa: BLE001 - cannot tell whether the submit landed
                repo.log_download(
                    infohash, qbit_hash=None, savepath=savepath, category=category,
                    status="uncertain", error=safe,
                )
                return _err(504, "submit_uncertain",
                            f"发送结果未确认，且无法读取 qB 任务列表复核：{safe}。请先在 qB 中检查，勿盲目重复提交")
            if infohash in present:
                reason = "发送异常后确认 qB 中已存在"
                repo.log_download(
                    infohash, qbit_hash=infohash, savepath=savepath, category=category,
                    status="exists", error=reason,
                )
                repo.record_code_for(infohash, status="exists")
                deferred.mark(infohash, "sent", error=reason)
                _recent[infohash] = time.time()
                invalidate_cache()
                return {"ok": True, "infohash": infohash, "name": row.get("title"),
                        "already": True, "reason": reason}
            repo.log_download(
                infohash, qbit_hash=None, savepath=savepath, category=category,
                status="failed", error=safe,
            )
            return _err(502, "add_failed", f"qBittorrent 未接受该种子：{safe}")

        repo.log_download(
            infohash, qbit_hash=infohash, savepath=savepath,
            category=category, status="added",
        )
        repo.record_code_for(infohash, status="added")
        deferred.mark(infohash, "sent", error="手动发送成功")
        _recent[infohash] = time.time()
        invalidate_cache()
        possible = _possible_duplicates(row)
        return {
            "ok": True,
            "infohash": infohash,
            "name": row.get("title"),
            "already": not added,
            "possible_duplicates": [m.get("infohash") for m in possible],
        }


# Legacy control endpoints are intentionally gone. They return an explicit 403/410
# (auth still applies globally) and never reach qBittorrent.
@router.post("/api/downloads/limit")
async def set_global_limit_legacy(body: dict[str, Any] | None = None) -> JSONResponse:
    return JSONResponse(status_code=410, content={
        "ok": False, "code": "qbit_control_removed",
        "error": "全局限速设置已移除；qBittorrent 配置只读，请在 qBittorrent 中自行管理",
    })


@router.post("/api/downloads/{infohash}/limit")
async def set_limit(infohash: str, body: dict[str, Any] | None = None) -> JSONResponse:
    return JSONResponse(status_code=410, content={
        "ok": False, "code": "qbit_control_removed",
        "error": "qBittorrent 仅支持只读查询与提交种子；限速请在 qBittorrent 中自行管理",
    })


@router.post("/api/downloads/bulk")
async def bulk_action(body: dict[str, Any] | None = None) -> JSONResponse:
    return JSONResponse(status_code=410, content={
        "ok": False, "code": "qbit_control_removed",
        "error": "批量暂停/继续已移除；本应用只读查询并提交种子，任务控制请在 qBittorrent 中操作",
    })


@router.post("/api/downloads/filter-all")
async def filter_all() -> JSONResponse:
    return JSONResponse(status_code=410, content={
        "ok": False, "code": "qbit_control_removed",
        "error": "视频过滤（跳过文件）已移除，不再修改 qBittorrent 任务文件优先级",
    })


@router.post("/api/downloads/{infohash}/filter")
async def apply_filter(infohash: str) -> JSONResponse:
    return JSONResponse(status_code=410, content={
        "ok": False, "code": "qbit_control_removed",
        "error": "视频过滤（跳过文件）已移除，不再修改 qBittorrent 任务文件优先级",
    })


@router.post("/api/downloads/{infohash}/stop")
async def stop_download(infohash: str) -> JSONResponse:
    return JSONResponse(status_code=410, content={
        "ok": False, "code": "qbit_control_removed",
        "error": "暂停任务已移除；请在 qBittorrent 中操作",
    })


@router.post("/api/downloads/{infohash}/start")
async def start_download(infohash: str) -> JSONResponse:
    return JSONResponse(status_code=410, content={
        "ok": False, "code": "qbit_control_removed",
        "error": "继续任务已移除；请在 qBittorrent 中操作",
    })


@router.delete("/api/downloads/{infohash}")
async def delete_download(infohash: str, delete_files: bool = False) -> JSONResponse:
    return JSONResponse(status_code=410, content={
        "ok": False, "code": "qbit_control_removed",
        "error": "删除任务已移除；本应用不会删除 qBittorrent 任务或文件",
    })


@router.get("/api/deferred")
async def list_deferred(status: str = "waiting", limit: int = 100, offset: int = 0,
                        q: str = "", sort: str = "next_at") -> dict[str, Any]:
    try:
        page = deferred.list_page(status=status, limit=limit, offset=offset, q=q, sort=sort)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=_safe_detail(str(exc))) from exc
    return {
        "ok": True,
        "stats": deferred.stats(),
        "items": deferred.public_items(page["items"]),
        "total": page["total"],
        "limit": page["limit"],
        "offset": page["offset"],
        "status": page["status"],
        "q": page["q"],
        "sort": page["sort"],
        "has_more": page["has_more"],
    }


class WaitRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    infohash: str


@router.post("/api/deferred/wait")
async def wait_deferred(body: WaitRequest) -> JSONResponse:
    """User explicitly chooses to wait for this exact hash (e.g. a higher-quality
    candidate that is not yet verified available). Never a general auto-send grant."""
    infohash = str(body.infohash or "").strip().lower()
    if not _HASH_RE.fullmatch(infohash):
        raise HTTPException(status_code=400, detail="infohash 无效")
    row = repo.get(infohash)
    if not row:
        raise HTTPException(status_code=404, detail="torrent not found")
    evaluated = selector.evaluate([row], {})[0]
    if not evaluated.get("eligible"):
        raise HTTPException(status_code=400, detail=evaluated.get("reason_text") or "该版本不符合候补策略")
    result = await deferred.register_wait(row)
    if not result.get("ok"):
        raise HTTPException(status_code=int(result.get("http") or 400),
                            detail=result.get("error") or "登记候补失败")
    return JSONResponse(status_code=202, content={
        "ok": True,
        "infohash": infohash,
        "started": bool(result.get("started")),
        "action": result.get("action"),
        "item": result.get("item"),
    })


@router.delete("/api/deferred/{infohash}")
async def cancel_deferred(infohash: str) -> dict[str, Any]:
    result = await deferred.cancel(infohash.lower())
    if not result.get("ok"):
        raise HTTPException(status_code=int(result.get("http") or 400),
                            detail=result.get("error") or "取消失败")
    return {
        "ok": True,
        "infohash": infohash.lower(),
        "item": result.get("item"),
        "already": bool(result.get("already")),
    }


@router.post("/api/deferred/{infohash}/retry")
async def retry_deferred(infohash: str,
                         body: RetryRequest | None = None) -> JSONResponse:
    action = (body.action if body is not None else "retry") or "retry"
    result = await deferred.retry(infohash.lower(), action=action)
    if not result.get("ok"):
        raise HTTPException(status_code=int(result.get("http") or 400),
                            detail=result.get("error") or "重试失败")
    return JSONResponse(status_code=202, content={
        "ok": True,
        "infohash": infohash.lower(),
        "started": bool(result.get("started")),
        "action": result.get("action"),
        "item": result.get("item"),
    })


def _sync_ledger(rows: list[dict[str, Any]], local: list[str], found: set[str]) -> set[str]:
    local_set = set(local)
    completed: list[str] = []
    known = repo.known_hashes(h for h in found if h not in local_set)
    progress: list[tuple[str, float]] = []
    last_progress: dict[str, float] = {}
    for row in rows:
        h = (row.get("hash") or "").lower()
        if not h:
            continue
        value = float(row.get("progress") or 0)
        last_progress[h] = value
        if h in local_set:
            progress.append((h, value))
            if value >= 0.999:
                completed.append(h)
        elif h in known:
            done = value >= 0.999
            if repo.adopt_download(
                h,
                savepath=str(row.get("save_path") or ""),
                category=str(row.get("category") or ""),
                status="completed" if done else "added",
            ):
                local_set.add(h)
                progress.append((h, value))
        elif value >= 0.999:
            progress.append((h, value))
    if progress:
        repo.set_download_progress(progress)
    if completed:
        notify.mark_completed_many(completed)
    now = time.time()
    stale = [h for h in local if h not in found and now - _recent.get(h, 0) > 120]
    if stale:
        saved = repo.download_progress(stale)
        done = [h for h in stale if max(last_progress.get(h, 0), saved.get(h, 0)) >= 0.999]
        gone = [h for h in stale if h not in done]
        if done:
            notify.mark_completed_many(done)
        if gone:
            repo.mark_removed_many(gone)
    return local_set


@router.get("/api/downloads")
async def list_downloads(request: Request) -> Response:
    local = repo.downloaded_hashes()
    category = str(settings_store.get("qbit.category") or "")
    key = settings_store.qbit_credentials()
    now = time.time()
    if _cache["rows"] is not None and _cache["key"] == key and now - _cache["at"] < _CACHE_TTL:
        rows = _cache["rows"]
    else:
        client = shared_client()
        try:
            rows = await client.info()
        except Exception as exc:  # noqa: BLE001
            return _respond(request, {"ok": False, "error": _safe_detail(str(exc)), "items": []})
        _cache.update({"key": key, "at": now, "rows": rows})

    found = {(row.get("hash") or "").lower() for row in rows}
    local_set = await asyncio.to_thread(_sync_ledger, rows, local, found)

    rows = [
        row for row in rows
        if (row.get("hash") or "").lower() in local_set
        or (category and row.get("category") == category)
    ]
    rows.sort(key=lambda row: row.get("added_on") or 0, reverse=True)
    codes = await asyncio.to_thread(
        repo.codes_for_hashes, [(info.get("hash") or "").lower() for info in rows]
    )
    items = []
    for info in rows:
        h = (info.get("hash") or "").lower()
        code_info = codes.get(h) or {}
        items.append({
            "infohash": h,
            "name": info.get("name"),
            "state": info.get("state"),
            "progress": info.get("progress", 0),
            "size": info.get("size", 0),
            "downloaded": info.get("downloaded", 0),
            "dlspeed": info.get("dlspeed", 0),
            "upspeed": info.get("upspeed", 0),
            "eta": info.get("eta", 0),
            "num_seeds": info.get("num_seeds", 0),
            "num_leechs": info.get("num_leechs", 0),
            "save_path": info.get("save_path"),
            "category": info.get("category"),
            "dl_limit": info.get("dl_limit", 0),
            "tracked": h in local_set,
            "code": code_info.get("code") or "",
            "code_key": code_info.get("code_key") or "",
            "added_on": info.get("added_on", 0),
        })
    return _respond(request, {"ok": True, "items": items, "readonly": True})


@router.post("/api/downloads/reconcile")
async def reconcile() -> dict[str, Any]:
    client = shared_client()
    try:
        rows = await client.info()
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "error": _safe_detail(str(exc))}
    present = {(row.get("hash") or "").lower() for row in rows}
    stats = repo.reconcile_downloads(present)
    _cache.update({"rows": None, "key": None, "at": 0})
    return {"ok": True, "in_qbit": len(present), **stats}


def _respond(request: Request, payload: dict[str, Any]) -> Response:
    body = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    etag = 'W/"' + hashlib.md5(body).hexdigest()[:32] + '"'
    headers = {"ETag": etag, "Cache-Control": "no-cache"}
    inm = request.headers.get("if-none-match") or ""
    if inm and (inm.strip() == etag or etag in [part.strip() for part in inm.split(",")]):
        return Response(status_code=304, headers=headers)
    return Response(content=body, media_type="application/json", headers=headers)
