"""采集源健康快照：聚合 sources 表与 feed 运行时状态。

这个模块只负责「读」：不触发抓取、不改数据库。前端一次请求拿到所有源的
可展示状态，避免每个源各发一个请求造成额外负载。
"""

from __future__ import annotations

import json
import time
from typing import Any

from . import feed, redact, sites, sources

STATUS_LABELS = {
    "disabled": "已禁用",
    "running": "正在抓取",
    "rate_limited": "被限流或退避",
    "failed": "失败",
    "never": "尚未运行",
    "unknown": "尚无记录",
    "ok_empty": "正常但无新结果",
    "ok": "正常",
}


def _last_result(last_error: str | None, last_ok: int | None) -> str | None:
    if last_error:
        return "failed"
    if last_ok:
        return "ok"
    return None


def _recent_rate_limit_wait(last_error: str | None, last_run: int | None, now: float) -> int:
    """最近一次失败若是限流，冷却窗口内仍算「被限流」；过期后回到普通失败。"""
    if not (last_error and redact.is_rate_limit_error(last_error)):
        return 0
    if not last_run:
        return feed.RATE_LIMIT_RETRY_COOLDOWN_SEC
    return max(0, int(last_run + feed.RATE_LIMIT_RETRY_COOLDOWN_SEC - now))


def _status_for(
    *,
    enabled: bool,
    running: bool,
    backoff_remaining: int,
    last_error: str | None,
    last_run: int | None,
    last_ok: int | None,
    last_new: int | None,
    rate_limit_wait: int,
) -> str:
    if not enabled:
        return "disabled"
    if running:
        return "running"
    # JavDB 的正常刷新间隔不算「被限流」：成功抓取后等待下一轮时仍是正常状态，
    # 间隔只体现在 rate_limit_remaining 与 retry_reason 上。
    if backoff_remaining > 0 or rate_limit_wait > 0:
        return "rate_limited"
    if last_error:
        return "failed"
    if last_run is None:
        return "never"
    if last_ok is None:
        return "unknown"
    if last_new == 0:
        return "ok_empty"
    return "ok"


def snapshot(now: float | None = None) -> dict[str, Any]:
    now = time.time() if now is None else now
    worker = feed.status()
    running_id = worker.get("running_source_id")
    backoff_remaining = int(worker.get("backoff_remaining") or 0)
    javdb_interval = feed._javdb_interval()
    items: list[dict[str, Any]] = []
    counts = {key: 0 for key in STATUS_LABELS}

    for source in sources.list_sources():
        sid = int(source["id"])
        kind = source.get("kind") or "nyaa"
        enabled = bool(source.get("enabled"))
        last_run = int(source["last_run"]) if source.get("last_run") else None
        last_ok = int(source["last_ok"]) if source.get("last_ok") else None
        last_new = int(source["last_new"]) if source.get("last_new") is not None else None
        last_count = int(source["last_count"]) if source.get("last_count") is not None else None
        raw_stats = source.get("last_stats")
        try:
            parsed_stats = json.loads(raw_stats) if raw_stats else {}
        except (TypeError, ValueError):
            parsed_stats = {}
        safe_stats = {
            k: int(v) for k, v in (parsed_stats or {}).items()
            if isinstance(v, (int, float)) and not isinstance(v, bool)
        }
        raw_error = source.get("last_error")
        safe_error = redact.sanitize_error(raw_error) if raw_error else None
        running = running_id is not None and int(running_id) == sid
        jd_remaining = feed._javdb_rate_limit_remaining(source, now)
        rate_limit_wait = _recent_rate_limit_wait(raw_error, last_run, now)
        status = _status_for(
            enabled=enabled,
            running=running,
            backoff_remaining=backoff_remaining,
            last_error=raw_error,
            last_run=last_run,
            last_ok=last_ok,
            last_new=last_new,
            rate_limit_wait=rate_limit_wait,
        )
        block = feed.retry_block_reason(source, now)
        next_run_at = None
        if enabled and not running and worker.get("alive") and worker.get("next_run_at"):
            next_run_at = int(worker["next_run_at"])
            if kind == "javdb" and last_run:
                next_run_at = max(next_run_at, int(last_run + javdb_interval))
        # 源名默认取自 URL；万一 URL 里带凭据，健康面板也不能原样展示。
        raw_name = source.get("name") or f"源 #{sid}"
        safe_name = redact.sanitize_error(raw_name, limit=80)
        items.append(
            {
                "id": sid,
                "name": safe_name,
                "kind": kind,
                "kind_label": sites.KIND_LABEL.get(kind, kind),
                "enabled": enabled,
                "status": status,
                "status_label": STATUS_LABELS[status],
                "last_attempt_at": last_run,
                "last_ok_at": last_ok,
                "last_result": _last_result(raw_error, last_ok),
                "last_count": last_count,
                "last_new": last_new,
                "last_error": safe_error,
                "last_advice": redact.advice_for_error(raw_error) if raw_error else None,
                "next_run_at": next_run_at,
                "rate_limit_remaining": jd_remaining,
                "backoff_remaining": backoff_remaining if status == "rate_limited" else 0,
                "retry_allowed": bool(block.get("allowed")),
                "retry_reason": block.get("reason") or None,
                "retry_after": int(block.get("retry_after") or 0),
                "last_stats": safe_stats,
            }
        )
        counts[status] += 1

    summary = {
        "total": len(items),
        "enabled": sum(1 for item in items if item["enabled"]),
        "healthy": counts["ok"] + counts["ok_empty"],
        "attention": counts["failed"] + counts["rate_limited"] + counts["unknown"],
        "counts": counts,
    }
    return {
        "generated_at": int(now),
        "items": items,
        "summary": summary,
        "worker": {
            "alive": bool(worker.get("alive")),
            "tick_age": worker.get("tick_age"),
            "last_run": worker.get("last_run"),
            "next_run_at": worker.get("next_run_at"),
            "backoff_remaining": backoff_remaining,
            "backoff_until": worker.get("backoff_until"),
            "running_source_id": running_id,
            "running_source_name": (
                redact.sanitize_error(worker.get("running_source_name"), limit=80)
                if worker.get("running_source_name")
                else None
            ),
            "running_since": worker.get("running_since"),
            "retrying": bool(worker.get("retrying")),
            "error": worker.get("error"),
        },
    }
