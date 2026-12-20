from __future__ import annotations

import asyncio
from typing import Any

from fastapi import APIRouter, HTTPException, Query, Request
from pydantic import BaseModel

from .. import auth, watchlist

router = APIRouter()


def _user(request: Request) -> str:
    name = auth.current_user(request)
    if name:
        return name
    # 关闭登录的本地单用户实例仍使用一个稳定的隔离命名空间；
    # 开启登录时未认证请求一律 401（中间件通常已经先拦下）。
    if not auth.required():
        return "local"
    raise HTTPException(status_code=401, detail="请先登录")


class ReadEvent(BaseModel):
    key: str
    at: int = 0


class ReadBody(BaseModel):
    code_key: str
    keys: list[ReadEvent]


class UndoBody(BaseModel):
    code_key: str
    undo_token: str


@router.get("/api/watchlist")
async def get_watchlist(
    request: Request,
    tab: str = "all",
    q: str = "",
    sort: str = "updated",
    limit: int = Query(20, ge=1, le=50),
    offset: int = Query(0, ge=0),
) -> dict[str, Any]:
    return await asyncio.to_thread(
        watchlist.list_works, _user(request), tab=tab, q=q, sort=sort, limit=limit, offset=offset
    )


@router.get("/api/watchlist/unread")
async def get_watchlist_unread(request: Request) -> dict[str, Any]:
    return {"ok": True, **await asyncio.to_thread(watchlist.unread_summary, _user(request))}


@router.get("/api/watchlist/codes")
async def get_watchlist_codes(request: Request) -> dict[str, Any]:
    codes = sorted(await asyncio.to_thread(watchlist.watch_codes, _user(request)))
    return {"ok": True, "codes": codes}


@router.get("/api/watchlist/{code_key}")
async def get_watch_item(code_key: str, request: Request) -> dict[str, Any]:
    try:
        key = watchlist.canonical_code(code_key)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    item = await asyncio.to_thread(watchlist.get_watch, _user(request), key)
    if item is None:
        return {"ok": True, "followed": False, "code_key": key, "events": []}
    return {"ok": True, **item}


@router.put("/api/watchlist/{code_key}")
async def put_watch_item(code_key: str, request: Request) -> dict[str, Any]:
    try:
        key = watchlist.canonical_code(code_key)
        return await asyncio.to_thread(watchlist.follow, _user(request), key)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@router.delete("/api/watchlist/{code_key}")
async def delete_watch_item(code_key: str, request: Request) -> dict[str, Any]:
    try:
        key = watchlist.canonical_code(code_key)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return await asyncio.to_thread(watchlist.unfollow, _user(request), key)


@router.get("/api/watchlist/{code_key}/events")
async def get_watch_events(
    code_key: str,
    request: Request,
    limit: int = Query(50, ge=1, le=100),
    offset: int = Query(0, ge=0),
) -> dict[str, Any]:
    try:
        key = watchlist.canonical_code(code_key)
        return await asyncio.to_thread(watchlist.events_page, _user(request), key, limit=limit, offset=offset)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@router.post("/api/watchlist/read")
async def mark_watch_read(body: ReadBody, request: Request) -> dict[str, Any]:
    try:
        key = watchlist.canonical_code(body.code_key)
        return await asyncio.to_thread(
            watchlist.mark_read, _user(request), key, [{"key": e.key, "at": e.at} for e in body.keys]
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@router.post("/api/watchlist/read/undo")
async def undo_watch_read(body: UndoBody, request: Request) -> dict[str, Any]:
    try:
        key = watchlist.canonical_code(body.code_key)
        return await asyncio.to_thread(watchlist.restore_read, _user(request), key, body.undo_token)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
