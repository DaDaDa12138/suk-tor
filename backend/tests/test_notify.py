from __future__ import annotations

import asyncio
import time

import httpx
import pytest
import respx

from app import db, notify, repo, settings_store


class _FormattingBoomHttpxError(httpx.ConnectError):
    """Synthetic httpx transport error whose text conversion can raise."""

    def __init__(self, sentinel: str, conversion_error: type[BaseException]) -> None:
        super().__init__(sentinel)
        self.sentinel = sentinel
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


class _UntrustedWatcherError(Exception):
    """Synthetic exception whose text conversions must never be called."""

    def __init__(self, sentinel: str, *, fail: bool = False) -> None:
        super().__init__(sentinel)
        self.untrusted_text = sentinel
        self.fail = fail
        self.str_calls = 0
        self.repr_calls = 0
        self.format_calls = 0

    def __str__(self) -> str:
        self.str_calls += 1
        if self.fail:
            raise RuntimeError(self.untrusted_text)
        return self.untrusted_text

    def __repr__(self) -> str:
        self.repr_calls += 1
        if self.fail:
            raise RuntimeError(self.untrusted_text)
        return self.untrusted_text

    def __format__(self, spec: str) -> str:
        self.format_calls += 1
        if self.fail:
            raise RuntimeError(self.untrusted_text)
        return self.untrusted_text


def _watcher_log_messages(caplog) -> list[str]:
    return [r.getMessage() for r in caplog.records if r.name == "app.notify"]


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


class _RaisingClient:
    def __init__(self, error: BaseException) -> None:
        self.error = error
        self.close_calls = 0

    async def info(self, hashes=None, category=None):
        raise self.error

    async def close(self):
        self.close_calls += 1


@pytest.mark.asyncio
async def test_watcher_failures_only_expose_fixed_stage_and_type_category(
    clean, monkeypatch, caplog
) -> None:
    from app import qbit

    secret = "SYNTHETIC_WATCHER_TYPE_SENTINEL_4K"
    free_text = "SYNTHETIC_FREE_TEXT_SENTINEL_7Q9 no recognizable key words"
    long_message = (
        "SYNTHETIC_LONG_PREFIX_5R " + ("Z" * 400) + " SYNTHETIC_LONG_TAIL_9T"
    )
    object_error = _UntrustedWatcherError("SYNTHETIC_OBJECT_STR_SENTINEL_6M")
    dynamic_type = type(
        "SYNTHETIC_DYNAMIC_CLASS_NAME_2V",
        (_UntrustedWatcherError,),
        {},
    )
    dynamic_error = dynamic_type("SYNTHETIC_DYNAMIC_INSTANCE_TEXT_8W")

    cases = [
        (ValueError(secret), "value_error"),
        (TimeoutError(secret), "timeout"),
        (qbit.QbitAuthError(secret), "qbit_auth"),
        (httpx.ConnectError(secret), "transport_error"),
        (ConnectionError(secret), "connection_error"),
        (RuntimeError(free_text), "unknown_failure"),
        (RuntimeError(long_message), "unknown_failure"),
        (object_error, "unknown_failure"),
        (dynamic_error, "unknown_failure"),
    ]
    sentinels = [
        secret,
        free_text,
        "SYNTHETIC_LONG_PREFIX_5R",
        "SYNTHETIC_LONG_TAIL_9T",
        "SYNTHETIC_OBJECT_STR_SENTINEL_6M",
        "SYNTHETIC_DYNAMIC_CLASS_NAME_2V",
        "SYNTHETIC_DYNAMIC_INSTANCE_TEXT_8W",
    ]
    clients: list[_RaisingClient] = []
    current: dict[str, BaseException] = {}

    def factory():
        client = _RaisingClient(current["error"])
        clients.append(client)
        return client

    monkeypatch.setattr(notify, "LAST_ERROR", None)
    monkeypatch.setattr(notify, "_watch_list", lambda: ["c" * 40])
    monkeypatch.setattr("app.qbit.client_from_settings", factory)

    for error, category in cases:
        current["error"] = error
        caplog.clear()
        with caplog.at_level("WARNING", logger="app.notify"):
            assert await notify.check_completed() == 0
        expected = f"watcher info failed ({category})"
        assert notify.status()["error"] == expected
        assert _watcher_log_messages(caplog) == [expected]
        assert clients[-1].close_calls == 1
        assert all(s not in expected for s in sentinels)
        assert all(s not in " ".join(_watcher_log_messages(caplog)) for s in sentinels)

    assert set(notify.status()) == {"last_check", "completed", "error"}
    assert (object_error.str_calls, object_error.repr_calls, object_error.format_calls) == (0, 0, 0)
    assert (dynamic_error.str_calls, dynamic_error.repr_calls, dynamic_error.format_calls) == (0, 0, 0)


@pytest.mark.asyncio
async def test_watcher_broken_exception_str_is_safe_and_loop_continues(
    clean, monkeypatch, caplog
) -> None:
    sentinel = "SYNTHETIC_STR_RAISES_SENTINEL_3P"
    broken = _UntrustedWatcherError(sentinel, fail=True)
    client = _RaisingClient(broken)
    monkeypatch.setattr(notify, "LAST_ERROR", None)
    monkeypatch.setattr(notify, "_watch_list", lambda: ["c" * 40])
    monkeypatch.setattr("app.qbit.client_from_settings", lambda: client)

    with caplog.at_level("WARNING", logger="app.notify"):
        assert await notify.check_completed() == 0
    expected = "watcher info failed (unknown_failure)"
    assert notify.status()["error"] == expected
    assert _watcher_log_messages(caplog) == [expected]
    assert client.close_calls == 1
    assert (broken.str_calls, broken.repr_calls, broken.format_calls) == (0, 0, 0)
    assert sentinel not in notify.status()["error"]

    caplog.clear()
    sleep_calls: list[int] = []
    tick_error = _UntrustedWatcherError(sentinel, fail=True)

    async def broken_check_completed():
        raise tick_error

    async def fake_sleep(interval: int) -> None:
        sleep_calls.append(interval)
        if len(sleep_calls) >= 2:
            raise asyncio.CancelledError

    monkeypatch.setattr(notify, "check_completed", broken_check_completed)
    monkeypatch.setattr(notify.asyncio, "sleep", fake_sleep)
    with caplog.at_level("WARNING", logger="app.notify"):
        with pytest.raises(asyncio.CancelledError):
            await notify.watcher_loop(interval=7)

    expected_tick = "watcher tick failed (unknown_failure)"
    assert sleep_calls == [7, 7]
    assert notify.status()["error"] == expected_tick
    assert _watcher_log_messages(caplog) == [expected_tick, expected_tick]
    assert (tick_error.str_calls, tick_error.repr_calls, tick_error.format_calls) == (0, 0, 0)
    assert sentinel not in notify.status()["error"]


@pytest.mark.asyncio
async def test_watcher_client_init_failure_is_fixed_and_does_not_close(
    clean, monkeypatch, caplog
) -> None:
    sentinel = "SYNTHETIC_INIT_URL_SENTINEL_1H"
    monkeypatch.setattr(notify, "LAST_ERROR", None)
    monkeypatch.setattr(notify, "_watch_list", lambda: ["c" * 40])

    def fail_init():
        raise ValueError(f"{sentinel} https://user:pass@proxy.example/qbt?token={sentinel}")

    monkeypatch.setattr("app.qbit.client_from_settings", fail_init)
    with caplog.at_level("WARNING", logger="app.notify"):
        assert await notify.check_completed() == 0

    expected = "watcher client_init failed (value_error)"
    assert notify.status()["error"] == expected
    assert _watcher_log_messages(caplog) == [expected]
    assert sentinel not in notify.status()["error"]
    assert sentinel not in " ".join(_watcher_log_messages(caplog))


@pytest.mark.asyncio
async def test_watcher_no_client_empty_tasks_sticky_failure_and_success_clear(
    clean, monkeypatch, caplog
) -> None:
    sentinel = "SYNTHETIC_STALE_FREE_TEXT_SENTINEL_5N"
    monkeypatch.setattr(notify, "LAST_ERROR", sentinel)
    calls = {"factory": 0}

    def unexpected_factory():
        calls["factory"] += 1
        raise AssertionError("empty task list must not build a client")

    monkeypatch.setattr(notify, "_watch_list", lambda: [])
    monkeypatch.setattr("app.qbit.client_from_settings", unexpected_factory)
    assert await notify.check_completed() == 0
    assert notify.status()["error"] is None
    assert calls["factory"] == 0

    monkeypatch.setattr(notify, "_watch_list", lambda: ["c" * 40])
    monkeypatch.setattr("app.qbit.client_from_settings", lambda: None)
    monkeypatch.setattr(notify, "LAST_ERROR", sentinel)
    caplog.clear()
    with caplog.at_level("WARNING", logger="app.notify"):
        assert await notify.check_completed() == 0
    expected_none = "watcher info failed (attribute_error)"
    assert notify.status()["error"] == expected_none
    assert _watcher_log_messages(caplog) == [expected_none]
    assert sentinel not in notify.status()["error"]

    failing_clients: list[_RaisingClient] = []

    def failing_factory():
        client = _RaisingClient(RuntimeError(sentinel))
        failing_clients.append(client)
        return client

    monkeypatch.setattr("app.qbit.client_from_settings", failing_factory)
    for _ in range(2):
        caplog.clear()
        with caplog.at_level("WARNING", logger="app.notify"):
            assert await notify.check_completed() == 0
        assert notify.status()["error"] == "watcher info failed (unknown_failure)"
        assert _watcher_log_messages(caplog) == ["watcher info failed (unknown_failure)"]
    assert [c.close_calls for c in failing_clients] == [1, 1]

    class RecoveringClient:
        def __init__(self) -> None:
            self.close_calls = 0

        async def info(self, hashes=None, category=None):
            return []

        async def close(self):
            self.close_calls += 1

    recovered = RecoveringClient()
    monkeypatch.setattr("app.qbit.client_from_settings", lambda: recovered)
    caplog.clear()
    with caplog.at_level("WARNING", logger="app.notify"):
        assert await notify.check_completed() == 0
    assert notify.status()["error"] is None
    assert _watcher_log_messages(caplog) == []
    assert recovered.close_calls == 1


@pytest.mark.asyncio
async def test_watcher_close_failure_is_fixed_and_safe(clean, monkeypatch, caplog) -> None:
    sentinel = "SYNTHETIC_CLOSE_BROKEN_STR_SENTINEL_8C"
    close_error = _UntrustedWatcherError(sentinel, fail=True)

    class CloseFailingClient:
        def __init__(self) -> None:
            self.close_calls = 0

        async def info(self, hashes=None, category=None):
            return []

        async def close(self):
            self.close_calls += 1
            raise close_error

    client = CloseFailingClient()
    monkeypatch.setattr(notify, "LAST_ERROR", None)
    monkeypatch.setattr(notify, "_watch_list", lambda: ["c" * 40])
    monkeypatch.setattr("app.qbit.client_from_settings", lambda: client)
    with caplog.at_level("WARNING", logger="app.notify"):
        assert await notify.check_completed() == 0

    expected = "watcher close failed (unknown_failure)"
    assert notify.status()["error"] == expected
    assert _watcher_log_messages(caplog) == [expected]
    assert client.close_calls == 1
    assert (close_error.str_calls, close_error.repr_calls, close_error.format_calls) == (0, 0, 0)
    assert sentinel not in notify.status()["error"]


@pytest.mark.asyncio
async def test_watcher_tick_timeout_is_safe_and_cancellation_propagates(
    clean, monkeypatch, caplog
) -> None:
    sentinel = "SYNTHETIC_TICK_TIMEOUT_SENTINEL_4T"
    calls: list[int] = []
    sleep_calls: list[int] = []

    async def check():
        calls.append(len(calls) + 1)
        if len(calls) == 1:
            raise TimeoutError(sentinel)
        raise asyncio.CancelledError

    async def fake_sleep(interval: int) -> None:
        sleep_calls.append(interval)

    monkeypatch.setattr(notify, "LAST_ERROR", None)
    monkeypatch.setattr(notify, "check_completed", check)
    monkeypatch.setattr(notify.asyncio, "sleep", fake_sleep)
    with caplog.at_level("WARNING", logger="app.notify"):
        with pytest.raises(asyncio.CancelledError):
            await notify.watcher_loop(interval=4)

    assert calls == [1, 2]
    assert sleep_calls == [4]
    assert notify.status()["error"] == "watcher tick failed (timeout)"
    assert _watcher_log_messages(caplog) == ["watcher tick failed (timeout)"]
    assert sentinel not in notify.status()["error"]


@pytest.mark.asyncio
async def test_watcher_concurrent_checks_keep_last_completion_error(clean, monkeypatch) -> None:
    sentinel = "SYNTHETIC_CONCURRENT_FREE_TEXT_6D"

    class ConcurrentClient:
        def __init__(self, fail, started, release) -> None:
            self.fail = fail
            self.started = started
            self.release = release
            self.close_calls = 0

        async def info(self, hashes=None, category=None):
            self.started.set()
            await self.release.wait()
            if self.fail:
                raise RuntimeError(sentinel)
            return []

        async def close(self):
            self.close_calls += 1

    monkeypatch.setattr(notify, "_watch_list", lambda: ["c" * 40])
    for fail_first in (True, False):
        monkeypatch.setattr(notify, "LAST_ERROR", "SYNTHETIC_PREVIOUS_ERROR")
        fail_started, ok_started = asyncio.Event(), asyncio.Event()
        allow_fail, allow_ok = asyncio.Event(), asyncio.Event()
        clients: list[ConcurrentClient] = []

        def factory():
            if not clients:
                client = ConcurrentClient(True, fail_started, allow_fail)
            else:
                client = ConcurrentClient(False, ok_started, allow_ok)
            clients.append(client)
            return client

        monkeypatch.setattr("app.qbit.client_from_settings", factory)
        fail_task = asyncio.create_task(notify.check_completed())
        await fail_started.wait()
        ok_task = asyncio.create_task(notify.check_completed())
        await ok_started.wait()
        if fail_first:
            allow_fail.set()
            assert await fail_task == 0
            allow_ok.set()
            assert await ok_task == 0
        else:
            allow_ok.set()
            assert await ok_task == 0
            allow_fail.set()
            assert await fail_task == 0

        assert [c.close_calls for c in clients] == [1, 1]
        if fail_first:
            assert notify.status()["error"] is None
        else:
            assert notify.status()["error"] == "watcher info failed (unknown_failure)"
            assert sentinel not in notify.status()["error"]


@pytest.mark.asyncio
async def test_watcher_public_asgi_endpoints_only_expose_fixed_safe_error(
    clean, monkeypatch, caplog
) -> None:
    sentinel = "SYNTHETIC_ASGI_FREE_TEXT_SENTINEL_9V"
    client = _RaisingClient(RuntimeError(sentinel))
    monkeypatch.setattr(notify, "LAST_ERROR", None)
    monkeypatch.setattr(notify, "_watch_list", lambda: ["c" * 40])
    monkeypatch.setattr("app.qbit.client_from_settings", lambda: client)
    with caplog.at_level("WARNING", logger="app.notify"):
        assert await notify.check_completed() == 0
    expected = "watcher info failed (unknown_failure)"
    assert notify.status()["error"] == expected
    assert _watcher_log_messages(caplog) == [expected]

    from app.main import app as fastapi_app

    transport = httpx.ASGITransport(app=fastapi_app)
    async with httpx.AsyncClient(transport=transport, base_url="http://fixture.invalid") as http:
        notify_response = await http.get("/api/notify")
        health_response = await http.get("/api/health")

    assert notify_response.status_code == 200
    assert health_response.status_code == 200
    assert notify_response.json()["status"]["error"] == expected
    assert health_response.json()["notify"]["error"] == expected
    for response in (notify_response, health_response):
        assert sentinel not in response.text
        assert "Traceback" not in response.text
        assert response.text.count(expected) >= 1


@pytest.mark.asyncio
async def test_notify_channel_order_dedupe_retry_and_failure_counts(clean, monkeypatch) -> None:
    calls: list[str] = []
    mode = {"fail": False}

    async def fake_webhook(title, body, kind):
        calls.append("webhook")
        return (False, "synthetic failure") if mode["fail"] else (True, "200")

    async def fake_telegram(title, body):
        calls.append("telegram")
        return (False, "synthetic failure") if mode["fail"] else (True, "200")

    async def fake_bark(title, body):
        calls.append("bark")
        return (False, "synthetic failure") if mode["fail"] else (True, "200")

    monkeypatch.setattr(
        notify,
        "CHANNELS",
        (("webhook", fake_webhook), ("telegram", fake_telegram), ("bark", fake_bark)),
    )
    monkeypatch.setattr(notify, "_send_webhook", fake_webhook)

    first = await notify.send("new", "t", "b", ref="order-ok")
    assert first["ok"] is True
    assert calls == ["webhook", "telegram", "bark"]
    duplicate = await notify.send("new", "t", "b", ref="order-ok")
    assert duplicate["skipped"] == "duplicate"
    assert calls == ["webhook", "telegram", "bark"]
    with db.session() as conn:
        ok_rows = conn.execute(
            "SELECT channel, ok FROM notify_log WHERE ref=? ORDER BY id", ("order-ok",)
        ).fetchall()
    assert [(row["channel"], row["ok"]) for row in ok_rows] == [
        ("webhook", 1),
        ("telegram", 1),
        ("bark", 1),
    ]

    calls.clear()
    mode["fail"] = True
    failed = await notify.send("new", "t", "b", ref="order-fail")
    assert failed["ok"] is False
    assert calls == ["webhook", "telegram", "bark"]
    failed_again = await notify.send("new", "t", "b", ref="order-fail")
    assert failed_again["skipped"] == "duplicate"
    assert calls == ["webhook", "telegram", "bark"]
    with db.session() as conn:
        fail_rows = conn.execute(
            "SELECT channel, ok FROM notify_log WHERE ref=? ORDER BY id", ("order-fail",)
        ).fetchall()
    assert [(row["channel"], row["ok"]) for row in fail_rows] == [
        ("webhook", 0),
        ("telegram", 0),
        ("bark", 0),
    ]


@pytest.mark.asyncio
async def test_check_completed_notification_order_dedupe_and_counts(
    clean, monkeypatch
) -> None:
    infohash_a, infohash_b = "a" * 40, "b" * 40
    with db.session() as conn:
        conn.execute(
            "DELETE FROM download_log WHERE infohash IN (?,?)", (infohash_a, infohash_b)
        )
        for infohash in (infohash_a, infohash_b):
            conn.execute(
                """INSERT INTO download_log(infohash,qbit_hash,savepath,category,added_at,status)
                   VALUES(?,?,?,?,?,?)""",
                (infohash, None, "/d", "suk", int(time.time()), "added"),
            )
    real_watch_list = notify._watch_list
    order: list[tuple[str, str, int]] = []

    async def fake_notify_done(name: str, infohash: str, size: int = 0) -> None:
        order.append((name, infohash, size))

    class DoneClient:
        async def info(self, hashes=None, category=None):
            return [
                {"hash": infohash_a, "progress": 1.0, "name": "synthetic-a", "size": 10},
                {"hash": infohash_b, "progress": 1.0, "name": "synthetic-b", "size": 20},
            ]

        async def close(self):
            return None

    monkeypatch.setattr(notify, "LAST_ERROR", None)
    monkeypatch.setattr(notify, "DONE_COUNT", 0)
    monkeypatch.setattr(notify, "notify_done", fake_notify_done)
    monkeypatch.setattr("app.qbit.client_from_settings", lambda: DoneClient())
    monkeypatch.setattr(notify, "_watch_list", lambda: [infohash_a, infohash_b])
    assert await notify.check_completed() == 2
    assert notify.DONE_COUNT == 2
    assert order == [
        ("synthetic-a", infohash_a, 10),
        ("synthetic-b", infohash_b, 20),
    ]
    with db.session() as conn:
        rows = conn.execute(
            "SELECT infohash, status FROM download_log WHERE infohash IN (?,?) ORDER BY infohash",
            (infohash_a, infohash_b),
        ).fetchall()
    assert [(row["infohash"], row["status"]) for row in rows] == [
        (infohash_a, "completed"),
        (infohash_b, "completed"),
    ]

    monkeypatch.setattr(notify, "_watch_list", real_watch_list)
    assert await notify.check_completed() == 0
    assert order == [
        ("synthetic-a", infohash_a, 10),
        ("synthetic-b", infohash_b, 20),
    ]
    assert notify.DONE_COUNT == 2


@pytest.mark.asyncio
async def test_watcher_relogin_second_auth_and_transport_categories(
    clean, monkeypatch, caplog
) -> None:
    base = "http://qb.invalid:8080"
    raw = "SYNTHETIC_RELOGIN_ERROR_TEXT_5K"
    ok = httpx.Response(200, text="Ok.")
    monkeypatch.setattr(notify, "_watch_list", lambda: ["c" * 40])
    monkeypatch.setattr(settings_store, "qbit_credentials", lambda: (base, "u", "p"))
    monkeypatch.setattr(settings_store, "qbit_api_key", lambda: "")
    cases = [
        ([ok, ok], [httpx.Response(401, text=raw), httpx.Response(401, text=raw)],
         "watcher info failed (qbit_auth)", 2, 2),
        ([ok, ok], [httpx.Response(401, text=raw), httpx.Response(403, text=raw)],
         "watcher info failed (qbit_auth)", 2, 2),
        ([ok, ok], [httpx.Response(401, text=raw), httpx.ConnectError(raw)],
         "watcher info failed (transport_error)", 2, 2),
        ([ok, ok], [httpx.Response(401, text=raw), httpx.ReadTimeout(raw)],
         "watcher info failed (timeout)", 2, 2),
        ([ok, ok], [httpx.Response(401, text=raw), httpx.ConnectTimeout(raw)],
         "watcher info failed (timeout)", 2, 2),
        ([ok, ok], [httpx.ConnectError(raw)],
         "watcher info failed (qbit_error)", 1, 1),
        ([ok, ok], [httpx.ReadTimeout(raw)],
         "watcher info failed (qbit_error)", 1, 1),
        ([ok, httpx.Response(401, text=raw)], [httpx.Response(401, text=raw)],
         "watcher info failed (qbit_auth)", 2, 1),
        ([ok, httpx.ConnectError(raw)], [httpx.Response(401, text=raw)],
         "watcher info failed (qbit_error)", 2, 1),
        ([ok, httpx.Response(500, text=raw)], [httpx.Response(401, text=raw)],
         "watcher info failed (qbit_error)", 2, 1),
    ]
    for login_effects, info_effects, expected, login_calls, info_calls in cases:
        monkeypatch.setattr(notify, "LAST_ERROR", None)
        caplog.clear()
        with respx.mock(assert_all_called=False) as mock:
            login = mock.post(f"{base}/api/v2/auth/login").mock(
                side_effect=login_effects
            )
            info = mock.get(f"{base}/api/v2/torrents/info").mock(
                side_effect=info_effects
            )
            with caplog.at_level("WARNING", logger="app.notify"):
                assert await notify.check_completed() == 0
        assert notify.status()["error"] == expected
        assert _watcher_log_messages(caplog) == [expected]
        assert login.call_count == login_calls
        assert info.call_count == info_calls
        assert raw not in notify.status()["error"]
        assert all(raw not in message for message in _watcher_log_messages(caplog))


@pytest.mark.asyncio
async def test_watcher_relogin_second_untrusted_transport_error_not_stringified(
    clean, monkeypatch, caplog
) -> None:
    base = "http://qb.invalid:8080"
    sentinel = "SYNTHETIC_UNTRUSTED_TRANSPORT_7R"

    class UntrustedTransportError(httpx.ConnectError):
        def __init__(self, message: str) -> None:
            super().__init__(message)
            self.sentinel = message
            self.str_calls = 0
            self.repr_calls = 0
            self.format_calls = 0

        def __str__(self) -> str:
            self.str_calls += 1
            raise RuntimeError(self.sentinel)

        def __repr__(self) -> str:
            self.repr_calls += 1
            raise RuntimeError(self.sentinel)

        def __format__(self, spec: str) -> str:
            self.format_calls += 1
            raise RuntimeError(self.sentinel)

    error = UntrustedTransportError(sentinel)
    monkeypatch.setattr(notify, "LAST_ERROR", None)
    monkeypatch.setattr(notify, "_watch_list", lambda: ["c" * 40])
    monkeypatch.setattr(settings_store, "qbit_credentials", lambda: (base, "u", "p"))
    monkeypatch.setattr(settings_store, "qbit_api_key", lambda: "")
    with respx.mock(assert_all_called=False) as mock:
        login = mock.post(f"{base}/api/v2/auth/login").mock(
            side_effect=[httpx.Response(200, text="Ok."), httpx.Response(200, text="Ok.")]
        )
        info = mock.get(f"{base}/api/v2/torrents/info").mock(
            side_effect=[httpx.Response(401, text="synthetic"), error]
        )
        with caplog.at_level("WARNING", logger="app.notify"):
            assert await notify.check_completed() == 0

    expected = "watcher info failed (transport_error)"
    assert notify.status()["error"] == expected
    assert _watcher_log_messages(caplog) == [expected]
    assert login.call_count == 2
    assert info.call_count == 2
    assert (error.str_calls, error.repr_calls, error.format_calls) == (0, 0, 0)
    assert sentinel not in notify.status()["error"]
    assert sentinel not in " ".join(_watcher_log_messages(caplog))


@pytest.mark.asyncio
@pytest.mark.parametrize("where", ["login", "first_get"])
@pytest.mark.parametrize("conversion_error", [RuntimeError, asyncio.CancelledError])
async def test_watcher_login_and_first_get_formatting_boom_is_fixed_qbit_error(
    clean, monkeypatch, caplog, where, conversion_error
) -> None:
    base = "http://qb.invalid:8080"
    sentinel = "SYNTHETIC_FORMAT_BOOM_STATUS_RAW_8M"
    error = _FormattingBoomHttpxError(sentinel, conversion_error)
    monkeypatch.setattr(notify, "LAST_ERROR", None)
    monkeypatch.setattr(notify, "_watch_list", lambda: ["c" * 40])
    monkeypatch.setattr(settings_store, "qbit_credentials", lambda: (base, "u", "p"))
    monkeypatch.setattr(settings_store, "qbit_api_key", lambda: "")
    with respx.mock(assert_all_called=False) as mock:
        login = mock.post(f"{base}/api/v2/auth/login").mock(
            side_effect=[error] if where == "login" else [httpx.Response(200, text="Ok.")]
        )
        info = mock.get(f"{base}/api/v2/torrents/info").mock(
            side_effect=[error] if where == "first_get" else [httpx.Response(200, json=[])]
        )
        with caplog.at_level("WARNING", logger="app.notify"):
            assert await notify.check_completed() == 0
    expected = "watcher info failed (qbit_error)"
    assert notify.status()["error"] == expected
    assert _watcher_log_messages(caplog) == [expected]
    assert (error.str_calls, error.repr_calls, error.format_calls) == (0, 0, 0)
    assert sentinel not in notify.status()["error"]
    assert sentinel not in " ".join(_watcher_log_messages(caplog))
    assert login.call_count == 1
    assert info.call_count == (0 if where == "login" else 1)


@pytest.mark.asyncio
@pytest.mark.parametrize("where", ["login", "first_get"])
async def test_watcher_loop_continues_after_formatting_boom_cancelled(
    clean, monkeypatch, caplog, where
) -> None:
    base = "http://qb.invalid:8080"
    sentinel = "SYNTHETIC_FORMAT_BOOM_LOOP_RAW_2C"
    errors = [
        _FormattingBoomHttpxError(sentinel, asyncio.CancelledError),
        _FormattingBoomHttpxError(sentinel, asyncio.CancelledError),
    ]
    sleep_calls: list[int] = []

    async def fake_sleep(interval: int) -> None:
        sleep_calls.append(interval)
        if len(sleep_calls) >= 2:
            raise asyncio.CancelledError

    monkeypatch.setattr(notify, "LAST_ERROR", None)
    monkeypatch.setattr(notify, "_watch_list", lambda: ["c" * 40])
    monkeypatch.setattr(notify.asyncio, "sleep", fake_sleep)
    monkeypatch.setattr(settings_store, "qbit_credentials", lambda: (base, "u", "p"))
    monkeypatch.setattr(settings_store, "qbit_api_key", lambda: "")
    with respx.mock(assert_all_called=False) as mock:
        login = mock.post(f"{base}/api/v2/auth/login").mock(
            side_effect=errors if where == "login" else [
                httpx.Response(200, text="Ok."), httpx.Response(200, text="Ok.")
            ]
        )
        info = mock.get(f"{base}/api/v2/torrents/info").mock(
            side_effect=errors if where == "first_get" else [httpx.Response(200, json=[])]
        )
        with caplog.at_level("WARNING", logger="app.notify"):
            with pytest.raises(asyncio.CancelledError):
                await notify.watcher_loop(interval=3)

    expected = "watcher info failed (qbit_error)"
    assert sleep_calls == [3, 3]
    assert notify.status()["error"] == expected
    assert _watcher_log_messages(caplog) == [expected, expected]
    assert all(
        (e.str_calls, e.repr_calls, e.format_calls) == (0, 0, 0) for e in errors
    )
    assert sentinel not in notify.status()["error"]
    assert sentinel not in " ".join(_watcher_log_messages(caplog))
    assert login.call_count == (2 if where == "login" else 2)
    assert info.call_count == (0 if where == "login" else 2)
