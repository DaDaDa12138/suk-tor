"""通知：新片命中规则、下载完成。

不引入第三方 SDK，只用最通用的三个出口，谁都能接：

- ``notify.webhook``  任意 HTTP 端点，POST JSON ``{title, body, kind, ts}``（n8n / 自建 / Server酱兼容层都吃）
- ``notify.telegram`` ``bot_token|chat_id``（token 本身带冒号，所以用竖线分隔），直接打 Bot API
- ``notify.bark``     Bark 的 ``https://api.day.app/<key>``

去重靠 ``notify_log``：同一 (kind, ref) 只发一次，避免轮询把同一条反复推送。
所有发送都是「尽力而为」—— 通知失败绝不影响下载主流程，只写日志。
"""

from __future__ import annotations

import asyncio
import logging
import time
from typing import Any
from urllib.parse import quote

from . import db, net, settings_store

logger = logging.getLogger(__name__)

KINDS = ("new", "done", "error", "test")


def _enabled(kind: str) -> bool:
    if not bool(settings_store.get("notify.enabled")):
        return False
    if kind == "new" and not bool(settings_store.get("notify.on_new")):
        return False
    if kind == "done" and not bool(settings_store.get("notify.on_done")):
        return False
    return True


def already_sent(kind: str, ref: str) -> bool:
    with db.session() as conn:
        row = conn.execute(
            "SELECT 1 FROM notify_log WHERE kind=? AND ref=?", (kind, ref)
        ).fetchone()
    return row is not None


def _mark(kind: str, ref: str, channel: str, ok: bool, detail: str = "") -> None:
    with db.session() as conn:
        conn.execute(
            """INSERT INTO notify_log(kind, ref, channel, ok, detail, created_at)
               VALUES(?,?,?,?,?,?)""",
            (kind, ref, channel, 1 if ok else 0, detail[:300], int(time.time())),
        )


async def _post_json(url: str, payload: dict[str, Any]) -> tuple[bool, str]:
    try:
        import httpx

        async with httpx.AsyncClient(timeout=8.0, follow_redirects=True) as client:
            response = await client.post(url, json=payload)
            return response.status_code < 400, f"{response.status_code}"
    except Exception as exc:  # noqa: BLE001
        return False, str(exc)[:200]


async def _get(url: str) -> tuple[bool, str]:
    try:
        import httpx

        async with httpx.AsyncClient(timeout=8.0, follow_redirects=True) as client:
            response = await client.get(url)
            return response.status_code < 400, f"{response.status_code}"
    except Exception as exc:  # noqa: BLE001
        return False, str(exc)[:200]


async def _send_webhook(title: str, body: str, kind: str) -> tuple[bool, str]:
    url = str(settings_store.get("notify.webhook") or "").strip()
    if not url.startswith(("http://", "https://")):
        return False, "webhook 未配置"
    return await _post_json(url, {"title": title, "body": body, "kind": kind, "ts": int(time.time())})


async def _send_telegram(title: str, body: str) -> tuple[bool, str]:
    raw = str(settings_store.get("notify.telegram") or "").strip()
    if "|" not in raw:
        return False, "telegram 未配置"
    token, chat = raw.split("|", 1)
    token, chat = token.strip(), chat.strip()
    if not token or not chat:
        return False, "telegram 配置格式应为 bot_token|chat_id"
    return await _post_json(
        f"https://api.telegram.org/bot{token}/sendMessage",
        {"chat_id": chat, "text": f"{title}\n{body}", "disable_web_page_preview": True},
    )


async def _send_bark(title: str, body: str) -> tuple[bool, str]:
    base = str(settings_store.get("notify.bark") or "").strip().rstrip("/")
    if not base.startswith(("http://", "https://")):
        return False, "bark 未配置"
    return await _get(f"{base}/{quote(title)}/{quote(body)}")


CHANNELS = (
    ("webhook", _send_webhook),
    ("telegram", _send_telegram),
    ("bark", _send_bark),
)


async def send(kind: str, title: str, body: str, ref: str = "") -> dict[str, Any]:
    """发一条通知；同一 (kind, ref) 只发一次。返回每个通道的结果。"""
    if kind not in KINDS:
        return {"ok": False, "error": f"unknown kind {kind}"}
    if kind != "test" and not _enabled(kind):
        return {"ok": False, "skipped": "disabled"}
    if ref and already_sent(kind, ref):
        return {"ok": False, "skipped": "duplicate"}

    results: dict[str, Any] = {}
    any_ok = False
    for name, fn in CHANNELS:
        if name == "webhook":
            ok, detail = await _send_webhook(title, body, kind)
        else:
            ok, detail = await fn(title, body)  # type: ignore[operator]
        if detail.endswith("未配置") or "格式应" in detail:
            continue
        results[name] = {"ok": ok, "detail": detail}
        any_ok = any_ok or ok
        _mark(kind, ref or title, name, ok, detail)

    if not results:
        return {"ok": False, "error": "没有配置任何通知通道"}
    return {"ok": any_ok, "channels": results}


async def notify_new(items: list[dict[str, Any]], rule: str = "") -> None:
    if not items:
        return
    head = items[0]
    title = f"新片命中：{head.get('code') or head.get('title', '')[:40]}"
    lines = [f"[{rule}] {i.get('title', '')[:90]}" for i in items[:5]]
    if len(items) > 5:
        lines.append(f"… 共 {len(items)} 条")
    await send("new", title, "\n".join(lines), ref=str(head.get("infohash") or title))


async def notify_done(name: str, infohash: str, size: int = 0) -> None:
    from .format_util import human_size  # 局部导入，避免循环

    await send("done", "下载完成", f"{name[:80]}\n{human_size(size)}", ref=infohash)


# ---- 下载完成监听 ----------------------------------------------------------

LAST_CHECK: float = 0.0
DONE_COUNT = 0
LAST_ERROR: str | None = None


def _watch_list() -> list[str]:
    with db.session() as conn:
        rows = conn.execute(
            """SELECT DISTINCT infohash FROM download_log
               WHERE status IN ('added', 'exists')"""
        ).fetchall()
    return [r["infohash"] for r in rows]


def mark_completed(infohash: str) -> None:
    now = int(time.time())
    with db.session() as conn:
        conn.execute(
            "UPDATE download_log SET status='completed', finished_at=? WHERE infohash=? AND status IN ('added','exists')",
            (now, infohash),
        )
    # 台账里也标完成：首页的「已下载」和时间都读它
    from . import repo

    repo.record_code_for(infohash, status="completed", finished_at=now)


async def check_completed() -> int:
    """查一遍已添加的任务，progress>=1 的标完成并发通知。"""
    global LAST_CHECK, DONE_COUNT, LAST_ERROR
    LAST_CHECK = time.time()
    hashes = _watch_list()
    if not hashes:
        return 0

    from . import qbit

    client = qbit.client_from_settings()
    fired = 0
    try:
        info = await client.info(hashes=hashes)
    except Exception as exc:  # noqa: BLE001
        LAST_ERROR = str(exc)[:200]
        logger.warning("download watcher failed: %s", exc)
        return 0
    finally:
        await client.close()

    by_hash = {(i.get("hash") or "").lower(): i for i in info}
    for infohash in hashes:
        item = by_hash.get(infohash.lower())
        if not item:
            continue
        if float(item.get("progress") or 0) < 1:
            continue
        mark_completed(infohash)
        fired += 1
        DONE_COUNT += 1
        await notify_done(str(item.get("name") or infohash), infohash, int(item.get("size") or 0))
    return fired


def status() -> dict[str, Any]:
    return {
        "last_check": int(LAST_CHECK) if LAST_CHECK else None,
        "completed": DONE_COUNT,
        "error": LAST_ERROR,
    }


async def watcher_loop(interval: int = 60) -> None:
    while True:
        try:
            await check_completed()
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001
            logger.warning("watcher tick failed: %s", exc)
        await asyncio.sleep(interval)
