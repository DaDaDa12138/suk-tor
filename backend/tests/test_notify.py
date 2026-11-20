from __future__ import annotations

import time

import httpx
import pytest
import respx

from app import db, notify, repo, settings_store


@pytest.fixture()
def clean() -> None:
    db.init_db()
    with db.session() as conn:
        conn.execute("DELETE FROM notify_log")
    settings_store.set_many({
        "notify.enabled": True,
        "notify.on_new": True,
        "notify.on_done": True,
        "notify.webhook": "",
        "notify.telegram": "",
        "notify.bark": "",
    })


@pytest.mark.asyncio
async def test_disabled_does_nothing(clean) -> None:
    settings_store.set_many({"notify.enabled": False})
    result = await notify.send("new", "t", "b", ref="x")
    assert result["skipped"] == "disabled"


@pytest.mark.asyncio
async def test_no_channel_configured(clean) -> None:
    result = await notify.send("new", "t", "b", ref="x")
    assert result["ok"] is False
    assert "没有配置" in result["error"]


@pytest.mark.asyncio
async def test_webhook_payload_and_dedupe(clean) -> None:
    settings_store.set_many({"notify.webhook": "https://hook.example/notify"})
    with respx.mock(assert_all_called=False) as mock:
        route = mock.post("https://hook.example/notify").mock(
            return_value=httpx.Response(200, json={"ok": True})
        )
        first = await notify.send("new", "新片命中", "SIRO-5715", ref="abc")
        second = await notify.send("new", "新片命中", "SIRO-5715", ref="abc")

    assert first["ok"] is True
    assert second["skipped"] == "duplicate"
    assert route.call_count == 1
    payload = route.calls[0].request.read()
    assert b'"kind":"new"' in payload.replace(b" ", b"")


@pytest.mark.asyncio
async def test_telegram_channel(clean) -> None:
    settings_store.set_many({"notify.telegram": "123:abc|456"})
    with respx.mock(assert_all_called=False) as mock:
        route = mock.post("https://api.telegram.org/bot123:abc/sendMessage").mock(
            return_value=httpx.Response(200, json={"ok": True})
        )
        result = await notify.send("done", "下载完成", "x", ref="t1")
    assert result["ok"] is True
    assert route.call_count == 1


@pytest.mark.asyncio
async def test_channel_failure_is_reported_not_raised(clean) -> None:
    settings_store.set_many({"notify.webhook": "https://hook.example/boom"})
    with respx.mock(assert_all_called=False) as mock:
        mock.post("https://hook.example/boom").mock(side_effect=httpx.ConnectError("nope"))
        result = await notify.send("new", "t", "b", ref="fail")
    assert result["ok"] is False
    assert result["channels"]["webhook"]["ok"] is False


@pytest.mark.asyncio
async def test_check_completed_marks_and_notifies(clean, monkeypatch) -> None:
    repo.upsert_items([
        {
            "infohash": "8" * 40, "title": "+++ done test", "view_url": "https://x/view/8",
            "magnet": "magnet:?xt=urn:btih:" + "8" * 40, "size_bytes": 1024,
            "seeders": 1, "published_at": int(time.time()),
        },
    ])
    repo.log_download("8" * 40, qbit_hash=None, savepath="/d", category="suk", status="added")
    settings_store.set_many({"notify.webhook": "https://hook.example/done"})

    class Client:
        async def info(self, hashes=None, category=None):
            return [{"hash": "8" * 40, "progress": 1.0, "name": "+++ done test", "size": 1024}]

        async def close(self):
            return None

    monkeypatch.setattr("app.qbit.client_from_settings", lambda: Client())

    with respx.mock(assert_all_called=False) as mock:
        mock.post("https://hook.example/done").mock(return_value=httpx.Response(200))
        fired = await notify.check_completed()

    assert fired == 1
    with db.session() as conn:
        status = conn.execute(
            "SELECT status FROM download_log WHERE infohash=?", ("8" * 40,)
        ).fetchone()["status"]
    assert status == "completed"
    assert notify.already_sent("done", "8" * 40)


@pytest.mark.asyncio
async def test_check_completed_ignores_partial(clean, monkeypatch) -> None:
    repo.upsert_items([
        {
            "infohash": "9" * 40, "title": "+++ partial", "view_url": "https://x/view/9",
            "magnet": "magnet:?xt=urn:btih:" + "9" * 40, "size_bytes": 1024,
            "seeders": 1, "published_at": int(time.time()),
        },
    ])
    repo.log_download("9" * 40, qbit_hash=None, savepath="/d", category="suk", status="added")

    class Client:
        async def info(self, hashes=None, category=None):
            return [{"hash": "9" * 40, "progress": 0.4, "name": "partial", "size": 1024}]

        async def close(self):
            return None

    monkeypatch.setattr("app.qbit.client_from_settings", lambda: Client())
    assert await notify.check_completed() == 0


@pytest.mark.asyncio
async def test_completed_still_counts_as_downloaded(clean, monkeypatch) -> None:
    """下载完成后不能从「已添加」里消失，否则会被重复加种。"""
    infohash = "7" * 40
    repo.upsert_items([
        {
            "infohash": infohash, "title": "+++ keep", "view_url": "https://x/view/7",
            "magnet": "magnet:?xt=urn:btih:" + infohash, "size_bytes": 1024,
            "seeders": 1, "published_at": int(time.time()),
        },
    ])
    repo.log_download(infohash, qbit_hash=None, savepath="/d", category="suk", status="added")
    notify.mark_completed(infohash)

    assert infohash in repo.downloaded_hashes()
    row = repo.get(infohash)
    assert row is not None and row["downloaded"] == 1
