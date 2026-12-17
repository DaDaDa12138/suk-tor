"""死种候补队列。

手动发送时实时 scrape 不到做种，不直接丢掉：先落一张表，后台按 next_at
复检；等 tracker 上重新出现足够做种，再自动补发到 qBittorrent。

这里刻意不碰自动规则：只有用户手动点过「下载」的种子才会进来，避免规则
扫描把历史库里的死种重新灌进队列。

并发边界：后台 tick、手动发送、取消、重新登记共用同一把「按事件循环」
互斥锁。锁内只做数据库 CAS 与网络发送，不把 SQLite 事务跨 await 持有。
"""

from __future__ import annotations

import asyncio
import logging
import os
import time
import uuid
from contextlib import asynccontextmanager
from typing import Any, AsyncIterator
from weakref import WeakKeyDictionary

from . import db, feed, qbit, redact, repo, selector, settings_store

logger = logging.getLogger(__name__)

INTERVAL = 60.0
BATCH = 50
MAX_SEND_PER_TICK = 2
MAX_DELAY = 6 * 3600
# 认领超过这个时间还没收尾，视为上次进程中断留下的残局。
STALE_CLAIM_SEC = 180
AUTH_POLICY_VERSION = "v2026-12-17d-1"
MAX_QUERY_LEN = 120

VALID_STATUSES = {"", "waiting", "sent", "cancelled", "expired"}
VALID_SORTS = {
    "next_at": "next_at ASC, first_at ASC, infohash ASC",
    "first_at": "first_at ASC, infohash ASC",
    "last_at": "last_at DESC, infohash ASC",
    "attempts": "attempts DESC, next_at ASC, infohash ASC",
    "seeders": "seeders DESC, next_at ASC, infohash ASC",
}
STATUS_LABELS = {
    "waiting": "等待复检",
    "sent": "已送入 qB",
    "cancelled": "已取消",
    "expired": "已过期",
}
STATUS_HINTS = {
    "waiting": "等待 tracker 复检；做种达到阈值后会补发到 qB",
    "sent": "已确认存在于 qB，不等于下载完成",
    "cancelled": "已取消，后续不会自动发送；可明确重新登记",
    "expired": "已过期，不再自动复检；可明确重新登记",
}

LAST_RUN = 0
LAST_TICK_AT = 0
LAST_ERROR: str | None = None
LAST_SENT: list[str] = []
LOOP_ALIVE = False

_INSTANCE_ID = f"{os.getpid()}-{uuid.uuid4().hex[:8]}"
_loop_locks: WeakKeyDictionary[asyncio.AbstractEventLoop, asyncio.Lock] = WeakKeyDictionary()
_loop_events: WeakKeyDictionary[asyncio.AbstractEventLoop, asyncio.Event] = WeakKeyDictionary()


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


def worker_alive() -> bool:
    """后台复检循环是否真的在跑；没有 worker 时不假装可以自动发送。"""
    return bool(LOOP_ALIVE)


def _safe_error(value: Any, limit: int = 240) -> str:
    return redact.sanitize_error(value, limit=limit)


def _safe_text(value: Any, limit: int = 200) -> str:
    return redact.sanitize_error(value, limit=limit) if value else ""


def _lock() -> asyncio.Lock:
    loop = asyncio.get_running_loop()
    lock = _loop_locks.get(loop)
    if lock is None:
        lock = asyncio.Lock()
        _loop_locks[loop] = lock
    return lock


@asynccontextmanager
async def mutation_lock() -> AsyncIterator[None]:
    """串行化候补状态变更；只在单个事件循环内有效。"""
    async with _lock():
        yield


def _wake_event() -> asyncio.Event:
    loop = asyncio.get_running_loop()
    event = _loop_events.get(loop)
    if event is None:
        event = asyncio.Event()
        _loop_events[loop] = event
    return event


def _wake() -> None:
    try:
        _wake_event().set()
    except RuntimeError:
        return


async def _wait_for_wake(timeout: float) -> None:
    event = _wake_event()
    event.clear()
    try:
        await asyncio.wait_for(event.wait(), timeout=timeout)
    except asyncio.TimeoutError:
        return


def _get_row(infohash: str) -> dict[str, Any] | None:
    with db.session() as conn:
        row = conn.execute(
            "SELECT * FROM deferred_downloads WHERE infohash=?", (infohash,)
        ).fetchone()
    return dict(row) if row else None


def _stale_claims(at: int) -> list[dict[str, Any]]:
    with db.session() as conn:
        rows = conn.execute(
            """SELECT * FROM deferred_downloads
               WHERE status='waiting' AND claim_at > 0"""
        ).fetchall()
    stale: list[dict[str, Any]] = []
    for row in rows:
        data = dict(row)
        owner = str(data.get("claim_owner") or "")
        claimed_at = int(data.get("claim_at") or 0)
        if owner != _INSTANCE_ID or at - claimed_at > STALE_CLAIM_SEC:
            stale.append(data)
    return stale


def enqueue(row: dict[str, Any], *, error: str = "", now: int | float | None = None,
            checked: bool = False, seeders_known: bool = False,
            auth_kind: str = "", auth_savepath: str | None = None,
            auth_category: str | None = None,
            auth_source_id: int | None = None,
            evidence_rev: str | None = None) -> None:
    """Insert/refresh a waiting record.

    Runtime auto-send authorization exists ONLY when explicitly granted by
    register_wait()/requeue with auth_kind 'explicit_wait'/'explicit_requeue'
    plus a source relation and evidence revision. The default (test fixtures,
    direct enqueue) writes an un-authorized legacy_review row and never sends.
    """
    infohash = str(row.get("infohash") or "").lower()
    if not infohash:
        return
    at = _now(now)
    last_check = at if checked else None
    known = 1 if checked and seeders_known else 0
    authorized = (
        auth_kind in ("explicit_wait", "explicit_requeue")
        and auth_source_id is not None and bool(evidence_rev)
    )
    policy_state = "authorized" if authorized else "legacy_review"
    policy_reason = None if authorized else "尚未明确授权；请选择来源版本后重新登记"
    auth_hash = infohash if authorized else None
    auth_at = at if authorized else None
    auth_policy_version = AUTH_POLICY_VERSION if authorized else None
    auth_source_id = int(auth_source_id) if authorized else None
    evidence_rev = evidence_rev if authorized else None
    auth_savepath = auth_savepath if authorized else None
    auth_category = auth_category if authorized else None
    if authorized and (auth_savepath is None or auth_category is None):
        # Capture the destination at explicit authorization; later settings changes
        # invalidate the grant instead of silently redirecting the send.
        dest = settings_store.get_all()
        if auth_savepath is None:
            auth_savepath = str(dest.get("qbit.savepath") or "")
        if auth_category is None:
            auth_category = str(dest.get("qbit.category") or "")
    with db.session() as conn:
        conn.execute(
            """INSERT INTO deferred_downloads(
                   infohash, code_key, code, title, size_bytes, source_id, payload_key,
                   seeders, leechers, completed, status, attempts,
                   first_at, last_at, next_at, sent_at, error,
                   last_check_at, seeders_known, claim_at, claim_owner, priority,
                   policy_state, policy_reason,
                   auth_kind, auth_at, auth_hash, auth_policy_version, auth_savepath, auth_category,
                   auth_source_id, evidence_rev)
               VALUES(?,?,?,?,?,?,?,?,?,?,'waiting',0,?,?,?,NULL,?,?,?,0,NULL,0,?,?,
                      ?,?,?,?,?,?,?,?)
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
                   error=excluded.error,
                   last_check_at=excluded.last_check_at,
                   seeders_known=excluded.seeders_known,
                   claim_at=0,
                   claim_owner=NULL,
                   priority=0,
                   policy_state=excluded.policy_state,
                   policy_reason=excluded.policy_reason,
                   auth_kind=excluded.auth_kind,
                   auth_at=excluded.auth_at,
                   auth_hash=excluded.auth_hash,
                   auth_policy_version=excluded.auth_policy_version,
                   auth_savepath=excluded.auth_savepath,
                   auth_category=excluded.auth_category,
                   auth_source_id=excluded.auth_source_id,
                   evidence_rev=excluded.evidence_rev
                 WHERE deferred_downloads.status <> 'sent'""",
            (
                infohash,
                _safe_text(row.get("code_key"), 80) or None,
                _safe_text(row.get("code"), 80) or None,
                _safe_text(row.get("title"), 240),
                int(row.get("size_bytes") or 0),
                row.get("source_id"),
                row.get("payload_key"),
                int(row.get("seeders") or 0),
                int(row.get("leechers") or 0),
                int(row.get("completed") or 0),
                at,
                at,
                at + _interval(),
                _safe_error(error) if error else None,
                last_check,
                known,
                policy_state,
                policy_reason,
                auth_kind if authorized else None,
                auth_at,
                auth_hash,
                auth_policy_version,
                auth_savepath,
                auth_category,
                auth_source_id,
                evidence_rev,
            ),
        )


def due(limit: int = BATCH, *, now: int | float | None = None) -> list[dict[str, Any]]:
    at = _now(now)
    with db.session() as conn:
        rows = conn.execute(
            """SELECT * FROM deferred_downloads
               WHERE status='waiting' AND policy_state='authorized' AND next_at<=?
                 AND auth_source_id IS NOT NULL AND COALESCE(evidence_rev,'') <> ''
               ORDER BY priority DESC, next_at, attempts, first_at, infohash
               LIMIT ?""",
            (at, max(1, min(limit, 200))),
        ).fetchall()
    return [dict(row) for row in rows]


def _record_checks(rows: list[dict[str, Any]], stats: dict[str, Any], at: int) -> None:
    """把这一轮 tracker 结果落到候补行；没探测到的与 0 做种分开标记。"""
    with db.session() as conn:
        for row in rows:
            infohash = str(row.get("infohash") or "").lower()
            stat = stats.get(infohash)
            seeders = int((stat or {}).get("seeders") or 0)
            leechers = int((stat or {}).get("leechers") or 0)
            completed = int((stat or {}).get("completed") or 0)
            conn.execute(
                """UPDATE deferred_downloads
                      SET last_check_at=?, seeders=?, leechers=?, completed=?, seeders_known=?
                    WHERE infohash=? AND status='waiting' AND claim_at=0""",
                (at, seeders, leechers, completed, 1 if stat is not None else 0, infohash),
            )


def reschedule(infohash: str, *, seeders: int, leechers: int, completed: int,
               error: str = "", now: int | float | None = None,
               checked: bool = True, seeders_known: bool = True) -> None:
    at = _now(now)
    with db.session() as conn:
        row = conn.execute(
            "SELECT attempts FROM deferred_downloads WHERE infohash=?",
            (infohash,),
        ).fetchone()
        attempts = int(row["attempts"] if row else 0) + 1
        sets = """attempts=?, seeders=?, leechers=?, completed=?,
                  last_at=?, next_at=?, error=?, claim_at=0, claim_owner=NULL, priority=0"""
        params: list[Any] = [
            attempts, int(seeders), int(leechers), int(completed),
            at, at + _delay(attempts), _safe_error(error) if error else None,
        ]
        if checked:
            sets += ", last_check_at=?, seeders_known=?"
            params.extend([at, 1 if seeders_known else 0])
        params.append(infohash)
        conn.execute(
            f"""UPDATE deferred_downloads SET {sets}
                WHERE infohash=? AND status='waiting'""",
            params,
        )


def mark(infohash: str, status: str, *, error: str | None = None,
         now: int | float | None = None) -> None:
    at = _now(now)
    with db.session() as conn:
        conn.execute(
            """UPDATE deferred_downloads
                  SET status=?, last_at=?,
                      sent_at=CASE WHEN ?='sent' THEN ? ELSE sent_at END,
                      error=?, claim_at=0, claim_owner=NULL, priority=0
                WHERE infohash=?""",
            (status, at, status, at, _safe_error(error) if error else None, infohash),
        )


def _claim(infohash: str, at: int) -> bool:
    with db.session() as conn:
        cur = conn.execute(
            """UPDATE deferred_downloads
                  SET claim_at=?, claim_owner=?, priority=0
                WHERE infohash=? AND status='waiting' AND claim_at=0""",
            (at, _INSTANCE_ID, infohash),
        )
        return cur.rowcount > 0


async def register_wait(row: dict[str, Any], source_id: int | None = None,
                       evidence_rev: str | None = None) -> dict[str, Any]:
    """Explicit user choice: wait for this exact hash from the selected source.

    Authorization is bound to source_id + evidence_rev + policy version + destination;
    an old waiting row is re-authorized only against the current evidence.
    Terminal records are explicitly re-registered; sent records never revive."""
    infohash = str(row.get("infohash") or "").lower()
    if not _enabled():
        return {"ok": False, "http": 409, "code": "disabled",
                "error": "死种候补已禁用，请先在设置中开启"}
    if not worker_alive():
        return {"ok": False, "http": 503, "code": "worker_stopped",
                "error": "后台 worker 未运行，自动复检已暂停"}
    at = _now()
    async with mutation_lock():
        current = _get_row(infohash)
        if current and str(current.get("status") or "") == "sent":
            return {"ok": False, "http": 409, "code": "already_sent",
                    "error": "已送入 qB，不能重复登记，避免重复提交",
                    "item": public_item(current, now=at)}
        settings_now = settings_store.get_all()
        dest_savepath = str(settings_now.get("qbit.savepath") or "")
        dest_category = str(settings_now.get("qbit.category") or "")
        resolved = selector.resolve_candidate(infohash, source_id, evidence_rev, {}, now=at)
        if not resolved.get("ok"):
            reason = str(resolved.get("error") or "来源证据不可用")
            if current and str(current.get("status") or "") == "waiting":
                with db.session() as conn:
                    conn.execute(
                        "UPDATE deferred_downloads SET policy_state='blocked', policy_reason=? WHERE infohash=?",
                        (reason, infohash),
                    )
            return {"ok": False, "http": int(resolved.get("http") or 409),
                    "code": str(resolved.get("error_code") or "policy_blocked"), "error": reason}
        fresh_row = resolved["row"]
        evaluated = resolved["evaluated"]
        auth_source = int(resolved["source_id"])
        rev = str(resolved["evidence_rev"])
        if not evaluated.get("eligible"):
            reason = "不符合当前策略：" + selector.reason_text(evaluated)
            if current and str(current.get("status") or "") == "waiting":
                with db.session() as conn:
                    conn.execute(
                        "UPDATE deferred_downloads SET policy_state='blocked', policy_reason=? WHERE infohash=?",
                        (reason, infohash),
                    )
            return {"ok": False, "http": 409, "code": "policy_blocked", "error": reason}
        if current and str(current.get("status") or "") == "waiting":
            if _claim_is_live(current, at) and worker_alive():
                return {"ok": False, "http": 409, "code": "checking",
                        "error": "正在复检或发送，请等待本轮结果",
                        "item": public_item(current, now=at)}
            with db.session() as conn:
                conn.execute(
                    """UPDATE deferred_downloads
                          SET policy_state='authorized', policy_reason=NULL,
                              next_at=?, priority=1, claim_at=0, claim_owner=NULL,
                              auth_kind='explicit_wait', auth_at=?, auth_hash=?,
                              auth_policy_version=?, auth_savepath=?, auth_category=?,
                              auth_source_id=?, evidence_rev=?
                        WHERE infohash=? AND status='waiting'""",
                    (at, at, infohash, AUTH_POLICY_VERSION, dest_savepath, dest_category,
                     auth_source, rev, infohash),
                )
            _wake()
            fresh = _get_row(infohash) or current
            return {"ok": True, "http": 202, "started": True, "action": "wait",
                    "item": public_item(fresh, now=at)}
        # New or terminal (cancelled/expired): explicit registration is a fresh start.
        enqueue(fresh_row or row, error="用户明确选择等待此版本", now=at, checked=False,
                seeders_known=False, auth_kind="explicit_wait",
                auth_savepath=dest_savepath, auth_category=dest_category,
                auth_source_id=auth_source, evidence_rev=rev)
        _wake()
        fresh = _get_row(infohash) or row
        return {"ok": True, "http": 202, "started": True, "action": "wait",
                "item": public_item(fresh, now=at)}


async def cancel(infohash: str) -> dict[str, Any]:
    """取消等待中的候补；已经送入 qB 的记录绝不被静默改回 cancelled。"""
    infohash = infohash.lower()
    at = _now()
    async with mutation_lock():
        row = _get_row(infohash)
        if not row:
            return {"ok": False, "http": 404, "code": "not_found",
                    "error": "候补记录不存在"}
        status = str(row.get("status") or "")
        if status == "sent":
            return {"ok": False, "http": 409, "code": "already_sent",
                    "error": "已送入 qB，不能取消；qB 中的任务请在下载页处理",
                    "item": public_item(row, now=at)}
        if status == "expired":
            return {"ok": False, "http": 409, "code": "terminal",
                    "error": "记录已过期，无需取消；需要继续复检请重新登记",
                    "item": public_item(row, now=at)}
        if status == "cancelled":
            return {"ok": True, "http": 200, "already": True, "item": public_item(row, now=at)}
        mark(infohash, "cancelled", error="已手动取消", now=at)
        return {"ok": True, "http": 200, "item": public_item(_get_row(infohash) or row, now=at)}


def _auth_fields_valid(row: dict[str, Any]) -> bool:
    infohash = str(row.get("infohash") or "").lower()
    return (
        str(row.get("auth_kind") or "") in ("explicit_wait", "explicit_requeue")
        and str(row.get("auth_hash") or "") == infohash
        and str(row.get("auth_policy_version") or "") == AUTH_POLICY_VERSION
        and row.get("auth_source_id") is not None
        and bool(row.get("evidence_rev"))
    )


def _policy_authorize(row: dict[str, Any], *, source_id: int | None = None,
                      evidence_rev: str | None = None,
                      stats: dict[str, dict[str, int]] | None = None,
                      now: int | None = None) -> tuple[bool, str, dict[str, Any] | None]:
    """Revalidate the exact source relation + evidence revision + policy.

    The deferred snapshot is never authoritative. Without a recorded source and
    evidence revision (old explicit rows included), nothing auto-sends.
    """
    infohash = str(row.get("infohash") or "").lower()
    sid = source_id if source_id is not None else row.get("auth_source_id")
    rev = evidence_rev if evidence_rev is not None else row.get("evidence_rev")
    if sid is None or not rev:
        return False, "缺少来源或证据版本，请重新选择来源版本并登记", None
    try:
        result = selector.resolve_candidate(
            infohash, int(sid), str(rev), stats or {}, now=now
        )
    except Exception:  # noqa: BLE001 - fail closed
        return False, "暂时无法读取最新种子信息，保留记录但不发送", None
    if not result.get("ok"):
        return False, "不符合当前策略：" + str(result.get("error") or "来源证据不可用"), None
    evaluated = result["evaluated"]
    if not evaluated.get("eligible"):
        return False, "不符合当前策略：" + selector.reason_text(evaluated), None
    return True, "", result


async def retry(infohash: str, action: str = "retry", source_id: int | None = None,
                evidence_rev: str | None = None) -> dict[str, Any]:
    """安排立即复检（不重置节奏）或对已终止记录明确重新登记。"""
    infohash = infohash.lower()
    action = (action or "retry").strip().lower()
    if action not in ("retry", "requeue"):
        return {"ok": False, "http": 400, "code": "invalid_action",
                "error": "action 只能是 retry 或 requeue"}
    if not _enabled():
        return {"ok": False, "http": 409, "code": "disabled",
                "error": "死种候补已禁用，请先在设置中开启"}
    if not worker_alive():
        return {"ok": False, "http": 503, "code": "worker_stopped",
                "error": "后台 worker 未运行，自动复检已暂停"}
    at = _now()
    async with mutation_lock():
        row = _get_row(infohash)
        if not row:
            return {"ok": False, "http": 404, "code": "not_found",
                    "error": "候补记录不存在"}
        settings_now = settings_store.get_all()
        dest_savepath = str(settings_now.get("qbit.savepath") or "")
        dest_category = str(settings_now.get("qbit.category") or "")
        status = str(row.get("status") or "")
        if status == "sent":
            return {"ok": False, "http": 409, "code": "already_sent",
                    "error": "已送入 qB，不能重新登记，避免重复提交",
                    "item": public_item(row, now=at)}
        if status == "waiting":
            policy_state = str(row.get("policy_state") or "authorized")
            if action == "requeue" and policy_state == "authorized":
                return {"ok": False, "http": 409, "code": "not_terminal",
                        "error": "记录仍在等待复检，不需要重新登记；可直接安排复检",
                        "item": public_item(row, now=at)}
            if action == "requeue" and policy_state != "authorized":
                ok, reason, resolved = _policy_authorize(row, source_id=source_id,
                                                          evidence_rev=evidence_rev, now=at)
                auth_source = int(resolved["source_id"]) if ok and resolved else None
                rev = str(resolved["evidence_rev"]) if ok and resolved else None
                with db.session() as conn:
                    conn.execute(
                        """UPDATE deferred_downloads
                              SET policy_state=?, policy_reason=?, next_at=?, priority=1,
                                  claim_at=0, claim_owner=NULL,
                                  auth_kind='explicit_requeue', auth_at=?, auth_hash=?,
                                  auth_policy_version=?, auth_savepath=?, auth_category=?,
                                  auth_source_id=?, evidence_rev=?
                            WHERE infohash=? AND status='waiting'""",
                        ("authorized" if ok else "blocked", None if ok else reason, at,
                         at, infohash, AUTH_POLICY_VERSION, dest_savepath, dest_category,
                         auth_source, rev, infohash),
                    )
                if not ok:
                    return {"ok": False, "http": 409, "code": "policy_blocked",
                            "error": reason, "item": public_item(_get_row(infohash) or row, now=at)}
                _wake()
                return {"ok": True, "http": 202, "started": True, "action": "requeue",
                        "item": public_item(_get_row(infohash) or row, now=at)}
            if policy_state != "authorized":
                return {"ok": False, "http": 409, "code": "requeue_required",
                        "error": "旧候补尚未明确授权，请选择重新登记并确认当前策略",
                        "item": public_item(row, now=at)}
            if not _auth_fields_valid(row):
                return {"ok": False, "http": 409, "code": "requeue_required",
                        "error": "授权缺少来源或证据版本，请重新登记并确认当前策略",
                        "item": public_item(row, now=at)}
            # Scheduling an immediate recheck is safe without re-resolving here:
            # the due/tick/claim/send steps revalidate the exact evidence revision.
            if _claim_is_live(row, at) and worker_alive():
                return {"ok": False, "http": 409, "code": "checking",
                        "error": "正在复检或发送，请等待本轮结果",
                        "item": public_item(row, now=at)}
            with db.session() as conn:
                conn.execute(
                    """UPDATE deferred_downloads
                          SET next_at=?, priority=1, claim_at=0, claim_owner=NULL
                        WHERE infohash=? AND status='waiting'""",
                    (at, infohash),
                )
        else:
            if action != "requeue":
                return {"ok": False, "http": 409, "code": "requeue_required",
                        "error": "该记录已终止，需要明确重新登记后才能继续复检",
                        "item": public_item(row, now=at)}
            ok, reason, resolved = _policy_authorize(row, source_id=source_id,
                                                      evidence_rev=evidence_rev, now=at)
            if not ok:
                with db.session() as conn:
                    conn.execute(
                        """UPDATE deferred_downloads SET policy_state='blocked', policy_reason=?
                            WHERE infohash=?""", (reason, infohash),
                    )
                return {"ok": False, "http": 409, "code": "policy_blocked",
                        "error": reason, "item": public_item(_get_row(infohash) or row, now=at)}
            auth_source = int(resolved["source_id"]) if resolved else None
            rev = str(resolved["evidence_rev"]) if resolved else None
            with db.session() as conn:
                conn.execute(
                    """UPDATE deferred_downloads
                          SET status='waiting', attempts=0, first_at=?, last_at=?,
                              next_at=?, sent_at=NULL, error=NULL, last_check_at=NULL,
                              seeders_known=0, claim_at=0, claim_owner=NULL, priority=1,
                              policy_state='authorized', policy_reason=NULL,
                              auth_kind='explicit_requeue', auth_at=?, auth_hash=?,
                              auth_policy_version=?, auth_savepath=?, auth_category=?,
                              auth_source_id=?, evidence_rev=?
                        WHERE infohash=? AND status IN ('cancelled','expired')""",
                    (at, at, at, at, infohash, AUTH_POLICY_VERSION, dest_savepath, dest_category,
                     auth_source, rev, infohash),
                )
        _wake()
        fresh = _get_row(infohash) or row
        return {"ok": True, "http": 202, "started": True,
                "action": "requeue" if status in ("cancelled", "expired") else "retry",
                "item": public_item(fresh, now=at)}


def _escape_like(value: str) -> str:
    return value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def list_page(status: str = "waiting", limit: int = 100, offset: int = 0,
              q: str = "", sort: str = "next_at") -> dict[str, Any]:
    """分页/搜索/筛选候补记录；排序字段走白名单，永远带 infohash 唯一兜底。"""
    status = str(status or "")
    if status not in VALID_STATUSES:
        raise ValueError("status 只能是 waiting/sent/cancelled/expired 或空串")
    sort = str(sort or "next_at")
    if sort not in VALID_SORTS:
        raise ValueError("sort 只能是 next_at/first_at/last_at/attempts/seeders")
    try:
        limit = int(limit)
        offset = int(offset)
    except (TypeError, ValueError):
        raise ValueError("limit 和 offset 必须是整数") from None
    if limit < 1 or limit > 200:
        raise ValueError("limit 必须在 1–200 之间")
    if offset < 0:
        raise ValueError("offset 不能为负数")
    q = str(q or "").strip()
    if len(q) > MAX_QUERY_LEN:
        raise ValueError(f"搜索词不能超过 {MAX_QUERY_LEN} 个字符")

    clauses = ["(?='' OR status=?)"]
    params: list[Any] = [status, status]
    if q:
        like = f"%{_escape_like(q)}%"
        clauses.append(
            """(title LIKE ? ESCAPE '\\' OR code LIKE ? ESCAPE '\\'
                 OR code_key LIKE ? ESCAPE '\\' OR infohash LIKE ? ESCAPE '\\')"""
        )
        params.extend([like, like, like, like])
    where = " AND ".join(clauses)
    order = VALID_SORTS[sort]
    with db.session() as conn:
        total = int(conn.execute(
            f"SELECT COUNT(*) AS c FROM deferred_downloads WHERE {where}", params
        ).fetchone()["c"])
        rows = conn.execute(
            f"""SELECT * FROM deferred_downloads
                WHERE {where}
                ORDER BY {order}
                LIMIT ? OFFSET ?""",
            [*params, limit, offset],
        ).fetchall()
    return {
        "items": [dict(row) for row in rows],
        "total": total,
        "limit": limit,
        "offset": offset,
        "status": status,
        "q": q,
        "sort": sort,
        "has_more": offset + len(rows) < total,
    }


def list_rows(status: str = "waiting", limit: int = 100) -> list[dict[str, Any]]:
    """兼容旧调用：只取第一页原始行。"""
    return list_page(status=status, limit=min(max(1, int(limit)), 200), offset=0)["items"]


def _claim_is_live(row: dict[str, Any], at: int) -> bool:
    claim_at = int(row.get("claim_at") or 0)
    if claim_at <= 0:
        return False
    return (str(row.get("claim_owner") or "") == _INSTANCE_ID
            or at - claim_at <= STALE_CLAIM_SEC)


def public_item(row: dict[str, Any], *, now: int | float | None = None,
                enabled: bool | None = None, alive: bool | None = None) -> dict[str, Any]:
    at = _now(now)
    enabled = _enabled() if enabled is None else enabled
    alive = worker_alive() if alive is None else alive
    status = str(row.get("status") or "waiting")
    policy_state = str(row.get("policy_state") or "authorized")
    policy_reason = row.get("policy_reason")
    auth_valid = _auth_fields_valid(row)
    if policy_state == "authorized" and not auth_valid:
        policy_state = "legacy_review"
        policy_reason = "授权缺少来源或证据版本，请重新选择来源版本并登记"
    error = _safe_error(row.get("error")) if row.get("error") else None
    checking = bool(status == "waiting" and alive and _claim_is_live(row, at))
    if status == "waiting" and policy_state != "authorized":
        if not enabled:
            retry_allowed, retry_action, retry_reason = False, None, "死种候补已禁用，请先在设置中开启"
        elif not alive:
            retry_allowed, retry_action, retry_reason = False, None, "后台 worker 未运行，自动复检已暂停"
        elif checking:
            retry_allowed, retry_action, retry_reason = False, None, "正在复检或发送，请等待本轮结果"
        else:
            retry_allowed, retry_action, retry_reason = True, "requeue", policy_reason or "旧候补需按 1–10 GiB 规则复核；确认后重新登记"
    elif status == "waiting":
        if not enabled:
            retry_allowed, retry_action, retry_reason = False, None, "死种候补已禁用，请先在设置中开启"
        elif not alive:
            retry_allowed, retry_action, retry_reason = False, None, "后台 worker 未运行，自动复检已暂停"
        elif checking:
            retry_allowed, retry_action, retry_reason = False, None, "正在复检或发送，请等待本轮结果"
        else:
            retry_allowed, retry_action, retry_reason = True, "retry", None
    elif status in ("cancelled", "expired"):
        if not enabled:
            retry_allowed, retry_action, retry_reason = False, None, "死种候补已禁用，请先在设置中开启"
        elif not alive:
            retry_allowed, retry_action, retry_reason = False, None, "后台 worker 未运行，自动复检已暂停"
        else:
            retry_allowed, retry_action, retry_reason = True, "requeue", None
    else:
        retry_allowed, retry_action, retry_reason = False, None, "已送入 qB，不能重复登记，避免重复提交"
    terminal_at = None
    if status == "sent":
        terminal_at = row.get("sent_at")
    elif status in ("cancelled", "expired"):
        terminal_at = row.get("last_at")
    data = {
        "infohash": row.get("infohash"),
        "code_key": _safe_text(row.get("code_key"), 80),
        "code": _safe_text(row.get("code"), 80),
        "title": _safe_text(row.get("title"), 240),
        "size_bytes": int(row.get("size_bytes") or 0),
        "source_id": row.get("source_id"),
        "payload_key": row.get("payload_key"),
        "seeders": int(row.get("seeders") or 0),
        "leechers": int(row.get("leechers") or 0),
        "completed": int(row.get("completed") or 0),
        "seeders_known": bool(row.get("seeders_known")),
        "status": status,
        "status_label": STATUS_LABELS.get(status, status),
        "status_hint": STATUS_HINTS.get(status, ""),
        "attempts": int(row.get("attempts") or 0),
        "first_at": int(row.get("first_at") or 0),
        "last_at": int(row.get("last_at") or 0),
        "last_check_at": row.get("last_check_at"),
        "next_at": int(row.get("next_at") or 0),
        "next_in": max(0, int(row.get("next_at") or 0) - at) if status == "waiting" else 0,
        "sent_at": row.get("sent_at"),
        "terminal_at": terminal_at,
        "error": error,
        "last_advice": redact.advice_for_error(row.get("error")) if error and status == "waiting" else None,
        "checking": checking,
        "policy_state": policy_state,
        "policy_reason": policy_reason,
        "auth_kind": row.get("auth_kind"),
        "auth_at": row.get("auth_at"),
        "auth_policy_version": row.get("auth_policy_version"),
        "auth_source_id": row.get("auth_source_id"),
        "evidence_rev": row.get("evidence_rev"),
        "auto_execute": bool(status == "waiting" and policy_state == "authorized" and auth_valid and enabled and alive),
        "retry_allowed": retry_allowed and (status != "waiting" or policy_state == "authorized" or retry_action == "requeue"),
        "retry_action": retry_action,
        "retry_reason": retry_reason,
    }
    return data


def public_items(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    enabled = _enabled()
    alive = worker_alive()
    at = _now()
    return [public_item(row, now=at, enabled=enabled, alive=alive) for row in rows]


def stats() -> dict[str, Any]:
    at = _now()
    with db.session() as conn:
        counts = {str(r["status"]): int(r["c"]) for r in conn.execute(
            "SELECT status, COUNT(*) AS c FROM deferred_downloads GROUP BY status"
        )}
        due_count = int(conn.execute(
            """SELECT COUNT(*) AS c FROM deferred_downloads
                WHERE status='waiting' AND policy_state='authorized'
                  AND auth_source_id IS NOT NULL AND COALESCE(evidence_rev,'')<>''
                  AND auth_kind IN ('explicit_wait','explicit_requeue')
                  AND auth_policy_version=? AND next_at<=?""",
            (AUTH_POLICY_VERSION, at),
        ).fetchone()["c"])
        valid_authorized = int(conn.execute(
            """SELECT COUNT(*) AS c FROM deferred_downloads
                WHERE status='waiting' AND policy_state='authorized'
                  AND auth_kind IN ('explicit_wait','explicit_requeue')
                  AND auth_hash=infohash AND auth_policy_version=?
                  AND auth_source_id IS NOT NULL AND COALESCE(evidence_rev,'')<>''""",
            (AUTH_POLICY_VERSION,),
        ).fetchone()["c"])
        review_count = max(0, counts.get("waiting", 0) - valid_authorized)
    return {
        "enabled": _enabled(),
        "worker_alive": worker_alive(),
        "waiting": counts.get("waiting", 0),
        "sent": counts.get("sent", 0),
        "cancelled": counts.get("cancelled", 0),
        "expired": counts.get("expired", 0),
        "due": due_count,
        "review": review_count,
        "min_seeders": _min_seeders(),
        "interval": _interval() // 60,
        "days": _days(),
        "last_run": LAST_RUN,
        "last_tick_at": LAST_TICK_AT,
        "last_sent": LAST_SENT,
        "error": _safe_error(LAST_ERROR) if LAST_ERROR else None,
    }


def status() -> dict[str, Any]:
    """health 快照用的别名；内容与 stats() 相同。"""
    return stats()


async def _recover_stale_claims(client: qbit.QbitClient, at: int) -> int:
    stale = _stale_claims(at)
    if not stale:
        return 0
    try:
        existing = {str(r.get("hash") or "").lower() for r in await client.info()}
        info_error = None
    except Exception as exc:  # noqa: BLE001 - 上一次发送中断，先确认再决定
        existing = set()
        info_error = _safe_error(f"上次发送中断，qB 查询失败：{exc}")
    recovered = 0
    for row in stale:
        infohash = str(row.get("infohash") or "").lower()
        async with mutation_lock():
            current = _get_row(infohash)
            if not current or current.get("status") != "waiting":
                continue
            if int(current.get("claim_at") or 0) == 0:
                continue
            if info_error:
                reschedule(
                    infohash,
                    seeders=int(current.get("seeders") or 0),
                    leechers=int(current.get("leechers") or 0),
                    completed=int(current.get("completed") or 0),
                    error=info_error, now=at, checked=False,
                )
            elif infohash in existing:
                mark(infohash, "sent", error="qB 中已存在（上次发送中断后确认）", now=at)
            else:
                reschedule(
                    infohash,
                    seeders=int(current.get("seeders") or 0),
                    leechers=int(current.get("leechers") or 0),
                    completed=int(current.get("completed") or 0),
                    error="上次发送中断，未确认送达 qB；已延后复检", now=at, checked=False,
                )
            recovered += 1
    return recovered


async def _send_one(client: qbit.QbitClient, row: dict[str, Any], settings: dict[str, Any],
                    *, now: int) -> bool:
    infohash = str(row["infohash"]).lower()
    from . import smart as smart_ops
    conflict = smart_ops.unresolved_conflict(str(row.get("code_key") or ""), infohash)
    if conflict:
        raise RuntimeError(
            f"存在未确认的发送记录（{conflict['request_id']}，{conflict['status']}），"
            "请先在发送历史中核对，未提交种子")
    _dtarget, _dfp, _dtf, _daf = smart_ops._target_identity(client)
    if not smart_ops._client_current(client):
        raise RuntimeError("qBittorrent 目标配置在提交前发生变化，未提交种子；下一轮会重新核验")
    magnet = feed.build_magnet(infohash, str(row.get("title") or infohash))
    # Use the destination captured at explicit registration; later setting changes
    # must not silently redirect an already authorized send.
    savepath = str(row.get("auth_savepath") if row.get("auth_savepath") is not None
                   else (settings.get("qbit.savepath") or ""))
    category = str(row.get("auth_category") if row.get("auth_category") is not None
                   else (settings.get("qbit.category") or ""))
    _ltarget, _lfp, _ltf, _laf = smart_ops._target_identity(client)
    if not smart_ops._client_current(client) or _lfp != _dfp:
        raise RuntimeError("qBittorrent 目标配置在提交前发生变化，未提交种子；下一轮会重新核验")
    added = await client.add(magnet, savepath=savepath, category=category)
    repo.log_download(
        infohash, qbit_hash=infohash, savepath=savepath, category=category,
        status="added",
    )
    repo.record_code_for(infohash, status="added")
    return bool(added)


async def tick(client: qbit.QbitClient | None = None,
               *, now: int | float | None = None) -> dict[str, Any]:
    """复检一批到期的候补；返回本轮统计。"""
    global LAST_RUN, LAST_TICK_AT, LAST_ERROR, LAST_SENT
    at = _now(now)
    LAST_RUN = at
    LAST_TICK_AT = at
    if not _enabled():
        LAST_ERROR = None
        return {"ok": True, "enabled": False, "checked": 0, "sent": 0}

    rows = due(now=at)
    stale = _stale_claims(at)
    valid: list[dict[str, Any]] = []
    for row in rows:
        infohash = str(row["infohash"]).lower()
        # 到期判定也要和手动发送/取消串行：否则「刚送入 qB」可能被旧快照改成 expired。
        async with mutation_lock():
            current = _get_row(infohash)
            if not current or str(current.get("status") or "") != "waiting":
                continue
            if str(current.get("policy_state") or "") != "authorized":
                continue
            if not _auth_fields_valid(current):
                with db.session() as conn:
                    conn.execute(
                        """UPDATE deferred_downloads
                              SET policy_state='blocked', policy_reason=?, claim_at=0,
                                  claim_owner=NULL, priority=0
                            WHERE infohash=? AND status='waiting'""",
                        ("不符合当前策略：授权缺少来源或证据版本，请重新登记，保留记录但不发送", infohash),
                    )
                continue
            settings_check = settings_store.get_all()
            if (str(current.get("auth_savepath") or "") != str(settings_check.get("qbit.savepath") or "")
                    or str(current.get("auth_category") or "") != str(settings_check.get("qbit.category") or "")):
                with db.session() as conn:
                    conn.execute(
                        """UPDATE deferred_downloads
                              SET policy_state='blocked', policy_reason=?, claim_at=0,
                                  claim_owner=NULL, priority=0
                            WHERE infohash=? AND status='waiting'""",
                        ("不符合当前策略：目标保存路径或分类已变更，请重新登记，保留记录但不发送", infohash),
                    )
                continue
            resolved = selector.resolve_candidate(
                infohash, current.get("auth_source_id"), current.get("evidence_rev"), {}, now=at
            )
            if not resolved.get("ok") or not resolved.get("evaluated", {}).get("eligible"):
                reason = (str(resolved.get("error") or "")
                          if not resolved.get("ok") else selector.reason_text(resolved["evaluated"]))
                with db.session() as conn:
                    conn.execute(
                        """UPDATE deferred_downloads
                              SET policy_state='blocked', policy_reason=?, claim_at=0,
                                  claim_owner=NULL, priority=0
                            WHERE infohash=? AND status='waiting'""",
                        (f"不符合当前策略：{reason or '来源证据不可用'}，保留记录但不发送", infohash),
                    )
                continue
            fresh = resolved["row"]
            evaluated = resolved["evaluated"]
            if _days() and at - int(current.get("first_at") or at) > _days() * 86400:
                mark(infohash, "expired", error=f"超过 {_days()} 天仍未活跃", now=at)
                continue
            valid.append(fresh)
    if not valid and not stale:
        LAST_ERROR = None
        return {"ok": True, "enabled": True, "checked": len(rows), "sent": 0}

    own = client is None
    if client is None:
        client = qbit.client_from_settings()
    sent = 0
    qbit_error: str | None = None
    try:
        if stale:
            await _recover_stale_claims(client, at)
        if not valid:
            LAST_ERROR = None
            return {"ok": True, "enabled": True, "checked": len(rows), "sent": 0}

        live = await selector.live_stats(valid)
        _record_checks(valid, live, at)
        try:
            existing = {str(r.get("hash") or "").lower() for r in await client.info()}
        except Exception as exc:  # noqa: BLE001 - qB 暂时不可用，下一轮再来
            qbit_error = _safe_error(f"qB 查询失败：{exc}")
            async with mutation_lock():
                for row in valid:
                    infohash = str(row["infohash"]).lower()
                    stat = live.get(infohash) or {}
                    reschedule(
                        infohash, seeders=int(stat.get("seeders") or 0),
                        leechers=int(stat.get("leechers") or 0),
                        completed=int(stat.get("completed") or 0),
                        error=qbit_error, now=at, checked=True,
                        seeders_known=infohash in live,
                    )
            LAST_ERROR = qbit_error
            return {"ok": False, "enabled": True, "checked": len(valid),
                    "sent": 0, "error": qbit_error}

        settings = settings_store.get_all()
        for row in valid:
            if sent >= MAX_SEND_PER_TICK:
                break
            infohash = str(row["infohash"]).lower()
            stat = live.get(infohash)
            seeders = int((stat or {}).get("seeders") or 0)
            leechers = int((stat or {}).get("leechers") or 0)
            completed = int((stat or {}).get("completed") or 0)
            if not stat or seeders < _min_seeders():
                message = (
                    f"当前 {seeders} 个做种，低于阈值 {_min_seeders()}"
                    if stat else "未探测到做种信息（tracker 无响应或未返回）"
                )
                async with mutation_lock():
                    reschedule(
                        infohash, seeders=seeders, leechers=leechers, completed=completed,
                        error=message, now=at, checked=True, seeders_known=stat is not None,
                    )
                continue
            if qbit_error:
                reschedule(
                    infohash, seeders=seeders, leechers=leechers, completed=completed,
                    error=qbit_error, now=at, checked=True, seeders_known=True,
                )
                continue

            async with mutation_lock():
                current = _get_row(infohash)
                if not current or current.get("status") != "waiting":
                    continue
                if str(current.get("policy_state") or "") != "authorized":
                    continue
                # Final unified revalidation at the exact send moment: same
                # source-bound authorization, current evidence revision, current
                # policy, current destination and fresh tracker evidence.
                if not _auth_fields_valid(current):
                    with db.session() as conn:
                        conn.execute(
                            """UPDATE deferred_downloads
                                  SET policy_state='blocked', policy_reason=?, claim_at=0,
                                      claim_owner=NULL, priority=0
                                WHERE infohash=? AND status='waiting'""",
                            ("不符合当前策略：授权缺少来源或证据版本，请重新登记，保留记录但不发送", infohash),
                        )
                    continue
                if (str(current.get("auth_savepath") or "") != str(settings.get("qbit.savepath") or "")
                        or str(current.get("auth_category") or "") != str(settings.get("qbit.category") or "")):
                    with db.session() as conn:
                        conn.execute(
                            """UPDATE deferred_downloads
                                  SET policy_state='blocked', policy_reason=?, claim_at=0,
                                      claim_owner=NULL, priority=0
                                WHERE infohash=? AND status='waiting'""",
                            ("不符合当前策略：目标保存路径或分类已变更，请重新登记，保留记录但不发送", infohash),
                        )
                    continue
                live_stats = {infohash: stat} if stat else {}
                resolved = selector.resolve_candidate(
                    infohash, current.get("auth_source_id"), current.get("evidence_rev"),
                    live_stats, threshold=_min_seeders(), now=at,
                )
                if not resolved.get("ok"):
                    reason = str(resolved.get("error") or "来源证据不可用")
                    with db.session() as conn:
                        conn.execute(
                            """UPDATE deferred_downloads
                                  SET policy_state='blocked', policy_reason=?, claim_at=0,
                                      claim_owner=NULL, priority=0
                                WHERE infohash=? AND status='waiting'""",
                            (f"不符合当前策略：{reason}，保留记录但不发送", infohash),
                        )
                    continue
                fresh_row = resolved["row"]
                evaluated = resolved["evaluated"]
                if not evaluated.get("eligible"):
                    with db.session() as conn:
                        conn.execute(
                            """UPDATE deferred_downloads
                                  SET policy_state='blocked', policy_reason=?, claim_at=0,
                                      claim_owner=NULL, priority=0
                                WHERE infohash=? AND status='waiting'""",
                            (f"不符合当前策略：{selector.reason_text(evaluated)}，保留记录但不发送", infohash),
                        )
                    continue
                if not stat or not evaluated.get("sendable"):
                    reschedule(
                        infohash, seeders=seeders, leechers=leechers, completed=completed,
                        error="发送前复检未确认足够做种", now=at, checked=True,
                        seeders_known=stat is not None,
                    )
                    continue
                try:
                    qb_hashes = {str(r.get("hash") or "").lower() for r in await client.info()}
                except Exception as exc:  # noqa: BLE001 - unknown must never fall through to add
                    qbit_error = _safe_error(f"qB 查询失败：{exc}")
                    reschedule(
                        infohash, seeders=seeders, leechers=leechers, completed=completed,
                        error=qbit_error, now=at, checked=True, seeders_known=True,
                    )
                    continue
                if infohash in qb_hashes:
                    mark(infohash, "sent", error="qB 中已存在", now=at)
                    continue
                from . import smart as smart_ops
                conflict = smart_ops.unresolved_conflict(
                    str(current.get("code_key") or fresh_row.get("code_key") or ""), infohash)
                if conflict:
                    reschedule(
                        infohash, seeders=seeders, leechers=leechers, completed=completed,
                        error=(f"存在未确认的发送记录（{conflict['request_id']}，{conflict['status']}），"
                               "请先在发送历史中核对，本次未提交种子"),
                        now=at, checked=True, seeders_known=True,
                    )
                    continue
                if not _claim(infohash, at):
                    continue
                send_row = {
                    **fresh_row,
                    "auth_savepath": current.get("auth_savepath"),
                    "auth_category": current.get("auth_category"),
                }
                try:
                    added = await _send_one(client, send_row, settings, now=at)
                except Exception as exc:  # noqa: BLE001 - 单条失败不拖垮整轮
                    logger.warning("deferred send failed %s: %s", infohash[:8], _safe_error(str(exc)))
                    safe = _safe_error(f"发送结果未确认：{exc}")
                    exists = False
                    try:
                        after = {str(r.get("hash") or "").lower() for r in await client.info()}
                        exists = infohash in after
                    except Exception:  # noqa: BLE001
                        exists = False
                    if exists:
                        try:
                            repo.log_download(
                                infohash, qbit_hash=infohash,
                                savepath=str(current.get("auth_savepath")
                                             if current.get("auth_savepath") is not None
                                             else (settings.get("qbit.savepath") or "")),
                                category=str(current.get("auth_category")
                                             if current.get("auth_category") is not None
                                             else (settings.get("qbit.category") or "")),
                                status="exists", error="发送异常后确认 qB 中已存在",
                            )
                            repo.record_code_for(infohash, status="exists")
                        except Exception:  # noqa: BLE001
                            logger.warning("deferred exists bookkeeping failed %s", infohash[:8])
                        mark(infohash, "sent", error="发送异常后确认 qB 中已存在", now=at)
                        sent += 1
                        LAST_SENT = ([infohash] + LAST_SENT)[:10]
                    else:
                        reschedule(
                            infohash, seeders=seeders, leechers=leechers,
                            completed=completed, error=safe, now=at,
                            checked=True, seeders_known=True,
                        )
                    continue
                mark(infohash, "sent", error="" if added else "qB 中已存在", now=at)
                sent += 1
                LAST_SENT = ([infohash] + LAST_SENT)[:10]
    finally:
        if own:
            await client.close()
    LAST_ERROR = qbit_error
    return {
        "ok": not bool(qbit_error),
        "enabled": True,
        "checked": len(valid),
        "sent": sent,
        **({"error": qbit_error} if qbit_error else {}),
    }


async def loop() -> None:
    global LOOP_ALIVE, LAST_ERROR
    LOOP_ALIVE = True
    try:
        while True:
            try:
                result = await tick()
                if result.get("sent"):
                    logger.info("deferred: 自动补发 %s 条", result["sent"])
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001 - 后台循环必须活下去
                LAST_ERROR = _safe_error(str(exc))
                logger.warning("deferred loop failed: %s", LAST_ERROR)
            await _wait_for_wake(INTERVAL)
    finally:
        LOOP_ALIVE = False
