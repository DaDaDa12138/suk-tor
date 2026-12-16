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


class SetupBody(BaseModel):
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
        "setup_required": auth.setup_required(),
    }


def _set_session_cookie(response: Response, request: Request, token: str) -> None:
    response.set_cookie(
        auth.SESSION_COOKIE,
        token,
        max_age=auth.SESSION_TTL,
        httponly=True,
        secure=auth.https_request(request),
        samesite="lax",
        path="/",
    )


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
    response = JSONResponse({
        "ok": True,
        "username": expected_user,
        "setup_required": auth.setup_required(),
    })
    _set_session_cookie(response, request, token)
    return response


@router.post("/api/auth/setup")
async def first_run_setup(request: Request, body: SetupBody) -> Response:
    """首次登录强制设置新用户名和密码（只认登录态 cookie，不认固定口令）。"""
    session = auth.session_username(request.cookies.get(auth.SESSION_COOKIE, ""))
    if not session:
        raise HTTPException(status_code=401, detail="需要登录")
    if not auth.setup_required():
        raise HTTPException(status_code=409, detail="已完成首次安全设置")

    new_username = body.username.strip()
    new_password = body.new_password.strip()
    if not new_username:
        raise HTTPException(status_code=400, detail="请填写新用户名")
    if len(new_username) > 64:
        raise HTTPException(status_code=400, detail="用户名最多 64 个字符")
    if new_username == auth.DEFAULT_USERNAME:
        raise HTTPException(status_code=400, detail="新用户名不能继续使用默认的 admin")
    if len(new_password) < 6:
        raise HTTPException(status_code=400, detail="新密码至少 6 位")
    if new_password == auth.DEFAULT_PASSWORD:
        raise HTTPException(status_code=400, detail="新密码不能继续使用默认密码")
    if new_password == new_username:
        raise HTTPException(status_code=400, detail="新密码不能和用户名相同")

    epoch = int(settings_store.get("auth.session_epoch", 0) or 0) + 1
    settings_store.set_many({
        "auth.username": new_username,
        "auth.password_hash": auth.hash_password(new_password),
        "auth.setup_required": False,
        "auth.session_epoch": epoch,
    })
    token = auth.issue_session(new_username)
    response = JSONResponse({"ok": True, "username": new_username, "setup_required": False})
    _set_session_cookie(response, request, token)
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
