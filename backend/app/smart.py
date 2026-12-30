"""One-click smart download: validate, probe, select and submit exactly one version.

The server owns the decision. Scope tokens bind the current feed filter semantics
to a signed, expiring, user-bound payload; request_id binds idempotency to one
request fingerprint. No failure path creates deferred authorizations or retries.
"""
from __future__ import annotations

import asyncio
import base64
import hashlib
import hmac
import json
import logging
import secrets
import time
import weakref
from typing import Any, Iterable

from . import auth, db, deferred, discovery, fallback, qbit, redact, repo, repo_list, selector, settings_store, sources

logger = logging.getLogger(__name__)

GIB = 1024**3
PROBE_TTL = 300
POOL_MAX = 24
PROBE_TOTAL_MAX = 48
CANDIDATE_READ_MAX = 2000
PROBE_TIMEOUT = 8.0
SCOPE_TTL = 600
SCOPE_VERSION = 4
PROBE_CACHE_MAX = 256
OP_STALE_SEC = 120
OP_RETENTION_DAYS = 30
OP_KEEP = 500
OP_POLICY_VERSION = 4
OP_UNRESOLVED = ("in_progress", "uncertain")
OP_STATUSES = (
    "in_progress", "sent", "already_present", "not_sent", "uncertain",
    "no_eligible", "no_live", "unknown", "duplicate_review", "unresolved_conflict",
    "evidence_changed", "scope_changed", "target_changed", "failed",
    # v2026-12-23r: oversize confirm is a two-step exchange, never a submit.
    "confirmation_required", "oversize_available", "confirmation_invalid",
)
SUBMIT_DISPOSITIONS = ("", "not_attempted", "confirmed_not_sent", "may_have_submitted", "confirmed_present")
MANUAL_UNCERTAIN_PREFIX = "手动发送结果未确认"
_LOCAL_MANUAL_UNCERTAIN: dict[str, dict[str, Any]] = {}
SCOPE_SORTS = ("date", "published", "first_seen", "source_order", "added", "rating", "seeders", "leechers", "size", "discovered")

SCOPE_KEYS = (
    "q", "category", "scope", "min_seeders", "cover", "min_size", "max_size",
    "source_id", "filter", "days", "tag", "maker", "min_rating", "max_rating",
    "unrated", "lang", "hide_downloaded", "hide_viewed", "include_downloaded",
    "min_year", "preferred", "all_versions", "sort", "hide_before",
    "window_anchor", "history", "discover", "watch",
)

_probe_cache: dict[str, dict[str, int]] = {}
_probe_locks: "weakref.WeakKeyDictionary[asyncio.AbstractEventLoop, asyncio.Lock]" = weakref.WeakKeyDictionary()


def _probe_lock() -> asyncio.Lock:
    loop = asyncio.get_running_loop()
    lock = _probe_locks.get(loop)
    if lock is None:
        lock = asyncio.Lock()
        _probe_locks[loop] = lock
    return lock


def reset_probe_cache() -> None:
    _probe_cache.clear()
    _probe_locks.clear()


def normalize_scope(params: dict[str, Any]) -> dict[str, Any]:
    def _int(name: str, default: int = 0) -> int:
        try:
            return int(params.get(name) if params.get(name) is not None else default)
        except (TypeError, ValueError):
            return default

    def _float(name: str, default: float = 0.0) -> float:
        try:
            return float(params.get(name) if params.get(name) is not None else default)
        except (TypeError, ValueError):
            return default

    def _bool(name: str) -> bool:
        value = params.get(name)
        if isinstance(value, str):
            return value.lower() in ("1", "true", "yes", "on")
        return bool(value)

    filter_id = str(params.get("filter") or "")
    lang = str(params.get("lang") or "")
    preferred = str(params.get("preferred") or "")
    history = str(params.get("history") or "")
    if history not in HISTORY_FILTERS:
        history = ""
    qb_sig = str(params.get("qb_sig") or "")
    sort = str(params.get("sort") or "date")
    source_id = _int("source_id")
    try:
        discover = discovery.normalize_discover(params.get("discover"))
    except ValueError:
        discover = ""
    days = min(365, max(0, _int("days")))
    if discover:
        days = max(1, min(30, days or 7))
        sort = "discovered" if "discovered" in SCOPE_SORTS else sort
    # source_order is a JavDB site-list order only; every other view uses date.
    if sort == "source_order":
        src = sources.get_source(source_id) if source_id > 0 else None
        if not src or (src.get("kind") or "nyaa") != "javdb":
            sort = "date"
    if sort not in SCOPE_SORTS:
        sort = "date"
    window_anchor = 0
    if days > 0:
        window_anchor = max(0, _int("window_anchor")) or int(time.time())
    return {
        "q": str(params.get("q") or "").strip(),
        "category": str(params.get("category") or ""),
        "scope": str(params.get("scope") or ""),
        "min_seeders": max(0, _int("min_seeders")),
        "cover": str(params.get("cover") or "any"),
        "min_size": max(0, _int("min_size")),
        "max_size": max(0, _int("max_size")),
        "source_id": source_id if source_id > 0 else 0,
        "filter": filter_id if filter_id in ("0", "1", "2") else "",
        "days": days,
        "tag": str(params.get("tag") or "").strip()[:40],
        "maker": str(params.get("maker") or "").strip()[:80],
        "min_rating": min(5.0, max(0.0, _float("min_rating"))),
        "max_rating": min(5.0, max(0.0, _float("max_rating"))),
        "unrated": _bool("unrated"),
        "lang": lang if lang in ("zh", "src") else "",
        "hide_downloaded": _bool("hide_downloaded"),
        "hide_viewed": _bool("hide_viewed"),
        "include_downloaded": _bool("include_downloaded"),
        "min_year": min(2100, max(0, _int("min_year"))),
        "preferred": preferred if preferred in ("preferred", "excluded") else "",
        "all_versions": _bool("all_versions"),
        "sort": sort,
        "hide_before": max(0, _int("hide_before")),
        "window_anchor": window_anchor,
        "history": history,
        "discover": discover,
        "watch": _bool("watch"),
        "watch_rev": (str(params.get("watch_rev") or "")[:32] if _bool("watch") else ""),
        "qb_sig": qb_sig if history == "in_qb" and len(qb_sig) == 16 else "",
    }


def _b64e(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def _b64d(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def _scope_sig(body: str) -> str:
    key = hashlib.sha256(auth._sign_key() + b"suk.smart.scope.v1").digest()
    return hmac.new(key, body.encode("ascii"), hashlib.sha256).hexdigest()[:40]


HISTORY_FILTERS = ("no_history", "same_code_new", "in_qb", "current", "other", "unknown", "not_current")
CONFIRM_TTL = 300
CONFIRM_VERSION = 1


def _confirm_sig(body: str) -> str:
    key = hashlib.sha256(auth._sign_key() + b"suk.smart.oversize.v1").digest()
    return hmac.new(key, body.encode("ascii"), hashlib.sha256).hexdigest()[:40]


def scope_digest(scope_token: str) -> str:
    """Stable, non-reversible reference to the scope token a confirm is bound to."""
    return hashlib.sha256(str(scope_token or "").encode("utf-8")).hexdigest()[:32]


def mint_confirmation_token(*, user: str, infohash: str, source_id: int, size_bytes: int,
                            evidence_rev: str, scope_token: str, target_fp: str,
                            now: int | None = None, ttl: int = CONFIRM_TTL) -> tuple[str, int]:
    """Short-lived token binding one oversize confirm to its exact context.

    It is not a bypass switch: every bound value (user, hash, source, size,
    evidence revision, scope, qB target) is re-checked when it is redeemed.
    """
    now = int(now if now is not None else time.time())
    payload = {
        "v": CONFIRM_VERSION, "exp": now + ttl, "u": str(user or ""),
        "h": str(infohash or "").lower(), "s": int(source_id or 0),
        "z": int(size_bytes or 0), "r": str(evidence_rev or ""),
        "q": scope_digest(scope_token), "t": str(target_fp or ""),
    }
    body = _b64e(json.dumps(payload, ensure_ascii=False, separators=(",", ":"), sort_keys=True).encode("utf-8"))
    return body + "." + _confirm_sig(body), now + ttl


def verify_confirmation_token(token: str, user: str, *, now: int | None = None) -> dict[str, Any] | None:
    try:
        body, sig = str(token or "").split(".", 1)
    except ValueError:
        return None
    if not body or not hmac.compare_digest(_confirm_sig(body), sig):
        return None
    try:
        payload = json.loads(_b64d(body))
    except Exception:  # noqa: BLE001
        return None
    if not isinstance(payload, dict) or int(payload.get("v") or 0) != CONFIRM_VERSION:
        return None
    now = int(now if now is not None else time.time())
    if int(payload.get("exp") or 0) <= now:
        return None
    if str(payload.get("u") or "") != str(user or ""):
        return None
    return payload


def mint_scope_token(user: str, mode: str, target: str, scope: dict[str, Any], *, ttl: int = SCOPE_TTL, now: int | None = None) -> tuple[str, int]:
    now = int(now if now is not None else time.time())
    payload = {"v": SCOPE_VERSION, "exp": now + ttl, "u": user, "mode": mode, "target": target, "scope": scope}
    body = _b64e(json.dumps(payload, ensure_ascii=False, separators=(",", ":"), sort_keys=True).encode("utf-8"))
    return body + "." + _scope_sig(body), now + ttl


def verify_scope_token(token: str, user: str, *, now: int | None = None) -> dict[str, Any] | None:
    try:
        body, sig = str(token or "").split(".", 1)
    except ValueError:
        return None
    if not body or not hmac.compare_digest(_scope_sig(body), sig):
        return None
    try:
        payload = json.loads(_b64d(body))
    except Exception:  # noqa: BLE001
        return None
    if not isinstance(payload, dict) or int(payload.get("v") or 0) != SCOPE_VERSION:
        return None
    now = int(now if now is not None else time.time())
    if int(payload.get("exp") or 0) <= now:
        return None
    if str(payload.get("u") or "") != user:
        return None
    return payload


def _scope_list_kwargs(scope: dict[str, Any], code_key: str, infohash: str) -> dict[str, Any]:
    """Shared feed-filter kwargs for smart's scope reads (one source of truth)."""
    source_id = int(scope.get("source_id") or 0)
    code_source_id = 0
    if source_id:
        src = sources.get_source(source_id)
        if src and (src.get("kind") or "nyaa") == "javdb":
            code_source_id = source_id
    return dict(
        page=1, query=str(scope.get("q") or ""),
        sort=repo_list.normalize_sort(str(scope.get("sort") or "date"), code_source_id=code_source_id),
        code_source_id=code_source_id,
        category=str(scope.get("category") or ""),
        scope=str(scope.get("scope") or ""),
        min_seeders=int(scope.get("min_seeders") or 0),
        cover=str(scope.get("cover") or "any"),
        min_size=int(scope.get("min_size") or 0),
        max_size=int(scope.get("max_size") or 0),
        code=code_key,
        infohash=infohash,
        source_id=source_id,
        hide_before=int(scope.get("hide_before") or 0),
        hide_downloaded=bool(scope.get("hide_downloaded")),
        hide_viewed=bool(scope.get("hide_viewed")),
        include_downloaded=bool(scope.get("include_downloaded")),
        all_versions=True,
        min_year=int(scope.get("min_year") or 0),
        filter_id=str(scope.get("filter") or ""),
        days=int(scope.get("days") or 0),
        tag=str(scope.get("tag") or ""),
        maker=str(scope.get("maker") or ""),
        min_rating=float(scope.get("min_rating") or 0),
        max_rating=float(scope.get("max_rating") or 0),
        unrated=bool(scope.get("unrated")),
        lang=str(scope.get("lang") or ""),
        preferred=str(scope.get("preferred") or ""),
        window_anchor=int(scope.get("window_anchor") or 0),
        history=str(scope.get("history") or ""),
        discover=str(scope.get("discover") or ""),
        qb_hashes=scope.get("qb_hashes") if isinstance(scope.get("qb_hashes"), list) else None,
        watch_user=str(scope.get("watch_user") or "") if scope.get("watch") else "",
    )


def _scope_read(scope: dict[str, Any], code_key: str, *, limit: int, infohash: str,
                candidate_mode: bool) -> tuple[list[dict[str, Any]], int, bool]:
    kwargs = _scope_list_kwargs(scope, code_key, infohash)
    kwargs["limit"] = limit
    if candidate_mode:
        kwargs["candidate_mode"] = True
    rows, total = repo_list.list_torrents(**kwargs)
    source_id = int(scope.get("source_id") or 0)
    if source_id:
        rows = repo.apply_source_evidence(rows, source_id)
    total = int(total or 0)
    return rows, total, total > len(rows)


def scope_rows_meta(scope: dict[str, Any], code_key: str, *, limit: int = 500,
                    infohash: str = "") -> tuple[list[dict[str, Any]], int, bool]:
    """Rows of one code under the exact feed filter semantics of the scope.

    Returns (rows, total, truncated). The feed applies sort/hide_before before
    pagination; smart must evaluate the same window instead of always using
    "date" and ignoring the client's snapshot boundary.
    """
    return _scope_read(scope, code_key, limit=limit, infohash=infohash, candidate_mode=False)


def scope_candidates_meta(scope: dict[str, Any], code_key: str, *, limit: int = CANDIDATE_READ_MAX,
                          infohash: str = "") -> tuple[list[dict[str, Any]], int, bool]:
    """体积优先的有界候选读取（只按候选体积上界降序取前缀，不读全库）。

    Returns (rows, total, truncated). 与 scope_rows_meta 共用 feed 的全部筛选语义；
    不同点只有读取顺序与有界条数。source 视图的 size 取本源 source_items，
    全局视图的排序体积取该 hash 所有已启用来源的最大 size（体积上界）。
    """
    return _scope_read(scope, code_key, limit=limit, infohash=infohash, candidate_mode=True)


def _candidate_cutoff(rows: list[dict[str, Any]], truncated: bool) -> int:
    """截断读取里最后一行的候选体积上界；未截断时为 0（没有未读候选）。"""
    if not truncated or not rows:
        return 0
    vals = [int(r.get("_cand_order_size") or 0) for r in rows]
    return min(vals) if vals else 0


def scope_rows(scope: dict[str, Any], code_key: str, *, limit: int = 500) -> list[dict[str, Any]]:
    rows, _total, _truncated = scope_rows_meta(scope, code_key, limit=limit)
    return rows


def _overlay(base: dict[str, Any], sid: int, kind: str, via: str) -> dict[str, Any]:
    if via == "owner":
        row = dict(base)
        row["source_id"] = sid
        row["source_kind"] = kind or base.get("source_kind")
        row["evidence_source"] = "global"
        row["evidence_rev"] = repo.evidence_rev(row, None)
        return row
    return repo.apply_source_evidence([dict(base)], sid)[0]


def promote_oversize(ev: dict[str, Any]) -> dict[str, Any]:
    """Treat an explicitly confirmed oversize evaluation as statically eligible.

    Only valid after a redeemed confirmation token bound to this exact
    hash/source/size/evidence revision. Availability still decides sendability.
    """
    if not ev.get("oversize_confirmable"):
        return ev
    out = dict(ev)
    out["eligible"] = True
    out["sendable"] = out.get("availability") == "available"
    reasons = [r for r in (ev.get("reasons") or []) if r != "oversize_confirmation_required"]
    if "oversize_confirmed" not in reasons:
        reasons.append("oversize_confirmed")
    out["reasons"] = reasons
    return out


def _smart_static(ev: dict[str, Any]) -> bool:
    """静态资格：有效 hash、来源/番号匹配、可信体积 1–10 GiB、无大小/身份/范围冲突。
    清晰度、置信度、发布时间、历史完成数均不参与。"""
    return bool(ev.get("eligible"))


def _relations_for_hashes(hashes: list[str], scope_sid: int = 0) -> dict[str, list[dict[str, Any]]]:
    """Batch enabled source relations for many hashes (same semantics as
    selector.source_relations, without one DB session per hash)."""
    out: dict[str, list[dict[str, Any]]] = {}
    if not hashes:
        return out
    with db.session() as conn:
        for start in range(0, len(hashes), 400):
            chunk = hashes[start:start + 400]
            marks = ",".join("?" for _ in chunk)
            rows = conn.execute(
                f"""SELECT si.infohash AS infohash, s.id AS source_id, s.kind AS kind, 'relation' AS via
                      FROM source_items si JOIN sources s ON s.id=si.source_id
                     WHERE si.infohash IN ({marks}) AND s.enabled=1
                    UNION ALL
                    SELECT t.infohash AS infohash, s.id AS source_id, s.kind AS kind, 'owner' AS via
                      FROM torrents t JOIN sources s ON s.id=t.source_id
                     WHERE t.infohash IN ({marks}) AND s.enabled=1
                       AND NOT EXISTS (SELECT 1 FROM source_items sx
                                        WHERE sx.infohash=t.infohash AND sx.source_id=s.id)""",
                tuple(chunk) + tuple(chunk),
            ).fetchall()
            for row in rows:
                sid = int(row["source_id"])
                if scope_sid and sid != scope_sid:
                    continue
                h = str(row["infohash"] or "").lower()
                bucket = out.setdefault(h, [])
                if not any(int(x["source_id"]) == sid for x in bucket):
                    bucket.append({"source_id": sid, "kind": row["kind"] or "", "via": row["via"]})
    return out


def _build_candidates(base_rows: list[dict[str, Any]], scope: dict[str, Any], threshold: int, now: int, only_hash: str | None = None,
                      oversize_ok: set[tuple[str, int]] | None = None) -> list[dict[str, Any]]:
    scope_sid = int(scope.get("source_id") or 0)
    out: list[dict[str, Any]] = []
    seen: set[tuple[str, int]] = set()
    base_by_hash: dict[str, dict[str, Any]] = {}
    for base in base_rows:
        h = str(base.get("infohash") or "").lower()
        if not selector.valid_hash(h) or (only_hash and h != only_hash):
            continue
        base_by_hash.setdefault(h, base)
    relations = _relations_for_hashes(list(base_by_hash), scope_sid)

    # Group source-relation overlays by source so apply_source_evidence runs a
    # bounded number of queries instead of one per candidate.
    grouped: dict[int, list[tuple[str, dict[str, Any], str]]] = {}
    for h, base in base_by_hash.items():
        for rel in relations.get(h, []):
            sid = int(rel["source_id"])
            if (h, sid) in seen:
                continue
            seen.add((h, sid))
            if rel["via"] == "owner":
                row = _overlay(base, sid, str(rel.get("kind") or ""), "owner")
                ev = selector.evaluate([row], {}, threshold=threshold, now=now)[0]
                if oversize_ok and (h, sid) in oversize_ok and ev.get("oversize_confirmable"):
                    ev = promote_oversize(ev)
                out.append({"infohash": h, "source_id": sid, "row": row, "ev": ev, "static_ok": _smart_static(ev)})
            else:
                grouped.setdefault(sid, []).append((h, dict(base), str(rel.get("kind") or "")))
    for sid, entries in grouped.items():
        rows = repo.apply_source_evidence([e[1] for e in entries], sid)
        for (h, _base, _kind), row in zip(entries, rows):
            ev = selector.evaluate([row], {}, threshold=threshold, now=now)[0]
            if oversize_ok and (h, int(sid)) in oversize_ok and ev.get("oversize_confirmable"):
                ev = promote_oversize(ev)
            out.append({"infohash": h, "source_id": sid, "row": row, "ev": ev, "static_ok": _smart_static(ev)})
    return out


def _select_pool(candidates: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], set[str], set[str], bool]:
    """按体积降序选取独立 hash（每 hash 仅一条最佳来源），最多 POOL_MAX 个。
    同体积时优先实测/存储做种更多、hash 更小；清晰度不设配额、不参与排序。"""
    eligible = [c for c in candidates if c["static_ok"]]
    eligible_hashes = {c["infohash"] for c in eligible}
    all_hashes = {c["infohash"] for c in candidates}

    def ckey(c: dict[str, Any]) -> tuple:
        row = c["row"]
        return (
            -int(row.get("size_bytes") or 0),
            -int(row.get("seeders") or 0),
            c["infohash"],
            int(c["source_id"]),
        )

    best_by_hash: dict[str, dict[str, Any]] = {}
    for c in sorted(eligible, key=ckey):
        best_by_hash.setdefault(c["infohash"], c)
    chosen = sorted(best_by_hash, key=lambda h: ckey(best_by_hash[h]))[:POOL_MAX]
    chosen_set = set(chosen)
    pool = [c for c in candidates if c["infohash"] in chosen_set and c["static_ok"]]
    truncated = len(eligible_hashes) > len(chosen_set)
    return pool, eligible_hashes, all_hashes, truncated


def _snapshot_from_candidates(candidates: list[dict[str, Any]], min_size: int,
                              source_filter: int | None = None) -> list[tuple[str, int, int, str]]:
    """Lightweight finalize snapshot: every static-eligible candidate whose size
    is at least `min_size`, keyed by (hash, source, size, send-evidence rev).

    Quality/title/time changes never enter the snapshot; any identity/source/
    size/magnet change does, so a newly appeared larger candidate or a changed
    larger candidate cannot be silently ignored at the final gate.
    """
    out: list[tuple[str, int, int, str]] = []
    for c in candidates:
        if not c["static_ok"]:
            continue
        sid = int(c["source_id"])
        if source_filter is not None and sid != int(source_filter):
            continue
        size = int(c["row"].get("size_bytes") or 0)
        if size < int(min_size):
            continue
        out.append((c["infohash"], sid, size, repo.send_evidence_rev(c["row"], sid)))
    out.sort()
    return out


def _candidate_snapshot(rows: list[dict[str, Any]], scope: dict[str, Any], threshold: int, now: int,
                        min_size: int, source_filter: int | None = None,
                        oversize_ok: set[tuple[str, int]] | None = None) -> list[tuple[str, int, int, str]]:
    candidates = _build_candidates(rows, scope, threshold, now, None, oversize_ok=oversize_ok)
    return _snapshot_from_candidates(candidates, min_size, source_filter)


def _fallback_message(base_result: dict[str, Any]) -> str:
    """User-facing text for a fallback that produced no usable candidate."""
    if not base_result.get("fallback_attempted") or base_result.get("fallback_result") == "ok":
        return ""
    res = str(base_result.get("fallback_result") or "")
    if res in ("no_magnet", "no_work", "identity_mismatch"):
        return "找到页面信息，但没有可核验的磁链/Hash；未发送"
    return "原来源没有合格候选，JavBus 兜底暂时不可用；未发送"


def _fallback_rows(code_key: str, sid: int, limit: int = 200) -> list[dict[str, Any]]:
    """Read back the rows a JavBus fallback just persisted for this source.

    min_seeders=0 on purpose: the fallback candidate has unknown seeders until
    the probe runs, and the feed's seeders filter must not hide it from THIS
    operation.  Source evidence is overlaid by the normal candidate builder.
    """
    rows, _total = repo_list.list_torrents(
        page=1, limit=limit, sort="date", code=code_key, source_id=int(sid),
        include_downloaded=True, all_versions=True, candidate_mode=True,
        min_seeders=0, hide_viewed=False, hide_downloaded=False,
    )
    return rows


def _probe_cache_prune(now: int) -> None:
    ttl = min(PROBE_TTL, selector.LIVE_FRESH_SEC)
    for h, cached in list(_probe_cache.items()):
        age = now - int(cached.get("checked_at") or 0)
        if age < 0 or age > ttl:
            _probe_cache.pop(h, None)
    if len(_probe_cache) <= PROBE_CACHE_MAX:
        return
    oldest = sorted(_probe_cache.items(), key=lambda kv: int(kv[1].get("checked_at") or 0))
    for h, _cached in oldest[: len(_probe_cache) - PROBE_CACHE_MAX]:
        _probe_cache.pop(h, None)


def _probe_entry(stat: Any, default_now: int) -> dict[str, int] | None:
    if not isinstance(stat, dict):
        return None
    vals: dict[str, int] = {}
    for key in ("seeders", "leechers", "completed"):
        value = stat.get(key, 0 if key != "seeders" else None)
        if isinstance(value, bool) or not isinstance(value, int) or value < 0:
            return None
        vals[key] = value
    try:
        checked = int(stat.get("checked_at") or default_now)
    except (TypeError, ValueError):
        return None
    if checked <= 0:
        return None
    vals["checked_at"] = checked
    return vals


async def probe_hashes(hashes: list[str], now: int, *, timeout: float = PROBE_TIMEOUT) -> dict[str, dict[str, int]]:
    result: dict[str, dict[str, int]] = {}
    pending: list[str] = []
    _probe_cache_prune(now)
    for h in dict.fromkeys(hashes):
        cached = _probe_cache.get(h)
        if cached:
            age = now - int(cached.get("checked_at") or 0)
            if 0 <= age <= min(PROBE_TTL, selector.LIVE_FRESH_SEC):
                result[h] = dict(cached)
                continue
        pending.append(h)
    if not pending:
        return result
    lock = _probe_lock()
    try:
        await asyncio.wait_for(lock.acquire(), timeout=timeout)
    except asyncio.TimeoutError:
        logger.warning("smart probe lock busy; returning cached/unknown only")
        return result
    try:
        still: list[str] = []
        for h in pending:
            cached = _probe_cache.get(h)
            if cached:
                age = now - int(cached.get("checked_at") or 0)
                if 0 <= age <= min(PROBE_TTL, selector.LIVE_FRESH_SEC):
                    result[h] = dict(cached)
                    continue
            still.append(h)
        if not still:
            return result
        try:
            found = await asyncio.wait_for(
                selector.live_stats([{"infohash": h} for h in still]), timeout=timeout
            )
        except Exception as exc:  # noqa: BLE001 - timeout/failure is unknown, never zero
            logger.warning("smart probe failed: %s", redact.sanitize_error(exc, 160))
            found = {}
        done = int(time.time())
        for h in still:
            entry = _probe_entry((found or {}).get(h), done)
            if entry is None:
                continue
            _probe_cache[h] = entry
            result[h] = dict(entry)
        _probe_cache_prune(done)
        return result
    finally:
        lock.release()


def _stat_fresh(stat: dict[str, Any] | None, now: int) -> bool:
    if not stat:
        return False
    try:
        checked = int(stat.get("checked_at") or 0)
    except (TypeError, ValueError):
        return False
    if checked <= 0:
        return False
    age = now - checked
    return 0 <= age <= min(PROBE_TTL, selector.LIVE_FRESH_SEC)


def ev_seeders(c: dict[str, Any]) -> int:
    ev = c.get("ev") or {}
    return int(ev.get("seeders") if ev.get("seeders") is not None else c.get("row", {}).get("seeders") or 0)


def _rank_available(candidates: list[dict[str, Any]], stats: dict[str, dict[str, int]], threshold: int, now: int) -> tuple[list[dict[str, Any]], set[str], set[str]]:
    conf_rank = {"high": 3, "medium": 2, "low": 1}
    available: list[dict[str, Any]] = []
    unknown_hashes: set[str] = set()
    available_hashes: set[str] = set()
    for c in candidates:
        h = c["infohash"]
        stat = stats.get(h)
        if not _stat_fresh(stat, now):
            # Missing, timed out, or older than the 300s probe freshness bound:
            # unknown, never treated as zero seeders or a fresh result.
            unknown_hashes.add(h)
            continue
        ev = selector.evaluate([c["row"]], {h: stat}, threshold=threshold, now=now)[0]
        if c.get("oversize_ok") and ev.get("oversize_confirmable"):
            ev = promote_oversize(ev)
        c["ev"] = ev
        if not _smart_static(ev):
            continue
        if ev.get("availability") == "available" and ev_seeders(c) >= threshold:
            available_hashes.add(h)
            available.append(c)
    def key(c: dict[str, Any]) -> tuple:
        row = c["row"]
        return (
            -int(row.get("size_bytes") or 0),
            -int(ev_seeders(c)),
            c["infohash"],
            int(c["source_id"]),
        )
    available.sort(key=key)
    return available, available_hashes, unknown_hashes


def _selected_payload(c: dict[str, Any], row: dict[str, Any], ev: dict[str, Any], source_name: str) -> dict[str, Any]:
    return {
        "code": row.get("code") or row.get("code_key") or "",
        "code_key": row.get("code_key") or "",
        "infohash": c["infohash"],
        "source_id": int(c["source_id"]),
        "evidence_rev": str(row.get("evidence_rev") or ""),
        "source_name": redact.sanitize_error(source_name or f"来源 #{c['source_id']}", limit=80),
        "quality_label": ev.get("quality_label") or "",
        "quality_evidence": ev.get("quality_evidence") or [],
        "quality_confidence": ev.get("quality_confidence") or "",
        "size_bytes": int(row.get("size_bytes") or 0),
        "seeders": int(ev.get("seeders") or 0),
        "checked_at": ev.get("checked_at"),
    }


def _op_get(request_id: str) -> dict[str, Any] | None:
    with db.session() as conn:
        row = conn.execute("SELECT * FROM smart_operations WHERE request_id=?", (request_id,)).fetchone()
    return dict(row) if row else None


def _json_or_empty(raw: Any) -> dict[str, Any]:
    try:
        data = json.loads(raw or "{}")
    except Exception:  # noqa: BLE001
        return {}
    return data if isinstance(data, dict) else {}


def _prune_operations(now: int) -> None:
    """保留未完成/未确认记录与最近 OP_KEEP 条，只清理早已解决的旧记录。"""
    cutoff = now - OP_RETENTION_DAYS * 86400
    try:
        with db.session() as conn:
            conn.execute(
                """DELETE FROM smart_operations
                   WHERE status NOT IN ('in_progress','uncertain')
                     AND COALESCE(resolved_at, updated_at) < ?
                     AND request_id NOT IN (
                         SELECT request_id FROM smart_operations
                          WHERE status NOT IN ('in_progress','uncertain')
                          ORDER BY COALESCE(resolved_at, updated_at) DESC LIMIT ?
                     )""",
                (cutoff, OP_KEEP),
            )
    except Exception:  # noqa: BLE001 - retention must never block a send
        logger.warning("smart operation retention cleanup failed")


def _target_config(client: Any = None) -> tuple[dict[str, Any], str]:
    """Public target description + config revision (never a password/API key).

    快照来自持久化设置，不采信调用方自报的 client 属性。
    """
    snap = settings_store.qbit_config_snapshot()
    return dict(snap["target"]), snap["config_fp"]


def _target_identity(client: Any = None) -> tuple[dict[str, Any], str, str, str]:
    """(target, config_fp, target_fp, auth_fp) from the authoritative settings.

    target_fp covers the destination identity (normalized URL + savepath +
    category); auth_fp is a keyed one-way digest of the active credential
    revision (username + password + API key + auth mode).  Both are HMACs
    keyed by secret.key, so they are stable across processes and reveal
    nothing about the secrets.
    """
    snap = settings_store.qbit_config_snapshot()
    return dict(snap["target"]), snap["config_fp"], snap["target_fp"], snap["auth_fp"]


def _target_changed(client: Any, config_fp: str) -> bool:
    if not config_fp:
        return True
    _target, current, _tf, _af = _target_identity(None)
    return not hmac.compare_digest(current, config_fp)


def _client_current(client: Any, snapshot: dict[str, Any] | None = None) -> bool:
    """True when the qB client about to be used matches current settings."""
    try:
        return settings_store.qbit_client_matches(client, snapshot)
    except Exception:  # noqa: BLE001
        return False


def _new_owner() -> str:
    return secrets.token_hex(8)


def _op_start(request_id: str, user: str, fingerprint: str, mode: str, code_key: str, infohash: str, now: int,
              *, target: dict[str, Any] | None = None, config_fp: str = "",
              target_fp: str = "", auth_fp: str = "", owner: str = "",
              scope: dict[str, Any] | None = None) -> bool:
    _prune_operations(now)
    try:
        with db.session() as conn:
            conn.execute(
                """INSERT INTO smart_operations(request_id,user,fingerprint,mode,code_key,infohash,status,
                       result_json,created_at,updated_at,stage,selected_json,target_json,config_fp,
                       scope_json,summary_json,policy_version,owner_token,heartbeat_at,target_fp,auth_fp)
                   VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (request_id, user, fingerprint, mode, code_key, infohash, "in_progress", "{}", now, now,
                 "preparing", "{}", json.dumps(target or {}, ensure_ascii=False), config_fp,
                 json.dumps(scope or {}, ensure_ascii=False), "{}", OP_POLICY_VERSION,
                 owner, now, target_fp, auth_fp),
            )
        return True
    except Exception:  # noqa: BLE001 - unique constraint = concurrent duplicate
        return False


def _op_stage(request_id: str, owner: str, stage: str, now: int) -> bool:
    """CAS: only the current owner may advance an in-progress operation."""
    try:
        with db.session() as conn:
            cur = conn.execute(
                """UPDATE smart_operations SET stage=?, heartbeat_at=?, updated_at=?
                    WHERE request_id=? AND status='in_progress' AND owner_token=?
                      AND stage IN ('', 'preparing', 'probing', 'selecting')""",
                (stage, now, now, request_id, owner),
            )
            return cur.rowcount == 1
    except Exception:  # noqa: BLE001
        logger.exception("smart stage persistence failed")
        return False


def _op_before_submit(request_id: str, owner: str, selected: dict[str, Any], summary: dict[str, Any],
                      scope: dict[str, Any], target: dict[str, Any], config_fp: str,
                      target_fp: str, auth_fp: str, now: int) -> bool:
    """Persist the chosen version + target snapshot BEFORE any qB write (owner CAS)."""
    try:
        with db.session() as conn:
            cur = conn.execute(
                """UPDATE smart_operations
                      SET stage='before_submit', selected_json=?, selected_infohash=?,
                          selected_source_id=?, evidence_rev=?, summary_json=?, scope_json=?,
                          target_json=?, config_fp=?, target_fp=?, auth_fp=?, check_at=?,
                          heartbeat_at=?, updated_at=?
                    WHERE request_id=? AND status='in_progress' AND owner_token=?
                      AND stage IN ('', 'preparing', 'probing', 'selecting')""",
                (
                    json.dumps(selected, ensure_ascii=False),
                    str(selected.get("infohash") or ""),
                    int(selected.get("source_id") or 0),
                    str(selected.get("evidence_rev") or ""),
                    json.dumps(summary, ensure_ascii=False),
                    json.dumps(scope, ensure_ascii=False),
                    json.dumps(target, ensure_ascii=False),
                    config_fp, target_fp, auth_fp, now, now, now, request_id, owner,
                ),
            )
            return cur.rowcount == 1
    except Exception:  # noqa: BLE001
        logger.exception("smart before-submit persistence failed")
        return False


def _op_mark_submitting(request_id: str, owner: str, now: int) -> bool:
    """The single submitting transition; also the submit permission."""
    try:
        with db.session() as conn:
            cur = conn.execute(
                """UPDATE smart_operations SET stage='submitting', heartbeat_at=?, updated_at=?
                    WHERE request_id=? AND status='in_progress' AND owner_token=?
                      AND stage='before_submit'""",
                (now, now, request_id, owner),
            )
            return cur.rowcount == 1
    except Exception:  # noqa: BLE001
        logger.exception("smart submitting stage persistence failed")
        return False


def _submit_disposition(status: str, stage: str) -> str:
    """Whether the qB add call may have been attempted, from status + persisted stage.

    Only the single before_submit -> submitting CAS grants the add permit, so a
    pre-submit stage proves the seed never reached qB.  Legacy rows with no
    stage evidence return "" and must not be auto-retried by the UI.
    """
    if status in ("sent", "already_present"):
        return "confirmed_present"
    if status == "not_sent":
        return "confirmed_not_sent" if stage == "not_sent" else ""
    if status in ("in_progress", "uncertain", "unknown"):
        # An empty stage is the pre-stage-column default: no trustworthy
        # evidence either way, so it is never promoted to "not attempted".
        if stage in PRE_SUBMIT_STAGES:
            return "not_attempted"
        if stage == "submitting" or status == "uncertain":
            return "may_have_submitted"
        return ""
    # These outcomes are produced before the add permit is ever acquired.
    if status in ("no_eligible", "no_live", "duplicate_review", "unresolved_conflict",
                  "evidence_changed", "scope_changed", "target_changed",
                  "confirmation_required", "oversize_available", "confirmation_invalid"):
        return "not_attempted"
    # Other terminal non-sent outcomes are proven pre-submit only when the
    # persisted stage is one of the trusted pre-submit stages. Legacy rows
    # whose stage is "done"/"" carry no such proof.
    return "not_attempted" if stage in PRE_SUBMIT_STAGES else ""


def _op_finish(request_id: str, owner: str, result: dict[str, Any], now: int) -> bool:
    """Owner-CAS finish. sent/already_present are terminal and never downgraded."""
    status = str(result.get("status") or "failed")
    error = result.get("error")
    safe_error = redact.sanitize_error(error, 240) if error else None
    try:
        with db.session() as conn:
            row = conn.execute(
                "SELECT stage FROM smart_operations WHERE request_id=? AND owner_token=? AND status='in_progress'",
                (request_id, owner),
            ).fetchone()
            if not row:
                return False
            stage = str(row["stage"] or "")
            disposition = str(result.get("submit_disposition") or "") or _submit_disposition(status, stage)
            if disposition not in SUBMIT_DISPOSITIONS:
                disposition = ""
            result = {**result, "submit_disposition": disposition}
            cur = conn.execute(
                """UPDATE smart_operations
                      SET status=?, result_json=?, stage=?, last_error=?, resolved_at=?,
                          updated_at=?, heartbeat_at=?, submit_disposition=?
                    WHERE request_id=? AND owner_token=? AND status='in_progress'""",
                (status, json.dumps(result, ensure_ascii=False),
                 "uncertain" if status == "uncertain" else "done",
                 safe_error, now, now, now, disposition, request_id, owner),
            )
            return cur.rowcount == 1
    except Exception:  # noqa: BLE001
        logger.exception("smart operation finish persistence failed")
        return False


# Stages that provably cannot have reached the qB add call.  A stale row in
# one of these may be settled as "not sent"; "submitting" and any legacy /
# unknown stage must stay uncertain (it may already have reached qB).
PRE_SUBMIT_STAGES = ("preparing", "probing", "selecting", "before_submit")


def _op_settle_stale(request_id: str, owner: str, now: int) -> bool:
    """CAS-settle a heartbeat-stale operation that never reached the submit gate.

    Only pre-submit stages qualify: the single submitting transition is an
    atomic CAS from before_submit, so once the old owner lost the heartbeat
    race and this UPDATE matches, the old execution can no longer obtain the
    submit permit.  submitting/unknown stages are left untouched (uncertain
    when read) — a timeout must never be treated as proof of "not sent".
    """
    error = "上次处理在提交前中断，未提交种子；可以重新发起"
    result = {"request_id": request_id, "status": "not_sent", "stage": "not_sent",
              "submit_disposition": "confirmed_not_sent", "error": error}
    try:
        with db.session() as conn:
            cur = conn.execute(
                """UPDATE smart_operations
                      SET status='not_sent', stage='not_sent', result_json=?, last_error=?,
                          submit_disposition='confirmed_not_sent', resolved_at=?, updated_at=?
                    WHERE request_id=? AND status='in_progress' AND COALESCE(owner_token,'')=?
                      AND COALESCE(heartbeat_at, updated_at) <= ?
                      AND stage IN ('preparing', 'probing', 'selecting', 'before_submit')""",
                (json.dumps(result, ensure_ascii=False), error, now, now,
                 request_id, owner, now - OP_STALE_SEC),
            )
            return cur.rowcount == 1
    except Exception:  # noqa: BLE001
        logger.exception("stale smart operation settlement failed")
        return False


def _ownership_lost(request_id: str, fallback: str) -> dict[str, Any]:
    """Result when this owner no longer holds the in_progress row."""
    op = _op_get(request_id)
    if op and str(op.get("status") or "") != "in_progress":
        prior = _op_prior(op)
        if prior:
            return prior
    # Ownership is uncertain: never claim the seed was not submitted.
    return {"request_id": request_id, "status": "unknown", "submit_disposition": "", "error": fallback}


def _op_prior(op: dict[str, Any]) -> dict[str, Any] | None:
    data = _json_or_empty(op.get("result_json"))
    if not data:
        return None
    data["request_id"] = op["request_id"]
    data["replayed"] = True
    if not data.get("submit_disposition"):
        # Legacy rows have no persisted disposition: never infer it from a
        # historical terminal stage (they stay "去向未记录").
        data["submit_disposition"] = str(op.get("submit_disposition") or "")
    return data


def _op_public(op: dict[str, Any]) -> dict[str, Any]:
    result = _json_or_empty(op.get("result_json"))
    error = op.get("last_error") or result.get("error")
    selected = _json_or_empty(op.get("selected_json"))
    if not isinstance(selected, dict) or not selected.get("infohash"):
        selected = result.get("selected") or {}
    target = _json_or_empty(op.get("target_json"))
    summary = _json_or_empty(op.get("summary_json"))
    if not isinstance(summary, dict) or not summary:
        summary = result.get("candidate_summary") or {}
    status = str(op.get("status") or "")
    stage = str(op.get("stage") or "")
    disposition = str(op.get("submit_disposition") or "") or str(result.get("submit_disposition") or "")
    if not disposition and status == "in_progress":
        # Only a live row's current stage is evidence; historical terminal rows
        # without a persisted disposition remain explicitly unknown.
        disposition = _submit_disposition(status, stage)
    out: dict[str, Any] = {
        "request_id": op.get("request_id"),
        "status": status,
        "stage": stage,
        "submit_disposition": disposition,
        "mode": op.get("mode"),
        "code_key": op.get("code_key") or "",
        "infohash": op.get("infohash") or "",
        "created_at": op.get("created_at"),
        "updated_at": op.get("updated_at"),
        "check_at": op.get("check_at"),
        "resolved_at": op.get("resolved_at"),
        "selected": selected or {},
        "target": target or {},
        "summary": summary or {},
        "result": result,
        "error": redact.sanitize_error(error, 240) if error else "",
        "policy_version": int(op.get("policy_version") or 0),
    }
    return out


def list_operations(user: str, *, limit: int = 30, offset: int = 0, status: str = "",
                    code_key: str = "", request_ids: list[str] | None = None,
                    legacy_lowercase_fallback: bool = False) -> dict[str, Any]:
    limit = max(1, min(100, int(limit or 30)))
    offset = max(0, int(offset or 0))
    where = ["user=?"]
    args: list[Any] = [user]
    if status and status in OP_STATUSES:
        where.append("status=?")
        args.append(status)
    if code_key:
        where.append("code_key=?")
        args.append(str(code_key).strip().upper())
    if request_ids:
        clean = [str(rid) for rid in request_ids if str(rid or "").strip()][:40]
        if clean:
            keys = []
            for rid in dict.fromkeys(clean):
                if legacy_lowercase_fallback and rid != rid.lower():
                    # Resolve identity within this user before applying status/code filters.
                    keys.append("COALESCE((SELECT request_id FROM smart_operations WHERE user=? AND request_id=?), ?)")
                    args.extend((user, rid, rid.lower()))
                else:
                    keys.append("?")
                    args.append(rid)
            where.append("request_id IN (" + ",".join(keys) + ")")
    sql_where = " AND ".join(where)
    with db.session() as conn:
        total = int(conn.execute(f"SELECT COUNT(*) AS c FROM smart_operations WHERE {sql_where}", args).fetchone()["c"])
        if len(where) == 1:  # Only the user constraint applies.
            global_total = total
        else:
            global_total = int(conn.execute("SELECT COUNT(*) AS c FROM smart_operations WHERE user=?", [user]).fetchone()["c"])
        rows = conn.execute(
            f"SELECT * FROM smart_operations WHERE {sql_where} ORDER BY CASE WHEN status IN ('in_progress','uncertain') THEN 0 ELSE 1 END, updated_at DESC, created_at DESC LIMIT ? OFFSET ?",
            [*args, limit, offset],
        ).fetchall()
    return {"ok": True, "items": [_op_public(dict(r)) for r in rows], "total": total, "global_total": global_total, "limit": limit, "offset": offset}


def get_operation(request_id: str, user: str) -> dict[str, Any] | None:
    op = _op_get(request_id)
    if not op or str(op.get("user") or "") != user:
        return None
    return _op_public(op)


def remember_local_uncertain(infohash: str, code_key: str, error: str = "") -> None:
    """Process-local last-resort guard when both durable ledgers failed to write."""
    h = str(infohash or "").strip().lower()
    if not h:
        return
    if len(_LOCAL_MANUAL_UNCERTAIN) >= 1000:
        _LOCAL_MANUAL_UNCERTAIN.pop(next(iter(_LOCAL_MANUAL_UNCERTAIN)), None)
    _LOCAL_MANUAL_UNCERTAIN[h] = {
        "infohash": h,
        "code_key": str(code_key or "").strip().upper(),
        "error": str(error or "")[:240],
        "at": int(time.time()),
    }


def clear_local_uncertain(infohash: str | None = None) -> None:
    if infohash is None:
        _LOCAL_MANUAL_UNCERTAIN.clear()
        return
    _LOCAL_MANUAL_UNCERTAIN.pop(str(infohash or "").strip().lower(), None)


def _local_unresolved_conflict(code_key: str, infohash: str) -> dict[str, Any] | None:
    for h, item in list(_LOCAL_MANUAL_UNCERTAIN.items()):
        if (infohash and h == infohash) or (code_key and item.get("code_key") == code_key):
            return {
                "request_id": None,
                "status": "uncertain",
                "code_key": str(item.get("code_key") or code_key),
                "infohash": h,
                "created_at": item.get("at"),
                "updated_at": item.get("at"),
                "source": "memory",
                "history_available": False,
            }
    return None


def unresolved_conflict(code_key: str, infohash: str = "", *, exclude_request_id: str | None = None) -> dict[str, Any] | None:
    """First unresolved operation that could collide with this send target."""
    code_key = str(code_key or "").strip().upper()
    infohash = str(infohash or "").strip().lower()
    local = _local_unresolved_conflict(code_key, infohash)
    if local:
        return local
    clauses: list[str] = []
    args: list[Any] = ["in_progress", "uncertain"]
    if code_key:
        clauses.append("code_key=?")
        args.append(code_key)
    if infohash:
        clauses.append("selected_infohash=?")
        args.append(infohash)
        clauses.append("infohash=?")
        args.append(infohash)
    if not clauses:
        return None
    sql = f"""SELECT request_id, status, code_key, infohash, selected_infohash, created_at, updated_at
                FROM smart_operations
               WHERE status IN (?,?) AND ({' OR '.join(clauses)})"""
    if exclude_request_id:
        sql += " AND request_id<>?"
        args.append(exclude_request_id)
    sql += " ORDER BY updated_at DESC LIMIT 1"
    with db.session() as conn:
        row = conn.execute(sql, args).fetchone()
        if not row:
            # Legacy/manual uncertain rows are identified by structured status
            # and authoritative hash/code identity, never by error wording.  A
            # row stays blocking until a later positive/settled log row proves
            # the object was resolved; a missing/failed read never settles it.
            manual = conn.execute(
                """SELECT d.id, d.infohash, d.added_at, d.error,
                          t.code_key, t.code
                     FROM download_log d
                     LEFT JOIN torrents t ON t.infohash=d.infohash
                    WHERE d.status='uncertain'
                      AND NOT EXISTS (
                          SELECT 1 FROM download_log settled
                           WHERE settled.infohash=d.infohash
                             AND settled.id > d.id
                             AND settled.status NOT IN ('uncertain','failed')
                      )
                      AND NOT EXISTS (
                          SELECT 1 FROM smart_operations settled_op
                           WHERE settled_op.status IN ('sent','already_present')
                             AND (settled_op.selected_infohash=d.infohash
                                  OR settled_op.infohash=d.infohash)
                             AND COALESCE(settled_op.resolved_at, settled_op.updated_at,
                                          settled_op.created_at) > d.added_at
                      )
                      AND (d.infohash=? OR (?<>'' AND t.code_key=?))
                    ORDER BY d.added_at DESC, d.id DESC LIMIT 1""",
                (infohash, code_key, code_key),
            ).fetchone()
            if manual:
                return {
                    "request_id": None,
                    "status": "uncertain",
                    "code_key": str(manual["code_key"] or code_key or ""),
                    "infohash": str(manual["infohash"] or infohash or ""),
                    "created_at": manual["added_at"],
                    "updated_at": manual["added_at"],
                    "source": "download_log",
                    "history_available": False,
                }
            return None
    item = dict(row)
    return {
        "request_id": item.get("request_id"),
        "status": item.get("status"),
        "code_key": item.get("code_key") or "",
        "infohash": item.get("selected_infohash") or item.get("infohash") or "",
        "created_at": item.get("created_at"),
        "updated_at": item.get("updated_at"),
        "source": "smart_operations",
        "history_available": True,
    }


def conflict_message(conflict: dict[str, Any], *, suffix: str = "未提交种子") -> str:
    if conflict.get("source") in ("download_log", "memory") or not conflict.get("history_available", True):
        return f"存在未确认的发送记录，请先在 qBittorrent 或下载对账中核对，{suffix}"
    return (f"存在未确认的发送记录（{conflict.get('request_id')}，{conflict.get('status')}），"
            f"请先在发送历史中核对，{suffix}")


def record_manual_uncertain(request_id: str, user: str, code_key: str, infohash: str,
                            selected: dict[str, Any], error: str, *, target: dict[str, Any],
                            config_fp: str, target_fp: str, auth_fp: str,
                            now: int | None = None) -> bool:
    """Persist a manual post-submit uncertainty in the shared operation ledger.

    The row uses the same status/verify/read-only settle contract as smart
    operations so every later send path sees it and the existing verify
    endpoint can confirm presence without resubmitting.
    """
    at = int(now or time.time())
    fingerprint = _fingerprint("manual", code_key, infohash, selected.get("source_id"), {})
    result = {
        "request_id": request_id,
        "status": "uncertain",
        "submit_disposition": "may_have_submitted",
        "error": error,
        "selected": selected,
        "infohash": infohash,
    }
    try:
        with db.session() as conn:
            conn.execute(
                """INSERT INTO smart_operations(
                       request_id,user,fingerprint,mode,code_key,infohash,status,
                       result_json,created_at,updated_at,stage,selected_json,selected_infohash,
                       selected_source_id,evidence_rev,target_json,config_fp,scope_json,
                       summary_json,policy_version,owner_token,heartbeat_at,target_fp,auth_fp,
                       check_at,last_error,submit_disposition)
                   VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,'',?,?,?,?,?,?)""",
                (
                    request_id, user, fingerprint, "manual", code_key, infohash, "uncertain",
                    json.dumps(result, ensure_ascii=False), at, at, "uncertain",
                    json.dumps(selected, ensure_ascii=False), infohash,
                    selected.get("source_id"), str(selected.get("evidence_rev") or ""),
                    json.dumps(target or {}, ensure_ascii=False), config_fp, "{}", "{}",
                    OP_POLICY_VERSION, at, target_fp, auth_fp, at,
                    redact.sanitize_error(error, 240), "may_have_submitted",
                ),
            )
        return True
    except Exception:  # noqa: BLE001 - caller still keeps download_log uncertainty
        logger.exception("manual uncertain operation persistence failed")
        return False


def settle_manual_uncertain_present(infohash: str, now: int | None = None) -> bool:
    """Settle a manual uncertain operation after read-only exact-hash presence."""
    target_hash = str(infohash or "").strip().lower()
    if not target_hash:
        return False
    with db.session() as conn:
        row = conn.execute(
            """SELECT * FROM smart_operations
                WHERE mode='manual' AND status='uncertain'
                  AND (selected_infohash=? OR infohash=?)
                ORDER BY updated_at DESC LIMIT 1""",
            (target_hash, target_hash),
        ).fetchone()
    if not row:
        return False
    return _confirm_operation_present(dict(row), target_hash, int(now or time.time()))


def _fingerprint(mode: str, code_key: str, infohash: str, source_id: int | None, scope: dict[str, Any]) -> str:
    payload = {"mode": mode, "code_key": code_key, "infohash": infohash,
               "source_id": source_id, "scope": scope}
    return hashlib.sha256(json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")).hexdigest()


def _source_name(sid: int) -> str:
    src = sources.get_source(sid)
    return str((src or {}).get("name") or f"来源 #{sid}")


def _code_has_history(code_key: str) -> bool:
    with db.session() as conn:
        row = conn.execute(
            "SELECT 1 FROM downloaded_codes WHERE code_key=? AND blocked=1 LIMIT 1", (code_key,)
        ).fetchone()
    return bool(row)


def _hashes_of_code(code_key: str) -> set[str]:
    with db.session() as conn:
        rows = conn.execute(
            "SELECT infohash FROM torrents WHERE code_key=?", (code_key,)
        ).fetchall()
    return {str(r["infohash"]).lower() for r in rows if r["infohash"]}


async def _work_duplicate_state(client: Any, code_key: str, present_hashes: set[str] | None = None) -> tuple[bool, bool]:
    """Return (qB already has a version of this work, local history exists)."""
    if present_hashes is None:
        tasks = await client.info()
        present_hashes = {str(t.get("hash") or "").lower() for t in tasks}
    code_hashes = await asyncio.to_thread(_hashes_of_code, code_key)
    mapped = await asyncio.to_thread(repo.codes_for_hashes, list(present_hashes))
    qb_same_code = any(
        str((mapped.get(h) or {}).get("code_key") or "").upper() == code_key
        or h in code_hashes for h in present_hashes
    )
    history = await asyncio.to_thread(_code_has_history, code_key)
    return qb_same_code, history


def _reason_stats(candidates: list[dict[str, Any]], eligible_hashes: set[str]) -> dict[str, Any]:
    """Structured exclusion reasons over unique hashes (one vote per hash).

    For each excluded hash the candidate with the fewest reasons supplies the
    reason codes; "primary" is that hash's first (most fundamental) reason.
    """
    best: dict[str, list[str]] = {}
    for c in candidates:
        h = c["infohash"]
        if h in eligible_hashes:
            continue
        ev = c.get("ev") or {}
        rs = [r for r in (ev.get("reasons") or []) if r not in ("not_probed", "probe_expired")]
        if not rs:
            rs = ["excluded"]
        if h not in best or len(rs) < len(best[h]):
            best[h] = rs
    codes: dict[str, int] = {}
    primary: dict[str, int] = {}
    for rs in best.values():
        for r in rs:
            codes[r] = codes.get(r, 0) + 1
        p = rs[0]
        primary[p] = primary.get(p, 0) + 1
    order = lambda kv: (-kv[1], kv[0])  # noqa: E731
    return {
        "reason_codes": dict(sorted(codes.items(), key=order)),
        "primary_reasons": dict(sorted(primary.items(), key=order)),
    }


def _reason_breakdown(primary: dict[str, int]) -> str:
    parts: list[str] = []
    for code, count in list(primary.items())[:3]:
        label = selector._reason_text({"reasons": [code]})  # noqa: SLF001 - shared wording
        parts.append(f"{label} × {count}")
    return "；".join(parts)


def _summary(eligible: set[str], all_hashes: set[str], probed: set[str], available: set[str], unknown: set[str],
             truncated: bool, extra: str = "", *, verified: set[str] | None = None,
             scope_total: int | None = None, scope_truncated: bool = False,
             reason_stats: dict[str, Any] | None = None,
             maximum_confirmed: bool | None = None, limited_comparison: bool | None = None,
             unverified_larger: int = 0, unverified_equal: int = 0, unprobed_smaller: int = 0,
             unverified_truncated: bool = False, all_below_threshold: bool | None = None,
             chosen_size: int | None = None) -> dict[str, Any]:
    """Candidate funnel over unique hashes.

    identities: included + excluded == unique_hashes; probed <= included;
    probed == verified + unknown; verified == available + below;
    unprobed == included - probed.  `truncated` is kept for old records and
    means "some eligible candidates were never probed or the scope read was
    bounded"; `limited_comparison` is the authoritative "not proven maximal".
    """
    notes: list[str] = []
    verified_set = (verified or set()) & all_hashes
    eligible_set = eligible & all_hashes
    pool_set = (probed & all_hashes) & eligible_set
    unprobed = eligible_set - pool_set
    unknown_count = len(pool_set - verified_set)
    avail_set = (available or set()) & verified_set
    below = len(verified_set - avail_set)
    excluded = len(all_hashes - eligible_set)
    if limited_comparison is None:
        limited_comparison = bool(truncated or scope_truncated or unverified_larger
                                  or unverified_equal or unverified_truncated)
    if excluded:
        notes.append(f"已排除 {excluded} 个不符合条件的候选")
    if unprobed:
        notes.append(f"另有 {len(unprobed)} 个符合条件但未实测的候选")
    if unknown_count:
        notes.append(f"未知 {unknown_count} 个候选未取得实测结果")
    if below:
        notes.append(f"实测低于阈值 {below} 个")
    if unverified_larger or unverified_equal:
        notes.append(f"另有 {unverified_larger} 个体积更大、{unverified_equal} 个同体积候选未取得有效实测")
    if unverified_truncated:
        notes.append("候选范围被有界读取截断，未覆盖的体积可能不小于当前选择")
    if extra:
        head = extra
        tail = notes + (["有限比较：仅按体积优先比较部分候选"] if limited_comparison else [])
    else:
        if limited_comparison:
            head = "有限比较：仅按体积优先比较部分候选"
        elif maximum_confirmed:
            head = "已确认最大候选"
        elif all_below_threshold:
            head = "已核验全部候选，实测均低于阈值"
        else:
            head = "已核验全部候选"
        tail = notes
    reason = "；".join([head, *tail]) if tail else head
    stats = reason_stats or {}
    return {
        "unique_hashes": len(all_hashes),
        "included": len(eligible_set),
        "excluded": excluded,
        "probed": len(pool_set),
        "verified": len(verified_set),
        "below": below,
        "unprobed": len(unprobed),
        "available": len(avail_set),
        "unknown": unknown_count,
        "reason_codes": stats.get("reason_codes") or {},
        "primary_reasons": stats.get("primary_reasons") or {},
        "truncated": bool(truncated or scope_truncated),
        "scope_truncated": bool(scope_truncated),
        "scope_total": int(scope_total if scope_total is not None else len(all_hashes)),
        "unverified_larger": int(unverified_larger),
        "unverified_equal": int(unverified_equal),
        "unprobed_smaller": int(unprobed_smaller),
        "unverified_truncated": bool(unverified_truncated),
        "maximum_confirmed": maximum_confirmed,
        "limited_comparison": bool(limited_comparison),
        "all_below_threshold": all_below_threshold,
        "confirmed_size_bytes": int(chosen_size or 0),
        "reason": reason,
    }


def qb_sig_from_hashes(hashes: Iterable[str]) -> str:
    """Snapshot signature of qBittorrent task hashes, used to bind in_qb scopes."""
    clean = sorted({str(h).lower() for h in hashes if str(h or "").strip()})
    return hashlib.sha1("\n".join(clean).encode("ascii")).hexdigest()[:16]


def _norm_code(value: Any) -> str:
    raw = str(value or "").strip()
    return (selector.normalize_query(raw) or raw).upper()


def scope_target_code(infohash: str, source_id: int) -> tuple[str | None, str]:
    """Resolve the requested item for preflight and submission. None means missing item."""
    row = repo.get(infohash)
    if not row:
        return None, ""
    if not source_id:
        return str(row.get("code_key") or ""), ""
    src = repo.apply_source_evidence([dict(row)], source_id)[0]
    if src.get("evidence_source") != "source" or not src.get("source_enabled"):
        return "", "所选来源已禁用或没有这条种子的证据"
    if not src.get("_source_identity") or not src.get("code_key"):
        return "", "所选来源没有可验证的本源番号证据"
    return str(src["code_key"]), ""


def _scope_has_hash(scope: dict[str, Any], code_key: str, infohash: str) -> bool:
    """Single-hash membership probe under the exact scope filters."""
    rows, _total, _truncated = scope_rows_meta(scope, code_key, limit=2, infohash=infohash)
    return any(str(r.get("infohash") or "").lower() == infohash for r in rows)


async def _handle_smart_impl(body: Any, user: str, client: Any, config_error: str = "") -> dict[str, Any]:
    now = int(time.time())
    request_id = str(getattr(body, "request_id", "") or "").strip()
    mode = str(getattr(body, "mode", "") or "")
    code_key = str(getattr(body, "code_key", "") or "").strip().upper()
    infohash = str(getattr(body, "infohash", "") or "").strip().lower()
    source_id = getattr(body, "source_id", None)
    scope_token = str(getattr(body, "scope_token", "") or "")
    base_result: dict[str, Any] = {"request_id": request_id, "status": "failed", **fallback._empty()}
    payload = verify_scope_token(scope_token, user, now=now)
    if not payload:
        return {**base_result, "status": "scope_changed", "error": "筛选范围已失效，请刷新列表后重试"}
    scope = normalize_scope(payload.get("scope") or {})
    if scope.get("watch"):
        scope["watch_user"] = user
        from . import watchlist as watchlist_mod
        if scope.get("watch_rev") != watchlist_mod.watch_revision(user):
            return {**base_result, "status": "scope_changed",
                    "error": "关注列表已变化，请刷新列表后再操作"}
    if scope.get("history") == "in_qb":
        if client is None:
            return {**base_result, "status": "unknown", "submit_disposition": "not_attempted",
                    "error": "qBittorrent 配置不可用，无法确认「当前 qB 中」范围；本次未提交种子"}
        try:
            info_rows = await client.info()
        except Exception as exc:  # noqa: BLE001 - unknown snapshot, never empty
            return {**base_result, "status": "unknown", "submit_disposition": "not_attempted",
                    "error": "无法读取 qBittorrent 当前任务，无法确认筛选范围；本次未提交种子：" + redact.sanitize_error(exc, 120)}
        hashes = sorted({str(r.get("hash") or "").strip().lower() for r in (info_rows or [])
                         if len(str(r.get("hash") or "").strip()) == 40})
        if qb_sig_from_hashes(hashes) != str(scope.get("qb_sig") or ""):
            return {**base_result, "status": "scope_changed",
                    "error": "qBittorrent 当前任务已变化，请刷新列表后再操作"}
        scope["qb_hashes"] = hashes
    token_mode = str(payload.get("mode") or "")
    token_target = str(payload.get("target") or "")
    if token_mode != mode or mode not in ("work", "exact"):
        return {**base_result, "status": "scope_changed", "error": "筛选范围与请求不匹配，请刷新列表后重试"}
    target_sid = int(scope.get("source_id") or source_id or 0)

    if mode == "exact" and (not infohash or token_target != infohash):
        return {**base_result, "status": "scope_changed", "error": "目标版本不在当前筛选范围内，请刷新后重试"}
    if scope.get("source_id") and source_id and int(source_id) != int(scope["source_id"]):
        return {**base_result, "status": "scope_changed", "error": "所选来源不在当前筛选范围内，请刷新后重试"}

    prior = _op_get(request_id)
    if prior and target_sid and infohash:
        # An item-only request derived its code on first submission. Replay uses
        # that recorded identity, still subject to the user/fingerprint checks below.
        code_key = code_key or prior["code_key"]
    elif infohash:
        target_code, source_error = scope_target_code(infohash, target_sid)
        if target_code is None:
            return {**base_result, "status": "scope_changed", "error": "该版本已不存在，请刷新后重试"}
        if source_error:
            return {**base_result, "status": "scope_changed", "error": f"{source_error}，请刷新后重试"}
        if code_key and _norm_code(target_code) != _norm_code(code_key):
            return {**base_result, "status": "scope_changed", "error": "目标与番号不匹配，请刷新后重试"}
        code_key = _norm_code(target_code)
    if mode == "work" and (not code_key or (token_target and token_target != code_key)):
        return {**base_result, "status": "scope_changed", "error": "目标番号不在当前筛选范围内，请刷新后重试"}
    if not code_key:
        return {**base_result, "status": "scope_changed", "error": "该版本没有可用番号，请刷新后重试"}
    fingerprint = _fingerprint(mode, code_key, infohash, source_id, scope)
    if prior:
        if prior["fingerprint"] != fingerprint or prior["user"] != user:
            return {**base_result, "status": "scope_changed", "error": "该请求编号已绑定到其他目标，请刷新后重试"}
        if prior["status"] == "in_progress":
            hb = int(prior.get("heartbeat_at") or prior.get("updated_at") or 0)
            if now - hb <= OP_STALE_SEC:
                return {**base_result, "status": "busy", "error": "相同请求正在处理中，请稍候"}
            stale_owner = str(prior.get("owner_token") or "")
            settled = _op_settle_stale(request_id, stale_owner, now)
            again = _op_get(request_id)
            if again and str(again.get("status") or "") != "in_progress":
                return _op_prior(again) or _op_public(again)
            if not settled and again and str(again.get("status") or "") == "in_progress":
                # Another actor refreshed or settled it between our read and CAS.
                return {**base_result, "status": "busy", "error": "相同请求正在处理中，请稍候"}
            return _op_public(again) if again else {
                **base_result, "status": "uncertain",
                "error": "上次处理中断，无法确认是否已发送；请先在 qBittorrent 查看，再决定是否重新发起"}
        return _op_prior(prior) or {**base_result, "status": "failed", "error": "请求记录损坏，请刷新后重试"}
    if client is None:
        # No prior ledger row for this request_id: nothing was attempted. Any
        # existing row was handled above (replay / busy / stale settlement)
        # before this branch, so a config outage can never mask send history.
        return {**base_result, "status": "unknown", "submit_disposition": "not_attempted",
                "error": config_error or "qBittorrent 配置不可用；本次未提交种子"}
    target, config_fp, target_fp, auth_fp = _target_identity(client)
    owner = _new_owner()
    if not _op_start(request_id, user, fingerprint, mode, code_key, infohash, now,
                     target=target, config_fp=config_fp, target_fp=target_fp, auth_fp=auth_fp,
                     owner=owner, scope=scope):
        again = _op_get(request_id)
        if again and again["status"] == "in_progress":
            return {**base_result, "status": "busy", "error": "相同请求正在处理中，请稍候"}
        return _op_prior(again) if again else {**base_result, "status": "busy", "error": "请求正在处理中"}

    result: dict[str, Any] = {**base_result}
    try:
        result = await _run_smart(
            request_id, owner, mode, code_key, infohash, source_id, scope, scope_token, user, client, now,
            config_fp=config_fp, target=target,
            confirm_token=str(getattr(body, "confirmation_token", "") or ""),
        )
    except Exception as exc:  # noqa: BLE001 - never leak internals
        logger.exception("smart download failed")
        # An unexpected exception can happen after the qB add call. Do not mark
        # it as a proven pre-submit failure; only an explicit rejection is
        # proven not sent.
        result = {**base_result, "status": "uncertain",
                  "error": "处理异常，未确认是否已提交：" + redact.sanitize_error(exc, 160)}
    finish_now = int(time.time())
    try:
        finished = _op_finish(request_id, owner, result, finish_now)
    except Exception:  # noqa: BLE001 - external add may already have succeeded
        logger.exception("smart operation finish persistence failed")
        finished = False
    if not finished:
        cur = _op_get(request_id)
        if cur and str(cur.get("status") or "") in ("sent", "already_present", "uncertain"):
            prior_result = _op_prior(cur)
            if prior_result:
                return prior_result
        if result.get("status") in ("sent", "already_present"):
            return {**result, "status": "uncertain",
                    "error": "发送结果已确认，但操作记录写入失败；请先在 qBittorrent 核对，勿重复提交"}
    elif finished:
        cur = _op_get(request_id)
        if cur:
            disp = str(cur.get("submit_disposition") or "") or _submit_disposition(
                str(result.get("status") or ""), str(cur.get("stage") or ""))
            result = {**result, "submit_disposition": disp}
    return result


async def handle_smart(body: Any, user: str, client: Any, *, config_error: str = "") -> dict[str, Any]:
    """Public entry: always attach a server-authoritative submit disposition."""
    result = await _handle_smart_impl(body, user, client, config_error=config_error)
    if isinstance(result, dict) and not result.get("submit_disposition"):
        result = {**result,
                  "submit_disposition": _submit_disposition(str(result.get("status") or ""), "")}
    return result


def _oversize_gate(oversize: list[dict[str, Any]], *, mode: str, infohash: str, user: str,
                   scope_token: str, confirm_token: str, client: Any, base_result: dict[str, Any],
                   now: int, scope_truncated: bool, scope_total: int, all_hashes: set[str],
                   reason_stats: dict[str, Any], scope: dict[str, Any],
                   source_id: int | None) -> dict[str, Any]:
    """Oversize (>10 GiB) two-step exchange.

    No token  -> a structured confirmation_required (exact pick) or
                 oversize_available (auto/work pick; never auto-chosen).
    With token -> every bound value is re-checked; only then is that single
                 candidate promoted for the normal probe/finalize path.
    """

    def _fail(status: str, error: str, **extra: Any) -> dict[str, Any]:
        return {"response": {**base_result, "status": status, "reason": "oversize",
                             "error": error, **extra}}

    def _hkey(c: dict[str, Any]) -> tuple:
        row = c["row"]
        return (-int(row.get("size_bytes") or 0), -int(row.get("seeders") or 0),
                c["infohash"], int(c["source_id"]))

    if not confirm_token:
        if mode == "exact":
            want = sorted((c for c in oversize if c["infohash"] == infohash), key=_hkey)
            if not want:
                return {"response": None, "candidate": None, "orig": None}
            c = want[0]
            target_view: dict[str, str] = {}
            try:
                _t, _cfp, target_fp, _af = _target_identity(client)
                target_view = {"savepath": str(_t.get("savepath") or ""),
                               "category": str(_t.get("category") or "")}
            except Exception:  # noqa: BLE001 - unreadable target: no token, no send
                target_fp = ""
            token, exp = mint_confirmation_token(
                user=user, infohash=c["infohash"], source_id=int(c["source_id"]),
                size_bytes=int(c["row"].get("size_bytes") or 0),
                evidence_rev=str(c["row"].get("evidence_rev") or ""),
                scope_token=scope_token, target_fp=target_fp, now=now,
            )
            return {"response": {
                **base_result, "status": "confirmation_required", "reason": "oversize",
                "selected": _selected_payload(c, c["row"], c["ev"], _source_name(int(c["source_id"]))),
                "confirmation_token": token, "expires_at": exp,
                "target": target_view,
                "error": "该版本超过默认 10 GiB，需要再次确认后才会发送；本次未提交种子",
            }}
        items = [_selected_payload(c, c["row"], c["ev"], _source_name(int(c["source_id"])))
                 for c in sorted(oversize, key=_hkey)[:5]]
        return {"response": {
            **base_result, "status": "oversize_available", "reason": "oversize",
            "candidates": items,
            "candidate_summary": _summary(set(), all_hashes, set(), set(), set(), bool(scope_truncated),
                                           "只有超过 10 GiB 的候选，需明确选择具体版本",
                                           scope_total=scope_total, scope_truncated=scope_truncated,
                                           reason_stats=reason_stats, maximum_confirmed=False,
                                           limited_comparison=bool(scope_truncated),
                                           unverified_truncated=bool(scope_truncated),
                                           all_below_threshold=False),
            "error": "没有 1–10 GiB 的合格候选；存在超过 10 GiB 的版本，请明确选择具体版本后再发送",
        }}

    payload = verify_confirmation_token(confirm_token, user, now=now)
    if payload is None:
        return _fail("confirmation_invalid", "超大发送确认已过期或无效，未提交种子；请重新选择该版本")
    if str(payload.get("q") or "") != scope_digest(scope_token):
        return _fail("scope_changed", "筛选范围已变化，请刷新列表后重新确认该超大版本")
    try:
        _t, _c, cur_tf, _a = _target_identity(client)
    except Exception:  # noqa: BLE001
        cur_tf = ""
    if not cur_tf or not hmac.compare_digest(str(payload.get("t") or ""), str(cur_tf or "")):
        return _fail("target_changed", "qBittorrent 目标配置已变化，未提交种子；请重新确认")
    ph = str(payload.get("h") or "").lower()
    ps = int(payload.get("s") or 0)
    pz = int(payload.get("z") or 0)
    pr = str(payload.get("r") or "")
    c = next((x for x in oversize if x["infohash"] == ph and int(x["source_id"]) == ps), None)
    if c is None:
        return _fail("confirmation_invalid", "确认的超大版本已不在当前候选中，未提交种子；请刷新后重新选择")
    if int(c["row"].get("size_bytes") or 0) != pz or str(c["row"].get("evidence_rev") or "") != pr:
        return _fail("evidence_changed", "确认的超大版本大小或证据已变化，未提交种子；请重新选择该版本")
    ev = promote_oversize(c["ev"])
    promoted = {**c, "ev": ev, "static_ok": bool(ev.get("eligible")), "oversize_ok": True}
    return {"response": None, "candidate": promoted, "orig": c}


async def _run_smart(request_id: str, owner: str, mode: str, code_key: str, infohash: str, source_id: int | None,
                     scope: dict[str, Any], scope_token: str, user: str, client: Any, now: int,
                     *, config_fp: str = "", target: dict[str, Any] | None = None,
                     confirm_token: str = "") -> dict[str, Any]:
    threshold = selector.min_seeders()
    base_result: dict[str, Any] = {"request_id": request_id, **fallback._empty()}
    if _target_changed(client, config_fp):
        return {**base_result, "status": "target_changed",
                "error": "qBittorrent 目标配置已变化，未提交种子；请刷新后重试"}
    # 1) Current scope membership for the target code (server re-evaluates).
    # Bounded size-first candidate read (narrow projection, ordered by source-
    # level size upper bound); never a 100k-row display-sorted projection.
    scoped, scope_total, scope_truncated = await asyncio.to_thread(
        scope_candidates_meta, scope, code_key, limit=CANDIDATE_READ_MAX,
        infohash=infohash if mode == "exact" else "")
    # P1 fallback (v2026-12-23r): an explicit send whose selected source has
    # NO candidate at all for this code.  Ask the already-authorized JavBus
    # adapter once BEFORE the scope check can turn it into scope_changed, then
    # read the persisted rows back into this operation's scope.
    fb_sid = int(source_id or scope.get("source_id") or 0)
    fallback_rows: list[dict[str, Any]] = []
    fallback_used = False
    if fb_sid and mode in ("work", "exact"):
        need_fb = (not scoped) if mode == "work" else not any(
            str(r.get("infohash") or "").lower() == infohash for r in scoped)
        if need_fb:
            fb = await fallback.javbus_fallback(fb_sid, code_key)
            base_result.update(fb)
            if fb.get("fallback_result") == "ok":
                fallback_used = True
                fallback_rows = await asyncio.to_thread(_fallback_rows, code_key, fb_sid)
                if fallback_rows:
                    have = {str(r.get("infohash") or "").lower() for r in scoped}
                    added = [r for r in fallback_rows
                             if str(r.get("infohash") or "").lower() not in have]
                    if added:
                        scoped = list(scoped) + added
                        scope_total = int(scope_total or 0) + len(added)
    scope_cutoff = _candidate_cutoff(scoped, scope_truncated)
    if mode == "work":
        if not scoped:
            fb_err = _fallback_message(base_result)
            if fb_err:
                return {**base_result, "status": "no_eligible", "error": fb_err}
            return {**base_result, "status": "scope_changed", "error": "当前筛选范围已不包含该番号，请刷新列表后重试"}
    else:
        if not any(str(r.get("infohash") or "").lower() == infohash for r in scoped):
            fb_err = _fallback_message(base_result)
            if fb_err:
                return {**base_result, "status": "no_eligible", "error": fb_err}
            return {**base_result, "status": "scope_changed", "error": "当前筛选范围已不包含该版本，请刷新列表后重试"}
    if not _op_stage(request_id, owner, "probing", int(time.time())):
        return _ownership_lost(request_id, "操作状态写入失败或已被其他请求处理，提交结果未确认；请先在发送历史中核对，勿重复提交")

    # 2) Candidate matrix: per (hash, source) own evidence; quality is display-only.
    candidates = await asyncio.to_thread(
        _build_candidates, scoped, scope, threshold, now, infohash if mode == "exact" else None
    )
    if source_id is not None:
        candidates = [c for c in candidates if int(c["source_id"]) == int(source_id)]
    eligible_candidates = [c for c in candidates if c["static_ok"]]
    all_hashes = {str(c["infohash"]) for c in candidates}
    eligible_hashes = {str(c["infohash"]) for c in eligible_candidates}
    reason_stats = _reason_stats(candidates, eligible_hashes)
    oversize_confirmed: set[tuple[str, int]] = set()
    if not eligible_hashes:
        # v2026-12-23r: >10 GiB never gets auto-picked. Only an explicit user
        # selection plus a short-lived token bound to that exact candidate may
        # promote it; everything else stays fail-closed as no_eligible.
        oversize = [c for c in candidates if c["ev"].get("oversize_confirmable")]
        if not oversize and not fallback_used and fb_sid and mode in ("work", "exact"):
            # P1 fallback: the selected source has no eligible candidate for an
            # EXPLICIT send -> ask the already-authorized JavBus adapter once,
            # persist under that source only, and return to the same selector.
            fb = await fallback.javbus_fallback(fb_sid, code_key)
            base_result.update(fb)
            if fb.get("fallback_result") == "ok":
                fallback_used = True
                fallback_rows = await asyncio.to_thread(_fallback_rows, code_key, fb_sid)
                extra = await asyncio.to_thread(
                    _build_candidates, fallback_rows, scope, threshold, now,
                    infohash if mode == "exact" else None)
                extra = [c for c in extra if int(c["source_id"]) == fb_sid]
                have = {(c["infohash"], int(c["source_id"])) for c in candidates}
                extra = [c for c in extra if (c["infohash"], int(c["source_id"])) not in have]
                if extra:
                    candidates = list(candidates) + extra
                    eligible_candidates = [c for c in candidates if c["static_ok"]]
                    eligible_hashes = {str(c["infohash"]) for c in eligible_candidates}
                    all_hashes |= {str(c["infohash"]) for c in candidates}
                    reason_stats = _reason_stats(candidates, eligible_hashes)
        if oversize:
            gate = _oversize_gate(oversize, mode=mode, infohash=infohash, user=user,
                                  scope_token=scope_token, confirm_token=confirm_token, client=client,
                                  base_result=base_result, now=now, scope_truncated=scope_truncated,
                                  scope_total=scope_total, all_hashes=all_hashes,
                                  reason_stats=reason_stats, scope=scope, source_id=source_id)
            if gate.get("response") is not None:
                return gate["response"]
            promoted = gate["candidate"]
            orig = gate["orig"]
            oversize_confirmed = {(promoted["infohash"], int(promoted["source_id"]))}
            candidates = list(candidates)
            candidates[next(i for i, c in enumerate(candidates) if c is orig)] = promoted
            eligible_candidates = [c for c in candidates if c["static_ok"]]
            eligible_hashes = {str(c["infohash"]) for c in eligible_candidates}
            reason_stats = _reason_stats(candidates, eligible_hashes)
        if not eligible_hashes:
            why = _reason_breakdown(reason_stats.get("primary_reasons") or {})
            msg = "没有符合大小和来源要求的候选" + (f"：{why}" if why else "")
            fb_msg = _fallback_message(base_result)
            if fb_msg:
                msg = fb_msg
            return {**base_result, "status": "no_eligible",
                    "candidate_summary": _summary(set(), all_hashes, set(), set(), set(), bool(scope_truncated),
                                                   msg, scope_total=scope_total, scope_truncated=scope_truncated,
                                                   reason_stats=reason_stats, maximum_confirmed=False,
                                                   limited_comparison=bool(scope_truncated),
                                                   unverified_truncated=bool(scope_truncated),
                                                   all_below_threshold=False),
                    "error": msg}

    def _hkey(c: dict[str, Any]) -> tuple:
        row = c["row"]
        return (-int(row.get("size_bytes") or 0), -int(row.get("seeders") or 0),
                c["infohash"], int(c["source_id"]))

    best_by_hash: dict[str, dict[str, Any]] = {}
    for _c in sorted(eligible_candidates, key=_hkey):
        best_by_hash.setdefault(_c["infohash"], _c)
    ordered_hashes = sorted(best_by_hash, key=lambda h: _hkey(best_by_hash[h]))
    size_by_hash: dict[str, int] = {}
    for _c in eligible_candidates:
        _h = _c["infohash"]
        size_by_hash[_h] = max(size_by_hash.get(_h, 0), int(_c["row"].get("size_bytes") or 0))
    by_hash: dict[str, list[dict[str, Any]]] = {}
    for _c in eligible_candidates:
        by_hash.setdefault(_c["infohash"], []).append(_c)

    # 3) Layered size-first probing outside the write lock: at most POOL_MAX
    # distinct hashes per batch, total budget PROBE_TOTAL_MAX.  Once an active
    # candidate exists, only unverified hashes that can still challenge the
    # current best (same or larger size) are probed; a hash is never re-probed.
    probed_hashes: list[str] = []
    probed_set: set[str] = set()
    probed_candidates: list[dict[str, Any]] = []
    stats: dict[str, dict[str, int]] = {}
    available: list[dict[str, Any]] = []
    available_hashes: set[str] = set()
    unknown_hashes: set[str] = set()
    budget_left = PROBE_TOTAL_MAX
    rank_now = now
    while budget_left > 0:
        rank_now = int(time.time())
        available, available_hashes, unknown_hashes = _rank_available(
            probed_candidates, stats, threshold, rank_now)
        unprobed = [h for h in ordered_hashes if h not in probed_set]
        if not unprobed:
            break
        if available:
            best_now = int(available[0]["row"].get("size_bytes") or 0)
            next_hashes = [h for h in unprobed if size_by_hash.get(h, 0) >= best_now]
        else:
            next_hashes = unprobed
        if not next_hashes:
            break
        batch = next_hashes[:min(POOL_MAX, budget_left)]
        stats.update(await probe_hashes(batch, int(time.time())))
        probed_hashes.extend(batch)
        probed_set.update(batch)
        for _h in batch:
            probed_candidates.extend(by_hash.get(_h, []))
        budget_left -= len(batch)
    rank_now = int(time.time())
    available, available_hashes, unknown_hashes = _rank_available(
        probed_candidates, stats, threshold, rank_now)
    verified_hashes = {h for h in probed_hashes if _stat_fresh(stats.get(h), rank_now)}
    available = [c for c in available if c["infohash"] in verified_hashes]
    available_hashes = {c["infohash"] for c in available}
    probed_set = set(probed_hashes) & all_hashes
    unprobed_hashes = eligible_hashes - probed_set
    if available:
        chosen = available[0]
        chosen_size = int(chosen["row"].get("size_bytes") or 0)
        unverified_larger = sum(1 for h in eligible_hashes - verified_hashes if size_by_hash.get(h, 0) > chosen_size)
        unverified_equal = sum(1 for h in eligible_hashes - verified_hashes
                               if size_by_hash.get(h, 0) == chosen_size and h != chosen["infohash"])
        unprobed_smaller = sum(1 for h in unprobed_hashes if size_by_hash.get(h, 0) < chosen_size)
        limited = bool(scope_truncated or unverified_larger or unverified_equal)
        summary = _summary(eligible_hashes, all_hashes, probed_set, available_hashes, unknown_hashes,
                           limited,
                           verified=verified_hashes, scope_total=scope_total, scope_truncated=scope_truncated,
                           reason_stats=reason_stats, maximum_confirmed=not limited,
                           limited_comparison=limited, unverified_larger=unverified_larger,
                           unverified_equal=unverified_equal, unprobed_smaller=unprobed_smaller,
                           unverified_truncated=bool(scope_truncated), all_below_threshold=None,
                           chosen_size=chosen_size)
    else:
        limited = bool(scope_truncated or unprobed_hashes or (probed_set - verified_hashes))
        summary = _summary(eligible_hashes, all_hashes, probed_set, set(), unknown_hashes,
                           limited,
                           verified=verified_hashes, scope_total=scope_total, scope_truncated=scope_truncated,
                           reason_stats=reason_stats, maximum_confirmed=None,
                           limited_comparison=limited, unverified_truncated=bool(scope_truncated),
                           all_below_threshold=not limited, chosen_size=0)
        if limited:
            err = "未确认到可用的实测做种信息，未提交种子；可刷新后重试"
            if base_result.get("fallback_attempted"):
                err = "候选存在，但当前做种无法核验；未发送"
            return {**base_result, "status": "unknown", "candidate_summary": summary, "error": err}
        return {**base_result, "status": "no_live", "candidate_summary": summary,
                "error": f"实测做种均低于阈值 {threshold}，未提交种子"}

    selected_now = int(time.time())
    chosen_ev = selector.evaluate([chosen["row"]], stats, threshold=threshold, now=selected_now)[0]
    if chosen.get("oversize_ok") and chosen_ev.get("oversize_confirmable"):
        chosen_ev = promote_oversize(chosen_ev)
    selected = _selected_payload(chosen, chosen["row"], chosen_ev, _source_name(chosen["source_id"]))
    snapshot = _snapshot_from_candidates(candidates, chosen_size, source_id)

    # 4) Short final critical section: re-check token, scope, evidence, qB state/config.
    async with deferred.mutation_lock():
        check_now = int(time.time())
        if verify_scope_token(scope_token, user, now=check_now) is None:
            return {**base_result, "status": "scope_changed", "selected": selected, "candidate_summary": summary,
                    "error": "筛选范围已过期，请刷新列表后重试"}
        if _target_changed(client, config_fp) or not _client_current(client):
            return {**base_result, "status": "target_changed", "selected": selected, "candidate_summary": summary,
                    "error": "qBittorrent 目标配置已变化，未提交种子；请刷新后重试"}
        # Work ranking can choose a sibling. Recheck the original source item
        # after probing as well as the actual candidate checked by _finalize_smart.
        if mode == "work" and infohash and fb_sid:
            original_code, source_error = scope_target_code(infohash, fb_sid)
            if source_error or not original_code or _norm_code(original_code) != code_key:
                return {**base_result, "status": "scope_changed",
                        "error": "所选条目的来源或番号已变化，请刷新后重试"}
        out = await _finalize_smart(request_id, owner, mode, code_key, chosen, selected, summary, stats, scope,
                                    threshold, client, check_now, config_fp=config_fp,
                                    target=target or {}, snapshot=snapshot, chosen_size=chosen_size,
                                    oversize_ok=oversize_confirmed or None,
                                    scope_cutoff=scope_cutoff, scope_truncated=scope_truncated,
                                    source_filter=source_id, fallback_rows=fallback_rows)
        return {**base_result, **out} if fallback_used else out


async def _finalize_smart(request_id: str, owner: str, mode: str, code_key: str, chosen: dict[str, Any], selected: dict[str, Any],
                          summary: dict[str, Any], stats: dict[str, dict[str, int]], scope: dict[str, Any],
                          threshold: int, client: Any, now: int, *, config_fp: str = "",
                          target: dict[str, Any] | None = None,
                          snapshot: list[tuple[str, int, int, str]] | None = None,
                          chosen_size: int = 0, scope_cutoff: int = 0,
                          scope_truncated: bool = False,
                          source_filter: int | None = None,
                          oversize_ok: set[tuple[str, int]] | None = None,
                          fallback_rows: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    from .api import downloads as downloads_api

    base: dict[str, Any] = {"request_id": request_id, "selected": selected, "candidate_summary": summary}
    if scope.get("watch"):
        from . import watchlist as watchlist_mod
        if scope.get("watch_rev") != watchlist_mod.watch_revision(str(scope.get("watch_user") or "")):
            return {**base, "status": "scope_changed",
                    "error": "关注列表已变化，请刷新列表后再操作；本次未提交种子"}
    # Fail closed when the live-seed threshold changed while probing.
    if selector.min_seeders() != threshold:
        return {**base, "status": "evidence_changed", "error": "实测做种阈值已变化，未提交种子；请刷新后重试"}
    if _target_changed(client, config_fp) or not _client_current(client):
        return {**base, "status": "target_changed", "error": "qBittorrent 目标配置已变化，未提交种子；请刷新后重试"}
    infohash = chosen["infohash"]
    if not _stat_fresh(stats.get(infohash), now):
        return {**base, "status": "unknown", "error": "实测做种结果已过期，未提交种子；请刷新后重试"}
    # Scope membership again (a refresh may have changed filters/data during
    # probing).  Both work and exact modes must verify the ACTUAL chosen hash
    # under the current filters — never just "some sibling row still exists".
    # The bounded size-first read replaces the old 500/100k display window; when
    # the chosen hash is not in the bounded prefix, fall back to one explicit
    # single-hash membership query so a valid deep candidate is not misjudged.
    rows, _scope_total, _scope_truncated_now = await asyncio.to_thread(
        scope_candidates_meta, scope, code_key, limit=CANDIDATE_READ_MAX,
        infohash=infohash if mode == "exact" else "")
    # A JavBus fallback candidate was persisted for this operation only after
    # the scope read (its seeders are unknown until probed), so it may not pass
    # the feed's min_seeders SQL filter.  It belongs to THIS operation's
    # candidate set; nothing else is added.
    if fallback_rows:
        have = {str(r.get("infohash") or "").lower() for r in rows}
        rows = list(rows) + [r for r in fallback_rows
                             if str(r.get("infohash") or "").lower() not in have]
    chosen_in_scope = any(str(r.get("infohash") or "").lower() == infohash for r in rows)
    if not chosen_in_scope:
        chosen_in_scope = await asyncio.to_thread(_scope_has_hash, scope, code_key, infohash)
    if not chosen_in_scope:
        if mode == "work" and not rows:
            history = await asyncio.to_thread(_code_has_history, code_key)
            qb_same = False
            try:
                qb_same, history = await _work_duplicate_state(client, code_key)
            except Exception:  # noqa: BLE001 - qB unreadable: still no write
                pass
            if qb_same or history:
                return {**base, "status": "duplicate_review",
                        "qbit_result": {"ok": True, "same_code_present": qb_same, "local_history": history},
                        "error": "qBittorrent 中已有该番号的版本或历史下载记录，未自动发送；请先人工确认"}
        return {**base, "status": "scope_changed",
                "error": "选中版本已不在当前筛选范围内，未提交种子；不会自动改用其他候选，请刷新列表后重试"}
    # Lightweight range snapshot: any new/changed candidate at or above the
    # chosen size (or a newly truncated range) aborts before qB is touched;
    # quality/rating/title-only changes never enter the snapshot.
    if snapshot is not None:
        current_snapshot = await asyncio.to_thread(
            _candidate_snapshot, rows, scope, threshold, now, int(chosen_size or 0), source_filter,
            oversize_ok)
        if bool(_scope_truncated_now) != bool(scope_truncated) or current_snapshot != snapshot:
            return {**base, "status": "evidence_changed",
                    "error": "核验期间候选范围发生变化，未提交种子；请刷新后重试"}
    decision = selector.resolve_candidate(
        infohash, chosen["source_id"], None, stats,
        threshold=threshold, now=now,
    )
    if not decision.get("ok"):
        return {**base, "status": "evidence_changed", "error": "候选来源或证据已变化，未提交种子；请刷新后重试"}
    row = decision["row"]
    # Quality/time/title-only changes are display-only and must not reject.
    # Identity, source, size or size-conflict changes fail closed; never switch hash.
    if repo.send_evidence_rev(chosen["row"], int(chosen["source_id"])) != repo.send_evidence_rev(row, int(decision["source_id"])):
        return {**base, "status": "evidence_changed", "error": "候选来源或体积证据已变化，未提交种子；请刷新后重试"}
    ev = decision["evaluated"]
    if chosen.get("oversize_ok") and ev.get("oversize_confirmable"):
        ev = promote_oversize(ev)
    if not _smart_static(ev) or not ev.get("sendable") or ev.get("availability") != "available":
        return {**base, "status": "evidence_changed", "error": "候选已不符合发送条件（来源、大小或实测做种变化），未提交种子"}
    selected = _selected_payload({**chosen, "source_id": decision["source_id"], "infohash": infohash}, row, ev,
                                 _source_name(int(decision["source_id"])))
    base["selected"] = selected

    # Another request id (or the manual/deferred paths) may already have an
    # unresolved send for this work/hash. Check before any qB read/write so a
    # transient qB outage cannot bypass the duplicate-send protection.
    conflict = await asyncio.to_thread(unresolved_conflict, code_key, infohash, exclude_request_id=request_id)
    if conflict:
        return {**base, "status": "unresolved_conflict", "conflict": conflict,
                "error": conflict_message(conflict)}

    # qBittorrent must be readable before any write; failure is unknown, not a submit.
    try:
        tasks = await client.info()
    except Exception as exc:  # noqa: BLE001
        return {**base, "status": "unknown", "qbit_result": {"checked": False, "error": redact.sanitize_error(exc, 160)},
                "error": "无法读取 qBittorrent 任务列表，未提交种子；请稍后重试"}
    present_hashes = {str(t.get("hash") or "").lower() for t in tasks}
    snap = settings_store.qbit_config_snapshot()
    savepath = snap["savepath"]
    category = snap["category"]
    if infohash in present_hashes:
        reason = "已在 qBittorrent 任务列表里"
        try:
            _ledger_smart(infohash, "exists", reason, savepath, category, downloads_api)
        except Exception:  # noqa: BLE001
            logger.exception("smart ledger write failed for already-present task")
        return {**base, "status": "already_present", "qbit_result": {"ok": True, "already": True},
                "error": reason}
    if mode == "work":
        qb_same_code, history = await _work_duplicate_state(client, code_key, present_hashes)
        if qb_same_code or history:
            return {**base, "status": "duplicate_review",
                    "qbit_result": {"ok": True, "same_code_present": qb_same_code, "local_history": history},
                    "error": "qBittorrent 中已有该番号的版本或历史下载记录，未自动发送；请先人工确认"}

    # Persist the chosen version and target fingerprint BEFORE touching qB.
    # Recompute the authoritative target snapshot at the final gate; any
    # change since the last check aborts before a write to either destination.
    cur_target, cur_fp, cur_tf, cur_af = _target_identity(client)
    if not hmac.compare_digest(cur_fp, config_fp):
        return {**base, "status": "target_changed",
                "error": "qBittorrent 目标配置已变化，未提交种子；请刷新后重试"}
    if not _client_current(client):
        return {**base, "status": "target_changed",
                "error": "当前 qBittorrent 客户端与最新设置不一致，未提交种子；请刷新后重试"}
    if not _op_before_submit(request_id, owner, selected, summary, scope, cur_target, cur_fp,
                            cur_tf, cur_af, now):
        return _ownership_lost(request_id, "未能写入发送前记录或已被其他请求处理，提交结果未确认；请先在发送历史中核对，勿重复提交")
    if not _op_mark_submitting(request_id, owner, now):
        return _ownership_lost(request_id, "发送前状态更新失败或已被其他请求处理，提交结果未确认；请先在发送历史中核对，勿重复提交")
    # Last look at the live settings immediately before the single add call.
    _last_target, last_fp, _ltf, _laf = _target_identity(client)
    if not hmac.compare_digest(last_fp, cur_fp) or not _client_current(client):
        return {**base, "status": "target_changed",
                "error": "qBittorrent 目标配置在提交前发生变化，未提交种子；请刷新后重试"}

    magnet = downloads_api._magnet_for(row, infohash)
    try:
        added = await client.add(magnet, savepath=savepath, category=category)
    except qbit.QbitPreSubmitError as exc:
        # QbitPreSubmitError is only raised by checks that run before the single
        # torrents/add POST. No submit happened, so do not create an uncertain
        # blocking ledger entry; keep the disposition provably not attempted.
        safe = redact.sanitize_error(exc, 200)
        return {**base, "status": "not_sent", "submit_disposition": "not_attempted",
                "qbit_result": {"ok": False, "submitted": False, "error": safe},
                "error": f"发送前检查失败，未提交种子：{safe}"}
    except Exception as exc:  # noqa: BLE001 - timeout may have delivered; verify read-only
        safe = redact.sanitize_error(exc, 200)
        try:
            current = await client.info()
            present = {str(t.get("hash") or "").lower() for t in current}
        except Exception:  # noqa: BLE001
            _best_effort_uncertain(infohash, safe, savepath, category, downloads_api)
            return {**base, "status": "uncertain",
                    "qbit_result": {"ok": False, "uncertain": True, "error": safe},
                    "error": "发送结果未确认，且无法读取 qB 任务列表复核；请先在 qB 中检查，勿重复提交"}
        if infohash in present:
            reason = "发送异常后确认 qB 中已存在"
            try:
                _ledger_smart(infohash, "exists", reason, savepath, category, downloads_api)
            except Exception:  # noqa: BLE001 - external task exists; keep uncertain instead of failed
                logger.exception("smart ledger write failed after exception verification")
                return {**base, "status": "uncertain",
                        "qbit_result": {"ok": True, "already": True, "verified_after_error": True, "ledger_failed": True},
                        "error": "qB 中已确认该任务存在，但本地发送账本写入失败；请核对发送历史，勿重复提交"}
            return {**base, "status": "already_present",
                    "qbit_result": {"ok": True, "already": True, "verified_after_error": True},
                    "error": reason}
        _best_effort_uncertain(infohash, safe, savepath, category, downloads_api)
        return {**base, "status": "uncertain", "qbit_result": {"ok": False, "uncertain": True, "error": safe},
                "error": "发送结果未确认，且 qB 任务列表里暂未看到该版本；请先在 qB 中检查，勿重复提交"}

    if added is False:
        # Never trust "Fails." alone: verify the exact hash before reporting already_present.
        try:
            current = await client.info()
            present = {str(t.get("hash") or "").lower() for t in current}
        except Exception as exc:  # noqa: BLE001
            safe = redact.sanitize_error(exc, 160)
            _best_effort_uncertain(infohash, f"qB 表示已存在，但复核失败: {safe}", savepath, category, downloads_api)
            return {**base, "status": "uncertain",
                    "qbit_result": {"ok": False, "already": False, "uncertain": True, "error": safe},
                    "error": "qBittorrent 表示任务已存在，但无法读取任务列表确认；请先在 qB 中核对，勿重复提交"}
        if infohash in present:
            reason = "qBittorrent 表示已存在，任务列表复核确认"
            try:
                _ledger_smart(infohash, "exists", reason, savepath, category, downloads_api)
            except Exception:  # noqa: BLE001
                logger.exception("smart ledger write failed for verified already-present task")
                return {**base, "status": "uncertain",
                        "qbit_result": {"ok": True, "already": True, "ledger_failed": True},
                        "error": "qB 中已确认该任务存在，但本地发送账本写入失败；请核对发送历史，勿重复提交"}
            return {**base, "status": "already_present", "qbit_result": {"ok": True, "already": True},
                    "error": reason}
        safe = "qBittorrent 表示已存在，但任务列表未找到该 hash"
        _best_effort_uncertain(infohash, safe, savepath, category, downloads_api)
        return {**base, "status": "uncertain",
                "qbit_result": {"ok": False, "already": False, "uncertain": True},
                "error": "qBittorrent 表示任务已存在，但任务列表里未确认该版本；请先在 qB 中核对，勿重复提交"}

    # External add accepted. If the local ledger cannot be committed, the
    # operation must remain uncertain (never "failed" and never retried).
    try:
        _ledger_smart(infohash, "added", "", savepath, category, downloads_api)
    except Exception:  # noqa: BLE001
        logger.exception("smart ledger write failed after successful add")
        return {**base, "status": "uncertain",
                "qbit_result": {"ok": True, "accepted": True, "already": False, "ledger_failed": True},
                "error": "任务已提交，但本地发送账本写入失败；请先在 qBittorrent 确认，勿重复提交"}
    return {**base, "status": "sent", "qbit_result": {"ok": True, "accepted": True, "already": False}}


def _ledger_smart(infohash: str, status: str, error: str, savepath: str, category: str, downloads_api: Any) -> None:
    """Single transaction for download log + code ledger + deferred mark."""
    with db.atomic():
        repo.log_download(infohash, qbit_hash=infohash if status != "uncertain" else None,
                          savepath=savepath, category=category, status=status, error=error or None)
        if status != "uncertain":
            repo.record_code_for(infohash, status=status)
            deferred.mark(infohash, "sent", error=error or "智能下载发送成功")
    downloads_api._recent[infohash] = time.time()
    downloads_api.invalidate_cache()


def _best_effort_uncertain(infohash: str, error: str, savepath: str, category: str, downloads_api: Any) -> None:
    try:
        _ledger_smart(infohash, "uncertain", error, savepath, category, downloads_api)
    except Exception:  # noqa: BLE001
        logger.exception("smart uncertain ledger write failed")


async def verify_operation(request_id: str, user: str, client: Any) -> dict[str, Any] | None:
    """Read-only exact-hash check against the original target identity.

    Only a present exact hash may settle a non-terminal local record; an absent
    hash never proves the seed was not submitted.  Credential rotation on the
    same destination is reported separately from a destination change.
    """
    op = _op_get(request_id)
    if not op or str(op.get("user") or "") != user:
        return None
    now = int(time.time())
    selected = _json_or_empty(op.get("selected_json"))
    infohash = str(op.get("selected_infohash") or selected.get("infohash") or "").strip().lower()
    base: dict[str, Any] = {
        "request_id": request_id, "infohash": infohash, "checked_at": now, "read_only": True,
        "target_changed": False, "credential_changed": False,
    }
    if not infohash:
        return {**base, "status": "not_applicable", "error": "该操作尚未选中版本，没有可核验的 infohash"}
    if not op.get("target_fp") and not op.get("config_fp"):
        return {**base, "status": "target_unverified", "target_changed": True,
                "error": "该历史记录未保存目标配置指纹，无法确认核验对象"}
    _target, current_fp, current_tf, current_af = _target_identity(client)
    if op.get("target_fp"):
        if not hmac.compare_digest(str(op.get("target_fp") or ""), current_tf):
            return {**base, "status": "target_changed", "target_changed": True,
                    "error": "qBittorrent 目标地址/保存路径/分类与发送时不同，未执行核验；请按发送时的目标人工检查"}
        base["credential_changed"] = bool(
            op.get("auth_fp") and not hmac.compare_digest(str(op.get("auth_fp") or ""), current_af)
        )
    elif not hmac.compare_digest(str(op.get("config_fp") or ""), current_fp):
        return {**base, "status": "target_changed", "target_changed": True,
                "error": "qBittorrent 目标配置与发送时不同，未执行核验；请按发送时的目标人工检查"}
    try:
        tasks = await client.info()
    except Exception as exc:  # noqa: BLE001
        return {**base, "status": "unavailable", "error": redact.sanitize_error(exc, 160)}
    present = {str(t.get("hash") or "").lower() for t in tasks}
    if infohash in present:
        status = str(op.get("status") or "")
        if status not in ("sent", "already_present"):
            hb = int(op.get("heartbeat_at") or op.get("updated_at") or 0)
            if status == "in_progress" and now - hb <= OP_STALE_SEC:
                return {**base, "status": "present", "found_present": True, "settled": False,
                        "error": "qBittorrent 中已找到该版本；该操作仍在处理中，本地状态由发送流程收尾"}
            if not _confirm_operation_present(op, infohash, now):
                fresh = _op_get(request_id) or op
                if str(fresh.get("status") or "") not in ("sent", "already_present"):
                    return {**base, "status": "unavailable", "found_present": True,
                            "error": "qBittorrent 中已找到该版本，但本地记录更新失败；请稍后重试核对"}
        return {**base, "status": "present", "settled": True, "error": ""}
    return {**base, "status": "absent", "error": "qBittorrent 任务列表中未找到该版本；这不代表从未提交，请勿重复发送"}


def _confirm_operation_present(op: dict[str, Any], infohash: str, now: int) -> bool:
    """Exact hash confirmed in qB: settle once via CAS, never resend or downgrade."""
    from .api import downloads as downloads_api

    request_id = str(op.get("request_id") or "")
    selected = _json_or_empty(op.get("selected_json"))
    target = _json_or_empty(op.get("target_json"))
    old_result = _json_or_empty(op.get("result_json"))
    result = {**old_result, "request_id": request_id, "status": "already_present", "error": "",
              "submit_disposition": "confirmed_present", "selected": selected}
    try:
        with db.atomic():
            with db.session() as conn:
                cur = conn.execute(
                    """UPDATE smart_operations
                          SET status='already_present', stage='done', result_json=?, last_error=NULL,
                              submit_disposition='confirmed_present',
                              resolved_at=?, updated_at=?, heartbeat_at=?
                        WHERE request_id=? AND status NOT IN ('sent','already_present')
                          AND (status IN ('uncertain','not_sent','failed')
                               OR (status='in_progress' AND COALESCE(heartbeat_at, updated_at) <= ?))""",
                    (json.dumps(result, ensure_ascii=False), now, now, now, request_id, now - OP_STALE_SEC),
                )
                updated = cur.rowcount == 1
            if updated:
                _ledger_smart(
                    infohash, "already_present", "已在 qBittorrent 中核对到该版本",
                    str(target.get("savepath") or ""), str(target.get("category") or ""),
                    downloads_api,
                )
            else:
                with db.session() as conn:
                    row = conn.execute(
                        "SELECT status FROM smart_operations WHERE request_id=?", (request_id,)
                    ).fetchone()
                return bool(row and str(row["status"]) in ("sent", "already_present"))
    except Exception:  # noqa: BLE001 - keep uncertain if ledger/state cannot be settled
        logger.exception("smart verify settle failed")
        return False
    return True
