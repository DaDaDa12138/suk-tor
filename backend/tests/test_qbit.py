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

@pytest.mark.asyncio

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


@respx.mock
def test_allowlist_only_submit_payload_and_no_remote_config():
    login = respx.post(f"{BASE}/api/v2/auth/login").mock(return_value=httpx.Response(200, text="Ok."))
    respx.get(f"{BASE}/api/v2/app/webapiVersion").mock(return_value=httpx.Response(200, text="2.16.2"))
    cats = respx.get(f"{BASE}/api/v2/torrents/categories").mock(
        return_value=httpx.Response(200, json={"suk": {"name": "suk", "savePath": ""}})
    )
    add = respx.post(f"{BASE}/api/v2/torrents/add").mock(return_value=httpx.Response(200, text="Ok."))
    client = QbitClient(BASE, "admin", "secret")

    async def go():
        try:
            await client.add("magnet:?xt=urn:btih:" + "a" * 40, category="suk", savepath="/downloads")
        finally:
            await client.close()

    run(go())
    body = add.calls[0].request.content.decode()
    assert "category=suk" in body and "savepath=%2Fdownloads" in body
    for banned in ("stopped", "paused", "autoTMM", "sequentialDownload", "firstLastPiecePrio", "tags", "priority", "filePrio"):
        assert banned not in body
    assert cats.called
    paths = [str(call.request.url.path) for call in respx.calls]
    assert not any(("createCategory" in p or "setPreferences" in p) for p in paths)


@respx.mock
def test_add_rejects_missing_remote_category_without_creating_it():
    respx.post(f"{BASE}/api/v2/auth/login").mock(return_value=httpx.Response(200, text="Ok."))
    respx.get(f"{BASE}/api/v2/app/webapiVersion").mock(return_value=httpx.Response(200, text="2.16.2"))
    respx.get(f"{BASE}/api/v2/torrents/categories").mock(return_value=httpx.Response(200, json={}))
    add = respx.post(f"{BASE}/api/v2/torrents/add").mock(return_value=httpx.Response(200, text="Ok."))
    client = QbitClient(BASE, "admin", "secret")

    async def go():
        try:
            await client.add("magnet:?xt=urn:btih:" + "a" * 40, category="missing")
        finally:
            await client.close()

    with pytest.raises(QbitError) as exc:
        run(go())
    assert "不存在" in str(exc.value)
    assert not add.called


@respx.mock
def test_unknown_control_method_fails_closed_before_network():
    respx.post(f"{BASE}/api/v2/auth/login").mock(return_value=httpx.Response(200, text="Ok."))
    respx.get(f"{BASE}/api/v2/app/webapiVersion").mock(return_value=httpx.Response(200, text="2.16.2"))
    delete = respx.post(f"{BASE}/api/v2/torrents/delete").mock(return_value=httpx.Response(200))
    client = QbitClient(BASE, "admin", "secret")

    async def go():
        try:
            await client._request("POST", "/api/v2/torrents/delete", data={"hashes": "x"})
        finally:
            await client.close()

    with pytest.raises(QbitError) as exc:
        run(go())
    assert "白名单" in str(exc.value)
    assert not delete.called


@pytest.mark.asyncio
@pytest.mark.parametrize("second_status", [401, 403])
async def test_get_relogin_second_auth_rejection_is_auth_error(second_status) -> None:
    with respx.mock(assert_all_called=False) as mock:
        login = mock.post(f"{BASE}/api/v2/auth/login").mock(
            return_value=httpx.Response(200, text="Ok.")
        )
        info = mock.get(f"{BASE}/api/v2/torrents/info").mock(
            side_effect=[
                httpx.Response(401, text="synthetic"),
                httpx.Response(second_status, text="synthetic"),
            ]
        )
        client = QbitClient(BASE, "admin", "secret")
        try:
            with pytest.raises(QbitAuthError):
                await client.info(hashes=[HASH])
        finally:
            await client.close()
    assert login.call_count == 2
    assert info.call_count == 2


@pytest.mark.asyncio
@pytest.mark.parametrize("error_type", [httpx.ConnectError, httpx.ReadTimeout, httpx.ConnectTimeout])
async def test_get_relogin_second_transport_error_preserves_httpx_type(error_type) -> None:
    with respx.mock(assert_all_called=False) as mock:
        login = mock.post(f"{BASE}/api/v2/auth/login").mock(
            return_value=httpx.Response(200, text="Ok.")
        )
        info = mock.get(f"{BASE}/api/v2/torrents/info").mock(
            side_effect=[
                httpx.Response(401, text="synthetic"),
                error_type("synthetic"),
            ]
        )
        client = QbitClient(BASE, "admin", "secret")
        try:
            with pytest.raises(error_type) as excinfo:
                await client.info(hashes=[HASH])
        finally:
            await client.close()
    assert not isinstance(excinfo.value, QbitError)
    assert login.call_count == 2
    assert info.call_count == 2


@pytest.mark.asyncio
@pytest.mark.parametrize("error_type", [httpx.ConnectError, httpx.ReadTimeout])
async def test_first_get_transport_error_still_wrapped_as_qbit_error(error_type) -> None:
    with respx.mock(assert_all_called=False) as mock:
        login = mock.post(f"{BASE}/api/v2/auth/login").mock(
            return_value=httpx.Response(200, text="Ok.")
        )
        info = mock.get(f"{BASE}/api/v2/torrents/info").mock(
            side_effect=error_type("synthetic")
        )
        client = QbitClient(BASE, "admin", "secret")
        try:
            with pytest.raises(QbitError):
                await client.info(hashes=[HASH])
        finally:
            await client.close()
    assert login.call_count == 1
    assert info.call_count == 1


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "second_login",
    [
        httpx.Response(401, text="synthetic"),
        httpx.Response(403, text="synthetic"),
        httpx.Response(429, text="synthetic"),
        httpx.Response(200, text="Fails."),
        httpx.Response(200, text="synthetic-non-ok"),
    ],
)
async def test_relogin_failure_auth_errors_stay_qbit_auth_error(second_login) -> None:
    with respx.mock(assert_all_called=False) as mock:
        login = mock.post(f"{BASE}/api/v2/auth/login").mock(
            side_effect=[httpx.Response(200, text="Ok."), second_login]
        )
        info = mock.get(f"{BASE}/api/v2/torrents/info").mock(
            side_effect=[httpx.Response(401, text="synthetic")]
        )
        client = QbitClient(BASE, "admin", "secret")
        try:
            with pytest.raises(QbitAuthError):
                await client.info(hashes=[HASH])
        finally:
            await client.close()
    assert login.call_count == 2
    assert info.call_count == 1


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "second_login",
    [httpx.Response(500, text="synthetic"), httpx.ConnectError("synthetic")],
)
async def test_relogin_failure_transport_and_http_errors_stay_qbit_error(second_login) -> None:
    with respx.mock(assert_all_called=False) as mock:
        login = mock.post(f"{BASE}/api/v2/auth/login").mock(
            side_effect=[httpx.Response(200, text="Ok."), second_login]
        )
        info = mock.get(f"{BASE}/api/v2/torrents/info").mock(
            side_effect=[httpx.Response(401, text="synthetic")]
        )
        client = QbitClient(BASE, "admin", "secret")
        try:
            with pytest.raises(QbitError):
                await client.info(hashes=[HASH])
        finally:
            await client.close()
    assert login.call_count == 2
    assert info.call_count == 1


@pytest.mark.asyncio
async def test_get_relogin_success_still_returns_rows() -> None:
    with respx.mock(assert_all_called=False) as mock:
        login = mock.post(f"{BASE}/api/v2/auth/login").mock(
            return_value=httpx.Response(200, text="Ok.")
        )
        info = mock.get(f"{BASE}/api/v2/torrents/info").mock(
            side_effect=[
                httpx.Response(401, text="synthetic"),
                httpx.Response(200, json=[{"hash": HASH, "progress": 1.0}]),
            ]
        )
        client = QbitClient(BASE, "admin", "secret")
        try:
            rows = await client.info(hashes=[HASH])
        finally:
            await client.close()
    assert rows == [{"hash": HASH, "progress": 1.0}]
    assert login.call_count == 2
    assert info.call_count == 2


class _FormattingBoomError(httpx.ConnectError):
    def __init__(self, message: str, conversion_error: type[BaseException]) -> None:
        super().__init__(message)
        self.sentinel = message
        self.conversion_error = conversion_error
        self.str_calls = 0
        self.repr_calls = 0
        self.format_calls = 0

    def __str__(self) -> str:
        self.str_calls += 1
        raise self.conversion_error(self.sentinel)

    def __repr__(self) -> str:
        self.repr_calls += 1
        raise self.conversion_error(self.sentinel)

    def __format__(self, spec: str) -> str:
        self.format_calls += 1
        raise self.conversion_error(self.sentinel)


@pytest.mark.asyncio
@pytest.mark.parametrize("where", ["login", "first_get"])
@pytest.mark.parametrize("conversion_error", [RuntimeError, asyncio.CancelledError])
async def test_transport_error_formatting_failure_keeps_fixed_qbit_error(
    where, conversion_error
) -> None:
    sentinel = "SYNTHETIC_FORMAT_BOOM_RAW_8M"
    error = _FormattingBoomError(sentinel, conversion_error)
    with respx.mock(assert_all_called=False) as mock:
        login = mock.post(f"{BASE}/api/v2/auth/login").mock(
            side_effect=[error] if where == "login" else [httpx.Response(200, text="Ok.")]
        )
        info = mock.get(f"{BASE}/api/v2/torrents/info").mock(
            side_effect=[error] if where == "first_get" else [httpx.Response(200, json=[])]
        )
        client = QbitClient(BASE, "admin", "secret")
        try:
            with pytest.raises(QbitError) as excinfo:
                await client.info(hashes=[HASH])
        finally:
            await client.close()
    fixed = "无法连接 qBittorrent" if where == "login" else "qBittorrent 请求失败"
    assert str(excinfo.value) == fixed
    assert sentinel not in str(excinfo.value)
    assert excinfo.value.__cause__ is error
    assert (error.str_calls, error.repr_calls, error.format_calls) == (0, 0, 0)
    assert login.call_count == 1
    assert info.call_count == (0 if where == "login" else 1)


@pytest.mark.asyncio
@pytest.mark.parametrize("where", ["login", "first_get"])
async def test_transport_error_fixed_message_omits_untrusted_text(where) -> None:
    sentinel = "SYNTHETIC_NORMAL_TRANSPORT_RAW_4V"
    error = httpx.ConnectError(sentinel)
    with respx.mock(assert_all_called=False) as mock:
        login = mock.post(f"{BASE}/api/v2/auth/login").mock(
            side_effect=[error] if where == "login" else [httpx.Response(200, text="Ok.")]
        )
        info = mock.get(f"{BASE}/api/v2/torrents/info").mock(
            side_effect=[error] if where == "first_get" else [httpx.Response(200, json=[])]
        )
        client = QbitClient(BASE, "admin", "secret")
        try:
            with pytest.raises(QbitError) as excinfo:
                await client.info(hashes=[HASH])
        finally:
            await client.close()
    fixed = "无法连接 qBittorrent" if where == "login" else "qBittorrent 请求失败"
    assert str(excinfo.value) == fixed
    assert sentinel not in str(excinfo.value)
    assert excinfo.value.__cause__ is error
    assert login.call_count == 1
    assert info.call_count == (0 if where == "login" else 1)
