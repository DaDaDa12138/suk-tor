from __future__ import annotations

import asyncio

import httpx
import pytest

from app import auth, db, settings_store
from app.main import app

USER = "admin"
PASS = "adminadmin"
TOKEN = "suk-secret-123"


def call(method: str, path: str, *, cookies: dict | None = None, **kwargs) -> httpx.Response:
    async def run() -> httpx.Response:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(
            transport=transport, base_url="http://test", cookies=cookies
        ) as client:
            return await client.request(method, path, **kwargs)

    return asyncio.run(run())


def login(password: str = PASS, username: str = USER) -> httpx.Response:
    return call("POST", "/api/auth/login", json={"username": username, "password": password})


@pytest.fixture()
def account():
    """每个用例都从「admin/adminadmin、没开固定口令」的干净状态开始。"""
    db.init_db()
    settings_store.set_many(
        {
            "auth.enabled": True,
            "auth.username": USER,
            "auth.password_hash": auth.hash_password(PASS, rounds=1000),
            "auth.session_epoch": 0,
            "auth.token": "",
            "auth.setup_required": False,
        }
    )
    auth.reset_limits()
    yield
    auth.reset_limits()


def test_login_required_by_default(account) -> None:
    assert call("GET", "/api/feed").status_code == 401
    body = call("GET", "/api/feed").json()
    assert body["auth_required"] is True
    # 探活必须免登录，否则容器 HEALTHCHECK 永远不健康
    assert call("GET", "/api/health").status_code == 200
    status = call("GET", "/api/auth").json()
    assert status["required"] is True and status["authenticated"] is False
    assert status["username"] == USER


def test_auth_can_be_switched_off(account) -> None:
    settings_store.set_many({"auth.enabled": False})
    assert call("GET", "/api/feed").status_code == 200
    assert call("GET", "/api/auth").json()["authenticated"] is True


def test_login_sets_session_cookie(account) -> None:
    bad = login("nope")
    assert bad.status_code == 401
    assert "用户名或密码不对" in bad.json()["detail"]

    good = login()
    assert good.status_code == 200
    cookie = good.cookies.get(auth.SESSION_COOKIE)
    assert cookie
    assert call("GET", "/api/feed", cookies={auth.SESSION_COOKIE: cookie}).status_code == 200
    status = call("GET", "/api/auth", cookies={auth.SESSION_COOKIE: cookie}).json()
    assert status["authenticated"] is True and status["user"] == USER


def test_wrong_password_locks_out(account) -> None:
    for _ in range(auth.MAX_FAILS):
        assert login("nope").status_code == 401
    blocked = login()
    assert blocked.status_code == 429
    assert "秒后再试" in blocked.json()["detail"]
    # 换个 IP 不受影响（代理场景下 X-Forwarded-For 才是真实客户端）
    ok = call(
        "POST",
        "/api/auth/login",
        json={"username": USER, "password": PASS},
        headers={"x-forwarded-for": "203.0.113.9"},
    )
    assert ok.status_code == 200


def test_password_change_invalidates_sessions(account) -> None:
    old = login().cookies.get(auth.SESSION_COOKIE)

    wrong = call(
        "POST",
        "/api/auth/password",
        cookies={auth.SESSION_COOKIE: old},
        json={"current_password": "nope", "new_password": "newpass123"},
    )
    assert wrong.status_code == 400

    changed = call(
        "POST",
        "/api/auth/password",
        cookies={auth.SESSION_COOKIE: old},
        json={"current_password": PASS, "new_password": "newpass123"},
    )
    assert changed.status_code == 200 and changed.json()["relogin"] is True

    # 改密后旧 cookie 立刻失效
    assert call("GET", "/api/feed", cookies={auth.SESSION_COOKIE: old}).status_code == 401
    assert login(PASS).status_code == 401
    fresh = login("newpass123").cookies.get(auth.SESSION_COOKIE)
    assert call("GET", "/api/feed", cookies={auth.SESSION_COOKIE: fresh}).status_code == 200


def test_short_password_rejected(account) -> None:
    cookie = login().cookies.get(auth.SESSION_COOKIE)
    response = call(
        "POST",
        "/api/auth/password",
        cookies={auth.SESSION_COOKIE: cookie},
        json={"current_password": PASS, "new_password": "123"},
    )
    assert response.status_code == 400
    assert "至少 6 位" in response.json()["detail"]


def test_fixed_token_still_works_for_scripts(account) -> None:
    settings_store.set_many({"auth.token": TOKEN})
    assert call("GET", "/api/feed").status_code == 401
    assert call("GET", "/api/feed", headers={"x-suk-token": TOKEN}).status_code == 200
    assert call("GET", "/api/feed", headers={"authorization": f"Bearer {TOKEN}"}).status_code == 200
    # 查询参数里的口令会进访问日志/Referer，必须拒绝
    rejected = call("GET", "/api/feed", params={"token": TOKEN})
    assert rejected.status_code == 401
    assert rejected.json()["auth_required"] is True


def test_settings_never_leak_password(account) -> None:
    cookie = login().cookies.get(auth.SESSION_COOKIE)
    data = call("GET", "/api/settings", cookies={auth.SESSION_COOKIE: cookie}).json()["settings"]
    assert "auth.password_hash" not in data
    assert data["auth.password_set"] is True
    assert data["auth.username"] == USER


def test_session_token_cannot_be_forged(account) -> None:
    cookie = login().cookies.get(auth.SESSION_COOKIE)
    body, _, _sig = cookie.partition(".")
    assert call("GET", "/api/feed", cookies={auth.SESSION_COOKIE: f"{body}.deadbeef"}).status_code == 401


def _call_from(host: str, method: str, path: str, **kwargs) -> httpx.Response:
    async def run() -> httpx.Response:
        transport = httpx.ASGITransport(app=app, client=(host, 4321))
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as c:
            return await c.request(method, path, **kwargs)

    return asyncio.run(run())


def _cookie_secure(res: httpx.Response) -> bool:
    for value in res.headers.get_list("set-cookie"):
        if value.startswith(f"{auth.SESSION_COOKIE}="):
            return "secure" in value.lower()
    return False


def test_cookie_secure_behind_trusted_proxy(account) -> None:
    res = _call_from(
        "127.0.0.1",
        "POST",
        "/api/auth/login",
        json={"username": USER, "password": PASS},
        headers={"x-forwarded-proto": "https"},
    )
    assert res.status_code == 200
    assert _cookie_secure(res) is True


def test_cookie_not_secure_for_untrusted_peer(account) -> None:
    res = _call_from(
        "8.8.8.8",
        "POST",
        "/api/auth/login",
        json={"username": USER, "password": PASS},
        headers={"x-forwarded-proto": "https"},
    )
    assert res.status_code == 200
    assert _cookie_secure(res) is False


def test_forwarded_for_ignored_from_untrusted_peer(account) -> None:
    auth.reset_limits()
    for i in range(auth.MAX_FAILS):
        res = _call_from(
            "8.8.8.8",
            "POST",
            "/api/auth/login",
            json={"username": USER, "password": "bad"},
            headers={"x-forwarded-for": f"10.0.0.{i}"},
        )
        assert res.status_code == 401
    locked = _call_from(
        "8.8.8.8",
        "POST",
        "/api/auth/login",
        json={"username": USER, "password": PASS},
        headers={"x-forwarded-for": "10.0.0.99"},
    )
    assert locked.status_code == 429


def _delete_auth_settings() -> None:
    with db.session() as conn:
        conn.execute("DELETE FROM settings WHERE key LIKE 'auth.%'")
    settings_store.invalidate()


def _set_legacy_account(username: str, password: str, epoch: int = 3) -> None:
    """模拟升级前的老库：没有 auth.setup_required 这一项。"""
    with db.session() as conn:
        conn.execute("DELETE FROM settings WHERE key LIKE 'auth.%'")
    settings_store.invalidate()
    settings_store.set_many(
        {
            "auth.enabled": True,
            "auth.username": username,
            "auth.password_hash": auth.hash_password(password, rounds=1000),
            "auth.session_epoch": epoch,
            "auth.token": "",
        }
    )


def test_fresh_install_requires_setup_without_logging_password(account, caplog) -> None:
    import logging

    caplog.set_level(logging.WARNING)
    _delete_auth_settings()
    auth.ensure_defaults()

    data = settings_store.get_all()
    assert data["auth.username"] == auth.DEFAULT_USERNAME
    assert auth.verify_password(PASS, data["auth.password_hash"])
    assert data["auth.setup_required"] is True
    assert auth.setup_required() is True
    assert PASS not in caplog.text


def test_legacy_changed_password_is_not_forced(account) -> None:
    _set_legacy_account("owner", "strongpass123", epoch=7)
    auth.ensure_defaults()

    data = settings_store.get_all()
    assert data["auth.username"] == "owner"
    assert auth.verify_password("strongpass123", data["auth.password_hash"])
    assert data["auth.setup_required"] is False
    assert auth.setup_required() is False

    good = login("strongpass123", "owner")
    assert good.status_code == 200 and good.json()["setup_required"] is False
    cookie = good.cookies.get(auth.SESSION_COOKIE)
    assert call("GET", "/api/feed", cookies={auth.SESSION_COOKIE: cookie}).status_code == 200


def test_legacy_default_password_is_forced(account) -> None:
    _set_legacy_account(USER, PASS, epoch=1)
    auth.ensure_defaults()

    data = settings_store.get_all()
    assert data["auth.setup_required"] is True
    assert login().json()["setup_required"] is True


def test_setup_flag_is_persistent_and_idempotent(account) -> None:
    _delete_auth_settings()
    auth.ensure_defaults()
    auth.ensure_defaults()
    assert settings_store.get("auth.setup_required") is True

    # 显式写成 False 后重启不被默认密码重新触发
    settings_store.set_many({"auth.setup_required": False})
    auth.ensure_defaults()
    assert settings_store.get("auth.setup_required") is False

    # 哈希缺失时即使标记为 False 也必须强制设置
    settings_store.set_many({"auth.password_hash": "", "auth.setup_required": False})
    auth.ensure_defaults()
    assert settings_store.get("auth.setup_required") is True
    assert auth.verify_password(PASS, settings_store.get("auth.password_hash"))


def test_setup_flag_survives_backup_restore(account) -> None:
    _delete_auth_settings()
    auth.ensure_defaults()
    with db.session() as conn:
        backup = [
            (row["key"], row["value"])
            for row in conn.execute("SELECT key, value FROM settings WHERE key LIKE 'auth.%'")
        ]

    cookie = login().cookies.get(auth.SESSION_COOKIE)
    done = call(
        "POST",
        "/api/auth/setup",
        cookies={auth.SESSION_COOKIE: cookie},
        json={"username": "owner", "new_password": "newpass123"},
    )
    assert done.status_code == 200

    # 用「首次启动后」的备份恢复：仍然要求完成设置
    with db.session() as conn:
        conn.execute("DELETE FROM settings WHERE key LIKE 'auth.%'")
        conn.executemany(
            "INSERT INTO settings(key, value, updated_at) VALUES (?, ?, CURRENT_TIMESTAMP)",
            backup,
        )
    settings_store.invalidate()
    auth.ensure_defaults()
    assert settings_store.get("auth.setup_required") is True
    assert auth.verify_password(PASS, settings_store.get("auth.password_hash"))


def _enable_setup_required() -> None:
    settings_store.set_many({"auth.setup_required": True})


def test_setup_blocks_business_api_until_completed(account) -> None:
    _enable_setup_required()
    good = login()
    assert good.status_code == 200 and good.json()["setup_required"] is True
    cookie = good.cookies.get(auth.SESSION_COOKIE)
    jars = {auth.SESSION_COOKIE: cookie}

    blocked = call("GET", "/api/feed", cookies=jars)
    assert blocked.status_code == 403
    assert blocked.json()["setup_required"] is True
    assert call("GET", "/api/settings", cookies=jars).status_code == 403
    assert call(
        "POST",
        "/api/auth/password",
        cookies=jars,
        json={"current_password": PASS, "new_password": "newpass123"},
    ).status_code == 403

    boot = call("GET", "/api/bootstrap", cookies=jars)
    assert boot.status_code == 200
    assert boot.json()["settings"] == {}
    assert boot.json()["auth"]["setup_required"] is True

    status = call("GET", "/api/auth", cookies=jars).json()
    assert status["authenticated"] is True and status["setup_required"] is True

    # 固定口令可以登录态探测，但同样过不了设置闸门
    settings_store.set_many({"auth.token": TOKEN})
    assert call("GET", "/api/feed", headers={"x-suk-token": TOKEN}).status_code == 403


def test_setup_requires_session_cookie_not_fixed_token(account) -> None:
    _enable_setup_required()
    settings_store.set_many({"auth.token": TOKEN})
    res = call(
        "POST",
        "/api/auth/setup",
        headers={"x-suk-token": TOKEN},
        json={"username": "owner", "new_password": "newpass123"},
    )
    assert res.status_code == 401


def test_setup_validates_input(account) -> None:
    _enable_setup_required()
    cookie = login().cookies.get(auth.SESSION_COOKIE)
    jars = {auth.SESSION_COOKIE: cookie}
    bad_bodies = [
        ({"username": "", "new_password": "newpass123"}, "请填写新用户名"),
        ({"username": "x" * 65, "new_password": "newpass123"}, "最多 64"),
        ({"username": "admin", "new_password": "newpass123"}, "默认的 admin"),
        ({"username": "owner", "new_password": "123"}, "至少 6 位"),
        ({"username": "owner", "new_password": PASS}, "默认密码"),
        ({"username": "ownername", "new_password": "ownername"}, "不能和用户名相同"),
    ]
    for body, expected in bad_bodies:
        res = call("POST", "/api/auth/setup", cookies=jars, json=body)
        assert res.status_code == 400, body
        assert expected in res.json()["detail"]
    # 校验失败不能改变状态
    assert auth.setup_required() is True
    assert settings_store.get("auth.username") == USER


def test_setup_success_rotates_credentials_and_sessions(account) -> None:
    _enable_setup_required()
    old_cookie = login().cookies.get(auth.SESSION_COOKIE)
    res = call(
        "POST",
        "/api/auth/setup",
        cookies={auth.SESSION_COOKIE: old_cookie},
        json={"username": "owner", "new_password": "newpass123"},
    )
    assert res.status_code == 200
    body = res.json()
    assert body == {"ok": True, "username": "owner", "setup_required": False}
    new_cookie = res.cookies.get(auth.SESSION_COOKIE)
    assert new_cookie and new_cookie != old_cookie

    assert auth.setup_required() is False
    assert settings_store.get("auth.session_epoch") == 1
    assert call("GET", "/api/feed", cookies={auth.SESSION_COOKIE: new_cookie}).status_code == 200
    assert call("GET", "/api/feed", cookies={auth.SESSION_COOKIE: old_cookie}).status_code == 401

    assert login().status_code == 401
    fresh = login("newpass123", "owner")
    assert fresh.status_code == 200 and fresh.json()["setup_required"] is False
    status = call("GET", "/api/auth", cookies={auth.SESSION_COOKIE: new_cookie}).json()
    assert status["username"] == "owner" and status["setup_required"] is False

    again = call(
        "POST",
        "/api/auth/setup",
        cookies={auth.SESSION_COOKIE: new_cookie},
        json={"username": "other", "new_password": "otherpass123"},
    )
    assert again.status_code == 409


def test_disabled_auth_ignores_setup_required(account) -> None:
    _enable_setup_required()
    settings_store.set_many({"auth.enabled": False})
    status = call("GET", "/api/auth").json()
    assert status["required"] is False
    assert status["authenticated"] is True
    assert status["setup_required"] is False
    assert call("GET", "/api/feed").status_code == 200
