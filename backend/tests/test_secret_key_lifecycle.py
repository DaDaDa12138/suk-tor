"""Service key lifecycle, encryption compatibility and fail-closed regressions."""
from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import os
import sqlite3
import stat
import subprocess
import sys
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import httpx
import pytest
from cryptography.fernet import Fernet

from app import auth, config, db, deferred, main, settings_store, smart, watchlist


def _isolate_paths(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    data = tmp_path / "data"
    data.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(config, "DATA_DIR", data)
    monkeypatch.setattr(config, "DB_PATH", data / "suk.db")
    monkeypatch.setattr(config, "SECRET_PATH", data / "secret.key")
    monkeypatch.setattr(config, "COVER_DIR", data / "covers")
    monkeypatch.setattr(config, "GALLERY_DIR", data / "gallery")
    monkeypatch.setattr(config, "DOWNLOAD_DIR", data / "downloads")
    monkeypatch.setattr(config, "LOG_DIR", data / "logs")
    monkeypatch.setattr(config, "FRONTEND_DIST", tmp_path / "dist")
    config.ensure_dirs()
    settings_store.invalidate()
    settings_store._fernet_cached = None
    return data


def _isolate(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    data = _isolate_paths(tmp_path, monkeypatch)
    db.init_db()
    return data


def _expect_lifespan_secret_error(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(config, "WORKERS", False)
    root = logging.getLogger()
    old_handlers = list(root.handlers)

    async def start() -> None:
        async with main.lifespan(main.app):
            raise AssertionError("lifespan must not start without a safe/matching key")

    try:
        with pytest.raises(settings_store.SecretKeyError):
            asyncio.run(start())
    finally:
        for handler in list(root.handlers):
            if handler not in old_handlers:
                root.removeHandler(handler)
                handler.close()


def _make_minimal_settings_db(path: Path, rows: dict[str, object]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path)
    try:
        conn.execute(
            "CREATE TABLE settings (key TEXT PRIMARY KEY, value TEXT NOT NULL, updated_at INTEGER NOT NULL)"
        )
        for key, value in rows.items():
            conn.execute(
                "INSERT INTO settings(key, value, updated_at) VALUES(?,?,?)",
                (key, json.dumps(value, ensure_ascii=False), 1),
            )
        conn.commit()
    finally:
        conn.close()


def _remove_key() -> None:
    try:
        config.SECRET_PATH.unlink()
    except FileNotFoundError:
        pass
    settings_store._fernet_cached = None


def test_fresh_install_creates_private_key_and_all_callers_work(tmp_path, monkeypatch) -> None:
    _isolate(tmp_path, monkeypatch)
    assert not config.SECRET_PATH.exists()

    raw = settings_store.ensure_secret_key()
    st = config.SECRET_PATH.stat()
    assert stat.S_ISREG(st.st_mode)
    assert stat.S_IMODE(st.st_mode) & 0o077 == 0
    assert len(raw) >= 32
    assert Fernet(raw) is not None  # key is a valid Fernet key without exposing it

    # Idempotent, never overwritten.
    assert settings_store.ensure_secret_key() == raw

    ciphertext = settings_store.encrypt("synthetic-qbit-secret")
    assert ciphertext and "synthetic-qbit-secret" not in ciphertext
    cookie = auth.issue_session("admin")
    assert auth.session_username(cookie) == "admin"
    scope = smart.normalize_scope({})
    token, _exp = smart.mint_scope_token("admin", "work", "ABC123", scope)
    assert smart.verify_scope_token(token, "admin")["target"] == "ABC123"
    assert isinstance(watchlist._undo_key(), bytes)
    snap = settings_store.qbit_config_snapshot()
    assert snap["target_fp"] and snap["config_fp"]

    # Simulated restart: clear in-process caches, same key, session and ciphertext.
    settings_store.invalidate()
    settings_store._fernet_cached = None
    assert settings_store.ensure_secret_key() == raw
    assert auth.session_username(cookie) == "admin"
    assert settings_store.decrypt(ciphertext) == "synthetic-qbit-secret"


def test_existing_valid_key_and_trailing_newline_are_preserved(tmp_path, monkeypatch) -> None:
    _isolate(tmp_path, monkeypatch)
    key = Fernet.generate_key()
    for payload in (key, key + b"\n"):
        config.SECRET_PATH.write_bytes(payload)
        os.chmod(config.SECRET_PATH, 0o600)
        settings_store._fernet_cached = None
        assert settings_store.preflight_startup() == payload
        got = settings_store.ensure_secret_key()
        assert got == payload
        assert config.SECRET_PATH.read_bytes() == payload
        ciphertext = settings_store.encrypt("synthetic-value")
        assert settings_store.decrypt(ciphertext) == "synthetic-value"
        cookie = auth.issue_session("admin")
        assert auth.session_username(cookie) == "admin"


def test_missing_key_with_ciphertext_fails_closed_without_creating_or_overwriting(tmp_path, monkeypatch) -> None:
    _isolate(tmp_path, monkeypatch)
    settings_store.ensure_secret_key()
    ciphertext = settings_store.encrypt("synthetic-encrypted")
    settings_store.set_many({"qbit.password_enc": ciphertext})
    cookie = auth.issue_session("admin")
    _remove_key()
    before = settings_store.get("qbit.password_enc")

    with pytest.raises(settings_store.SecretKeyError):
        settings_store.ensure_secret_key()
    assert not config.SECRET_PATH.exists()
    assert settings_store.get("qbit.password_enc") == before
    with pytest.raises(settings_store.SecretKeyError):
        auth.issue_session("admin")
    with pytest.raises(settings_store.SecretKeyError):
        auth.session_username(cookie)
    with pytest.raises(settings_store.SecretKeyError):
        smart.mint_scope_token("admin", "work", "ABC123", smart.normalize_scope({}))
    with pytest.raises(settings_store.SecretKeyError):
        watchlist._undo_key()
    with pytest.raises(settings_store.SecretKeyError):
        settings_store.qbit_config_snapshot()
    with pytest.raises(settings_store.SecretKeyError):
        settings_store.decrypt(ciphertext)


def test_missing_key_with_existing_credential_state_fails_closed(tmp_path, monkeypatch) -> None:
    _isolate(tmp_path, monkeypatch)
    settings_store.set_many({"auth.password_hash": auth.hash_password("synthetic-pass", rounds=1000)})
    with pytest.raises(settings_store.SecretKeyError):
        settings_store.ensure_secret_key()
    assert not config.SECRET_PATH.exists()


def test_invalid_format_permissions_and_symlink_fail_closed_without_rewrite(tmp_path, monkeypatch) -> None:
    _isolate(tmp_path, monkeypatch)
    config.SECRET_PATH.write_bytes(b"not-a-valid-fernet-key")
    os.chmod(config.SECRET_PATH, 0o600)
    with pytest.raises(settings_store.SecretKeyError):
        settings_store.ensure_secret_key()
    assert config.SECRET_PATH.read_bytes() == b"not-a-valid-fernet-key"

    valid = Fernet.generate_key()
    config.SECRET_PATH.write_bytes(valid)
    os.chmod(config.SECRET_PATH, 0o644)
    with pytest.raises(settings_store.SecretKeyError):
        settings_store.ensure_secret_key()
    assert config.SECRET_PATH.read_bytes() == valid
    assert stat.S_IMODE(config.SECRET_PATH.stat().st_mode) == 0o644
    os.chmod(config.SECRET_PATH, 0o600)
    assert settings_store.ensure_secret_key() == valid

    target = tmp_path / "target.key"
    target.write_bytes(valid)
    os.chmod(target, 0o600)
    _remove_key()
    config.SECRET_PATH.symlink_to(target)
    with pytest.raises(settings_store.SecretKeyError):
        settings_store.ensure_secret_key()
    assert config.SECRET_PATH.is_symlink()
    assert target.read_bytes() == valid


def test_concurrent_initialization_publishes_one_key(tmp_path, monkeypatch) -> None:
    _isolate(tmp_path, monkeypatch)
    assert not config.SECRET_PATH.exists()
    barrier = threading.Barrier(8)

    def worker() -> bytes:
        barrier.wait(timeout=5)
        return settings_store.ensure_secret_key()

    with ThreadPoolExecutor(max_workers=8) as pool:
        results = list(pool.map(lambda _: worker(), range(8)))
    assert len(set(results)) == 1
    assert config.SECRET_PATH.read_bytes() == results[0]
    assert stat.S_IMODE(config.SECRET_PATH.stat().st_mode) == 0o600


def test_cross_process_concurrent_initialization_publishes_one_key(tmp_path, monkeypatch) -> None:
    data = _isolate(tmp_path, monkeypatch)
    assert not config.SECRET_PATH.exists()
    gate = tmp_path / "start-gate"
    repo_root = Path(__file__).resolve().parents[2]
    script = (
        "import os, pathlib, time\n"
        "from app import settings_store\n"
        "while not pathlib.Path(os.environ['SUK_AUDIT_GATE']).exists():\n"
        "    time.sleep(0.005)\n"
        "raw = settings_store.preflight_startup()\n"
        "settings_store.ensure_secret_key()\n"
        "print(len(raw))\n"
    )
    env = os.environ.copy()
    env.update({
        "SUK_DATA_DIR": str(data),
        "SUK_WORKERS": "0",
        "PYTHONDONTWRITEBYTECODE": "1",
        "PYTHONPATH": str(repo_root / "backend"),
        "SUK_AUDIT_GATE": str(gate),
    })
    procs = [
        subprocess.Popen([sys.executable, "-c", script], env=env,
                         stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        for _ in range(2)
    ]
    gate.write_text("go", encoding="utf-8")
    for proc in procs:
        out, err = proc.communicate(timeout=20)
        assert proc.returncode == 0, err
        assert out.strip().isdigit() and int(out.strip()) >= 32
    assert config.SECRET_PATH.exists()
    assert stat.S_IMODE(config.SECRET_PATH.stat().st_mode) == 0o600
    assert Fernet(config.SECRET_PATH.read_bytes().strip()) is not None


def test_actual_lifespan_initializes_before_login_setup_and_survives_restart(tmp_path, monkeypatch) -> None:
    _isolate(tmp_path, monkeypatch)
    monkeypatch.setattr(config, "WORKERS", False)
    root = logging.getLogger()
    old_handlers = list(root.handlers)

    async def first_run() -> tuple[bytes, str, str]:
        async with main.lifespan(main.app):
            assert config.SECRET_PATH.exists()
            assert stat.S_IMODE(config.SECRET_PATH.stat().st_mode) == 0o600
            key = config.SECRET_PATH.read_bytes()
            transport = httpx.ASGITransport(app=main.app)
            async with httpx.AsyncClient(transport=transport, base_url="http://suk.test") as client:
                login = await client.post("/api/auth/login", json={"username": "admin", "password": "adminadmin"})
                assert login.status_code == 200
                cookie = login.cookies.get(auth.SESSION_COOKIE)
                assert cookie
                setup = await client.post(
                    "/api/auth/setup",
                    cookies={auth.SESSION_COOKIE: cookie},
                    json={"username": "owner", "new_password": "synthetic-pass-123"},
                )
                assert setup.status_code == 200
                new_cookie = setup.cookies.get(auth.SESSION_COOKIE)
                assert new_cookie
                status = await client.get("/api/auth", cookies={auth.SESSION_COOKIE: new_cookie})
                assert status.json()["authenticated"] is True and status.json()["user"] == "owner"
            ciphertext = settings_store.encrypt("synthetic-encrypted")
            settings_store.set_many({"qbit.password_enc": ciphertext})
            return key, new_cookie, ciphertext

    async def restart(key: bytes, cookie: str, ciphertext: str) -> None:
        async with main.lifespan(main.app):
            assert config.SECRET_PATH.read_bytes() == key
            assert settings_store.decrypt(ciphertext) == "synthetic-encrypted"
            assert auth.session_username(cookie) == "owner"
            transport = httpx.ASGITransport(app=main.app)
            async with httpx.AsyncClient(transport=transport, base_url="http://suk.test") as client:
                login = await client.post(
                    "/api/auth/login",
                    json={"username": "owner", "password": "synthetic-pass-123"},
                )
                assert login.status_code == 200
                status = await client.get("/api/auth", cookies={auth.SESSION_COOKIE: cookie})
                assert status.json()["authenticated"] is True and status.json()["user"] == "owner"

    try:
        key, cookie, ciphertext = asyncio.run(first_run())
        asyncio.run(restart(key, cookie, ciphertext))
    finally:
        for handler in list(root.handlers):
            if handler not in old_handlers:
                root.removeHandler(handler)
                handler.close()


def test_runtime_missing_key_closes_http_authorization_without_leaking(tmp_path, monkeypatch) -> None:
    _isolate(tmp_path, monkeypatch)
    settings_store.ensure_secret_key()
    settings_store.set_many({
        "auth.enabled": True,
        "auth.username": "admin",
        "auth.password_hash": auth.hash_password("adminadmin", rounds=1000),
        "auth.setup_required": False,
        "auth.token": "synthetic-fixed-token",
    })
    ciphertext = settings_store.encrypt("synthetic-encrypted")
    settings_store.set_many({"qbit.password_enc": ciphertext})
    _remove_key()

    async def requests() -> list[httpx.Response]:
        transport = httpx.ASGITransport(app=main.app, raise_app_exceptions=False)
        async with httpx.AsyncClient(transport=transport, base_url="http://suk.test") as client:
            return [
                await client.get("/api/feed", headers={"x-suk-token": "synthetic-fixed-token"}),
                await client.post("/api/auth/login", json={"username": "admin", "password": "adminadmin"}),
                await client.get("/api/auth"),
                await client.get("/api/health/live"),
                await client.get("/api/health/ready"),
                await client.get("/api/health"),
            ]

    responses = asyncio.run(requests())
    assert [r.status_code for r in responses] == [503, 503, 503, 200, 503, 503]
    for response in responses:
        assert response.headers.get("set-cookie") is None
        if response.status_code == 503:
            assert "服务密钥不可用" in response.text
        assert str(tmp_path) not in response.text
        assert "synthetic-encrypted" not in response.text
    assert responses[3].json() == {"ok": True, "live": True}
    assert responses[4].json()["ready"] is False
    assert responses[5].json()["live"] is True and responses[5].json()["ready"] is False
    assert not config.SECRET_PATH.exists()
    assert settings_store.get("qbit.password_enc") == ciphertext


def test_actual_lifespan_refuses_missing_key_with_ciphertext(tmp_path, monkeypatch) -> None:
    _isolate(tmp_path, monkeypatch)
    monkeypatch.setattr(config, "WORKERS", False)
    settings_store.ensure_secret_key()
    ciphertext = settings_store.encrypt("synthetic-encrypted")
    settings_store.set_many({"qbit.password_enc": ciphertext})
    _remove_key()
    root = logging.getLogger()
    old_handlers = list(root.handlers)

    async def start() -> None:
        async with main.lifespan(main.app):
            raise AssertionError("lifespan must not start without a safe key")

    try:
        with pytest.raises(settings_store.SecretKeyError):
            asyncio.run(start())
    finally:
        for handler in list(root.handlers):
            if handler not in old_handlers:
                root.removeHandler(handler)
                handler.close()
    assert not config.SECRET_PATH.exists()
    assert settings_store.get("qbit.password_enc") == ciphertext


def test_preflight_mismatched_valid_key_fails_before_any_db_migration(tmp_path, monkeypatch) -> None:
    _isolate(tmp_path, monkeypatch)
    raw_a = settings_store.ensure_secret_key()
    ciphertext = settings_store.encrypt("synthetic-encrypted")
    settings_store.set_many({"qbit.password_enc": ciphertext})
    with db.session() as conn:
        conn.execute("DELETE FROM settings WHERE key IN ('feed.interval_sec','security.secret_key_initialized')")
    with db.session() as conn:
        conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    before = config.DB_PATH.read_bytes()

    key_b = Fernet.generate_key()
    config.SECRET_PATH.write_bytes(key_b)
    os.chmod(config.SECRET_PATH, 0o600)
    settings_store._fernet_cached = None
    _expect_lifespan_secret_error(monkeypatch)

    assert config.DB_PATH.read_bytes() == before
    assert config.SECRET_PATH.read_bytes() == key_b
    with sqlite3.connect(config.DB_PATH) as conn:
        rows = {r[0]: r[1] for r in conn.execute("SELECT key, value FROM settings").fetchall()}
    assert "feed.interval_sec" not in rows  # init_db() never ran
    assert "security.secret_key_initialized" not in rows
    assert rows["qbit.password_enc"] == json.dumps(ciphertext)
    assert raw_a != key_b


def test_preflight_missing_key_with_ciphertext_stops_before_migration(tmp_path, monkeypatch) -> None:
    data = _isolate_paths(tmp_path, monkeypatch)
    throwaway = Fernet.generate_key()
    token = Fernet(throwaway).encrypt(b"synthetic-secret").decode("ascii")
    _make_minimal_settings_db(config.DB_PATH, {"qbit.password_enc": token})
    before = config.DB_PATH.read_bytes()
    _expect_lifespan_secret_error(monkeypatch)
    assert not config.SECRET_PATH.exists()
    assert config.DB_PATH.read_bytes() == before
    with sqlite3.connect(config.DB_PATH) as conn:
        rows = conn.execute("SELECT key, value FROM settings").fetchall()
    assert rows == [("qbit.password_enc", json.dumps(token))]


def test_preflight_missing_key_with_credentials_stops_before_migration(tmp_path, monkeypatch) -> None:
    _isolate_paths(tmp_path, monkeypatch)
    _make_minimal_settings_db(
        config.DB_PATH,
        {
            "auth.password_hash": auth.hash_password("synthetic-pass", rounds=1000),
            "auth.token": "synthetic-token",
        },
    )
    before = config.DB_PATH.read_bytes()
    _expect_lifespan_secret_error(monkeypatch)
    assert not config.SECRET_PATH.exists()
    assert config.DB_PATH.read_bytes() == before


def test_preflight_bad_permissions_and_format_stop_before_migration(tmp_path, monkeypatch) -> None:
    _isolate_paths(tmp_path, monkeypatch)
    _make_minimal_settings_db(config.DB_PATH, {"feed.interval_sec": 777})
    before = config.DB_PATH.read_bytes()
    valid = Fernet.generate_key()

    config.SECRET_PATH.write_bytes(valid)
    os.chmod(config.SECRET_PATH, 0o644)
    _expect_lifespan_secret_error(monkeypatch)
    assert config.DB_PATH.read_bytes() == before
    assert config.SECRET_PATH.read_bytes() == valid
    assert stat.S_IMODE(config.SECRET_PATH.stat().st_mode) == 0o644

    config.SECRET_PATH.write_bytes(b"not-a-valid-fernet-key")
    os.chmod(config.SECRET_PATH, 0o600)
    _expect_lifespan_secret_error(monkeypatch)
    assert config.DB_PATH.read_bytes() == before
    assert config.SECRET_PATH.read_bytes() == b"not-a-valid-fernet-key"


def test_preflight_fresh_install_and_credentialless_old_db(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(config, "WORKERS", False)
    root = logging.getLogger()
    old_handlers = list(root.handlers)
    try:
        # True fresh install: no DB and no key before lifespan.
        _isolate_paths(tmp_path / "fresh", monkeypatch)
        assert not config.DB_PATH.exists() and not config.SECRET_PATH.exists()
        async def fresh() -> None:
            async with main.lifespan(main.app):
                assert config.SECRET_PATH.exists()
                assert stat.S_IMODE(config.SECRET_PATH.stat().st_mode) == 0o600
                assert config.DB_PATH.exists()
                with db.session() as conn:
                    keys = {r[0] for r in conn.execute("SELECT key FROM settings").fetchall()}
                assert "feed.interval_sec" in keys
                assert "security.secret_key_initialized" in keys
        asyncio.run(fresh())

        # Existing credential-less old DB with only a minimal settings table and
        # an unrelated *_enc marker: no key is generated only after read-only
        # verification confirms there is no known ciphertext/credential state.
        _isolate_paths(tmp_path / "legacy", monkeypatch)
        _make_minimal_settings_db(
            config.DB_PATH,
            {"feed.interval_sec": 777, "custom.unrelated_enc": "not-a-fernet-token"},
        )
        async def legacy() -> None:
            async with main.lifespan(main.app):
                assert config.SECRET_PATH.exists()
                assert stat.S_IMODE(config.SECRET_PATH.stat().st_mode) == 0o600
                with db.session() as conn:
                    row = conn.execute(
                        "SELECT value FROM settings WHERE key='feed.interval_sec'"
                    ).fetchone()
                    marker = conn.execute(
                        "SELECT 1 FROM settings WHERE key='security.secret_key_initialized'"
                    ).fetchone()
                assert json.loads(row["value"]) == 777
                assert marker is not None
        asyncio.run(legacy())
    finally:
        for handler in list(root.handlers):
            if handler not in old_handlers:
                root.removeHandler(handler)
                handler.close()


def test_preflight_validates_only_explicit_fernet_keys(tmp_path, monkeypatch) -> None:
    _isolate(tmp_path, monkeypatch)
    raw_a = settings_store.ensure_secret_key()
    settings_store.set_many({
        "custom.unrelated_enc": "not-a-fernet-token",
        "qbit.password_set": "1",
    })
    assert settings_store.preflight_startup() == raw_a
    ciphertexts = {
        key: settings_store.encrypt(f"synthetic-{key}") for key in settings_store.FERNET_SETTING_KEYS
    }
    settings_store.set_many(ciphertexts)
    assert settings_store.preflight_startup() == raw_a

    key_b = Fernet.generate_key()
    config.SECRET_PATH.write_bytes(key_b)
    os.chmod(config.SECRET_PATH, 0o600)
    settings_store._fernet_cached = None
    with pytest.raises(settings_store.SecretKeyError):
        settings_store.preflight_startup()
    assert config.SECRET_PATH.read_bytes() == key_b
    for key, token in ciphertexts.items():
        assert settings_store.get(key) == token


def test_preflight_thread_concurrency_publishes_one_key_without_db_write(tmp_path, monkeypatch) -> None:
    _isolate_paths(tmp_path, monkeypatch)
    assert not config.DB_PATH.exists() and not config.SECRET_PATH.exists()
    barrier = threading.Barrier(8)

    def worker() -> bytes:
        barrier.wait(timeout=5)
        return settings_store.preflight_startup()

    with ThreadPoolExecutor(max_workers=8) as pool:
        results = list(pool.map(lambda _: worker(), range(8)))
    assert len(set(results)) == 1
    assert config.SECRET_PATH.read_bytes() == results[0]
    assert stat.S_IMODE(config.SECRET_PATH.stat().st_mode) == 0o600
    assert not config.DB_PATH.exists()


def test_backup_same_key_full_restore_passes_preflight(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(config, "WORKERS", False)
    root = logging.getLogger()
    old_handlers = list(root.handlers)
    try:
        source_data = _isolate_paths(tmp_path / "source", monkeypatch)
        source_db = config.DB_PATH
        async def source_start() -> tuple[bytes, str, str]:
            async with main.lifespan(main.app):
                key = config.SECRET_PATH.read_bytes()
                ciphertext = settings_store.encrypt("synthetic-restored-secret")
                settings_store.set_many({"qbit.password_enc": ciphertext})
                cookie = auth.issue_session("admin")
                return key, ciphertext, cookie
        key, ciphertext, cookie = asyncio.run(source_start())

        dest_data = _isolate_paths(tmp_path / "restore", monkeypatch)
        dest_db = config.DB_PATH
        with sqlite3.connect(source_db) as src, sqlite3.connect(dest_db) as dst:
            src.backup(dst)
        config.SECRET_PATH.write_bytes(key)
        os.chmod(config.SECRET_PATH, 0o600)
        settings_store.invalidate()
        settings_store._fernet_cached = None

        async def restored_start() -> None:
            async with main.lifespan(main.app):
                assert config.SECRET_PATH.read_bytes() == key
                assert settings_store.decrypt(ciphertext) == "synthetic-restored-secret"
                assert auth.session_username(cookie) == "admin"
        asyncio.run(restored_start())
        assert dest_data.exists() and source_data.exists()
    finally:
        for handler in list(root.handlers):
            if handler not in old_handlers:
                root.removeHandler(handler)
                handler.close()
