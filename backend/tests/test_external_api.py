from __future__ import annotations

import asyncio
import json

import httpx
import pytest

from app import auth, db, external_api, safefetch, settings_store
from app.main import app


def call(method: str, path: str, *, cookies: dict | None = None, **kwargs) -> httpx.Response:
    async def run() -> httpx.Response:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test", cookies=cookies) as client:
            return await client.request(method, path, **kwargs)

    return asyncio.run(run())


@pytest.fixture(autouse=True)
def _clean_candidate():
    db.init_db()
    settings_store.set_many({external_api.META_KEY: external_api._default_meta(), external_api.TOKEN_KEY: ""})
    external_api.reset_runtime_state()
    with db.session() as conn:
        conn.execute("DELETE FROM audit_events")
    yield
    settings_store.set_many({external_api.META_KEY: external_api._default_meta(), external_api.TOKEN_KEY: ""})
    external_api.reset_runtime_state()


def _save(**overrides):
    payload = {
        "name": "候选 API",
        "service_type": "javbus_api",
        "service_version": "1.0",
        "origin": "https://api.example.test",
        "role": "candidate_only",
        "authorization_status": "unknown",
        "health_contract": "metadata_health_v1",
        "token": "secret-token-123",
    }
    payload.update(overrides)
    return external_api.save_candidate(payload, actor="tester")


def test_unconfigured_is_empty_and_makes_zero_calls(monkeypatch) -> None:
    called = []

    async def fake_fetch(*args, **kwargs):
        called.append(args)
        raise AssertionError("unconfigured candidate must not fetch")

    monkeypatch.setattr(safefetch, "fetch", fake_fetch)
    state = external_api.public_state(refresh=True)
    assert state["configured"] is False
    assert state["summary_line"] == "外部 API：未配置"
    assert state["production_enabled"] is False
    assert state["can_check"] is False
    assert state["credential_set"] is False
    assert called == []
    assert call("GET", "/api/external-api/candidate").status_code == 200


def test_origin_validation_rejects_unsafe_forms() -> None:
    for bad in (
        "http://api.example.test",
        "https://user:pass@api.example.test",
        "https://api.example.test/path",
        "https://api.example.test/?token=abc",
        "https://api.example.test:8443",
        "https://api.example.test#frag",
    ):
        with pytest.raises(ValueError):
            external_api.save_candidate({"origin": bad})
    assert external_api.public_state(refresh=True)["configured"] is False


def test_next_step_reflects_confirmed_authorization() -> None:
    _save(health_contract="javbus_api_v1")
    meta = external_api._load_meta()
    meta["last_check"] = {"result": "ok"}
    assert "数据授权仍待确认" in external_api._next_step(meta, True, True)
    _save(role="authorized_metadata", authorization_status="verified",
          health_contract="javbus_api_v1", authorization_scope="仅测试",
          authorization_evidence="测试夹具")
    meta = external_api._load_meta()
    meta["last_check"] = {"result": "ok"}
    assert "请在正式采集源中显式启用" in external_api._next_step(meta, True, True)


def test_save_hides_secret_blank_preserves_and_rotation_invalidates(monkeypatch) -> None:
    state = _save()
    assert state["configured"] is True
    assert state["credential_set"] is True
    assert state["credential_revision"] == 1
    assert state["summary_line"] == "外部 API：候选／未验证／授权待确认"
    assert "secret-token-123" not in str(state)
    public = settings_store.public_settings()
    assert "external_api.candidate" not in public
    assert "external_api.token_enc" not in public
    assert public["external_api.token_set"] is True

    preserved = _save(token="")
    assert preserved["credential_set"] is True
    assert preserved["credential_revision"] == 1

    async def fake_fetch(*args, **kwargs):
        return (b'{"ok":true,"service":"javbus","version":"1.0","authorization":{"auth_status":"verified","scope_status":"verified"}}', "application/json", "https://api.example.test/healthz")

    monkeypatch.setattr(safefetch, "fetch", fake_fetch)
    checked = asyncio.run(external_api.check_candidate("tester"))
    assert checked["last_check"]["result"] == "ok"
    assert checked["authorization_status"] == "verified"

    rotated = _save(token="new-secret-token-456")
    assert rotated["credential_set"] is True
    assert rotated["credential_revision"] == 2
    assert rotated["last_check"]["result"] == "not_checked"
    assert rotated["authorization_status"] == "unknown"
    assert "new-secret-token-456" not in str(rotated)


def test_clear_requires_confirmation_and_audit_is_redacted() -> None:
    _save()
    with pytest.raises(ValueError):
        external_api.clear_credential(False)
    with pytest.raises(ValueError):
        external_api.clear_candidate(False)
    cleared = external_api.clear_credential(True, actor="tester")
    assert cleared["credential_set"] is False
    assert cleared["credential_revision"] == 2
    with db.session() as conn:
        rows = conn.execute("SELECT actor, action, target, detail FROM audit_events").fetchall()
    assert rows and any(r["action"] == "clear_credential" for r in rows)
    blob = " ".join(str(r["detail"]) for r in rows)
    assert "secret-token-123" not in blob
    assert "api.example.test" not in blob


def test_check_requires_contract_and_token(monkeypatch) -> None:
    called = []

    async def fake_fetch(*args, **kwargs):
        called.append(1)
        raise AssertionError("must not fetch")

    monkeypatch.setattr(safefetch, "fetch", fake_fetch)
    _save(health_contract="none")
    with pytest.raises(ValueError, match="健康检查"):
        asyncio.run(external_api.check_candidate("tester"))
    _save(health_contract="metadata_health_v1", token="", clear_token=True, confirm_clear=True)
    with pytest.raises(ValueError, match="访问令牌"):
        asyncio.run(external_api.check_candidate("tester"))
    assert called == []


@pytest.mark.parametrize(
    "exc,expected",
    [
        (safefetch.SafeFetchError("access_restricted", "denied", status=401), "auth_denied"),
        (safefetch.SafeFetchError("rate_limited", "slow", status=429), "rate_limited"),
        (safefetch.SafeFetchError("http_error", "bad", status=500), "service_unavailable"),
        (safefetch.SafeFetchError("redirect_blocked", "redirect", status=302), "response_invalid"),
        (safefetch.SafeFetchError("timeout", "timeout"), "timeout"),
        (safefetch.SafeFetchError("network_error", "network"), "unreachable"),
        (safefetch.SafeFetchError("too_large", "large"), "response_invalid"),
        (safefetch.SafeFetchError("blocked_address", "private"), "blocked"),
    ],
)
def test_check_maps_typed_failures(monkeypatch, exc, expected) -> None:
    _save()

    async def fake_fetch(*args, **kwargs):
        raise exc

    monkeypatch.setattr(safefetch, "fetch", fake_fetch)
    state = asyncio.run(external_api.check_candidate("tester"))
    assert state["last_check"]["result"] == expected
    assert state["last_check"]["result"] != "ok"
    assert state["production_enabled"] is False


def test_html_200_and_bad_schema_are_not_auth_verified(monkeypatch) -> None:
    _save()

    async def html_fetch(*args, **kwargs):
        return (b"<html><body>login</body></html>", "text/html", "https://api.example.test/healthz")

    monkeypatch.setattr(safefetch, "fetch", html_fetch)
    state = asyncio.run(external_api.check_candidate("tester"))
    assert state["last_check"]["result"] == "response_invalid"
    assert state["authorization_status"] == "unknown"

    async def bad_schema(*args, **kwargs):
        return (b'{"ok":"yes","service":"javbus"}', "application/json", "https://api.example.test/healthz")

    monkeypatch.setattr(safefetch, "fetch", bad_schema)
    external_api.reset_runtime_state()
    state = asyncio.run(external_api.check_candidate("tester"))
    assert state["last_check"]["result"] == "response_invalid"
    assert state["authorization_status"] == "unknown"


def test_health_check_never_uses_content_routes_or_adds_sources(monkeypatch) -> None:
    _save()
    seen = {}

    async def fake_fetch(url, **kwargs):
        seen["url"] = url
        seen.update(kwargs)
        return (b'{"ok":true,"service":"javbus","version":"1.0"}', "application/json", url)

    monkeypatch.setattr(safefetch, "fetch", fake_fetch)
    with db.session() as conn:
        before_sources = conn.execute("SELECT COUNT(*) AS n FROM sources").fetchone()["n"]
        before_torrents = conn.execute("SELECT COUNT(*) AS n FROM torrents").fetchone()["n"]
    state = asyncio.run(external_api.check_candidate("tester"))
    assert state["last_check"]["result"] == "ok"
    assert seen["url"] == "https://api.example.test/healthz"
    assert seen["allow_redirects"] is False
    assert seen["https_only"] is True
    assert seen["max_bytes"] == 65536
    assert seen["headers"]["Authorization"].startswith("Bearer ")
    assert "secret-token-123" not in seen["url"]
    with db.session() as conn:
        after_sources = conn.execute("SELECT COUNT(*) AS n FROM sources").fetchone()["n"]
        after_torrents = conn.execute("SELECT COUNT(*) AS n FROM torrents").fetchone()["n"]
    assert after_sources == before_sources
    assert after_torrents == before_torrents


def test_single_flight_and_cooldown(monkeypatch) -> None:
    _save()
    started = asyncio.Event()

    async def slow_fetch(*args, **kwargs):
        started.set()
        await asyncio.sleep(0.15)
        return (b'{"ok":true,"service":"javbus"}', "application/json", "https://api.example.test/healthz")

    monkeypatch.setattr(safefetch, "fetch", slow_fetch)

    async def run():
        first = asyncio.create_task(external_api.check_candidate("tester"))
        await started.wait()
        with pytest.raises(RuntimeError, match="正在进行中"):
            await external_api.check_candidate("tester")
        return await first

    state = asyncio.run(run())
    assert state["last_check"]["result"] == "ok"
    with pytest.raises(RuntimeError, match="检查过于频繁"):
        asyncio.run(external_api.check_candidate("tester"))
    external_api.reset_runtime_state()
    assert asyncio.run(external_api.check_candidate("tester"))["last_check"]["result"] == "ok"


def test_public_state_cache_and_refresh(monkeypatch) -> None:
    _save(health_contract="none")
    first = external_api.public_state(refresh=True)
    settings_store.set_many({external_api.META_KEY: {**external_api._load_meta(), "name": "改名"}})
    stale = external_api.public_state()
    assert stale["name"] != "改名"
    fresh = external_api.public_state(refresh=True)
    assert fresh["name"] == "改名"
    assert first["production_enabled"] is False


def test_candidate_api_requires_admin_and_never_echoes_token() -> None:
    db.init_db()
    settings_store.set_many({
        "auth.enabled": True,
        "auth.username": "admin",
        "auth.password_hash": auth.hash_password("adminadmin", rounds=1000),
        "auth.session_epoch": 0,
        "auth.token": "",
        "auth.setup_required": False,
    })
    auth.reset_limits()
    assert call("GET", "/api/external-api/candidate").status_code == 401
    assert call("PUT", "/api/external-api/candidate", json={"origin": "https://api.example.test"}).status_code == 401
    login = call("POST", "/api/auth/login", json={"username": "admin", "password": "adminadmin"})
    cookie = login.cookies.get(auth.SESSION_COOKIE)
    assert cookie
    saved = call("PUT", "/api/external-api/candidate", cookies={auth.SESSION_COOKIE: cookie}, json={
        "name": "候选 API", "service_type": "javbus_api", "origin": "https://api.example.test",
        "role": "candidate_only", "authorization_status": "unknown",
        "health_contract": "metadata_health_v1", "token": "secret-token-123",
    })
    assert saved.status_code == 200
    assert "secret-token-123" not in saved.text
    assert saved.json()["credential_set"] is True
    assert "secret-token-123" not in call("GET", "/api/settings", cookies={auth.SESSION_COOKIE: cookie}).text
    with db.session() as conn:
        assert conn.execute("SELECT COUNT(*) AS n FROM audit_events").fetchone()["n"] >= 1


def _javbus_body(movies=None, *, current=1, has_next=True, next_page=2, pages=None):
    if movies is None:
        movies = [{
            "date": "2022-05-20",
            "id": "SSIS-406",
            "img": "https://example.test/cover.jpg",
            "title": "private-title-xyz",
            "tags": ["高清", "字幕"],
        }]
    return json.dumps({
        "movies": movies,
        "pagination": {
            "currentPage": current,
            "hasNextPage": has_next,
            "nextPage": next_page,
            "pages": pages if pages is not None else [1, 2],
        },
    }).encode()


def test_javbus_check_uses_fixed_list_and_never_persists_content(monkeypatch) -> None:
    _save(health_contract="javbus_api_v1")
    seen = {}

    async def fake_fetch(url, **kwargs):
        seen["url"] = url
        seen.update(kwargs)
        return (_javbus_body(), "application/json", url)

    monkeypatch.setattr(safefetch, "fetch", fake_fetch)
    with db.session() as conn:
        before_sources = conn.execute("SELECT COUNT(*) AS n FROM sources").fetchone()["n"]
        before_torrents = conn.execute("SELECT COUNT(*) AS n FROM torrents").fetchone()["n"]
    state = asyncio.run(external_api.check_candidate("tester"))
    assert state["last_check"]["result"] == "ok"
    assert state["last_check"]["transport_status"] == "available"
    assert state["last_check"]["auth_status"] == "verified"
    assert state["last_check"]["scope_status"] == "unknown"
    assert state["authorization_status"] == "unknown"
    assert "第 1 页，1 条" in state["last_check"]["message"]
    assert "SSIS-406" not in str(state)
    assert "private-title-xyz" not in str(state)
    assert seen["url"] == "https://api.example.test/api/movies?page=1&magnet=all"
    assert seen["headers"]["j-auth-token"] == "secret-token-123"
    assert "Authorization" not in seen["headers"]
    assert seen["max_bytes"] == 256 * 1024
    assert seen["allow_redirects"] is False
    assert seen["https_only"] is True
    with db.session() as conn:
        after_sources = conn.execute("SELECT COUNT(*) AS n FROM sources").fetchone()["n"]
        after_torrents = conn.execute("SELECT COUNT(*) AS n FROM torrents").fetchone()["n"]
        audit_blob = " ".join(str(r["detail"]) for r in conn.execute("SELECT detail FROM audit_events").fetchall())
    assert after_sources == before_sources
    assert after_torrents == before_torrents
    assert "private-title-xyz" not in audit_blob
    assert "SSIS-406" not in audit_blob
    assert "secret-token-123" not in audit_blob


@pytest.mark.parametrize("exc", [
    safefetch.SafeFetchError("redirect_blocked", "login", status=302),
    safefetch.SafeFetchError("access_restricted", "denied", status=401),
])
def test_javbus_login_redirect_or_401_is_auth_denied(monkeypatch, exc) -> None:
    _save(health_contract="javbus_api_v1")

    async def fake_fetch(*args, **kwargs):
        raise exc

    monkeypatch.setattr(safefetch, "fetch", fake_fetch)
    state = asyncio.run(external_api.check_candidate("tester"))
    assert state["last_check"]["result"] == "auth_denied"
    assert state["last_check"]["auth_status"] == "denied"
    assert state["authorization_status"] == "unknown"


@pytest.mark.parametrize(
    "exc,expected",
    [
        (safefetch.SafeFetchError("rate_limited", "slow", status=429), "rate_limited"),
        (safefetch.SafeFetchError("http_error", "bad", status=500), "service_unavailable"),
        (safefetch.SafeFetchError("http_error", "missing", status=404), "response_invalid"),
        (safefetch.SafeFetchError("timeout", "timeout"), "timeout"),
        (safefetch.SafeFetchError("network_error", "network"), "unreachable"),
        (safefetch.SafeFetchError("too_large", "large"), "response_invalid"),
        (safefetch.SafeFetchError("blocked_address", "private"), "blocked"),
    ],
)
def test_javbus_maps_typed_failures(monkeypatch, exc, expected) -> None:
    _save(health_contract="javbus_api_v1")

    async def fake_fetch(*args, **kwargs):
        raise exc

    monkeypatch.setattr(safefetch, "fetch", fake_fetch)
    state = asyncio.run(external_api.check_candidate("tester"))
    assert state["last_check"]["result"] == expected
    assert state["last_check"]["result"] != "ok"


def test_javbus_bad_schema_and_html_are_rejected(monkeypatch) -> None:
    _save(health_contract="javbus_api_v1")

    async def html_fetch(*args, **kwargs):
        return (b"<html><body>login</body></html>", "text/html", "https://api.example.test/api/movies?page=1&magnet=all")

    monkeypatch.setattr(safefetch, "fetch", html_fetch)
    state = asyncio.run(external_api.check_candidate("tester"))
    assert state["last_check"]["result"] == "response_invalid"
    assert state["authorization_status"] == "unknown"

    async def missing_pagination(*args, **kwargs):
        return (json.dumps({"movies": []}).encode(), "application/json", "https://api.example.test/api/movies?page=1&magnet=all")

    monkeypatch.setattr(safefetch, "fetch", missing_pagination)
    external_api.reset_runtime_state()
    state = asyncio.run(external_api.check_candidate("tester"))
    assert state["last_check"]["result"] == "response_invalid"


def test_javbus_empty_page_with_valid_pagination_is_ok(monkeypatch) -> None:
    _save(health_contract="javbus_api_v1")

    async def empty_fetch(*args, **kwargs):
        return (_javbus_body([], current=3, has_next=False, next_page=None, pages=[]), "application/json", "https://api.example.test/api/movies?page=1&magnet=all")

    monkeypatch.setattr(safefetch, "fetch", empty_fetch)
    state = asyncio.run(external_api.check_candidate("tester"))
    assert state["last_check"]["result"] == "ok"
    assert "第 3 页，0 条" in state["last_check"]["message"]


def test_formal_activation_is_idempotent_and_revocation_disables(monkeypatch) -> None:
    sid = 0
    try:
        saved = _save(
            role="authorized_metadata",
            authorization_status="verified",
            health_contract="javbus_api_v1",
            authorization_scope="仅用于本地来源健康验证",
            authorization_evidence="测试授权记录",
        )
        assert saved["role"] == "authorized_metadata"

        async def fake_fetch(*args, **kwargs):
            return (_javbus_body(), "application/json", "https://api.example.test/api/movies?page=1&magnet=all")

        monkeypatch.setattr(safefetch, "fetch", fake_fetch)
        checked = asyncio.run(external_api.check_candidate("tester"))
        assert checked["last_check"]["result"] == "ok"
        assert checked["last_check"]["credential_revision"] == checked["credential_revision"]

        payload = {
            "confirm_authorization": True,
            "name": "JavBus API 正式源",
            "max_pages": 1,
            "max_details": 1,
            "authorization_scope": "仅用于本地来源健康验证",
            "authorization_evidence": "测试授权记录",
        }
        first = external_api.activate_formal(payload, actor="tester")
        sid = int(first["formal"]["id"])
        assert first["formal"]["state"] == "disabled"
        assert first["formal"]["enabled"] is False
        assert first["formal"]["can_enable"] is True

        second = external_api.activate_formal(payload, actor="tester")
        assert int(second["formal"]["id"]) == sid
        with db.session() as conn:
            assert conn.execute(
                "SELECT COUNT(*) AS n FROM sources WHERE external_api=1"
            ).fetchone()["n"] == 1

        enabled = external_api.set_formal_enabled(sid, True, actor="tester")
        assert enabled["formal"]["state"] == "enabled"
        assert enabled["formal"]["enabled"] is True

        rotated = _save(
            token="new-secret-token-456",
            role="authorized_metadata",
            authorization_status="verified",
            health_contract="javbus_api_v1",
            authorization_scope="仅用于本地来源健康验证",
            authorization_evidence="测试授权记录",
        )
        formal = next(x for x in rotated["formal_sources"] if x["id"] == sid)
        assert formal["state"] == "check_required"
        assert formal["enabled"] is False
        with pytest.raises(ValueError, match="重新检查"):
            external_api.set_formal_enabled(sid, True, actor="tester")

        external_api.reset_runtime_state()
        rechecked = asyncio.run(external_api.check_candidate("tester"))
        assert rechecked["last_check"]["result"] == "ok"
        reenabled = external_api.set_formal_enabled(sid, True, actor="tester")
        assert reenabled["formal"]["state"] == "enabled"

        shrunk = _save(
            token="",
            role="authorized_metadata",
            authorization_status="verified",
            health_contract="javbus_api_v1",
            authorization_scope="仅允许本地最小化验证",
            authorization_evidence="缩小后的测试授权记录",
        )
        formal = next(x for x in shrunk["formal_sources"] if x["id"] == sid)
        assert formal["state"] == "unverified"
        assert formal["auth_status"] == "revoked"
        assert formal["enabled"] is False
        with pytest.raises(ValueError, match="授权尚未确认"):
            external_api.set_formal_enabled(sid, True, actor="tester")

        reconfirmed = external_api.activate_formal({
            "confirm_authorization": True,
            "max_pages": 1,
            "max_details": 1,
            "authorization_scope": "仅允许本地最小化验证",
            "authorization_evidence": "缩小后的测试授权记录",
        }, actor="tester")
        assert reconfirmed["formal"]["state"] == "disabled"
        assert reconfirmed["formal"]["enabled"] is False

        revoked = external_api.revoke_formal(sid, True, actor="tester")
        assert revoked["formal"]["auth_status"] == "revoked"
        assert revoked["formal"]["enabled"] is False
        assert revoked["formal"]["state"] == "unverified"
        with pytest.raises(ValueError, match="授权尚未确认"):
            external_api.set_formal_enabled(sid, True, actor="tester")
    finally:
        with db.session() as conn:
            if sid:
                conn.execute("DELETE FROM sources WHERE id=? AND external_api=1", (sid,))
            else:
                conn.execute("DELETE FROM sources WHERE external_api=1")
