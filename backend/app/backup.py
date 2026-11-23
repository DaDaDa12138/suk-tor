"""数据备份：SQLite 用 backup API 取一致快照，连同密钥、封面、图集打成一个 tar.gz。"""

from __future__ import annotations

import logging
import shutil
import sqlite3
import tarfile
import tempfile
import time
from pathlib import Path
from typing import Any

from . import config

logger = logging.getLogger(__name__)


def _snapshot_db(src: Path, dst: Path) -> None:
    """用 sqlite3 的 backup API 复制，WAL 模式下也不会拿到半截事务。"""
    source = sqlite3.connect(f"file:{src}?mode=ro", uri=True)
    try:
        target = sqlite3.connect(dst)
        try:
            source.backup(target)
        finally:
            target.close()
    finally:
        source.close()


def run(out_dir: str | Path | None = None, keep: int = 7, data_dir: str | Path | None = None,
        media: bool = False, max_bytes: int = 0) -> dict[str, Any]:
    data = Path(data_dir) if data_dir else config.DATA_DIR
    out = Path(out_dir) if out_dir else data / "backups"
    out.mkdir(parents=True, exist_ok=True)

    db_path = data / "suk.db"
    if not db_path.exists():
        raise FileNotFoundError(f"找不到数据库：{db_path}")

    stamp = time.strftime("%Y%m%d-%H%M%S")
    archive = out / f"suk-{stamp}.tar.gz"

    with tempfile.TemporaryDirectory() as tmp:
        snap = Path(tmp) / "suk.db"
        _snapshot_db(db_path, snap)
        with tarfile.open(archive, "w:gz") as tar:
            tar.add(snap, arcname="suk.db")
            secret = data / "secret.key"
            if secret.exists():
                tar.add(secret, arcname="secret.key")
            # 封面/画廊默认不进备份：623MB 的图占了整套数据的九成，而它们本来就能
            # 从 cover_url 重抓（covers.process 幂等）。留个开关给「迁移整机」用。
            if media:
                for name in ("covers", "gallery"):
                    folder = data / name
                    if folder.is_dir():
                        tar.add(folder, arcname=name)

    # 只保留最近 keep 份，按文件名里的时间戳排序（格式固定，字典序=时间序）。
    # 另外叠一条「总量上限」：哪天有人开了 media=true 打全量包，不至于把盘吃满。
    removed = 0
    kept = sorted(out.glob("suk-*.tar.gz"))
    if keep > 0:
        for old in kept[:-keep]:
            old.unlink(missing_ok=True)
            removed += 1
        kept = kept[-keep:]
    if max_bytes > 0:
        total = sum(f.stat().st_size for f in kept if f.exists())
        for old in list(kept):
            if total <= max_bytes or old == archive:
                break
            size = old.stat().st_size if old.exists() else 0
            old.unlink(missing_ok=True)
            total -= size
            removed += 1

    result = {
        "ok": True,
        "path": str(archive),
        "bytes": archive.stat().st_size,
        "removed": removed,
        "media": bool(media),
    }
    logger.info("backup: %s (%.1f MB), pruned %d", archive, archive.stat().st_size / 1e6, removed)
    return result


def verify(archive: str | Path) -> dict[str, Any]:
    """把备份里的库解到临时目录，确认能打开并数出种子数量。"""
    path = Path(archive)
    if not path.exists():
        raise FileNotFoundError(path)
    with tempfile.TemporaryDirectory() as tmp:
        with tarfile.open(path, "r:gz") as tar:
            members = tar.getnames()
            db_member = next((m for m in members if m.endswith("suk.db")), None)
            if not db_member:
                raise ValueError("备份里没有 suk.db")
            tar.extract(db_member, tmp, filter="data")
            conn = sqlite3.connect(Path(tmp) / db_member)
            try:
                total = conn.execute("SELECT COUNT(*) FROM torrents").fetchone()[0]
                covers = conn.execute("SELECT COUNT(*) FROM torrents WHERE cover_status='ok'").fetchone()[0]
            finally:
                conn.close()
    return {"ok": True, "torrents": total, "covers": covers, "members": len(members), "bytes": path.stat().st_size}


def cleanup_partial(out_dir: str | Path, keep: int) -> int:
    """给 shell 包装用：只做保留策略，不新建备份。"""
    out = Path(out_dir)
    if not out.exists() or keep <= 0:
        return 0
    olds = sorted(out.glob("suk-*.tar.gz"))[:-keep]
    for old in olds:
        old.unlink(missing_ok=True)
    return len(olds)
