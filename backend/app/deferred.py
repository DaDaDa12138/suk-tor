"""死种候补队列。

手动发送时实时 scrape 不到做种，不直接丢掉：先落一张表，后台按 next_at
复检；等 tracker 上重新出现足够做种，再自动补发到 qBittorrent。

这里刻意不碰自动规则：只有用户手动点过「下载」的种子才会进来，避免规则
扫描把历史库里的死种重新灌进队列。
"""

from __future__ import annotations

import asyncio
import logging
import time
from typing import Any

from . import db, feed, qbit, repo, selector, settings_store

logger = logging.getLogger(__name__)

INTERVAL = 60.0
BATCH = 50
MAX_SEND_PER_TICK = 2
MAX_DELAY = 6 * 3600

LAST_RUN = 0
LAST_ERROR: str | None = None
LAST_SENT: list[str] = []


def _now(value: int | float | None = None) -> int:
    return int(value if value is not None else time.time())


def _interval() -> int:
    try:
        minutes = int(settings_store.get("qbit.deferred_interval", 10) or 10)
    except (TypeError, ValueError):
        minutes = 10
    return max(60, min(minutes, 1440) * 60)


def _min_seeders() -> int:
    try:
        value = int(settings_store.get("qbit.deferred_min_seeders", 2) or 2)
    except (TypeError, ValueError):
        value = 2
    return max(1, min(value, 20))


def _days() -> int:
    try:
        value = int(settings_store.get("qbit.deferred_days", 7) or 7)
    except (TypeError, ValueError):
        value = 7
    return max(1, min(value, 30))


def _enabled() -> bool:
    return bool(settings_store.get("qbit.deferred_enabled", True))


def _delay(attempts: int) -> int:
    return min(_interval() * (2 ** min(max(attempts, 0), 4)), MAX_DELAY)


def enqueue(row: dict[str, Any], *, error: str = "", now: int | float | None = None) -> None:
    """把一条手动发送失败的种子放进候补；重复登记会重置复检节奏。"""
    infohash = str(row.get("infohash") or "").lower()
    if not infohash:
        return
    at = _now(now)
    with db.session() as conn:
        conn.execute(
            """INSERT INTO deferred_downloads(
                   infohash, code_key, code, title, size_bytes, source_id, payload_key,
                   seeders, leechers, completed, status, attempts,
                   first_at, last_at, next_at, sent_at, error)
               VALUES(?,?,?,?,?,?,?,?,?,?,'waiting',0,?,?,?,NULL,?)
               ON CONFLICT(infohash) DO UPDATE SET
                   code_key=excluded.code_key,
                   code=excluded.code,
                   title=excluded.title,
                   size_bytes=excluded.size_bytes,
                   source_id=excluded.source_id,
                   payload_key=excluded.payload_key,
                   seeders=excluded.seeders,
                   leechers=excluded.leechers,
                   completed=excluded.completed,
                   status='waiting',
                   attempts=0,
                   first_at=excluded.first_at,
                   last_at=excluded.last_at,
                   next_at=excluded.next_at,
                   sent_at=NULL,
                   error=excluded.error""",
            (
                infohash,
                row.get("code_key"),
                row.get("code"),
                row.get("title") or "",
                int(row.get("size_bytes") or 0),
                row.get("source_id"),
                row.get("payload_key"),
                int(row.get("seeders") or 0),
                int(row.get("leechers") or 0),
                int(row.get("completed") or 0),
                at,
                at,
                at + _interval(),
                error[:300],
            ),
        )


def due(limit: int = BATCH, *, now: int | float | None = None) -> list[dict[str, Any]]:
    at = _now(now)
    with db.session() as conn:
        rows = conn.execute(
            """SELECT * FROM deferred_downloads
               WHERE status='waiting' AND next_at<=?
               ORDER BY next_at, attempts, first_at
               LIMIT ?""",
            (at, max(1, min(limit, 200))),
        ).fetchall()
    return [dict(row) for row in rows]


def reschedule(infohash: str, *, seeders: int, leechers: int, completed: int,
               error: str = "", now: int | float | None = None) -> None:
    at = _now(now)
    with db.session() as conn:
        row = conn.execute(
            "SELECT attempts FROM deferred_downloads WHERE infohash=?",
            (infohash,),
        ).fetchone()
        attempts = int(row["attempts"] if row else 0) + 1
        conn.execute(
            """UPDATE deferred_downloads
                  SET attempts=?, seeders=?, leechers=?, completed=?,
                      last_at=?, next_at=?, error=?
                WHERE infohash=? AND status='waiting'""",
            (
                attempts, int(seeders), int(leechers), int(completed),
                at, at + _delay(attempts), error[:300], infohash,
            ),
        )


def mark(infohash: str, status: str, *, error: str | None = None,
         now: int | float | None = None) -> None:
    at = _now(now)
    with db.session() as conn:
        conn.execute(
            """UPDATE deferred_downloads
                  SET status=?, last_at=?,
                      sent_at=CASE WHEN ?='sent' THEN ? ELSE sent_at END,
                      error=?
                WHERE infohash=?""",
            (status, at, status, at, (error or "")[:300] or None, infohash),
        )


def cancel(infohash: str) -> None:
    mark(infohash, "cancelled", error="已手动取消")


def retry(infohash: str) -> None:
    with db.session() as conn:
        conn.execute(
            """UPDATE deferred_downloads
                  SET status='waiting', attempts=0, first_at=?, next_at=?, error=NULL
                WHERE infohash=? AND status <> 'sent'""",
            (_now(), _now(), infohash),
        )


def list_rows(status: str = "waiting", limit: int = 100) -> list[dict[str, Any]]:
    with db.session() as conn:
        rows = conn.execute(
            """SELECT * FROM deferred_downloads
               WHERE (?='' OR status=?)
               ORDER BY next_at, first_at
               LIMIT ?""",
            (status, status, max(1, min(limit, 500))),
        ).fetchall()
    return [dict(row) for row in rows]


def stats() -> dict[str, Any]:
    at = _now()
    with db.session() as conn:
        counts = {str(r["status"]): int(r["c"]) for r in conn.execute(
            "SELECT status, COUNT(*) AS c FROM deferred_downloads GROUP BY status"
        )}
        due_count = int(conn.execute(
            "SELECT COUNT(*) AS c FROM deferred_downloads WHERE status='waiting' AND next_at<=?",
            (at,),
        ).fetchone()["c"])
    return {
        "enabled": _enabled(),
        "waiting": counts.get("waiting", 0),
        "sent": counts.get("sent", 0),
        "cancelled": counts.get("cancelled", 0),
        "expired": counts.get("expired", 0),
        "due": due_count,
        "min_seeders": _min_seeders(),
        "interval": _interval() // 60,
        "days": _days(),
        "last_run": LAST_RUN,
        "last_sent": LAST_SENT,
        "error": LAST_ERROR,
    }


def status() -> dict[str, Any]:
    """health 快照用的别名；内容与 stats() 相同。"""
    return stats()


async def _send_one(client: qbit.QbitClient, row: dict[str, Any], settings: dict[str, Any],
                    *, now: int) -> bool:
    infohash = str(row["infohash"]).lower()
    magnet = feed.build_magnet(infohash, str(row.get("title") or infohash))
    savepath = str(settings.get("qbit.savepath") or "")
    category = str(settings.get("qbit.category") or "")
    tags = str(settings.get("qbit.tags") or "")
    start_paused = bool(settings.get("qbit.start_paused"))
    only_video = bool(settings.get("qbit.only_video"))
    await client.ensure_category(category, savepath)
    added = await client.add(
        magnet, savepath=savepath, category=category, tags=tags,
        start_paused=start_paused,
    )
    repo.log_download(
        infohash, qbit_hash=infohash, savepath=savepath, category=category,
        status="added", only_video=only_video,
    )
    repo.record_code_for(infohash, status="added")
    mark(infohash, "sent", error="" if added else "qB 中已存在", now=now)
    return True


async def tick(client: qbit.QbitClient | None = None,
               *, now: int | float | None = None) -> dict[str, Any]:
    """复检一批到期的候补；返回本轮统计。"""
    global LAST_RUN, LAST_ERROR, LAST_SENT
    at = _now(now)
    LAST_RUN = at
    if not _enabled():
        LAST_ERROR = None
        return {"ok": True, "enabled": False, "checked": 0, "sent": 0}

    rows = due(now=at)
    if not rows:
        LAST_ERROR = None
        return {"ok": True, "enabled": True, "checked": 0, "sent": 0}

    valid: list[dict[str, Any]] = []
    for row in rows:
        size = int(row.get("size_bytes") or 0)
        if size < selector.MIN_BYTES or size > selector.HARD_MAX_BYTES:
            mark(str(row["infohash"]), "expired", error="体积不在 1–20 GiB 范围")
            continue
        if _days() and at - int(row.get("first_at") or at) > _days() * 86400:
            mark(str(row["infohash"]), "expired", error=f"超过 {_days()} 天仍未活跃")
            continue
        valid.append(row)
    if not valid:
        LAST_ERROR = None
        return {"ok": True, "enabled": True, "checked": len(rows), "sent": 0}

    stats = await selector.live_stats(valid)
    own = client is None
    if client is None:
        client = qbit.client_from_settings()
    sent = 0
    error: str | None = None
    try:
        existing: set[str] = set()
        try:
            existing = {str(r.get("hash") or "").lower() for r in await client.info()}
        except Exception as exc:  # noqa: BLE001 - qB 暂时不可用，下一轮再来
            error = f"qB 查询失败：{exc}"
            for row in valid:
                infohash = str(row["infohash"])
                stat = stats.get(infohash) or {}
                reschedule(
                    infohash, seeders=int(stat.get("seeders") or 0),
                    leechers=int(stat.get("leechers") or 0),
                    completed=int(stat.get("completed") or 0),
                    error=error, now=at,
                )
            LAST_ERROR = error
            return {"ok": False, "enabled": True, "checked": len(valid), "sent": 0, "error": error}

        settings = settings_store.get_all()
        for row in valid:
            if sent >= MAX_SEND_PER_TICK:
                break
            infohash = str(row["infohash"]).lower()
            stat = stats.get(infohash)
            seeders = int((stat or {}).get("seeders") or 0)
            leechers = int((stat or {}).get("leechers") or 0)
            completed = int((stat or {}).get("completed") or 0)
            if not stat or seeders < _min_seeders():
                reschedule(
                    infohash, seeders=seeders, leechers=leechers, completed=completed,
                    error=f"当前 {seeders} 个做种，低于阈值 {_min_seeders()}", now=at,
                )
                continue
            if row.get("code_key") and repo.code_downloaded(str(row["code_key"])):
                mark(infohash, "cancelled", error="同番号已下载")
                continue
            mates = repo.payload_siblings(row.get("payload_key"), infohash) if row.get("payload_key") else []
            if infohash in existing or any(str(m.get("infohash") or "").lower() in existing for m in mates):
                mark(infohash, "sent", error="qB 中已存在")
                continue
            try:
                await _send_one(client, row, settings, now=at)
            except Exception as exc:  # noqa: BLE001 - 单条失败不拖垮整轮
                logger.warning("deferred send failed %s: %s", infohash[:8], exc)
                reschedule(
                    infohash, seeders=seeders, leechers=leechers, completed=completed,
                    error=f"发送失败：{exc}", now=at,
                )
                continue
            sent += 1
            LAST_SENT = ([infohash] + LAST_SENT)[:10]
    finally:
        if own:
            await client.close()
    LAST_ERROR = error
    return {"ok": True, "enabled": True, "checked": len(valid), "sent": sent}


async def loop() -> None:
    global LAST_ERROR
    while True:
        try:
            result = await tick()
            if result.get("sent"):
                logger.info("deferred: 自动补发 %s 条", result["sent"])
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 - 后台循环必须活下去
            LAST_ERROR = str(exc)
            logger.warning("deferred loop failed: %s", exc)
        await asyncio.sleep(INTERVAL)
