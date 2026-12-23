"""External API candidate connection (v2026-12-23a).

This module deliberately keeps a *candidate* connection separate from collectable
sources. It never creates source rows, never schedules work, never fetches
content, and never writes torrents/source_items/download_log. The only network
call is an explicit, admin-triggered, non-content health contract check.
"""
from __future__ import annotations

import copy
import json
import threading
import time
from typing import Any
from urllib.parse import urlsplit

from . import db, safefetch, settings_store

META_KEY = "external_api.candidate"
TOKEN_KEY = "external_api.token_enc"

ROLES = ("candidate_only", "authorized_metadata")
ROLE_LABELS = {"candidate_only": "候选", "authorized_metadata": "授权元数据"}
AUTH_STATUSES = ("unknown", "verified", "revoked")
AUTH_LABELS = {"unknown": "授权待确认", "verified": "授权已确认", "revoked": "授权已撤销"}
CONTRACTS = ("none", "metadata_health_v1", "javbus_api_v1")
CONTRACT_LABELS = {
    "none": "未提供受保护的健康检查",
    "metadata_health_v1": "元数据健康检查 v1（仅固定 /healthz）",
    "javbus_api_v1": "JavBus API 列表检查 v1（仅固定 /api/movies）",
}

HEALTH_PATH = "/healthz"
JAVBUS_MOVIES_PATH = "/api/movies?page=1&magnet=all"
HEALTH_MAX_BYTES = 64 * 1024
JAVBUS_MAX_BYTES = 256 * 1024
HEALTH_TIMEOUT = 8.0
CACHE_TTL = 10.0
CHECK_COOLDOWN = 10.0

# Result codes are stable, sanitized, and safe to persist in audit/status rows.
RESULT_LABELS = {
    "not_checked": "未验证",
    "ok": "连接可用",
    "auth_denied": "鉴权被拒绝",
    "rate_limited": "被限流",
    "service_unavailable": "服务不可用",
    "timeout": "连接超时",
    "unreachable": "无法连接",
    "response_invalid": "响应不符合接口契约",
    "blocked": "目标地址或协议被拒绝",
}

_TRANSPORT_LABELS = {"unknown": "连接未验证", "offline": "连接不可用", "available": "连接可用"}
_AUTH_LABELS = {"unknown": "鉴权未验证", "denied": "鉴权被拒绝", "verified": "鉴权已验证"}
_SCOPE_LABELS = {"unknown": "授权范围未验证", "verified": "授权范围已验证", "revoked": "授权范围已撤销"}

_cache_lock = threading.Lock()
_cache: dict[str, Any] = {"at": 0.0, "value": None}
_check_lock = threading.Lock()
_last_attempt = 0.0


def _now() -> int:
    return int(time.time())


def _empty_last_check() -> dict[str, Any]:
    return {
        "at": 0,
        "result": "not_checked",
        "result_label": RESULT_LABELS["not_checked"],
        "transport_status": "unknown",
        "transport_label": _TRANSPORT_LABELS["unknown"],
        "auth_status": "unknown",
        "auth_label": _AUTH_LABELS["unknown"],
        "scope_status": "unknown",
        "scope_label": _SCOPE_LABELS["unknown"],
        "http_status": None,
        "message": "尚未执行连接检查",
        "advice": "",
        "duration_ms": None,
        "credential_revision": 0,
    }


def _default_meta() -> dict[str, Any]:
    return {
        "name": "",
        "service_type": "javbus_api",
        "service_version": None,
        "origin": "",
        "role": "candidate_only",
        "authorization_status": "unknown",
        "authorization_verified_at": 0,
        "authorization_scope": "",
        "authorization_evidence": "",
        "health_contract": "none",
        "credential_revision": 0,
        "evidence_version": 0,
        "updated_at": 0,
        "last_check": _empty_last_check(),
    }


def _clean_text(value: Any, limit: int) -> str:
    text = str(value or "").strip()
    text = "".join(ch for ch in text if ch >= " " and ch != "\x7f")
    return text[:limit]


def _normalize_origin(raw: Any) -> str:
    value = str(raw or "").strip()
    if not value:
        raise ValueError("请填写 API 源站（https://域名）")
    if len(value) > 300:
        raise ValueError("API 源站过长")
    try:
        parts = urlsplit(value)
    except ValueError as exc:
        raise ValueError("API 源站格式无法解析") from exc
    if parts.scheme != "https":
        raise ValueError("外部 API 只允许 HTTPS 源站")
    if parts.username or parts.password:
        raise ValueError("源站不能内嵌用户名或密码")
    if parts.query or parts.fragment:
        raise ValueError("源站不能包含查询参数或片段")
    if parts.path not in ("", "/"):
        raise ValueError("只填写源站，不要包含路径")
    host = (parts.hostname or "").strip().lower()
    if not host or " " in host or "\t" in host:
        raise ValueError("API 源站缺少有效主机名")
    try:
        port = parts.port or 443
    except ValueError as exc:
        raise ValueError("API 源站端口无效") from exc
    if port != 443:
        raise ValueError("外部 API 只允许 443 端口")
    if ":" in host:
        return f"https://[{host}]"
    return f"https://{host}"


def _load_meta() -> dict[str, Any]:
    raw = settings_store.get(META_KEY)
    meta = _default_meta()
    if isinstance(raw, dict):
        for key in meta:
            if key in raw and key != "last_check":
                meta[key] = raw[key]
        last = raw.get("last_check")
        if isinstance(last, dict):
            base = _empty_last_check()
            for key in base:
                if key in last:
                    base[key] = last[key]
            meta["last_check"] = base
    return meta


def _save_meta(meta: dict[str, Any]) -> None:
    settings_store.set_many({META_KEY: meta})
    invalidate_cache()


def _token() -> str:
    enc = str(settings_store.get(TOKEN_KEY) or "")
    if not enc:
        return ""
    try:
        return settings_store.decrypt(enc)
    except Exception:  # noqa: BLE001 - never leak decrypt details
        return ""


def invalidate_cache() -> None:
    global _last_attempt
    with _cache_lock:
        _cache["at"] = 0.0
        _cache["value"] = None


def reset_runtime_state() -> None:
    """Test helper: clear memory cache/cooldown without touching stored config."""
    global _last_attempt
    invalidate_cache()
    _last_attempt = 0.0


def _summary_line(meta: dict[str, Any], configured: bool) -> str:
    if not configured:
        return "外部 API：未配置"
    role = ROLE_LABELS.get(str(meta.get("role") or ""), "候选")
    check = meta.get("last_check") or {}
    result = str(check.get("result") or "not_checked")
    if result == "ok":
        conn = "连接可用"
    elif result == "not_checked":
        conn = "未验证"
    else:
        conn = RESULT_LABELS.get(result, "连接失败")
    auth = AUTH_LABELS.get(str(meta.get("authorization_status") or "unknown"), "授权待确认")
    return f"外部 API：{role}／{conn}／{auth}"


def _next_step(meta: dict[str, Any], configured: bool, has_token: bool) -> str:
    if not configured:
        return "填写候选连接后再考虑授权与验证；未配置时不会发起任何外部请求。"
    contract = str(meta.get("health_contract") or "none")
    if contract not in CONTRACTS or contract == "none":
        return "未提供受保护的健康检查，未验证；不会访问任何资源接口。"
    if not has_token:
        return "先设置访问令牌，再由管理员手动执行一次连接检查。"
    check = meta.get("last_check") or {}
    result = str(check.get("result") or "not_checked")
    if contract == "javbus_api_v1":
        if result == "not_checked":
            return "可手动检查 JavBus API 列表接口（固定 /api/movies）；只验证连接与令牌，不抓取详情、磁力或种子。"
        if result == "ok":
            if (str(meta.get("authorization_status") or "") == "verified"
                    and str(meta.get("role") or "") == "authorized_metadata"):
                return "JavBus API 连接与令牌检查已通过，授权已确认；候选不会自动参与采集，请在正式采集源中显式启用。"
            return "JavBus API 连接与令牌检查已通过；候选不会自动参与采集，数据授权仍待确认。"
        return str(check.get("advice") or "检查未通过；请按提示修正后由管理员手动重试。")
    if result == "not_checked":
        return "可手动检查非内容健康状态；检查不会抓取资源或写入种子库。"
    if result == "ok":
        return "连接已通过健康检查；内容授权仍以授权范围状态为准，候选不会自动参与采集。"
    return str(check.get("advice") or "检查未通过；请按提示修正后由管理员手动重试。")


def _build_public() -> dict[str, Any]:
    meta = _load_meta()
    token = _token()
    has_token = bool(token)
    configured = bool(str(meta.get("origin") or "").strip())
    check = meta.get("last_check") or _empty_last_check()
    contract = str(meta.get("health_contract") or "none")
    if contract not in CONTRACTS:
        contract = "none"
    role = str(meta.get("role") or "candidate_only")
    if role not in ROLES:
        role = "candidate_only"
    auth_status = str(meta.get("authorization_status") or "unknown")
    if auth_status not in AUTH_STATUSES:
        auth_status = "unknown"

    cooldown = 0.0
    if _last_attempt > 0:
        cooldown = max(0.0, CHECK_COOLDOWN - (time.monotonic() - _last_attempt))

    blocked = ""
    if not configured:
        blocked = "尚未配置候选连接"
    elif contract == "none":
        blocked = "未提供受保护的健康检查，未验证"
    elif not has_token:
        blocked = "尚未设置访问令牌"
    elif cooldown > 0.1:
        blocked = f"检查冷却中，约 {int(cooldown + 0.999)} 秒后再试"

    return {
        "configured": configured,
        "name": str(meta.get("name") or ""),
        "service_type": str(meta.get("service_type") or "javbus_api"),
        "service_type_label": "JavBus API" if str(meta.get("service_type") or "") == "javbus_api" else str(meta.get("service_type") or "外部 API"),
        "service_version": meta.get("service_version") or None,
        "origin": str(meta.get("origin") or "") if configured else "",
        "role": role,
        "role_label": ROLE_LABELS[role],
        "authorization_status": auth_status,
        "authorization_label": AUTH_LABELS[auth_status],
        "authorization_verified_at": int(meta.get("authorization_verified_at") or 0) or None,
        "authorization_scope": str(meta.get("authorization_scope") or ""),
        "authorization_evidence": str(meta.get("authorization_evidence") or ""),
        "health_contract": contract,
        "health_contract_label": CONTRACT_LABELS[contract],
        "credential_set": has_token,
        "credential_revision": int(meta.get("credential_revision") or 0),
        "evidence_version": int(meta.get("evidence_version") or 0),
        "production_enabled": False,
        "service_instance": "candidate-connection",
        "upstream_identity": None,
        "updated_at": int(meta.get("updated_at") or 0) or None,
        "last_check": check,
        "summary_line": _summary_line(meta, configured),
        "next_step": _next_step(meta, configured, has_token),
        "can_check": not bool(blocked),
        "check_blocked_reason": blocked or None,
        "cooldown_remaining": int(cooldown + 0.999) if cooldown > 0 else 0,
        "formal_sources": _formal_public_list(),
        "limits": "候选连接本身不参与采集；只有管理员确认授权并启用正式源后才进入调度，正式源受批次上限与访问闸门约束。",
    }


def public_state(now: float | None = None, *, refresh: bool = False) -> dict[str, Any]:
    """Return cached sanitized state. Polling this function never does network I/O."""
    with _cache_lock:
        if (not refresh and _cache["value"] is not None
                and (time.monotonic() - float(_cache["at"])) < CACHE_TTL):
            return copy.deepcopy(_cache["value"])
    value = _build_public()
    with _cache_lock:
        _cache["at"] = time.monotonic()
        _cache["value"] = copy.deepcopy(value)
    return value


def _audit(actor: str, action: str, result: str, detail: str = "",
           target: str = "external_api_candidate") -> None:
    try:
        with db.session() as conn:
            conn.execute(
                "INSERT INTO audit_events(at, actor, action, target, result, detail) VALUES(?,?,?,?,?,?)",
                (_now(), _clean_text(actor, 80) or "system", _clean_text(action, 80),
                 _clean_text(target, 80), _clean_text(result, 80), _clean_text(detail, 240)),
            )
    except Exception:  # noqa: BLE001 - audit failure must not leak or crash config writes
        pass


FORMAL_STATE_LABELS = {
    "unverified": "授权待确认",
    "check_required": "需重新检查连接",
    "disabled": "已停用",
    "enabled": "已启用",
}


def _formal_rows() -> list[dict[str, Any]]:
    try:
        with db.session() as conn:
            rows = conn.execute(
                "SELECT * FROM sources WHERE external_api=1 ORDER BY id"
            ).fetchall()
    except Exception:  # noqa: BLE001 - pre-migration / read failure
        return []
    out: list[dict[str, Any]] = []
    for raw in rows:
        row = dict(raw)
        row["enabled"] = bool(row.get("enabled"))
        try:
            row["params"] = json.loads(row.get("params") or "{}")
        except (TypeError, ValueError):
            row["params"] = {}
        out.append(row)
    return out


def _formal_public(row: dict[str, Any], meta: dict[str, Any] | None = None) -> dict[str, Any]:
    meta = meta or _load_meta()
    auth = str(row.get("external_auth_status") or "unknown")
    conn = str(row.get("external_connection_result") or "not_checked")
    enabled = bool(row.get("enabled"))
    current_rev = int(meta.get("credential_revision") or 0)
    conn_rev = int(row.get("external_connection_credential_revision") or 0)
    stale = (
        str(row.get("external_origin") or "") != str(meta.get("origin") or "")
        or str(row.get("external_contract") or "") != str(meta.get("health_contract") or "")
        or conn_rev != current_rev
    )
    if auth != "verified":
        state = "unverified"
    elif conn != "ok" or stale or not _token():
        state = "check_required"
    elif not enabled:
        state = "disabled"
    else:
        state = "enabled"
    params = row.get("params") if isinstance(row.get("params"), dict) else {}
    next_step = {
        "unverified": "授权尚未确认或已撤销；请先在候选连接填写授权范围与依据，并确认授权。",
        "check_required": "连接检查未通过或配置已变化；请重新执行连接检查，再显式启用。",
        "disabled": "正式源已停用，不参与调度；确认连接可用后可显式启用。",
        "enabled": "正式源已启用，按调度与访问闸门参与采集；可在来源健康面板查看最近结果。",
    }[state]
    return {
        "id": int(row["id"]),
        "name": redact_name(row.get("name")),
        "kind": "javbus",
        "kind_label": "JavBus API 正式源",
        "enabled": enabled,
        "origin": str(row.get("external_origin") or ""),
        "contract": str(row.get("external_contract") or ""),
        "auth_status": auth,
        "auth_label": AUTH_LABELS.get(auth, auth),
        "auth_scope": str(row.get("external_auth_scope") or ""),
        "auth_evidence": str(row.get("external_auth_evidence") or ""),
        "auth_verified_at": int(row.get("external_auth_verified_at") or 0) or None,
        "credential_revision": current_rev,
        "evidence_version": int(row.get("external_evidence_version") or 0),
        "connection": {
            "result": conn,
            "label": RESULT_LABELS.get(conn, conn),
            "at": int(row.get("external_connection_at") or 0) or None,
            "http_status": row.get("external_connection_http"),
            "message": str(row.get("external_connection_message") or ""),
            "credential_revision": conn_rev,
        },
        "service_instance": str(row.get("external_service_instance") or ""),
        "upstream_identity": row.get("external_upstream_identity"),
        "enabled_at": int(row.get("external_enabled_at") or 0) or None,
        "max_pages": max(1, min(3, int(params.get("max_pages") or 1))),
        "max_details": max(1, min(30, int(params.get("max_details") or 12))),
        "state": state,
        "state_label": FORMAL_STATE_LABELS[state],
        "next_step": next_step,
        "can_check": state in ("disabled", "check_required", "enabled", "unverified") and auth == "verified",
        "can_enable": state == "disabled",
        "check_blocked_reason": None if auth == "verified" else "授权尚未确认",
    }


def redact_name(value: Any) -> str:
    from .redact import sanitize_error
    return sanitize_error(str(value or "JavBus API 正式源"), limit=80)


def _formal_public_list() -> list[dict[str, Any]]:
    meta = _load_meta()
    return [_formal_public(row, meta) for row in _formal_rows()]


def _degrade_formal(reason: str, actor: str = "system", *, only_matching: bool = False,
                    revoke_auth: bool = False) -> None:
    meta = _load_meta()
    auth_clause = ", external_auth_status='revoked', external_auth_verified_at=0, external_enabled_at=NULL" if revoke_auth else ""
    try:
        with db.session() as conn:
            if only_matching:
                conn.execute(
                    "UPDATE sources SET enabled=0, external_connection_result='stale',"
                    " external_connection_at=0, external_connection_message=?" + auth_clause +
                    " WHERE external_api=1 AND external_origin=? AND external_contract=?",
                    (_clean_text(reason, 160), str(meta.get("origin") or ""),
                     str(meta.get("health_contract") or "")),
                )
            else:
                conn.execute(
                    "UPDATE sources SET enabled=0, external_connection_result='stale',"
                    " external_connection_at=0, external_connection_message=?" + auth_clause +
                    " WHERE external_api=1",
                    (_clean_text(reason, 160),),
                )
    except Exception:  # noqa: BLE001 - do not break config saves
        return
    invalidate_cache()
    try:
        from . import source_health
        source_health.clear_cache()
    except Exception:  # noqa: BLE001
        pass


def _sync_formal_after_check(meta: dict[str, Any], result: dict[str, Any], actor: str) -> None:
    ok = result.get("result") == "ok"
    try:
        with db.session() as conn:
            if ok:
                conn.execute(
                    """UPDATE sources SET external_connection_result='ok',
                              external_connection_at=?, external_connection_http=?,
                              external_connection_message=?, external_connection_credential_revision=?
                        WHERE external_api=1 AND external_origin=? AND external_contract=?""",
                    (int(result.get("at") or _now()), result.get("http_status"),
                     _clean_text(result.get("message"), 240),
                     int(meta.get("credential_revision") or 0),
                     str(meta.get("origin") or ""), str(meta.get("health_contract") or "")),
                )
            else:
                conn.execute(
                    """UPDATE sources SET enabled=0, external_connection_result=?,
                              external_connection_at=?, external_connection_http=?,
                              external_connection_message=?, external_connection_credential_revision=?
                        WHERE external_api=1 AND external_origin=? AND external_contract=?""",
                    (str(result.get("result") or "failed"), int(result.get("at") or _now()),
                     result.get("http_status"), _clean_text(result.get("message"), 240),
                     int(meta.get("credential_revision") or 0),
                     str(meta.get("origin") or ""), str(meta.get("health_contract") or "")),
                )
    except Exception:  # noqa: BLE001
        pass
    try:
        from . import source_health
        source_health.clear_cache()
    except Exception:  # noqa: BLE001
        pass


def activate_formal(payload: dict[str, Any], actor: str = "system") -> dict[str, Any]:
    meta = _load_meta()
    if not bool(payload.get("confirm_authorization")):
        raise ValueError("需要显式确认已获得该 API 的采集授权")
    if str(meta.get("role") or "") != "authorized_metadata":
        raise ValueError("候选角色必须先设为「授权元数据」")
    if str(meta.get("authorization_status") or "") != "verified":
        raise ValueError("授权状态必须为「授权已确认」")
    if str(meta.get("health_contract") or "") != "javbus_api_v1":
        raise ValueError("仅支持 JavBus API v1 契约")
    origin = str(meta.get("origin") or "")
    if not origin or not _token():
        raise ValueError("候选连接尚未配置完整")
    scope = _clean_text(payload.get("authorization_scope", meta.get("authorization_scope")), 240)
    evidence = _clean_text(payload.get("authorization_evidence", meta.get("authorization_evidence")), 400)
    if not scope or not evidence:
        raise ValueError("请填写授权范围与授权依据")
    check = meta.get("last_check") or {}
    if str(check.get("result") or "") != "ok":
        raise ValueError("请先通过当前配置的连接检查")
    if int(check.get("credential_revision") or 0) != int(meta.get("credential_revision") or 0):
        raise ValueError("凭据已变化，请重新检查连接")
    existing = next((row for row in _formal_rows()
                     if row.get("external_origin") == origin
                     and row.get("external_contract") == "javbus_api_v1"), None)
    if existing is not None:
        # Idempotent activation: repeated clicks / restarts update evidence and
        # connection state on the same stable source row, never create another.
        with db.session() as conn:
            conn.execute(
                """UPDATE sources SET external_auth_status='verified', external_auth_scope=?,
                          external_auth_evidence=?, external_auth_verified_at=?,
                          external_credential_revision=?, external_evidence_version=?,
                          external_connection_result='ok', external_connection_at=?,
                          external_connection_http=?, external_connection_message=?,
                          external_connection_credential_revision=?
                    WHERE id=?""",
                (scope, evidence, int(meta.get("authorization_verified_at") or _now()),
                 int(meta.get("credential_revision") or 0), int(meta.get("evidence_version") or 0),
                 int(check.get("at") or _now()), check.get("http_status"),
                 _clean_text(check.get("message"), 240), int(meta.get("credential_revision") or 0),
                 int(existing["id"])),
            )
        invalidate_cache()
        try:
            from . import source_health
            source_health.clear_cache()
        except Exception:  # noqa: BLE001
            pass
        _audit(actor, "activate_formal", "ok", "重复授权确认已幂等更新同一正式源", "external_api_formal")
        return {"candidate": public_state(refresh=True),
                "formal": next(x for x in _formal_public_list() if x["id"] == int(existing["id"]))}
    meta["authorization_scope"] = scope
    meta["authorization_evidence"] = evidence
    meta["updated_at"] = _now()
    _save_meta(meta)
    max_pages = max(1, min(3, int(payload.get("max_pages") or 1)))
    max_details = max(1, min(30, int(payload.get("max_details") or 12)))
    from . import sources
    row = sources.save_source({
        "name": _clean_text(payload.get("name"), 80) or "JavBus API 正式源",
        "kind": "javbus", "url": origin, "enabled": False,
        "params": {"origin": origin, "contract": "javbus_api_v1",
                   "max_pages": max_pages, "max_details": max_details},
    }, allow_formal=True)
    sid = int(row["id"])
    with db.session() as conn:
        conn.execute(
            """UPDATE sources SET external_api=1, external_origin=?, external_contract=?,
                      external_auth_status='verified', external_auth_scope=?, external_auth_evidence=?,
                      external_auth_verified_at=?, external_credential_revision=?,
                      external_evidence_version=?, external_service_instance=?,
                      external_connection_result='ok', external_connection_at=?,
                      external_connection_http=?, external_connection_message=?,
                      external_connection_credential_revision=?
                WHERE id=?""",
            (origin, "javbus_api_v1", scope, evidence,
             int(meta.get("authorization_verified_at") or _now()),
             int(meta.get("credential_revision") or 0), int(meta.get("evidence_version") or 0),
             "formal-javbus", int(check.get("at") or _now()), check.get("http_status"),
             _clean_text(check.get("message"), 240), int(meta.get("credential_revision") or 0), sid),
        )
    invalidate_cache()
    try:
        from . import source_health
        source_health.clear_cache()
    except Exception:  # noqa: BLE001
        pass
    _audit(actor, "activate_formal", "ok", "JavBus API 正式源已创建（默认停用）", "external_api_formal")
    return {"candidate": public_state(refresh=True),
            "formal": next(x for x in _formal_public_list() if x["id"] == sid)}


def set_formal_enabled(source_id: int, enabled: bool, actor: str = "system") -> dict[str, Any]:
    meta = _load_meta()
    row = next((x for x in _formal_rows() if int(x["id"]) == int(source_id)), None)
    if row is None:
        raise ValueError("正式源不存在")
    if enabled:
        if str(row.get("external_auth_status") or "") != "verified":
            raise ValueError("授权尚未确认或已撤销")
        if str(row.get("external_origin") or "") != str(meta.get("origin") or ""):
            raise ValueError("候选源站已变化，请重新检查连接")
        if str(row.get("external_connection_result") or "") != "ok":
            raise ValueError("最近一次连接检查未通过，请先重新检查")
        if int(row.get("external_connection_credential_revision") or 0) != int(meta.get("credential_revision") or 0):
            raise ValueError("访问令牌已变化，请重新检查连接")
        if not _token():
            raise ValueError("尚未设置访问令牌")
    now = _now()
    with db.session() as conn:
        conn.execute(
            "UPDATE sources SET enabled=?, external_enabled_at=? WHERE id=? AND external_api=1",
            (1 if enabled else 0, now if enabled else None, int(source_id)),
        )
    invalidate_cache()
    try:
        from . import source_health
        source_health.clear_cache()
    except Exception:  # noqa: BLE001
        pass
    _audit(actor, "enable_formal" if enabled else "disable_formal", "ok",
           "正式源已启用" if enabled else "正式源已停用", "external_api_formal")
    return {"candidate": public_state(refresh=True),
            "formal": next(x for x in _formal_public_list() if x["id"] == int(source_id))}


async def check_formal(source_id: int, actor: str = "system") -> dict[str, Any]:
    row = next((x for x in _formal_rows() if int(x["id"]) == int(source_id)), None)
    if row is None:
        raise ValueError("正式源不存在")
    if str(row.get("external_auth_status") or "") != "verified":
        raise ValueError("授权尚未确认或已撤销")
    meta = _load_meta()
    if str(row.get("external_origin") or "") != str(meta.get("origin") or ""):
        raise ValueError("候选源站已变化，请重新配置并检查")
    if str(row.get("external_contract") or "") != str(meta.get("health_contract") or ""):
        raise ValueError("候选契约已变化，请重新配置并检查")
    candidate = await check_candidate(actor)
    formal = next((x for x in _formal_public_list() if x["id"] == int(source_id)), None)
    if formal is None:
        raise ValueError("正式源不存在")
    return {"candidate": candidate, "formal": formal}


def revoke_formal(source_id: int, confirm: bool, actor: str = "system") -> dict[str, Any]:
    if not confirm:
        raise ValueError("撤销授权需要显式确认")
    row = next((x for x in _formal_rows() if int(x["id"]) == int(source_id)), None)
    if row is None:
        raise ValueError("正式源不存在")
    with db.session() as conn:
        conn.execute(
            """UPDATE sources SET enabled=0, external_auth_status='revoked',
                      external_auth_verified_at=0, external_connection_result='stale',
                      external_connection_at=0, external_connection_message=?,
                      external_enabled_at=NULL
                WHERE id=? AND external_api=1""",
            ("授权已撤销，正式源已停止且不会自动恢复", int(source_id)),
        )
    invalidate_cache()
    try:
        from . import source_health
        source_health.clear_cache()
    except Exception:  # noqa: BLE001
        pass
    _audit(actor, "revoke_formal", "ok", "正式源授权已撤销并停用", "external_api_formal")
    return {"candidate": public_state(refresh=True),
            "formal": next(x for x in _formal_public_list() if x["id"] == int(source_id))}



def _validate_payload(payload: dict[str, Any]) -> dict[str, Any]:
    meta = _load_meta()
    name = _clean_text(payload.get("name", meta.get("name")), 80)
    service_type = _clean_text(payload.get("service_type", meta.get("service_type")), 60) or "javbus_api"
    service_version = _clean_text(payload.get("service_version", meta.get("service_version")), 40) or None
    origin = _normalize_origin(payload.get("origin", meta.get("origin")))
    role = str(payload.get("role", meta.get("role")) or "candidate_only")
    if role not in ROLES:
        raise ValueError("候选角色无效")
    auth_status = str(payload.get("authorization_status", meta.get("authorization_status")) or "unknown")
    if auth_status not in AUTH_STATUSES:
        raise ValueError("授权状态无效")
    contract = str(payload.get("health_contract", meta.get("health_contract")) or "none")
    if contract not in CONTRACTS:
        raise ValueError("健康检查契约无效")
    scope = _clean_text(payload.get("authorization_scope", meta.get("authorization_scope")), 240)
    evidence = _clean_text(payload.get("authorization_evidence", meta.get("authorization_evidence")), 400)
    return {
        "name": name,
        "service_type": service_type,
        "service_version": service_version,
        "origin": origin,
        "role": role,
        "authorization_status": auth_status,
        "authorization_scope": scope,
        "authorization_evidence": evidence,
        "health_contract": contract,
    }


def save_candidate(payload: dict[str, Any], actor: str = "system") -> dict[str, Any]:
    data = _validate_payload(payload)
    old = _load_meta()
    meta = _load_meta()
    token_new = _clean_text(payload.get("token"), 4096)
    clear_token = bool(payload.get("clear_token"))
    confirm_clear = bool(payload.get("confirm_clear"))
    if token_new and clear_token:
        raise ValueError("不能同时设置和清除访问令牌")
    if clear_token and not confirm_clear:
        raise ValueError("清除访问令牌需要显式确认")

    changed_evidence = (
        data["origin"] != old.get("origin")
        or data["health_contract"] != old.get("health_contract")
        or data["service_type"] != old.get("service_type")
        or data["service_version"] != old.get("service_version")
        or data["role"] != old.get("role")
    )
    authorization_changed = (
        data["authorization_scope"] != old.get("authorization_scope")
        or data["authorization_evidence"] != old.get("authorization_evidence")
    )
    needs_revoke = (
        data["authorization_status"] != "verified"
        or data["role"] != "authorized_metadata"
        or authorization_changed
    )
    credential_changed = False
    if token_new:
        settings_store.set_many({TOKEN_KEY: settings_store.encrypt(token_new)})
        credential_changed = True
    elif clear_token:
        settings_store.set_many({TOKEN_KEY: ""})
        credential_changed = True

    meta.update(data)
    if data["authorization_status"] == "verified":
        if old.get("authorization_status") != "verified" or not meta.get("authorization_verified_at"):
            meta["authorization_verified_at"] = _now()
    elif old.get("authorization_status") != data["authorization_status"]:
        meta["authorization_verified_at"] = 0

    if credential_changed:
        meta["credential_revision"] = int(old.get("credential_revision") or 0) + 1
    if changed_evidence or credential_changed:
        meta["last_check"] = _empty_last_check()
    if changed_evidence or credential_changed or data != {k: old.get(k) for k in data}:
        meta["evidence_version"] = int(old.get("evidence_version") or 0) + 1
    meta["updated_at"] = _now()
    _save_meta(meta)
    if credential_changed or changed_evidence or needs_revoke:
        _degrade_formal(
            "授权范围、角色、连接配置或凭据已变化，正式源已暂停，请重新确认授权并检查连接"
            if needs_revoke else "候选连接配置或凭据已变化，正式源已暂停，请重新检查后启用",
            actor,
            revoke_auth=needs_revoke,
        )
    _audit(actor, "save_candidate", "ok", "候选连接配置已更新" + ("；凭据已轮换" if token_new else "；凭据已清除" if clear_token else ""))
    return public_state(refresh=True)


def clear_credential(confirm: bool, actor: str = "system") -> dict[str, Any]:
    if not confirm:
        raise ValueError("清除访问令牌需要显式确认")
    old = _load_meta()
    settings_store.set_many({TOKEN_KEY: ""})
    old["credential_revision"] = int(old.get("credential_revision") or 0) + 1
    old["evidence_version"] = int(old.get("evidence_version") or 0) + 1
    old["last_check"] = _empty_last_check()
    old["updated_at"] = _now()
    _save_meta(old)
    _degrade_formal("访问令牌已清除，正式源已暂停", actor)
    _audit(actor, "clear_credential", "ok", "候选连接访问令牌已清除")
    return public_state(refresh=True)


def clear_candidate(confirm: bool, actor: str = "system") -> dict[str, Any]:
    if not confirm:
        raise ValueError("清除候选连接需要显式确认")
    _degrade_formal("候选连接已清除，正式源授权已撤销", actor, revoke_auth=True)
    settings_store.set_many({META_KEY: _default_meta(), TOKEN_KEY: ""})
    invalidate_cache()
    _audit(actor, "clear_candidate", "ok", "候选连接配置已清除")
    return public_state(refresh=True)


def _parse_health(body: bytes, content_type: str) -> dict[str, Any]:
    ctype = (content_type or "").lower()
    if "json" not in ctype:
        raise ValueError("响应不是 JSON 健康契约")
    if len(body) > HEALTH_MAX_BYTES:
        raise ValueError("健康响应超过大小上限")
    try:
        data = json.loads(body.decode("utf-8"))
    except Exception as exc:  # noqa: BLE001
        raise ValueError("健康响应不是有效 JSON") from exc
    if not isinstance(data, dict):
        raise ValueError("健康响应必须是 JSON 对象")
    if not isinstance(data.get("ok"), bool):
        raise ValueError("健康响应缺少布尔 ok")
    service = data.get("service")
    if not isinstance(service, str) or not service.strip() or len(service) > 120:
        raise ValueError("健康响应缺少有效 service")
    version = data.get("version")
    if version is not None and (not isinstance(version, str) or len(version) > 80):
        raise ValueError("健康响应 version 无效")
    auth_status = "unknown"
    scope_status = "unknown"
    auth = data.get("authorization")
    if auth is not None:
        if not isinstance(auth, dict):
            raise ValueError("健康响应 authorization 必须是对象")
        raw_auth = auth.get("auth_status", "unknown")
        if raw_auth not in ("unknown", "verified", "denied"):
            raise ValueError("健康响应 auth_status 无效")
        raw_scope = auth.get("scope_status", "unknown")
        if raw_scope not in ("unknown", "verified", "revoked"):
            raise ValueError("健康响应 scope_status 无效")
        auth_status = str(raw_auth)
        scope_status = str(raw_scope)
    return {
        "ok": data["ok"],
        "service": service.strip(),
        "version": version.strip() if isinstance(version, str) else None,
        "auth_status": auth_status,
        "scope_status": scope_status,
    }


def _parse_javbus_movies(body: bytes, content_type: str) -> dict[str, Any]:
    """Validate only the fixed non-content JavBus movie list shape.

    Returns aggregate fields (never titles, ids, URLs or tags) so callers can
    report a sanitized result without persisting upstream content.
    """
    ctype = (content_type or "").lower()
    if "json" not in ctype:
        raise ValueError("响应不是 JSON 列表契约")
    if len(body) > JAVBUS_MAX_BYTES:
        raise ValueError("列表响应超过大小上限")
    try:
        data = json.loads(body.decode("utf-8"))
    except Exception as exc:  # noqa: BLE001
        raise ValueError("列表响应不是有效 JSON") from exc
    if not isinstance(data, dict):
        raise ValueError("列表响应必须是 JSON 对象")
    movies = data.get("movies")
    if not isinstance(movies, list):
        raise ValueError("列表响应缺少 movies 数组")
    if len(movies) > 100:
        raise ValueError("movies 条目超过上限")
    for movie in movies:
        if not isinstance(movie, dict):
            raise ValueError("movies 条目必须是对象")
        movie_id = movie.get("id")
        if not isinstance(movie_id, str) or not movie_id.strip() or len(movie_id) > 64:
            raise ValueError("movies 条目缺少有效 id")
        title = movie.get("title")
        if not isinstance(title, str) or len(title) > 1000:
            raise ValueError("movies 条目缺少有效 title")
        date = movie.get("date")
        if not isinstance(date, str) or len(date) > 32:
            raise ValueError("movies 条目缺少有效 date")
        tags = movie.get("tags")
        if tags is not None:
            if (not isinstance(tags, list) or len(tags) > 20
                    or any(not isinstance(tag, str) or len(tag) > 40 for tag in tags)):
                raise ValueError("movies 条目 tags 无效")
    pagination = data.get("pagination")
    if not isinstance(pagination, dict):
        raise ValueError("列表响应缺少 pagination 对象")
    current_page = pagination.get("currentPage")
    if isinstance(current_page, bool) or not isinstance(current_page, int) or current_page < 1:
        raise ValueError("pagination.currentPage 无效")
    has_next = pagination.get("hasNextPage")
    if not isinstance(has_next, bool):
        raise ValueError("pagination.hasNextPage 无效")
    next_page = pagination.get("nextPage")
    if next_page is not None and (isinstance(next_page, bool) or not isinstance(next_page, int) or next_page < 1):
        raise ValueError("pagination.nextPage 无效")
    pages = pagination.get("pages")
    if (not isinstance(pages, list) or len(pages) > 200
            or any(isinstance(page, bool) or not isinstance(page, int) or page < 1 for page in pages)):
        raise ValueError("pagination.pages 无效")
    return {"movie_count": len(movies), "current_page": current_page, "has_next": has_next}


def _fail_result(code: str, message: str, *, http_status: int | None = None,
                 transport: str = "unknown", auth: str = "unknown", scope: str = "unknown",
                 advice: str = "") -> dict[str, Any]:
    return {
        "at": _now(),
        "result": code,
        "result_label": RESULT_LABELS.get(code, "检查失败"),
        "transport_status": transport,
        "transport_label": _TRANSPORT_LABELS.get(transport, transport),
        "auth_status": auth,
        "auth_label": _AUTH_LABELS.get(auth, auth),
        "scope_status": scope,
        "scope_label": _SCOPE_LABELS.get(scope, scope),
        "http_status": http_status,
        "message": message,
        "advice": advice,
        "duration_ms": None,
    }


async def check_candidate(actor: str = "system") -> dict[str, Any]:
    """Explicit manual check. No background loop; single-flight + cooldown."""
    global _last_attempt
    meta = _load_meta()
    if not str(meta.get("origin") or "").strip():
        raise ValueError("尚未配置候选连接")
    contract = str(meta.get("health_contract") or "none")
    if contract not in ("metadata_health_v1", "javbus_api_v1"):
        raise ValueError("未提供受保护的健康检查，未验证")
    token = _token()
    if not token:
        raise ValueError("尚未设置访问令牌")
    if not _check_lock.acquire(blocking=False):
        raise RuntimeError("外部 API 检查正在进行中")
    try:
        now_mono = time.monotonic()
        if _last_attempt > 0 and (now_mono - _last_attempt) < CHECK_COOLDOWN:
            remaining = int(CHECK_COOLDOWN - (now_mono - _last_attempt) + 0.999)
            raise RuntimeError(f"检查过于频繁，约 {remaining} 秒后再试")
        _last_attempt = now_mono
        started = time.monotonic()
        origin = str(meta.get("origin"))
        is_javbus = contract == "javbus_api_v1"
        if is_javbus:
            url = origin + JAVBUS_MOVIES_PATH
            headers = {"j-auth-token": token, "Accept": "application/json"}
            max_bytes = JAVBUS_MAX_BYTES
            user_agent = "SukTor/1.0 (candidate-javbus)"
        else:
            url = origin + HEALTH_PATH
            headers = {"Authorization": f"Bearer {token}", "Accept": "application/json"}
            max_bytes = HEALTH_MAX_BYTES
            user_agent = "SukTor/1.0 (candidate-health)"
        result: dict[str, Any]
        try:
            body, ctype, _final = await safefetch.fetch(
                url,
                settings_getter=settings_store.get,
                headers=headers,
                max_bytes=max_bytes,
                timeout=HEALTH_TIMEOUT,
                user_agent=user_agent,
                allow_redirects=False,
                accept="application/json",
                https_only=True,
            )
            if is_javbus:
                parsed = _parse_javbus_movies(body, ctype)
                result = {
                    "at": _now(), "result": "ok", "result_label": RESULT_LABELS["ok"],
                    "transport_status": "available", "transport_label": _TRANSPORT_LABELS["available"],
                    "auth_status": "verified", "auth_label": _AUTH_LABELS["verified"],
                    "scope_status": "unknown", "scope_label": _SCOPE_LABELS["unknown"],
                    "http_status": 200,
                    "message": (f"JavBus API 列表响应有效（第 {parsed['current_page']} 页，"
                                f"{parsed['movie_count']} 条）；未访问详情或磁力接口"),
                    "advice": "", "duration_ms": int((time.monotonic() - started) * 1000),
                }
            else:
                parsed = _parse_health(body, ctype)
                auth = parsed["auth_status"]
                scope = parsed["scope_status"]
                if auth == "denied":
                    result = _fail_result("auth_denied", "健康契约明确返回鉴权被拒绝", transport="available", auth="denied", scope=scope,
                                          advice="检查访问令牌权限与授权范围；不要改用资源接口或代理轮换。")
                elif not parsed["ok"]:
                    result = _fail_result("service_unavailable", "服务报告当前不可用", transport="available", auth=auth, scope=scope,
                                          advice="等待服务恢复后由管理员手动重试；不要连续检查。")
                else:
                    result = {
                        "at": _now(), "result": "ok", "result_label": RESULT_LABELS["ok"],
                        "transport_status": "available", "transport_label": _TRANSPORT_LABELS["available"],
                        "auth_status": auth, "auth_label": _AUTH_LABELS.get(auth, auth),
                        "scope_status": scope, "scope_label": _SCOPE_LABELS.get(scope, scope),
                        "http_status": 200, "message": "健康契约响应有效；未访问资源接口",
                        "advice": "", "duration_ms": int((time.monotonic() - started) * 1000),
                    }
        except ValueError as exc:
            advice = ("确认服务实现符合 JavBus API 的 /api/movies 列表契约。"
                      if is_javbus else "确认服务实现符合 metadata_health_v1 非内容健康契约。")
            result = _fail_result("response_invalid", str(exc), transport="available", advice=advice)
        except safefetch.SafeFetchError as exc:
            code = exc.code
            if is_javbus:
                if code == "access_restricted" and exc.status in (401, 403):
                    result = _fail_result("auth_denied", "JavBus API 拒绝访问（HTTP 401/403）", http_status=exc.status, transport="available", auth="denied",
                                          advice="检查访问令牌是否正确、是否过期，并确认请求头为 j-auth-token；不要绕过访问限制。")
                elif code == "rate_limited":
                    result = _fail_result("rate_limited", "JavBus API 检查被限流", http_status=429, transport="available",
                                          advice="等待冷却结束后再由管理员手动重试，不要连续检查。")
                elif code == "redirect_blocked":
                    result = _fail_result("auth_denied", "JavBus API 返回登录跳转；令牌未被接受", http_status=exc.status, transport="available", auth="denied",
                                          advice="检查访问令牌是否正确、是否过期，并确认请求头为 j-auth-token；不要绕过登录。")
                elif code == "timeout":
                    result = _fail_result("timeout", "JavBus API 检查超时", advice="检查网络与源站可用性后再手动重试。")
                elif code == "network_error" or code == "dns_error":
                    result = _fail_result("unreachable", "无法连接到 JavBus API 源站", transport="offline",
                                          advice="检查域名解析、TLS 与网络；不要通过代理轮换绕过。")
                elif code in ("blocked_address", "blocked_port", "invalid_scheme", "credentials_in_url", "invalid_url", "invalid_port"):
                    result = _fail_result("blocked", "源站地址或协议未通过安全校验",
                                          advice="仅允许 HTTPS/443 的公网源站；内网、回环、保留地址与非法端口会被拒绝。")
                elif code == "too_large":
                    result = _fail_result("response_invalid", "JavBus API 列表响应超过大小上限", transport="available",
                                          advice="列表响应应保持在 256 KiB 以内。")
                elif code in ("http_error", "redirect_invalid", "redirect_limit"):
                    status = exc.status
                    if status and status >= 500:
                        result = _fail_result("service_unavailable", "JavBus API 返回 5xx", http_status=status, transport="available",
                                              advice="等待服务恢复后由管理员手动重试。")
                    elif status == 404:
                        result = _fail_result("response_invalid", "JavBus API 列表路径不存在（HTTP 404）", http_status=404, transport="available",
                                              advice="确认源站是 JavBus API 且实现了 /api/movies。")
                    else:
                        result = _fail_result("response_invalid", "JavBus API 返回非成功状态", http_status=status, transport="available",
                                              advice="确认 JavBus API 列表路径与令牌；不要尝试详情或磁力接口。")
                else:
                    result = _fail_result("response_invalid", "JavBus API 检查失败", http_status=exc.status, transport="unknown",
                                          advice="确认 JavBus API 列表契约与网络配置。")
            else:
                if code == "access_restricted" and exc.status in (401, 403):
                    result = _fail_result("auth_denied", "健康检查被拒绝（HTTP 401/403）", http_status=exc.status, transport="available", auth="denied",
                                          advice="检查访问令牌权限与授权范围；不要绕过访问限制。")
                elif code == "rate_limited":
                    result = _fail_result("rate_limited", "健康检查被限流", http_status=429, transport="available",
                                          advice="等待冷却结束后再由管理员手动重试，不要连续检查。")
                elif code == "redirect_blocked":
                    result = _fail_result("response_invalid", "健康检查返回了跳转；未跟随", transport="available",
                                          advice="外部 API 不允许跳转；确认源站与健康路径正确。")
                elif code == "timeout":
                    result = _fail_result("timeout", "健康检查超时", advice="检查网络与源站可用性后再手动重试。")
                elif code == "network_error" or code == "dns_error":
                    result = _fail_result("unreachable", "无法连接到源站", transport="offline",
                                          advice="检查域名解析、TLS 与网络；不要通过代理轮换绕过。")
                elif code in ("blocked_address", "blocked_port", "invalid_scheme", "credentials_in_url", "invalid_url", "invalid_port"):
                    result = _fail_result("blocked", "源站地址或协议未通过安全校验",
                                          advice="仅允许 HTTPS/443 的公网源站；内网、回环、保留地址与非法端口会被拒绝。")
                elif code == "too_large":
                    result = _fail_result("response_invalid", "健康响应超过大小上限", transport="available",
                                          advice="健康契约响应应保持在 64 KiB 以内。")
                elif code in ("http_error", "redirect_invalid", "redirect_limit"):
                    status = exc.status
                    if status and status >= 500:
                        result = _fail_result("service_unavailable", "源站返回 5xx", http_status=status, transport="available",
                                              advice="等待服务恢复后由管理员手动重试。")
                    else:
                        result = _fail_result("response_invalid", "健康检查返回非成功状态", http_status=status, transport="available",
                                              advice="确认健康检查路径与契约实现；不要尝试资源接口。")
                else:
                    result = _fail_result("response_invalid", "健康检查失败", http_status=exc.status, transport="unknown",
                                          advice="确认健康检查契约与网络配置。")
        except Exception:  # noqa: BLE001 - never persist raw exception text
            message = "JavBus API 检查失败" if is_javbus else "健康检查失败"
            advice = ("确认 JavBus API 列表契约与网络配置。" if is_javbus else "确认健康检查契约与网络配置。")
            result = _fail_result("response_invalid", message, advice=advice)
        if result.get("duration_ms") is None:
            result["duration_ms"] = int((time.monotonic() - started) * 1000)
        result["credential_revision"] = int(meta.get("credential_revision") or 0)
        if is_javbus:
            if result.get("auth_status") == "denied":
                meta["authorization_status"] = "unknown"
                meta["authorization_verified_at"] = 0
        else:
            scope = str(result.get("scope_status") or "unknown")
            if scope in ("verified", "revoked"):
                meta["authorization_status"] = "verified" if scope == "verified" else "revoked"
                meta["authorization_verified_at"] = _now() if scope == "verified" else 0
            elif result.get("auth_status") == "denied":
                meta["authorization_status"] = "unknown"
                meta["authorization_verified_at"] = 0
        meta["last_check"] = result
        meta["evidence_version"] = int(meta.get("evidence_version") or 0) + 1
        meta["updated_at"] = _now()
        _save_meta(meta)
        _sync_formal_after_check(meta, result, actor)
        _audit(actor, "check_candidate", result["result"], result["message"])
        return public_state(refresh=True)
    finally:
        _check_lock.release()
