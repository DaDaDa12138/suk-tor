"""番号 / 同一份文件的查询：重复番号面板、版本弹窗、封面与译文复用都从这里取。

从 `repo.py` 里拆出来的原因：这几条查询围绕 `payload_key` 这一个概念，
与写种子、抓封面是两件事；放在一起时 `repo.py` 已经 1300 多行，
改一条 SQL 要在一屏里上下翻。
"""

from __future__ import annotations

from typing import Any

from . import db

def duplicate_codes(limit: int = 50, query: str = "") -> list[dict[str, Any]]:
    """有多个版本的番号：`payloads` 是「真不同」的份数，`rows` 是种子行数。

    rows > payloads 说明同一个文件被两个站各发了一遍（已被 payload_key 认出来）。
    """
    sql = """
        SELECT code_key,
               MAX(code) AS code,
               COUNT(*) AS rows,
               COUNT(DISTINCT payload_key) AS payloads,
               SUM(size_bytes) AS bytes,
               MAX(seeders) AS seeders,
               MAX(published_at) AS last_at
        FROM torrents
        WHERE code_key IS NOT NULL AND payload_key IS NOT NULL
    """
    params: list[Any] = []
    if query:
        sql += " AND (code_key LIKE ? OR COALESCE(code,'') LIKE ?)"
        like = f"%{query.strip().upper()}%"
        params += [like, like]
    sql += " GROUP BY code_key HAVING COUNT(*) > 1 ORDER BY rows DESC, bytes DESC LIMIT ?"
    params.append(max(1, min(500, int(limit))))
    with db.session() as conn:
        return [dict(row) for row in conn.execute(sql, params).fetchall()]


def duplicate_summary() -> dict[str, int]:
    """重复情况总览：多少个番号有多个版本、其中有多少行其实是同一份文件。"""
    with db.session() as conn:
        row = conn.execute(
            """
            SELECT COUNT(*) AS codes,
                   COALESCE(SUM(rows), 0) AS rows,
                   COALESCE(SUM(payloads), 0) AS payloads
            FROM (
                SELECT code_key, COUNT(*) AS rows, COUNT(DISTINCT payload_key) AS payloads
                FROM torrents
                WHERE code_key IS NOT NULL AND payload_key IS NOT NULL
                GROUP BY code_key
                HAVING COUNT(*) > 1
            )
            """
        ).fetchone()
    codes = int(row["codes"] or 0)
    rows = int(row["rows"] or 0)
    payloads = int(row["payloads"] or 0)
    return {
        "codes": codes,
        "rows": rows,
        "payloads": payloads,
        # 同一份文件被发了多遍的那部分行：这些封面/译文理想上只需要一份
        "same_file_rows": rows - payloads,
    }


def payload_key_of(infohash: str) -> str | None:
    """轻量查一行的 payload_key（翻译/封面判断用，不拉整行）。"""
    with db.session() as conn:
        row = conn.execute(
            "SELECT payload_key FROM torrents WHERE infohash = ?", (infohash,)
        ).fetchone()
    return (row["payload_key"] if row else None) or None


def payload_sibling_cover(payload_key: str | None, infohash: str) -> dict[str, Any] | None:
    """同一份文件（同 payload_key）里已经抓好封面的那一行。

    同一份片被两个站各发一遍时，封面图其实一模一样；直接复制本地文件，
    比再走一次「番号→DMM / 描述页取图」省一次请求，也少一张重复图。
    """
    if not payload_key:
        return None
    with db.session() as conn:
        row = conn.execute(
            """SELECT infohash, cover_path, cover_url, cover_w, cover_h, cover_hash FROM torrents
                WHERE payload_key = ? AND infohash != ? AND cover_status = 'ok'
                  AND cover_path IS NOT NULL AND cover_path != ''
                ORDER BY seeders DESC, size_bytes DESC LIMIT 1""",
            (payload_key, infohash),
        ).fetchone()
    return dict(row) if row else None


def payload_sibling_translation(
    payload_key: str | None, infohash: str, src_hash: str
) -> str | None:
    """同标题（同一个 title_src_hash）的译文。

    注意：只有标题字面完全相同时才能复用——标题变了译文就未必对应，
    宁可自己翻一次，也不要把别的版本的描述安到这一条上。
    """
    if not payload_key or not src_hash:
        return None
    with db.session() as conn:
        row = conn.execute(
            """SELECT title_zh FROM torrents
                WHERE payload_key = ? AND infohash != ? AND title_src_hash = ?
                  AND title_zh_status = 'ok' AND COALESCE(title_zh, '') != ''
                LIMIT 1""",
            (payload_key, infohash, src_hash),
        ).fetchone()
    return (row["title_zh"] if row else None) or None


def payload_siblings(payload_key: str | None, infohash: str) -> list[dict[str, Any]]:
    """同一份文件（同 payload_key）的其它行：发送前判重用。"""
    if not payload_key:
        return []
    with db.session() as conn:
        rows = conn.execute(
            "SELECT infohash, code, title FROM torrents "
            "WHERE payload_key = ? AND infohash != ? ORDER BY seeders DESC",
            (payload_key, infohash),
        ).fetchall()
    return [dict(row) for row in rows]
