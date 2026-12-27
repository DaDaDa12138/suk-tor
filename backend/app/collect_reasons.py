"""采集失败的结构化原因、停止信号与同站访问限制闸门。

只保存白名单枚举和计数，不保存上游 HTML、原始异常、URL、Cookie 或堆栈。
同一套判定同时供采集器、轮次记录、健康快照和手动重试使用。
"""
from __future__ import annotations

import time
from typing import Any

import httpx

REASONS = (
    "rate_limited",
    "auth_fail",
    "detail_permission_denied",
    "timeout",
    "network_error",
    "list_layout",
    "identity_mismatch",
    "parse_error",
    "detail_structure_unknown",
    "response_too_large",
    "response_too_many",
    "detail_partial",
    "persist_failed",
    "authorization_revoked",
    "address_rejected",
    "contract_mismatch",
    "unknown_result",
)
REASON_LABELS = {
    "rate_limited": "被限流",
    "auth_fail": "登录态/访问被拒绝",
    "detail_permission_denied": "详情页要求登录或权限不足",
    "timeout": "请求超时",
    "network_error": "网络/连接失败",
    "list_layout": "列表结构无法解析",
    "identity_mismatch": "详情页番号不匹配",
    "parse_error": "页面解析失败",
    "detail_structure_unknown": "详情页结构未知",
    "response_too_large": "响应超过大小上限",
    "response_too_many": "响应条目超过上限",
    "detail_partial": "详情页结果不完整",
    "persist_failed": "写入数据库失败",
    "authorization_revoked": "授权已撤销",
    "address_rejected": "地址被安全策略拒绝",
    "contract_mismatch": "上游契约不符",
    "unknown_result": "未知失败",
}
STAGES = ("list", "detail", "metadata-rating", "persist", "auth", "config", "parse", "magnet")
STAGE_LABELS = {
    "list": "列表页",
    "detail": "详情页",
    "metadata-rating": "元数据/评分",
    "persist": "持久化",
    "auth": "认证/授权",
    "config": "配置/地址校验",
    "parse": "解析",
    "magnet": "磁力",
}
BLOCKING_REASONS = frozenset({"rate_limited", "auth_fail", "detail_permission_denied", "authorization_revoked"})
DEFAULT_GATE_SEC = {
    "rate_limited": 60,
    "auth_fail": 300,
    "detail_permission_denied": 300,
    "authorization_revoked": 300,
}
GATE_SETTING = "collect.site_gates"


class CollectorStop(RuntimeError):
    """Typed stop with a safe reason/stage and optional Retry-After seconds."""

    def __init__(self, reason: str, *, stage: str = "list", retry_after: int = 0,
                 message: str = "") -> None:
        self.reason = reason if reason in REASONS else "unknown_result"
        self.stage = stage if stage in STAGES else "list"
        self.retry_after = max(0, int(retry_after or 0))
        super().__init__(message or REASON_LABELS.get(self.reason, self.reason))


def retry_after_seconds(exc: BaseException) -> int:
    """Parse Retry-After from an httpx status error; invalid values become 0."""
    response = getattr(exc, "response", None)
    headers = getattr(response, "headers", None)
    if not headers:
        return 0
    raw = headers.get("retry-after") or headers.get("Retry-After") or ""
    raw = str(raw).strip()
    if not raw:
        return 0
    try:
        return max(0, min(86400, int(float(raw))))
    except (TypeError, ValueError):
        return 0


def classify_exception(exc: BaseException) -> tuple[str, int]:
    """Return (reason, retry_after). Typed exception first, text only as fallback."""
    if isinstance(exc, CollectorStop):
        return exc.reason, exc.retry_after
    if isinstance(exc, httpx.HTTPStatusError):
        response = getattr(exc, "response", None)
        code = int(getattr(response, "status_code", 0) or 0)
        if code == 429:
            return "rate_limited", retry_after_seconds(exc)
        if code in (401, 403, 451):
            return "auth_fail", 0
        return "network_error", 0
    if isinstance(exc, (httpx.TimeoutException, TimeoutError, __import__("asyncio").TimeoutError)):
        return "timeout", 0
    if isinstance(exc, (httpx.TransportError, OSError, ConnectionError)):
        return "network_error", 0
    # Compatibility for injected clients / legacy RuntimeError("429 ...").
    text = str(exc or "").lower()
    if "429" in text or "too many requests" in text or "rate limit" in text or "限流" in text:
        return "rate_limited", 0
    if "timeout" in text or "timed out" in text or "超时" in text:
        return "timeout", 0
    if "401" in text or "403" in text or "unauthorized" in text or "forbidden" in text:
        return "auth_fail", 0
    return "unknown_result", 0


def add_reason(stats: dict[str, Any], reason: str, count: int = 1) -> None:
    if not isinstance(stats, dict) or count <= 0:
        return
    key = reason if reason in REASONS else "unknown_result"
    bucket = stats.get("reasons")
    if not isinstance(bucket, dict):
        bucket = {}
        stats["reasons"] = bucket
    bucket[key] = int(bucket.get(key) or 0) + int(count)


def dominant_reason(stats: dict[str, Any] | None, default: str = "unknown_result") -> str:
    """Pick a single safe headline reason: blocking first, then largest count."""
    items = reasons_list(stats)
    if not items:
        return default
    blocking = [it for it in items if it["code"] in BLOCKING_REASONS]
    pool = blocking or items
    pool.sort(key=lambda it: (-int(it["count"]), REASONS.index(it["code"])))
    return str(pool[0]["code"])


def reasons_list(stats: dict[str, Any] | None) -> list[dict[str, Any]]:
    bucket = (stats or {}).get("reasons") if isinstance(stats, dict) else None
    if not isinstance(bucket, dict):
        return []
    out = []
    for code in REASONS:
        n = bucket.get(code)
        if isinstance(n, (int, float)) and not isinstance(n, bool) and int(n) > 0:
            out.append({"code": code, "label": REASON_LABELS[code], "count": int(n)})
    return out


def _load_gates() -> dict[str, Any]:
    from . import settings_store

    raw = settings_store.get(GATE_SETTING, {})
    return raw if isinstance(raw, dict) else {}


def get_gate(kind: str, now: float | None = None) -> dict[str, Any] | None:
    """Active cross-round gate for a site kind, or None. Read-only."""
    at = time.time() if now is None else now
    entry = _load_gates().get(str(kind or ""))
    if not isinstance(entry, dict):
        return None
    until = int(entry.get("until") or 0)
    if until <= int(at):
        return None
    reason = str(entry.get("reason") or "unknown_result")
    if reason not in REASONS:
        reason = "unknown_result"
    return {
        "kind": str(kind or ""),
        "reason": reason,
        "label": REASON_LABELS.get(reason, reason),
        "stage": str(entry.get("stage") or "list"),
        "until": until,
        "remaining": max(0, until - int(at)),
        "at": int(entry.get("at") or 0),
    }


def set_gate(kind: str, reason: str, *, retry_after: int = 0, stage: str = "list",
             now: float | None = None) -> dict[str, Any] | None:
    """Persist a conservative same-site cooldown for access restrictions only."""
    if reason not in BLOCKING_REASONS or not kind:
        return None
    at = int(time.time() if now is None else now)
    base = DEFAULT_GATE_SEC.get(reason, 60)
    ttl = int(retry_after or 0)
    ttl = max(1, min(86400, ttl if ttl > 0 else base))
    gates = dict(_load_gates())
    current = gates.get(str(kind))
    until = at + ttl
    if isinstance(current, dict):
        until = max(until, int(current.get("until") or 0))
    gates[str(kind)] = {
        "reason": reason, "stage": stage if stage in STAGES else "list",
        "at": at, "until": until,
    }
    # Bound the persisted map.
    if len(gates) > 32:
        gates = {k: v for k, v in gates.items() if isinstance(v, dict) and int(v.get("until") or 0) > at}
    from . import settings_store

    settings_store.set_many({GATE_SETTING: gates})
    return get_gate(str(kind), at)


def clear_gate(kind: str, *, now: float | None = None) -> None:
    if not kind:
        return
    gates = dict(_load_gates())
    if str(kind) not in gates:
        return
    gates.pop(str(kind), None)
    from . import settings_store

    settings_store.set_many({GATE_SETTING: gates})
