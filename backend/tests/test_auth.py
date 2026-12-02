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
    assert call("GET", "/api/feed", params={"token": TOKEN}).status_code == 200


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
