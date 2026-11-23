"""备份：一致快照、校验、保留策略。"""

from __future__ import annotations

import sqlite3
import tarfile
from pathlib import Path

from app import backup, config, db, repo


def _seed(tmp: Path) -> None:
    config.DATA_DIR = tmp
    config.DB_PATH = tmp / "suk.db"
    config.COVER_DIR = tmp / "covers"
    config.GALLERY_DIR = tmp / "gallery"
    for folder in (config.COVER_DIR, config.GALLERY_DIR):
        folder.mkdir(parents=True, exist_ok=True)
    db.init_db()
    repo.upsert_items(
        [
            {
                "infohash": "c" * 40,
                "title": "TEST-001 测试",
                "view_url": "https://example/view/1",
                "size_bytes": 1024,
                "seeders": 1,
                "leechers": 0,
                "completed": 0,
                "published_at": 1700000000,
                "category_id": "2_2",
                "category_name": "Real Life - Videos",
                "trusted": True,
            }
        ]
    )
    (config.COVER_DIR / ("c" * 40 + ".webp")).write_bytes(b"RIFFfakewebp")
    (tmp / "secret.key").write_bytes(b"k" * 32)


def test_backup_roundtrip(tmp_path: Path):
    _seed(tmp_path)
    result = backup.run(out_dir=tmp_path / "backups", keep=3, data_dir=tmp_path, media=True)
    assert result["ok"] and Path(result["path"]).exists()
    info = backup.verify(result["path"])
    assert info["torrents"] == 1 and info["covers"] == 0
    with tarfile.open(result["path"]) as tar:
        names = tar.getnames()
    assert "suk.db" in names and "secret.key" in names
    assert any(n.startswith("covers/") for n in names)


def test_prune_keeps_latest(tmp_path: Path):
    _seed(tmp_path)
    out = tmp_path / "backups"
    out.mkdir()
    for i in range(5):
        (out / f"suk-2026010{i}-000000.tar.gz").write_bytes(b"x")
    result = backup.run(out_dir=out, keep=2, data_dir=tmp_path)
    remaining = sorted(p.name for p in out.glob("suk-*.tar.gz"))
    assert len(remaining) == 2, remaining
    assert remaining[-1].startswith("suk-2026") and result["removed"] == 4


def test_verify_rejects_archive_without_db(tmp_path: Path):
    bad = tmp_path / "bad.tar.gz"
    with tarfile.open(bad, "w:gz") as tar:
        payload = tmp_path / "note.txt"
        payload.write_text("no db here")
        tar.add(payload, arcname="note.txt")
    try:
        backup.verify(bad)
    except ValueError as exc:
        assert "suk.db" in str(exc)
    else:
        raise AssertionError("空备份应该报错")
