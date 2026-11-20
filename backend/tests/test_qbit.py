import asyncio

import httpx
import pytest
import respx

from app import qbit
from app.qbit import QbitAuthError, QbitClient, QbitError

BASE = "http://127.0.0.1:8080"


def run(coro):
    return asyncio.run(coro)


@respx.mock
def test_login_failure_is_reported():
    respx.post(f"{BASE}/api/v2/auth/login").mock(
        return_value=httpx.Response(200, text="Fails.")
    )
    client = QbitClient(BASE, "admin", "wrong")

    async def go():
        try:
            await client.version()
        finally:
            await client.close()

    try:
        run(go())
    except QbitAuthError as exc:
        assert "密码错误" in str(exc)
    else:  # pragma: no cover
        raise AssertionError("expected QbitAuthError")


@respx.mock
def test_add_uses_stopped_flag_on_webapi_2_11():
    respx.post(f"{BASE}/api/v2/auth/login").mock(return_value=httpx.Response(200, text="Ok."))
    respx.get(f"{BASE}/api/v2/app/webapiVersion").mock(
        return_value=httpx.Response(200, text="2.11.4")
    )
    respx.get(f"{BASE}/api/v2/torrents/categories").mock(
        return_value=httpx.Response(200, json={})
    )
    respx.post(f"{BASE}/api/v2/torrents/createCategory").mock(
        return_value=httpx.Response(200, text="")
    )
    add = respx.post(f"{BASE}/api/v2/torrents/add").mock(
        return_value=httpx.Response(200, text="Ok.")
    )

    client = QbitClient(BASE, "admin", "secret")

    async def go():
        try:
            await client.ensure_category("suk", "/downloads")
            await client.add("magnet:?xt=urn:btih:" + "a" * 40, category="suk",
                            savepath="/downloads", start_paused=True)
        finally:
            await client.close()

    run(go())
    payload = add.calls[0].request.content.decode()
    assert "stopped=true" in payload
    assert "paused=" not in payload
    assert "category=suk" in payload


@respx.mock
def test_add_fails_body_raises():
    respx.post(f"{BASE}/api/v2/auth/login").mock(return_value=httpx.Response(200, text="Ok."))
    respx.get(f"{BASE}/api/v2/app/webapiVersion").mock(
        return_value=httpx.Response(200, text="2.8.3")
    )
    respx.post(f"{BASE}/api/v2/torrents/add").mock(return_value=httpx.Response(200, text="Fails."))
    client = QbitClient(BASE, "admin", "secret")

    async def go():
        try:
            await client.add("not-a-magnet")
        finally:
            await client.close()

    try:
        run(go())
    except QbitError as exc:
        assert "拒绝添加" in str(exc)
    else:  # pragma: no cover
        raise AssertionError("expected QbitError")


@respx.mock
def test_login_accepts_204_with_session_cookie():
    """qBittorrent 5.3 behind Caddy answers 204 + Set-Cookie instead of 200 Ok."""
    respx.post(f"{BASE}/api/v2/auth/login").mock(
        return_value=httpx.Response(
            204, headers={"set-cookie": "QBT_SID_8080=abc; HttpOnly; path=/"}
        )
    )
    respx.get(f"{BASE}/api/v2/app/version").mock(return_value=httpx.Response(200, text="v5.3.0"))
    client = QbitClient(BASE, "admin", "secret")

    async def go():
        try:
            return await client.version()
        finally:
            await client.close()

    assert run(go()) == "v5.3.0"


@respx.mock
def test_login_401_is_auth_error():
    respx.post(f"{BASE}/api/v2/auth/login").mock(return_value=httpx.Response(401, text="Forbidden"))
    client = QbitClient(BASE, "admin", "bad")

    async def go():
        try:
            await client.version()
        finally:
            await client.close()

    try:
        run(go())
    except QbitAuthError as exc:
        assert "用户名或密码错误" in str(exc)
    else:  # pragma: no cover
        raise AssertionError("expected QbitAuthError")


@respx.mock
def test_add_accepts_5_3_json_response():
    respx.post(f"{BASE}/api/v2/auth/login").mock(return_value=httpx.Response(204))
    respx.get(f"{BASE}/api/v2/app/webapiVersion").mock(
        return_value=httpx.Response(200, text="2.16.2")
    )
    add = respx.post(f"{BASE}/api/v2/torrents/add").mock(
        return_value=httpx.Response(
            200,
            json={
                "added_torrent_ids": ["a" * 40],
                "failure_count": 0,
                "pending_count": 0,
                "success_count": 1,
            },
        )
    )
    client = QbitClient(BASE, "admin", "secret")

    async def go():
        try:
            return await client.add("magnet:?xt=urn:btih:" + "a" * 40)
        finally:
            await client.close()

    assert run(go()) is True
    assert "stopped=false" in add.calls[0].request.content.decode()


@respx.mock
def test_add_409_means_already_present():
    respx.post(f"{BASE}/api/v2/auth/login").mock(return_value=httpx.Response(204))
    respx.get(f"{BASE}/api/v2/app/webapiVersion").mock(
        return_value=httpx.Response(200, text="2.16.2")
    )
    respx.post(f"{BASE}/api/v2/torrents/add").mock(
        return_value=httpx.Response(409, text="Conflict")
    )
    client = QbitClient(BASE, "admin", "secret")

    async def go():
        try:
            return await client.add("magnet:?xt=urn:btih:" + "b" * 40)
        finally:
            await client.close()

    assert run(go()) is False


@respx.mock
def test_base_url_with_path_prefix_is_preserved():
    respx.post("http://127.0.0.1:8080/qbt/api/v2/auth/login").mock(
        return_value=httpx.Response(200, text="Ok.")
    )
    route = respx.get("http://127.0.0.1:8080/qbt/api/v2/app/version").mock(
        return_value=httpx.Response(200, text="v5.1.0")
    )
    client = QbitClient("http://127.0.0.1:8080/qbt/", "admin", "secret")

    async def go():
        try:
            return await client.version()
        finally:
            await client.close()

    assert run(go()) == "v5.1.0"
    assert route.called


# ---- hashes 参数：字符串不能被按字符 join -------------------------------

HASH = "b4ba957e128d0a6e459a9b25fc511cadd5774613"


@pytest.mark.asyncio
async def test_delete_accepts_single_hash_string(monkeypatch) -> None:
    async def no_login(self):
        return None

    monkeypatch.setattr(qbit.QbitClient, "login", no_login)
    client = qbit.QbitClient("http://127.0.0.1:8080", "admin", "x")
    with respx.mock(assert_all_called=False) as mock:
        route = mock.post("http://127.0.0.1:8080/api/v2/torrents/delete").mock(
            return_value=httpx.Response(200)
        )
        await client.delete(HASH, delete_files=True)
        await client.close()
    body = route.calls[0].request.content.decode()
    assert f"hashes={HASH}" in body
    assert "deleteFiles=true" in body


@pytest.mark.asyncio
async def test_stop_and_start_accept_list(monkeypatch) -> None:
    async def no_login(self):
        return None

    monkeypatch.setattr(qbit.QbitClient, "login", no_login)
    client = qbit.QbitClient("http://127.0.0.1:8080", "admin", "x")
    with respx.mock(assert_all_called=False) as mock:
        stop = mock.post("http://127.0.0.1:8080/api/v2/torrents/stop").mock(
            return_value=httpx.Response(200)
        )
        start = mock.post("http://127.0.0.1:8080/api/v2/torrents/start").mock(
            return_value=httpx.Response(200)
        )
        await client.stop([HASH, "a" * 40])
        await client.start(HASH)
        await client.close()
    assert f"hashes={HASH}%7C{'a' * 40}" in stop.calls[0].request.content.decode()
    assert f"hashes={HASH}" in start.calls[0].request.content.decode()


@pytest.mark.asyncio
async def test_info_without_params_lists_everything(monkeypatch) -> None:
    """无参数 = 全部任务。早先返回 [] 会让人误判"服务器上什么都没有"。"""
    async def no_login(self):
        return None

    monkeypatch.setattr(qbit.QbitClient, "login", no_login)
    client = qbit.QbitClient("http://127.0.0.1:8080", "admin", "x")
    with respx.mock(assert_all_called=False) as mock:
        route = mock.get("http://127.0.0.1:8080/api/v2/torrents/info").mock(
            return_value=httpx.Response(200, json=[{"hash": HASH, "state": "stoppedDL"}])
        )
        rows = await client.info()
        await client.close()
    assert rows == [{"hash": HASH, "state": "stoppedDL"}]
    assert route.calls[0].request.url.query == b""


@respx.mock
def test_api_key_skips_login_and_sends_bearer():
    login = respx.post(f"{BASE}/api/v2/auth/login").mock(
        return_value=httpx.Response(200, text="Ok.")
    )
    version = respx.get(f"{BASE}/api/v2/app/version").mock(
        return_value=httpx.Response(200, text="v5.3.0")
    )
    client = QbitClient(BASE, api_key="qbt_test_key")

    async def go():
        try:
            return await client.version()
        finally:
            await client.close()

    assert run(go()) == "v5.3.0"
    assert login.call_count == 0, "有 API key 时不该再走登录"
    assert version.calls[0].request.headers["authorization"] == "Bearer qbt_test_key"
    assert client.auth_mode == "api_key"


@respx.mock
def test_bad_api_key_reports_rotation_hint():
    respx.get(f"{BASE}/api/v2/app/version").mock(return_value=httpx.Response(403, text=""))
    client = QbitClient(BASE, api_key="qbt_expired")

    async def go():
        try:
            await client.version()
        finally:
            await client.close()

    with pytest.raises(QbitAuthError) as excinfo:
        run(go())
    assert "密钥" in str(excinfo.value)


@respx.mock
def test_probe_reports_auth_mode(monkeypatch):
    from app import settings_store

    monkeypatch.setattr(settings_store, "qbit_credentials", lambda: (BASE, "admin", ""))
    monkeypatch.setattr(settings_store, "qbit_api_key", lambda: "qbt_key")
    respx.get(f"{BASE}/api/v2/app/version").mock(return_value=httpx.Response(200, text="v5.3.0"))
    respx.get(f"{BASE}/api/v2/app/webapiVersion").mock(
        return_value=httpx.Response(200, text="2.16.2")
    )
    respx.get(f"{BASE}/api/v2/sync/maindata").mock(
        return_value=httpx.Response(200, json={"server_state": {"free_space_on_disk": 1}})
    )
    result = run(qbit.probe())
    assert result["ok"] is True and result["auth"] == "api_key"
