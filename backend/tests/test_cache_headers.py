"""设置快照缓存与静态资源缓存头。"""

from __future__ import annotations

from pathlib import Path

import pytest
from starlette.routing import Mount

from app import config, db, settings_store
from app.main import app
from tests.test_api import call


def _mount_dir(path: str) -> Path:
    """别的测试会把 config.COVER_DIR 改成临时目录，但挂载用的是 import 时的路径。"""
    for route in app.routes:
        if isinstance(route, Mount) and route.path == path:
            return Path(route.app.directory)
    raise AssertionError(f"未挂载 {path}")


def test_settings_snapshot_is_cached_until_invalidated():
    settings_store.set_many({"test.cache_key": 7})
    assert settings_store.get_all()["test.cache_key"] == 7
    # 绕过 set_many 直接改库：快照仍然是旧的，直到显式 invalidate
    with db.session() as conn:
        conn.execute("DELETE FROM settings WHERE key='test.cache_key'")
    assert settings_store.get_all().get("test.cache_key") == 7
    settings_store.invalidate()
    assert "test.cache_key" not in settings_store.get_all()


def test_get_all_returns_a_copy():
    snapshot = settings_store.get_all()
    snapshot.pop("test.copy", None)
    snapshot["injected"] = True
    again = settings_store.get_all()
    assert "injected" not in again


def test_set_many_invalidates_snapshot():
    settings_store.set_many({"test.switch": "a"})
    assert settings_store.get("test.switch") == "a"
    settings_store.set_many({"test.switch": "b"})
    assert settings_store.get("test.switch") == "b"


def test_covers_carry_long_cache_control():
    path = _mount_dir("/covers") / "cachehdr.webp"
    path.write_bytes(b"RIFF\x00\x00\x00\x00WEBP")
    try:
        res = call("GET", "/covers/cachehdr.webp")
        assert res.status_code == 200
        assert "max-age=86400" in res.headers["cache-control"]
        assert "stale-while-revalidate" in res.headers["cache-control"]
    finally:
        path.unlink(missing_ok=True)


def test_assets_are_immutable_when_built():
    assets = config.FRONTEND_DIST / "assets"
    files = sorted(assets.glob("*.js")) if assets.is_dir() else []
    if not files:
        pytest.skip("frontend/dist 未构建")
    res = call("GET", f"/assets/{files[0].name}")
    assert res.status_code == 200
    assert "immutable" in res.headers["cache-control"]
