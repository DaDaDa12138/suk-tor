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
    assert "data_path" not in data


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


def test_overview_usage_skips_symlinks_and_leaks_no_names(tmp_path, monkeypatch) -> None:
    import json

    root = tmp_path / "data"
    for name in ("covers", "logs", "backups"):
        (root / name).mkdir(parents=True, exist_ok=True)
    (root / "suk.db").write_bytes(b"d" * 1000)
    (root / "covers" / "a.webp").write_bytes(b"c" * 2048)
    (root / "logs" / "run.log").write_bytes(b"l" * 100)
    (root / "backups" / "suk-2026-12-22-000000.tar.gz").write_bytes(b"b" * 1234)
    (root / "other.bin").write_bytes(b"o" * 50)
    outside = tmp_path / "outside-secret"
    outside.mkdir()
    (outside / "leak.bin").write_bytes(b"x" * 100000)
    (root / "covers" / "link").symlink_to(outside, target_is_directory=True)

    monkeypatch.setattr(config, "DATA_DIR", root)
    monkeypatch.setattr(maintenance, "_records_summary", lambda: {"available": True, "rows": 0, "with_cover": 0})
    monkeypatch.setattr(maintenance, "_translation_summary", lambda: {"available": False})
    monkeypatch.setattr(maintenance, "_deferred_summary", lambda: {"available": False})
    maintenance.clear_overview_cache()
    try:
        out = maintenance.overview(now=1_800_000_000.0)
    finally:
        maintenance.clear_overview_cache()

    usage = out["usage"]
    assert usage["available"] is True
    assert usage["complete"] is False
    assert usage["skipped_links"] == 1
    assert usage["total_bytes"] == 1000 + 2048 + 100 + 1234 + 50
    by_key = {cat["key"]: cat for cat in usage["categories"]}
    assert by_key["database"]["bytes"] == 1000
    assert by_key["covers"]["bytes"] == 2048
    assert by_key["logs"]["bytes"] == 100
    assert by_key["backups"]["bytes"] == 1234
    assert by_key["other"]["bytes"] == 50
    assert out["backups"]["count"] == 1
    assert out["backups"]["latest"]["bytes"] == 1234
    text = json.dumps(out, ensure_ascii=False)
    for needle in ("leak.bin", "a.webp", "run.log", "suk-2026-12-22", str(root), "outside-secret"):
        assert needle not in text
    assert "data_path" not in text


def test_overview_cache_ttl_and_refresh(monkeypatch, tmp_path) -> None:
    monkeypatch.setattr(config, "DATA_DIR", tmp_path)
    calls: list[Path] = []

    def fake_scan(root):
        calls.append(root)
        return {
            "available": True, "complete": True, "truncated": False,
            "skipped_links": 0, "skipped_mounts": 0,
            "total_bytes": 0, "total_files": 0, "categories": {},
        }

    monkeypatch.setattr(maintenance, "_scan_data_dir", fake_scan)
    for name in ("_records_summary", "_latest_backup_summary", "_integrity_summary",
                 "_translation_summary", "_deferred_summary"):
        monkeypatch.setattr(maintenance, name, lambda: {"available": True})
    maintenance.clear_overview_cache()
    try:
        first = maintenance.overview(1_800_000_000.0)
        assert first["cache"]["hit"] is False
        second = maintenance.overview(1_800_000_001.0, refresh=True)
        assert second["cache"]["hit"] is True
        assert second["cache"]["refresh_requested"] is True
        assert second["cache"]["refresh_blocked"] is True
        assert len(calls) == 1
        third = maintenance.overview(1_800_000_001.0 + maintenance.OVERVIEW_TTL_SEC)
        assert third["cache"]["hit"] is False
        assert len(calls) == 2
    finally:
        maintenance.clear_overview_cache()


def test_integrity_summary_unknown_then_recorded(monkeypatch) -> None:
    values: dict[str, object] = {}
    monkeypatch.setattr(settings_store, "get", lambda key, default=None: values.get(key, default))
    monkeypatch.setattr(settings_store, "set_many", lambda vals: values.update(vals))
    assert maintenance._integrity_summary()["status"] == "unknown"
    maintenance.record_integrity_check(True, "preflight")
    got = maintenance._integrity_summary()
    assert got["status"] == "ok"
    assert got["ok"] is True
    assert got["source"] == "preflight"
    maintenance.record_integrity_check(False, "manual")
    assert maintenance._integrity_summary()["status"] == "failed"


def test_translation_summary_exposes_ok_and_provider_state(monkeypatch) -> None:
    from app import translate_worker, translator

    monkeypatch.setattr(
        translate_worker,
        "status",
        lambda: {
            "overview": {
                "totals": {
                    "total": 100, "complete": 88, "ok": 80, "not_needed": 8,
                    "pending": 12, "stale": 0, "failed": 0, "giveup": 0,
                    "coverage_pct": 88.0,
                },
                "source_count": 3,
            },
            "alive": True, "queued": 12, "paused": False,
        },
    )
    monkeypatch.setattr(
        translator,
        "status",
        lambda: {
            "enabled": True, "provider": "oneshot",
            "provider_label": "DeepL 免密钥（直连）",
            "last": {"at": 1_800_000_000}, "cooling": [], "paused": False,
        },
    )
    out = maintenance._translation_summary()
    assert out["available"] is True
    assert out["ok"] == 80 and out["not_needed"] == 8
    assert out["provider_label"] == "DeepL 免密钥（直连）"
    assert out["provider_state"] == "可用"
    assert out["last_attempt_at"] == 1_800_000_000
    assert out["pause_reason"] is None

    monkeypatch.setattr(
        translator,
        "status",
        lambda: {
            "enabled": True, "provider": "oneshot",
            "provider_label": "DeepL 免密钥（直连）",
            "last": {"error": "raw provider detail"},
            "cooling": [{"provider": "oneshot", "seconds": 30}],
            "paused": True,
        },
    )
    paused = maintenance._translation_summary()
    assert paused["paused"] is True
    assert paused["provider_state"] == "暂停中"
    assert "供应商冷却中" in paused["pause_reason"]
    assert "raw provider detail" not in str(paused)


def test_deferred_summary_includes_cancelled(monkeypatch) -> None:
    from app import deferred

    monkeypatch.setattr(deferred, "stats", lambda: {
        "total": 5, "review_required": 1, "authorized_waiting": 1, "due": 0,
        "sent": 1, "expired": 1, "cancelled": 1, "worker_alive": True,
    })
    out = maintenance._deferred_summary()
    assert out["cancelled"] == 1
