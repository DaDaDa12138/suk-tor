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
import time
from typing import Any

from . import auth, db, deferred, redact, repo, repo_list, selector, settings_store, sources

logger = logging.getLogger(__name__)

GIB = 1024**3
PROBE_TTL = 300
POOL_MAX = 24
PROBE_TIMEOUT = 8.0
SCOPE_TTL = 600
SCOPE_VERSION = 1

SCOPE_KEYS = (
    "q", "category", "scope", "min_seeders", "cover", "min_size", "max_size",
    "source_id", "filter", "days", "tag", "maker", "min_rating", "max_rating",
    "unrated", "lang", "hide_downloaded", "hide_viewed", "include_downloaded",
    "min_year", "preferred", "all_versions",
)

_probe_cache: dict[str, dict[str, int]] = {}
_probe_locks: dict[int, asyncio.Lock] = {}


def _probe_lock() -> asyncio.Lock:
    loop = asyncio.get_running_loop()
    key = id(loop)
    lock = _probe_locks.get(key)
    if lock is None:
        lock = asyncio.Lock()
        _probe_locks[key] = lock
    return lock


def reset_probe_cache() -> None:
    _probe_cache.clear()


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
    source_id = _int("source_id")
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
        "days": min(365, max(0, _int("days"))),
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
    }


def _b64e(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def _b64d(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def _scope_sig(body: str) -> str:
    key = hashlib.sha256(auth._sign_key() + b"suk.smart.scope.v1").digest()
    return hmac.new(key, body.encode("ascii"), hashlib.sha256).hexdigest()[:40]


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


def scope_rows(scope: dict[str, Any], code_key: str, *, limit: int = 500) -> list[dict[str, Any]]:
    """Rows of one code under the exact feed filter semantics of the scope."""
    source_id = int(scope.get("source_id") or 0)
    code_source_id = 0
    if source_id:
        src = sources.get_source(source_id)
        if src and (src.get("kind") or "nyaa") == "javdb":
            code_source_id = source_id
    rows, _total = repo_list.list_torrents(
        page=1, limit=limit, query=str(scope.get("q") or ""), sort="date",
        code_source_id=code_source_id,
        category=str(scope.get("category") or ""),
        scope=str(scope.get("scope") or ""),
        min_seeders=int(scope.get("min_seeders") or 0),
        cover=str(scope.get("cover") or "any"),
        min_size=int(scope.get("min_size") or 0),
        max_size=int(scope.get("max_size") or 0),
        code=code_key,
        source_id=source_id,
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
    )
    if source_id:
        rows = repo.apply_source_evidence(rows, source_id)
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


def _smart_static(ev: dict[str, Any]) -> bool:
    reasons = ev.get("reasons") or []
    if not ev.get("eligible"):
        return False
    if int(ev.get("quality_tier") or 0) <= 0:
        return False
    if str(ev.get("quality_confidence") or "") == "conflict":
        return False
    if "quality_conflict" in reasons or "quality_unknown" in reasons:
        return False
    return True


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


def _build_candidates(base_rows: list[dict[str, Any]], scope: dict[str, Any], threshold: int, now: int, only_hash: str | None = None) -> list[dict[str, Any]]:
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
                out.append({"infohash": h, "source_id": sid, "row": row, "ev": ev, "static_ok": _smart_static(ev)})
            else:
                grouped.setdefault(sid, []).append((h, dict(base), str(rel.get("kind") or "")))
    for sid, entries in grouped.items():
        rows = repo.apply_source_evidence([e[1] for e in entries], sid)
        for (h, _base, _kind), row in zip(entries, rows):
            ev = selector.evaluate([row], {}, threshold=threshold, now=now)[0]
            out.append({"infohash": h, "source_id": sid, "row": row, "ev": ev, "static_ok": _smart_static(ev)})
    return out


def _select_pool(candidates: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], set[str], set[str], bool]:
    eligible = [c for c in candidates if c["static_ok"]]
    eligible_hashes = {c["infohash"] for c in eligible}
    all_hashes = {c["infohash"] for c in candidates}
    conf_rank = {"high": 3, "medium": 2, "low": 1}

    def ckey(c: dict[str, Any]) -> tuple:
        ev = c["ev"]
        row = c["row"]
        q = selector.quality_of(row)
        return (
            -int(ev.get("quality_tier") or 0),
            -int(row.get("seeders") or 0),
            -conf_rank.get(str(ev.get("quality_confidence") or ""), 0),
            -int(row.get("completed") or 0),
            -int(q.get("secondary") or 0),
            abs(int(row.get("size_bytes") or 0) - 4 * GIB),
            -selector._time_key(row),
            c["infohash"],
            int(c["source_id"]),
        )

    # One best entry per hash for pool selection; all entries of a chosen hash
    # stay in the pool so a conflict-free source of the same hash can win.
    best_by_hash: dict[str, dict[str, Any]] = {}
    for c in sorted(eligible, key=ckey):
        best_by_hash.setdefault(c["infohash"], c)
    by_tier: dict[int, list[str]] = {}
    for h, c in best_by_hash.items():
        by_tier.setdefault(int(c["ev"].get("quality_tier") or 0), []).append(h)
    for tier in by_tier:
        by_tier[tier].sort(key=lambda h: ckey(best_by_hash[h]))

    quotas = {4: 12, 3: 8, 2: 4, 1: 4}
    chosen: list[str] = []
    for tier in (4, 3, 2, 1):
        for h in by_tier.get(tier, [])[: quotas[tier]]:
            if h not in chosen:
                chosen.append(h)
    if len(chosen) < POOL_MAX:
        leftovers = [h for h in sorted(best_by_hash, key=lambda h: ckey(best_by_hash[h])) if h not in chosen]
        chosen.extend(leftovers[: POOL_MAX - len(chosen)])
    chosen = chosen[:POOL_MAX]
    chosen_set = set(chosen)
    pool = [c for c in candidates if c["infohash"] in chosen_set and c["static_ok"]]
    truncated = len(eligible_hashes) > len(chosen_set)
    return pool, eligible_hashes, all_hashes, truncated


async def probe_hashes(hashes: list[str], now: int, *, timeout: float = PROBE_TIMEOUT) -> dict[str, dict[str, int]]:
    result: dict[str, dict[str, int]] = {}
    pending: list[str] = []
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
            stat = (found or {}).get(h)
            if not stat:
                continue
            checked = int(stat.get("checked_at") or done)
            if checked <= 0:
                continue
            entry = {
                "seeders": int(stat.get("seeders") or 0),
                "leechers": int(stat.get("leechers") or 0),
                "completed": int(stat.get("completed") or 0),
                "checked_at": checked,
            }
            _probe_cache[h] = entry
            result[h] = dict(entry)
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
        c["ev"] = ev
        if not _smart_static(ev):
            continue
        if ev.get("availability") == "available" and int(ev.get("seeders") or 0) >= threshold:
            available_hashes.add(h)
            available.append(c)
    def key(c: dict[str, Any]) -> tuple:
        ev = c["ev"]
        row = c["row"]
        q = selector.quality_of(row)
        return (
            -int(ev.get("quality_tier") or 0),
            -int(ev.get("seeders") or 0),
            -conf_rank.get(str(ev.get("quality_confidence") or ""), 0),
            -int(ev.get("completed") or 0),
            -int(q.get("secondary") or 0),
            abs(int(row.get("size_bytes") or 0) - 4 * GIB),
            -selector._time_key(row),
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


def _op_start(request_id: str, user: str, fingerprint: str, mode: str, code_key: str, infohash: str, now: int) -> bool:
    try:
        with db.session() as conn:
            conn.execute(
                """INSERT INTO smart_operations(request_id,user,fingerprint,mode,code_key,infohash,status,result_json,created_at,updated_at)
                   VALUES(?,?,?,?,?,?,?,?,?,?)""",
                (request_id, user, fingerprint, mode, code_key, infohash, "in_progress", "{}", now, now),
            )
        return True
    except Exception:  # noqa: BLE001 - unique constraint = concurrent duplicate
        return False


def _op_finish(request_id: str, result: dict[str, Any], now: int) -> None:
    with db.session() as conn:
        conn.execute(
            "UPDATE smart_operations SET status=?, result_json=?, updated_at=? WHERE request_id=?",
            (str(result.get("status") or "failed"), json.dumps(result, ensure_ascii=False), now, request_id),
        )


def _op_prior(op: dict[str, Any]) -> dict[str, Any] | None:
    try:
        data = json.loads(op.get("result_json") or "{}")
    except Exception:  # noqa: BLE001
        data = {}
    if not data:
        return None
    data["request_id"] = op["request_id"]
    data["replayed"] = True
    return data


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


def _summary(eligible: set[str], all_hashes: set[str], probed: set[str], available: set[str], unknown: set[str], truncated: bool, extra: str = "") -> dict[str, Any]:
    notes: list[str] = []
    excluded = len(all_hashes - eligible)
    if excluded:
        notes.append(f"已排除 {excluded} 个不符合条件的候选")
    if unknown:
        notes.append(f"未知 {len(unknown)} 个候选未取得实测结果")
    if truncated:
        notes.append("有限比较：候选较多，仅比较高清晰度与部分后备版本")
    if extra:
        notes.append(extra)
    reason = "；".join(notes) or "有限比较：已核验全部候选"
    return {
        "included": len(eligible),
        "excluded": len(all_hashes - eligible),
        "probed": len(probed),
        "available": len(available),
        "unknown": len(unknown),
        "truncated": truncated,
        "reason": reason,
    }


async def handle_smart(body: Any, user: str, client: Any) -> dict[str, Any]:
    now = int(time.time())
    request_id = str(getattr(body, "request_id", "") or "").strip()
    mode = str(getattr(body, "mode", "") or "")
    code_key = str(getattr(body, "code_key", "") or "").strip().upper()
    infohash = str(getattr(body, "infohash", "") or "").strip().lower()
    source_id = getattr(body, "source_id", None)
    scope_token = str(getattr(body, "scope_token", "") or "")
    base_result: dict[str, Any] = {"request_id": request_id, "status": "failed"}
    payload = verify_scope_token(scope_token, user, now=now)
    if not payload:
        return {**base_result, "status": "scope_changed", "error": "筛选范围已失效，请刷新列表后重试"}
    scope = normalize_scope(payload.get("scope") or {})
    token_mode = str(payload.get("mode") or "")
    token_target = str(payload.get("target") or "")
    if token_mode != mode or mode not in ("work", "exact"):
        return {**base_result, "status": "scope_changed", "error": "筛选范围与请求不匹配，请刷新列表后重试"}
    if mode == "work":
        if not code_key or (token_target and token_target != code_key):
            return {**base_result, "status": "scope_changed", "error": "目标番号不在当前筛选范围内，请刷新后重试"}
        if infohash:
            target = repo.get(infohash)
            if not target or str(target.get("code_key") or "").upper() != code_key:
                return {**base_result, "status": "scope_changed", "error": "目标与番号不匹配，请刷新后重试"}
    else:
        if not infohash or token_target != infohash:
            return {**base_result, "status": "scope_changed", "error": "目标版本不在当前筛选范围内，请刷新后重试"}
        target = repo.get(infohash)
        if not target:
            return {**base_result, "status": "scope_changed", "error": "该版本已不存在，请刷新后重试"}
        if code_key and str(target.get("code_key") or "").upper() != code_key:
            return {**base_result, "status": "scope_changed", "error": "目标与番号不匹配，请刷新后重试"}
        code_key = str(target.get("code_key") or "").upper()
    if not code_key:
        return {**base_result, "status": "scope_changed", "error": "该版本没有可用番号，请刷新后重试"}
    if scope.get("source_id") and source_id and int(source_id) != int(scope["source_id"]):
        return {**base_result, "status": "scope_changed", "error": "所选来源不在当前筛选范围内，请刷新后重试"}
    fingerprint = _fingerprint(mode, code_key, infohash, source_id, scope)
    prior = _op_get(request_id)
    if prior:
        if prior["fingerprint"] != fingerprint or prior["user"] != user:
            return {**base_result, "status": "scope_changed", "error": "该请求编号已绑定到其他目标，请刷新后重试"}
        if prior["status"] == "in_progress":
            if now - int(prior["updated_at"] or 0) <= 120:
                return {**base_result, "status": "busy", "error": "相同请求正在处理中，请稍候"}
            stale = {**base_result, "status": "uncertain",
                     "error": "上次处理中断，无法确认是否已发送；请先在 qBittorrent 查看，再决定是否重新发起"}
            _op_finish(request_id, stale, now)
            return stale
        return _op_prior(prior) or {**base_result, "status": "failed", "error": "请求记录损坏，请刷新后重试"}
    if not _op_start(request_id, user, fingerprint, mode, code_key, infohash, now):
        again = _op_get(request_id)
        if again and again["status"] == "in_progress":
            return {**base_result, "status": "busy", "error": "相同请求正在处理中，请稍候"}
        return _op_prior(again) if again else {**base_result, "status": "busy", "error": "请求正在处理中"}

    result: dict[str, Any] = {**base_result}
    try:
        result = await _run_smart(
            request_id, mode, code_key, infohash, source_id, scope, scope_token, user, client, now
        )
    except Exception as exc:  # noqa: BLE001 - never leak internals
        logger.exception("smart download failed")
        result = {**base_result, "status": "failed",
                  "error": redact.sanitize_error(exc, 200)}
    _op_finish(request_id, result, int(time.time()))
    return result


async def _run_smart(request_id: str, mode: str, code_key: str, infohash: str, source_id: int | None,
                     scope: dict[str, Any], scope_token: str, user: str, client: Any, now: int) -> dict[str, Any]:
    threshold = selector.min_seeders()
    base_result: dict[str, Any] = {"request_id": request_id}
    # 1) Current scope membership for the target code (server re-evaluates).
    scoped = await asyncio.to_thread(scope_rows, scope, code_key)
    if mode == "work":
        if not scoped:
            return {**base_result, "status": "scope_changed", "error": "当前筛选范围已不包含该番号，请刷新列表后重试"}
    else:
        if not any(str(r.get("infohash") or "").lower() == infohash for r in scoped):
            return {**base_result, "status": "scope_changed", "error": "当前筛选范围已不包含该版本，请刷新列表后重试"}

    # 2) Candidate matrix: per (hash, source) own evidence; smart requires known quality.
    base_rows = scoped
    candidates = await asyncio.to_thread(
        _build_candidates, base_rows, scope, threshold, now, infohash if mode == "exact" else None
    )
    if source_id is not None:
        candidates = [c for c in candidates if int(c["source_id"]) == int(source_id)]
    pool, eligible_hashes, all_hashes, truncated = _select_pool(candidates)
    if not eligible_hashes:
        return {**base_result, "status": "no_eligible",
                "candidate_summary": _summary(set(), all_hashes, set(), set(), set(), False,
                                               "没有符合大小、清晰度和来源要求的候选"),
                "error": "没有符合大小、清晰度和来源要求的候选"}
    if not pool:
        return {**base_result, "status": "no_eligible",
                "candidate_summary": _summary(eligible_hashes, all_hashes, set(), set(), set(), truncated,
                                               "没有可核验的候选"),
                "error": "没有可核验的候选"}

    # 3) Probe outside the write lock: distinct hashes once, bounded pool only.
    pool_hashes = sorted({c["infohash"] for c in pool})
    probe_now = int(time.time())
    stats = await probe_hashes(pool_hashes, probe_now)
    available, available_hashes, unknown_hashes = _rank_available(pool, stats, threshold, int(time.time()))
    summary = _summary(eligible_hashes, all_hashes, set(pool_hashes), available_hashes, unknown_hashes, truncated)
    if not available:
        if unknown_hashes or truncated:
            return {**base_result, "status": "unknown", "candidate_summary": summary,
                    "error": "未确认到可用的实测做种信息，未提交种子；可刷新后重试"}
        return {**base_result, "status": "no_live", "candidate_summary": summary,
                "error": f"实测做种均低于阈值 {threshold}，未提交种子"}

    chosen = available[0]
    selected_now = int(time.time())
    chosen_ev = selector.evaluate([chosen["row"]], stats, threshold=threshold, now=selected_now)[0]
    selected = _selected_payload(chosen, chosen["row"], chosen_ev, _source_name(chosen["source_id"]))

    # 4) Short final critical section: re-check token, scope, evidence, qB state/config.
    async with deferred.mutation_lock():
        check_now = int(time.time())
        if verify_scope_token(scope_token, user, now=check_now) is None:
            return {**base_result, "status": "scope_changed", "selected": selected, "candidate_summary": summary,
                    "error": "筛选范围已过期，请刷新列表后重试"}
        return await _finalize_smart(request_id, mode, code_key, chosen, selected, summary, stats, scope,
                                     threshold, client, check_now)


async def _finalize_smart(request_id: str, mode: str, code_key: str, chosen: dict[str, Any], selected: dict[str, Any],
                          summary: dict[str, Any], stats: dict[str, dict[str, int]], scope: dict[str, Any],
                          threshold: int, client: Any, now: int) -> dict[str, Any]:
    from .api import downloads as downloads_api

    base: dict[str, Any] = {"request_id": request_id, "selected": selected, "candidate_summary": summary}
    # Fail closed when the live-seed threshold changed while probing.
    if selector.min_seeders() != threshold:
        return {**base, "status": "evidence_changed", "error": "实测做种阈值已变化，未提交种子；请刷新后重试"}
    infohash = chosen["infohash"]
    if not _stat_fresh(stats.get(infohash), now):
        return {**base, "status": "unknown", "error": "实测做种结果已过期，未提交种子；请刷新后重试"}
    # Scope membership again (a refresh may have changed filters/data during probing).
    rows = await asyncio.to_thread(scope_rows, scope, code_key)
    if not rows:
        if mode == "work":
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
        return {**base, "status": "scope_changed", "error": "当前筛选范围已变化，未提交种子；请刷新列表后重试"}
    if mode == "exact" and not any(str(r.get("infohash") or "").lower() == infohash for r in rows):
        return {**base, "status": "scope_changed", "error": "该版本已不在当前筛选范围内，未提交种子；请刷新列表后重试"}
    decision = selector.resolve_candidate(
        infohash, chosen["source_id"], str(chosen["row"].get("evidence_rev") or ""), stats,
        threshold=threshold, now=now,
    )
    if not decision.get("ok"):
        return {**base, "status": "evidence_changed", "error": "候选来源或证据已变化，未提交种子；请刷新后重试"}
    row = decision["row"]
    ev = decision["evaluated"]
    if not _smart_static(ev) or not ev.get("sendable") or ev.get("availability") != "available":
        return {**base, "status": "evidence_changed", "error": "候选已不符合发送条件（来源、清晰度或实测做种变化），未提交种子"}
    selected = _selected_payload({**chosen, "source_id": decision["source_id"], "infohash": infohash}, row, ev,
                                 _source_name(int(decision["source_id"])))
    base["selected"] = selected

    # qBittorrent must be readable before any write; failure is unknown, not a submit.
    try:
        tasks = await client.info()
    except Exception as exc:  # noqa: BLE001
        return {**base, "status": "unknown", "qbit_result": {"checked": False, "error": redact.sanitize_error(exc, 160)},
                "error": "无法读取 qBittorrent 任务列表，未提交种子；请稍后重试"}
    present_hashes = {str(t.get("hash") or "").lower() for t in tasks}
    if infohash in present_hashes:
        reason = "已在 qBittorrent 任务列表里"
        settings = settings_store.get_all()
        savepath = str(settings.get("qbit.savepath") or "")
        category = str(settings.get("qbit.category") or "")
        repo.log_download(infohash, qbit_hash=infohash, savepath=savepath, category=category,
                          status="exists", error=reason)
        repo.record_code_for(infohash, status="exists")
        deferred.mark(infohash, "sent", error=reason)
        downloads_api._recent[infohash] = time.time()
        downloads_api.invalidate_cache()
        return {**base, "status": "already_present", "qbit_result": {"ok": True, "already": True},
                "error": reason}
    if mode == "work":
        qb_same_code, history = await _work_duplicate_state(client, code_key, present_hashes)
        if qb_same_code or history:
            return {**base, "status": "duplicate_review",
                    "qbit_result": {"ok": True, "same_code_present": qb_same_code, "local_history": history},
                    "error": "qBittorrent 中已有该番号的版本或历史下载记录，未自动发送；请先人工确认"}

    settings = settings_store.get_all()
    savepath = str(settings.get("qbit.savepath") or "")
    category = str(settings.get("qbit.category") or "")
    magnet = downloads_api._magnet_for(row, infohash)
    try:
        added = await client.add(magnet, savepath=savepath, category=category)
    except Exception as exc:  # noqa: BLE001 - timeout may have delivered; verify read-only
        safe = redact.sanitize_error(exc, 200)
        try:
            current = await client.info()
            present = {str(t.get("hash") or "").lower() for t in current}
        except Exception:  # noqa: BLE001
            repo.log_download(infohash, qbit_hash=None, savepath=savepath, category=category,
                              status="uncertain", error=safe)
            downloads_api._recent[infohash] = time.time()
            downloads_api.invalidate_cache()
            return {**base, "status": "uncertain",
                    "qbit_result": {"ok": False, "uncertain": True, "error": safe},
                    "error": "发送结果未确认，且无法读取 qB 任务列表复核；请先在 qB 中检查，勿重复提交"}
        if infohash in present:
            reason = "发送异常后确认 qB 中已存在"
            repo.log_download(infohash, qbit_hash=infohash, savepath=savepath, category=category,
                              status="exists", error=reason)
            repo.record_code_for(infohash, status="exists")
            deferred.mark(infohash, "sent", error=reason)
            downloads_api._recent[infohash] = time.time()
            downloads_api.invalidate_cache()
            return {**base, "status": "already_present",
                    "qbit_result": {"ok": True, "already": True, "verified_after_error": True},
                    "error": reason}
        repo.log_download(infohash, qbit_hash=None, savepath=savepath, category=category,
                          status="uncertain", error=safe)
        downloads_api._recent[infohash] = time.time()
        downloads_api.invalidate_cache()
        return {**base, "status": "uncertain", "qbit_result": {"ok": False, "uncertain": True, "error": safe},
                "error": "发送结果未确认，且 qB 任务列表里暂未看到该版本；请先在 qB 中检查，勿重复提交"}
    if added is False:
        reason = "qBittorrent 表示该任务已存在"
        repo.log_download(infohash, qbit_hash=infohash, savepath=savepath, category=category,
                          status="exists", error=reason)
        repo.record_code_for(infohash, status="exists")
        deferred.mark(infohash, "sent", error=reason)
        downloads_api._recent[infohash] = time.time()
        downloads_api.invalidate_cache()
        return {**base, "status": "already_present", "qbit_result": {"ok": True, "already": True},
                "error": reason}
    repo.log_download(infohash, qbit_hash=infohash, savepath=savepath, category=category, status="added")
    repo.record_code_for(infohash, status="added")
    deferred.mark(infohash, "sent", error="智能下载发送成功")
    downloads_api._recent[infohash] = time.time()
    downloads_api.invalidate_cache()
    return {**base, "status": "sent", "qbit_result": {"ok": True, "accepted": True, "already": False}}
