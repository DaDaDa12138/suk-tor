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
        "limits": "候选连接不参与采集、不生成来源、不写种子库、不计入可用来源统计；仅管理员可见。",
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


def _audit(actor: str, action: str, result: str, detail: str = "") -> None:
    try:
        with db.session() as conn:
            conn.execute(
                "INSERT INTO audit_events(at, actor, action, target, result, detail) VALUES(?,?,?,?,?,?)",
                (_now(), _clean_text(actor, 80) or "system", _clean_text(action, 80),
                 "external_api_candidate", _clean_text(result, 80), _clean_text(detail, 240)),
            )
    except Exception:  # noqa: BLE001 - audit failure must not leak or crash config writes
        pass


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
    return {
        "name": name,
        "service_type": service_type,
        "service_version": service_version,
        "origin": origin,
        "role": role,
        "authorization_status": auth_status,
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
    _audit(actor, "clear_credential", "ok", "候选连接访问令牌已清除")
    return public_state(refresh=True)


def clear_candidate(confirm: bool, actor: str = "system") -> dict[str, Any]:
    if not confirm:
        raise ValueError("清除候选连接需要显式确认")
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
        _audit(actor, "check_candidate", result["result"], result["message"])
        return public_state(refresh=True)
    finally:
        _check_lock.release()
