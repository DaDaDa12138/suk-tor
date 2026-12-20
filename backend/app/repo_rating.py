"""JavDB ratings: last valid score/votes/at kept separate from latest attempt.

* status/score/votes/at describe the last VALID observation (ok) or the absence of one.
* attempt_status/attempted_at/error/consecutive_failures/retry_after describe the
  latest fetch attempt. A failed refresh never erases an existing valid score.
"""
from __future__ import annotations

import math
import time
from typing import Any

from . import db

MAX_ATTEMPTS = 3
MAX_SCORE = 5.0


def _valid_score(score: float | None) -> float | None:
    try:
        value = float(score) if score is not None else None
    except (TypeError, ValueError):
        return None
    if value is None or not math.isfinite(value) or value <= 0 or value > MAX_SCORE:
        return None
    return round(value, 2)


def set_rating(code_key: str, score: float | None, votes: int | None = 0, *,
               url: str | None = None, status: str = "ok",
               error: str | None = None, retry_after: int | None = None,
               detail_id: str | None = None) -> None:
    if not code_key:
        return
    if status == "ok":
        if score is None:
            status = "missing"
        else:
            valid = _valid_score(score)
            if valid is None:
                status, score = "error", None
                error = error or "评分超出 0–5 范围或无效"
            else:
                score = valid
    # Unknown vote counts are stored as -1 (never coerced to a fabricated 0).
    votes = -1 if votes is None else max(0, int(votes))
    if status not in ("ok", "missing", "error", "login"):
        status = "error"
    now = int(time.time())
    with db.session() as conn:
        conn.execute(
            """INSERT INTO code_ratings(
                    code_key, score, votes, status, url, at, attempts, error,
                    attempt_status, attempted_at, consecutive_failures, retry_after,
                    verified_detail_id, attempt_url, attempt_detail_id)
               VALUES(?,?,?,?,?,?,1,?,?,?,?,?,?,?,?)
               ON CONFLICT(code_key) DO UPDATE SET
                    score = CASE WHEN excluded.attempt_status = 'ok'
                                 THEN excluded.score ELSE code_ratings.score END,
                    votes = CASE WHEN excluded.attempt_status = 'ok'
                                 THEN excluded.votes ELSE code_ratings.votes END,
                    at = CASE WHEN excluded.attempt_status = 'ok'
                              THEN excluded.at ELSE code_ratings.at END,
                    status = CASE WHEN excluded.attempt_status = 'ok' THEN 'ok'
                                  WHEN code_ratings.status = 'ok' AND code_ratings.at IS NOT NULL
                                  THEN 'ok' ELSE excluded.status END,
                    -- url / verified_detail_id describe the last VALID rating evidence only.
                    url = CASE WHEN excluded.attempt_status = 'ok'
                               THEN COALESCE(excluded.url, code_ratings.url) ELSE code_ratings.url END,
                    verified_detail_id = CASE WHEN excluded.attempt_status = 'ok'
                               THEN COALESCE(excluded.verified_detail_id, code_ratings.verified_detail_id)
                               ELSE code_ratings.verified_detail_id END,
                    attempts = code_ratings.attempts + 1,
                    error = excluded.error,
                    attempt_status = excluded.attempt_status,
                    attempted_at = excluded.attempted_at,
                    attempt_url = excluded.attempt_url,
                    attempt_detail_id = excluded.attempt_detail_id,
                    consecutive_failures = CASE WHEN excluded.attempt_status = 'ok' THEN 0
                        ELSE COALESCE(code_ratings.consecutive_failures,0) + 1 END,
                    retry_after = excluded.retry_after""",
            (code_key, score if status == "ok" else None, votes, status, url,
             now if status == "ok" else None, (error or "")[:200] or None,
             status, now, 0 if status == "ok" else 1, retry_after, detail_id,
             url, detail_id),
        )


def rating_of(code_key: str) -> dict[str, Any] | None:
    if not code_key:
        return None
    with db.session() as conn:
        row = conn.execute(
            "SELECT code_key, score, votes, status, url, at, attempts, error, "
            "attempt_status, attempted_at, consecutive_failures, retry_after, verified_detail_id, "
            "attempt_url, attempt_detail_id "
            "FROM code_ratings WHERE code_key = ?",
            (code_key,),
        ).fetchone()
    if not row:
        return None
    item = dict(row)
    if item.get("votes") is not None and int(item["votes"]) < 0:
        item["votes"] = None
    return item


def forget_rating(code_key: str) -> bool:
    with db.session() as conn:
        cur = conn.execute("DELETE FROM code_ratings WHERE code_key = ?", (code_key,))
    return cur.rowcount > 0


def ratings_for(code_keys: list[str]) -> dict[str, dict[str, Any]]:
    keys = [k for k in dict.fromkeys(code_keys) if k]
    if not keys:
        return {}
    marks = ",".join("?" * len(keys))
    with db.session() as conn:
        rows = conn.execute(
            f"SELECT code_key, score, votes, status, url, at, attempt_status, attempted_at, error "
            f"FROM code_ratings WHERE code_key IN ({marks})",
            keys,
        ).fetchall()
    return {r["code_key"]: dict(r) for r in rows}


def _needs_sql(now: int, ttl_days: int, error_ttl_days: int = 30) -> tuple[str, list[Any]]:
    stale = now - int(ttl_days or 0) * 86400 if ttl_days else 0
    retry_old = now - int(error_ttl_days or 0) * 86400 if error_ttl_days else 0
    clause = """
        LEFT JOIN code_ratings cr ON cr.code_key = t.code_key
         WHERE t.code_key IS NOT NULL
           AND (cr.code_key IS NULL
                OR (COALESCE(cr.attempt_status, cr.status) = 'error' AND (
                        (COALESCE(cr.retry_after, 0) > 0 AND cr.retry_after <= ?)
                        OR (COALESCE(cr.retry_after, 0) = 0
                            AND (COALESCE(cr.consecutive_failures, 0) < ? OR cr.attempts < ?))
                        OR (COALESCE(cr.retry_after, 0) = 0 AND ? > 0
                            AND COALESCE(cr.attempted_at, cr.at, 0) < ?)))
                OR (cr.attempt_status = 'ok' AND ? > 0 AND COALESCE(cr.at, 0) < ?))
    """
    return clause, [now, MAX_ATTEMPTS, MAX_ATTEMPTS, error_ttl_days, retry_old,
                    ttl_days, stale]


def codes_needing_rating(limit: int = 15, *, ttl_days: int = 30,
                         error_ttl_days: int = 30,
                         only_known_url: bool = False) -> list[dict[str, Any]]:
    now = int(time.time())
    needs, params = _needs_sql(now, ttl_days, error_ttl_days)
    url_expr = ("MAX(COALESCE(cr.url,"
                " CASE WHEN t.view_url LIKE '%javdb.com/v/%' THEN t.view_url END))")
    where_url = ("HAVING MAX(CASE WHEN t.view_url LIKE '%javdb.com/v/%' THEN 1 ELSE 0 END) = 1"
                 if only_known_url else "")
    with db.session() as conn:
        rows = conn.execute(
            f"""SELECT t.code_key,
                       MAX(t.code) AS code,
                       MAX(t.published_at) AS published_at,
                       {url_expr} AS url
                  FROM torrents t
                  {needs}
                 GROUP BY t.code_key
                 {where_url}
                 ORDER BY (url IS NULL), MAX(t.published_at) DESC
                 LIMIT ?""",
            [*params, max(1, int(limit))],
        ).fetchall()
    return [dict(r) for r in rows]


def rating_stats() -> dict[str, Any]:
    now = int(time.time())
    with db.session() as conn:
        codes = conn.execute(
            "SELECT COUNT(DISTINCT code_key) AS c FROM torrents WHERE code_key IS NOT NULL"
        ).fetchone()["c"]
        rows = conn.execute(
            "SELECT status, COUNT(*) AS c FROM code_ratings GROUP BY status"
        ).fetchall()
        attempts = conn.execute(
            "SELECT attempt_status, COUNT(*) AS c FROM code_ratings GROUP BY attempt_status"
        ).fetchall()
        agg = conn.execute(
            "SELECT AVG(score) AS avg_score, MAX(at) AS last_at FROM code_ratings WHERE status = 'ok' AND score > 0"
        ).fetchone()
        needs, needs_params = _needs_sql(now, 30)
        backlog = conn.execute(
            f"""SELECT COUNT(*) AS c FROM (
                    SELECT t.code_key FROM torrents t{needs} GROUP BY t.code_key)""",
            needs_params,
        ).fetchone()["c"]
    by_status = {r["status"]: r["c"] for r in rows}
    by_attempt = {r["attempt_status"]: r["c"] for r in attempts}
    return {
        "codes": codes,
        "rated": by_status.get("ok", 0),
        "missing": by_status.get("missing", 0),
        "error": by_status.get("error", 0),
        "login": by_status.get("login", 0),
        "attempt_ok": by_attempt.get("ok", 0),
        "attempt_error": by_attempt.get("error", 0),
        "attempt_missing": by_attempt.get("missing", 0),
        "attempt_login": by_attempt.get("login", 0),
        "pending": max(0, int(backlog or 0)),
        "avg_score": round(float(agg["avg_score"] or 0), 2),
        "last_at": agg["last_at"] or 0,
    }


def top_rated(limit: int = 10) -> list[dict[str, Any]]:
    with db.session() as conn:
        rows = conn.execute(
            "SELECT code_key, score, votes, at FROM code_ratings "
            "WHERE status = 'ok' AND score > 0 ORDER BY score DESC, votes DESC LIMIT ?",
            (max(1, int(limit)),),
        ).fetchall()
    return [dict(r) for r in rows]
