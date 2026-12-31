"""采集源健康快照：聚合 sources 表与 feed 运行时状态。

这个模块只负责「读」：不触发抓取、不改数据库。前端一次请求拿到所有源的
可展示状态，避免每个源各发一个请求造成额外负载。
"""

from __future__ import annotations

import copy
import json
import threading
import time
from typing import Any

from . import collect_reasons as cr, db, feed, redact, repo, repo_list, sites, sites_javdb, sources

_CACHE: dict[str, Any] = {"at": 0.0, "data": None, "fp": None, "version": 0, "lock": threading.Lock()}
CACHE_TTL_SEC = 35.0


def _sources_fp(rows: list[dict[str, Any]]) -> str:
    """Cheap change fingerprint for source rows; avoids stale cache after edits/rounds."""
    slim = [
        {
            k: row.get(k)
            for k in ("id", "name", "kind", "url", "enabled", "params", "last_run", "last_ok",
                      "last_new", "last_count", "last_error", "last_stats",
                      "external_api", "external_origin", "external_contract", "external_auth_status",
                      "external_credential_revision", "external_connection_result",
                      "external_connection_credential_revision")
        }
        for row in rows
    ]
    slim.sort(key=lambda x: int(x.get("id") or 0))
    return json.dumps(slim, ensure_ascii=False, sort_keys=True, default=str)


def _read_source_rows() -> list[dict[str, Any]]:
    """Read source rows without the unused full-table source count.

    Fields, id ordering and enabled/kind/params parsing match sources._row so
    the snapshot sees the same source rows as the management list, minus count.
    """
    with db.session() as conn:
        rows = conn.execute("SELECT * FROM sources ORDER BY id").fetchall()
    out: list[dict[str, Any]] = []
    for row in rows:
        data = dict(row)
        data["enabled"] = bool(data.get("enabled"))
        data["kind"] = data.get("kind") or "nyaa"
        try:
            data["params"] = json.loads(data.get("params") or "{}")
        except (TypeError, ValueError):
            data["params"] = {}
        out.append(data)
    return out


def _load_sources_for_cache() -> list[dict[str, Any]] | None:
    """Cheap source-row read for cache validation (never counts torrents)."""
    try:
        return _read_source_rows()
    except Exception:  # noqa: BLE001
        return None


def _next_allowed_at(now: float, block: dict[str, Any], gate: dict[str, Any] | None,
                     worker: dict[str, Any]) -> int | None:
    """Absolute earliest retry time from authoritative backend constraints."""
    if block.get("allowed"):
        return None
    values: list[int] = []
    if gate and gate.get("until"):
        values.append(int(gate["until"]))
    if worker.get("backoff_until"):
        values.append(int(worker["backoff_until"]))
    retry_after = int(block.get("retry_after") or 0)
    if retry_after > 0:
        values.append(int(now) + retry_after)
    return max(values) if values else None


def _apply_live(base: dict[str, Any], now: float, rows: list[dict[str, Any]] | None) -> dict[str, Any]:
    """Recompute cheap scheduling/runtime fields without re-running heavy aggregation.

    Heavy counters (rounds, pending plans, translation, discovery) stay cached;
    worker state, gates, cooldowns, remaining seconds and retry permissions are
    always evaluated against the current server clock. The client never decides
    whether retry is allowed.
    """
    # Copy only the containers this function mutates; deep-copying the whole
    # snapshot on every poll was the hot-path cost.
    out = dict(base)
    out["items"] = [dict(item) for item in (base.get("items") or [])]
    out["summary"] = copy.deepcopy(base.get("summary") or {})
    worker = feed.status()
    by_id = {int(r["id"]): r for r in (rows or [])}
    running_id = worker.get("running_source_id")
    javdb_interval = feed._javdb_interval()
    javbus_interval = feed._javbus_interval()
    counts = {key: 0 for key in STATUS_LABELS}
    actual_counts: dict[str, int] = {}
    for item in out.get("items") or []:
        sid = int(item["id"])
        source = by_id.get(sid)
        if source is None:
            counts[item.get("status", "unknown")] = counts.get(item.get("status", "unknown"), 0) + 1
            actual_counts[item.get("status", "unknown")] = actual_counts.get(item.get("status", "unknown"), 0) + 1
            continue
        kind = source.get("kind") or item.get("kind") or "nyaa"
        enabled = bool(source.get("enabled"))
        last_run = int(source["last_run"]) if source.get("last_run") else None
        last_ok = int(source["last_ok"]) if source.get("last_ok") else None
        last_new = int(source["last_new"]) if source.get("last_new") is not None else None
        raw_error = source.get("last_error")
        running = running_id is not None and int(running_id) == sid
        jd_remaining = feed._javdb_rate_limit_remaining(source, now)
        jb_remaining = feed._javbus_rate_limit_remaining(source, now)
        source_remaining = jb_remaining if kind == "javbus" else jd_remaining
        rate_limit_wait = _recent_rate_limit_wait(raw_error, last_run, now)
        gate = cr.get_gate(kind, now)
        gate_reason = gate["reason"] if gate else None
        block = feed.retry_block_reason(source, now)
        safe_stats = item.get("last_stats") if isinstance(item.get("last_stats"), dict) else {}
        actual_round = (
            item.get("last_attempt_round")
            if isinstance(item.get("last_attempt_round"), dict) else None
        )
        whole_round_failed = _whole_round_failed(
            safe_stats, last_run, item.get("rounds"), actual_round
        )
        structured_reason = _attempt_stop_reason(
            safe_stats, last_run, item.get("rounds"), actual_round
        )
        actual_ok = item.get("last_attempt_ok")
        actual_stop = item.get("last_attempt_stop_reason")
        gate_cond = gate_reason if (item.get("last_attempt_at") and actual_ok is False
                                    and actual_stop == gate_reason) else None
        status = _status_for(
            enabled=enabled,
            running=running,
            last_error=raw_error,
            last_run=last_run,
            last_ok=last_ok,
            last_new=last_new,
            rate_limit_wait=rate_limit_wait,
            partial_error=bool(safe_stats.get("partial_error")) or bool(safe_stats.get("feed_partial")),
            whole_round_failed=whole_round_failed,
            gate_reason=gate_cond,
            metadata_only=bool(safe_stats.get("feed_metadata_only")),
            structured_reason=structured_reason,
        )
        item["enabled"] = enabled
        item["status"] = status
        item["status_label"] = STATUS_LABELS[status]
        item["last_recorded_run_at"] = last_run
        item["last_ok_at"] = last_ok
        item["last_success_at"] = last_ok
        item["last_count"] = int(source["last_count"]) if source.get("last_count") is not None else None
        item["last_new"] = last_new
        raw_safe = redact.sanitize_error(raw_error) if raw_error else None
        item["last_error"] = raw_safe
        text_advice = redact.advice_for_error(raw_error) if raw_error else None
        structured_conflict = bool(
            raw_error and _structured_non_auth_failure(structured_reason)
            and status == "failed" and redact.is_auth_error(raw_error)
        )
        config_advice = _javdb_config_advice(
            safe_stats, last_run, item.get("rounds"), actual_round, raw_error, structured_reason, status
        )
        item["last_advice"] = (
            config_advice
            or (_structured_failure_advice(raw_error) if structured_conflict else text_advice)
        )
        item["last_result"] = _last_result(
            raw_error, last_ok, bool(safe_stats.get("partial_error")),
            whole_round_failed=whole_round_failed,
        )
        item["last_attempt_recorded"] = _last_attempt_recorded(
            safe_stats, last_run, item.get("rounds")
        )
        item["gate"] = gate
        item["gate_reason"] = gate_reason
        item["gate_remaining"] = gate["remaining"] if gate else 0
        item["rate_limit_remaining"] = source_remaining
        item["backoff_remaining"] = rate_limit_wait if status == "rate_limited" else 0
        next_run_at = None
        if enabled and not running and worker.get("alive") and worker.get("next_run_at"):
            next_run_at = int(worker["next_run_at"])
            if kind == "javdb" and last_run:
                next_run_at = max(next_run_at, int(last_run + javdb_interval))
            if kind == "javbus" and last_run:
                next_run_at = max(next_run_at, int(last_run + javbus_interval))
            if gate:
                next_run_at = max(next_run_at, int(gate["until"]))
        next_allowed_at = _next_allowed_at(now, block, gate, worker)
        item["next_run_at"] = next_run_at
        item["next_allowed_at"] = next_allowed_at
        item["retry_allowed"] = bool(block.get("allowed"))
        item["retry_reason"] = block.get("reason") or None
        item["retry_after"] = int(block.get("retry_after") or 0)
        item["schedule"] = {
            "next_run_at": next_run_at,
            "next_allowed_at": next_allowed_at,
            "retry_allowed": bool(block.get("allowed")),
            "retry_reason": block.get("reason") or None,
            "retry_after": int(block.get("retry_after") or 0),
            "source_rate_limit_remaining": source_remaining,
            "backoff_remaining": rate_limit_wait,
            "shared_gate": gate,
            "worker_backoff_remaining": int(worker.get("backoff_remaining") or 0),
            "worker_backoff_until": worker.get("backoff_until"),
            "worker_running": running,
        }
        counts[status] = counts.get(status, 0) + 1
        actual_counts[status] = actual_counts.get(status, 0) + 1
    summary = out.get("summary") or {}
    items = out.get("items") or []
    summary["enabled"] = sum(1 for item in items if item.get("enabled"))
    summary["healthy"] = counts.get("ok", 0) + counts.get("ok_empty", 0)
    summary["attention"] = (counts.get("failed", 0) + counts.get("partial", 0)
                            + counts.get("auth", 0) + counts.get("rate_limited", 0)
                            + counts.get("unknown", 0) + counts.get("metadata_only", 0))
    summary["gated"] = sum(1 for item in items if item.get("gate"))
    summary["counts"] = counts
    quality = summary.get("quality")
    if isinstance(quality, dict):
        quality["last_actual"] = {
            "counts": actual_counts,
            "gate_blocked_sources": sum(1 for item in items if item.get("gate_blocked")),
            "note": "状态按每个来源最近一次真实尝试判定；共享闸门只影响排期与可用性，不把其他来源改写成被限流",
        }
        for key in ("configured_sources", "independent_sources"):
            block = quality.get(key)
            if isinstance(block, dict):
                block["enabled"] = summary["enabled"]
                block["healthy"] = summary["healthy"]
                block["attention"] = summary["attention"]
        groups: dict[str, dict[str, Any]] = {}
        for item in items:
            g = groups.setdefault(item["kind"], {
                "kind": item["kind"], "kind_label": item.get("kind_label"),
                "total": 0, "enabled": 0, "healthy": 0, "attention": 0,
                "gate_reason": None, "gate_label": None, "gate_remaining": 0,
                "gate_until": None, "gate_reason_label": None, "source_ids": [],
            })
            g["total"] += 1
            if item.get("enabled"):
                g["enabled"] += 1
            if item.get("status") in ("ok", "ok_empty"):
                g["healthy"] += 1
            elif item.get("status") not in ("disabled", "running"):
                g["attention"] += 1
            g["source_ids"].append(item["id"])
            gate_obj = item.get("gate")
            if gate_obj:
                g["gate_reason"] = gate_obj.get("reason")
                g["gate_label"] = gate_obj.get("label")
                g["gate_reason_label"] = cr.REASON_LABELS.get(gate_obj.get("reason"), gate_obj.get("reason"))
                g["gate_remaining"] = int(gate_obj.get("remaining") or 0)
                g["gate_until"] = gate_obj.get("until")
        quality["groups"] = list(groups.values())
        quality["shared_gates"] = [g for g in groups.values() if g.get("gate_reason")]
    out["worker"] = {
        "alive": bool(worker.get("alive")),
        "tick_age": worker.get("tick_age"),
        "last_run": worker.get("last_run"),
        "next_run_at": worker.get("next_run_at"),
        "backoff_remaining": int(worker.get("backoff_remaining") or 0),
        "backoff_until": worker.get("backoff_until"),
        "running_source_id": running_id,
        "running_source_name": (
            redact.sanitize_error(worker.get("running_source_name"), limit=80)
            if worker.get("running_source_name") else None
        ),
        "running_since": worker.get("running_since"),
        "retrying": bool(worker.get("retrying")),
        "error": worker.get("error"),
    }
    out["checked_at"] = int(now)
    return out


def _cache_view(base: dict[str, Any], at: float, now: float, rows: list[dict[str, Any]] | None, *,
                hit: bool, refresh_requested: bool, refresh_blocked: bool,
                stale: bool = False, error: str | None = None) -> dict[str, Any]:
    out = _apply_live(base, now, rows)
    age = max(0.0, now - float(at or 0.0))
    version = int(_CACHE.get("version") or 0)
    out["stale"] = stale
    out["data_as_of"] = int(base.get("generated_at") or 0)
    out["data_version"] = version
    if error:
        out["stale_error"] = error
    out["cache"] = {
        "ttl_sec": CACHE_TTL_SEC,
        "age_sec": round(age, 2),
        "ttl_remaining_sec": round(max(0.0, CACHE_TTL_SEC - age), 2),
        "hit": hit,
        "stale": stale,
        "refresh_requested": refresh_requested,
        "refresh_blocked": refresh_blocked,
        "version": version,
        "data_as_of": int(base.get("generated_at") or 0),
    }
    return out


def snapshot_cached(now: float | None = None, refresh: bool = False) -> dict[str, Any]:
    """Cached read-only diagnostic snapshot with single-flight refresh.

    refresh=True never bypasses the TTL and never triggers collection; it only
    reports that the current data version is still inside the TTL window. On a
    refresh failure the last successful snapshot is returned marked stale.
    """
    now = time.time() if now is None else now
    cached = _CACHE.get("data")
    at = float(_CACHE.get("at") or 0.0)
    rows = _load_sources_for_cache()
    age = now - at
    if cached is not None and 0 <= age < CACHE_TTL_SEC:
        fp = _sources_fp(rows) if rows is not None else _CACHE.get("fp")
        if rows is None or fp == _CACHE.get("fp"):
            return _cache_view(cached, at, now, rows, hit=True,
                               refresh_requested=refresh, refresh_blocked=refresh)
    lock = _CACHE["lock"]
    with lock:
        cached = _CACHE.get("data")
        at = float(_CACHE.get("at") or 0.0)
        age = now - at
        rows = _load_sources_for_cache()
        if cached is not None and 0 <= age < CACHE_TTL_SEC:
            fp = _sources_fp(rows) if rows is not None else _CACHE.get("fp")
            if rows is None or fp == _CACHE.get("fp"):
                return _cache_view(cached, at, now, rows, hit=True,
                                   refresh_requested=refresh, refresh_blocked=refresh)
        try:
            out = snapshot(now)
        except Exception as exc:  # noqa: BLE001
            if cached is not None:
                return _cache_view(cached, at, now, rows, hit=True,
                                   refresh_requested=refresh, refresh_blocked=False,
                                   stale=True, error=redact.sanitize_error(str(exc), limit=160))
            raise
        _CACHE["at"] = now
        _CACHE["data"] = out
        _CACHE["fp"] = _sources_fp(rows) if rows is not None else None
        _CACHE["version"] = int(_CACHE.get("version") or 0) + 1
        return _cache_view(out, now, now, rows, hit=False,
                           refresh_requested=refresh, refresh_blocked=False)


def clear_cache() -> None:
    with _CACHE["lock"]:
        _CACHE["at"] = 0.0
        _CACHE["data"] = None
        _CACHE["fp"] = None


STATUS_LABELS = {
    "disabled": "已禁用",
    "running": "正在抓取",
    "rate_limited": "被限流或退避",
    "failed": "失败",
    "partial": "部分失败",
    "auth": "登录或认证异常",
    "never": "尚未运行",
    "unknown": "尚无记录",
    "ok_empty": "正常但无新结果",
    "ok": "正常",
    "metadata_only": "仅文章元数据",
}

OUTCOME_LABELS = {
    "ok_new": "成功·有新入库",
    "ok_no_new": "成功·无新增",
    "ok_legal_empty": "成功·合法空",
    "ok_metadata": "成功·仅元数据",
    "partial": "部分成功",
    "blocked": "已停止·访问限制",
    "failed": "失败",
    "unknown": "未知",
}

RESULT_KIND_LABELS = {
    "new_versions": "有新版本",
    "new_relation": "只有新来源关系",
    "no_new": "合法但无新增",
    "legal_empty": "内容合法空",
    "metadata_only": "仅文章元数据",
    "partial": "字段不完整或冲突",
    "identity_pending": "身份待核实",
    "unknown": "尚无记录",
}


def _associated_round(stats: dict[str, Any],
                      last_run: int | None,
                      rounds: list[dict[str, Any]] | None) -> dict[str, Any] | None:
    rounds = rounds or []
    latest_round = rounds[0] if rounds else None
    if latest_round is None:
        return None
    if last_run and int(latest_round.get("at") or 0) < int(last_run):
        return None
    round_stats = latest_round.get("stats")
    if not isinstance(round_stats, dict):
        return None
    row_core = {k: v for k, v in stats.items() if k != "outcome"}
    round_core = {k: v for k, v in round_stats.items() if k != "outcome"}
    return latest_round if row_core == round_core else None


def _last_attempt_recorded(stats: dict[str, Any],
                           last_run: int | None,
                           rounds: list[dict[str, Any]] | None) -> bool | None:
    marker = stats.get("round_recorded")
    if marker in (0, 1):
        if int(marker) == 0:
            return False
        return _associated_round(stats, last_run, rounds) is not None
    if not last_run:
        return None
    return _associated_round(stats, last_run, rounds) is not None


def _legacy_list_layout_reason(stats: dict[str, Any],
                               last_run: int | None,
                               matches: dict[str, Any] | None) -> str | None:
    """Recover legacy list_layout only from unambiguous same-attempt evidence.

    Pre-atomic rows/rounds may lack stop_reason/outcome while retaining both the
    explicit list_layout counter and reasons bucket.  Only trust that shape when
    the source row has a recorded attempt time, the latest round is associated
    with the row (core equality is established by _associated_round), the round
    was not explicitly unrecorded, and row/round agree on exactly one structured
    reason (list_layout) whose positive count equals the positive counter.
    Mixed reasons, missing/invalid counters, missing/stale/conflicting rounds,
    and newer unrelated rounds all keep the existing fallback semantics.
    """
    if not last_run or matches is None:
        return None
    if stats.get("round_recorded") == 0:
        return None
    round_stats = matches.get("stats")
    if not isinstance(round_stats, dict):
        return None

    def evidence(source: dict[str, Any]) -> str | None:
        reasons = source.get("reasons")
        if not isinstance(reasons, dict):
            return None
        valid: dict[str, int] = {}
        for code, count in reasons.items():
            if code not in cr.REASONS:
                continue
            if isinstance(count, bool) or not isinstance(count, int) or count <= 0:
                return None
            valid[code] = count
        if set(valid) != {"list_layout"}:
            return None
        count = valid["list_layout"]
        counter = source.get("list_layout")
        if isinstance(counter, bool) or not isinstance(counter, int) or counter <= 0:
            return None
        if counter != count:
            return None
        # Any other positive reason-named counter is conflicting structured
        # evidence; a real zero counter carries no reason.
        for other in ("identity_mismatch", "detail_structure_unknown", "detail_permission_denied"):
            value = source.get(other)
            if value is not None and (isinstance(value, bool) or not isinstance(value, int) or value != 0):
                return None
        return "list_layout"

    if evidence(stats) != "list_layout" or evidence(round_stats) != "list_layout":
        return None
    return "list_layout"


def _attempt_stop_reason(stats: dict[str, Any],
                         last_run: int | None,
                         rounds: list[dict[str, Any]] | None,
                         actual_round: dict[str, Any] | None) -> str | None:
    """Structured stop reason for the current attempt, if recorded.

    Row stats are authoritative; an associated round is used only when its safe
    stats match the row core (minus outcome), matching _whole_round_failed.
    Legacy list_layout rows without stop_reason/outcome use only unambiguous
    same-attempt counter+reasons evidence; no recent-history/dominant inference.
    """
    reason = stats.get("stop_reason")
    if isinstance(reason, str) and reason in cr.REASONS:
        return reason
    matches = _associated_round(stats, last_run, rounds)
    if matches is not None:
        reason = matches.get("stop_reason")
        if isinstance(reason, str) and reason in cr.REASONS:
            return reason
    legacy_layout = _legacy_list_layout_reason(stats, last_run, matches)
    if legacy_layout:
        return legacy_layout
    rounds = rounds or []
    latest_round = rounds[0] if rounds else None
    if not last_run and latest_round is not None and actual_round is not None:
        if (latest_round.get("id") == actual_round.get("id")
                and latest_round.get("outcome") == "failed"):
            reason = latest_round.get("stop_reason")
            if isinstance(reason, str) and reason in cr.REASONS:
                return reason
    return None


_AUTH_STATUS_REASONS = frozenset({
    "auth_fail", "detail_permission_denied", "authorization_revoked",
})
_STRUCTURE_HINTS = ("parse", "structure", "schema", "解析", "结构", "unsupported", "布局")


def _structured_non_auth_failure(reason: str | None) -> bool:
    return bool(reason) and reason not in _AUTH_STATUS_REASONS


def _structured_failure_advice(raw_error: str | None) -> str:
    text = (raw_error or "").lower()
    if any(hint in text for hint in _STRUCTURE_HINTS):
        return "来源页面结构可能已变化：检查来源配置与解析结果，先不要反复重试。"
    return "查看最近一次失败原因，确认来源可用后再重试。"


def _javdb_config_advice(
    stats: dict[str, Any],
    last_run: int | None,
    rounds: list[dict[str, Any]] | None,
    actual_round: dict[str, Any] | None,
    raw_error: str | None,
    structured_reason: str | None,
    status: str,
) -> str | None:
    """Fixed JavDB pages/max_details config advice only on exact same-attempt evidence."""
    if status != "failed" or structured_reason != "unknown_result" or not raw_error:
        return None
    advice = sites_javdb.JAVDB_CONFIG_ADVICE_BY_MESSAGE.get(raw_error)
    if advice is None:
        return None
    stage = stats.get("stop_stage")
    if stage is None:
        matches = _associated_round(stats, last_run, rounds)
        if matches is not None:
            stage = matches.get("stop_stage")
    if stage is None and not last_run and actual_round is not None:
        latest_round = (rounds or [None])[0]
        if (latest_round is not None
                and latest_round.get("id") == actual_round.get("id")
                and latest_round.get("outcome") == "failed"):
            stage = latest_round.get("stop_stage")
    return advice if stage == "config" else None


def _whole_round_failed(
    stats: dict[str, Any],
    last_run: int | None,
    rounds: list[dict[str, Any]] | None,
    actual_round: dict[str, Any] | None,
) -> bool:
    """Whether the current source row has explicit whole-round failure evidence.

    Atomic writer rows carry explicit outcome + round_recorded; legacy rows are
    associated only when the newest round is fresh and its safe stats equal the
    source row's safe stats after removing "outcome". If that invariant does not
    hold (missing/stale/conflicting round), preserve the source row.
    """
    row_outcome = stats.get("outcome")
    if (
        isinstance(row_outcome, str)
        and row_outcome in sources.ROUND_OUTCOMES
        and row_outcome != "unknown"
    ):
        return row_outcome == "failed"

    matches = _associated_round(stats, last_run, rounds)
    if matches is not None:
        outcome = matches.get("outcome")
        if outcome in sources.ROUND_OUTCOMES and outcome != "unknown":
            return outcome == "failed"

    # last_run=None/0 has no recorded row attempt time. Only when the newest
    # inserted round itself is the latest real (non-gate-blocked) failed round
    # is there explicit, non-conflicting failure evidence; a newer gate record
    # or any mismatched stats keeps the source-row semantics.
    rounds = rounds or []
    latest_round = rounds[0] if rounds else None
    if not last_run and latest_round is not None and actual_round is not None:
        if (
            latest_round.get("id") == actual_round.get("id")
            and latest_round.get("outcome") == "failed"
        ):
            return True
    return False


def _result_kind(stats: dict[str, int], *, last_error: str | None, last_new: int | None,
                 last_count: int | None, whole_round_failed: bool = False) -> str:
    if int(stats.get("feed_metadata_only") or 0):
        return "metadata_only"
    if not whole_round_failed and (
        int(stats.get("feed_partial") or 0) or (last_error and stats.get("partial_error"))
    ):
        return "partial"
    if int(stats.get("feed_ok_empty") or 0):
        return "legal_empty"
    if int(stats.get("identity_mismatch") or 0) or int(stats.get("identity_unreadable") or 0):
        return "identity_pending"
    if int(stats.get("ingest_new_hashes") or 0) > 0:
        return "new_versions"
    if int(stats.get("ingest_new_relations") or 0) > 0 and int(stats.get("ingest_new_hashes") or 0) == 0:
        return "new_relation"
    if last_new is not None and last_new == 0 and (last_count or 0) > 0:
        return "no_new"
    return "unknown"


def _last_result(last_error: str | None, last_ok: int | None, partial_error: bool = False,
                 whole_round_failed: bool = False) -> str | None:
    if whole_round_failed:
        return "failed"
    if last_error and partial_error:
        return "partial"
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
    last_error: str | None,
    last_run: int | None,
    last_ok: int | None,
    last_new: int | None,
    rate_limit_wait: int,
    partial_error: bool = False,
    whole_round_failed: bool = False,
    gate_reason: str | None = None,
    metadata_only: bool = False,
    structured_reason: str | None = None,
) -> str:
    if not enabled:
        return "disabled"
    if running:
        return "running"
    if metadata_only:
        return "metadata_only"
    if gate_reason:
        return "rate_limited" if gate_reason == "rate_limited" else "auth"
    # 只按来源自己的最近结果判定；后台循环的全局退避与同站共享闸门只影响排期，
    # 由 worker / gate 单独展示，不改写每个来源的实际状态。
    if rate_limit_wait > 0:
        return "rate_limited"
    if not whole_round_failed and last_error and partial_error:
        return "partial"
    if structured_reason in _AUTH_STATUS_REASONS:
        return "auth"
    if _structured_non_auth_failure(structured_reason) and (whole_round_failed or last_error):
        return "failed"
    if last_error and redact.is_auth_error(last_error):
        return "auth"
    if whole_round_failed or last_error:
        return "failed"
    if last_run is None:
        return "never"
    if last_ok is None:
        return "unknown"
    if last_new == 0:
        return "ok_empty"
    return "ok"


def _safe_stats(raw: Any) -> dict[str, Any]:
    """Whitelisted counters plus outcome/stop/reason enums; never raw text."""
    if isinstance(raw, str):
        try:
            raw = json.loads(raw) if raw else {}
        except (TypeError, ValueError):
            raw = {}
    if not isinstance(raw, dict):
        return {}
    out: dict[str, Any] = {}
    for k, v in raw.items():
        if k in sources._STAT_KEYS and isinstance(v, (int, float)) and not isinstance(v, bool):
            out[k] = int(v)
        elif k == "outcome" and isinstance(v, str) and v in sources.ROUND_OUTCOMES:
            out[k] = v
        elif k == "stop_reason" and isinstance(v, str) and v in cr.REASONS:
            out[k] = v
        elif k == "stop_stage" and isinstance(v, str) and v in cr.STAGES:
            out[k] = v
        elif k == "reasons" and isinstance(v, dict):
            bucket = {
                code: int(n) for code, n in v.items()
                if code in cr.REASONS and isinstance(n, (int, float)) and not isinstance(n, bool) and n > 0
            }
            if bucket:
                out[k] = bucket
    return out


RECORD_KIND_LABELS = {
    "actual": "实际尝试",
    "gate_blocked": "未尝试·闸门拦截",
    "unknown": "未知（旧记录缺少结果分类）",
}


def _round_public(row: Any) -> dict[str, Any]:
    stats = _safe_stats(row["stats"])
    has_outcome = isinstance(stats.get("outcome"), str) and stats.get("outcome") in sources.ROUND_OUTCOMES
    outcome = str(stats.get("outcome")) if has_outcome else "unknown"
    gate_blocked = bool(int(stats.get("gate_blocked") or 0))
    record_kind = "gate_blocked" if gate_blocked else ("actual" if has_outcome else "unknown")
    stop_reason = stats.get("stop_reason")
    stop_stage = stats.get("stop_stage")
    return {
        "id": int(row["id"]) if row["id"] is not None else None,
        "at": int(row["at"]),
        "ok": bool(row["ok"]),
        "outcome": outcome,
        "outcome_label": OUTCOME_LABELS.get(outcome, outcome),
        "record_kind": record_kind,
        "record_kind_label": RECORD_KIND_LABELS[record_kind],
        "gate_blocked": gate_blocked,
        "legacy": not has_outcome,
        "stop_reason": stop_reason,
        "stop_reason_label": cr.REASON_LABELS.get(stop_reason, stop_reason) if stop_reason else None,
        "stop_stage": stop_stage,
        "stop_stage_label": cr.STAGE_LABELS.get(stop_stage, stop_stage) if stop_stage else None,
        "reasons": cr.reasons_list(stats),
        "stats": stats,
    }


def _round_brief(round_public: dict[str, Any] | None) -> dict[str, Any] | None:
    if not round_public:
        return None
    return {k: round_public.get(k) for k in (
        "id", "at", "ok", "outcome", "outcome_label", "record_kind", "record_kind_label",
        "gate_blocked", "legacy", "stop_reason", "stop_reason_label", "stop_stage",
        "stop_stage_label", "reasons",
    )}


def _stat(stats: dict[str, int], *keys: str) -> int | None:
    """First present counter, preserving a real zero and missing-as-None."""
    for key in keys:
        if key in stats:
            return int(stats[key])
    return None


def _coverage(stats: dict[str, int], kind: str = "javdb") -> dict[str, Any]:
    """Recent-round counters for one source (never a success rate).

    works_scanned is a list-scan count while details_committed counts detail
    states committed in that round; different units have no same-basis
    denominator, so the ratio is deliberately not computed. Missing counters
    stay None; a real 0 stays 0. Realtime pending backlog is added separately
    from detail_pending.
    """
    scanned = _stat(stats, "works_scanned", "works_unique")
    attempted = _stat(stats, "details_attempted", "detail_requests")
    # Older rounds initialized details_committed=0 before writing the real
    # detail_state_committed; prefer the truthful legacy key when both exist.
    persisted = _stat(stats, "detail_state_committed", "details_committed")
    if kind == "javbus":
        scanned = _stat(stats, "javbus_movies")
        ok = _stat(stats, "javbus_details_ok")
        failed = _stat(stats, "javbus_details_failed")
        attempted = (ok + failed) if ok is not None and failed is not None else None
        persisted = _stat(stats, "javbus_items")
    round_pending = _stat(stats, "pending_total")
    # Keep the legacy field for old clients, but no same-basis ratio exists.
    ratio = None
    return {
        "applicable": kind == "javdb",
        "scanned": scanned,
        "attempted": attempted,
        "persisted": persisted,
        "coverage_pct": ratio,
        "round_pending": round_pending,
        "round_pending_oldest_at": _stat(stats, "pending_oldest_at") or None,
        "out_of_range": _stat(stats, "out_of_range"),
        "unknown_size": _stat(stats, "unknown_size"),
        "unknown_time": _stat(stats, "unknown_time"),
        "versions_new": _stat(stats, "versions_new"),
        "versions_updated": _stat(stats, "versions_updated"),
        "known": {
            "scanned": scanned is not None,
            "attempted": attempted is not None,
            "persisted": persisted is not None,
        },
        # Version-level evidence quality counters (v2026-12-17m). Missing in old
        # rounds stays None ("尚无记录"), never a fake zero.
        "evidence": {
            "quality_unknown": _stat(stats, "quality_unknown"),
            "quality_conflict": _stat(stats, "quality_conflict"),
            "size_conflict": _stat(stats, "size_conflict"),
            "time_conflict": _stat(stats, "time_conflict"),
            "time_trusted": _stat(stats, "time_trusted"),
            "duplicate_conflict": _stat(stats, "duplicate_conflict"),
            "truncated": _stat(stats, "anchors_truncated"),
            "unknown_size": _stat(stats, "unknown_size"),
            "unknown_time": _stat(stats, "unknown_time"),
            "detail_structure_unknown": _stat(stats, "detail_structure_unknown"),
            "detail_permission_denied": _stat(stats, "detail_permission_denied"),
            "identity_matched": _stat(stats, "identity_matched"),
            "identity_mismatched": _stat(stats, "identity_mismatched"),
            "identity_unreadable": _stat(stats, "identity_unreadable"),
            "identity_evidence_panel_label": _stat(stats, "identity_evidence_panel_label"),
            "identity_evidence_title_prefix": _stat(stats, "identity_evidence_title_prefix"),
            "identity_evidence_canonical": _stat(stats, "identity_evidence_canonical"),
            "identity_evidence_structured_attribute": _stat(stats, "identity_evidence_structured_attribute"),
            "rating_saved": _stat(stats, "rating_saved"),
            "rating_schema_changed": _stat(stats, "rating_schema_changed"),
            "rating_unknown_votes": _stat(stats, "rating_unknown_votes"),
        },
        "external": {
            "applicable": kind == "javbus",
            "lists": _stat(stats, "javbus_lists"),
            "movies": _stat(stats, "javbus_movies"),
            "details_ok": _stat(stats, "javbus_details_ok"),
            "details_failed": _stat(stats, "javbus_details_failed"),
            "versions_blocked": _stat(stats, "javbus_versions_blocked"),
            "magnets": _stat(stats, "javbus_magnets"),
            "magnets_rejected": _stat(stats, "javbus_magnets_rejected"),
            "magnets_duplicate": _stat(stats, "javbus_magnets_duplicate"),
            "items": _stat(stats, "javbus_items"),
            "pages_read": _stat(stats, "javbus_pages_read"),
            "movies_rejected": _stat(stats, "javbus_movies_rejected"),
            "details_attempted": _stat(stats, "javbus_details_attempted"),
            "magnets_failed": _stat(stats, "javbus_magnets_failed"),
            "magnets_too_many": _stat(stats, "javbus_magnets_too_many"),
            "response_too_large": _stat(stats, "javbus_response_too_large"),
            "timeouts": _stat(stats, "javbus_timeouts"),
            "seeders_unknown": _stat(stats, "javbus_seeders_unknown"),
            "cursor_hit": _stat(stats, "javbus_cursor_hit"),
            "cursor_reset": _stat(stats, "javbus_cursor_reset"),
            "cursor_wrapped": _stat(stats, "javbus_cursor_wrapped"),
            "cursor_realigned": _stat(stats, "javbus_cursor_realigned"),
            "cursor_anchor_miss": _stat(stats, "javbus_cursor_anchor_miss"),
            "cursor_save_failed": _stat(stats, "javbus_cursor_save_failed"),
            "magnet_realigned": _stat(stats, "javbus_magnet_realigned"),
            "magnet_anchor_miss": _stat(stats, "javbus_magnet_anchor_miss"),
            "magnet_cursor_reset": _stat(stats, "javbus_magnet_cursor_reset"),
            "work_backoff": _stat(stats, "javbus_work_backoff"),
            "backoff_skips": _stat(stats, "javbus_backoff_skips"),
            "recheck_rotations": _stat(stats, "javbus_recheck_rotations"),
            "size_text_ok": _stat(stats, "javbus_size_text_ok"),
            "size_text_invalid": _stat(stats, "javbus_size_text_invalid"),
            "size_missing": _stat(stats, "javbus_size_missing"),
            "size_number_invalid": _stat(stats, "javbus_size_number_invalid"),
            "size_consistent": _stat(stats, "javbus_size_consistent"),
            "size_mismatch": _stat(stats, "javbus_size_mismatch"),
            "size_text_only": _stat(stats, "javbus_size_text_only"),
            "size_number_only": _stat(stats, "javbus_size_number_only"),
            "size_unknown": _stat(stats, "javbus_size_unknown"),
            "time_ok": _stat(stats, "javbus_time_ok"),
            "time_unknown": _stat(stats, "javbus_time_unknown"),
            "time_invalid": _stat(stats, "javbus_time_invalid"),
            "time_day": _stat(stats, "javbus_time_day"),
            "time_minute": _stat(stats, "javbus_time_minute"),
            "time_second": _stat(stats, "javbus_time_second"),
            "date_ok": _stat(stats, "javbus_date_ok"),
            "date_unknown": _stat(stats, "javbus_date_unknown"),
            "date_invalid": _stat(stats, "javbus_date_invalid"),
            "meta_ok": _stat(stats, "javbus_meta_ok"),
            "meta_invalid": _stat(stats, "javbus_meta_invalid"),
            "meta_missing": _stat(stats, "javbus_meta_missing"),
            "meta_legacy": _stat(stats, "javbus_meta_legacy"),
        },
        "parser": {
            "entries_seen": _stat(stats, "feed_entries_seen"),
            "items_kept": _stat(stats, "feed_items_kept"),
            "items_dropped": _stat(stats, "feed_items_dropped"),
            "cross_page_overlap": _stat(stats, "feed_cross_page_overlap"),
            "seeders_provided": _stat(stats, "feed_seeders_provided"),
            "seeders_zero": _stat(stats, "feed_seeders_zero"),
            "seeders_missing": _stat(stats, "feed_seeders_missing"),
            "seeders_conflict": _stat(stats, "feed_seeders_conflict"),
            "seeders_attr": _stat(stats, "feed_seeders_attr"),
            "seeders_field": _stat(stats, "feed_seeders_field"),
            "seeders_description": _stat(stats, "feed_seeders_description"),
            "time_source_published": _stat(stats, "feed_time_source_published"),
            "time_article_only": _stat(stats, "feed_time_article_only"),
            "time_both": _stat(stats, "feed_time_both"),
            "time_unknown": _stat(stats, "feed_time_unknown"),
            "time_exact_midnight": _stat(stats, "feed_time_exact_midnight"),
        },
    }


def _pending_by_source() -> tuple[dict[int, dict[str, Any]], bool]:
    """One bounded aggregate query for the realtime pending recheck backlog."""
    try:
        with db.session() as conn:
            rows = conn.execute(
                """SELECT source_id, COUNT(*) AS c, MIN(first_seen_at) AS oldest_at,
                          SUM(CASE WHEN last_attempt_at IS NOT NULL THEN 1 ELSE 0 END) AS attempted
                     FROM detail_pending GROUP BY source_id"""
            ).fetchall()
    except Exception:  # noqa: BLE001 - old DB or read-only failure: unknown, not fake zero
        return {}, False
    return {
        int(row["source_id"]): {
            "pending": int(row["c"] or 0),
            "oldest_at": int(row["oldest_at"]) if row["oldest_at"] else None,
            "attempted": int(row["attempted"] or 0),
        }
        for row in rows
    }, True


DIAGNOSIS_LABELS = {
    "normal_empty": "正常但无新结果",
    "reachable_no_parsable": "可达但未解析出可入库条目",
    "permission_rate_limit": "权限或限流受限",
    "structure_adaptation": "来源结构需适配",
    "insufficient_data": "证据不足",
    "new_results": "有新结果",
    "running": "正在抓取",
    "disabled": "已禁用",
}


def _diagnosis_group(status: str, result_kind: str, raw_error: str | None, advice: str | None) -> tuple[str, str]:
    if status == "disabled":
        return "disabled", "在「设置 → 来源配置」启用后再检查；已禁用的来源不参与调度。"
    if status == "running":
        return "running", "本轮尚未结束，等结果出来再判断。"
    if status in ("rate_limited", "auth"):
        return "permission_rate_limit", advice or "等退避结束后再试；不要连续手动检查。"
    if status == "failed":
        text = (raw_error or "").lower()
        if any(hint in text for hint in _STRUCTURE_HINTS):
            return "structure_adaptation", "来源页面结构可能已变化：检查来源配置与解析结果，先不要反复重试。"
        if "403" in text or "401" in text or "permission" in text or "权限" in text:
            return "permission_rate_limit", advice or "检查来源权限或登录态，不要连续手动重试。"
        return "insufficient_data", advice or "查看最近一次失败原因，确认来源可用后再重试。"
    if status == "never" or status == "unknown":
        return "insufficient_data", "尚无可用证据；可执行一次立即检查，或等待下一轮调度。"
    if status == "partial":
        return "structure_adaptation", "本轮只有部分条目入库：检查字段完整性或来源结构。"
    if result_kind in ("metadata_only", "identity_pending", "partial"):
        return "reachable_no_parsable", "来源可达但未产生可入库版本：检查内容过滤、标题语言或来源结构。"
    if result_kind in ("new_versions", "new_relation"):
        return "new_results", "有新增入库；到「新发现」查看具体版本或来源关系。"
    if result_kind in ("no_new", "legal_empty") or status == "ok_empty":
        return "normal_empty", "来源正常，本轮没有新增；无需操作。"
    if status == "ok":
        return "new_results", "来源正常。"
    return "insufficient_data", "证据不足，暂不做判断。"


def _consecutive_failures(rounds: list[dict[str, Any]]) -> int | None:
    if not rounds:
        return None
    count = 0
    for item in rounds:
        if item.get("ok"):
            break
        count += 1
    return count


def _recent_rounds(source_id: int, limit: int = 5) -> list[dict[str, Any]]:
    try:
        with db.session() as conn:
            rows = conn.execute(
                "SELECT id, at, ok, stats FROM source_rounds WHERE source_id=? ORDER BY id DESC LIMIT ?",
                (source_id, limit),
            ).fetchall()
    except Exception:  # noqa: BLE001 - history is optional for the health panel
        return []
    return [_round_public(row) for row in rows]


_GATE_SQL = ("CASE WHEN json_valid(stats) THEN "
             "COALESCE(json_extract(stats, '$.gate_blocked'), 0) ELSE 0 END")


def _recent_rounds_many(source_ids: list[int], limit: int = 5) -> dict[int, list[dict[str, Any]]]:
    """SQL-bounded latest N rows per source (window function, no fetch-all)."""
    ids = [int(x) for x in dict.fromkeys(source_ids)]
    out: dict[int, list[dict[str, Any]]] = {sid: [] for sid in ids}
    if not ids:
        return out
    marks = ",".join("?" * len(ids))
    try:
        with db.session() as conn:
            rows = conn.execute(
                f"SELECT source_id, id, at, ok, stats FROM ("
                f"  SELECT source_id, id, at, ok, stats, "
                f"         ROW_NUMBER() OVER (PARTITION BY source_id ORDER BY id DESC) AS rn "
                f"  FROM source_rounds WHERE source_id IN ({marks})"
                f") WHERE rn <= ? ORDER BY source_id, id DESC",
                (*ids, int(limit)),
            ).fetchall()
    except Exception:  # noqa: BLE001
        return out
    for row in rows:
        sid = int(row["source_id"])
        bucket = out.get(sid)
        if bucket is not None:
            bucket.append(_round_public(row))
    return out


def _actual_rounds_many(source_ids: list[int]) -> dict[int, dict[str, Any]]:
    """Latest non-gate-blocked round per source, independent of the display limit."""
    ids = [int(x) for x in dict.fromkeys(source_ids)]
    out: dict[int, dict[str, Any]] = {}
    if not ids:
        return out
    marks = ",".join("?" * len(ids))
    try:
        with db.session() as conn:
            rows = conn.execute(
                f"SELECT source_id, id, at, ok, stats FROM ("
                f"  SELECT source_id, id, at, ok, stats, "
                f"         ROW_NUMBER() OVER (PARTITION BY source_id ORDER BY id DESC) AS rn "
                f"  FROM source_rounds WHERE source_id IN ({marks}) "
                f"    AND NOT (CASE WHEN json_valid(stats) THEN "
                f"      COALESCE(json_extract(stats, '$.gate_blocked'), 0) ELSE 0 END <> 0)"
                f") WHERE rn = 1",
                ids,
            ).fetchall()
    except Exception:  # noqa: BLE001
        return out
    for row in rows:
        out[int(row["source_id"])] = _round_public(row)
    return out


def rounds_for_source(source_id: int, limit: int = 20, offset: int = 0) -> dict[str, Any]:
    """Read-only paged round evidence for one source, newest first."""
    limit = max(1, min(int(limit or 20), 50))
    offset = max(0, int(offset or 0))
    with db.session() as conn:
        total = conn.execute(
            "SELECT COUNT(*) AS c FROM source_rounds WHERE source_id=?", (int(source_id),)
        ).fetchone()
        rows = conn.execute(
            "SELECT id, at, ok, stats FROM source_rounds WHERE source_id=? ORDER BY id DESC LIMIT ? OFFSET ?",
            (int(source_id), limit, offset),
        ).fetchall()
    return {
        "source_id": int(source_id),
        "total": int(total["c"] or 0) if total is not None else 0,
        "limit": limit,
        "offset": offset,
        "items": [_round_public(row) for row in rows],
    }


def round_detail(round_id: int) -> dict[str, Any] | None:
    """Return None only for an absent round; propagate database read errors."""
    if not -(1 << 63) <= round_id < (1 << 63):  # SQLite INTEGER PRIMARY KEY range
        return None
    with db.session() as conn:
        row = conn.execute(
            "SELECT id, source_id, at, ok, stats FROM source_rounds WHERE id=?",
            (round_id,),
        ).fetchone()
    if row is None:
        return None
    out = _round_public(row)
    out["source_id"] = int(row["source_id"])
    return out


def snapshot(now: float | None = None) -> dict[str, Any]:
    now = time.time() if now is None else now
    worker = feed.status()
    running_id = worker.get("running_source_id")
    backoff_remaining = int(worker.get("backoff_remaining") or 0)
    javdb_interval = feed._javdb_interval()
    javbus_interval = feed._javbus_interval()
    try:
        from . import external_api
        formal_by_id = {int(x["id"]): x for x in external_api._formal_public_list()}
    except Exception:  # noqa: BLE001
        formal_by_id = {}
    items: list[dict[str, Any]] = []
    counts = {key: 0 for key in STATUS_LABELS}
    result_counts = {key: 0 for key in RESULT_KIND_LABELS}
    pending_by_source, pending_known = _pending_by_source()
    source_rows = _read_source_rows()
    try:
        tr_stats_by_source = repo.source_translation_stats_many(
            int(source["id"]) for source in source_rows
        )
    except Exception:  # noqa: BLE001 - old DB/read failure stays unknown
        tr_stats_by_source = {}

    source_ids = [int(src["id"]) for src in source_rows]
    rounds_by_source = _recent_rounds_many(source_ids)
    actual_rounds_by_source = _actual_rounds_many(source_ids)
    for source in source_rows:
        sid = int(source["id"])
        kind = source.get("kind") or "nyaa"
        enabled = bool(source.get("enabled"))
        last_run = int(source["last_run"]) if source.get("last_run") else None
        last_ok = int(source["last_ok"]) if source.get("last_ok") else None
        last_new = int(source["last_new"]) if source.get("last_new") is not None else None
        last_count = int(source["last_count"]) if source.get("last_count") is not None else None
        safe_stats = _safe_stats(source.get("last_stats"))
        coverage = _coverage(safe_stats, kind)
        pending_row = pending_by_source.get(sid) or {"pending": 0, "oldest_at": None, "attempted": 0}
        coverage["deferred"] = int(pending_row["pending"]) if pending_known else None
        coverage["pending_oldest_at"] = pending_row["oldest_at"] if pending_known else None
        coverage["physical_oldest_at"] = pending_row["oldest_at"] if pending_known else None
        coverage["pending_attempted"] = int(pending_row["attempted"]) if pending_known else None
        # JavDB only: classified detail plan (unattempted/changed/due/incomplete/
        # unknown/covered + cooldown/actionable/age). Missing evidence => None.
        if kind == "javdb" and pending_known:
            try:
                coverage["plan"] = sites.javdb_pending_stats(sid, int(now))
            except Exception:  # noqa: BLE001
                coverage["plan"] = None
        else:
            coverage["plan"] = None
        rounds = rounds_by_source.get(sid) or []
        actual_round = actual_rounds_by_source.get(sid)
        whole_round_failed = _whole_round_failed(safe_stats, last_run, rounds, actual_round)
        structured_reason = _attempt_stop_reason(safe_stats, last_run, rounds, actual_round)
        last_attempt_at = (actual_round["at"] if actual_round
                           else (last_run if not rounds else None))
        gate_blocked_now = bool(rounds and int((rounds[0].get("stats") or {}).get("gate_blocked") or 0))
        gate_blocked_at = rounds[0]["at"] if gate_blocked_now else None
        raw_error = source.get("last_error")
        safe_error = redact.sanitize_error(raw_error) if raw_error else None
        running = running_id is not None and int(running_id) == sid
        jd_remaining = feed._javdb_rate_limit_remaining(source, now)
        jb_remaining = feed._javbus_rate_limit_remaining(source, now)
        source_remaining = jb_remaining if kind == "javbus" else jd_remaining
        rate_limit_wait = _recent_rate_limit_wait(raw_error, last_run, now)
        gate = cr.get_gate(kind, now)
        gate_reason = gate["reason"] if gate else None
        result_kind = _result_kind(
            safe_stats, last_error=raw_error, last_new=last_new, last_count=last_count,
            whole_round_failed=whole_round_failed,
        )
        status = _status_for(
            enabled=enabled,
            running=running,
            last_error=raw_error,
            last_run=last_run,
            last_ok=last_ok,
            last_new=last_new,
            rate_limit_wait=rate_limit_wait,
            partial_error=bool(safe_stats.get("partial_error")) or bool(safe_stats.get("feed_partial")),
            whole_round_failed=whole_round_failed,
            gate_reason=gate_reason if (actual_round and not actual_round.get("ok")
                                        and actual_round.get("stop_reason") == gate_reason) else None,
            metadata_only=bool(safe_stats.get("feed_metadata_only")),
            structured_reason=structured_reason,
        )
        block = feed.retry_block_reason(source, now)
        next_run_at = None
        if enabled and not running and worker.get("alive") and worker.get("next_run_at"):
            next_run_at = int(worker["next_run_at"])
            if kind == "javdb" and last_run:
                next_run_at = max(next_run_at, int(last_run + javdb_interval))
            if kind == "javbus" and last_run:
                next_run_at = max(next_run_at, int(last_run + javbus_interval))
            if gate:
                next_run_at = max(next_run_at, int(gate["until"]))
        # 源名默认取自 URL；万一 URL 里带凭据，健康面板也不能原样展示。
        raw_name = source.get("name") or f"源 #{sid}"
        safe_name = redact.sanitize_error(raw_name, limit=80)
        src_params = source.get("params") if isinstance(source.get("params"), dict) else {}
        title_language = str(src_params.get("title_language") or "zh").lower()
        title_pref = "original" if title_language == "original" else "zh"
        translation: dict[str, Any] = {
            "preference": title_pref,
            "preference_label": "中文优先" if title_pref == "zh" else "原文",
            "explicit": bool(src_params.get("title_language_explicit")),
            "counts": None,
        }
        translation["counts"] = tr_stats_by_source.get(sid)
        text_advice = redact.advice_for_error(raw_error) if raw_error else None
        structured_conflict = bool(
            raw_error and _structured_non_auth_failure(structured_reason)
            and status == "failed" and redact.is_auth_error(raw_error)
        )
        config_advice = _javdb_config_advice(
            safe_stats, last_run, rounds, actual_round, raw_error, structured_reason, status
        )
        diagnosis_group, diagnosis_advice = _diagnosis_group(
            status, result_kind, raw_error,
            config_advice or (None if structured_conflict else text_advice),
        )
        last_advice = config_advice or (diagnosis_advice if structured_conflict else text_advice)
        latest_round = rounds[0] if rounds else None
        failure_evidenced = bool(
            latest_round and (latest_round.get("stop_reason") or latest_round.get("reasons"))
        )
        if not latest_round or latest_round.get("ok"):
            evidence_quality = "not_applicable"
        elif failure_evidenced:
            evidence_quality = "recorded"
        else:
            evidence_quality = "missing"
        next_allowed_at = _next_allowed_at(now, block, gate, worker)
        actual_round_brief = _round_brief(actual_round)
        items.append(
            {
                "id": sid,
                "name": safe_name,
                "kind": kind,
                "kind_label": sites.KIND_LABEL.get(kind, kind),
                "enabled": enabled,
                "status": status,
                "status_label": STATUS_LABELS[status],
                "result_kind": result_kind,
                "result_kind_label": RESULT_KIND_LABELS.get(result_kind, result_kind),
                "last_attempt_at": last_attempt_at,
                "last_attempt_round": actual_round_brief,
                "last_attempt_ok": (bool(actual_round["ok"]) if actual_round else None),
                "last_attempt_stop_reason": (actual_round.get("stop_reason") if actual_round else None),
                "last_success_at": last_ok,
                "last_recorded_run_at": last_run,
                "gate_blocked": gate_blocked_now,
                "gate_blocked_at": gate_blocked_at,
                "latest_record_kind": (rounds[0].get("record_kind") if rounds else None),
                "latest_record_kind_label": (rounds[0].get("record_kind_label") if rounds else None),
                "last_ok_at": last_ok,
                "last_result": _last_result(
                    raw_error, last_ok, bool(safe_stats.get("partial_error")),
                    whole_round_failed=whole_round_failed,
                ),
                "last_attempt_recorded": _last_attempt_recorded(
                    safe_stats, last_run, rounds
                ),
                "last_count": last_count,
                "last_new": last_new,
                "last_error": safe_error,
                "last_advice": last_advice,
                "next_run_at": next_run_at,
                "rate_limit_remaining": source_remaining,
                "backoff_remaining": rate_limit_wait if status == "rate_limited" else 0,
                "retry_allowed": bool(block.get("allowed")),
                "retry_reason": block.get("reason") or None,
                "retry_after": int(block.get("retry_after") or 0),
                "last_stats": safe_stats,
                "formal": formal_by_id.get(sid),
                "coverage": coverage,
                "rounds": rounds,
                "latest_round": rounds[0] if rounds else None,
                "latest_round_id": rounds[0]["id"] if rounds else None,
                "last_valid_commit_at": last_ok,
                "next_allowed_at": next_allowed_at,
                "schedule": {
                    "next_run_at": next_run_at,
                    "next_allowed_at": next_allowed_at,
                    "retry_allowed": bool(block.get("allowed")),
                    "retry_reason": block.get("reason") or None,
                    "retry_after": int(block.get("retry_after") or 0),
                    "source_rate_limit_remaining": source_remaining,
                    "backoff_remaining": rate_limit_wait,
                    "shared_gate": gate,
                    "worker_backoff_remaining": backoff_remaining,
                    "worker_backoff_until": worker.get("backoff_until"),
                    "worker_running": running,
                },
                "evidence_quality": evidence_quality,
                "outcome": rounds[0]["outcome"] if rounds else None,
                "outcome_label": rounds[0]["outcome_label"] if rounds else None,
                "stop_reason": rounds[0]["stop_reason"] if rounds else None,
                "stop_reason_label": rounds[0]["stop_reason_label"] if rounds else None,
                "stop_stage": rounds[0]["stop_stage"] if rounds else None,
                "stop_stage_label": rounds[0]["stop_stage_label"] if rounds else None,
                "reasons": rounds[0]["reasons"] if rounds else [],
                "gate": gate,
                "gate_reason": gate_reason,
                "gate_remaining": gate["remaining"] if gate else 0,
                "consecutive_failures": _consecutive_failures(rounds),
                "diagnosis_group": diagnosis_group,
                "diagnosis_label": DIAGNOSIS_LABELS.get(diagnosis_group, diagnosis_group),
                "diagnosis_advice": diagnosis_advice,
                "translation": translation,
            }
        )
        counts[status] += 1
        result_counts[result_kind] = result_counts.get(result_kind, 0) + 1

    cov_items = [item["coverage"] for item in items]

    def _sum_known(field: str) -> tuple[int | None, int]:
        values = [int(c[field]) for c in cov_items if c.get(field) is not None]
        return (sum(values) if values else None, len(values))

    scanned_sum, scanned_n = _sum_known("scanned")
    attempted_sum, attempted_n = _sum_known("attempted")
    persisted_sum, persisted_n = _sum_known("persisted")
    round_pending_sum, round_pending_n = _sum_known("round_pending")
    pending_total = sum(int(c.get("deferred") or 0) for c in cov_items) if pending_known else None
    pending_sources = sum(1 for c in cov_items if int(c.get("deferred") or 0) > 0) if pending_known else None
    oldest = [int(c["pending_oldest_at"]) for c in cov_items if c.get("pending_oldest_at")]
    recent = {
        "scanned": scanned_sum,
        "attempted": attempted_sum,
        "persisted": persisted_sum,
        "round_pending": round_pending_sum,
        "participants": {
            "scanned": scanned_n, "attempted": attempted_n,
            "persisted": persisted_n, "round_pending": round_pending_n,
        },
        "ratio_pct": None,
        "note": "最近各源轮次汇总（非同一轮，非全站覆盖率；计数口径不同，不计算百分比）",
    }
    plans = [c.get("plan") for c in cov_items if isinstance(c.get("plan"), dict)]
    plan_known = bool(plans)
    truncated_plans = [p for p in plans if not p.get("pending_complete", 1)]
    plan_complete = bool(plans) and not truncated_plans

    def _plan_sum(field: str) -> int | None:
        return sum(int(p.get(field) or 0) for p in plans) if plan_known else None

    def _plan_min(field: str) -> int | None:
        values = [int(p[field]) for p in plans if p.get(field)]
        return min(values) if values else None

    current = {
        "pending": pending_total,
        "pending_sources": pending_sources,
        "pending_attempted": (sum(int(c.get("pending_attempted") or 0) for c in cov_items)
                              if pending_known else None),
        "pending_oldest_at": min(oldest) if oldest else None,
        "plan_known": plan_known,
        "plan_complete": plan_complete,
        "plan_truncated_sources": len(truncated_plans),
        "plan": {
            "first": _plan_sum("pending_first"),
            "changed": _plan_sum("pending_changed"),
            "due": _plan_sum("pending_due"),
            "incomplete": _plan_sum("pending_incomplete"),
            "unknown": _plan_sum("pending_unknown"),
            "redundant": _plan_sum("pending_redundant"),
            "cooldown": _plan_sum("pending_cooldown"),
            "actionable": _plan_sum("pending_actionable"),
            "total": _plan_sum("pending_total"),
            "age_1d": _plan_sum("pending_age_1d"),
            "age_3d": _plan_sum("pending_age_3d"),
            "age_7d": _plan_sum("pending_age_7d"),
            "oldest_at": _plan_min("pending_oldest_at"),
            "physical_oldest_at": _plan_min("pending_physical_oldest_at"),
            "redundant_oldest_at": _plan_min("pending_redundant_oldest_at"),
            "total_rows": _plan_sum("pending_total_rows"),
            "scanned": _plan_sum("pending_scanned"),
            "truncated": sum(int(p.get("pending_truncated") or 0) for p in truncated_plans),
            "complete": plan_complete,
        } if plan_known else None,
        "note": ("当前待复检计划（detail_pending 实时分类；unknown=信号证据不足保留，redundant=已覆盖待清理）；"
                 "每源最多扫描 5000 行，truncated>0 时计数仅为已扫描前缀，不代表全量"),
    }
    coverage_summary = {
        # Backwards-compatible flat fields now reflect the recent-round sums and
        # realtime pending count, with explicit None for unknown.
        "scanned": scanned_sum,
        "attempted": attempted_sum,
        "persisted": persisted_sum,
        "deferred": pending_total,
        "pending_oldest_at": current["pending_oldest_at"],
        "coverage_pct": recent["ratio_pct"],
        "recent": recent,
        "current": current,
        "pending_known": pending_known,
    }
    ev_fields = ("quality_unknown", "quality_conflict", "size_conflict",
                 "time_conflict", "time_trusted", "duplicate_conflict", "truncated",
                 "unknown_size", "unknown_time", "detail_structure_unknown",
                 "detail_permission_denied", "identity_matched", "identity_mismatched",
                 "identity_unreadable", "identity_evidence_panel_label",
                 "identity_evidence_title_prefix", "identity_evidence_canonical",
                 "identity_evidence_structured_attribute", "rating_saved",
                 "rating_schema_changed", "rating_unknown_votes")
    evidence_summary: dict[str, dict[str, Any]] = {}
    for field in ev_fields:
        vals = [
            int(c["evidence"][field])
            for c in cov_items
            if isinstance(c.get("evidence"), dict) and c["evidence"].get(field) is not None
        ]
        evidence_summary[field] = {
            "sum": sum(vals) if vals else None,
            "participants": len(vals),
        }
    summary = {
        "total": len(items),
        "enabled": sum(1 for item in items if item["enabled"]),
        "healthy": counts["ok"] + counts["ok_empty"],
        "attention": (counts["failed"] + counts["partial"] + counts["auth"]
                      + counts["rate_limited"] + counts["unknown"]
                      + counts.get("metadata_only", 0)),
        "stat_participants": scanned_n,
        "gated": sum(1 for item in items if item.get("gate")),
        "pending_known": pending_known,
        "plan_known": plan_known,
        "plan_complete": plan_complete,
        "counts": counts,
        "result_counts": result_counts,
        "evidence": evidence_summary,
    }
    try:
        disc = repo_list.discover_counts(days=1)
        discovery = {
            "new_hashes": disc["hashes"],
            "new_versions": disc["categories"].get("new_version", 0),
            "categories": disc["categories"],
            "since": disc["since"],
            "anchor": disc["anchor"],
        }
    except Exception:
        discovery = None
    discovery = discovery or {
        "new_hashes": None,
        "new_versions": None,
        "categories": None,
        "since": None,
        "anchor": None,
    }
    summary["identity_pending"] = sum(
        1 for item in items if item.get("result_kind") == "identity_pending"
    )

    # ---- 数据质量与覆盖摘要（单位不同，禁止相加或互算百分比）----
    cutoff = int(now - 7 * 86400)
    try:
        with db.session() as conn:
            rec_total = conn.execute("SELECT COUNT(*) AS c FROM torrents").fetchone()["c"]
            rec_7d = conn.execute(
                "SELECT COUNT(*) AS c FROM torrents WHERE first_seen >= ?", (cutoff,)
            ).fetchone()["c"]
            rel_total = conn.execute("SELECT COUNT(*) AS c FROM source_items").fetchone()["c"]
            rel_7d = conn.execute(
                "SELECT COUNT(*) AS c FROM source_items WHERE first_at >= ?", (cutoff,)
            ).fetchone()["c"]
        records = {
            "available": True,
            "known_records": int(rec_total or 0),
            "known_records_7d": int(rec_7d or 0),
            "known_relations": int(rel_total or 0),
            "relation_events_7d": int(rel_7d or 0),
            "window_days": 7,
            "since": cutoff,
            "basis": "本地入库记录：torrents.first_seen；来源关系观测：source_items.first_at；无事件日志，不代表站点全部变化",
        }
    except Exception:  # noqa: BLE001
        records = {"available": False, "known_records": None, "known_records_7d": None,
                   "known_relations": None, "relation_events_7d": None, "window_days": 7,
                   "since": cutoff, "basis": "本地数据不可读，暂无统计"}

    unknown_keys = ("quality_unknown", "unknown_size", "unknown_time",
                    "quality_conflict", "size_conflict", "time_conflict")
    unknown_parts = {k: evidence_summary[k] for k in unknown_keys}
    unknown_vals = [v["sum"] for v in unknown_parts.values() if v["sum"] is not None]

    groups: dict[str, dict[str, Any]] = {}
    for item in items:
        g = groups.setdefault(item["kind"], {
            "kind": item["kind"], "kind_label": item["kind_label"],
            "total": 0, "enabled": 0, "healthy": 0, "attention": 0,
            "gate_reason": None, "gate_label": None, "gate_remaining": 0,
            "gate_until": None, "gate_reason_label": None, "source_ids": [],
        })
        g["total"] += 1
        if item["enabled"]:
            g["enabled"] += 1
        if item["status"] in ("ok", "ok_empty"):
            g["healthy"] += 1
        elif item["status"] not in ("disabled", "running"):
            g["attention"] += 1
        g["source_ids"].append(item["id"])
        if item.get("gate"):
            gate_obj = item["gate"]
            g["gate_reason"] = gate_obj.get("reason")
            g["gate_label"] = gate_obj.get("label")
            g["gate_reason_label"] = cr.REASON_LABELS.get(gate_obj.get("reason"), gate_obj.get("reason"))
            g["gate_remaining"] = int(gate_obj.get("remaining") or 0)
            g["gate_until"] = gate_obj.get("until")
    shared_gates = [g for g in groups.values() if g.get("gate_reason")]

    tr_totals = {"total": 0, "complete": 0, "ok": 0, "not_needed": 0,
                 "pending": 0, "stale": 0, "failed": 0, "giveup": 0}
    tr_sources = 0
    for item in items:
        if not item["enabled"]:
            continue
        counts = (item.get("translation") or {}).get("counts")
        if not isinstance(counts, dict):
            continue
        tr_sources += 1
        for k in tr_totals:
            tr_totals[k] += int(counts.get(k) or 0)
    tr_totals["complete"] = tr_totals["ok"] + tr_totals["not_needed"]
    tr_totals["coverage_pct"] = (round(tr_totals["complete"] * 100.0 / tr_totals["total"], 1)
                                  if tr_totals["total"] else None)
    tr_totals["sources"] = tr_sources
    tr_totals["exceptions"] = tr_totals["stale"] + tr_totals["failed"] + tr_totals["giveup"]
    try:
        from . import translate_worker
        pause_left = max(0, int(float(translate_worker.PAUSED_UNTIL or 0) - now))
        tr_totals["provider_rate_limited"] = pause_left > 0
        tr_totals["provider_pause_remaining"] = pause_left
    except Exception:  # noqa: BLE001
        tr_totals["provider_rate_limited"] = None
        tr_totals["provider_pause_remaining"] = None

    actual_counts: dict[str, int] = {}
    for item in items:
        actual_counts[item["status"]] = actual_counts.get(item["status"], 0) + 1
    quality = {
        "units_note": "配置来源=已配置的来源条数（不是独立站点数）；已知记录=本地种子记录条数；未知证据=最近轮次版本证据计数；翻译=可翻译标题关系条数。单位不同，不可相加或互算百分比。",
        "configured_sources": {
            "total": len(items),
            "enabled": summary["enabled"],
            "disabled": sum(1 for item in items if not item["enabled"]),
            "healthy": summary["healthy"],
            "attention": summary["attention"],
            "same_site_groups": len(groups),
        },
        "groups": list(groups.values()),
        "records": records,
        "unknown_evidence": {
            "sum": sum(unknown_vals) if unknown_vals else None,
            "parts": unknown_parts,
            "note": "最近各源轮次计数器汇总（participants 为有该计数的来源数）；不同轮次与字段可能重复，不是独立记录数",
        },
        "last_actual": {
            "counts": actual_counts,
            "gate_blocked_sources": sum(1 for item in items if item.get("gate_blocked")),
            "note": "状态按每个来源最近一次真实尝试判定；共享闸门只影响排期与可用性，不把其他来源改写成被限流",
        },
        "shared_gates": shared_gates,
        "translation": tr_totals,
    }
    summary["quality"] = quality
    return {
        "generated_at": int(now),
        "items": items,
        "summary": summary,
        "discovery": discovery,
        "coverage": coverage_summary,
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
