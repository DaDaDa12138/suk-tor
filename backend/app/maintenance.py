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
import threading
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

# ---- 数据与维护工作台（只读、有界、不暴露路径/文件名）----

OVERVIEW_TTL_SEC = 30.0
_OVERVIEW_CACHE: dict[str, Any] = {"at": 0.0, "data": None, "version": 0, "lock": threading.Lock()}
_OVERVIEW_MAX_ENTRIES = 120000
_OVERVIEW_MAX_DEPTH = 8

_CATEGORY_LABELS = [
    ("database", "数据库"),
    ("covers", "封面"),
    ("gallery", "画廊"),
    ("logs", "日志"),
    ("backups", "备份包"),
    ("downloads", "下载"),
    ("other", "其他文件"),
]


def _category_for(rel: str) -> str:
    if rel in ("suk.db", "suk.db-wal", "suk.db-shm", "suk.db-journal"):
        return "database"
    top = rel.split("/", 1)[0]
    if top in ("covers", "gallery", "logs", "backups", "downloads"):
        return top
    return "other"


def _scan_data_dir(root: Path) -> dict[str, Any]:
    """Bounded, symlink-safe, single-mount directory usage.

    Returns None bytes when the directory is unreadable; never fabricates a
    zero for an unknown category. No path, filename, or content leaves here.
    """
    out: dict[str, Any] = {
        "available": False, "complete": False, "truncated": False,
        "skipped_links": 0, "skipped_mounts": 0,
        "total_bytes": None, "total_files": None,
        "categories": {key: {"bytes": 0, "files": 0} for key, _ in _CATEGORY_LABELS},
    }
    try:
        root_stat = os.stat(root)
        root_dev = root_stat.st_dev
    except OSError:
        return out
    out["complete"] = True
    seen = 0
    total_bytes = 0
    total_files = 0
    stack: list[tuple[str, int]] = [("", 0)]
    while stack:
        rel_dir, depth = stack.pop()
        current = root if not rel_dir else root / rel_dir
        try:
            entries = list(os.scandir(current))
        except OSError:
            out["complete"] = False
            continue
        for entry in entries:
            seen += 1
            if seen > _OVERVIEW_MAX_ENTRIES:
                out["truncated"] = True
                out["complete"] = False
                stack.clear()
                break
            rel = entry.name if not rel_dir else f"{rel_dir}/{entry.name}"
            try:
                st = entry.stat(follow_symlinks=False)
            except OSError:
                out["complete"] = False
                continue
            if entry.is_symlink():
                out["skipped_links"] += 1
                out["complete"] = False
                continue
            if st.st_dev != root_dev:
                out["skipped_mounts"] += 1
                out["complete"] = False
                continue
            if entry.is_dir(follow_symlinks=False):
                if depth + 1 > _OVERVIEW_MAX_DEPTH:
                    out["complete"] = False
                    continue
                stack.append((rel, depth + 1))
                continue
            if entry.is_file(follow_symlinks=False):
                total_bytes += st.st_size
                total_files += 1
                cat = _category_for(rel)
                bucket = out["categories"].setdefault(cat, {"bytes": 0, "files": 0})
                bucket["bytes"] += st.st_size
                bucket["files"] += 1
    out["available"] = True
    out["complete"] = bool(out["complete"])
    out["total_bytes"] = total_bytes
    out["total_files"] = total_files
    return out


def _latest_backup_summary() -> dict[str, Any]:
    try:
        listing = backup_list(limit=200)
    except Exception:  # noqa: BLE001
        return {"available": False, "count": None, "total_bytes": None,
                "latest": None, "note": "备份目录暂不可读"}
    items = listing.get("items") or []
    latest = items[0] if items else None
    return {
        "available": True,
        "count": listing.get("count"),
        "total_bytes": listing.get("bytes"),
        "latest": ({"at": latest.get("at"), "bytes": latest.get("bytes"),
                    "media": bool(latest.get("media"))} if latest else None),
        "last_recorded_at": listing.get("last_backup"),
        "keep": listing.get("keep"),
        "hours": listing.get("hours"),
        "note": "只列出备份时间、体积与是否含媒体，不返回文件名或路径",
    }


def _integrity_summary() -> dict[str, Any]:
    at = settings_store.get("db.integrity_checked_at")
    ok = settings_store.get("db.integrity_ok")
    source = settings_store.get("db.integrity_source")
    if not at or ok is None:
        return {"status": "unknown", "checked_at": None, "ok": None, "source": None,
                "note": "尚无持久化的完整性校验记录（未验证，不代表数据库损坏）"}
    return {"status": "ok" if bool(ok) else "failed", "checked_at": int(at),
            "ok": bool(ok), "source": str(source or "")[:40] or None,
            "note": "来自持久化校验记录"}


def record_integrity_check(ok: bool, source: str = "manual") -> None:
    """Persist the outcome of a bounded integrity verification (no paths)."""
    settings_store.set_many({
        "db.integrity_checked_at": int(time.time()),
        "db.integrity_ok": 1 if ok else 0,
        "db.integrity_source": str(source)[:40],
    })


def _translation_summary() -> dict[str, Any]:
    try:
        from . import translate_worker, translator
        st = translate_worker.status()
        ts = translator.status()
        ov = st.get("overview") or {}
        totals = ov.get("totals") or {}
        total = int(totals.get("total") or 0)
        complete = int(totals.get("complete") or 0)
        last = ts.get("last") or {}
        cooling = ts.get("cooling") or []
        paused = bool(st.get("paused") or ts.get("paused"))
        last_error = str(last.get("error") or st.get("error") or "")
        if not ts.get("enabled", True):
            provider_state = "未启用"
        elif paused:
            provider_state = "暂停中"
        elif cooling:
            provider_state = "冷却中"
        else:
            provider_state = "可用"
        pause_reason = None
        if paused:
            if cooling:
                pause_reason = "供应商冷却中：" + "、".join(
                    f"{str(c.get('provider') or '')} {int(c.get('seconds') or 0)} 秒" for c in cooling
                )
            elif last_error:
                pause_reason = "连续失败后暂停（详情见翻译设置）"
            else:
                pause_reason = "翻译队列已暂停"
        return {
            "available": True,
            "total": total,
            "complete": complete,
            "ok": int(totals.get("ok") or 0),
            "not_needed": int(totals.get("not_needed") or 0),
            "remaining": max(0, total - complete),
            "pending": int(totals.get("pending") or 0),
            "stale": int(totals.get("stale") or 0),
            "failed": int(totals.get("failed") or 0),
            "giveup": int(totals.get("giveup") or 0),
            "coverage_pct": float(totals.get("coverage_pct") or 0.0),
            "source_count": int(ov.get("source_count") or 0),
            "worker_alive": bool(st.get("alive")),
            "queued": st.get("queued"),
            "paused": paused,
            "pause_reason": pause_reason,
            "paused_until": ts.get("paused_until"),
            "provider": ts.get("provider"),
            "provider_label": ts.get("provider_label"),
            "provider_state": provider_state,
            "provider_cooling": cooling,
            "last_attempt_at": last.get("at") or None,
        }
    except Exception:  # noqa: BLE001
        return {"available": False, "total": None, "complete": None, "ok": None,
                "not_needed": None, "remaining": None, "pending": None, "stale": None,
                "failed": None, "giveup": None, "coverage_pct": None, "source_count": None,
                "worker_alive": None, "queued": None, "paused": None, "pause_reason": None,
                "paused_until": None, "provider": None, "provider_label": None,
                "provider_state": None, "provider_cooling": None,
                "last_attempt_at": None}


def _deferred_summary() -> dict[str, Any]:
    try:
        from . import deferred
        st = deferred.stats()
        return {
            "available": True,
            "total": int(st.get("total") or 0),
            "review_required": int(st.get("review_required") or 0),
            "authorized_waiting": int(st.get("authorized_waiting") or 0),
            "due": int(st.get("due") or 0),
            "sent": int(st.get("sent") or 0),
            "expired": int(st.get("expired") or 0),
            "cancelled": int(st.get("cancelled") or 0),
            "worker_alive": bool(st.get("worker_alive")),
        }
    except Exception:  # noqa: BLE001
        return {"available": False, "total": None, "review_required": None,
                "authorized_waiting": None, "due": None, "sent": None, "expired": None,
                "cancelled": None, "worker_alive": None}


def _records_summary() -> dict[str, Any]:
    try:
        with db.session() as conn:
            rows = conn.execute("SELECT COUNT(*) AS c FROM torrents").fetchone()["c"]
            covers = conn.execute(
                "SELECT COUNT(*) AS c FROM torrents WHERE cover_status='ok'"
            ).fetchone()["c"]
        return {"available": True, "rows": int(rows or 0), "with_cover": int(covers or 0)}
    except Exception:  # noqa: BLE001
        return {"available": False, "rows": None, "with_cover": None}


def overview(now: float | None = None, refresh: bool = False) -> dict[str, Any]:
    """Read-only data-maintenance workbench snapshot.

    The heavy directory scan is cached; refresh never bypasses the TTL, never
    deletes or rewrites anything, and reports the same cache semantics as the
    source health panel. No paths, filenames, secrets, URLs or accounts.
    """
    now = time.time() if now is None else now
    cached = _OVERVIEW_CACHE.get("data")
    age = now - float(_OVERVIEW_CACHE.get("at") or 0.0)
    if cached is not None and 0 <= age < OVERVIEW_TTL_SEC:
        out = dict(cached)
        out["cache"] = {
            "ttl_sec": OVERVIEW_TTL_SEC, "age_sec": round(age, 2),
            "ttl_remaining_sec": round(max(0.0, OVERVIEW_TTL_SEC - age), 2),
            "hit": True, "refresh_requested": bool(refresh),
            "refresh_blocked": bool(refresh),
            "version": int(_OVERVIEW_CACHE.get("version") or 0),
            "data_as_of": int(cached.get("generated_at") or 0),
        }
        return out
    lock = _OVERVIEW_CACHE["lock"]
    with lock:
        cached = _OVERVIEW_CACHE.get("data")
        age = now - float(_OVERVIEW_CACHE.get("at") or 0.0)
        if cached is not None and 0 <= age < OVERVIEW_TTL_SEC:
            out = dict(cached)
            out["cache"] = {
                "ttl_sec": OVERVIEW_TTL_SEC, "age_sec": round(age, 2),
                "ttl_remaining_sec": round(max(0.0, OVERVIEW_TTL_SEC - age), 2),
                "hit": True, "refresh_requested": bool(refresh),
                "refresh_blocked": bool(refresh),
                "version": int(_OVERVIEW_CACHE.get("version") or 0),
                "data_as_of": int(cached.get("generated_at") or 0),
            }
            return out
        usage = _scan_data_dir(Path(config.DATA_DIR))
        categories = [
            {"key": key, "label": label,
             "bytes": (usage["categories"].get(key, {}).get("bytes") if usage["available"] else None),
             "files": (usage["categories"].get(key, {}).get("files") if usage["available"] else None)}
            for key, label in _CATEGORY_LABELS
        ]
        data = {
            "generated_at": int(now),
            "usage": {
                "available": bool(usage["available"]),
                "complete": bool(usage["complete"]),
                "truncated": bool(usage["truncated"]),
                "skipped_links": usage["skipped_links"],
                "skipped_mounts": usage["skipped_mounts"],
                "total_bytes": usage["total_bytes"],
                "total_files": usage["total_files"],
                "categories": categories,
                "note": "仅统计应用数据目录；不跟随符号链接、不跨挂载点；complete=false 表示有不可读或跳过项",
            },
            "records": _records_summary(),
            "backups": _latest_backup_summary(),
            "restore_points": {
                "available": False,
                "managed": "external",
                "latest": None,
                "note": "宿主恢复点由部署流程在数据目录外管理，应用不读取、不枚举",
            },
            "integrity": _integrity_summary(),
            "translation": _translation_summary(),
            "deferred": _deferred_summary(),
            "limits": {
                "max_entries": _OVERVIEW_MAX_ENTRIES,
                "max_depth": _OVERVIEW_MAX_DEPTH,
                "cache_ttl_sec": OVERVIEW_TTL_SEC,
            },
        }
        _OVERVIEW_CACHE["at"] = now
        _OVERVIEW_CACHE["data"] = data
        _OVERVIEW_CACHE["version"] = int(_OVERVIEW_CACHE.get("version") or 0) + 1
        out = dict(data)
        out["cache"] = {
            "ttl_sec": OVERVIEW_TTL_SEC, "age_sec": 0.0,
            "ttl_remaining_sec": OVERVIEW_TTL_SEC, "hit": False,
            "refresh_requested": bool(refresh), "refresh_blocked": False,
            "version": int(_OVERVIEW_CACHE.get("version") or 0),
            "data_as_of": int(data["generated_at"]),
        }
        return out


def clear_overview_cache() -> None:
    with _OVERVIEW_CACHE["lock"]:
        _OVERVIEW_CACHE["at"] = 0.0
        _OVERVIEW_CACHE["data"] = None
