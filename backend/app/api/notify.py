"""通知：看一眼配置状态、发一条测试、翻最近发出去的记录。

`notify.enabled` 默认是关的——没配任何通道时打开它只会每轮空转。这个路由的意义
是让人先「配好 → 点一下测试 → 看到记录」，再去打开总开关。
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter

from .. import db, notify, settings_store

router = APIRouter(prefix="/api/notify", tags=["notify"])

CHANNELS = ("webhook", "telegram", "bark")


def _channels() -> dict[str, bool]:
    out: dict[str, bool] = {}
    for name in CHANNELS:
        raw = str(settings_store.get(f"notify.{name}", "") or "").strip()
        out[name] = bool(raw)
    return out


def _recent(limit: int = 20) -> list[dict[str, Any]]:
    with db.session() as conn:
        rows = conn.execute(
            """SELECT kind, ref, channel, ok, detail, created_at
               FROM notify_log ORDER BY id DESC LIMIT ?""",
            (max(1, min(200, limit)),),
        ).fetchall()
    return [dict(row) for row in rows]


def _state(limit: int = 20) -> dict[str, Any]:
    channels = _channels()
    return {
        "enabled": bool(settings_store.get("notify.enabled")),
        "on_new": bool(settings_store.get("notify.on_new")),
        "on_done": bool(settings_store.get("notify.on_done")),
        "channels": channels,
        "ready": any(channels.values()),
        "status": notify.status(),
        "recent": _recent(limit),
    }


@router.get("")
async def get_state(limit: int = 20) -> dict[str, Any]:
    return _state(limit)


@router.post("/test")
async def send_test() -> dict[str, Any]:
    """发一条测试通知。总开关关着也能发——不然「先测通再打开」这个顺序走不通。"""
    result = await notify.send(
        "test",
        "Suk 测试通知",
        "看到这条就说明通道配通了。",
        ref=f"test:{int(__import__('time').time())}",
    )
    return {"result": result, **_state(10)}
