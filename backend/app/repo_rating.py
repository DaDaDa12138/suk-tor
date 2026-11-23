"""JavDB 观众评分（`code_ratings` 表）的读写。

评分是「番号」的属性：同一部片常有 4K / 中字 / 720p 好几行种子，评分只该抓一次、
存一份，`list_torrents` 再按 `code_key` LEFT JOIN 出去给每一行共享。

状态机只有三种：

* ``ok``      —— 抓到了分数（``score > 0``）
* ``missing`` —— 站点没有这条 / 没有评分（无码、FC2、刚上架 0 人评价），不再重试
* ``error``   —— 网络错误、403、解析失败；同一条最多重试 :data:`MAX_ATTEMPTS` 次，
                 超过就转成 ``missing``，免得一批坏链接永远占着队头
* ``login``   —— 详情页被 302 到 /login（无码、FC2 这类条目匿名看不到），
                 不再排队重试；配好 JavDB 账号后删掉记录即可重新抓

这个模块只 import ``db``，与 ``repo_payload.py`` 一样的定位：被 ``repo.py`` 再导出。
"""

from __future__ import annotations

import time
from typing import Any

from . import db

#: 同一条番号连续失败这么多次就不再排队（403 有单独的全局退避，不靠这个）
MAX_ATTEMPTS = 3


def set_rating(code_key: str, score: float | None, votes: int = 0, *,
               url: str | None = None, status: str = "ok",
               error: str | None = None) -> None:
    """写入/更新一条评分。

    ``status="ok"`` 时 ``score`` 必须 > 0 —— 站点上「0 分, 由0人評價」等于没有评分，
    写成 0.0 会让「按评分排序」把烂片顶到最前面。
    """
    if not code_key:
        return
    if status == "ok" and (score is None or score <= 0):
        status, score = "missing", None
    now = int(time.time())
    with db.session() as conn:
        conn.execute(
            """INSERT INTO code_ratings(code_key, score, votes, status, url, at, attempts, error)
                    VALUES(?,?,?,?,?,?,1,?)
               ON CONFLICT(code_key) DO UPDATE SET
                    score    = excluded.score,
                    votes    = excluded.votes,
                    status   = excluded.status,
                    url      = COALESCE(excluded.url, code_ratings.url),
                    at       = excluded.at,
                    attempts = code_ratings.attempts + 1,
                    error    = excluded.error""",
            (code_key, score, max(0, int(votes or 0)), status, url, now,
             (error or "")[:200] or None),
        )


def rating_of(code_key: str) -> dict[str, Any] | None:
    if not code_key:
        return None
    with db.session() as conn:
        row = conn.execute(
            "SELECT code_key, score, votes, status, url, at, attempts, error "
            "FROM code_ratings WHERE code_key = ?",
            (code_key,),
        ).fetchone()
    return dict(row) if row else None


def forget_rating(code_key: str) -> bool:
    """删掉一条记录，下次允许重新抓（设置页「重新抓」用）。"""
    with db.session() as conn:
        cur = conn.execute("DELETE FROM code_ratings WHERE code_key = ?", (code_key,))
    return cur.rowcount > 0


def ratings_for(code_keys: list[str]) -> dict[str, dict[str, Any]]:
    """批量取：`versions()` / 详情页一次要拿一个番号的评分时用。"""
    keys = [k for k in dict.fromkeys(code_keys) if k]
    if not keys:
        return {}
    marks = ",".join("?" * len(keys))
    with db.session() as conn:
        rows = conn.execute(
            f"SELECT code_key, score, votes, status, url, at "
            f"FROM code_ratings WHERE code_key IN ({marks})",
            keys,
        ).fetchall()
    return {r["code_key"]: dict(r) for r in rows}


def _needs_sql(now: int, ttl_days: int, error_ttl_days: int = 30) -> tuple[str, list[Any]]:
    """「需要抓」的判定：从未抓过 / 失败还可重试 / ok 但超过 TTL。

    ``error`` 有两条复活路径：``attempts`` 还没用完，或者失败已经是 ``error_ttl_days``
    天前的事。只有前者的话，标题本身写错的番号（`STD-02EXSP` 的页面是 `STD-026`）
    会永远停在 error —— 数据源的笔误不该让一条记录永久死亡。

    返回的片段自带 JOIN 与 WHERE，调用方直接接在 ``FROM torrents t`` 后面。
    """
    stale = now - int(ttl_days or 0) * 86400 if ttl_days else 0
    retry = now - int(error_ttl_days or 0) * 86400 if error_ttl_days else 0
    clause = """
        LEFT JOIN code_ratings cr ON cr.code_key = t.code_key
         WHERE t.code_key IS NOT NULL
           AND (cr.code_key IS NULL
                OR (cr.status = 'error'
                    AND (cr.attempts < ? OR (? > 0 AND COALESCE(cr.at, 0) < ?)))
                OR (? > 0 AND cr.status = 'ok' AND COALESCE(cr.at, 0) < ?))
    """
    return clause, [MAX_ATTEMPTS, error_ttl_days, retry, ttl_days, stale]


def codes_needing_rating(limit: int = 15, *, ttl_days: int = 30,
                         error_ttl_days: int = 30,
                         only_known_url: bool = False) -> list[dict[str, Any]]:
    """按「最新入库」排序返回待抓番号，顺带带上已知的 JavDB 链接。

    排序用 ``MAX(published_at) DESC``：首页最新那几页先拿到分，用户立刻能看到效果；
    老番号慢慢补。已知链接的番号优先——抓一个番号只需 1 次请求，搜索要 2 次。
    """
    now = int(time.time())
    needs, params = _needs_sql(now, ttl_days, error_ttl_days)
    # 已知链接优先取评分表里记下的那条（上次成功抓过的详情页），否则用种子行上的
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
    """设置面板用：覆盖度 + 今天用了多少请求 + 退避到什么时候。"""
    now = int(time.time())
    with db.session() as conn:
        codes = conn.execute(
            "SELECT COUNT(DISTINCT code_key) AS c FROM torrents WHERE code_key IS NOT NULL"
        ).fetchone()["c"]
        rows = conn.execute(
            "SELECT status, COUNT(*) AS c FROM code_ratings GROUP BY status"
        ).fetchall()
        agg = conn.execute(
            "SELECT AVG(score) AS avg_score, MAX(at) AS last_at FROM code_ratings WHERE status = 'ok'"
        ).fetchone()
        needs, needs_params = _needs_sql(now, 30)
        backlog = conn.execute(
            f"""SELECT COUNT(*) AS c FROM (
                    SELECT t.code_key FROM torrents t{needs} GROUP BY t.code_key)""",
            needs_params,
        ).fetchone()["c"]
    by_status = {r["status"]: r["c"] for r in rows}
    rated = by_status.get("ok", 0)
    return {
        "codes": codes,
        "rated": rated,
        "missing": by_status.get("missing", 0),
        "error": by_status.get("error", 0),
        # 「匿名看不到」的条目（无码 / FC2 需要登录），重试也没用，单独计数
        "login": by_status.get("login", 0),
        "pending": max(0, int(backlog or 0)),
        "avg_score": round(float(agg["avg_score"] or 0), 2),
        "last_at": agg["last_at"] or 0,
    }


def top_rated(limit: int = 10) -> list[dict[str, Any]]:
    with db.session() as conn:
        rows = conn.execute(
            "SELECT code_key, score, votes, at FROM code_ratings "
            "WHERE status = 'ok' ORDER BY score DESC, votes DESC LIMIT ?",
            (max(1, int(limit)),),
        ).fetchall()
    return [dict(r) for r in rows]
