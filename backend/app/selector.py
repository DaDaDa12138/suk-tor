"""Candidate policy: size, per-version quality, availability and deterministic recommendation.

Closed lower / open upper range: 1 GiB <= size_bytes < 10 GiB (1 GiB = 1024^3).
Quality evidence comes ONLY from the torrent's own title / version labels.
Never infer 4K from size, work-level tags, shared titles or site categories.
"""

from __future__ import annotations

import logging
import re
import time
from typing import Any, Iterable

from . import db, discovery, evidence, history as history_facts, peers, redact, repo, time_evidence
from . import identity
from .numbering import normalize_query, parse_code

logger = logging.getLogger(__name__)

GIB = 1024**3
MIN_BYTES = 1 * GIB
MAX_BYTES = 10 * GIB
HARD_MAX_BYTES = MAX_BYTES
# Kept for older imports; the real threshold is settings-driven (deferred_min_seeders).
PREFERRED_MAX_BYTES = MAX_BYTES
MIN_LIVE_SEEDERS = 1
MAX_PER_CODE = 24
LIVE_FRESH_SEC = 1800
MAX_TITLE_LEN = 300


def _code_matches_query(code_key: str, norm: str, needle: str) -> bool:
    """番号搜索：库里的 code_key 可能保留来源写法（START-679），
    用户输入的归一形式不带分隔符（START679），两边都要能对上。"""
    ck = str(code_key or "").lower()
    if not ck:
        return False
    if needle and needle in ck:
        return True
    if not norm:
        return False
    if ck.startswith(norm) or norm in ck:
        return True
    compact = re.sub(r"[^a-z0-9]", "", ck)
    return compact.startswith(norm) or norm in compact

_HASH_RE = re.compile(r"^[0-9a-f]{40}$")
_RES_RE = re.compile(
    r"(?<![a-z0-9])(2160p|1080p|720p|480p|360p|4k|uhd|fhd|hd|sd)(?![a-z0-9])", re.I
)
_TAG_SPLIT = re.compile(r"[,，;/|\s]+")
_SAMPLE_RE = re.compile(r"(?:sample|サンプル|预告|預告|trailer)", re.I)
_UNRELATED_RE = re.compile(r"(?:合集|合集|総集編|总集篇|best\s+of|compilation)", re.I)


def limits() -> tuple[int, int, int]:
    return MIN_BYTES, MAX_BYTES, MAX_BYTES


def size_eligible(size: Any) -> bool:
    try:
        n = int(size or 0)
    except (TypeError, ValueError):
        return False
    return MIN_BYTES <= n < MAX_BYTES


def valid_hash(value: Any) -> bool:
    return bool(_HASH_RE.match(str(value or "").lower()))


def min_seeders() -> int:
    try:
        from . import settings_store

        value = int(settings_store.get("qbit.deferred_min_seeders", 2) or 2)
    except Exception:  # noqa: BLE001
        value = 2
    return max(1, value)


def source_eligible(row: dict[str, Any]) -> bool:
    """A candidate must belong to an ENABLED source relation and carry a matching code.

    When the row carries a selected source_id, relation is checked for that exact source;
    the global view accepts any enabled relation. A bare source_kind label is not proof.
    """
    infohash = str(row.get("infohash") or "").lower()
    if not valid_hash(infohash):
        return False
    if not (row.get("code_key") or row.get("code")):
        return False
    # Rows overlaid by repo.apply_source_evidence already carry the verified
    # source relation and the source's enabled flag for this exact source_id.
    if row.get("evidence_source") == "source" and row.get("source_id"):
        return bool(row.get("source_enabled"))
    try:
        with db.session() as conn:
            # Global rows may carry the original owner source_id; the global view
            # accepts ANY enabled relation, so never let a disabled owner hide a
            # live relation from another enabled source.
            hit = conn.execute(
                """SELECT 1 FROM source_items si JOIN sources s ON s.id=si.source_id
                   WHERE si.infohash=? AND s.enabled=1
                   UNION ALL
                   SELECT 1 FROM torrents t JOIN sources s ON s.id=t.source_id
                   WHERE t.infohash=? AND s.enabled=1 LIMIT 1""",
                (infohash, infohash),
            ).fetchone()
            return bool(hit)
    except Exception:  # noqa: BLE001
        return False


def candidate_rows(code_key: str, *, limit: int = MAX_PER_CODE) -> list[dict[str, Any]]:
    raw = (code_key or "").strip().upper()
    key = normalize_query(raw) or raw
    if not key:
        return []
    with db.session() as conn:
        rows = conn.execute(
            """SELECT t.*, (
                   SELECT s.kind FROM source_items si JOIN sources s ON s.id=si.source_id
                   WHERE si.infohash=t.infohash LIMIT 1
               ) AS source_kind,
               EXISTS(SELECT 1 FROM source_items sc WHERE sc.infohash=t.infohash
                         AND sc.size_conflict=1) AS size_conflict
               FROM torrents t
               WHERE (UPPER(t.code_key) = ? OR UPPER(t.code_key) = ?)
                 AND t.size_bytes >= ? AND t.size_bytes < ?
                 AND (
                   EXISTS (SELECT 1 FROM source_items si JOIN sources s ON s.id=si.source_id
                           WHERE si.infohash=t.infohash)
                   OR EXISTS (SELECT 1 FROM sources s WHERE s.id=t.source_id)
                 )
               ORDER BY COALESCE(t.seeders, 0) DESC, COALESCE(t.completed, 0) DESC,
                        t.size_bytes DESC, t.rowid DESC
               LIMIT ?""",
            (key, raw, MIN_BYTES, MAX_BYTES, max(1, min(limit, 100))),
        ).fetchall()
    return repo.apply_source_evidence([dict(row) for row in rows], None)


def version_rows(code_key: str, *, limit: int = 500, source_id: int | None = None,
                 alias_keys: list[str] | None = None,
                 alias_status: str | None = None,
                 exact_key: str | None = None) -> list[dict[str, Any]]:
    """Every stored version for a code, including out-of-range/unknown sizes.

    No size-desc LIMIT: a pile of oversized rows must never push a valid 8 GiB/1080p
    candidate out of the candidate set. Optional source_id restricts evidence to
    rows that this source actually observed.

    ``alias_keys`` is only passed by browse endpoints after the read-only
    identity resolver has verified the group.  ``exact_key`` is for send/deferred
    authorization: it matches only that stored key and never expands format aliases.
    """
    raw = (code_key or "").strip().upper()
    key = normalize_query(raw) or raw
    if not key:
        return []
    if source_id and exact_key is None and alias_status is None and normalize_query(raw):
        alias_status = identity.resolve_alias(raw)["status"]
    if exact_key is not None:
        query_keys = [str(exact_key).strip().upper()]
    elif alias_status == "ambiguous":
        query_keys = [raw]
    else:
        query_keys = [str(k).strip().upper() for k in dict.fromkeys(alias_keys or [key, raw]) if str(k).strip()]
    marks = ",".join("?" for _ in query_keys)
    if source_id:
        # Source-scoped version lookup must follow this source's own identity,
        # never the mutable global torrents.code_key.  exact_key keeps the
        # stored-key exactness used by send/deferred authorization.
        if exact_key is not None or alias_status == "ambiguous":
            where_sql = "UPPER(" + db.source_display_sql("si_rel", "t") + ") IN (" + marks + ")"
            where_args = list(query_keys)
        else:
            norm_keys = repo._normalize_code_key_list(query_keys)
            marks_norm = ",".join("?" for _ in norm_keys)
            where_sql = db.source_identity_sql("si_rel", "t") + " IN (" + marks_norm + ")"
            where_args = norm_keys
        sql = """SELECT t.*, (
                       SELECT s.kind FROM source_items si JOIN sources s ON s.id=si.source_id
                       WHERE si.infohash=t.infohash AND si.source_id=? LIMIT 1
                   ) AS source_kind,
                   EXISTS(SELECT 1 FROM source_items sc WHERE sc.infohash=t.infohash
                             AND sc.size_conflict=1) AS size_conflict
                   FROM torrents t
                   JOIN source_items si_rel ON si_rel.infohash=t.infohash
                        AND si_rel.source_id=?
                   WHERE """ + where_sql
        args: list[Any] = [int(source_id), int(source_id), *where_args]
    else:
        sql = """SELECT t.*, (
                       SELECT s.kind FROM source_items si JOIN sources s ON s.id=si.source_id
                       WHERE si.infohash=t.infohash LIMIT 1
                   ) AS source_kind,
                   EXISTS(SELECT 1 FROM source_items sc WHERE sc.infohash=t.infohash
                             AND sc.size_conflict=1) AS size_conflict
                   FROM torrents t
                   WHERE UPPER(t.code_key) IN (""" + marks + ")"
        args = list(query_keys)
    cap = max(1, min(limit, 1000))
    # Bounded pool, priority for in-range rows so oversized rows cannot crowd out
    # valid candidates; final ordering uses the selected source's own evidence.
    sql += """ ORDER BY CASE WHEN COALESCE(t.size_bytes,0) >= ? AND COALESCE(t.size_bytes,0) < ?
                              THEN 0 ELSE 1 END,
                        COALESCE(t.seeders, 0) DESC, COALESCE(t.size_bytes, 0) DESC,
                        t.infohash ASC LIMIT ?"""
    args.extend([MIN_BYTES, MAX_BYTES, min(max(cap * 4, 2000), 4000)])
    with db.session() as conn:
        rows = conn.execute(sql, tuple(args)).fetchall()
    items = repo.apply_source_evidence([dict(row) for row in rows], source_id)
    items.sort(key=lambda r: (
        0 if size_eligible(r.get("size_bytes")) else 1,
        -int(r.get("seeders") or 0),
        -int(r.get("size_bytes") or 0),
        str(r.get("infohash") or ""),
    ))
    return items[:cap]


async def live_stats(rows: Iterable[dict[str, Any]]) -> dict[str, dict[str, int]]:
    hashes = [str(r.get("infohash") or "") for r in rows if r.get("infohash")]
    if not hashes:
        return {}
    stats: dict[str, dict[str, int]] = {}
    for start in range(0, len(hashes), peers.BATCH):
        chunk = hashes[start : start + peers.BATCH]
        try:
            found = await peers.scrape(chunk)
        except Exception as exc:  # noqa: BLE001
            logger.warning("selector scrape failed: %s", exc)
            continue
        stats.update(found)
    if stats:
        repo.set_peers_many(
            (infohash, stat["seeders"], stat["leechers"], stat["completed"])
            for infohash, stat in stats.items()
        )
    return stats


def _own_tokens(row: dict[str, Any]) -> list[str]:
    title = str(row.get("title") or "")[:MAX_TITLE_LEN]
    tags = str(row.get("version_tags") or "")
    return [t for t in _TAG_SPLIT.split(title + " " + tags) if t]


def quality_of(row: dict[str, Any]) -> dict[str, Any]:
    """Resolution evidence ONLY from this version's own label/tags.

    New rows persist a structured quality_evidence JSON computed from
    version_title_raw + version_tags. Legacy rows without it are parsed from
    their own title only when the title is not the shared work title; a legacy
    row whose title equals/extends work_title is conservatively unknown because
    the old parser had merged the shared page title into it.
    """
    cached = row.get("_quality")
    if isinstance(cached, dict) and "tier" in cached:
        return cached
    cached = evidence.loads(row.get("quality_evidence"))
    if cached is not None:
        return cached
    tags = str(row.get("version_tags") or "")
    raw_title = row.get("version_title_raw")
    if raw_title is not None:
        return evidence.compute_quality(str(raw_title or ""), tags)
    title = str(row.get("title") or "")[:MAX_TITLE_LEN]
    work = str(row.get("work_title") or "")
    contaminated = bool(work) and (title == work or title.startswith(work))
    if contaminated:
        return evidence.compute_quality("", tags, legacy_title=title, legacy_contaminated=True)
    return evidence.compute_quality("", tags, legacy_title=title)

def _time_key(row: dict[str, Any]) -> int:
    """Trusted torrent publish time only. Work release date and first_seen proxy
    are not publish times and never participate in recommendation ordering."""
    for key in ("torrent_posted_at", "source_published_at"):
        try:
            value = int(row.get(key) or 0)
        except (TypeError, ValueError):
            value = 0
        if value > 0:
            return value
    # Legacy time_kind='source' without explicit evidence is historical and never
    # treated as a trusted torrent publish time.
    return 0


def evaluate(
    rows: Iterable[dict[str, Any]],
    stats: dict[str, dict[str, int]] | None = None,
    *,
    threshold: int | None = None,
    now: int | None = None,
) -> list[dict[str, Any]]:
    """Return every row annotated with structured eligibility / quality / availability.

    stats must be the freshly scraped result of THIS evaluation. Cached peer counts
    are never treated as freshly confirmed availability.
    """
    stats = stats or {}
    threshold = max(1, int(threshold if threshold is not None else min_seeders()))
    now = int(now if now is not None else time.time())
    out: list[dict[str, Any]] = []
    for row in rows:
        item = dict(row)
        infohash = str(item.get("infohash") or "").lower()
        item["infohash"] = infohash
        size = int(item.get("size_bytes") or 0)
        if not item.get("evidence_rev"):
            sid = item.get("source_id") if item.get("evidence_source") == "source" else None
            item["evidence_rev"] = repo.evidence_rev(item, sid)
        q = quality_of(item)
        if int(item.get("quality_conflict") or 0) and not q.get("conflict"):
            q = dict(q)
            q["conflict"] = True
            q["tier"] = 0
            q["confidence"] = "conflict"
            q["label"] = "清晰度证据冲突（同 hash 多条记录不一致）"
        item["quality_label"] = q["label"]
        item["quality_tier"] = q["tier"]
        item["quality_evidence"] = q["evidence"]
        item["quality_confidence"] = q["confidence"]
        reasons: list[str] = []
        hard_ok = True
        if not valid_hash(infohash):
            hard_ok = False
            reasons.append("invalid_hash")
        if item.get("evidence_source") == "missing":
            hard_ok = False
            reasons.append("evidence_missing")
        if int(item.get("size_conflict") or 0):
            hard_ok = False
            reasons.append("size_conflict")
        oversize = False
        if size <= 0:
            hard_ok = False
            reasons.append("size_unknown")
        elif size >= MAX_BYTES:
            # v2026-12-23r: >10 GiB is not silently rejected and not silently
            # sent either - it needs an explicit, token-bound second confirm.
            hard_ok = False
            oversize = True
            reasons.append("oversize_confirmation_required")
        elif not size_eligible(size):
            hard_ok = False
            reasons.append("size_out_of_range")
        if not source_eligible(item):
            hard_ok = False
            reasons.append("source_or_code_mismatch")
        title = str(item.get("title") or "")
        if _SAMPLE_RE.search(title):
            hard_ok = False
            reasons.append("sample_or_trailer")
        if _UNRELATED_RE.search(title):
            hard_ok = False
            reasons.append("unrelated_collection")
        # 清晰度/发布时间仅作展示与辅助信息，不参与发送资格、排序或漏斗。

        stat = stats.get(infohash)
        if stat is not None:
            seeders = int(stat.get("seeders") or 0)
            leechers = int(stat.get("leechers") or 0)
            completed = int(stat.get("completed") or 0)
            checked_at = int(stat.get("checked_at") or now)
            item["seeders"] = seeders
            item["leechers"] = leechers
            item["completed"] = completed
            item["checked_at"] = checked_at
            if checked_at <= 0 or now - checked_at > LIVE_FRESH_SEC:
                item["availability"] = "expired"
                reasons.append("probe_expired")
            else:
                item["availability"] = "available" if seeders >= threshold else "insufficient"
                if seeders < threshold:
                    reasons.append("seeders_below_threshold")
        else:
            seeders = 0
            checked_at = None
            peers_at = int(item.get("peers_at") or 0)
            if peers_at and now - peers_at > LIVE_FRESH_SEC:
                item["availability"] = "expired"
                reasons.append("probe_expired")
            else:
                item["availability"] = "unprobed"
                reasons.append("not_probed")
        item["checked_at"] = checked_at
        item["eligible"] = bool(hard_ok)
        # v2026-12-18b：清晰度（含冲突/未知）只作展示，不参与发送资格或排序。
        item["sendable"] = bool(
            hard_ok
            and item["availability"] == "available"
        )
        item["reasons"] = reasons
        # Confirmable oversize: the only blocking reason is the size itself
        # (availability still decides whether a confirmed send can proceed).
        _soft = {"oversize_confirmation_required", "not_probed", "probe_expired", "seeders_below_threshold"}
        item["oversize_confirmable"] = bool(oversize and not [r for r in reasons if r not in _soft])
        item["_quality"] = q
        out.append(item)
    return out


def sort_key(item: dict[str, Any]) -> tuple:
    """确定性排序：可发送优先，随后体积、实测做种、hash。清晰度/时间不参与。"""
    return (
        1 if item.get("sendable") else 0,
        int(item.get("size_bytes") or 0),
        int(item.get("seeders") or 0),
    )


def rank(rows: Iterable[dict[str, Any]], stats: dict[str, dict[str, int]]) -> list[dict[str, Any]]:
    """Backward-compatible: annotated available rows, best first."""
    evaluated = evaluate(rows, stats)
    sendable = [r for r in evaluated if r.get("sendable")]
    # Deterministic: primary key desc, then hash ascending as stable tie-break.
    sendable.sort(key=lambda r: r["infohash"])
    sendable.sort(key=sort_key, reverse=True)
    return sendable


def recommend(
    rows: Iterable[dict[str, Any]],
    stats: dict[str, dict[str, int]] | None = None,
    *,
    threshold: int | None = None,
    now: int | None = None,
) -> dict[str, Any]:
    """Full evaluation + recommendation. Pure metadata prescreen can be called with no stats."""
    evaluated = evaluate(rows, stats, threshold=threshold, now=now)
    available = [r for r in evaluated if r.get("sendable")]
    available.sort(key=lambda r: r["infohash"])
    available.sort(key=sort_key, reverse=True)
    recommended_hash = available[0]["infohash"] if available else None
    for r in evaluated:
        r["recommended"] = r["infohash"] == recommended_hash
        r["wait_candidate"] = False
        if r["recommended"]:
            r["reasons"] = ["recommended"] + [x for x in r["reasons"] if x != "not_probed"]
            r["reason_text"] = f"推荐：{r.get('size_bytes', 0) / GIB:.2f} GiB，当前有做种（清晰度不影响发送）"
        else:
            r["reason_text"] = _reason_text(r)
    # Remove internal helper object before returning to callers.
    for r in evaluated:
        r.pop("_quality", None)
    return {
        "items": evaluated,
        "recommended_hash": recommended_hash,
        "recommended": next((r for r in evaluated if r["recommended"]), None),
        "threshold": max(1, int(threshold if threshold is not None else min_seeders())),
    }


def static_best(rows: Iterable[dict[str, Any]]) -> dict[str, Any] | None:
    """Best eligible version from stored metadata only (no network probe).

    Used for the feed card summary: trusted quality + size, independent from
    which representative hash the SQL fold happened to pick.
    """
    evaluated = evaluate(rows, {})
    eligible = [r for r in evaluated if r.get("eligible")]
    if not eligible:
        return None
    eligible.sort(key=lambda r: r["infohash"])
    eligible.sort(
        key=lambda r: (
            int(r.get("size_bytes") or 0),
            int(r.get("seeders") or 0),
        ),
        reverse=True,
    )
    best = eligible[0]
    return {
        "infohash": best.get("infohash"),
        "size_bytes": int(best.get("size_bytes") or 0),
        "title": best.get("title") or "",
        "title_zh": best.get("title_zh"),
        "title_zh_status": best.get("title_zh_status") or "pending",
        "title_original": best.get("title_original") or best.get("title") or "",
        "translation_status": best.get("translation_status") or best.get("title_zh_status") or "pending",
        "translation_source_id": best.get("translation_source_id") or best.get("title_zh_source_id"),
        "translation_revision_valid": bool(best.get("translation_revision_valid")),
        "work_title": best.get("work_title") or "",
        "quality_label": best.get("quality_label"),
        "quality_tier": best.get("quality_tier"),
        "quality_confidence": best.get("quality_confidence"),
        "quality_evidence": best.get("quality_evidence") or [],
        "eligible": True,
        "seeders": int(best.get("seeders") or 0),
        "leechers": int(best.get("leechers") or 0),
        "seeders_known": bool(best.get("seeders_known", 1)),
        "peers_at": int(best.get("peers_at") or 0),
        "source_id": best.get("source_id"),
        "evidence_source": best.get("evidence_source"),
        "evidence_rev": best.get("evidence_rev"),
    }


def scope_versions(
    rows: Iterable[dict[str, Any]],
    *,
    preferred: str = "",
    min_size: int = 0,
    max_size: int = 0,
    min_seeders: int = 0,
    category: str = "",
    scope: str = "",
    tag: str = "",
    maker: str = "",
    query: str = "",
    filter_id: str = "",
    days: int = 0,
    lang: str = "",
    sort: str = "date",
    source_id: int | None = None,
    now: int | None = None,
    cover: str = "any",
    min_rating: float = 0,
    max_rating: float = 0,
    unrated: bool = False,
    hide_downloaded: bool = False,
    hide_exact_downloaded: bool = False,
    hide_code_history: bool = False,
    hide_viewed: bool = False,
    include_downloaded: bool = False,
    hide_before: int = 0,
    min_year: int = 0,
    code: str = "",
    code_keys: set[str] | None = None,
    window_anchor: int = 0,
    history: str = "",
    qb_hashes: list[str] | None = None,
    discover: str = "",
    watch_keys: set[str] | None = None,
) -> list[dict[str, Any]]:
    """Return the versions that belong to the CURRENT feed filter scope.

    This mirrors repo_list.list_torrents for every row-level filter that affects
    a version (preferred static eligibility, size, seeders, category, scope, tag,
    maker, trusted/remake, text query, language, days, rating/unrated, cover,
    viewed/downloaded visibility, min_year and exact code). The card
    recommendation must never come from a version the user's filters exclude.
    """
    evaluated = evaluate(rows, {}, now=now)
    q = (query or "").strip()
    needle = q.lower()
    norm = (normalize_query(q) or "").lower() if q else ""
    discover = discovery.normalize_discover(discover)
    anchor = int(window_anchor or 0) or int(now if now is not None else time.time())
    cutoff = anchor - max(0, int(days or 0)) * 86400
    d_days, d_anchor, d_start = discovery.window(days or 7, anchor)
    hide_before_eff = int(hide_before or 0) or 2**31 - 1
    source_is_javdb = bool(source_id and str(evaluated[0].get("source_kind") or "") == "javdb") if evaluated else False
    norm_code_keys = (
        set(repo._normalize_code_key_list(code_keys))
        if source_id and code_keys is not None else None
    )

    def _row_source_key(r: dict[str, Any]) -> str:
        if source_id:
            ident = str(r.get("_source_identity") or "")
            if ident:
                return ident
            for field in ("version_title_raw", "title"):
                parsed = parse_code(str(r.get(field) or ""))
                if parsed:
                    return parsed[1]
            state = str(r.get("source_code_state") or "").strip()
            display = str(r.get("code_key") or "").strip()
            if display and (not state or state in ("own", "source")):
                return normalize_query(display) or display.upper()
            return ""
        raw = str(r.get("source_code_key") or "").strip()
        if raw:
            return normalize_query(raw) or raw.upper()
        for field in ("version_title_raw", "title"):
            parsed = parse_code(str(r.get(field) or ""))
            if parsed:
                return parsed[1]
        return ""

    def _preferred_ok(r: dict[str, Any]) -> bool:
        infohash = str(r.get("infohash") or "").lower()
        code_key = str(r.get("code_key") or "")
        if not valid_hash(infohash) or not code_key or code_key.startswith("h:"):
            return False
        if int(r.get("size_conflict") or 0):
            return False
        size = int(r.get("size_bytes") or 0)
        if not (MIN_BYTES <= size < MAX_BYTES):
            return False
        if source_id:
            rel_ok = bool(r.get("source_enabled")) if "source_enabled" in r else bool(source_eligible(r))
        else:
            rel_ok = bool(r.get("_rel_enabled")) if "_rel_enabled" in r else bool(source_eligible(r))
        return rel_ok

    out: list[dict[str, Any]] = []
    for r in evaluated:
        code_key = str(r.get("code_key") or "")
        preferred_ok = _preferred_ok(r)
        if preferred == "preferred" and not preferred_ok:
            continue
        if preferred == "excluded" and preferred_ok:
            continue
        size = int(r.get("size_bytes") or 0)
        if min_size > 0 and (size <= 0 or size < int(min_size)):
            continue
        # Explicit upper bound excludes unknown size (NULL/0), matching SQL.
        if max_size > 0 and (size <= 0 or size > int(max_size)):
            continue
        if min_seeders > 0 and int(r.get("seeders") or 0) < int(min_seeders):
            continue
        if category:
            if source_is_javdb:
                cat = str(r.get("site_category_id") or r.get("category_id") or "")
            else:
                cat = str(r.get("category_id") or "")
            if category.endswith("_0"):
                if not cat.startswith(category.split("_")[0] + "_"):
                    continue
            elif cat != category:
                continue
        if scope and str(r.get("source_scope") or "") != scope:
            continue
        if tag:
            tags = r.get("tags")
            if isinstance(tags, (list, tuple, set)):
                if tag not in tags:
                    continue
            elif f"|{tag}|" not in str(tags or ""):
                continue
        if maker and str(r.get("maker") or "") != maker:
            continue
        if filter_id == "2" and not int(bool(r.get("trusted"))):
            continue
        if filter_id == "1" and int(bool(r.get("remake"))):
            continue
        if watch_keys is not None and code_key not in watch_keys:
            continue
        if lang == "zh" and not str(r.get("title_zh") or "").strip():
            continue
        if min_rating > 0:
            rating = r.get("rating")
            if rating is None or float(rating) < float(min_rating):
                continue
        if max_rating > 0:
            rating = r.get("rating")
            if rating is None or float(rating) > float(max_rating):
                continue
        if unrated and r.get("rating") is not None:
            continue
        if cover == "yes" and str(r.get("cover_status") or "") != "ok":
            continue
        if cover == "no" and (r.get("cover_status") is None or str(r.get("cover_status") or "") == "ok"):
            continue
        if hide_viewed and r.get("viewed_at") is not None:
            continue
        if not include_downloaded:
            if code_key:
                blocked_last = r.get("_dc_blocked_last_at")
                if blocked_last is not None and int(blocked_last) < hide_before_eff:
                    continue
            elif bool(r.get("_dl_done")):
                continue
        elif hide_downloaded and bool(r.get("_dl_done")):
            continue
        if hide_exact_downloaded and history_facts.current_confirmed(r):
            continue
        if hide_code_history and history_facts.has_history(r):
            continue
        if history == "no_history":
            if history_facts.has_history(r):
                continue
        elif history in ("same_code_new", "other"):
            if not history_facts.has_history(r) or history_facts.current_seen(r):
                continue
        elif history == "current":
            if not history_facts.current_seen(r):
                continue
        elif history == "unknown":
            if not history_facts.is_unknown(r):
                continue
        elif history == "not_current":
            if history_facts.current_confirmed(r):
                continue
        elif history == "in_qb":
            qb_set = {str(h).lower() for h in (qb_hashes or [])}
            if str(r.get("infohash") or "").lower() not in qb_set:
                continue
        if min_year:
            release_at = int(r.get("work_release_at") or 0)
            if release_at < time_evidence.year_start_ts(int(min_year)):
                continue
        if code_keys is not None:
            if source_id:
                candidate = _row_source_key(r)
                if not candidate or candidate not in (norm_code_keys or set()):
                    continue
            elif code_key not in code_keys:
                continue
        elif code:
            if source_id:
                candidate = _row_source_key(r)
                wanted = db.source_lookup_key(code) or str(code).strip().upper()
                if not candidate or candidate != wanted:
                    continue
            elif code_key != code:
                continue
        if q:
            if len(q) >= 3 and db.FTS_ENABLED:
                title = r.get("title")
                title_zh = r.get("title_zh")
                matched = needle in str(title or "").lower() or needle in str(title_zh or "").lower()
                if not matched and re.fullmatch(r"[0-9a-fA-F]{40}", q):
                    matched = str(r.get("infohash") or "").lower() == needle
                if not matched and norm and _code_matches_query(code_key, norm, needle):
                    matched = True
            else:
                title = r.get("title")
                title_zh = r.get("title_zh")
                matched = (needle in str(title or "").lower()
                           or needle in str(title_zh or "").lower()
                           or needle in str(r.get("infohash") or "").lower()
                           or (bool(norm) and _code_matches_query(code_key, norm, needle)))
            if not matched:
                continue
        if discover and not discovery.membership(
            r, discover, d_start, d_anchor, source_view=bool(source_id),
            source_enabled=bool(r.get("source_enabled")) if source_id else None,
        ):
            continue
        if days > 0:
            if source_id:
                first = int(r.get("source_first_seen") or 0) if "source_first_seen" in r else int(r.get("first_seen") or 0)
            else:
                first = int(r.get("first_seen") or 0)
            # Trusted publish time only: conflict/unknown never enter a published
            # window; missing values stay unknown instead of borrowing first_seen.
            if (
                int(r.get("time_conflict") or 0) == 0
                and str(r.get("time_kind") or "") == "source_published"
            ):
                pub = int(r.get("torrent_posted_at") or r.get("source_published_at") or 0)
            else:
                pub = 0
            if sort == "first_seen":
                stamp = first
            elif sort == "published":
                stamp = pub
            elif sort == "discovered":
                stamp = discovery.event_at(
                    r, discover or "all", d_start, d_anchor, source_view=bool(source_id)
                )
            elif sort == "added":
                # Mixed/non-JavDB added windows follow first collection; single
                # JavDB explicit added keeps its legacy mixed window expression.
                stamp = (pub or first) if (source_id and source_is_javdb) else first
            else:
                # Same mixed default semantics as repo_list: COALESCE(pub, first).
                stamp = pub or first
            if stamp < cutoff or stamp > anchor:
                continue
        out.append(r)
    return out

def source_relations(infohash: str) -> list[dict[str, Any]]:
    """Enabled sources that actually observed this hash (relation evidence)."""
    with db.session() as conn:
        rows = conn.execute(
            """SELECT s.id AS source_id, s.enabled AS enabled, s.kind AS kind, 'relation' AS via
                 FROM source_items si JOIN sources s ON s.id=si.source_id
                WHERE si.infohash=? AND s.enabled=1
                UNION ALL
               SELECT s.id AS source_id, s.enabled AS enabled, s.kind AS kind, 'owner' AS via
                 FROM torrents t JOIN sources s ON s.id=t.source_id
                WHERE t.infohash=? AND s.enabled=1
                  AND NOT EXISTS (SELECT 1 FROM source_items sx WHERE sx.infohash=t.infohash
                                    AND sx.source_id=s.id)""",
            (infohash, infohash),
        ).fetchall()
    out: dict[int, dict[str, Any]] = {}
    for row in rows:
        sid = int(row["source_id"])
        out.setdefault(sid, {"source_id": sid, "enabled": int(row["enabled"] or 0),
                             "kind": row["kind"] or "", "via": row["via"]})
    return list(out.values())


def _source_time_fields(row: dict[str, Any], *, has_relation: bool) -> dict[str, Any]:
    """Complete per-source time DTO; missing source evidence stays unknown/null."""
    if not has_relation:
        return {
            "torrent_posted_at": None,
            "source_published_at": None,
            "time_kind": "unknown",
            "time_precision": "unknown",
            "time_source": "unknown",
            "time_conflict": False,
            "time_date": None,
            "time_tz": None,
            "time_raw": "",
            "time_is_proxy": True,
        }

    def positive(value: Any) -> int | None:
        try:
            number = int(value or 0)
        except (TypeError, ValueError):
            return None
        return number if number > 0 else None

    t_posted = positive(row.get("torrent_posted_at"))
    s_published = positive(row.get("source_published_at"))
    time_kind = str(row.get("time_kind") or "unknown")
    time_precision = str(row.get("time_precision") or "unknown")
    time_source = str(row.get("time_source") or "unknown")
    try:
        conflict = bool(int(row.get("time_conflict") or 0))
    except (TypeError, ValueError):
        conflict = bool(row.get("time_conflict"))
    # Mirror the Torrent DTO: conflict/non-source_published never exposes a
    # trusted publish timestamp; raw evidence and conflict stay inspectable.
    if conflict or time_kind != "source_published":
        t_posted = None
        s_published = None
        if conflict:
            time_kind = "unknown"
            time_precision = "unknown"
    effective = t_posted or s_published
    time_is_proxy = conflict or time_kind in ("first_seen", "unknown") or not effective
    time_date = time_tz = None
    if not time_is_proxy and time_precision == "day":
        time_date = time_evidence.calendar_date(effective, time_source)
        time_tz = time_evidence.source_timezone_name(time_source)
    return {
        "torrent_posted_at": t_posted,
        "source_published_at": s_published,
        "time_kind": time_kind,
        "time_precision": time_precision,
        "time_source": time_source,
        "time_conflict": conflict,
        "time_date": time_date,
        "time_tz": time_tz,
        "time_raw": str(row.get("time_raw") or ""),
        "time_is_proxy": time_is_proxy,
    }


def _source_release_evidence(
    source_id: int, hashes: list[str],
) -> dict[str, dict[str, Any]]:
    """Batch source-scoped release/work evidence for SourceOption (no N+1)."""
    missing = {"site_release_at": None, "release_date": None, "work": None}
    out = {h: dict(missing) for h in hashes}
    clean = [str(h or "").lower() for h in dict.fromkeys(hashes) if h]
    if not clean:
        return out
    try:
        with db.session() as conn:
            for start in range(0, len(clean), 400):
                chunk = clean[start:start + 400]
                marks = ",".join("?" for _ in chunk)
                item_identity = db.source_identity_sql("si", "t")
                for row in conn.execute(
                    f"""SELECT si.infohash AS infohash, MAX(sc.release_at) AS release_at
                          FROM source_items si
                          LEFT JOIN torrents t ON t.infohash = si.infohash
                          LEFT JOIN site_codes sc
                            ON sc.source_id = si.source_id
                           AND suk_code_key(sc.code_key) = {item_identity}
                         WHERE si.source_id=? AND si.infohash IN ({marks})
                         GROUP BY si.infohash""",
                    (int(source_id), *chunk),
                ).fetchall():
                    h = str(row["infohash"] or "").lower()
                    try:
                        rel = int(row["release_at"] or 0)
                    except (TypeError, ValueError):
                        rel = 0
                    if h in out and rel > 0:
                        out[h]["site_release_at"] = rel
                item_identity = db.source_identity_sql("si", "t")
                for row in conn.execute(
                    f"""SELECT swv.infohash AS infohash, sw.work_key AS work_key,
                               sw.release_date AS release_date,
                               sw.release_precision AS release_precision,
                               sw.release_at AS release_at,
                               {item_identity} AS item_identity,
                               suk_code_key(sw.work_key) AS work_identity
                          FROM source_work_versions swv
                          JOIN source_works sw
                            ON sw.source_id = swv.source_id
                           AND sw.work_key = swv.work_key
                          JOIN source_items si
                            ON si.source_id = swv.source_id
                           AND si.infohash = swv.infohash
                          LEFT JOIN torrents t ON t.infohash = si.infohash
                         WHERE swv.source_id=? AND swv.infohash IN ({marks})
                         ORDER BY swv.infohash ASC, sw.work_key ASC""",
                    (int(source_id), *chunk),
                ).fetchall():
                    h = str(row["infohash"] or "").lower()
                    if h not in out:
                        continue
                    ident = str(row["item_identity"] or "")
                    work_ident = str(row["work_identity"] or "")
                    if not ident or not work_ident or ident != work_ident:
                        continue
                    if out[h]["work"] is None:
                        out[h]["work"] = {
                            "release_date": str(row["release_date"]) if row["release_date"] else None,
                            "release_precision": (str(row["release_precision"])
                                                  if row["release_precision"] else None),
                        }
                    try:
                        work_rel = int(row["release_at"] or 0)
                    except (TypeError, ValueError):
                        work_rel = 0
                    if out[h]["release_date"] is None and work_rel > 0:
                        out[h]["release_date"] = work_rel
    except Exception:  # noqa: BLE001 - old/minimal DBs keep true missing values
        return out
    for value in out.values():
        if value["release_date"] is None and value["site_release_at"] is not None:
            value["release_date"] = value["site_release_at"]
    return out


def source_options(
    rows: list[dict[str, Any]],
    stats: dict[str, dict[str, int]] | None = None,
    *,
    now: int | None = None,
) -> dict[str, list[dict[str, Any]]]:
    """Bounded per-hash source relation options for explicit user selection.

    Each option carries the exact evidence revision the backend compares at
    send/wait time, plus its own source-scoped size/time metadata. Names are
    sanitized because legacy sources may store a full URL as their label.
    """
    hashes = [
        str(r.get("infohash") or "").lower()
        for r in rows
        if valid_hash(str(r.get("infohash") or "").lower())
    ]
    hashes = list(dict.fromkeys(hashes))
    if not hashes:
        return {}
    base_rows: dict[str, dict[str, Any]] = {}
    with db.session() as conn:
        for start in range(0, len(hashes), 400):
            chunk = hashes[start:start + 400]
            marks = ",".join("?" for _ in chunk)
            for row in conn.execute(
                f"SELECT * FROM torrents WHERE infohash IN ({marks})", tuple(chunk)
            ).fetchall():
                base_rows[str(row["infohash"]).lower()] = dict(row)
    relations: dict[str, list[dict[str, Any]]] = {}
    with db.session() as conn:
        for start in range(0, len(hashes), 400):
            chunk = hashes[start:start + 400]
            marks = ",".join("?" for _ in chunk)
            params = tuple(chunk) + tuple(chunk)
            for row in conn.execute(
                f"""SELECT si.infohash AS infohash, s.id AS source_id, s.name AS name,
                           s.kind AS kind, s.enabled AS enabled, 'relation' AS via
                      FROM source_items si JOIN sources s ON s.id=si.source_id
                     WHERE si.infohash IN ({marks})
                    UNION ALL
                    SELECT t.infohash, s.id, s.name, s.kind, s.enabled, 'owner'
                      FROM torrents t JOIN sources s ON s.id=t.source_id
                     WHERE t.infohash IN ({marks})
                       AND NOT EXISTS (SELECT 1 FROM source_items sx
                                        WHERE sx.infohash=t.infohash AND sx.source_id=s.id)""",
                params,
            ).fetchall():
                h = str(row["infohash"]).lower()
                relations.setdefault(h, []).append(dict(row))
    grouped: dict[str, list[dict[str, Any]]] = {}
    # Batch source evidence per source: one DB session per source, not per relation.
    pending: dict[int, list[tuple[str, dict[str, Any], dict[str, Any]]]] = {}
    for h, rels in relations.items():
        base = base_rows.get(h)
        if not base:
            continue
        for rel in sorted(rels, key=lambda item: int(item.get("source_id") or 0)):
            sid = int(rel["source_id"])
            row = dict(base)
            if rel.get("via") == "relation":
                pending.setdefault(sid, []).append((h, rel, row))
            else:
                row["source_id"] = sid
                row["source_kind"] = rel.get("kind") or base.get("source_kind")
                row["evidence_source"] = "global"
                row["evidence_rev"] = repo.evidence_rev(row, None)
                pending.setdefault(sid, []).append((h, rel, row))
    for sid, entries in pending.items():
        relation_entries = [row for _, rel, row in entries if rel.get("via") == "relation"]
        relation_hashes = [
            h for h, rel, row in entries
            if rel.get("via") == "relation" and row.get("evidence_source") != "missing"
        ]
        if relation_entries:
            repo.apply_source_evidence(relation_entries, sid)
        release_map = _source_release_evidence(sid, relation_hashes) if relation_hashes else {}
        for h, rel, row in entries:
            if rel.get("via") == "relation" and row.get("evidence_source") == "missing":
                continue
            has_relation = rel.get("via") == "relation"
            time_fields = _source_time_fields(row, has_relation=has_relation)
            if has_relation:
                release = release_map.get(h) or {
                    "site_release_at": None, "release_date": None, "work": None,
                }
                raw_first = row.get("source_first_seen")
                try:
                    first_at = int(raw_first) if raw_first and int(raw_first) > 0 else None
                except (TypeError, ValueError):
                    first_at = None
            else:
                # Owner-only legacy row without source_items relation: do not
                # borrow global/other-source time, release, or first_at.
                release = {"site_release_at": None, "release_date": None, "work": None}
                first_at = None
            evaluated = evaluate([row], stats or {}, now=now)[0]
            items = grouped.setdefault(h, [])
            items.append({
                "source_id": sid,
                "name": redact.sanitize_error(rel.get("name") or f"来源 #{sid}", limit=80),
                "kind": rel.get("kind") or row.get("source_kind") or "",
                "enabled": bool(int(rel.get("enabled") or 0)),
                "via": rel.get("via") or "",
                "evidence_source": row.get("evidence_source") or "global",
                "evidence_rev": row.get("evidence_rev") or "",
                "title": row.get("title") or "",
                "work_title": row.get("work_title") or "",
                "version_tags": row.get("version_tags") or "",
                "size_bytes": int(row.get("size_bytes") or 0),
                "size_conflict": int(row.get("size_conflict") or 0),
                "first_at": first_at,
                "first_seen": first_at,
                **time_fields,
                "site_release_at": release.get("site_release_at"),
                "release_date": release.get("release_date"),
                "work": release.get("work"),
                "quality_label": evaluated.get("quality_label"),
                "quality_tier": evaluated.get("quality_tier"),
                "quality_evidence": evaluated.get("quality_evidence"),
                "quality_confidence": evaluated.get("quality_confidence"),
                "eligible": bool(evaluated.get("eligible")),
                "sendable": bool(evaluated.get("sendable")),
                "availability": evaluated.get("availability"),
                "checked_at": evaluated.get("checked_at"),
                "reasons": evaluated.get("reasons") or [],
                "reason_text": evaluated.get("reason_text") or _reason_text(evaluated),
            })
    return {h: items for h, items in grouped.items() if items}


def resolve_candidate(
    infohash: str,
    source_id: int | None = None,
    evidence_rev: str | None = None,
    stats: dict[str, dict[str, int]] | None = None,
    *,
    threshold: int | None = None,
    now: int | None = None,
) -> dict[str, Any]:
    """Single candidate decision used by feed, version modal, immediate send and wait.

    Verifies the exact source relation, the evidence revision the user saw, and the
    hard policy. A missing source is only accepted when exactly one enabled relation
    is unambiguous (legacy callers); callers must not guess among several sources.
    """
    infohash = str(infohash or "").lower()
    if not valid_hash(infohash):
        return {"ok": False, "http": 400, "error_code": "invalid_hash",
                "error": "infohash 格式不正确"}
    base = repo.get(infohash)
    if not base:
        return {"ok": False, "http": 404, "error_code": "not_found",
                "error": "未找到该种子"}
    relations = source_relations(infohash)
    if source_id is None:
        if len(relations) != 1:
            return {"ok": False, "http": 409, "error_code": "source_required",
                    "error": "请明确选择来源版本后再操作" if relations else "没有启用中的来源关联此种子",
                    "relations": relations}
        sid = int(relations[0]["source_id"])
    else:
        try:
            sid = int(source_id)
        except (TypeError, ValueError):
            return {"ok": False, "http": 400, "error_code": "invalid_source",
                    "error": "source_id 必须是来源编号"}
        if sid not in {int(r["source_id"]) for r in relations}:
            return {"ok": False, "http": 409, "error_code": "source_mismatch",
                    "error": "所选来源已禁用或没有这条种子的证据"}
    src_row = repo.apply_source_evidence([dict(base)], sid)[0]
    if src_row.get("evidence_source") == "source":
        # Use the selected source's own exact display key, never the mutable
        # global torrents.code_key (same hash may carry different codes per source).
        code_key = str(src_row.get("code_key") or "")
        if not code_key:
            return {"ok": False, "http": 409, "error_code": "source_mismatch",
                    "error": "所选来源没有可验证的本源番号证据"}
        versions = version_rows(code_key, limit=1000, source_id=sid, exact_key=code_key)
        row = next((r for r in versions if str(r.get("infohash") or "").lower() == infohash), None)
        if row is None:
            return {"ok": False, "http": 409, "error_code": "source_mismatch",
                    "error": "所选来源没有这条种子的证据"}
    else:
        # Owner-only legacy row without a source_items relation.
        rel = next((r for r in relations if int(r["source_id"]) == sid), None)
        if rel and rel.get("via") == "owner":
            code_key = str(base.get("code_key") or "")
            if not code_key:
                return {"ok": False, "http": 409, "error_code": "source_mismatch",
                        "error": "该种子没有可用番号/来源归属，不能发送"}
            row = dict(base)
            row["source_id"] = sid
            row["source_kind"] = rel.get("kind") or base.get("source_kind")
            row["evidence_source"] = "global"
            row["evidence_rev"] = repo.evidence_rev(row, None)
        else:
            return {"ok": False, "http": 409, "error_code": "source_mismatch",
                    "error": "所选来源没有这条种子的证据"}
    current_rev = str(row.get("evidence_rev") or "")
    if evidence_rev and str(evidence_rev) != current_rev:
        return {"ok": False, "http": 409, "error_code": "evidence_changed",
                "error": "该版本的来源证据已更新，请刷新版本列表后重试",
                "evidence_rev": current_rev}
    evaluated = evaluate([row], stats or {}, threshold=threshold, now=now)[0]
    return {
        "ok": True,
        "http": 200,
        "source_id": sid,
        "source_kind": row.get("source_kind") or "",
        "evidence_rev": current_rev,
        "code_key": code_key,
        "row": row,
        "evaluated": evaluated,
    }


def reason_text(item: dict[str, Any]) -> str:
    return _reason_text(item)


def _reason_text(item: dict[str, Any]) -> str:
    reasons = item.get("reasons") or []
    if "evidence_missing" in reasons:
        return "所选来源没有这条种子的证据，不参与推荐或发送"
    if "size_conflict" in reasons:
        return "同一来源多次上报的大小冲突，未解决前不参与发送"
    if "size_unknown" in reasons:
        return "大小未知，不参与自动推荐或发送"
    if "oversize_confirmation_required" in reasons:
        return "超过默认 10 GiB；明确选择并二次确认后可发送"
    if "size_out_of_range" in reasons:
        return "大小不在 1 GiB ≤ 大小 < 10 GiB 范围"
    if "invalid_hash" in reasons:
        return "infohash 无效"
    if "source_or_code_mismatch" in reasons:
        return "来源或番号不匹配"
    if "sample_or_trailer" in reasons:
        return "样本或预告，不参与推荐"
    if "unrelated_collection" in reasons:
        return "合集或无关内容，不参与推荐"
    if "quality_conflict" in reasons:
        return "清晰度信息冲突（不影响发送）"
    if "time_conflict" in reasons:
        return "发布时间信息冲突（不影响发送）"
    if "seeders_below_threshold" in reasons:
        return "当前做种低于阈值"
    if "not_probed" in reasons or "probe_expired" in reasons:
        return "尚未实测做种（不视为死种）"
    if "quality_unknown" in reasons:
        return "清晰度未知（不影响发送）"
    return "未入选"
