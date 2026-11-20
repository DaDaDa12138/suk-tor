import asyncio


async def _noop(*a, **kw):
    return None
import json

import httpx
import pytest
import respx

from app import db, javdb_auth, settings_store, sources


LOGIN_HTML = '<html><head><meta name="csrf-token" content="tok123" /></head></html>'


@pytest.fixture(autouse=True)
def _fresh(tmp_path, monkeypatch):
    db.init_db()
    with db.session() as conn:
        conn.execute("DELETE FROM sources")
        conn.execute("DELETE FROM settings")
    settings_store.set_many({"auth.enabled": False})
    javdb_auth.LAST.update({"at": 0, "ok": False, "error": "", "attempts": 0})
    monkeypatch.setattr(javdb_auth, "_solve", lambda raw: "abcde")
    yield


def test_login_retries_captcha_then_succeeds():
    calls = {"n": 0}

    def signin(request):
        calls["n"] += 1
        if calls["n"] == 1:
            return httpx.Response(422, json={"ok": False, "errors": {"captcha": "驗證碼錯誤"}})
        return httpx.Response(
            200,
            json={"ok": True, "redirect_to": "/"},
            headers={"set-cookie": "_jdb_session=sess-token; Path=/"},
        )

    with respx.mock(assert_all_called=False) as mock:
        mock.get("https://javdb.com/login").mock(return_value=httpx.Response(200, text=LOGIN_HTML))
        mock.get("https://javdb.com/rucaptcha/").mock(return_value=httpx.Response(200, content=b"gif"))
        mock.post("https://javdb.com/auth/signin").mock(side_effect=signin)
        cookie = asyncio.run(javdb_auth.login("someone", "pw"))
    assert "_jdb_session=sess-token" in cookie
    assert calls["n"] == 2


def test_login_reports_bad_credentials():
    with respx.mock(assert_all_called=False) as mock:
        mock.get("https://javdb.com/login").mock(return_value=httpx.Response(200, text=LOGIN_HTML))
        mock.get("https://javdb.com/rucaptcha/").mock(return_value=httpx.Response(200, content=b"gif"))
        mock.post("https://javdb.com/auth/signin").mock(
            return_value=httpx.Response(422, json={"ok": False, "errors": {"base": "帳號或密碼錯誤"}})
        )
        with pytest.raises(javdb_auth.JavdbAuthError) as exc:
            asyncio.run(javdb_auth.login("someone", "bad"))
    assert "帳號或密碼錯誤" in str(exc.value)


def test_check_rejects_anonymous_page():
    with respx.mock(assert_all_called=False) as mock:
        mock.get("https://javdb.com/uncensored").mock(
            return_value=httpx.Response(200, text="<html>login</html>")
        )
        out = asyncio.run(javdb_auth.check("_jdb_session=x"))
    assert out["ok"] is False


def test_save_login_stores_cookie_and_clears_source_copy(monkeypatch):
    # 老版本把 Cookie 复制进源里；全局 Cookie 续期后源里那份旧 Cookie 会优先 → 抓到 0 条
    row = sources.save_source(
        {
            "name": "JD",
            "kind": "javdb",
            "url": "javdb://default",
            "params": {"scope": "censored", "cookie": "_jdb_session=old"},
        }
    )

    async def fake_login(username, password, **kwargs):
        return "_jdb_session=abc; other=1"

    monkeypatch.setattr(javdb_auth, "login", fake_login)
    out = asyncio.run(javdb_auth.save_login("someone", "pw"))
    assert out["ok"] is True and out["sources_updated"] == 1
    again = sources.get_source(row["id"])
    assert "cookie" not in again["params"]
    assert again["params"]["scope"] == "censored"
    assert javdb_auth.stored_cookie() == "_jdb_session=abc; other=1"
    assert javdb_auth.stored_password() == "pw"


def test_ensure_reuses_fresh_cookie(monkeypatch):
    monkeypatch.setattr(javdb_auth, "stored_cookie", lambda: "_jdb_session=x")
    monkeypatch.setattr(javdb_auth.time, "time", lambda: 1000)
    settings_store.set_many({"javdb.cookie_at": "900"})
    out = asyncio.run(javdb_auth.ensure())
    assert out["action"] == "reuse"


def test_login_endpoint_surfaces_error(monkeypatch):
    from app.main import app
    from tests.test_api import call  # 复用 ASGI 调用工具

    async def boom(username, password):
        raise javdb_auth.JavdbAuthError("帳號或密碼錯誤")

    monkeypatch.setattr(javdb_auth, "save_login", boom)
    resp = call("POST", "/api/javdb/login", json={"username": "a", "password": "b"})
    assert resp.status_code == 400
    assert "帳號" in resp.json()["detail"]


def test_status_endpoint_shape(monkeypatch):
    from tests.test_api import call

    resp = call("GET", "/api/javdb")
    body = resp.json()
    assert set(body) >= {"username", "cookie_set", "cookie_at", "last", "ocr_ready"}


def test_ban_message_marks_account_and_stops_retry(monkeypatch):
    """站点回「帳號已被禁用」：记 banned_at，ensure() 不再往站点打请求。"""
    import time as _time

    from app import settings_store

    db.init_db()
    settings_store.set_many({"javdb.banned_at": "0", "javdb.username": "banned-user"})

    calls = []

    class Resp:
        status_code = 422
        text = ""

        def json(self):
            return {"ok": False, "errors": {"base": "User has been baned"}}

    class Client:
        cookies = {}

        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return False

        async def get(self, url, **kw):
            calls.append(url)

            class Page:
                text = '<meta name="csrf-token" content="tok">'
                content = b""

            return Page()

        async def post(self, *a, **kw):
            return Resp()

    monkeypatch.setattr(javdb_auth.httpx, "AsyncClient", lambda **kw: Client())
    monkeypatch.setattr(javdb_auth, "_solve", lambda raw: "ABCDE")
    monkeypatch.setattr(javdb_auth.asyncio, "sleep", _noop)

    with pytest.raises(javdb_auth.JavdbAuthError):
        asyncio.run(javdb_auth.login("banned-user", "pw", attempts=1))

    assert javdb_auth.is_banned()
    assert int(settings_store.get("javdb.banned_at") or 0) > 0

    calls.clear()
    out = asyncio.run(javdb_auth.ensure(force=True))
    assert out["action"] == "banned"
    assert calls == []          # 一个请求都没发
    assert _time.time() > 0
