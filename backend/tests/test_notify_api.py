import asyncio

import httpx

from app import settings_store
from app.main import app


def call(method: str, path: str) -> httpx.Response:
    async def go():
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://t") as client:
            return await client.request(method, path)

    return asyncio.run(go())


def test_state_lists_channels_and_recent():
    settings_store.set_many({"notify.webhook": "https://example.com/hook", "notify.telegram": ""})
    body = call("GET", "/api/notify").json()
    assert body["channels"]["webhook"] is True
    assert body["channels"]["telegram"] is False
    assert body["ready"] is True
    assert isinstance(body["recent"], list)


def test_test_send_works_even_when_master_switch_is_off(monkeypatch):
    settings_store.set_many({"notify.enabled": False, "notify.webhook": "https://example.com/hook"})

    async def fake_send(kind, title, body, ref=""):
        return {"ok": True, "channels": {"webhook": {"ok": True, "detail": "200"}}}

    from app.api import notify as notify_api

    monkeypatch.setattr(notify_api.notify, "send", fake_send)
    body = call("POST", "/api/notify/test").json()
    assert body["result"]["ok"] is True
    assert "enabled" in body
