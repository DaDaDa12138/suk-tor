"""番号 / 同一份文件的查询：重复番号面板、版本弹窗、封面与译文复用都从这里取。

同一份文件按固定 64 MiB 粗桶找候选，再与锚行做**直接两两体积比较**
（容差 max(64 MiB, 较小体积的 1%)）；未知体积不匹配，也绝不通过链式传递合并
（A≈B、B≈C 不代表 A≈C）。
"""

from __future__ import annotations

from typing import Any

from . import db
from .numbering import payload_same_size


def _anchor_size(conn, infohash: str) -> tuple[str | None, int] | None:
    row = conn.execute(
        "SELECT code_key, size_bytes FROM torrents WHERE infohash = ?", (infohash,)
    ).fetchone()
    if row is None:
        return None
    return row["code_key"], int(row["size_bytes"] or 0)


def _group_rows(code_key: str, rows: list[dict[str, Any]]) -> list[list[dict[str, Any]]]:
    """Greedy star groups anchored on the first row; a later row joins only when
    directly within tolerance of that group's anchor. No transitive membership."""
    groups: list[list[dict[str, Any]]] = []
    for row in rows:
        size = int(row.get("size_bytes") or 0)
        if size <= 0:
            groups.append([row])
            continue
        placed = False
        for group in groups:
            anchor_size = int(group[0].get("size_bytes") or 0)
            if anchor_size > 0 and payload_same_size(size, anchor_size):
                group.append(row)
                placed = True
                break
        if not placed:
            groups.append([row])
    return groups


def duplicate_codes(limit: int = 50, query: str = "") -> list[dict[str, Any]]:
    sql = """SELECT infohash, code_key, code, size_bytes, seeders, seeders_known, published_at
             FROM torrents WHERE code_key IS NOT NULL AND COALESCE(size_bytes,0) > 0"""
    params: list[Any] = []
    if query:
        sql += " AND (code_key LIKE ? OR COALESCE(code,'') LIKE ?)"
        like = f"%{query.strip().upper()}%"
        params += [like, like]
    with db.session() as conn:
        rows = [dict(r) for r in conn.execute(sql, params).fetchall()]
    by_code: dict[str, list[dict[str, Any]]] = {}
    for row in rows:
        by_code.setdefault(row["code_key"], []).append(row)
    out: list[dict[str, Any]] = []
    for code_key, group_rows in by_code.items():
        if len(group_rows) < 2:
            continue
        groups = _group_rows(code_key, group_rows)
        out.append({
            "code_key": code_key,
            "code": max((r.get("code") or "") for r in group_rows),
            "rows": len(group_rows),
            "payloads": len(groups),
            "bytes": sum(int(r.get("size_bytes") or 0) for r in group_rows),
            "seeders": max((int(r.get("seeders") or 0) for r in group_rows
                            if int(r.get("seeders_known", 1) or 0) == 1), default=0),
            "seeders_known": any(int(r.get("seeders_known", 1) or 0) == 1 for r in group_rows),
            "last_at": max((r.get("published_at") or 0) for r in group_rows),
        })
    out.sort(key=lambda x: (x["rows"], x["bytes"]), reverse=True)
    return out[:max(1, min(500, int(limit)))]


def duplicate_summary() -> dict[str, int]:
    with db.session() as conn:
        rows = [dict(r) for r in conn.execute(
            """SELECT code_key, size_bytes FROM torrents
               WHERE code_key IS NOT NULL AND COALESCE(size_bytes,0) > 0"""
        ).fetchall()]
    by_code: dict[str, list[int]] = {}
    for row in rows:
        by_code.setdefault(row["code_key"], []).append(int(row["size_bytes"] or 0))
    codes = total_rows = total_payloads = 0
    for sizes in by_code.values():
        if len(sizes) < 2:
            continue
        codes += 1
        total_rows += len(sizes)
        groups: list[int] = []
        for size in sizes:
            if not any(payload_same_size(size, anchor) for anchor in groups):
                groups.append(size)
        total_payloads += len(groups)
    return {
        "codes": codes,
        "rows": total_rows,
        "payloads": total_payloads,
        "same_file_rows": total_rows - total_payloads,
    }


def payload_key_of(infohash: str) -> str | None:
    with db.session() as conn:
        row = conn.execute(
            "SELECT payload_key FROM torrents WHERE infohash = ?", (infohash,)
        ).fetchone()
    return (row["payload_key"] if row else None) or None


def _sibling_rows(infohash: str, columns: str) -> tuple[dict[str, Any] | None, list[dict[str, Any]]]:
    with db.session() as conn:
        anchor = _anchor_size(conn, infohash)
        if anchor is None:
            return None, []
        code_key, size = anchor
        if not code_key or size <= 0:
            return None, []
        tol = max(64 * 1024 * 1024, int(size * 0.01))
        rows = [dict(r) for r in conn.execute(
            f"SELECT infohash, code_key, size_bytes, {columns} FROM torrents "
            "WHERE code_key = ? AND infohash != ? AND COALESCE(size_bytes,0) > 0 "
            "AND size_bytes BETWEEN ? AND ?",
            (code_key, infohash, size - tol, size + tol),
        ).fetchall()]
    direct = [r for r in rows if payload_same_size(r.get("size_bytes"), size)]
    return anchor, direct


def payload_sibling_cover(payload_key: str | None, infohash: str) -> dict[str, Any] | None:
    _anchor, rows = _sibling_rows(
        infohash, "cover_path, cover_url, cover_w, cover_h, cover_hash, cover_status, seeders, seeders_known"
    )
    good = [r for r in rows if r.get("cover_status") == "ok" and r.get("cover_path")]
    if not good:
        return None
    best = max(good, key=lambda r: (int(r.get("seeders_known", 1) or 0),
                                     int(r.get("seeders") or 0),
                                     int(r.get("size_bytes") or 0)))
    return {k: best.get(k) for k in ("infohash", "cover_path", "cover_url", "cover_w", "cover_h", "cover_hash")}


def payload_sibling_translation(
    payload_key: str | None, infohash: str, src_hash: str
) -> str | None:
    if not src_hash:
        return None
    _anchor, rows = _sibling_rows(
        infohash, "title_zh, title_src_hash, title_zh_status"
    )
    for row in rows:
        if row.get("title_src_hash") == src_hash and row.get("title_zh_status") == "ok" and row.get("title_zh"):
            return row["title_zh"]
    return None


def payload_siblings(payload_key: str | None, infohash: str) -> list[dict[str, Any]]:
    _anchor, rows = _sibling_rows(infohash, "code, title, seeders, seeders_known")
    rows.sort(key=lambda r: (int(r.get("seeders_known", 1) or 0),
                             int(r.get("seeders") or 0)), reverse=True)
    return [{"infohash": r["infohash"], "code": r.get("code"), "title": r.get("title")} for r in rows]
