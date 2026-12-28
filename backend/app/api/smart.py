from __future__ import annotations

import time
from typing import Any, Literal

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field

from .. import auth, discovery, numbering, smart

router = APIRouter()


class SmartRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    request_id: str = Field(min_length=8, max_length=64, pattern=r"^[A-Za-z0-9_-]+$")
    mode: Literal["work", "exact"]
    code_key: str | None = None
    infohash: str | None = None
    source_id: int | None = None
    scope_token: str
    # v2026-12-23r: only meaningful for a >10 GiB version the user picked and
    # was asked to confirm; it is re-checked, never a generic allow flag.
    confirmation_token: str | None = None


def _user(request: Request) -> str:
    return auth.current_user(request) or "anonymous"


def _norm_code(value: str) -> str:
    raw = str(value or "").strip()
    return (numbering.normalize_query(raw) or raw).upper()


def _source_mismatch_response(detail: str) -> JSONResponse:
    return JSONResponse(status_code=409, content={
        "ok": False, "code": "source_mismatch", "error": detail, "detail": detail,
    })


@router.get("/api/feed/scope")
async def mint_feed_scope(
    request: Request,
    mode: Literal["work", "exact"] = "work",
    code_key: str = "",
    infohash: str = "",
) -> Any:
    """Mint a signed, expiring scope token for the current feed filters.

    No database writes and no probing happen here. The token binds the caller,
    the mode, the target and the normalized filter semantics; the smart endpoint
    re-evaluates membership before any write.
    """
    params = {key: request.query_params.get(key) for key in smart.SCOPE_KEYS}
    if params.get("discover") is not None:
        try:
            discovery.normalize_discover(params.get("discover"))
        except ValueError:
            raise HTTPException(status_code=400, detail="discover 参数无效")
    scope = smart.normalize_scope(params)
    if scope.get("watch"):
        from .. import watchlist as watchlist_mod
        owner = _user(request)
        scope["watch_user"] = owner
        scope["watch_rev"] = watchlist_mod.watch_revision(owner)
    if scope.get("history") == "in_qb":
        from . import downloads as downloads_api

        qb_hashes, qb_error = await downloads_api.qb_readonly_snapshot()
        if qb_hashes is None:
            return JSONResponse(status_code=503, content={
                "ok": False, "code": "qb_unavailable",
                "error": "无法读取 qBittorrent 当前任务，不能确认「当前 qB 中」范围；请稍后重试。",
                "detail": qb_error,
            })
        scope["qb_sig"] = smart.qb_sig_from_hashes(qb_hashes)
    h = str(infohash or "").strip().lower()
    scope_source_id = int(scope.get("source_id") or 0)
    if mode == "work":
        if h:
            if not smart.selector.valid_hash(h):
                raise HTTPException(status_code=400, detail="infohash 无效")
            derived_raw, source_error = smart.scope_target_code(h, scope_source_id)
            if derived_raw is None:
                raise HTTPException(status_code=404, detail="未找到该种子")
            if source_error:
                return _source_mismatch_response(source_error)
            derived = _norm_code(derived_raw)
            if code_key and derived and _norm_code(code_key) != derived:
                raise HTTPException(status_code=400, detail="目标与番号不匹配")
            code_key = derived
        key = _norm_code(code_key)
        if not key:
            raise HTTPException(status_code=400, detail="缺少番号")
        target = key
    else:
        if not smart.selector.valid_hash(h):
            raise HTTPException(status_code=400, detail="infohash 无效")
        derived_raw, source_error = smart.scope_target_code(h, scope_source_id)
        if derived_raw is None:
            raise HTTPException(status_code=404, detail="未找到该种子")
        if source_error:
            return _source_mismatch_response(source_error)
        if code_key and _norm_code(code_key) != _norm_code(derived_raw):
            raise HTTPException(status_code=400, detail="目标与番号不匹配")
        target = h
    token, expires = smart.mint_scope_token(_user(request), mode, target, scope)
    return {"ok": True, "scope_token": token, "expires_at": expires, "mode": mode, "target": target}


@router.post("/api/downloads/smart")
async def smart_download(body: SmartRequest, request: Request) -> Any:
    """One-click smart download; all outcomes are structured in the response."""
    from . import downloads as downloads_api

    code_key = _norm_code(body.code_key or "")
    infohash = str(body.infohash or "").strip().lower()
    if not code_key and not infohash:
        return JSONResponse(status_code=400, content={
            "request_id": body.request_id, "status": "failed", "error": "至少提供番号或 infohash"})
    if infohash:
        if not smart.selector.valid_hash(infohash):
            return JSONResponse(status_code=400, content={
                "request_id": body.request_id, "status": "failed", "error": "infohash 无效"})
        sid = body.source_id
        if sid is None:
            payload = smart.verify_scope_token(body.scope_token, _user(request))
            if payload:
                sid = (payload.get("scope") or {}).get("source_id") or None
        # For a selected source the service consults the operation ledger before
        # resolving the current item. A refresh must not hide a completed send.
        if not sid:
            derived_raw, _ = smart.scope_target_code(infohash, 0)
            derived = _norm_code(derived_raw or "")
            if code_key and derived and code_key != derived:
                return JSONResponse(status_code=400, content={
                    "request_id": body.request_id, "status": "failed", "error": "目标与番号不匹配"})
            code_key = code_key or derived
            if body.mode == "work" and not code_key:
                return JSONResponse(status_code=400, content={
                    "request_id": body.request_id, "status": "failed", "error": "智能下载需要番号"})
    if body.mode == "exact" and not infohash:
        return JSONResponse(status_code=400, content={
            "request_id": body.request_id, "status": "failed", "error": "按版本下载必须提供 infohash"})
    body.code_key = code_key
    body.infohash = infohash
    try:
        client = downloads_api.shared_client()
    except Exception as exc:  # noqa: BLE001
        # Ledger history for this request_id is checked inside handle_smart
        # before the config-unavailable result is returned.
        return await smart.handle_smart(
            body, _user(request), None,
            config_error=f"qBittorrent 配置不可用：{smart.redact.sanitize_error(exc, 160)}",
        )
    return await smart.handle_smart(body, _user(request), client)


@router.get("/api/downloads/smart/operations")
async def smart_operations(request: Request, limit: int = 30, offset: int = 0,
                           status: str = "", code_key: str = "", request_ids: str = "") -> Any:
    """Read-only send history for the current user. No token or qB access needed.

    request_ids (comma separated, max 40) lets the UI recover its own saved
    request references without intersecting the latest-N history window.
    Match the original ID first, falling back to lowercase only if absent for this user.
    """
    user = _user(request)
    ids = [rid.strip() for rid in str(request_ids or "").split(",") if rid.strip()][:40]
    return smart.list_operations(user, limit=limit, offset=offset, status=status,
                                 code_key=_norm_code(code_key) if code_key else "",
                                 request_ids=ids or None, legacy_lowercase_fallback=True)


@router.get("/api/downloads/smart/operations/{request_id}")
async def smart_operation_detail(request_id: str, request: Request) -> Any:
    item = smart.get_operation(request_id, _user(request))
    if not item:
        raise HTTPException(status_code=404, detail="未找到该发送记录")
    return item


@router.post("/api/downloads/smart/operations/{request_id}/verify")
async def smart_operation_verify(request_id: str, request: Request) -> Any:
    """Read-only exact-hash check; never adds, retries or creates deferred work."""
    from . import downloads as downloads_api

    user = _user(request)
    if not smart.get_operation(request_id, user):
        raise HTTPException(status_code=404, detail="未找到该发送记录")
    try:
        client = downloads_api.shared_client()
    except Exception as exc:  # noqa: BLE001
        return {"request_id": request_id, "status": "unavailable", "read_only": True,
                "checked_at": int(time.time()), "target_changed": False,
                "error": f"qBittorrent 配置不可用：{smart.redact.sanitize_error(exc, 160)}"}
    result = await smart.verify_operation(request_id, user, client)
    if not result:
        raise HTTPException(status_code=404, detail="未找到该发送记录")
    return result
