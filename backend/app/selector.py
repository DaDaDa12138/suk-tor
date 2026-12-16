"""自动下载的候选选择。

JavDB 只给裸磁力：没有 tracker、没有做种数，入库时 `seeders=0`。如果直接
把它交给 qBittorrent，能不能下完完全取决于 DHT；等发现是死种时，任务已经
躺在下载列表里了。

这里的策略是「先选、再问、最后才发」：

1. 同一个番号的所有版本里，只保留 1–20 GiB 的候选（15 GiB 以下优先）；
2. 对候选做一次实时 scrape，拿到当前做种/完成数；
3. 只把「当前至少有一个做种」的候选交给 qBittorrent，并按做种数、完成数
   排序，取最成熟的那条；
4. 发送时补上公共 tracker，避免只靠 DHT。

20 GiB 是硬上限，超过的连入库都不做（见 feed.refresh_source）。
"""

from __future__ import annotations

import logging
from typing import Any, Iterable

from . import db, peers, repo
from .numbering import normalize_query

logger = logging.getLogger(__name__)

GIB = 1024**3
MIN_BYTES = 1 * GIB
PREFERRED_MAX_BYTES = 15 * GIB
HARD_MAX_BYTES = 20 * GIB
MIN_LIVE_SEEDERS = 1
MAX_PER_CODE = 24


def limits() -> tuple[int, int, int]:
    """返回 (最小体积, 优先上限, 硬上限)，单位字节。"""
    return MIN_BYTES, PREFERRED_MAX_BYTES, HARD_MAX_BYTES


def candidate_rows(code_key: str, *, limit: int = MAX_PER_CODE) -> list[dict[str, Any]]:
    """同番号、体积在硬范围内的候选，按库里的做种数先粗排。"""
    raw = (code_key or "").strip().upper()
    key = normalize_query(raw) or raw
    if not key:
        return []
    lo, _preferred, hi = limits()
    with db.session() as conn:
        rows = conn.execute(
            """SELECT t.*, s.kind AS source_kind
               FROM torrents t
               JOIN sources s ON s.id = t.source_id
               WHERE t.code_key = ? AND s.kind = 'javdb'
                 AND t.size_bytes >= ? AND t.size_bytes <= ?
               ORDER BY COALESCE(t.seeders, 0) DESC,
                        COALESCE(t.completed, 0) DESC,
                        t.size_bytes DESC, t.rowid DESC
               LIMIT ?""",
            (key, lo, hi, max(1, min(limit, 100))),
        ).fetchall()
    return [dict(row) for row in rows]


async def live_stats(rows: Iterable[dict[str, Any]]) -> dict[str, dict[str, int]]:
    """对候选做实时 scrape，并把结果回写库；返回 hash -> stat。"""
    hashes = [str(r.get("infohash") or "") for r in rows if r.get("infohash")]
    if not hashes:
        return {}
    stats: dict[str, dict[str, int]] = {}
    for start in range(0, len(hashes), peers.BATCH):
        chunk = hashes[start : start + peers.BATCH]
        try:
            found = await peers.scrape(chunk)
        except Exception as exc:  # noqa: BLE001 - tracker 抽风不能把规则打断
            logger.warning("selector scrape failed: %s", exc)
            continue
        stats.update(found)
    if stats:
        repo.set_peers_many(
            (infohash, stat["seeders"], stat["leechers"], stat["completed"])
            for infohash, stat in stats.items()
        )
    return stats


def _size_tier(size: int) -> int:
    """0 = 优先区间（1–15 GiB），1 = 可接受（15–20 GiB）。"""
    return 0 if size <= PREFERRED_MAX_BYTES else 1


def rank(rows: Iterable[dict[str, Any]], stats: dict[str, dict[str, int]]) -> list[dict[str, Any]]:
    """按实时做种数、完成数、体积区间、体积排序；只保留有做种的候选。"""
    scored: list[tuple[tuple[int, int, int, int, int], dict[str, Any]]] = []
    for row in rows:
        size = int(row.get("size_bytes") or 0)
        if size < MIN_BYTES or size > HARD_MAX_BYTES:
            continue
        infohash = str(row.get("infohash") or "")
        stat = stats.get(infohash)
        # 只认这一轮 scrape 到的结果：库里的 seeders 可能是几小时前的，
        # 拿它兜底等于把「上次还活着、现在已经死」的种子重新发出去。
        if stat is None:
            continue
        seeders = int(stat.get("seeders") or 0)
        if seeders < MIN_LIVE_SEEDERS:
            continue
        completed = int(stat.get("completed") or 0)
        score = (
            seeders,
            completed,
            -_size_tier(size),
            size,
            int(row.get("published_at") or 0),
        )
        scored.append((score, row))
    scored.sort(key=lambda pair: pair[0], reverse=True)
    return [row for _score, row in scored]
