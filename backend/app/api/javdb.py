"""JavDB 账号相关接口：登录拿 Cookie、检查 Cookie、清空。"""

from __future__ import annotations

import asyncio

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from .. import javdb_auth, settings_store

router = APIRouter(prefix="/api/javdb", tags=["javdb"])


class LoginBody(BaseModel):
    username: str = ""
    password: str = ""


class CookieBody(BaseModel):
    cookie: str = ""


@router.get("")
async def status():
    return javdb_auth.status()


@router.post("/login")
async def login(body: LoginBody):
    try:
        return await javdb_auth.save_login(body.username, body.password)
    except javdb_auth.JavdbAuthError as exc:
        raise HTTPException(400, str(exc)) from exc
    except asyncio.TimeoutError as exc:
        raise HTTPException(504, "登录超时（JavDB 响应太慢）") from exc


@router.post("/check")
async def check(body: CookieBody | None = None):
    cookie = (body.cookie if body else "") or javdb_auth.stored_cookie()
    if not cookie:
        raise HTTPException(400, "还没有保存 Cookie")
    result = await javdb_auth.check(cookie)
    if result.get("ok"):
        settings_store.set_many({"javdb.cookie_at": str(int(__import__("time").time()))})
    return result


@router.post("/cookie")
async def save_cookie(body: CookieBody):
    """手动粘贴 Cookie 的兜底入口。"""
    cookie = body.cookie.strip()
    if "_jdb_session=" not in cookie:
        raise HTTPException(400, "Cookie 里找不到 _jdb_session")
    result = await javdb_auth.check(cookie)
    if not result.get("ok"):
        raise HTTPException(400, result.get("error") or "Cookie 无效")
    settings_store.set_many(
        {
            "javdb.cookie_enc": settings_store.encrypt(cookie),
            "javdb.cookie_at": str(int(result.get("at") or 0) or int(__import__("time").time())),
        }
    )
    updated = javdb_auth.apply_to_sources(cookie)
    return {"ok": True, "sources_updated": updated}


@router.delete("")
async def clear():
    settings_store.set_many(
        {
            "javdb.cookie_enc": "",
            "javdb.cookie_at": "0",
            "javdb.password_enc": "",
            "javdb.username": "",
            "javdb.banned_at": "0",
        }
    )
    return {"ok": True}


@router.post("/backfill")
async def backfill(limit: int = 40) -> dict[str, object]:
    """给老条目补「類別 / 片商」标签（每批最多 60 条，1 秒间隔）。"""
    from .. import sites

    done = await sites.backfill_meta(max(1, min(60, limit)))
    return {"ok": True, "updated": done}
