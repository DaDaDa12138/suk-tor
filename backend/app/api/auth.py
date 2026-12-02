from __future__ import annotations

from typing import Any

from fastapi import APIRouter, HTTPException, Request, Response
from fastapi.responses import JSONResponse
from pydantic import BaseModel

from .. import auth, settings_store

router = APIRouter()


class LoginBody(BaseModel):
    username: str = ""
    password: str = ""


class PasswordBody(BaseModel):
    current_password: str = ""
    username: str = ""
    new_password: str = ""


def _status(request: Request) -> dict[str, Any]:
    user = auth.current_user(request)
    return {
        "required": auth.required(),
        "authenticated": bool(user) or not auth.required(),
        "username": str(settings_store.get("auth.username") or auth.DEFAULT_USERNAME),
        "user": user,
        "has_password": bool(settings_store.get("auth.password_hash")),
    }


@router.get("/api/auth")
async def status(request: Request) -> dict[str, Any]:
    return _status(request)


@router.post("/api/auth/login")
async def login(request: Request, body: LoginBody) -> Response:
    wait = auth.locked_for(request)
    if wait:
        raise HTTPException(
            status_code=429,
            detail=f"尝试次数过多，请 {wait} 秒后再试",
            headers={"Retry-After": str(wait)},
        )

    expected_user = str(settings_store.get("auth.username") or auth.DEFAULT_USERNAME)
    stored = str(settings_store.get("auth.password_hash") or "")
    ok = body.username.strip() == expected_user and auth.verify_password(body.password, stored)
    if not ok:
        auth.note_failure(request)
        raise HTTPException(status_code=401, detail="用户名或密码不对")

    auth.note_success(request)
    token = auth.issue_session(expected_user)
    response = JSONResponse({"ok": True, "username": expected_user})
    response.set_cookie(
        auth.SESSION_COOKIE,
        token,
        max_age=auth.SESSION_TTL,
        httponly=True,
        secure=auth.https_request(request),
        samesite="lax",
        path="/",
    )
    return response


@router.post("/api/auth/logout")
async def logout() -> Response:
    response = Response(status_code=204)
    response.delete_cookie(auth.SESSION_COOKIE, path="/")
    return response


@router.post("/api/auth/password")
async def change_password(request: Request, body: PasswordBody) -> dict[str, Any]:
    user = auth.current_user(request)
    if not user:
        raise HTTPException(status_code=401, detail="需要登录")

    current_user = str(settings_store.get("auth.username") or auth.DEFAULT_USERNAME)
    stored = str(settings_store.get("auth.password_hash") or "")
    # 用固定口令进来的（脚本）没有密码，允许直接改；走登录态进来的必须验旧密码
    if user != "token" and not auth.verify_password(body.current_password, stored):
        raise HTTPException(status_code=400, detail="当前密码不对")

    new_password = body.new_password.strip()
    new_username = (body.username or "").strip() or current_user
    patch: dict[str, Any] = {"auth.username": new_username}
    if new_password:
        if len(new_password) < 6:
            raise HTTPException(status_code=400, detail="新密码至少 6 位")
        patch["auth.password_hash"] = auth.hash_password(new_password)
    if new_username != current_user:
        patch["auth.session_epoch"] = int(settings_store.get("auth.session_epoch", 0) or 0) + 1
    elif new_password:
        patch["auth.session_epoch"] = int(settings_store.get("auth.session_epoch", 0) or 0) + 1

    settings_store.set_many(patch)
    return {"ok": True, "username": new_username, "relogin": bool(patch.get("auth.session_epoch"))}
