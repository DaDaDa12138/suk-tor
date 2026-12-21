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

from .. import deferred, feed, notify, qbit, redact, repo, selector, settings_store, smart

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


async def qb_readonly_snapshot() -> tuple[list[str] | None, str]:
    """Read-only qBittorrent task hashes for feed history filters.

    Uses the same shared client but never writes the download ledger. Returns
    (None, sanitized reason) when qB is not configured or unreachable, so the
    caller can present "unknown" instead of an empty "not in qB" result.
    """
    try:
        client = shared_client()
        rows = await client.info()
    except Exception as exc:  # noqa: BLE001 - report as unknown, never as empty
        from .. import redact

        return None, redact.sanitize_error(exc, 160) or "qBittorrent 当前不可用"
    hashes: list[str] = []
    for row in rows or []:
        h = str(row.get("hash") or "").strip().lower()
        if len(h) == 40 and all(c in "0123456789abcdef" for c in h):
            hashes.append(h)
    return sorted(set(hashes)), ""


def reset_shared() -> None:
    global _shared, _shared_key
    if _shared is not None:
        asyncio.create_task(_shared.close())
    _shared = None
    _shared_key = None


class DownloadRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    infohash: str
    source_id: int | None = None
    evidence_rev: str | None = None
    savepath: str | None = None
    category: str | None = None


class RetryRequest(BaseModel):
    action: str = "retry"
    source_id: int | None = None
    evidence_rev: str | None = None


class WaitRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    infohash: str
    source_id: int | None = None
    evidence_rev: str | None = None


class WorkPreviewRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    codes: list[str] = []


class WorkConfirmItem(BaseModel):
    model_config = ConfigDict(extra="forbid")
    code: str = ""
    preview_token: str = ""


class WorkConfirmRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    items: list[WorkConfirmItem] = []


class DeferredBatchRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    infohashes: list[str] = []
    reason: str = "manual_archive"


_BTIH_RE = re.compile(r"(?:xt=urn:btih:)([0-9A-Za-z]{32,40})", re.IGNORECASE)


def _magnet_matches(magnet: str, infohash: str) -> bool:
    matches = list(_BTIH_RE.finditer(str(magnet or "")))
    if not matches:
        return False
    target = infohash.lower()
    for m in matches:
        raw = m.group(1)
        if len(raw) == 40:
            if raw.lower() != target:
                return False
            continue
        try:
            import base64
            if base64.b32decode(raw.upper()).hex() != target:
                return False
        except Exception:  # noqa: BLE001
            return False
    return True


def _magnet_for(row: dict[str, Any], infohash: str) -> str:
    stored = str(row.get("magnet") or "")
    if stored and _magnet_matches(stored, infohash):
        return stored
    return feed.build_magnet(infohash, str(row.get("title") or infohash))


def _resolve_error(resolved: dict[str, Any]) -> JSONResponse:
    return _err(int(resolved.get("http") or 409),
                str(resolved.get("error_code") or "source_mismatch"),
                str(resolved.get("error") or "来源证据不可用"),
                relations=resolved.get("relations") or [])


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
    settings = settings_store.get_all()
    savepath = body.savepath if body.savepath is not None else str(settings.get("qbit.savepath") or "")
    category = body.category if body.category is not None else str(settings.get("qbit.category") or "")
    client = shared_client()

    async with deferred.mutation_lock():
        from .. import smart as smart_ops
        _mtarget, _mfp, _mtf, _maf = smart_ops._target_identity(client)
        # Unified candidate decision: exact source relation + evidence revision
        # + current policy. A global torrent row is never sufficient alone.
        prescreen = selector.resolve_candidate(
            infohash, body.source_id, body.evidence_rev, {}, now=int(time.time())
        )
        if not prescreen.get("ok"):
            return _resolve_error(prescreen)
        row = prescreen["row"]
        if not prescreen["evaluated"].get("eligible"):
            return _policy_error(prescreen["evaluated"])
        conflict = smart.unresolved_conflict(str(row.get("code_key") or ""), infohash)
        if conflict:
            return _err(409, "unresolved_operation",
                        f"存在未确认的发送记录（{conflict['request_id']}，{conflict['status']}），"
                        "请先在发送历史中核对，未提交种子")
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
        decision = selector.resolve_candidate(
            infohash, prescreen["source_id"], prescreen["evidence_rev"], stats,
            threshold=selector.min_seeders(), now=int(time.time()),
        )
        if not decision.get("ok"):
            return _resolve_error(decision)
        row = decision["row"]
        decided = decision["evaluated"]
        if not decided.get("eligible"):
            return _policy_error(decided)
        if not decided.get("sendable"):
            reason = decided.get("reason_text") or "当前未确认足够做种"
            return _err(409, "availability_insufficient",
                        f"{reason}；未提交种子，也未自动登记候补。可明确选择等待此版本并发送")
        magnet = _magnet_for(row, infohash)

        try:
            if category:
                await client.ensure_category_exists(category)
            # Final target gate immediately before the single add call: the
            # destination, credentials and settings must still be the snapshot
            # the duplicate check and probe were bound to.
            _cur_target, _cur_fp, _cur_tf, _cur_af = smart_ops._target_identity(client)
            if not smart_ops._client_current(client) or _cur_fp != _mfp:
                return _err(409, "target_changed",
                            "qBittorrent 目标配置在提交前发生变化，未提交种子；请刷新后重试")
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


@router.post("/api/deferred/wait")
async def wait_deferred(body: WaitRequest) -> JSONResponse:
    """User explicitly chooses to wait for this exact hash from a specific source."""
    infohash = str(body.infohash or "").strip().lower()
    if not _HASH_RE.fullmatch(infohash):
        raise HTTPException(status_code=400, detail="infohash 无效")
    result = await deferred.register_wait({"infohash": infohash}, body.source_id, body.evidence_rev)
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
    result = await deferred.retry(
        infohash.lower(), action=action,
        source_id=(body.source_id if body is not None else None),
        evidence_rev=(body.evidence_rev if body is not None else None),
    )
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


@router.post("/api/deferred/work/preview")
async def preview_work(body: WorkPreviewRequest) -> dict[str, Any]:
    """按番号等待：只读预览候选（最多 50 个番号）。不写入授权、不发送。"""
    if len(body.codes) > deferred.WORK_BATCH_MAX:
        raise HTTPException(status_code=400, detail=f"一次最多预览 {deferred.WORK_BATCH_MAX} 个番号")
    result = await deferred.preview_work_codes(body.codes)
    if not result.get("ok"):
        raise HTTPException(status_code=400, detail=result.get("error") or "预览失败")
    return result


@router.post("/api/deferred/work/confirm")
async def confirm_work(body: WorkConfirmRequest, request: Request) -> JSONResponse:
    """确认按番号等待；必须使用成功预览返回的 token，候选变化会被拒绝。"""
    from .. import auth as auth_mod
    operator = auth_mod.current_user(request) or "anonymous"
    items = [i.model_dump() for i in body.items]
    result = await deferred.confirm_work_codes(items, operator=operator)
    if not result.get("ok") and result.get("http"):
        return JSONResponse(status_code=int(result["http"]),
                            content={"ok": False, "code": result.get("code"),
                                     "error": result.get("error")})
    status = 200 if result.get("ok") else 400
    return JSONResponse(status_code=status, content=result)


@router.post("/api/deferred/archive")
async def archive_deferred(body: DeferredBatchRequest) -> dict[str, Any]:
    result = await deferred.archive_rows(body.infohashes, reason=body.reason or "manual_archive")
    if not result.get("ok") and result.get("http"):
        raise HTTPException(status_code=int(result["http"]), detail=result.get("error"))
    return result


@router.post("/api/deferred/restore")
async def restore_deferred(body: DeferredBatchRequest) -> dict[str, Any]:
    result = await deferred.restore_archived(body.infohashes)
    if not result.get("ok") and result.get("http"):
        raise HTTPException(status_code=int(result["http"]), detail=result.get("error"))
    return result


@router.post("/api/deferred/reconcile")
async def reconcile_deferred() -> dict[str, Any]:
    """只读对账：qB 已存在 → confirmed_present；同番号重复授权 → 仅标记建议。"""
    return await deferred.reconcile_readonly()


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
