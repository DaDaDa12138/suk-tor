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

from . import db, peers, repo
from .numbering import normalize_query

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
    """A candidate must belong to a configured source relation and carry a matching code.
    The rule is source-kind agnostic: JavDB, RSS, HTML listings and APIs use the same policy."""
    infohash = str(row.get("infohash") or "").lower()
    if not valid_hash(infohash):
        return False
    if not (row.get("code_key") or row.get("code")):
        return False
    kind = str(row.get("source_kind") or "")
    if kind:
        return True
    try:
        with db.session() as conn:
            source_id = row.get("source_id")
            if source_id:
                hit = conn.execute(
                    "SELECT 1 FROM sources WHERE id=?", (source_id,)
                ).fetchone()
                if hit:
                    return True
            hit = conn.execute(
                """SELECT 1 FROM source_items si JOIN sources s ON s.id=si.source_id
                   WHERE si.infohash=? LIMIT 1""",
                (infohash,),
            ).fetchone()
            if hit:
                return True
            hit = conn.execute(
                """SELECT 1 FROM torrents t JOIN sources s ON s.id=t.source_id
                   WHERE t.infohash=? LIMIT 1""",
                (infohash,),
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
               ) AS source_kind
               FROM torrents t
               WHERE t.code_key = ?
                 AND t.size_bytes >= ? AND t.size_bytes < ?
                 AND (
                   EXISTS (SELECT 1 FROM source_items si JOIN sources s ON s.id=si.source_id
                           WHERE si.infohash=t.infohash)
                   OR EXISTS (SELECT 1 FROM sources s WHERE s.id=t.source_id)
                 )
               ORDER BY COALESCE(t.seeders, 0) DESC, COALESCE(t.completed, 0) DESC,
                        t.size_bytes DESC, t.rowid DESC
               LIMIT ?""",
            (key, MIN_BYTES, MAX_BYTES, max(1, min(limit, 100))),
        ).fetchall()
    return [dict(row) for row in rows]


def version_rows(code_key: str, *, limit: int = 500, source_id: int | None = None) -> list[dict[str, Any]]:
    """Every stored version for a code, including out-of-range/unknown sizes.

    No size-desc LIMIT: a pile of oversized rows must never push a valid 8 GiB/1080p
    candidate out of the candidate set. Optional source_id restricts evidence to
    rows that this source actually observed.
    """
    raw = (code_key or "").strip().upper()
    key = normalize_query(raw) or raw
    if not key:
        return []
    sql = """SELECT t.*, (
                   SELECT s.kind FROM source_items si JOIN sources s ON s.id=si.source_id
                   WHERE si.infohash=t.infohash"""
    args: list[Any] = []
    if source_id:
        sql += " AND si.source_id=?"
        args.append(int(source_id))
    sql += """ LIMIT 1
               ) AS source_kind
               FROM torrents t
               WHERE t.code_key = ?"""
    args.append(key)
    if source_id:
        sql += " AND EXISTS (SELECT 1 FROM source_items sx WHERE sx.source_id=? AND sx.infohash=t.infohash)"
        args.append(int(source_id))
    sql += " ORDER BY COALESCE(t.size_bytes, 0) DESC, COALESCE(t.seeders, 0) DESC, t.infohash ASC LIMIT ?"
    args.append(max(1, min(limit, 1000)))
    with db.session() as conn:
        rows = conn.execute(sql, tuple(args)).fetchall()
    return repo.apply_source_evidence([dict(row) for row in rows], source_id)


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
    """Resolution evidence ONLY from this torrent's own version title/tags.

    Generic "HD" is not a resolution. It is recorded as a label but never promoted
    to 720p, never conflicts with an explicit 720p/1080p/4K token, and never earns a
    quality tier on its own.
    """
    title = str(row.get("title") or "")[:MAX_TITLE_LEN]
    tags = str(row.get("version_tags") or "")
    text = title + " " + tags
    found: list[tuple[str, int, str, str]] = []
    generic_hd = False
    for m in _RES_RE.finditer(text):
        tok = m.group(1).lower()
        if tok in ("2160p", "4k"):
            found.append((tok, 4, "4K", "high"))
        elif tok == "uhd":
            found.append((tok, 4, "4K", "medium"))
        elif tok == "1080p":
            found.append((tok, 3, "1080p", "high"))
        elif tok == "fhd":
            found.append((tok, 3, "1080p", "medium"))
        elif tok == "720p":
            found.append((tok, 2, "720p", "high"))
        elif tok == "hd":
            generic_hd = True
        elif tok in ("480p", "360p", "sd"):
            found.append((tok, 1, tok.upper(), "high"))
    tiers = sorted({t for _tok, t, _label, _conf in found}, reverse=True)
    secondary = 0
    for pat, pts in (
        (r"(?<![a-z])(?:hdr10\+|hdr10|hdr|dolby\s*vision|dv)(?![a-z])", 3),
        (r"(?<![a-z])(?:hevc|h\.?265|x265|av1)(?![a-z0-9])", 2),
        (r"(?<![a-z])(?:x264|h\.?264|avc)(?![a-z0-9])", 1),
        (r"(?:中字|字幕|subtitle|sub)(?![a-z])", 1),
    ):
        if re.search(pat, text, re.I):
            secondary += pts
    if not tiers:
        return {
            "tier": 0,
            "label": "高清标签（具体分辨率未知）" if generic_hd else "清晰度未知",
            "confidence": "low" if generic_hd else "unknown",
            "evidence": ["hd"] if generic_hd else [],
            "secondary": secondary,
            "conflict": False,
        }
    if len(tiers) > 1:
        labels = sorted({label for _tok, _tier, label, _c in found})
        return {
            "tier": 0,
            "label": "清晰度冲突（" + " / ".join(labels) + "）",
            "confidence": "conflict",
            "evidence": sorted({tok for tok, *_ in found} | ({"hd"} if generic_hd else set())),
            "secondary": secondary,
            "conflict": True,
        }
    tier = tiers[0]
    labels = sorted({label for _tok, t, label, _c in found if t == tier})
    conf_rank = {"high": 3, "medium": 2, "low": 1}
    conf = max((c for _tok, t, _l, c in found if t == tier), key=lambda c: conf_rank.get(c, 0))
    return {
        "tier": tier,
        "label": labels[0],
        "confidence": conf,
        "evidence": sorted({tok for tok, *_ in found} | ({"hd"} if generic_hd else set())),
        "secondary": secondary,
        "conflict": False,
    }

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
        q = quality_of(item)
        item["quality_label"] = q["label"]
        item["quality_tier"] = q["tier"]
        item["quality_evidence"] = q["evidence"]
        item["quality_confidence"] = q["confidence"]
        reasons: list[str] = []
        hard_ok = True
        if not valid_hash(infohash):
            hard_ok = False
            reasons.append("invalid_hash")
        if size <= 0:
            hard_ok = False
            reasons.append("size_unknown")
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
        if q["conflict"]:
            reasons.append("quality_conflict")
        elif q["tier"] == 0:
            reasons.append("quality_unknown")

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
        item["sendable"] = bool(hard_ok and item["availability"] == "available")
        item["reasons"] = reasons
        item["_quality"] = q
        out.append(item)
    return out


def sort_key(item: dict[str, Any]) -> tuple:
    """Deterministic: hard-eligible+available, quality tier (known over unknown),
    confidence, secondary evidence, health, completed, reasonable size, trusted time, hash."""
    q = item.get("_quality") or {}
    conf_rank = {"high": 3, "medium": 2, "low": 1}.get(str(item.get("quality_confidence") or ""), 0)
    seeders = int(item.get("seeders") or 0)
    completed = int(item.get("completed") or 0)
    size = int(item.get("size_bytes") or 0)
    return (
        1 if item.get("sendable") else 0,
        int(item.get("quality_tier") or 0),
        conf_rank,
        int(q.get("secondary") or 0),
        seeders,
        completed,
        -abs(size - 4 * GIB),
        _time_key(item),
        # ascending hash as final stable tie-breaker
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
    best_available_tier = available[0]["quality_tier"] if available else -1
    for r in evaluated:
        r["recommended"] = r["infohash"] == recommended_hash
        r["wait_candidate"] = bool(
            r.get("eligible")
            and not r.get("sendable")
            and r["quality_tier"] > best_available_tier
            and r["quality_tier"] > 0
        )
        if r["recommended"]:
            r["reasons"] = ["recommended"] + [x for x in r["reasons"] if x != "not_probed"]
            r["reason_text"] = f"推荐：{r['quality_label']}，当前有做种"
        elif r["wait_candidate"]:
            r["reasons"] = ["higher_quality_unavailable"] + r["reasons"]
            r["reason_text"] = (
                f"{r['quality_label']} 更高清晰度，但当前未确认足够做种；可明确选择等待此种"
            )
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
    conf_rank = {"high": 3, "medium": 2, "low": 1}
    eligible.sort(key=lambda r: r["infohash"])
    eligible.sort(
        key=lambda r: (
            int(r.get("quality_tier") or 0),
            conf_rank.get(str(r.get("quality_confidence") or ""), 0),
            int((r.get("_quality") or {}).get("secondary") or 0),
            int(r.get("seeders") or 0),
            int(r.get("completed") or 0),
            -abs(int(r.get("size_bytes") or 0) - 4 * GIB),
            _time_key(r),
        ),
        reverse=True,
    )
    best = eligible[0]
    return {
        "infohash": best.get("infohash"),
        "size_bytes": int(best.get("size_bytes") or 0),
        "quality_label": best.get("quality_label"),
        "quality_tier": best.get("quality_tier"),
        "quality_confidence": best.get("quality_confidence"),
        "quality_evidence": best.get("quality_evidence") or [],
        "eligible": True,
    }


def reason_text(item: dict[str, Any]) -> str:
    return _reason_text(item)


def _reason_text(item: dict[str, Any]) -> str:
    reasons = item.get("reasons") or []
    if "size_unknown" in reasons:
        return "大小未知，不参与自动推荐或发送"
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
    if "seeders_below_threshold" in reasons:
        return "当前做种低于阈值"
    if "not_probed" in reasons or "probe_expired" in reasons:
        return "尚未实测做种（不视为死种）"
    if "quality_conflict" in reasons:
        return "清晰度证据冲突，按未知处理"
    if "quality_unknown" in reasons:
        return "清晰度未知（仅按自身标题/版本标签判断）"
    return "未入选"
