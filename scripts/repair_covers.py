#!/usr/bin/env python3
"""重抓「明显不对」的封面：广告横幅图、横版包装图。

用法（容器内或本地都行）：

    PYTHONPATH=backend python3 scripts/repair_covers.py --dry-run
    PYTHONPATH=backend python3 scripts/repair_covers.py --limit 200

判定：
- 同一张图（cover_hash）被 >=5 个不同番号复用 → 基本是广告/站点占位图；
- 宽高比 > 1.3 的横版图 → DVD 封底、截图站整页图，列表里会被裁得只剩中间一条。

脚本只把 cover_status 改回 pending，再走正常的 covers.process()，所以
DMM 正封、描述里的竖图、同 payload 兄弟封面这些既有路径都会重新参与竞争。
"""
from __future__ import annotations

import argparse
import asyncio
import hashlib
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "backend"))

from app import config, covers, db, repo, sites  # noqa: E402

BANNER_MIN_CODES = 5


def _fill_missing_hashes() -> int:
    """老数据的 cover_hash 是空的；直接按本地文件算，不重新下载。"""
    with db.session() as conn:
        rows = conn.execute(
            """SELECT infohash, cover_path FROM torrents
                WHERE cover_status = 'ok' AND (cover_hash IS NULL OR cover_hash = '')
                  AND cover_path IS NOT NULL AND cover_path <> ''"""
        ).fetchall()
    pairs: list[tuple[str, str]] = []
    for row in rows:
        path = config.COVER_DIR / os.path.basename(str(row["cover_path"]))
        try:
            digest = hashlib.sha1(path.read_bytes()).hexdigest()
        except OSError:
            continue
        pairs.append((row["infohash"], digest))
        if len(pairs) >= 400:
            repo.set_cover_hash_many(pairs)
            pairs = []
    if pairs:
        repo.set_cover_hash_many(pairs)
    return len(rows)


def _banner_hashes(limit: int | None) -> list[str]:
    sql = """
        SELECT cover_hash FROM torrents
         WHERE cover_status = 'ok' AND cover_hash IS NOT NULL AND cover_hash <> ''
         GROUP BY cover_hash
        HAVING COUNT(DISTINCT COALESCE(code_key, 'h:' || infohash)) >= ?
         ORDER BY COUNT(*) DESC
    """
    params: list[object] = [BANNER_MIN_CODES]
    if limit:
        sql += " LIMIT ?"
        params.append(limit)
    with db.session() as conn:
        groups = [row[0] for row in conn.execute(sql, params)]
        if not groups:
            return []
        marks = ",".join("?" for _ in groups)
        rows = conn.execute(
            f"""SELECT infohash FROM torrents
                 WHERE cover_status = 'ok' AND cover_hash IN ({marks})
                 ORDER BY seeders DESC""",
            groups,
        )
        return [row[0] for row in rows]


def _landscape_hashes(limit: int | None) -> list[str]:
    sql = """
        SELECT infohash FROM torrents
         WHERE cover_status = 'ok' AND cover_w > 0 AND cover_h > 0
           AND CAST(cover_w AS REAL) / cover_h > 1.3
           -- DMM 的 pl.jpg 本身就是横版包装图，重抓还是同一张，别白跑
           AND COALESCE(cover_url, '') NOT LIKE '%dmm.co.jp%' 
         ORDER BY seeders DESC
    """
    params: list[object] = []
    if limit:
        sql += " LIMIT ?"
        params.append(limit)
    with db.session() as conn:
        return [row[0] for row in conn.execute(sql, params)]


def _empty_rows(limit: int | None) -> list[str]:
    sql = """
        SELECT infohash FROM torrents
         WHERE cover_status IN ('none', 'missing')
         ORDER BY seeders DESC, first_seen DESC
    """
    params: list[object] = []
    if limit:
        sql += " LIMIT ?"
        params.append(limit)
    with db.session() as conn:
        return [row[0] for row in conn.execute(sql, params)]


def _javdb_rows(limit: int | None) -> list[str]:
    sql = """
        SELECT infohash FROM torrents
         WHERE cover_status IN ('none', 'missing')
           AND code IS NOT NULL AND code <> ''
         ORDER BY seeders DESC, first_seen DESC
    """
    params: list[object] = []
    if limit:
        sql += " LIMIT ?"
        params.append(limit)
    with db.session() as conn:
        return [row[0] for row in conn.execute(sql, params)]


async def _javdb_fill(hashes: list[str]) -> dict[str, int]:
    """番号能查到就补一张：JavDB 搜索页命中率比 DMM 猜地址高得多。

    JavDB 风控严，固定串行 + search_cover 内部 2s 间隔；一条失败不影响下一条。
    """
    stats = {"ok": 0, "none": 0, "failed": 0}
    for index, infohash in enumerate(hashes, 1):
        row = repo.get(infohash)
        if not row:
            stats["failed"] += 1
            continue
        try:
            url = await sites.search_cover(str(row.get("code") or ""))
            if not url:
                stats["none"] += 1
            else:
                best, _banners = await covers._accept_image(
                    await covers._best_image([url], infohash), infohash
                )
                if best is None:
                    stats["none"] += 1
                else:
                    webp, width, height, digest, final_url = best
                    path = config.COVER_DIR / f"{infohash}.webp"
                    path.write_bytes(webp)
                    repo.set_cover(
                        infohash, url=final_url, path=path.name, status="ok",
                        width=width, height=height, cover_hash=digest,
                    )
                    stats["ok"] += 1
        except Exception as exc:  # noqa: BLE001
            print(f"  ! {infohash[:12]} {exc.__class__.__name__}: {exc}")
            stats["failed"] += 1
        if index % 25 == 0:
            print(f"  ... {index}/{len(hashes)} {stats}")
    return stats


async def _run(hashes: list[str], concurrency: int) -> dict[str, int]:
    sem = asyncio.Semaphore(concurrency)
    stats = {"ok": 0, "none": 0, "missing": 0, "failed": 0}

    async def one(infohash: str) -> None:
        async with sem:
            try:
                result = await covers.process(infohash)
            except Exception as exc:  # noqa: BLE001 - 单条失败不拖垮整批
                print(f"  ! {infohash[:12]} {exc.__class__.__name__}: {exc}")
                stats["failed"] += 1
                return
            stats[result] = stats.get(result, 0) + 1
            if result != "ok":
                print(f"  - {infohash[:12]} -> {result}")

    for index, infohash in enumerate(hashes, 1):
        await one(infohash)
        if index % 50 == 0:
            print(f"  ... {index}/{len(hashes)} {stats}")
    return stats


def main() -> int:
    parser = argparse.ArgumentParser(description="重抓广告图/横版封面")
    parser.add_argument("--dry-run", action="store_true", help="只统计，不改库、不下载")
    parser.add_argument("--limit", type=int, default=0, help="最多处理多少条（0 = 全部）")
    parser.add_argument(
        "--only",
        choices=["banners", "landscape", "javdb", "empty", "all"],
        default="all",
        help="javdb = 只给 none/missing 且带番号的行去 JavDB 搜索补封面",
    )
    parser.add_argument("--concurrency", type=int, default=3)
    args = parser.parse_args()

    filled = _fill_missing_hashes()
    if filled:
        print(f"补 cover_hash：{filled} 条（只写摘要，不动图片）")
    limit = args.limit or None
    if args.only == "empty":
        rows = _empty_rows(limit)
        print(f"候选 {len(rows)} 条（none/missing 全部重试）")
        if args.dry_run or not rows:
            return 0
        stats = asyncio.run(_run(rows, max(1, min(8, args.concurrency))))
        print(f"完成：{stats}；库 {config.DB_PATH}")
        return 0 if stats.get("failed", 0) == 0 else 1

    if args.only == "javdb":
        rows = _javdb_rows(limit)
        print(f"候选 {len(rows)} 条（none/missing 且带番号）")
        if args.dry_run or not rows:
            return 0
        stats = asyncio.run(_javdb_fill(rows))
        print(f"完成：{stats}；库 {config.DB_PATH}")
        return 0 if stats.get("failed", 0) == 0 else 1

    hashes: list[str] = []
    if args.only in ("banners", "all"):
        hashes += _banner_hashes(limit)
    if args.only in ("landscape", "all"):
        hashes += _landscape_hashes(limit)
    # 两类会重叠；保持顺序去重
    hashes = list(dict.fromkeys(hashes))
    print(f"候选 {len(hashes)} 条（广告图阈值 >= {BANNER_MIN_CODES} 个番号同图）")
    if not hashes:
        return 0
    if args.dry_run:
        for infohash in hashes[:20]:
            print(" ", infohash)
        if len(hashes) > 20:
            print(f"  ... 其余 {len(hashes) - 20} 条")
        return 0

    removed = 0
    for infohash in hashes:
        path = config.COVER_DIR / f"{infohash}.webp"
        try:
            path.unlink()
            removed += 1
        except FileNotFoundError:
            pass
    repo.repend_covers(hashes)
    print(f"已删除旧封面 {removed} 个文件，状态打回 pending")
    stats = asyncio.run(_run(hashes, max(1, min(8, args.concurrency))))
    print(f"完成：{stats}；库 {config.DB_PATH}")
    return 0 if stats.get("failed", 0) == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
