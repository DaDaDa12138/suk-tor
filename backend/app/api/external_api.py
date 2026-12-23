from __future__ import annotations

from typing import Any

from fastapi import APIRouter, HTTPException, Request

from .. import auth, external_api

router = APIRouter()


def _actor(request: Request) -> str:
    return auth.current_user(request) or "system"


@router.get("/api/external-api/candidate")
async def get_candidate() -> dict[str, Any]:
    """Read cached sanitized candidate state; never performs network I/O."""
    return external_api.public_state()


@router.put("/api/external-api/candidate")
async def put_candidate(payload: dict[str, Any], request: Request) -> dict[str, Any]:
    try:
        return external_api.save_candidate(payload, _actor(request))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.delete("/api/external-api/candidate/credential")
async def delete_credential(request: Request, payload: dict[str, Any] | None = None) -> dict[str, Any]:
    confirm = bool((payload or {}).get("confirm"))
    try:
        return external_api.clear_credential(confirm, _actor(request))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.delete("/api/external-api/candidate")
async def delete_candidate(request: Request, payload: dict[str, Any] | None = None) -> dict[str, Any]:
    confirm = bool((payload or {}).get("confirm"))
    try:
        return external_api.clear_candidate(confirm, _actor(request))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/api/external-api/candidate/check")
async def check_candidate(request: Request) -> dict[str, Any]:
    try:
        return await external_api.check_candidate(_actor(request))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except RuntimeError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


@router.post("/api/external-api/formal/activate")
async def activate_formal(payload: dict[str, Any], request: Request) -> dict[str, Any]:
    try:
        return external_api.activate_formal(payload, _actor(request))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except RuntimeError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


@router.post("/api/external-api/formal/{source_id}/check")
async def check_formal(source_id: int, request: Request) -> dict[str, Any]:
    try:
        return await external_api.check_formal(source_id, _actor(request))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except RuntimeError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


@router.post("/api/external-api/formal/{source_id}/enable")
async def enable_formal(source_id: int, payload: dict[str, Any], request: Request) -> dict[str, Any]:
    try:
        return external_api.set_formal_enabled(source_id, bool(payload.get("enabled")), _actor(request))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/api/external-api/formal/{source_id}/revoke")
async def revoke_formal(source_id: int, payload: dict[str, Any], request: Request) -> dict[str, Any]:
    try:
        return external_api.revoke_formal(source_id, bool(payload.get("confirm")), _actor(request))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
