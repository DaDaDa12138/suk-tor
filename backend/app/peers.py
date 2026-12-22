"""用公开 tracker 的 scrape 接口补齐「做种数 / 下载数」。

番号站（JavDB）只给磁力链接，不给种子和下载人数，所以入库时 `seeders` 是 0。
卡片上一直显示「▲0」会让人以为这些磁力是死链，实际上大多数是活的。

这里直接走 BitTorrent 的 scrape 协议：把 info_hash（20 字节原始值）按 `%XX`
编码塞进 `?info_hash=`，tracker 返回 bencode，里面每个文件有
`complete`（做种数）/ `incomplete`（下载中）/ `downloaded`（完成次数）。

只对「seeders 还是 0 且来源不是 sukebei」的条目做，一次 50 个 hash，
多个 tracker 取最大值；失败就跳过，不阻塞主流程。
"""

from __future__ import annotations

import asyncio
import binascii
import logging
import time
from urllib.parse import quote

from . import db, net, repo, rust_scrape

logger = logging.getLogger(__name__)

#: 只保留实测可用的 HTTP scrape 端点（UDP tracker 走不了 HTTP，先不接）
TRACKERS = (
    "http://tracker.opentrackr.org:1337/scrape",
    "http://tracker.qu.ax:6969/scrape",
)

BATCH = 50
INTERVAL = 1800.0

LAST_RUN = 0.0
UPDATED = 0
ERROR: str | None = None


def _decode(data: bytes) -> object:
    """最小 bencode 解码器（dict / list / int / bytes）。"""
    def parse(i: int):
        ch = data[i : i + 1]
        if ch == b"i":
            end = data.index(b"e", i)
            return int(data[i + 1 : end]), end + 1
        if ch == b"l":
            i += 1
            out = []
            while data[i : i + 1] != b"e":
                value, i = parse(i)
                out.append(value)
            return out, i + 1
        if ch == b"d":
            i += 1
            out = {}
            while data[i : i + 1] != b"e":
                key, i = parse(i)
                value, i = parse(i)
                out[key] = value
            return out, i + 1
        if ch.isdigit():
            colon = data.index(b":", i)
            length = int(data[i:colon])
            start = colon + 1
            return data[start : start + length], start + length
        raise ValueError(f"bad bencode at {i}")

    value, end = parse(0)
    if end != len(data):
        raise ValueError(f"trailing bencode bytes at {end}")
    return value


def parse_scrape(data: bytes) -> dict[str, dict[str, int]]:
    """bencode → {infohash_hex: {seeders, leechers, completed}}。"""
    try:
        payload = _decode(data)
    except Exception:  # noqa: BLE001 - 坏包直接当没有
        return {}
    files = payload.get(b"files") if isinstance(payload, dict) else None
    if not isinstance(files, dict):
        return {}
    def _count(stat: dict, key: bytes, *, required: bool) -> int | None:
        value = stat.get(key)
        if value is None:
            return None if required else 0
        # bool 是 int 的子类，但 tracker 写 true/false 不是合法计数。
        if isinstance(value, bool) or not isinstance(value, int) or value < 0:
            return None
        return value

    out: dict[str, dict[str, int]] = {}
    for raw_hash, stat in files.items():
        if not isinstance(raw_hash, bytes) or len(raw_hash) != 20 or not isinstance(stat, dict):
            continue
        # 缺 complete 或数值非法时不能默认 0：那会把「未知」误报成「无人做种」。
        seeders = _count(stat, b"complete", required=True)
        leechers = _count(stat, b"incomplete", required=False)
        completed = _count(stat, b"downloaded", required=False)
        if seeders is None or leechers is None or completed is None:
            continue
        out[raw_hash.hex()] = {
            "seeders": seeders,
            "leechers": leechers,
            "completed": completed,
        }
    return out


async def scrape(hashes: list[str]) -> dict[str, dict[str, int]]:
    """对一个批量 hash 做 scrape，多 tracker 取最大值。"""
    if not hashes:
        return {}
    query = "".join(
        "&info_hash=" + quote(binascii.unhexlify(h), safe="") for h in hashes if len(h) == 40
    )
    best: dict[str, dict[str, int]] = {}
    for base in TRACKERS:
        try:
            raw, _ctype, _final = await net.get(
                base + "?x=1" + query, delay=1.5, timeout=15
            )
        except Exception as exc:  # noqa: BLE001 - tracker 经常抽风
            logger.debug("scrape %s failed: %s", base, exc)
            continue
        parsed = parse_scrape(raw)
        try:
            await rust_scrape.shadow_compare(raw, parsed)
        except Exception:  # noqa: BLE001 - shadow must never affect the authoritative path
            pass
        for infohash, stat in parsed.items():
            current = best.get(infohash)
            if current is None or stat["seeders"] > current["seeders"]:
                best[infohash] = stat
    return best


STALE = 6 * 3600


def _targets(limit: int) -> list[str]:
    """来源不是 sukebei、且「还没有做种数」或「上次查超过 6 小时」的条目。

    排序：从没查过的优先，其次查得最久的优先；同档里新的优先。
    """
    cutoff = int(time.time()) - STALE
    with db.session() as conn:
        rows = conn.execute(
            """
            SELECT t.infohash FROM torrents t
            JOIN sources s ON s.id = t.source_id
            WHERE s.kind != 'nyaa'
              AND (COALESCE(t.peers_at, 0) = 0 OR t.peers_at < ?)
            ORDER BY (COALESCE(t.seeders, 0) = 0) DESC,
                     COALESCE(t.peers_at, 0) ASC, t.published_at DESC
            LIMIT ?
            """,
            (cutoff, limit),
        ).fetchall()
    return [row["infohash"] for row in rows]


async def sync_qbit() -> int:
    """用 qBittorrent 自己拿到的 swarm 数据回写做种数。

    这些数字来自 tracker 返回给 qBittorrent 的 `num_complete`，比 scrape 更实时，
    但只覆盖「你已经加进 qBittorrent」的种子。
    """
    from . import qbit

    try:
        client = qbit.client_from_settings()
        rows = await client.info()
    except Exception as exc:  # noqa: BLE001
        logger.debug("peers: qbittorrent 不可用，跳过 (%s)", exc)
        return 0
    items: list[tuple[str, int, int, int]] = []
    for row in rows:
        complete = int(row.get("num_complete") or 0)
        incomplete = int(row.get("num_incomplete") or 0)
        if complete <= 0 and incomplete <= 0:
            continue
        items.append((str(row.get("hash") or ""), complete, incomplete, 0))
    return repo.set_peers_many(items)


async def refresh_once(limit: int = 800) -> int:
    global LAST_RUN, UPDATED, ERROR
    hashes = _targets(limit)
    updated = 0
    for start in range(0, len(hashes), BATCH):
        chunk = hashes[start : start + BATCH]
        stats = await scrape(chunk)
        updated += repo.set_peers_many(
            (infohash, stat["seeders"], stat["leechers"], stat["completed"])
            for infohash, stat in stats.items()
        )
        await asyncio.sleep(1.0)
    try:
        updated += await sync_qbit()
    except Exception as exc:  # noqa: BLE001
        logger.debug("peers: sync_qbit failed: %s", exc)
    LAST_RUN = time.time()
    UPDATED += updated
    ERROR = None
    if updated:
        logger.info("peers: updated %d torrents (of %d asked)", updated, len(hashes))
    return updated


async def loop(interval: float = INTERVAL) -> None:
    await asyncio.sleep(20)
    while True:
        try:
            await refresh_once()
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001
            global ERROR
            ERROR = str(exc)
            logger.warning("peers loop failed: %s", exc)
        await asyncio.sleep(interval)


def status() -> dict[str, object]:
    return {"last_run": LAST_RUN, "updated": UPDATED, "error": ERROR, "trackers": len(TRACKERS)}
