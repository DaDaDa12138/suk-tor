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
import hashlib
import json
import logging
import os
import time
import uuid
from contextlib import asynccontextmanager
from typing import Any, AsyncIterator
from weakref import WeakKeyDictionary

from . import db, feed, identity, qbit, redact, repo, selector, settings_store

logger = logging.getLogger(__name__)

INTERVAL = 60.0
BATCH = 50
MAX_SEND_PER_TICK = 2
MAX_DELAY = 6 * 3600
# 认领超过这个时间还没收尾，视为上次进程中断留下的残局。
STALE_CLAIM_SEC = 180
AUTH_POLICY_VERSION = "v2026-12-17d-1"
MAX_QUERY_LEN = 120

STATUS_GROUPS = {
    "archived_terminal": ("archived", "cancelled", "expired"),
    "sent_all": ("sent", "confirmed_present"),
}
VALID_STATUSES = {"", "authorized_waiting", "review_required", "archived",
                  "confirmed_present", "sent", "cancelled", "expired"}
# 旧客户端只认识 waiting；服务端把它映射到新的权威状态，绝不把未知状态当作授权等待。
STATUS_ALIASES = {"waiting": "authorized_waiting", "review": "review_required"}
ACTIVE_STATUSES = ("authorized_waiting", "waiting")
TERMINAL_STATUSES = ("sent", "confirmed_present", "cancelled", "expired", "archived")
WORK_CODE_SCOPE = "work_code"
EXACT_HASH_SCOPE = "exact_hash"
WORK_RULE_VERSION = "v2026-12-21c-1"
WORK_PREVIEW_TTL = 300
WORK_PREVIEW_MAX = 200
WORK_BATCH_MAX = 50
WORK_AGE_BUCKETS = (("lt_1d", 0, 86400), ("d1_7", 86400, 7 * 86400),
                    ("d8_30", 7 * 86400, 30 * 86400), ("gt_30", 30 * 86400, None))
VALID_SORTS = {
    "next_at": "next_at ASC, first_at ASC, infohash ASC",
    "first_at": "first_at ASC, infohash ASC",
    "last_at": "last_at DESC, infohash ASC",
    "attempts": "attempts DESC, next_at ASC, infohash ASC",
    "seeders": "seeders DESC, next_at ASC, infohash ASC",
}
STATUS_LABELS = {
    "authorized_waiting": "已授权等待",
    "waiting": "已授权等待",
    "review_required": "需确认",
    "archived": "已归档",
    "confirmed_present": "qB 已存在",
    "sent": "已送入 qB",
    "cancelled": "已取消",
    "expired": "已过期",
}
STATUS_HINTS = {
    "authorized_waiting": "授权有效；后台复检达标后会自动发送，发送前再次核验来源与证据",
    "waiting": "授权有效；后台复检达标后会自动发送，发送前再次核验来源与证据",
    "review_required": "旧候补或授权已失效，不会自动发送；请预览当前候选后确认",
    "archived": "已软归档，不会自动发送；可恢复后重新确认",
    "confirmed_present": "qB 中已存在同 hash 任务，不会重复发送",
    "sent": "已确认存在于 qB，不等于下载完成",
    "cancelled": "已取消，后续不会自动发送；可明确重新登记",
    "expired": "已过期，不再自动复检；可明确重新登记",
}

LAST_RUN = 0
LAST_TICK_AT = 0
LAST_ERROR: str | None = None
LAST_SENT: list[str] = []
_RECONCILE_TICKS = 0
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
    try:
        await asyncio.wait_for(event.wait(), timeout=timeout)
    except asyncio.TimeoutError:
        return
    else:
        # A request accepted during tick() may already have signalled the next round.
        event.clear()


def canonical_key(value: Any) -> str:
    """Canonical deferred row key: exact hashes lowercase, wc: codes normalized.

    Work-code rows are stored under ``wc:<normalized code>`` (e.g. ``wc:ABC123``),
    while API paths are case-insensitive.  Reuse the same code normalization as
    confirm_work_codes so /api/deferred/wc:... never falls through to 404.
    """
    raw = str(value or "").strip()
    if raw.lower().startswith("wc:"):
        code = raw[3:].strip()
        normalized = selector.normalize_query(code) or code.upper()
        return f"wc:{normalized}"
    return raw.lower()


def _get_row_conn(conn: Any, infohash: str) -> dict[str, Any] | None:
    row = conn.execute(
        "SELECT * FROM deferred_downloads WHERE infohash=?", (canonical_key(infohash),)
    ).fetchone()
    return dict(row) if row else None


def _get_row(infohash: str) -> dict[str, Any] | None:
    with db.session() as conn:
        return _get_row_conn(conn, infohash)


def _stale_claims(at: int) -> list[dict[str, Any]]:
    with db.session() as conn:
        rows = conn.execute(
            """SELECT * FROM deferred_downloads
               WHERE status IN ('authorized_waiting','waiting') AND claim_at > 0"""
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
            evidence_rev: str | None = None) -> bool:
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
    lifecycle_state = "authorized_waiting" if authorized else "review_required"
    scope = EXACT_HASH_SCOPE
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
        cur = conn.execute(
            """INSERT INTO deferred_downloads(
                   infohash, code_key, code, title, size_bytes, source_id, payload_key,
                   seeders, leechers, completed, status, attempts,
                   first_at, last_at, next_at, sent_at, error,
                   last_check_at, seeders_known, claim_at, claim_owner, priority,
                   policy_state, policy_reason,
                   auth_kind, auth_at, auth_hash, auth_policy_version, auth_savepath, auth_category,
                   auth_source_id, evidence_rev, lifecycle_state, scope, auth_sources_json, task_revision)
               VALUES(?,?,?,?,?,?,?,?,?,?,?,0,?,?,?,NULL,?,?,?,0,NULL,0,?,?,
                      ?,?,?,?,?,?,?,?,?,?,?,1)
               ON CONFLICT(infohash) DO UPDATE SET
                   task_revision=deferred_downloads.task_revision+1,
                   code_key=excluded.code_key,
                   code=excluded.code,
                   title=excluded.title,
                   size_bytes=excluded.size_bytes,
                   source_id=excluded.source_id,
                   payload_key=excluded.payload_key,
                   seeders=excluded.seeders,
                   leechers=excluded.leechers,
                   completed=excluded.completed,
                   status=excluded.status,
                   lifecycle_state=excluded.lifecycle_state,
                   scope=excluded.scope,
                   auth_sources_json=excluded.auth_sources_json,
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
                 WHERE deferred_downloads.status NOT IN ('sent','confirmed_present')
                   AND COALESCE(deferred_downloads.policy_state,'') <> 'uncertain'
                   AND COALESCE(deferred_downloads.terminal_reason,'') <> 'send_unconfirmed'
                   AND COALESCE(deferred_downloads.policy_reason,'') NOT LIKE '发送结果未确认%'
                   AND COALESCE(deferred_downloads.error,'') NOT LIKE '发送结果未确认%'""",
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
                lifecycle_state,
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
                lifecycle_state,
                scope,
                json.dumps([int(auth_source_id)]) if authorized and auth_source_id is not None else "[]",
            ),
        )
        return cur.rowcount > 0


def due(limit: int = BATCH, *, now: int | float | None = None) -> list[dict[str, Any]]:
    at = _now(now)
    with db.session() as conn:
        rows = conn.execute(
            """SELECT * FROM deferred_downloads
               WHERE status IN ('authorized_waiting','waiting') AND policy_state='authorized'
                 AND next_at<=?
                 AND (scope='work_code' OR (auth_source_id IS NOT NULL
                      AND COALESCE(evidence_rev,'') <> ''))
               ORDER BY priority DESC, next_at, attempts, first_at, infohash
               LIMIT ?""",
            (at, max(1, min(limit, 200))),
        ).fetchall()
    return [dict(row) for row in rows]


def _record_checks(rows: list[dict[str, Any]], stats: dict[str, Any], at: int) -> None:
    """只记录到本轮探测对应的任务；没探测到的与 0 做种分开标记。"""
    with db.session() as conn:
        for row in rows:
            infohash = str(row.get("infohash") or "").lower()
            stat = stats.get(infohash)
            seeders = int((stat or {}).get("seeders") or 0)
            leechers = int((stat or {}).get("leechers") or 0)
            completed = int((stat or {}).get("completed") or 0)
            guard_sql, guard_args = _row_guard(row, _EXACT_PROBE_TASK_FIELDS)
            conn.execute(
                f"""UPDATE deferred_downloads
                      SET last_check_at=?, seeders=?, leechers=?, completed=?, seeders_known=?
                    WHERE infohash=? AND claim_at=0 AND {guard_sql}""",
                (at, seeders, leechers, completed, 1 if stat is not None else 0, infohash, *guard_args),
            )


def reschedule(infohash: str, *, seeders: int, leechers: int, completed: int,
               error: str = "", now: int | float | None = None,
               checked: bool = True, seeders_known: bool = True,
               expected_task: dict[str, Any] | None = None) -> None:
    """Apply the normal backoff, optionally for an exact probe's task snapshot only."""
    at = _now(now)
    with db.session() as conn:
        row = expected_task
        if row is None:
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
        where = "infohash=? AND status IN ('authorized_waiting','waiting')"
        if expected_task is not None:
            guard_sql, guard_args = _row_guard(expected_task, _EXACT_PROBE_TASK_FIELDS)
            where += f" AND claim_at=0 AND {guard_sql}"
            params.extend(guard_args)
        conn.execute(
            f"UPDATE deferred_downloads SET {sets} WHERE {where}",
            params,
        )


def _release_pre_submit_claim(infohash: str, *, error: str, now: int | float | None = None,
                              seeders: int = 0, leechers: int = 0, completed: int = 0,
                              checked: bool = True, seeders_known: bool = False) -> bool:
    """Release our own claim after a proven pre-submit failure without uncertainty.

    The row stays authorized_waiting (never review_required/uncertain) and gets
    the normal bounded backoff; a real post-send failure still uses
    _mark_uncertain and is never routed through this helper.
    """
    at = _now(now)
    with db.session() as conn:
        row = conn.execute(
            "SELECT attempts FROM deferred_downloads WHERE infohash=?", (infohash,)
        ).fetchone()
        attempts = int(row["attempts"] if row else 0) + 1
        cur = conn.execute(
            """UPDATE deferred_downloads
                  SET attempts=?, seeders=?, leechers=?, completed=?,
                      last_at=?, next_at=?, error=?, claim_at=0, claim_owner=NULL, priority=0,
                      last_check_at=?, seeders_known=?
                WHERE infohash=? AND status IN ('authorized_waiting','waiting')
                  AND claim_owner=? AND claim_at>0""",
            (
                attempts, int(seeders), int(leechers), int(completed),
                at, at + _delay(attempts), _safe_error(error) if error else None,
                at, 1 if (checked and seeders_known) else 0,
                infohash, _INSTANCE_ID,
            ),
        )
        return cur.rowcount > 0


def mark(infohash: str, status: str, *, error: str | None = None,
         now: int | float | None = None) -> None:
    at = _now(now)
    infohash = canonical_key(infohash)
    with db.session() as conn:
        conn.execute(
            """UPDATE deferred_downloads
                  SET status=?, lifecycle_state=?, last_at=?,
                      sent_at=CASE WHEN ?='sent' THEN ? ELSE sent_at END,
                      error=?, claim_at=0, claim_owner=NULL, priority=0
                WHERE infohash=?""",
            (status, status, at, status, at, _safe_error(error) if error else None, infohash),
        )


_WAIT_SWITCH_GUARD_FIELDS = (
    "task_revision", "status", "lifecycle_state", "policy_state", "scope",
    "claim_at", "claim_owner",
    "source_id", "code_key", "code", "title", "size_bytes", "payload_key",
    "selected_hash", "selected_source_id", "selected_rev",
    "auth_kind", "auth_hash", "auth_at", "auth_source_id", "evidence_rev",
    "auth_policy_version", "auth_savepath", "auth_category", "auth_sources_json",
)

_CLAIM_GUARD_FIELDS = (
    "status", "lifecycle_state", "policy_state", "scope",
    "claim_at", "claim_owner",
    "source_id", "code_key",
    "selected_hash", "selected_source_id", "selected_rev",
    "auth_kind", "auth_hash", "auth_source_id", "evidence_rev",
    "auth_sources_json",
)

# Each accepted exact-hash request increments task_revision in its own write,
# even if the same source and schedule are restored within one second. Tracker
# statistics do not change the revision or invalidate this round's snapshot.
_EXACT_PROBE_TASK_FIELDS = (
    *_WAIT_SWITCH_GUARD_FIELDS, "first_at", "last_at", "next_at", "attempts", "priority",
)


def _same_exact_probe_task(current: dict[str, Any], task: dict[str, Any]) -> bool:
    return current["claim_at"] == 0 and all(
        current.get(field) == task.get(field) for field in _EXACT_PROBE_TASK_FIELDS
    )


def _row_guard(row: dict[str, Any], fields: tuple[str, ...]) -> tuple[str, list[Any]]:
    """Null-safe optimistic guard against the exact row snapshot we read."""
    return (
        " AND ".join(f"{field} IS ?" for field in fields),
        [row.get(field) for field in fields],
    )


def _wait_conflict_response(row: dict[str, Any] | None, at: int) -> dict[str, Any]:
    """Return the current persisted conflict after a zero-row conditional update."""
    if not row:
        return {"ok": False, "http": 404, "code": "not_found",
                "error": "候补记录不存在"}
    status = str(row.get("status") or "")
    if status in ("sent", "confirmed_present"):
        return {"ok": False, "http": 409, "code": "already_sent",
                "error": "已送入 qB，不能重复登记，避免重复提交",
                "item": public_item(row, now=at)}
    if _is_unconfirmed_send(row):
        return {"ok": False, "http": 409, "code": "verification_required",
                "error": "发送结果未确认，需先只读核对 qBittorrent 后处理，不能重新登记",
                "item": public_item(row, now=at)}
    if status in ACTIVE_STATUSES:
        if _claim_is_live(row, at) and worker_alive():
            return {"ok": False, "http": 409, "code": "checking",
                    "error": "正在复检或发送，请等待本轮结果",
                    "item": public_item(row, now=at)}
        if str(row.get("scope") or EXACT_HASH_SCOPE) == WORK_CODE_SCOPE:
            return {"ok": False, "http": 409, "code": "policy_blocked",
                    "error": "按番号授权的候补不能按单 hash 直接换源，请先取消或重新预览后确认",
                    "item": public_item(row, now=at)}
        if str(row.get("policy_state") or "authorized") != "authorized":
            reason = str(row.get("policy_reason") or "候补当前不符合策略，请刷新后重试")
            return {"ok": False, "http": 409, "code": "policy_blocked",
                    "error": reason, "item": public_item(row, now=at)}
        return {"ok": False, "http": 409, "code": "checking",
                "error": "候补记录正在被其他任务更新，请稍后按当前记录重试",
                "item": public_item(row, now=at)}
    return {"ok": False, "http": 409, "code": "terminal",
            "error": "候补记录状态已变化，请刷新后重试",
            "item": public_item(row, now=at)}


def _block_active_wait(infohash: str, reason: str, current: dict[str, Any],
                       at: int) -> dict[str, Any] | None:
    """Conditionally mark the read active row blocked; return conflict on race."""
    guard_sql, guard_args = _row_guard(current, _WAIT_SWITCH_GUARD_FIELDS)
    with db.session() as conn:
        cur = conn.execute(
            f"""UPDATE deferred_downloads
                   SET policy_state='blocked', policy_reason=?
                 WHERE infohash=? AND {guard_sql}""",
            (reason, infohash, *guard_args),
        )
        changed = cur.rowcount > 0
    if changed:
        return None
    return _wait_conflict_response(_get_row(infohash) or current, at)


def _claim_expected(row: dict[str, Any]) -> dict[str, Any]:
    return {field: row.get(field) for field in _CLAIM_GUARD_FIELDS}


def _claim(infohash: str, at: int, *, expected: dict[str, Any] | None = None,
           updates: dict[str, Any] | None = None) -> bool:
    sets = ["claim_at=?", "claim_owner=?", "priority=0"]
    args: list[Any] = [at, _INSTANCE_ID]
    if updates:
        for field, value in updates.items():
            sets.append(f"{field}=?")
            args.append(value)
    where = [
        "infohash=?",
        "status IN ('authorized_waiting','waiting')",
        "claim_at=0",
    ]
    args.append(infohash)
    if expected:
        guard_sql, guard_args = _row_guard(expected, tuple(expected.keys()))
        where.append(guard_sql)
        args.extend(guard_args)
    with db.session() as conn:
        cur = conn.execute(
            f"""UPDATE deferred_downloads
                   SET {', '.join(sets)}
                 WHERE {' AND '.join(where)}""",
            args,
        )
        return cur.rowcount > 0


def _remember_sent(infohash: str) -> None:
    """Record a successful send once in the in-process stats list."""
    key = str(infohash or "").lower()
    if not key:
        return
    LAST_SENT[:] = ([key] + [h for h in LAST_SENT if h != key])[:10]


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
        if current and str(current.get("status") or "") in ("sent", "confirmed_present"):
            return {"ok": False, "http": 409, "code": "already_sent",
                    "error": "已送入 qB，不能重复登记，避免重复提交",
                    "item": public_item(current, now=at)}
        if current and _is_unconfirmed_send(current):
            return {"ok": False, "http": 409, "code": "verification_required",
                    "error": "发送结果未确认，需先只读核对 qBittorrent 后处理，不能重新登记",
                    "item": public_item(current, now=at)}
        if current and str(current.get("status") or "") in ACTIVE_STATUSES:
            # A row being rechecked/sent must never be rewritten while claimed.
            if _claim_is_live(current, at) and worker_alive():
                return {"ok": False, "http": 409, "code": "checking",
                        "error": "正在复检或发送，请等待本轮结果",
                        "item": public_item(current, now=at)}
            # A work_code authorization is a multi-field snapshot (rule/size/source
            # set); exact-hash wait re-registration must not widen or rewrite it.
            if str(current.get("scope") or EXACT_HASH_SCOPE) == WORK_CODE_SCOPE:
                return {"ok": False, "http": 409, "code": "policy_blocked",
                        "error": "按番号授权的候补不能按单 hash 直接换源，请先取消或重新预览后确认",
                        "item": public_item(current, now=at)}
        settings_now = settings_store.get_all()
        dest_savepath = str(settings_now.get("qbit.savepath") or "")
        dest_category = str(settings_now.get("qbit.category") or "")
        resolved = selector.resolve_candidate(infohash, source_id, evidence_rev, {}, now=at)
        if not resolved.get("ok"):
            reason = str(resolved.get("error") or "来源证据不可用")
            if current and str(current.get("status") or "") in ACTIVE_STATUSES:
                conflict = _block_active_wait(infohash, reason, current, at)
                if conflict:
                    return conflict
            return {"ok": False, "http": int(resolved.get("http") or 409),
                    "code": str(resolved.get("error_code") or "policy_blocked"), "error": reason}
        fresh_row = resolved["row"]
        evaluated = resolved["evaluated"]
        auth_source = int(resolved["source_id"])
        rev = str(resolved["evidence_rev"])
        if not evaluated.get("eligible"):
            reason = "不符合当前策略：" + selector.reason_text(evaluated)
            if current and str(current.get("status") or "") in ACTIVE_STATUSES:
                conflict = _block_active_wait(infohash, reason, current, at)
                if conflict:
                    return conflict
            return {"ok": False, "http": 409, "code": "policy_blocked", "error": reason}
        if current and str(current.get("status") or "") in ACTIVE_STATUSES:
            # One atomic write keeps the same row/lifecycle while replacing the
            # selected-source identity together with its authorization evidence.
            new_code_key = _safe_text(fresh_row.get("code_key"), 80) or None
            new_code = _safe_text(fresh_row.get("code"), 80) or None
            new_title = _safe_text(fresh_row.get("title"), 240)
            new_size = int(fresh_row.get("size_bytes") or 0)
            new_payload = fresh_row.get("payload_key")
            if int(fresh_row.get("source_id") or 0) != auth_source or not new_code_key:
                return {"ok": False, "http": 409, "code": "source_mismatch",
                        "error": "所选来源候选身份不完整，未更新候补"}
            guard_sql, guard_args = _row_guard(current, _WAIT_SWITCH_GUARD_FIELDS)
            conflict_result: dict[str, Any] | None = None
            changed = False
            with db.session() as conn:
                # The final work-vs-exact conflict read and CAS update must be
                # serialized across SQLite connections, not just event loops.
                conn.execute("BEGIN IMMEDIATE")
                work_conflict = _find_work_wait_conflict_conn(
                    conn, fresh_row.get("code_key"), fresh_row.get("code"), infohash
                )
                if work_conflict:
                    code_err, error = _conflict_error_for(work_conflict, exact_subject=True)
                    conflict_result = {"ok": False, "http": 409, "code": code_err,
                                       "error": error, "item": public_item(work_conflict, now=at)}
                else:
                    cur = conn.execute(
                        f"""UPDATE deferred_downloads
                              SET task_revision=task_revision+1, policy_state='authorized', policy_reason=NULL,
                                  source_id=?, code_key=?, code=?, title=?, size_bytes=?,
                                  payload_key=?,
                                  next_at=?, priority=1, claim_at=0, claim_owner=NULL,
                                  auth_kind='explicit_wait', auth_at=?, auth_hash=?,
                                  auth_policy_version=?, auth_savepath=?, auth_category=?,
                                  auth_source_id=?, evidence_rev=?,
                                  status='authorized_waiting', lifecycle_state='authorized_waiting',
                                  scope='exact_hash', auth_sources_json=?,
                                  auth_code_key=NULL,
                                  selected_hash=?, selected_source_id=?, selected_rev=?
                            WHERE infohash=? AND {guard_sql}""",
                        (auth_source, new_code_key, new_code, new_title, new_size, new_payload,
                         at, at, infohash, AUTH_POLICY_VERSION, dest_savepath, dest_category,
                         auth_source, rev,
                         json.dumps([int(auth_source)]) if auth_source is not None else "[]",
                         infohash, auth_source, rev, infohash, *guard_args),
                    )
                    changed = cur.rowcount > 0
            if conflict_result is not None:
                return conflict_result
            if not changed:
                return _wait_conflict_response(_get_row(infohash) or current, at)
            _wake()
            fresh = _get_row(infohash) or current
            return {"ok": True, "http": 202, "started": True, "action": "wait",
                    "item": public_item(fresh, now=at)}
        # New or terminal (cancelled/expired): explicit registration is a fresh start.
        conflict_result: dict[str, Any] | None = None
        inserted = False
        with db.atomic() as conn:
            conn.execute("BEGIN IMMEDIATE")
            latest = _get_row_conn(conn, infohash)
            if latest and (
                str(latest.get("status") or "") in (*ACTIVE_STATUSES, "sent", "confirmed_present")
                or _is_unconfirmed_send(latest)
            ):
                conflict_result = _wait_conflict_response(latest, at)
            else:
                work_conflict = _find_work_wait_conflict_conn(
                    conn, fresh_row.get("code_key"), fresh_row.get("code"), infohash
                )
                if work_conflict:
                    code_err, error = _conflict_error_for(work_conflict, exact_subject=True)
                    conflict_result = {"ok": False, "http": 409, "code": code_err,
                                       "error": error, "item": public_item(work_conflict, now=at)}
                else:
                    inserted = enqueue(
                        fresh_row or row, error="用户明确选择等待此版本", now=at, checked=False,
                        seeders_known=False, auth_kind="explicit_wait",
                        auth_savepath=dest_savepath, auth_category=dest_category,
                        auth_source_id=auth_source, evidence_rev=rev,
                    )
                    if not inserted:
                        latest = _get_row_conn(conn, infohash)
                        conflict_result = (_wait_conflict_response(latest, at) if latest else {
                            "ok": False, "http": 409, "code": "state_changed",
                            "error": "候补记录状态已变化，请刷新后重试",
                        })
        if conflict_result is not None:
            return conflict_result
        _wake()
        fresh = _get_row(infohash) or row
        return {"ok": True, "http": 202, "started": True, "action": "wait",
                "item": public_item(fresh, now=at)}


async def cancel(infohash: str) -> dict[str, Any]:
    """取消等待中的候补；已经送入 qB 的记录绝不被静默改回 cancelled。"""
    infohash = canonical_key(infohash)
    at = _now()
    async with mutation_lock():
        row = _get_row(infohash)
        if not row:
            return {"ok": False, "http": 404, "code": "not_found",
                    "error": "候补记录不存在"}
        status = str(row.get("status") or "")
        if status in ("sent", "confirmed_present"):
            return {"ok": False, "http": 409, "code": "already_sent",
                    "error": "已送入 qB 或已确认存在于 qB，不能取消；qB 中的任务请在下载页处理",
                    "item": public_item(row, now=at)}
        if _is_unconfirmed_send(row):
            return {"ok": False, "http": 409, "code": "verification_required",
                    "error": "发送结果未确认，需先只读核对 qBittorrent 后处理，不能取消或重新登记",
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
    """安排立即复检（不重置节奏）或对已终止记录明确重新登记。

    所有状态变更都必须以 CAS 命中为准；不确定发送（uncertain）不会被重新激活。
    """
    infohash = canonical_key(infohash)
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
        is_work = str(row.get("scope") or EXACT_HASH_SCOPE) == WORK_CODE_SCOPE
        if status in ("sent", "confirmed_present"):
            return {"ok": False, "http": 409, "code": "already_sent",
                    "error": "已送入 qB，不能重新登记，避免重复提交",
                    "item": public_item(row, now=at)}
        if _is_unconfirmed_send(row):
            return {"ok": False, "http": 409, "code": "verification_required",
                    "error": "发送结果未确认，需先只读核对 qBittorrent 后处理，不能重新登记",
                    "item": public_item(row, now=at)}
        if not is_work:
            with db.session() as conn:
                work_conflict = _find_work_wait_conflict_conn(
                    conn, row.get("code_key"), row.get("code"), infohash
                )
            if work_conflict:
                code_err, error = _conflict_error_for(work_conflict, exact_subject=True)
                return {"ok": False, "http": 409, "code": code_err, "error": error,
                        "item": public_item(work_conflict, now=at)}
        guard_sql, guard_args = _row_guard(row, _WAIT_SWITCH_GUARD_FIELDS)

        if status in ACTIVE_STATUSES:
            policy_state = str(row.get("policy_state") or "authorized")
            if _claim_is_live(row, at) and worker_alive():
                return {"ok": False, "http": 409, "code": "checking",
                        "error": "正在复检或发送，请等待本轮结果",
                        "item": public_item(row, now=at)}
            if is_work:
                if action == "requeue":
                    return {"ok": False, "http": 409, "code": "policy_blocked",
                            "error": "按番号等待授权请重新预览并确认，不支持按单 hash 重新登记",
                            "item": public_item(row, now=at)}
                if policy_state != "authorized" or not _work_auth_valid(row):
                    return {"ok": False, "http": 409, "code": "policy_blocked",
                            "error": "按番号授权当前不可用或信息不完整，请重新预览确认",
                            "item": public_item(row, now=at)}
            if action == "requeue" and policy_state == "authorized":
                return {"ok": False, "http": 409, "code": "not_terminal",
                        "error": "记录仍在等待复检，不需要重新登记；可直接安排复检",
                        "item": public_item(row, now=at)}
            if action == "requeue" and policy_state != "authorized":
                ok, reason, resolved = _policy_authorize(row, source_id=source_id,
                                                          evidence_rev=evidence_rev, now=at)
                if not ok:
                    with db.session() as conn:
                        conn.execute(
                            f"""UPDATE deferred_downloads
                                   SET policy_state='blocked', policy_reason=?
                                 WHERE infohash=? AND {guard_sql}""",
                            (reason, infohash, *guard_args),
                        )
                    return {"ok": False, "http": 409, "code": "policy_blocked",
                            "error": reason, "item": public_item(_get_row(infohash) or row, now=at)}
                auth_source = int(resolved["source_id"]) if resolved else None
                rev = str(resolved["evidence_rev"]) if resolved else None
                fresh = (resolved or {}).get("row") or {}
                conflict_result: dict[str, Any] | None = None
                changed = False
                with db.session() as conn:
                    # Final conflict read + CAS update share one short write txn.
                    conn.execute("BEGIN IMMEDIATE")
                    work_conflict = _find_work_wait_conflict_conn(
                        conn, fresh.get("code_key"), fresh.get("code"), infohash
                    )
                    if work_conflict:
                        code_err, error = _conflict_error_for(work_conflict, exact_subject=True)
                        conflict_result = {"ok": False, "http": 409, "code": code_err,
                                           "error": error, "item": public_item(work_conflict, now=at)}
                    else:
                        cur = conn.execute(
                            f"""UPDATE deferred_downloads
                                  SET task_revision=task_revision+1, policy_state='authorized',
                                      policy_reason=NULL, next_at=?, priority=1,
                                      claim_at=0, claim_owner=NULL,
                                      auth_kind='explicit_requeue', auth_at=?, auth_hash=?,
                                      auth_policy_version=?, auth_savepath=?, auth_category=?,
                                      auth_source_id=?, evidence_rev=?, auth_sources_json=?,
                                      status='authorized_waiting', lifecycle_state='authorized_waiting',
                                      scope='exact_hash', code_key=?, code=?, title=?, size_bytes=?,
                                      source_id=?, payload_key=?, selected_hash=?, selected_source_id=?,
                                      selected_rev=?, auth_code_key=NULL, auth_rule_version=NULL,
                                      auth_size_min=NULL, auth_size_max=NULL, auth_min_seeders=NULL,
                                      auth_expires_at=NULL, auth_operator=NULL,
                                      terminal_reason=NULL, archive_reason=NULL, archived_at=NULL
                                WHERE infohash=? AND status IN ('authorized_waiting','waiting')
                                  AND {guard_sql}""",
                            (
                                at, at, infohash, AUTH_POLICY_VERSION, dest_savepath, dest_category,
                                auth_source, rev,
                                json.dumps([int(auth_source)]) if auth_source is not None else "[]",
                                _safe_text(fresh.get("code_key"), 80) or row.get("code_key"),
                                _safe_text(fresh.get("code"), 80) or row.get("code"),
                                _safe_text(fresh.get("title"), 240) or row.get("title"),
                                int(fresh.get("size_bytes") or row.get("size_bytes") or 0),
                                auth_source if auth_source is not None else row.get("source_id"),
                                fresh.get("payload_key") or row.get("payload_key"),
                                infohash, auth_source, rev, infohash, *guard_args,
                            ),
                        )
                        changed = cur.rowcount > 0
                if conflict_result is not None:
                    return conflict_result
                if not changed:
                    current = _get_row(infohash) or row
                    if str(current.get("status") or "") in ("sent", "confirmed_present"):
                        return {"ok": False, "http": 409, "code": "already_sent",
                                "error": "已送入 qB，不能重新登记，避免重复提交",
                                "item": public_item(current, now=at)}
                    if _is_unconfirmed_send(current):
                        return {"ok": False, "http": 409, "code": "verification_required",
                                "error": "发送结果未确认，需先只读核对 qBittorrent 后处理，不能重新登记",
                                "item": public_item(current, now=at)}
                    return {"ok": False, "http": 409, "code": "state_changed",
                            "error": "候补记录状态已变化，请刷新后重试",
                            "item": public_item(current, now=at)}
                _wake()
                return {"ok": True, "http": 202, "started": True, "action": "requeue",
                        "item": public_item(_get_row(infohash) or row, now=at)}
            if policy_state != "authorized":
                return {"ok": False, "http": 409, "code": "requeue_required",
                        "error": "旧候补尚未明确授权，请选择重新登记并确认当前策略",
                        "item": public_item(row, now=at)}
            if not _auth_valid(row):
                return {"ok": False, "http": 409, "code": "requeue_required",
                        "error": "授权缺少来源或证据版本，请重新登记并确认当前策略",
                        "item": public_item(row, now=at)}
            # Scheduling an immediate recheck is safe without re-resolving here:
            # the due/tick/claim/send steps revalidate the exact evidence revision.
            with db.session() as conn:
                cur = conn.execute(
                    f"""UPDATE deferred_downloads
                          SET task_revision=task_revision+1, next_at=?, priority=1,
                              claim_at=0, claim_owner=NULL
                        WHERE infohash=? AND status IN ('authorized_waiting','waiting')
                          AND {guard_sql}""",
                    (at, infohash, *guard_args),
                )
                changed = cur.rowcount > 0
            if not changed:
                return {"ok": False, "http": 409, "code": "state_changed",
                        "error": "候补记录状态已变化，请刷新后重试",
                        "item": public_item(_get_row(infohash) or row, now=at)}
            _wake()
            return {"ok": True, "http": 202, "started": True, "action": "retry",
                    "item": public_item(_get_row(infohash) or row, now=at)}

        if action != "requeue":
            return {"ok": False, "http": 409, "code": "requeue_required",
                    "error": "该记录已终止，需要明确重新登记后才能继续复检",
                    "item": public_item(row, now=at)}
        if is_work:
            return {"ok": False, "http": 409, "code": "policy_blocked",
                    "error": "按番号等待记录请重新预览并确认，不支持按单 hash 重新登记",
                    "item": public_item(row, now=at)}
        if _claim_is_live(row, at) and worker_alive():
            return {"ok": False, "http": 409, "code": "checking",
                    "error": "正在复检或发送，请等待本轮结果",
                    "item": public_item(row, now=at)}
        ok, reason, resolved = _policy_authorize(row, source_id=source_id,
                                                  evidence_rev=evidence_rev, now=at)
        if not ok:
            with db.session() as conn:
                conn.execute(
                    f"""UPDATE deferred_downloads SET policy_state='blocked', policy_reason=?
                        WHERE infohash=? AND {guard_sql}""",
                    (reason, infohash, *guard_args),
                )
            return {"ok": False, "http": 409, "code": "policy_blocked",
                    "error": reason, "item": public_item(_get_row(infohash) or row, now=at)}
        auth_source = int(resolved["source_id"]) if resolved else None
        rev = str(resolved["evidence_rev"]) if resolved else None
        fresh = (resolved or {}).get("row") or {}
        conflict_result: dict[str, Any] | None = None
        changed = False
        with db.session() as conn:
            # Final conflict read + CAS update share one short write txn.
            conn.execute("BEGIN IMMEDIATE")
            work_conflict = _find_work_wait_conflict_conn(
                conn, fresh.get("code_key"), fresh.get("code"), infohash
            )
            if work_conflict:
                code_err, error = _conflict_error_for(work_conflict, exact_subject=True)
                conflict_result = {"ok": False, "http": 409, "code": code_err,
                                   "error": error, "item": public_item(work_conflict, now=at)}
            else:
                cur = conn.execute(
                    f"""UPDATE deferred_downloads
                          SET task_revision=task_revision+1,
                              status='authorized_waiting', lifecycle_state='authorized_waiting',
                              scope='exact_hash', attempts=0, first_at=?, last_at=?,
                              next_at=?, sent_at=NULL, error=NULL, last_check_at=NULL,
                              seeders_known=0, claim_at=0, claim_owner=NULL, priority=1,
                              policy_state='authorized', policy_reason=NULL,
                              auth_kind='explicit_requeue', auth_at=?, auth_hash=?,
                              auth_policy_version=?, auth_savepath=?, auth_category=?,
                              auth_source_id=?, evidence_rev=?, auth_sources_json=?,
                              code_key=?, code=?, title=?, size_bytes=?, source_id=?,
                              payload_key=?, selected_hash=?, selected_source_id=?, selected_rev=?,
                              auth_code_key=NULL, auth_rule_version=NULL, auth_size_min=NULL,
                              auth_size_max=NULL, auth_min_seeders=NULL, auth_expires_at=NULL,
                              auth_operator=NULL, terminal_reason=NULL, archive_reason=NULL,
                              archived_at=NULL
                        WHERE infohash=?
                          AND status IN ('review_required','archived','cancelled','expired')
                          AND {guard_sql}""",
                    (
                        at, at, at, at, infohash, AUTH_POLICY_VERSION, dest_savepath, dest_category,
                        auth_source, rev,
                        json.dumps([int(auth_source)]) if auth_source is not None else "[]",
                        _safe_text(fresh.get("code_key"), 80) or row.get("code_key"),
                        _safe_text(fresh.get("code"), 80) or row.get("code"),
                        _safe_text(fresh.get("title"), 240) or row.get("title"),
                        int(fresh.get("size_bytes") or row.get("size_bytes") or 0),
                        auth_source if auth_source is not None else row.get("source_id"),
                        fresh.get("payload_key") or row.get("payload_key"),
                        infohash, auth_source, rev, infohash, *guard_args,
                    ),
                )
                changed = cur.rowcount > 0
        if conflict_result is not None:
            return conflict_result
        if not changed:
            current = _get_row(infohash) or row
            if str(current.get("status") or "") in ("sent", "confirmed_present"):
                return {"ok": False, "http": 409, "code": "already_sent",
                        "error": "已送入 qB，不能重新登记，避免重复提交",
                        "item": public_item(current, now=at)}
            if _is_unconfirmed_send(current):
                return {"ok": False, "http": 409, "code": "verification_required",
                        "error": "发送结果未确认，需先只读核对 qBittorrent 后处理，不能重新登记",
                        "item": public_item(current, now=at)}
            return {"ok": False, "http": 409, "code": "state_changed",
                    "error": "候补记录状态已变化，请刷新后重试",
                    "item": public_item(current, now=at)}
        _wake()
        return {"ok": True, "http": 202, "started": True, "action": "requeue",
                "item": public_item(_get_row(infohash) or row, now=at)}


def _escape_like(value: str) -> str:
    return value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def list_page(status: str = "waiting", limit: int = 100, offset: int = 0,
              q: str = "", sort: str = "next_at") -> dict[str, Any]:
    """分页/搜索/筛选候补记录；排序字段走白名单，永远带 infohash 唯一兜底。"""
    status = str(status or "")
    status = STATUS_ALIASES.get(status, status)
    if status not in VALID_STATUSES and status not in STATUS_GROUPS:
        raise ValueError("status 只能是 authorized_waiting/review_required/archived/sent/confirmed_present/cancelled/expired/archived_terminal/sent_all 或空串")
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

    if status in STATUS_GROUPS:
        group = STATUS_GROUPS[status]
        marks = ",".join("?" for _ in group)
        clauses = [f"status IN ({marks})"]
        params: list[Any] = list(group)
    else:
        clauses = ["(?='' OR status=?)"]
        params = [status, status]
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


def _auth_sources(row: dict[str, Any]) -> list[int]:
    try:
        raw = json.loads(row.get("auth_sources_json") or "[]")
    except (TypeError, ValueError):
        raw = []
    out: list[int] = []
    if isinstance(raw, list):
        for item in raw:
            try:
                out.append(int(item))
            except (TypeError, ValueError):
                continue
    return out


def _auth_code_key(row: dict[str, Any]) -> str:
    """Exact code key for an already authorized work-code wait.

    New records store the exact key chosen at confirmation. Legacy records
    stored a normalized key; for those, bind only to the selected hash's own
    stored key when it normalizes to the same value. Never expand through
    browse aliases: if that proof is unavailable, fail closed.
    """
    auth = str(row.get("auth_code_key") or row.get("code_key") or "")
    if not auth:
        return ""
    selected = str(row.get("selected_hash") or "")
    if not selected:
        return auth
    normalized = selector.normalize_query(auth) or auth
    sid = (row.get("selected_source_id") or row.get("auth_source_id")
           or row.get("source_id"))
    if sid:
        try:
            base = repo.get(selected)
            if base:
                src = repo.apply_source_evidence([dict(base)], int(sid))[0]
                if src.get("evidence_source") == "source":
                    display = str(src.get("code_key") or "")
                    if display and ((display == auth)
                                    or (selector.normalize_query(display) or display) == normalized):
                        return display
        except Exception:  # noqa: BLE001 - fall through to legacy global recovery
            pass
    with db.session() as conn:
        exact = conn.execute(
            "SELECT 1 FROM torrents WHERE infohash=? AND code_key=? LIMIT 1",
            (selected, auth),
        ).fetchone()
        if exact:
            return auth
        if auth != normalized:
            return auth
        current = conn.execute(
            "SELECT code_key FROM torrents WHERE infohash=? LIMIT 1", (selected,)
        ).fetchone()
    key = str(current["code_key"] or "") if current else ""
    if key and (selector.normalize_query(key) or key) == normalized:
        return key
    return auth


def _work_auth_valid(row: dict[str, Any]) -> bool:
    """work_code 授权只绑定番号范围与快照规则；选中的 hash 每次发送前重算。"""
    if str(row.get("scope") or "") != WORK_CODE_SCOPE:
        return False
    code_key = str(row.get("auth_code_key") or row.get("code_key") or "")
    return bool(
        code_key
        and str(row.get("auth_kind") or "") == "explicit_work_code"
        and str(row.get("auth_policy_version") or "") == WORK_RULE_VERSION
        and _auth_sources(row)
        and str(row.get("auth_savepath") or "") is not None
        and str(row.get("auth_category") or "") is not None
    )


def _is_unconfirmed_send(row: dict[str, Any]) -> bool:
    """True when this row records a send that may have reached qB unverified."""
    if str(row.get("policy_state") or "") == "uncertain":
        return True
    if str(row.get("terminal_reason") or "") == "send_unconfirmed":
        return True
    for key in ("policy_reason", "error"):
        if str(row.get(key) or "").startswith("发送结果未确认"):
            return True
    return False


def _auth_valid(row: dict[str, Any]) -> bool:
    if str(row.get("scope") or "") == WORK_CODE_SCOPE:
        return _work_auth_valid(row)
    return _auth_fields_valid(row)


def _row_status(row: dict[str, Any]) -> str:
    raw = str(row.get("status") or "review_required")
    if raw == "waiting" and str(row.get("policy_state") or "") != "authorized":
        return "review_required"
    return STATUS_ALIASES.get(raw, raw)


def public_item(row: dict[str, Any], *, now: int | float | None = None,
                enabled: bool | None = None, alive: bool | None = None) -> dict[str, Any]:
    at = _now(now)
    enabled = _enabled() if enabled is None else enabled
    alive = worker_alive() if alive is None else alive
    status = _row_status(row)
    policy_state = str(row.get("policy_state") or "authorized")
    policy_reason = row.get("policy_reason")
    scope = str(row.get("scope") or EXACT_HASH_SCOPE)
    auth_valid = _auth_valid(row)
    if policy_state == "authorized" and not auth_valid:
        policy_state = "legacy_review"
        policy_reason = "授权缺少来源、证据版本或番号范围，请重新确认"
    if status in ACTIVE_STATUSES and (policy_state != "authorized" or not auth_valid):
        status = "review_required"
    error = _safe_error(row.get("error")) if row.get("error") else None
    active = status in ACTIVE_STATUSES
    checking = bool(active and alive and _claim_is_live(row, at))
    if not enabled:
        retry_allowed, retry_action, retry_reason = False, None, "死种候补已禁用，请先在设置中开启"
    elif not alive:
        retry_allowed, retry_action, retry_reason = False, None, "后台 worker 未运行，自动复检已暂停"
    elif checking:
        retry_allowed, retry_action, retry_reason = False, None, "正在复检或发送，请等待本轮结果"
    elif _is_unconfirmed_send(row):
        retry_allowed, retry_action, retry_reason = False, None, "发送结果未确认，需先只读核对 qBittorrent 后处理，不能重新登记"
    elif status in ACTIVE_STATUSES and policy_state != "authorized":
        retry_allowed, retry_action, retry_reason = True, "requeue", "授权已失效，请重新选择来源与版本后确认"
    elif status in ACTIVE_STATUSES:
        retry_allowed, retry_action, retry_reason = True, "retry", None
    elif status in ("review_required", "archived"):
        retry_allowed, retry_action, retry_reason = True, "requeue", (
            "旧候补需按当前规则预览候选后确认" if status == "review_required" else "已归档，可恢复后重新确认")
    elif status in ("cancelled", "expired"):
        retry_allowed, retry_action, retry_reason = True, "requeue", None
    elif status == "archived":
        retry_allowed, retry_action, retry_reason = True, "requeue", None
    else:
        retry_allowed, retry_action, retry_reason = False, None, "已送入 qB 或已确认存在，不能重复登记"
    terminal_at = None
    if status in ("sent", "confirmed_present"):
        terminal_at = row.get("sent_at") or row.get("last_reconcile_at")
    elif status in ("cancelled", "expired", "archived"):
        terminal_at = row.get("archived_at") or row.get("last_at")
    age_sec = max(0, at - int(row.get("first_at") or at))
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
        "lifecycle_state": status,
        "scope": scope,
        "auth_state": "authorized" if (policy_state == "authorized" and auth_valid) else "review",
        "auth_code_key": row.get("auth_code_key") or row.get("code_key"),
        "auth_rule_version": row.get("auth_rule_version"),
        "auth_sources": _auth_sources(row),
        "auth_size_min": row.get("auth_size_min"),
        "auth_size_max": row.get("auth_size_max"),
        "auth_min_seeders": row.get("auth_min_seeders"),
        "auth_expires_at": row.get("auth_expires_at"),
        "auth_operator": row.get("auth_operator"),
        "selected_hash": row.get("selected_hash") or (row.get("infohash") if scope == EXACT_HASH_SCOPE else None),
        "selected_source_id": row.get("selected_source_id") or row.get("auth_source_id"),
        "archived_at": row.get("archived_at"),
        "archive_reason": row.get("archive_reason"),
        "terminal_reason": row.get("terminal_reason"),
        "last_reconcile_at": row.get("last_reconcile_at"),
        "last_reconcile_reason": row.get("last_reconcile_reason"),
        "age_sec": age_sec,
        "age_bucket": _age_bucket(age_sec),
        "attempts": int(row.get("attempts") or 0),
        "first_at": int(row.get("first_at") or 0),
        "last_at": int(row.get("last_at") or 0),
        "last_check_at": row.get("last_check_at"),
        "next_at": int(row.get("next_at") or 0),
        "next_in": max(0, int(row.get("next_at") or 0) - at) if active else 0,
        "sent_at": row.get("sent_at"),
        "terminal_at": terminal_at,
        "error": error,
        "last_advice": redact.advice_for_error(row.get("error")) if error else None,
        "checking": checking,
        "policy_state": policy_state,
        "policy_reason": policy_reason,
        "auth_kind": row.get("auth_kind"),
        "auth_at": row.get("auth_at"),
        "auth_policy_version": row.get("auth_policy_version"),
        "auth_source_id": row.get("auth_source_id"),
        "evidence_rev": row.get("evidence_rev"),
        "auto_execute": bool(active and policy_state == "authorized" and auth_valid and enabled and alive),
        "retry_allowed": retry_allowed,
        "retry_action": retry_action,
        "retry_reason": retry_reason,
    }
    return data


def _age_bucket(seconds: int) -> str:
    for name, lo, hi in WORK_AGE_BUCKETS:
        if seconds >= lo and (hi is None or seconds < hi):
            return name
    return "gt_30"


def public_items(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    enabled = _enabled()
    alive = worker_alive()
    at = _now()
    pairs: list[tuple[int, str]] = []
    for row in rows:
        if str(row.get("scope") or "") == WORK_CODE_SCOPE:
            sid = row.get("selected_source_id") or row.get("auth_source_id")
            h = str(row.get("selected_hash") or "")
        else:
            sid = row.get("auth_source_id") or row.get("source_id")
            h = str(row.get("infohash") or "")
        if sid and h and not h.startswith("wc:"):
            pairs.append((int(sid), h.lower()))
    overrides = repo.source_title_overrides(pairs) if pairs else {}
    out: list[dict[str, Any]] = []
    for row in rows:
        item = public_item(row, now=at, enabled=enabled, alive=alive)
        if str(row.get("scope") or "") == WORK_CODE_SCOPE:
            sid = row.get("selected_source_id") or row.get("auth_source_id")
            h = str(row.get("selected_hash") or "")
        else:
            sid = row.get("auth_source_id") or row.get("source_id")
            h = str(row.get("infohash") or "")
        ov = overrides.get((int(sid), h.lower())) if sid and h else None
        if ov:
            item.update({
                "title_zh": ov.get("title_zh"),
                "title_original": ov.get("title_original") or item.get("title"),
                "translation_status": ov.get("translation_status") or ov.get("title_zh_status"),
                "translation_source_id": ov.get("translation_source_id"),
                "translation_revision_valid": ov.get("translation_revision_valid"),
            })
        else:
            item.setdefault("title_original", item.get("title"))
        out.append(item)
    return out


def stats() -> dict[str, Any]:
    at = _now()
    with db.session() as conn:
        counts = {str(r["status"]): int(r["c"]) for r in conn.execute(
            "SELECT status, COUNT(*) AS c FROM deferred_downloads GROUP BY status"
        )}
        rows = [dict(r) for r in conn.execute(
            "SELECT infohash, status, policy_state, scope, auth_kind, auth_hash, auth_source_id,"
            " auth_policy_version, evidence_rev, auth_sources_json, selected_hash, first_at, next_at,"
            " terminal_reason, archive_reason, archived_at FROM deferred_downloads"
        )]
    # 旧状态别名归并，total 永远守恒。
    merged: dict[str, int] = {}
    for name, n in counts.items():
        key = STATUS_ALIASES.get(name, name)
        merged[key] = merged.get(key, 0) + int(n)
    active = [r for r in rows if STATUS_ALIASES.get(str(r.get("status") or ""), str(r.get("status") or "")) in ACTIVE_STATUSES]
    authorized_waiting = 0
    due_count = 0
    for r in active:
        if str(r.get("policy_state") or "") == "authorized" and _auth_valid(r):
            authorized_waiting += 1
            if int(r.get("next_at") or 0) <= at:
                due_count += 1
    invalid_active = {str(r.get("infohash")) for r in active
                      if not (str(r.get("policy_state") or "") == "authorized" and _auth_valid(r))}
    review_count = merged.get("review_required", 0) + len(invalid_active)
    archived = merged.get("archived", 0)
    terminal = {k: merged.get(k, 0) for k in ("sent", "confirmed_present", "cancelled", "expired", "archived")}
    reason_counts: dict[str, int] = {}
    for r in rows:
        status = STATUS_ALIASES.get(str(r.get("status") or ""), str(r.get("status") or ""))
        if str(r.get("infohash")) in invalid_active:
            reason_counts["invalid_authorization"] = reason_counts.get("invalid_authorization", 0) + 1
        elif status in ("review_required", "archived", "cancelled", "expired"):
            reason = str(r.get("terminal_reason") or r.get("archive_reason") or status)
            reason_counts[reason] = reason_counts.get(reason, 0) + 1
    age: dict[str, int] = {name: 0 for name, _, _ in WORK_AGE_BUCKETS}
    review_age: dict[str, int] = {name: 0 for name, _, _ in WORK_AGE_BUCKETS}
    for r in rows:
        status = STATUS_ALIASES.get(str(r.get("status") or ""), str(r.get("status") or ""))
        invalid = str(r.get("infohash")) in invalid_active
        if status not in ("review_required", "archived") and not invalid:
            continue
        bucket = _age_bucket(max(0, at - int(r.get("first_at") or at)))
        age[bucket] = age.get(bucket, 0) + 1
        if status == "review_required" or invalid:
            review_age[bucket] = review_age.get(bucket, 0) + 1
    try:
        archive_days = int(settings_store.get("qbit.review_archive_days", 30) or 30)
    except (TypeError, ValueError):
        archive_days = 30
    return {
        "enabled": _enabled(),
        "worker_alive": worker_alive(),
        "total": len(rows),
        "waiting": authorized_waiting,
        "authorized_waiting": authorized_waiting,
        "review": review_count,
        "review_required": review_count,
        "archived": archived,
        "sent": merged.get("sent", 0),
        "confirmed_present": merged.get("confirmed_present", 0),
        "cancelled": merged.get("cancelled", 0),
        "expired": merged.get("expired", 0),
        "terminal": terminal,
        "due": due_count,
        "by_reason": reason_counts,
        "age_buckets": age,
        "review_age_buckets": review_age,
        "scope_counts": {
            "exact_hash": sum(1 for r in rows if str(r.get("scope") or EXACT_HASH_SCOPE) == EXACT_HASH_SCOPE),
            "work_code": sum(1 for r in rows if str(r.get("scope") or "") == WORK_CODE_SCOPE),
        },
        "min_seeders": _min_seeders(),
        "interval": _interval() // 60,
        "days": _days(),
        "review_archive_days": max(7, min(archive_days, 365)),
        "last_run": LAST_RUN,
        "last_tick_at": LAST_TICK_AT,
        "last_sent": LAST_SENT,
        "error": _safe_error(LAST_ERROR) if LAST_ERROR else None,
    }


def status() -> dict[str, Any]:
    """health 快照用的别名；内容与 stats() 相同。"""
    return stats()


# ---- v2026-12-21c: work_code 授权、批量归档/恢复、只读对账 ----

WORK_PROBE_TTL = 120
WORK_PROBE_BUDGET = 48
WORK_PREVIEW_PROBE_BUDGET = 24
_PROBE_CACHE: dict[str, tuple[float, dict[str, int]]] = {}
_PROBE_LOCKS: WeakKeyDictionary[asyncio.AbstractEventLoop, asyncio.Lock] = WeakKeyDictionary()
_PREVIEWS: dict[str, dict[str, Any]] = {}


def _probe_lock() -> asyncio.Lock:
    loop = asyncio.get_running_loop()
    lock = _PROBE_LOCKS.get(loop)
    if lock is None:
        lock = asyncio.Lock()
        _PROBE_LOCKS[loop] = lock
    return lock


async def _probe_cached(hashes: list[str], budget: int = WORK_PROBE_BUDGET) -> dict[str, dict[str, int]]:
    """跨任务 singleflight + 短缓存；未知（未返回）与 0 做种保持区分。"""
    now = time.time()
    out: dict[str, dict[str, int]] = {}
    missing: list[str] = []
    for h in dict.fromkeys(hashes):
        hit = _PROBE_CACHE.get(h)
        if hit and now - hit[0] <= WORK_PROBE_TTL:
            out[h] = hit[1]
        else:
            missing.append(h)
    if not missing or budget <= 0:
        return out
    async with _probe_lock():
        now = time.time()
        still: list[str] = []
        for h in missing:
            hit = _PROBE_CACHE.get(h)
            if hit and now - hit[0] <= WORK_PROBE_TTL:
                out[h] = hit[1]
            else:
                still.append(h)
        if still:
            fresh = await selector.live_stats([{"infohash": h} for h in still[:budget]])
            stamp = time.time()
            for h in still[:budget]:
                if h in fresh:
                    _PROBE_CACHE[h] = (stamp, fresh[h])
                    out[h] = fresh[h]
            if len(_PROBE_CACHE) > 2000:
                cutoff = stamp - WORK_PROBE_TTL
                for key in [k for k, v in _PROBE_CACHE.items() if v[0] < cutoff][:500]:
                    _PROBE_CACHE.pop(key, None)
    return out


def _work_enabled_sources() -> list[int]:
    from . import sources as sources_mod
    return sorted(int(s["id"]) for s in sources_mod.list_sources(only_enabled=True))


def _work_candidate_pool(code_key: str, source_ids: list[int], *, exact: bool = False) -> list[dict[str, Any]]:
    """本地 DB 聚合：仅已启用且已授权的来源，按 hash 去重，选该 hash 的最佳来源证据。

    Every source is queried with its own source-local identity/exact key, so a
    shared hash with different per-source codes cannot borrow another source's
    code. ``exact`` is used for an already authorized wait/send: it never
    expands the key through browse aliases.
    """
    allowed = sorted({int(x) for x in source_ids})
    if not allowed or not code_key:
        return []
    pool: dict[str, dict[str, Any]] = {}
    alias_keys: list[str] | None = None
    alias_status = None
    if not exact:
        resolved = identity.resolve_alias(code_key)
        alias_status = resolved.get("status")
        if alias_status == "verified":
            alias_keys = list(resolved.get("keys") or [])
    for sid in allowed:
        try:
            rows = selector.version_rows(
                code_key, limit=1000, source_id=sid,
                alias_keys=alias_keys,
                alias_status=alias_status,
                exact_key=code_key if exact else None,
            )
        except Exception:  # noqa: BLE001 - one malformed relation must not hide others
            continue
        for base in rows:
            infohash = str(base.get("infohash") or "").lower()
            if not infohash:
                continue
            row = repo.apply_source_evidence([dict(base)], sid)[0]
            row = repo.apply_effective_titles([row], sid)[0]
            evaluated = selector.evaluate([row], {}, threshold=_min_seeders(), now=_now())[0]
            if not evaluated.get("eligible"):
                continue
            best = pool.get(infohash)
            if best is None or (int(row.get("size_bytes") or 0), -sid) > (
                    int(best["row"].get("size_bytes") or 0), -int(best["source_id"])):
                pool[infohash] = {
                    "row": row, "source_id": sid, "evaluated": evaluated,
                    "evidence_rev": str(row.get("evidence_rev") or ""),
                }
    return list(pool.values())


async def work_candidates(code_key: str, source_ids: list[int] | None = None,
                          *, probe_budget: int = WORK_PREVIEW_PROBE_BUDGET,
                          now: int | float | None = None) -> dict[str, Any]:
    at = _now(now)
    sources_now = _work_enabled_sources()
    allowed = [s for s in (source_ids if source_ids is not None else sources_now) if s in set(sources_now)]
    if not allowed:
        return {"ok": False, "conclusion": "no_enabled_source", "conclusion_label": "没有启用中的来源，无法按番号等待",
                "candidates": [], "chosen": None, "probed": 0, "reason": "没有启用中的来源"}
    pool = _work_candidate_pool(code_key, allowed)
    if not pool:
        return {"ok": False, "conclusion": "no_candidate", "conclusion_label": "本地库暂无符合来源与 1–10 GiB 条件的候选，等待正常采集刷新",
                "candidates": [], "chosen": None, "probed": 0, "reason": "本地库没有符合条件的候选"}
    stats = await _probe_cached([str(c["row"]["infohash"]) for c in pool], budget=probe_budget)
    evaluated_items: list[dict[str, Any]] = []
    for cand in pool:
        row = cand["row"]
        h = str(row["infohash"]).lower()
        live = stats.get(h)
        ev = selector.evaluate([row], {h: live} if live is not None else {},
                               threshold=_min_seeders(), now=at)[0]
        item = {
            "infohash": h,
            "source_id": int(cand["source_id"]),
            "code_key": str(row.get("code_key") or ""),
            "evidence_rev": cand["evidence_rev"],
            "title": str(row.get("title") or ""),
            "title_zh": row.get("title_zh"),
            "size_bytes": int(row.get("size_bytes") or 0),
            "seeders_known": live is not None,
            "seeders": int((live or {}).get("seeders") or 0),
            "eligible": bool(ev.get("eligible")),
            "sendable": bool(ev.get("sendable")),
            "availability": ev.get("availability"),
            "reason_text": selector.reason_text(ev),
            "reasons": ev.get("reasons") or [],
        }
        evaluated_items.append(item)
    sendable = [c for c in evaluated_items if c["sendable"]]
    # 硬条件 + 实测阈值后：体积 DESC、实测做种 DESC、hash ASC、来源 ASC。
    sendable.sort(key=lambda c: (-int(c["size_bytes"]), -int(c["seeders"]), c["infohash"], c["source_id"]))
    chosen = sendable[0] if sendable else None
    conclusion = "ready" if chosen else "no_live_candidate"
    label = ("已有可发送候选" if chosen else
             "本地有候选，但实测做种未知或低于阈值；将继续等待并复检")
    return {
        "ok": bool(chosen),
        "conclusion": conclusion,
        "conclusion_label": label,
        "candidates": sorted(evaluated_items, key=lambda c: (-int(c["size_bytes"]), c["infohash"])),
        "chosen": chosen,
        "probed": len(stats),
        "threshold": _min_seeders(),
        "size_min": selector.MIN_BYTES,
        "size_max": selector.MAX_BYTES,
        "reason": "" if chosen else label,
    }


def _preview_token() -> str:
    token = uuid.uuid4().hex
    now = time.time()
    for key in [k for k, v in _PREVIEWS.items() if v.get("expires_at", 0) < now][:100]:
        _PREVIEWS.pop(key, None)
    while len(_PREVIEWS) >= WORK_PREVIEW_MAX:
        _PREVIEWS.pop(next(iter(_PREVIEWS)), None)
    return token


async def preview_work_codes(codes: list[str], *, now: int | float | None = None) -> dict[str, Any]:
    at = _now(now)
    normalized: list[str] = []
    for raw in codes or []:
        code = str(raw or "").strip().upper()
        if code and code not in normalized:
            normalized.append(code)
    normalized = normalized[:WORK_BATCH_MAX]
    if not normalized:
        return {"ok": False, "error": "请提供要预览的番号", "items": [], "counts": {}}
    sources_now = _work_enabled_sources()
    items: list[dict[str, Any]] = []
    for code in normalized:
        code_key = selector.normalize_query(code) or code
        res = await work_candidates(code, sources_now, probe_budget=WORK_PREVIEW_PROBE_BUDGET, now=at)
        chosen = res.get("chosen")
        with db.session() as conn:
            exact_conflict = _find_exact_wait_conflict_conn(
                conn, code_key, code, (chosen or {}).get("infohash")
            )
            work_existing = _get_work_row_conn(conn, code_key)
        existing = exact_conflict or work_existing
        token = _preview_token()
        expires = int(time.time()) + WORK_PREVIEW_TTL
        _PREVIEWS[token] = {
            "code_key": code_key, "code": code, "chosen": chosen, "expires_at": expires,
            "sources": sources_now,
        }
        if existing and _is_unconfirmed_send(existing):
            conclusion, label = "verification_required", "该番号存在发送结果未确认的候补，需先只读核对 qBittorrent，不能重复登记"
        elif existing and str(existing.get("status") or "") in ("sent", "confirmed_present"):
            conclusion, label = "already_present", "已有已发送/已存在记录，不会重复登记"
        elif existing and _row_blocks_work_registration(existing):
            conclusion, label = "already_authorized", (
                "该番号已有按番号等待授权，不会重复登记"
                if str(existing.get("scope") or "") == WORK_CODE_SCOPE
                else "该番号已有精确版本等待授权，请先取消或等待其完成"
            )
        else:
            conclusion, label = res.get("conclusion") or "no_candidate", res.get("conclusion_label") or ""
        items.append({
            "code": code,
            "code_key": code_key,
            "preview_token": token,
            "conclusion": conclusion,
            "conclusion_label": label,
            "candidates": res.get("candidates") or [],
            "chosen": chosen,
            "probed": int(res.get("probed") or 0),
            "threshold": res.get("threshold"),
            "size_min": res.get("size_min"),
            "size_max": res.get("size_max"),
            "existing": public_item(existing, now=at) if existing else None,
        })
    counts: dict[str, int] = {}
    for item in items:
        counts[item["conclusion"]] = counts.get(item["conclusion"], 0) + 1
    return {"ok": True, "items": items, "counts": counts, "total": len(items),
            "expires_in": WORK_PREVIEW_TTL, "rule_version": WORK_RULE_VERSION}


def _conflict_identity_keys(value: Any, cache: dict[str, set[str]] | None = None,
                            conn: Any | None = None) -> set[str]:
    """Keys safely comparable for exact/work deferred conflict checks.

    Ambiguous aliases expand only to their exact raw spelling; verified or
    single-key identities may include the resolver's keys and the normalized
    canonical key. No prefix/substring/fuzzy matching is performed.
    """
    raw = str(value or "").strip()
    if not raw:
        return set()
    if cache is not None and raw in cache:
        return cache[raw]
    resolved = identity.resolve_alias(raw, conn=conn)
    keys = {raw.upper()}
    if str(resolved.get("status") or "") != "ambiguous":
        keys.update(str(k).strip().upper() for k in (resolved.get("keys") or []) if str(k).strip())
        normalized = selector.normalize_query(raw)
        if normalized:
            keys.add(str(normalized).upper())
    if cache is not None:
        cache[raw] = keys
    return keys


def _row_blocks_work_registration(row: dict[str, Any]) -> bool:
    if _is_unconfirmed_send(row):
        return True
    status = str(row.get("status") or "")
    if status in ("sent", "confirmed_present"):
        return True
    if status not in ACTIVE_STATUSES:
        return False
    # Legacy ``waiting`` rows without a valid current authorization are shown
    # as review_required and must not block an explicit work-code confirmation.
    if str(row.get("policy_state") or "") != "authorized":
        return False
    return _auth_valid(row)


def _conflict_error_for(row: dict[str, Any], *, exact_subject: bool = False) -> tuple[str, str]:
    if _is_unconfirmed_send(row):
        return ("verification_required",
                "该番号存在发送结果未确认的候补，需先只读核对 qBittorrent，不能重复登记")
    status = str(row.get("status") or "")
    if status in ("sent", "confirmed_present"):
        return ("already_present", "该番号已有已发送/已确认存在的候补，不会重复登记")
    if exact_subject:
        return ("already_authorized", "该番号已有按番号等待授权，不能重复登记精确版本")
    return ("already_authorized", "该番号已有精确版本等待授权，请先取消或等待其完成")


def _find_exact_wait_conflict_conn(conn: Any, code_key: Any, code: Any,
                                   infohash: str | None = None) -> dict[str, Any] | None:
    cache: dict[str, set[str]] = {}
    wanted: set[str] = set()
    for value in (code_key, code):
        wanted |= _conflict_identity_keys(value, cache, conn=conn)
    wanted_hash = str(infohash or "").strip().lower()
    clauses: list[str] = []
    args: list[Any] = []
    if wanted_hash:
        clauses.append("LOWER(COALESCE(infohash,''))=?")
        args.append(wanted_hash)
    if wanted:
        marks = ",".join("?" for _ in wanted)
        keys = sorted(wanted)
        clauses.append(f"UPPER(COALESCE(code_key,'')) IN ({marks})")
        args.extend(keys)
        clauses.append(f"UPPER(COALESCE(code,'')) IN ({marks})")
        args.extend(keys)
    if not clauses:
        return None
    rows = conn.execute(
        f"""SELECT * FROM deferred_downloads
             WHERE COALESCE(scope,'exact_hash') <> 'work_code'
               AND infohash NOT LIKE 'wc:%'
               AND (status IN ('authorized_waiting','waiting','sent','confirmed_present')
                    OR COALESCE(policy_state,'') = 'uncertain'
                    OR COALESCE(terminal_reason,'') = 'send_unconfirmed'
                    OR COALESCE(policy_reason,'') LIKE '发送结果未确认%'
                    OR COALESCE(error,'') LIKE '发送结果未确认%')
               AND ({' OR '.join(clauses)})""",
        args,
    ).fetchall()
    for raw in rows:
        row = dict(raw)
        if _row_blocks_work_registration(row):
            return row
    return None


def _find_work_wait_conflict_conn(conn: Any, code_key: Any, code: Any,
                                  infohash: str | None = None) -> dict[str, Any] | None:
    cache: dict[str, set[str]] = {}
    wanted: set[str] = set()
    for value in (code_key, code):
        wanted |= _conflict_identity_keys(value, cache, conn=conn)
    wanted_hash = str(infohash or "").strip().lower()
    clauses: list[str] = []
    args: list[Any] = []
    if wanted_hash:
        clauses.append("LOWER(COALESCE(selected_hash,''))=?")
        args.append(wanted_hash)
        clauses.append("LOWER(COALESCE(auth_hash,''))=?")
        args.append(wanted_hash)
    if wanted:
        marks = ",".join("?" for _ in wanted)
        keys = sorted(wanted)
        for column in ("auth_code_key", "code_key", "code"):
            clauses.append(f"UPPER(COALESCE({column},'')) IN ({marks})")
            args.extend(keys)
    if not clauses:
        return None
    rows = conn.execute(
        f"""SELECT * FROM deferred_downloads
             WHERE scope='work_code'
               AND (status IN ('authorized_waiting','waiting','sent','confirmed_present')
                    OR COALESCE(policy_state,'') = 'uncertain'
                    OR COALESCE(terminal_reason,'') = 'send_unconfirmed'
                    OR COALESCE(policy_reason,'') LIKE '发送结果未确认%'
                    OR COALESCE(error,'') LIKE '发送结果未确认%')
               AND ({' OR '.join(clauses)})""",
        args,
    ).fetchall()
    for raw in rows:
        row = dict(raw)
        if _row_blocks_work_registration(row):
            return row
    return None


def _get_work_row_conn(conn: Any, code_key: str) -> dict[str, Any] | None:
    row = conn.execute(
        """SELECT * FROM deferred_downloads
            WHERE infohash=? OR (scope='work_code' AND auth_code_key=?) LIMIT 1""",
        (f"wc:{code_key}", code_key),
    ).fetchone()
    return dict(row) if row else None


def _get_work_row(code_key: str) -> dict[str, Any] | None:
    with db.session() as conn:
        return _get_work_row_conn(conn, code_key)


def _work_key(code_key: str) -> str:
    return f"wc:{code_key}"


async def confirm_work_codes(items: list[dict[str, Any]], *, operator: str = "",
                             now: int | float | None = None) -> dict[str, Any]:
    """确认按番号等待。必须带成功预览的 token；候选/证据变化则拒绝。"""
    at = _now(now)
    if not _enabled():
        return {"ok": False, "http": 409, "code": "disabled", "error": "死种候补已禁用，请先在设置中开启"}
    if not worker_alive():
        return {"ok": False, "http": 503, "code": "worker_stopped", "error": "后台 worker 未运行，自动复检已暂停"}
    items = list(items or [])[:WORK_BATCH_MAX]
    if not items:
        return {"ok": False, "http": 400, "code": "empty", "error": "请提供要确认的番号"}
    results: list[dict[str, Any]] = []
    settings_now = settings_store.get_all()
    dest_savepath = str(settings_now.get("qbit.savepath") or "")
    dest_category = str(settings_now.get("qbit.category") or "")
    sources_now = _work_enabled_sources()
    for item in items:
        code = str(item.get("code") or "").strip().upper()
        code_key = selector.normalize_query(code) or code
        token = str(item.get("preview_token") or "")
        preview = _PREVIEWS.get(token)
        base = {"code": code, "code_key": code_key}
        if not code_key or not token or not preview or preview.get("code_key") != code_key:
            results.append({**base, "ok": False, "code_error": "preview_required",
                            "error": "确认前需要先成功预览候选"})
            continue
        if int(preview.get("expires_at") or 0) < int(time.time()):
            _PREVIEWS.pop(token, None)
            results.append({**base, "ok": False, "code_error": "preview_expired",
                            "error": "预览已过期，请重新预览当前候选"})
            continue
        shown = preview.get("chosen")
        if not shown:
            results.append({**base, "ok": False, "code_error": "no_candidate",
                            "error": "没有可发送候选，不能确认"})
            continue
        async with mutation_lock():
            with db.session() as conn:
                exact_conflict = _find_exact_wait_conflict_conn(
                    conn, code_key, code, shown.get("infohash")
                )
                existing = exact_conflict or _get_work_row_conn(conn, code_key)
            if existing and _is_unconfirmed_send(existing):
                results.append({**base, "ok": False, "code_error": "verification_required",
                                "error": "该番号存在发送结果未确认的候补，需先只读核对 qBittorrent，不能重复登记"})
                continue
            if existing and str(existing.get("status") or "") in ("sent", "confirmed_present"):
                results.append({**base, "ok": False, "code_error": "already_present",
                                "error": "已有已发送/已存在记录，不会重复登记"})
                continue
            if existing and _row_blocks_work_registration(existing):
                results.append({**base, "ok": False, "code_error": "already_authorized",
                                "error": (
                                    "该番号已有授权等待记录，不会重复登记"
                                    if str(existing.get("scope") or "") == WORK_CODE_SCOPE
                                    else "该番号已有精确 hash 授权等待记录，请先取消或等待其完成"
                                )})
                continue
        fresh = await work_candidates(code, preview.get("sources") or sources_now,
                                      probe_budget=WORK_PREVIEW_PROBE_BUDGET, now=at)
        chosen = fresh.get("chosen")
        if not chosen or (chosen["infohash"] != shown["infohash"]
                          or int(chosen["source_id"]) != int(shown["source_id"])
                          or chosen["evidence_rev"] != shown["evidence_rev"]
                          or str(chosen.get("code_key") or "") != str(shown.get("code_key") or "")):
            results.append({**base, "ok": False, "code_error": "preview_changed",
                            "error": "候选或来源证据已变化，请重新预览后再确认"})
            continue
        # 授权绑定：来源快照 + 规则版本 + 大小/做种策略 + 到期时间 + qB 目标。
        expires_at = at + _days() * 86400
        row = chosen
        final_result: dict[str, Any] | None = None
        async with mutation_lock():
            with db.session() as conn:
                # Serialize the final conflict recheck and the row write across
                # connections; never rely solely on the preview-time snapshot.
                conn.execute("BEGIN IMMEDIATE")
                exact_conflict = _find_exact_wait_conflict_conn(
                    conn, code_key, code, chosen.get("infohash")
                )
                if exact_conflict:
                    code_err, err = _conflict_error_for(exact_conflict)
                    final_result = {**base, "ok": False, "code_error": code_err, "error": err}
                else:
                    existing_now = _get_work_row_conn(conn, code_key)
                    if existing_now and _is_unconfirmed_send(existing_now):
                        final_result = {**base, "ok": False, "code_error": "verification_required",
                                        "error": "该番号存在发送结果未确认的候补，需先只读核对 qBittorrent，不能重复登记"}
                    elif existing_now and str(existing_now.get("status") or "") in ("sent", "confirmed_present"):
                        final_result = {**base, "ok": False, "code_error": "already_present",
                                        "error": "已有已发送/已存在记录，不会重复登记"}
                    elif existing_now and _row_blocks_work_registration(existing_now):
                        final_result = {**base, "ok": False, "code_error": "already_authorized",
                                        "error": "该番号已有授权等待记录，不会重复登记"}
                    else:
                        cur = conn.execute(
                            """INSERT INTO deferred_downloads(
                                   infohash, code_key, code, title, size_bytes, source_id, payload_key,
                                   seeders, leechers, completed, status, attempts,
                                   first_at, last_at, next_at, sent_at, error,
                                   last_check_at, seeders_known, claim_at, claim_owner, priority,
                                   policy_state, policy_reason,
                                   auth_kind, auth_at, auth_hash, auth_policy_version, auth_savepath,
                                   auth_category, auth_source_id, evidence_rev,
                                   lifecycle_state, scope, auth_code_key, auth_rule_version,
                                   auth_sources_json, auth_size_min, auth_size_max, auth_min_seeders,
                                   auth_expires_at, auth_operator, selected_hash, selected_source_id,
                                   selected_rev, terminal_reason, archive_reason, archived_at)
                               VALUES(?,?,?,?,?,?,?,?,?,?, 'authorized_waiting',0,
                                      ?,?,?,NULL,NULL,?,1,0,NULL,0,'authorized',NULL,
                                      'explicit_work_code',?,?,?,?,?,?,?,
                                      'authorized_waiting','work_code',?,?,
                                      ?,?,?,?,?,?,?,?,?,NULL,NULL,NULL)
                               ON CONFLICT(infohash) DO UPDATE SET
                                   code_key=excluded.code_key, code=excluded.code,
                                   title=excluded.title, size_bytes=excluded.size_bytes,
                                   source_id=excluded.source_id, status=excluded.status,
                                   lifecycle_state=excluded.lifecycle_state, scope=excluded.scope,
                                   attempts=0, first_at=excluded.first_at, last_at=excluded.last_at,
                                   next_at=excluded.next_at, sent_at=NULL, error=NULL,
                                   claim_at=0, claim_owner=NULL, priority=0,
                                   policy_state=excluded.policy_state, policy_reason=NULL,
                                   auth_kind=excluded.auth_kind, auth_at=excluded.auth_at,
                                   auth_hash=excluded.auth_hash, auth_policy_version=excluded.auth_policy_version,
                                   auth_savepath=excluded.auth_savepath, auth_category=excluded.auth_category,
                                   auth_source_id=excluded.auth_source_id, evidence_rev=excluded.evidence_rev,
                                   auth_code_key=excluded.auth_code_key, auth_rule_version=excluded.auth_rule_version,
                                   auth_sources_json=excluded.auth_sources_json,
                                   auth_size_min=excluded.auth_size_min, auth_size_max=excluded.auth_size_max,
                                   auth_min_seeders=excluded.auth_min_seeders,
                                   auth_expires_at=excluded.auth_expires_at, auth_operator=excluded.auth_operator,
                                   selected_hash=excluded.selected_hash, selected_source_id=excluded.selected_source_id,
                                   selected_rev=excluded.selected_rev, terminal_reason=NULL,
                                   archive_reason=NULL, archived_at=NULL
                               WHERE deferred_downloads.status IN ('review_required','archived','cancelled','expired','authorized_waiting','waiting')
                                 AND COALESCE(deferred_downloads.policy_state,'') <> 'uncertain'
                                 AND COALESCE(deferred_downloads.terminal_reason,'') <> 'send_unconfirmed'
                                 AND COALESCE(deferred_downloads.policy_reason,'') NOT LIKE '发送结果未确认%'
                                 AND COALESCE(deferred_downloads.error,'') NOT LIKE '发送结果未确认%'""",
                            (
                                _work_key(code_key), code_key, code, _safe_text(row.get("title"), 240),
                                int(row.get("size_bytes") or 0), int(row.get("source_id") or 0), None,
                                int(row.get("seeders") or 0), 0, 0,
                                at, at, at, at,
                                at, str(chosen["infohash"]), WORK_RULE_VERSION, dest_savepath, dest_category,
                                int(chosen["source_id"]), str(chosen["evidence_rev"]),
                                str(chosen.get("code_key") or code_key), WORK_RULE_VERSION,
                                json.dumps(preview.get("sources") or sources_now),
                                selector.MIN_BYTES, selector.MAX_BYTES, _min_seeders(),
                                expires_at, str(operator or ""), str(chosen["infohash"]),
                                int(chosen["source_id"]), str(chosen["evidence_rev"]),
                            ),
                        )
                        if cur.rowcount != 1:
                            final_result = {**base, "ok": False, "code_error": "state_changed",
                                            "error": "候补记录状态已变化，请刷新后重试"}
        if final_result is not None:
            results.append(final_result)
            continue
        _PREVIEWS.pop(token, None)
        fresh_row = _get_row(_work_key(code_key))
        results.append({**base, "ok": True, "action": "authorize_work_code",
                        "selected": chosen,
                        "item": public_item(fresh_row, now=at) if fresh_row else None})
    _wake()
    ok_count = sum(1 for r in results if r.get("ok"))
    return {"ok": ok_count > 0, "items": results, "total": len(results),
            "ok_count": ok_count, "failed_count": len(results) - ok_count}


def _active_work_code_conflict(code_key: str, except_infohash: str) -> str | None:
    with db.session() as conn:
        row = conn.execute(
            """SELECT infohash FROM deferred_downloads
                WHERE code_key=? AND infohash<>? AND status IN ('sent','confirmed_present','authorized_waiting')
                LIMIT 1""",
            (code_key, except_infohash),
        ).fetchone()
    return str(row["infohash"]) if row else None


async def archive_rows(infohashes: list[str], *, reason: str = "manual_archive",
                       now: int | float | None = None) -> dict[str, Any]:
    at = _now(now)
    keys = [canonical_key(x) for x in (infohashes or []) if str(x or "").strip()]
    keys = list(dict.fromkeys(keys))[:200]
    if not keys:
        return {"ok": False, "http": 400, "code": "empty", "error": "请提供要归档的记录"}
    results: list[dict[str, Any]] = []
    for key in keys:
        async with mutation_lock():
            row = _get_row(key)
            if not row:
                results.append({"infohash": key, "ok": False, "code": "not_found", "error": "记录不存在"})
                continue
            status = STATUS_ALIASES.get(str(row.get("status") or ""), str(row.get("status") or ""))
            if status == "archived":
                results.append({"infohash": key, "ok": True, "already": True,
                                "item": public_item(row, now=at)})
                continue
            if status != "review_required":
                results.append({"infohash": key, "ok": False, "code": "not_review",
                                "error": "只有「需确认」记录可以软归档；已授权等待请先取消",
                                "item": public_item(row, now=at)})
                continue
            uncertain = _is_unconfirmed_send(row)
            guard_sql, guard_args = _row_guard(row, _WAIT_SWITCH_GUARD_FIELDS)
            with db.session() as conn:
                cur = conn.execute(
                    f"""UPDATE deferred_downloads
                          SET status='archived', lifecycle_state='archived',
                              archived_at=?, archive_reason=?,
                              terminal_reason=?,
                              policy_state=?,
                              claim_at=0, claim_owner=NULL, priority=0
                        WHERE infohash=? AND status='review_required' AND {guard_sql}""",
                    (at, _safe_text(reason, 80),
                     "send_unconfirmed" if uncertain else "archived",
                     "uncertain" if uncertain else "archived",
                     key, *guard_args),
                )
                changed = cur.rowcount > 0
            if not changed:
                results.append({"infohash": key, "ok": False, "code": "state_changed",
                                "error": "候补记录状态已变化，请刷新后重试",
                                "item": public_item(_get_row(key) or row, now=at)})
                continue
            results.append({"infohash": key, "ok": True,
                            "item": public_item(_get_row(key) or row, now=at)})
    ok_count = sum(1 for r in results if r.get("ok"))
    return {"ok": ok_count > 0, "items": results, "total": len(results),
            "ok_count": ok_count, "failed_count": len(results) - ok_count}


async def restore_archived(infohashes: list[str], *, now: int | float | None = None) -> dict[str, Any]:
    at = _now(now)
    keys = [canonical_key(x) for x in (infohashes or []) if str(x or "").strip()]
    keys = list(dict.fromkeys(keys))[:200]
    if not keys:
        return {"ok": False, "http": 400, "code": "empty", "error": "请提供要恢复的记录"}
    results: list[dict[str, Any]] = []
    for key in keys:
        async with mutation_lock():
            row = _get_row(key)
            if not row:
                results.append({"infohash": key, "ok": False, "code": "not_found", "error": "记录不存在"})
                continue
            if str(row.get("status") or "") != "archived":
                results.append({"infohash": key, "ok": False, "code": "not_archived",
                                "error": "只有已归档记录可以恢复", "item": public_item(row, now=at)})
                continue
            uncertain = _is_unconfirmed_send(row)
            guard_sql, guard_args = _row_guard(row, _WAIT_SWITCH_GUARD_FIELDS)
            with db.session() as conn:
                cur = conn.execute(
                    f"""UPDATE deferred_downloads
                          SET status='review_required', lifecycle_state='review_required',
                              archived_at=NULL, archive_reason=NULL,
                              terminal_reason=?, policy_state=?, policy_reason=?, priority=0
                        WHERE infohash=? AND status='archived' AND {guard_sql}""",
                    (
                        "send_unconfirmed" if uncertain else "restored",
                        "uncertain" if uncertain else "legacy_review",
                        (row.get("policy_reason") or "发送结果未确认，已停止自动重试；请先只读核对 qBittorrent 后人工处理")
                        if uncertain else "已恢复，需重新预览候选后确认",
                        key, *guard_args,
                    ),
                )
                changed = cur.rowcount > 0
            if not changed:
                results.append({"infohash": key, "ok": False, "code": "state_changed",
                                "error": "候补记录状态已变化，请刷新后重试",
                                "item": public_item(_get_row(key) or row, now=at)})
                continue
            results.append({"infohash": key, "ok": True,
                            "item": public_item(_get_row(key) or row, now=at)})
    ok_count = sum(1 for r in results if r.get("ok"))
    return {"ok": ok_count > 0, "items": results, "total": len(results),
            "ok_count": ok_count, "failed_count": len(results) - ok_count}


def auto_archive_review(*, now: int | float | None = None) -> int:
    """默认 30 天（7–365 可配）自动软归档需确认记录；只改状态，不 DELETE。"""
    at = _now(now)
    try:
        days = int(settings_store.get("qbit.review_archive_days", 30) or 30)
    except (TypeError, ValueError):
        days = 30
    days = max(7, min(days, 365))
    cutoff = at - days * 86400
    with db.session() as conn:
        cur = conn.execute(
            """UPDATE deferred_downloads
                  SET status='archived', lifecycle_state='archived', archived_at=?,
                      archive_reason='auto_aged', terminal_reason='auto_aged',
                      policy_state='archived', claim_at=0, claim_owner=NULL, priority=0
                WHERE status='review_required' AND policy_state<>'authorized'
                  AND policy_state<>'uncertain'
                  AND COALESCE(terminal_reason,'')<>'send_unconfirmed'
                  AND COALESCE(policy_reason,'') NOT LIKE '发送结果未确认%'
                  AND COALESCE(error,'') NOT LIKE '发送结果未确认%'
                  AND first_at<=? AND claim_at=0""",
            (at, cutoff),
        )
        return int(cur.rowcount or 0)


async def reconcile_readonly(client: qbit.QbitClient | None = None, *,
                             now: int | float | None = None) -> dict[str, Any]:
    """只读对账：qB 已存在同 hash → confirmed_present；同番号已有成功/进行中授权 → 建议归档。"""
    at = _now(now)
    own = client is None
    if client is None:
        client = qbit.client_from_settings()
    try:
        try:
            existing = {str(r.get("hash") or "").lower() for r in await client.info()}
        except Exception as exc:  # noqa: BLE001 - 无法确认时不做任何变更
            return {"ok": False, "error": _safe_error(f"qB 查询失败，未做对账：{exc}")}
        with db.session() as conn:
            rows = [dict(r) for r in conn.execute(
                "SELECT * FROM deferred_downloads WHERE status IN ('review_required','authorized_waiting','waiting')"
            ).fetchall()]
        changed = 0
        for row in rows:
            key = str(row.get("infohash") or "")
            scope = str(row.get("scope") or EXACT_HASH_SCOPE)
            code_key = str(row.get("code_key") or "")
            target_hash = (str(row.get("selected_hash") or "").lower()
                           if scope == WORK_CODE_SCOPE else key.lower())
            note: str | None = None
            async with mutation_lock():
                if target_hash and target_hash in existing:
                    mark(key, "confirmed_present", error="", now=at)
                    with db.session() as conn:
                        conn.execute(
                            """UPDATE deferred_downloads
                                  SET lifecycle_state='confirmed_present',
                                      terminal_reason='qb_present', last_reconcile_at=?,
                                      last_reconcile_reason='qb_present'
                                WHERE infohash=?""", (at, key))
                    changed += 1
                    continue
                if not code_key:
                    note = "unresolvable_code"
                else:
                    conflict = _active_work_code_conflict(code_key, key)
                    if conflict:
                        note = "duplicate_authorization_suggest_archive"
                with db.session() as conn:
                    conn.execute(
                        "UPDATE deferred_downloads SET last_reconcile_at=?, last_reconcile_reason=? WHERE infohash=?",
                        (at, note, key),
                    )
        return {"ok": True, "checked": len(rows), "confirmed_present": changed}
    finally:
        if own:
            await client.close()


def _block_row(infohash: str, reason: str) -> None:
    with db.session() as conn:
        conn.execute(
            """UPDATE deferred_downloads
                  SET policy_state='blocked', policy_reason=?, claim_at=0,
                      claim_owner=NULL, priority=0
                WHERE infohash=? AND status IN ('authorized_waiting','waiting')""",
            (reason, infohash),
        )


def _mark_uncertain(infohash: str, error: str, at: int) -> None:
    """发送结果可能已提交但未确认：转入需确认，禁止盲目重试/重复提交。"""
    mark(infohash, "review_required", error=error, now=at)
    with db.session() as conn:
        conn.execute(
            """UPDATE deferred_downloads
                  SET policy_state='uncertain', terminal_reason='send_unconfirmed',
                      policy_reason='发送结果未确认，已停止自动重试；请先只读核对 qBittorrent 后人工处理',
                      last_check_at=?, next_at=?
                WHERE infohash=?""",
            (at, at, infohash),
        )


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
            if not current or str(current.get("status") or "") not in ACTIVE_STATUSES:
                continue
            if int(current.get("claim_at") or 0) == 0:
                continue
            scope = str(current.get("scope") or EXACT_HASH_SCOPE)
            target = (str(current.get("selected_hash") or "").lower()
                      if scope == WORK_CODE_SCOPE else infohash)
            if info_error or not target:
                _mark_uncertain(infohash, info_error or "上次发送中断，缺少可核对的候选 hash", at)
            elif target in existing:
                if scope == WORK_CODE_SCOPE:
                    with db.session() as conn:
                        conn.execute(
                            "UPDATE deferred_downloads SET selected_hash=?, selected_source_id=?, last_reconcile_at=?, last_reconcile_reason='qb_present' WHERE infohash=?",
                            (target, current.get("selected_source_id"), at, infohash),
                        )
                mark(infohash, "sent", error="qB 中已存在（上次发送中断后确认）", now=at)
            else:
                _mark_uncertain(infohash, "上次发送中断，未确认送达 qB；已停止自动重试，请先只读核对", at)
            recovered += 1
    return recovered


async def _send_one(client: qbit.QbitClient, row: dict[str, Any], settings: dict[str, Any],
                    *, now: int) -> bool:
    infohash = str(row["infohash"]).lower()
    from . import smart as smart_ops
    conflict = smart_ops.unresolved_conflict(str(row.get("code_key") or ""), infohash)
    if conflict:
        raise qbit.QbitPreSubmitError(smart_ops.conflict_message(conflict))
    _dtarget, _dfp, _dtf, _daf = smart_ops._target_identity(client)
    if not smart_ops._client_current(client):
        raise qbit.QbitPreSubmitError("qBittorrent 目标配置在提交前发生变化，未提交种子；下一轮会重新核验")
    magnet = feed.build_magnet(infohash, str(row.get("title") or infohash))
    # Use the destination captured at explicit registration; later setting changes
    # must not silently redirect an already authorized send.
    savepath = str(row.get("auth_savepath") if row.get("auth_savepath") is not None
                   else (settings.get("qbit.savepath") or ""))
    category = str(row.get("auth_category") if row.get("auth_category") is not None
                   else (settings.get("qbit.category") or ""))
    _ltarget, _lfp, _ltf, _laf = smart_ops._target_identity(client)
    if not smart_ops._client_current(client) or _lfp != _dfp:
        raise qbit.QbitPreSubmitError("qBittorrent 目标配置在提交前发生变化，未提交种子；下一轮会重新核验")
    added = await client.add(magnet, savepath=savepath, category=category)
    repo.log_download(
        infohash, qbit_hash=infohash, savepath=savepath, category=category,
        status="added",
    )
    repo.record_code_for(infohash, status="added")
    return bool(added)


async def _tick_work_rows(client: qbit.QbitClient, rows: list[dict[str, Any]], at: int,
                           sent: int, qbit_error: str | None) -> dict[str, Any]:
    """按番号授权的到期复检与发送：本地 DB 聚合 + 预算内实测 + 发送前再核验。"""
    from . import smart as smart_ops
    if qbit_error:
        return {"sent": 0, "error": qbit_error}
    settings = settings_store.get_all()
    enabled = set(_work_enabled_sources())
    pools: list[tuple[dict[str, Any], list[dict[str, Any]]]] = []
    hashes: list[str] = []
    for row in rows:
        key = str(row.get("infohash") or "")
        allowed = [s for s in _auth_sources(row) if s in enabled]
        if not allowed:
            _block_row(key, "不符合当前策略：授权的来源均已禁用，保留记录但不发送")
            continue
        code_key = _auth_code_key(row)
        pool = _work_candidate_pool(code_key, allowed, exact=True)
        pools.append((row, pool))
        hashes.extend(str(c["row"]["infohash"]).lower() for c in pool)
    if not pools:
        return {"sent": 0, "error": None}
    try:
        qb_hashes = {str(r.get("hash") or "").lower() for r in await client.info()}
    except Exception as exc:  # noqa: BLE001 - 无法确认 qB 状态时不发送
        error = _safe_error(f"qB 查询失败：{exc}")
        async with mutation_lock():
            for row, _pool in pools:
                reschedule(str(row["infohash"]), seeders=int(row.get("seeders") or 0),
                           leechers=int(row.get("leechers") or 0),
                           completed=int(row.get("completed") or 0),
                           error=error, now=at, checked=False)
        return {"sent": 0, "error": error}
    stats = await _probe_cached(list(dict.fromkeys(hashes)), budget=WORK_PROBE_BUDGET)
    sent_now = 0
    for row, pool in pools:
        if sent + sent_now >= MAX_SEND_PER_TICK:
            break
        key = str(row["infohash"])
        code_key = _auth_code_key(row)
        allowed = [s for s in _auth_sources(row) if s in enabled]
        candidates: list[dict[str, Any]] = []
        for cand in pool:
            h = str(cand["row"]["infohash"]).lower()
            live = stats.get(h)
            ev = selector.evaluate([cand["row"]], {h: live} if live is not None else {},
                                   threshold=_min_seeders(), now=at)[0]
            candidates.append({**cand, "evaluated": ev, "live": live})
        sendable = [c for c in candidates if c["evaluated"].get("sendable")]
        sendable.sort(key=lambda c: (
            -int(c["row"].get("size_bytes") or 0),
            -int((c["live"] or {}).get("seeders") or 0),
            str(c["row"]["infohash"]).lower(), int(c["source_id"])))
        if not sendable:
            best = max(candidates, key=lambda c: int(c["row"].get("size_bytes") or 0), default=None)
            live = (best or {}).get("live")
            message = ("本地库暂无符合来源与大小条件的候选，等待正常采集刷新" if not pool else
                       "实测做种未知或低于阈值，继续等待复检")
            async with mutation_lock():
                reschedule(key, seeders=int((live or {}).get("seeders") or 0),
                           leechers=int((live or {}).get("leechers") or 0),
                           completed=int((live or {}).get("completed") or 0),
                           error=message, now=at, checked=True, seeders_known=live is not None)
            continue
        chosen = sendable[0]
        chosen_row = chosen["row"]
        selected_hash = str(chosen_row["infohash"]).lower()
        selected_source = int(chosen["source_id"])
        selected_rev = str(chosen.get("evidence_rev") or "")
        if selected_hash in qb_hashes:
            async with mutation_lock():
                current = _get_row(key)
                if not current or str(current.get("status") or "") not in ACTIVE_STATUSES:
                    continue
                if any(field in row and current.get(field) != row.get(field)
                       for field in _CLAIM_GUARD_FIELDS):
                    continue
                guard_sql, guard_args = _row_guard(current, _CLAIM_GUARD_FIELDS)
                with db.session() as conn:
                    cur = conn.execute(
                        f"""UPDATE deferred_downloads
                              SET selected_hash=?, selected_source_id=?, selected_rev=?,
                                  last_reconcile_at=?, last_reconcile_reason='qb_present'
                            WHERE infohash=? AND {guard_sql}""",
                        (selected_hash, selected_source, selected_rev, at, key, *guard_args),
                    )
                    changed = cur.rowcount > 0
                if changed:
                    mark(key, "confirmed_present", error="qB 中已存在该候选 hash", now=at)
            continue
        async with mutation_lock():
            current = _get_row(key)
            if not current or str(current.get("status") or "") not in ACTIVE_STATUSES:
                continue
            if any(field in row and current.get(field) != row.get(field)
                   for field in _CLAIM_GUARD_FIELDS):
                # Another task persisted a new claim/status/scope/selection
                # since this tick's due snapshot; never overwrite it.
                continue
            if not _work_auth_valid(current):
                _block_row(key, "不符合当前策略：按番号授权信息不完整，请重新预览后确认")
                continue
            expires_at = int(current.get("auth_expires_at") or 0)
            if expires_at and at > expires_at:
                mark(key, "expired", error="按番号等待授权已过期，未发送", now=at)
                continue
            if (str(current.get("auth_savepath") or "") != str(settings.get("qbit.savepath") or "")
                    or str(current.get("auth_category") or "") != str(settings.get("qbit.category") or "")):
                _block_row(key, "不符合当前策略：目标保存路径或分类已变更，请重新预览后确认")
                continue
            # 发送前再核验：候选仍属于授权来源快照、番号一致、证据版本为当前。
            still_allowed = [s for s in _auth_sources(current) if s in enabled]
            if selected_source not in still_allowed or not selected_rev:
                reschedule(key, seeders=int((chosen["live"] or {}).get("seeders") or 0),
                           leechers=int((chosen["live"] or {}).get("leechers") or 0),
                           completed=int((chosen["live"] or {}).get("completed") or 0),
                           error="发送前复检：候选来源不在授权范围或证据版本变化，重新选择",
                           now=at, checked=True, seeders_known=chosen["live"] is not None)
                continue
            fresh = selector.version_rows(code_key, limit=1000,
                                          source_id=selected_source,
                                          exact_key=code_key)
            matching = next(
                (r for r in fresh
                 if str(r.get("infohash") or "").lower() == selected_hash),
                None,
            )
            still_exists = (
                matching is not None
                and selected_source in {
                    int(x["source_id"]) for x in selector.source_relations(selected_hash)
                }
            )
            if not still_exists:
                reschedule(key, seeders=0, leechers=0, completed=0,
                           error="发送前复检：该候选已不在当前来源关系中，重新选择",
                           now=at, checked=True, seeders_known=False)
                continue
            rechecked = repo.apply_source_evidence([dict(matching)], selected_source)[0]
            rechecked = repo.apply_effective_titles([rechecked], source_id=selected_source)[0]
            live = chosen.get("live")
            rechecked_eval = selector.evaluate(
                [rechecked], {selected_hash: live} if live is not None else {},
                threshold=_min_seeders(), now=at,
            )[0]
            if not rechecked_eval.get("eligible") or not rechecked_eval.get("sendable"):
                reason = selector.reason_text(rechecked_eval) or "候选当前不符合策略，重新选择"
                reschedule(key, seeders=int((live or {}).get("seeders") or 0),
                           leechers=int((live or {}).get("leechers") or 0),
                           completed=int((live or {}).get("completed") or 0),
                           error=f"发送前复检：{reason}",
                           now=at, checked=True, seeders_known=live is not None)
                continue
            rechecked_rev = str(rechecked.get("evidence_rev") or "")
            if not rechecked_rev:
                reschedule(key, seeders=int((live or {}).get("seeders") or 0),
                           leechers=int((live or {}).get("leechers") or 0),
                           completed=int((live or {}).get("completed") or 0),
                           error="发送前复检：候选证据版本缺失，重新选择",
                           now=at, checked=True, seeders_known=live is not None)
                continue
            selected_rev = rechecked_rev
            conflict = smart_ops.unresolved_conflict(code_key, selected_hash)
            if conflict:
                reschedule(key, seeders=int((live or {}).get("seeders") or 0),
                           leechers=int((live or {}).get("leechers") or 0),
                           completed=int((live or {}).get("completed") or 0),
                           error=smart_ops.conflict_message(conflict, suffix="本次未提交种子"),
                           now=at, checked=True, seeders_known=live is not None)
                continue
            claimed = _claim(
                key, at,
                expected=_claim_expected(current),
                updates={
                    "selected_hash": selected_hash,
                    "selected_source_id": selected_source,
                    "selected_rev": selected_rev,
                    "evidence_rev": selected_rev,
                    "auth_hash": selected_hash,
                },
            )
            if not claimed:
                continue
            send_row = {
                **rechecked,
                "infohash": selected_hash,
                "title": str(rechecked.get("title") or selected_hash),
                "auth_savepath": current.get("auth_savepath"),
                "auth_category": current.get("auth_category"),
            }
            try:
                added = await _send_one(client, send_row, settings, now=at)
            except qbit.QbitPreSubmitError as exc:
                safe = _safe_error(f"发送前检查失败，未提交种子：{exc}")
                live_now = chosen.get("live") or {}
                _release_pre_submit_claim(
                    key, error=safe, now=at,
                    seeders=int(live_now.get("seeders") or 0),
                    leechers=int(live_now.get("leechers") or 0),
                    completed=int(live_now.get("completed") or 0),
                    checked=True, seeders_known=chosen.get("live") is not None,
                )
                continue
            except Exception as exc:  # noqa: BLE001 - 发送异常先只读核对，禁止盲目重试
                logger.warning("deferred work_code send failed %s: %s", key[:8], _safe_error(str(exc)))
                safe = _safe_error(f"发送结果未确认：{exc}")
                exists = False
                try:
                    after = {str(r.get("hash") or "").lower() for r in await client.info()}
                    exists = selected_hash in after
                except Exception:  # noqa: BLE001
                    exists = False
                if exists:
                    try:
                        repo.log_download(
                            selected_hash, qbit_hash=selected_hash,
                            savepath=str(current.get("auth_savepath") if current.get("auth_savepath") is not None
                                         else (settings.get("qbit.savepath") or "")),
                            category=str(current.get("auth_category") if current.get("auth_category") is not None
                                         else (settings.get("qbit.category") or "")),
                            status="exists", error="发送异常后确认 qB 中已存在",
                        )
                        repo.record_code_for(selected_hash, status="exists")
                    except Exception:  # noqa: BLE001
                        logger.warning("deferred work_code exists bookkeeping failed %s", selected_hash[:8])
                    mark(key, "sent", error="发送异常后确认 qB 中已存在", now=at)
                    sent_now += 1
                    _remember_sent(selected_hash)
                else:
                    _mark_uncertain(key, safe, at)
                continue
            mark(key, "sent", error="" if added else "qB 中已存在", now=at)
            sent_now += 1
            _remember_sent(selected_hash)
    return {"sent": sent_now, "error": None}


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
    auto_archive_review(now=at)

    rows = due(now=at)
    stale = _stale_claims(at)
    valid: list[tuple[dict[str, Any], dict[str, Any]]] = []
    work_rows: list[dict[str, Any]] = []
    for row in rows:
        raw_infohash = str(row["infohash"])
        infohash = raw_infohash if raw_infohash.startswith("wc:") else raw_infohash.lower()
        # 到期判定也要和手动发送/取消串行：否则「刚送入 qB」可能被旧快照改成 expired。
        async with mutation_lock():
            current = _get_row(infohash)
            if not current or str(current.get("status") or "") not in ACTIVE_STATUSES:
                continue
            if str(current.get("policy_state") or "") != "authorized":
                continue
            scope = str(current.get("scope") or EXACT_HASH_SCOPE)
            if scope == WORK_CODE_SCOPE:
                if not _work_auth_valid(current):
                    _block_row(infohash, "不符合当前策略：按番号授权信息不完整，请重新预览后确认")
                    continue
                expires_at = int(current.get("auth_expires_at") or 0)
                if expires_at and at > expires_at:
                    mark(infohash, "expired", error="按番号等待授权已过期，未发送", now=at)
                    continue
                settings_check = settings_store.get_all()
                if (str(current.get("auth_savepath") or "") != str(settings_check.get("qbit.savepath") or "")
                        or str(current.get("auth_category") or "") != str(settings_check.get("qbit.category") or "")):
                    _block_row(infohash, "不符合当前策略：目标保存路径或分类已变更，请重新预览后确认")
                    continue
                if not [s for s in _auth_sources(current) if s in set(_work_enabled_sources())]:
                    _block_row(infohash, "不符合当前策略：授权的来源均已禁用，保留记录但不发送")
                    continue
                work_rows.append(current)
                continue
            if not _auth_fields_valid(current):
                _block_row(infohash, "不符合当前策略：授权缺少来源或证据版本，请重新登记，保留记录但不发送")
                continue
            settings_check = settings_store.get_all()
            if (str(current.get("auth_savepath") or "") != str(settings_check.get("qbit.savepath") or "")
                    or str(current.get("auth_category") or "") != str(settings_check.get("qbit.category") or "")):
                _block_row(infohash, "不符合当前策略：目标保存路径或分类已变更，请重新登记，保留记录但不发送")
                continue
            resolved = selector.resolve_candidate(
                infohash, current.get("auth_source_id"), current.get("evidence_rev"), {}, now=at
            )
            if not resolved.get("ok") or not resolved.get("evaluated", {}).get("eligible"):
                reason = (str(resolved.get("error") or "")
                          if not resolved.get("ok") else selector.reason_text(resolved["evaluated"]))
                _block_row(infohash, f"不符合当前策略：{reason or '来源证据不可用'}，保留记录但不发送")
                continue
            fresh = resolved["row"]
            if _days() and at - int(current.get("first_at") or at) > _days() * 86400:
                mark(infohash, "expired", error=f"超过 {_days()} 天仍未活跃", now=at)
                continue
            valid.append((current, fresh))
    if not valid and not work_rows and not stale:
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
        settings = settings_store.get_all()
        if valid:
            live = await selector.live_stats([candidate for _, candidate in valid])
            _record_checks([task for task, _ in valid], live, at)
            try:
                existing = {str(r.get("hash") or "").lower() for r in await client.info()}
            except Exception as exc:  # noqa: BLE001 - qB 暂时不可用，下一轮再来
                qbit_error = _safe_error(f"qB 查询失败：{exc}")
                async with mutation_lock():
                    for task, _ in valid:
                        infohash = str(task["infohash"]).lower()
                        stat = live.get(infohash) or {}
                        reschedule(
                            infohash, seeders=int(stat.get("seeders") or 0),
                            leechers=int(stat.get("leechers") or 0),
                            completed=int(stat.get("completed") or 0),
                            error=qbit_error, now=at, checked=True,
                            seeders_known=infohash in live, expected_task=task,
                        )
                LAST_ERROR = qbit_error
                return {"ok": False, "enabled": True, "checked": len(valid),
                        "sent": 0, "error": qbit_error}
            for task, _ in valid:
                if sent >= MAX_SEND_PER_TICK:
                    break
                infohash = str(task["infohash"]).lower()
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
                            expected_task=task,
                        )
                    continue
                async with mutation_lock():
                    current = _get_row(infohash)
                    if not current or not _same_exact_probe_task(current, task):
                        continue
                    if not _auth_fields_valid(current):
                        _block_row(infohash, "不符合当前策略：授权缺少来源或证据版本，请重新登记，保留记录但不发送")
                        continue
                    if (str(current.get("auth_savepath") or "") != str(settings.get("qbit.savepath") or "")
                            or str(current.get("auth_category") or "") != str(settings.get("qbit.category") or "")):
                        _block_row(infohash, "不符合当前策略：目标保存路径或分类已变更，请重新登记，保留记录但不发送")
                        continue
                    live_stats = {infohash: stat} if stat else {}
                    resolved = selector.resolve_candidate(
                        infohash, current.get("auth_source_id"), current.get("evidence_rev"),
                        live_stats, threshold=_min_seeders(), now=at,
                    )
                    if not resolved.get("ok"):
                        reason = str(resolved.get("error") or "来源证据不可用")
                        _block_row(infohash, f"不符合当前策略：{reason}，保留记录但不发送")
                        continue
                    fresh_row = resolved["row"]
                    evaluated = resolved["evaluated"]
                    if not evaluated.get("eligible"):
                        _block_row(infohash, f"不符合当前策略：{selector.reason_text(evaluated)}，保留记录但不发送")
                        continue
                    if not stat or not evaluated.get("sendable"):
                        reschedule(
                            infohash, seeders=seeders, leechers=leechers, completed=completed,
                            error="发送前复检未确认足够做种", now=at, checked=True,
                            seeders_known=stat is not None, expected_task=task,
                        )
                        continue
                    try:
                        qb_hashes = {str(r.get("hash") or "").lower() for r in await client.info()}
                    except Exception as exc:  # noqa: BLE001 - unknown must never fall through to add
                        qbit_error = _safe_error(f"qB 查询失败：{exc}")
                        reschedule(
                            infohash, seeders=seeders, leechers=leechers, completed=completed,
                            error=qbit_error, now=at, checked=True, seeders_known=True,
                            expected_task=task,
                        )
                        continue
                    # Re-read the same-source record after the qB await and
                    # revalidate current eligibility/size before claiming.
                    current = _get_row(infohash)
                    if not current or not _same_exact_probe_task(current, task):
                        continue
                    if not _auth_fields_valid(current):
                        _block_row(infohash, "不符合当前策略：授权缺少来源或证据版本，请重新登记，保留记录但不发送")
                        continue
                    if (str(current.get("auth_savepath") or "") != str(settings.get("qbit.savepath") or "")
                            or str(current.get("auth_category") or "") != str(settings.get("qbit.category") or "")):
                        _block_row(infohash, "不符合当前策略：目标保存路径或分类已变更，请重新登记，保留记录但不发送")
                        continue
                    resolved = selector.resolve_candidate(
                        infohash, current.get("auth_source_id"), current.get("evidence_rev"),
                        live_stats, threshold=_min_seeders(), now=at,
                    )
                    if not resolved.get("ok"):
                        reason = str(resolved.get("error") or "来源证据不可用")
                        _block_row(infohash, f"不符合当前策略：{reason}，保留记录但不发送")
                        continue
                    fresh_row = resolved["row"]
                    evaluated = resolved["evaluated"]
                    if not evaluated.get("eligible"):
                        _block_row(infohash, f"不符合当前策略：{selector.reason_text(evaluated)}，保留记录但不发送")
                        continue
                    if not stat or not evaluated.get("sendable"):
                        reschedule(
                            infohash, seeders=seeders, leechers=leechers, completed=completed,
                            error="发送前复检未确认足够做种", now=at, checked=True,
                            seeders_known=stat is not None, expected_task=task,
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
                            error=smart_ops.conflict_message(conflict, suffix="本次未提交种子"),
                            now=at, checked=True, seeders_known=True,
                            expected_task=task,
                        )
                        continue
                    expected = {field: task.get(field) for field in _EXACT_PROBE_TASK_FIELDS}
                    if not _claim(infohash, at, expected=expected):
                        continue
                    send_row = {
                        **fresh_row,
                        "auth_savepath": current.get("auth_savepath"),
                        "auth_category": current.get("auth_category"),
                    }
                    try:
                        added = await _send_one(client, send_row, settings, now=at)
                    except qbit.QbitPreSubmitError as exc:
                        safe = _safe_error(f"发送前检查失败，未提交种子：{exc}")
                        _release_pre_submit_claim(
                            infohash, error=safe, now=at,
                            seeders=seeders, leechers=leechers, completed=completed,
                            checked=True, seeders_known=stat is not None,
                        )
                        continue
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
                            _remember_sent(infohash)
                        else:
                            _mark_uncertain(infohash, safe, at)
                        continue
                    mark(infohash, "sent", error="" if added else "qB 中已存在", now=at)
                    sent += 1
                    _remember_sent(infohash)
        if work_rows and sent < MAX_SEND_PER_TICK:
            result = await _tick_work_rows(client, work_rows, at, sent, qbit_error)
            sent += int(result.get("sent") or 0)
            qbit_error = qbit_error or result.get("error")
    finally:
        if own:
            await client.close()
    LAST_ERROR = qbit_error
    return {
        "ok": not bool(qbit_error),
        "enabled": True,
        "checked": len(valid) + len(work_rows),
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
                global _RECONCILE_TICKS
                _RECONCILE_TICKS += 1
                if _RECONCILE_TICKS % 10 == 0:
                    try:
                        await reconcile_readonly()
                    except Exception as exc:  # noqa: BLE001 - 只读对账失败不影响补发循环
                        logger.warning("deferred reconcile failed: %s", _safe_error(str(exc)))
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001 - 后台循环必须活下去
                LAST_ERROR = _safe_error(str(exc))
                logger.warning("deferred loop failed: %s", LAST_ERROR)
            await _wait_for_wake(INTERVAL)
    finally:
        LOOP_ALIVE = False
