"""数据维护：按保留期清理老种子、删掉孤立封面、压缩数据库。

站点每天几十条，跑上一年就是几万行；封面图片比数据库本身大得多（一张
WebP 30~80 KB），所以清理必须同时删文件，否则 ``data/covers`` 会一直涨。

两条保护：
1. **下过的种子永不自动删** —— 用户可能拿它当下载记录查（``download_log``
   里有的 hash 一律跳过）。
2. **默认不删** —— ``db.retain_days = 0`` 表示永久保留，只有用户显式设了
   天数才会动手。
"""

from __future__ import annotations

import asyncio
import logging
import os
import shutil
import time
from pathlib import Path
from typing import Any

from . import backup, config, db, mem, repo, settings_store

logger = logging.getLogger(__name__)

LAST_RUN: float = 0.0
LAST_RESULT: dict[str, Any] | None = None
LAST_BACKUP: dict[str, Any] | None = None


def _dir_bytes(path: Path) -> int:
    """递归统计目录体积（不跟随符号链接，权限问题直接跳过）。"""
    total = 0
    if not path.exists():
        return 0
    for root, _dirs, files in os.walk(path):
        for name in files:
            try:
                entry = os.stat(os.path.join(root, name))
            except OSError:
                continue
            total += entry.st_size
    return total


def _part_bytes(path: Path) -> tuple[int, int]:
    """返回 (体积, 文件数)。"""
    size = 0
    count = 0
    if path.exists():
        for root, _dirs, files in os.walk(path):
            for name in files:
                try:
                    size += os.stat(os.path.join(root, name)).st_size
                except OSError:
                    continue
                count += 1
    return size, count


def stats() -> dict[str, Any]:
    with db.session() as conn:
        rows = conn.execute("SELECT COUNT(*) AS c FROM torrents").fetchone()["c"]
        covers = conn.execute(
            "SELECT COUNT(*) AS c FROM torrents WHERE cover_status='ok'"
        ).fetchone()["c"]
        oldest = conn.execute("SELECT MIN(published_at) AS m FROM torrents").fetchone()["m"]
    db_bytes = Path(config.DB_PATH).stat().st_size if Path(config.DB_PATH).exists() else 0
    cover_bytes, cover_files = _part_bytes(Path(config.COVER_DIR))
    gallery_bytes, gallery_files = _part_bytes(Path(config.GALLERY_DIR))
    log_bytes, log_files = _part_bytes(Path(config.LOG_DIR))
    # 库本身 + 各种文件产物 = 本项目在主机上占的磁盘；用整个 data 目录兜底，
    # 这样以后新增目录也不会漏算。
    data_bytes = _dir_bytes(Path(config.DATA_DIR))
    return {
        "rows": rows,
        "with_cover": covers,
        "oldest": oldest,
        "db_bytes": db_bytes,
        "cover_bytes": cover_bytes,
        "cover_files": cover_files,
        "gallery_bytes": gallery_bytes,
        "gallery_files": gallery_files,
        "log_bytes": log_bytes,
        "log_files": log_files,
        "data_bytes": data_bytes,
        "data_path": str(Path(config.DATA_DIR)),
        "retain_days": int(settings_store.get("db.retain_days") or 0),
        "last_run": int(LAST_RUN) if LAST_RUN else None,
        "last_result": LAST_RESULT,
    }


def _candidates(cutoff: int) -> list[tuple[str, str | None]]:
    with db.session() as conn:
        rows = conn.execute(
            """SELECT infohash, cover_path FROM torrents t
               WHERE published_at < ?
                 AND NOT EXISTS (SELECT 1 FROM download_log d WHERE d.infohash = t.infohash)
                 -- 番号站的 published_at 是「发售日」，深度翻页抓回来的老片发售日很早，
                 -- 按它清理会把刚入库的条目当垃圾删掉（首页看起来就是「没更新、还变少了」）。
                 AND NOT EXISTS (
                       SELECT 1 FROM sources s
                       WHERE s.id = t.source_id AND COALESCE(s.kind, 'nyaa') != 'nyaa'
                 )""",
            (cutoff,),
        ).fetchall()
    return [(r["infohash"], r["cover_path"]) for r in rows]


def run(retain_days: int | None = None, *, vacuum: bool = True,
        dry_run: bool = False) -> dict[str, Any]:
    global LAST_RUN, LAST_RESULT
    # 跳过记录按自己的保留期清理（默认 30 天），不受 db.retain_days 影响
    skip_pruned = repo.prune_skips(int(settings_store.get("feed.skip_log_days") or 30))
    days = int(settings_store.get("db.retain_days") or 0) if retain_days is None else retain_days
    if days <= 0:
        result = {"ok": True, "skipped": "retain_days=0（永久保留）", "deleted": 0,
                  "skip_pruned": skip_pruned}
        LAST_RESULT = result
        return result

    cutoff = int(time.time()) - days * 86400
    targets = _candidates(cutoff)
    freed_files = 0
    removed_files = 0
    if not dry_run and targets:
        cover_dir = Path(config.COVER_DIR).resolve()
        for infohash, cover_path in targets:
            # 兼容老库里存的绝对路径：只认落在当前封面目录里的，其余一律按
            # infohash 推出来 —— 绝不允许一个越界的路径把别的目录删了。
            path = cover_dir / f"{infohash}.webp"
            if cover_path:
                candidate = Path(cover_path)
                if not candidate.is_absolute():
                    candidate = cover_dir / candidate
                if candidate.resolve().parent == cover_dir:
                    path = candidate
            try:
                if path.exists():
                    freed_files += path.stat().st_size
                    path.unlink()
                    removed_files += 1
            except OSError as exc:  # 文件被占用/权限问题不该让整轮清理失败
                logger.warning("delete cover %s failed: %s", path, exc)
            gallery_dir = Path(config.GALLERY_DIR).resolve() / infohash
            if gallery_dir.is_dir() and gallery_dir.parent == Path(config.GALLERY_DIR).resolve():
                for root, _dirs, files in os.walk(gallery_dir):
                    for name in files:
                        try:
                            freed_files += os.stat(os.path.join(root, name)).st_size
                            removed_files += 1
                        except OSError:
                            continue
                shutil.rmtree(gallery_dir, ignore_errors=True)
        with db.session() as conn:
            conn.executemany(
                "DELETE FROM torrents WHERE infohash = ?", [(h,) for h, _ in targets]
            )
        # 删掉的可能是某个番号唯一的行，也可能是「代表行」。如果不重算，
        # 同组剩下的兄弟 is_primary 还是 0，这个番号就会从列表里整条消失。
        if targets:
            try:
                db.rebuild_primary()
            except Exception as exc:  # noqa: BLE001
                logger.warning("rebuild_primary after cleanup failed: %s", exc)

    vacuumed = False
    if vacuum and not dry_run:
        with db.session() as conn:
            conn.execute("INSERT INTO torrents_fts(torrents_fts) VALUES('optimize')")
            conn.commit()
            # VACUUM 不能在事务里跑，session() 的 commit 之后单独开连接
        conn = db.connect()
        try:
            conn.execute("PRAGMA incremental_vacuum")
            if freed_files or targets:
                conn.execute("VACUUM")
            vacuumed = True
        finally:
            conn.close()

    LAST_RUN = time.time()
    result = {
        "ok": True,
        "dry_run": dry_run,
        "retain_days": days,
        "deleted": 0 if dry_run else len(targets),
        "candidates": len(targets),
        "removed_files": removed_files,
        "freed_bytes": freed_files,
        "vacuumed": vacuumed,
        "db_bytes": Path(config.DB_PATH).stat().st_size if Path(config.DB_PATH).exists() else 0,
    }
    LAST_RESULT = result
    if not dry_run:
        settings_store.set_many({"db.last_maintenance": int(LAST_RUN)})
        logger.info(
            "maintenance: deleted %d rows, %d covers, freed %.1f MB",
            len(targets), removed_files, freed_files / 1024 / 1024,
        )
    return result


async def daily_loop(interval: int = 6 * 3600) -> None:
    """每 6 小时看一次，距上次维护超过 24 小时才真的跑。"""
    while True:
        try:
            last = int(settings_store.get("db.last_maintenance") or 0)
            if time.time() - last > 86400 and int(settings_store.get("db.retain_days") or 0) > 0:
                await asyncio.to_thread(run)
            await asyncio.to_thread(mem.trim)
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001
            logger.warning("maintenance loop failed: %s", exc)
        await asyncio.sleep(interval)


def status() -> dict[str, Any]:
    return {
        "last_run": int(LAST_RUN) if LAST_RUN else None,
        "last_result": LAST_RESULT,
        "retain_days": int(settings_store.get("db.retain_days") or 0),
        "backup_keep": int(settings_store.get("db.backup_keep") or 0),
        "backup_hours": int(settings_store.get("db.backup_hours") or 0),
        "last_backup": int(settings_store.get("db.last_backup") or 0) or None,
        "last_backup_result": LAST_BACKUP,
    }


# ---- 备份 ----

def backup_dir() -> Path:
    return Path(config.DATA_DIR) / "backups"


def backup_list(limit: int = 20) -> dict[str, Any]:
    """列出现有备份包。按文件名排序（时间是固定格式，字典序=时间序）。"""
    folder = backup_dir()
    entries: list[dict[str, Any]] = []
    if folder.is_dir():
        for path in sorted(folder.glob("suk-*.tar.gz")):
            try:
                stat = path.stat()
            except OSError:
                continue
            entries.append({
                "name": path.name,
                "bytes": stat.st_size,
                "at": int(stat.st_mtime),
                # 大于 200MB 的包一定带了封面（纯库 + 密钥只有几十 MB）
                "media": stat.st_size > 200 * 1024 * 1024,
            })
    entries = entries[-limit:]
    total = sum(e["bytes"] for e in entries)
    return {
        "dir": str(folder),
        "items": list(reversed(entries)),
        "count": len(entries),
        "bytes": total,
        "keep": int(settings_store.get("db.backup_keep") or 0),
        "hours": int(settings_store.get("db.backup_hours") or 0),
        "last_backup": int(settings_store.get("db.last_backup") or 0) or None,
        "media": bool(int(settings_store.get("db.backup_media") or 0)),
        "max_mb": int(settings_store.get("db.backup_max_mb") or 0),
        "media_count": sum(1 for e in entries if e["media"]),
    }


def run_backup(keep: int | None = None, media: bool | None = None) -> dict[str, Any]:
    """立刻打一份备份（手动触发和定时任务共用）。

    默认只打库 + 密钥（约 74MB）。封面/画廊一共 600MB+，占数据的九成，
    而它们能从 cover_url 重抓（covers.process 幂等），所以默认不进备份。
    要整机迁移时手动传 media=True 打全量。
    """
    global LAST_BACKUP
    if keep is None:
        keep = int(settings_store.get("db.backup_keep") or 7)
    else:
        keep = int(keep)
    if media is None:
        media = bool(int(settings_store.get("db.backup_media") or 0))
    max_mb = int(settings_store.get("db.backup_max_mb") or 0)
    result = backup.run(out_dir=backup_dir(), keep=keep, media=bool(media),
                        max_bytes=max_mb * 1024 * 1024)
    LAST_BACKUP = result
    settings_store.set_many({"db.last_backup": int(time.time())})
    return result


def verify_backup(name: str) -> dict[str, Any]:
    """校验一份备份能否解开、里面有多少种子（防「备份了但解不开」）。"""
    folder = backup_dir().resolve()
    target = (folder / name).resolve()
    # 只允许校验备份目录下的包，别让一个 ../ 去读别的文件
    if target.parent != folder:
        raise ValueError("只接受备份目录里的文件名")
    return backup.verify(target)


async def backup_loop(interval: int = 1800) -> None:
    """每半小时看一次，到了间隔就打一份备份。"""
    while True:
        try:
            keep = int(settings_store.get("db.backup_keep") or 0)
            hours = int(settings_store.get("db.backup_hours") or 0)
            last = int(settings_store.get("db.last_backup") or 0)
            if keep > 0 and hours > 0 and time.time() - last >= hours * 3600:
                result = await asyncio.to_thread(run_backup, keep)
                logger.info("backup: %s (%.1f MB)", result.get("path"), (result.get("bytes") or 0) / 1e6)
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001
            logger.warning("backup loop failed: %s", exc)
        await asyncio.sleep(interval)
