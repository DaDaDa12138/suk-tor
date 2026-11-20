from __future__ import annotations

import time
from pathlib import Path

import pytest

from app import config, db, maintenance, repo, settings_store


def _seed(hash_char: str, *, age_days: int, cover: bool = True) -> str:
    infohash = hash_char * 40
    repo.upsert_items([
        {
            "infohash": infohash,
            "title": f"+++ TEST-{hash_char} テスト",
            "view_url": f"https://sukebei.nyaa.si/view/{infohash}",
            "magnet": f"magnet:?xt=urn:btih:{infohash}",
            "size_bytes": 1024,
            "seeders": 1,
            "published_at": int(time.time()) - age_days * 86400,
        }
    ])
    if cover:
        path = Path(config.COVER_DIR) / f"{infohash}.webp"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"x" * 2048)
        repo.set_cover(infohash, url=None, path=str(path), status="ok")
    return infohash


@pytest.fixture()
def clean(monkeypatch):
    db.init_db()
    with db.session() as conn:
        conn.execute("DELETE FROM torrents")
        conn.execute("DELETE FROM download_log")
    monkeypatch.setattr(settings_store, "set_many", lambda values: None)
    yield
    with db.session() as conn:
        conn.execute("DELETE FROM torrents")
        conn.execute("DELETE FROM download_log")


def test_zero_days_never_deletes(clean, monkeypatch) -> None:
    monkeypatch.setattr(settings_store, "get", lambda key, default=None: 0)
    _seed("a", age_days=999)
    result = maintenance.run(0)
    assert result["deleted"] == 0
    assert "skipped" in result
    assert repo.list_torrents(limit=5)[1] == 1


def test_deletes_old_rows_and_covers(clean, monkeypatch) -> None:
    monkeypatch.setattr(settings_store, "get", lambda key, default=None: 0)
    old = _seed("b", age_days=400)
    fresh = _seed("c", age_days=1)
    cover = Path(config.COVER_DIR) / f"{old}.webp"
    assert cover.exists()

    result = maintenance.run(30)
    assert result["deleted"] == 1
    assert result["removed_files"] == 1
    assert result["freed_bytes"] == 2048
    assert not cover.exists()
    rows, total = repo.list_torrents(limit=10)
    assert total == 1 and rows[0]["infohash"] == fresh


def test_downloaded_rows_survive(clean, monkeypatch) -> None:
    monkeypatch.setattr(settings_store, "get", lambda key, default=None: 0)
    old = _seed("d", age_days=400)
    repo.log_download(old, qbit_hash=None, savepath="/d", category="suk", status="completed")

    result = maintenance.run(30)
    assert result["deleted"] == 0
    assert repo.get(old) is not None


def test_dry_run_reports_without_touching(clean, monkeypatch) -> None:
    monkeypatch.setattr(settings_store, "get", lambda key, default=None: 0)
    old = _seed("e", age_days=400)
    result = maintenance.run(30, dry_run=True)
    assert result["candidates"] == 1 and result["deleted"] == 0
    assert (Path(config.COVER_DIR) / f"{old}.webp").exists()
    assert repo.get(old) is not None


def test_fts_is_updated_after_delete(clean, monkeypatch) -> None:
    monkeypatch.setattr(settings_store, "get", lambda key, default=None: 0)
    _seed("f", age_days=400)
    assert repo.list_torrents(query="テスト", limit=5)[1] == 1
    maintenance.run(30)
    assert repo.list_torrents(query="テスト", limit=5)[1] == 0


def test_stats_shape(clean, monkeypatch) -> None:
    monkeypatch.setattr(settings_store, "get", lambda key, default=None: 0)
    _seed("1", age_days=1)
    data = maintenance.stats()
    assert data["rows"] == 1
    assert data["with_cover"] == 1
    assert data["cover_bytes"] >= 2048
    assert data["db_bytes"] > 0
    # 磁盘占用：合计必须覆盖库 + 封面，图集/日志即使为空也要有字段
    assert data["data_bytes"] >= data["db_bytes"] + data["cover_bytes"]
    assert data["gallery_bytes"] >= 0
    assert data["log_bytes"] >= 0
    assert data["data_path"] == str(config.DATA_DIR)


def test_never_deletes_outside_cover_dir(clean, monkeypatch, tmp_path) -> None:
    """库里的 cover_path 可能是别人机器上的绝对路径（拷库/换挂载点），

    清理只能删当前封面目录里的文件，绝不能顺着记录里的路径删到别处。
    """
    monkeypatch.setattr(settings_store, "get", lambda key, default=None: 0)
    infohash = _seed("9", age_days=400)
    outside = tmp_path / "keep-me.webp"
    outside.write_bytes(b"important")
    with db.session() as conn:
        conn.execute(
            "UPDATE torrents SET cover_path=? WHERE infohash=?", (str(outside), infohash)
        )

    result = maintenance.run(30)
    assert result["deleted"] == 1
    assert outside.exists()  # 目录外的文件必须还在


def test_keeps_numbering_site_rows_with_old_release_dates(clean, monkeypatch) -> None:
    """番号站的 published_at 是发售日，深度翻页抓回的老片不能按它清理。"""
    from app import sources

    src = sources.save_source({"name": "JD", "kind": "javdb", "url": "javdb://default", "params": {"scope": "censored"}})
    infohash = _seed("b", age_days=400, cover=False)
    with db.session() as conn:
        conn.execute("UPDATE torrents SET source_id = ? WHERE infohash = ?", (src["id"], infohash))
    result = maintenance.run(retain_days=15, vacuum=False)
    assert result["deleted"] == 0
    assert repo.get(infohash) is not None
