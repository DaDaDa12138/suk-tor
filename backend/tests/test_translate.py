"""标题翻译：上游协议、worker 状态机、搜索联动、接口。"""

from __future__ import annotations

import asyncio
import time

import httpx
import pytest

from app import db, repo, translate_worker, translator
from app.main import app

NOW = int(time.time())


def _seed(infohash: str, title: str, *, age: int = 0) -> None:
    repo.upsert_items([{
        "infohash": infohash,
        "title": title,
        "view_url": f"https://sukebei.nyaa.si/view/{infohash}",
        "torrent_url": None,
        "magnet": f"magnet:?xt=urn:btih:{infohash}",
        "category_id": "2_2",
        "category_name": "Real Life - Videos",
        "size_bytes": 1024,
        "seeders": 1,
        "leechers": 0,
        "completed": 0,
        "published_at": NOW - age,
        "trusted": True,
        "remake": False,
    }])


@pytest.fixture(autouse=True)
def _clean() -> None:
    db.init_db()
    with db.session() as conn:
        conn.execute("DELETE FROM torrents")
    translator.reset_pause()
    translator._COOLDOWN.clear()
    translate_worker.PAUSED_UNTIL = 0.0
    translate_worker._source_queued.clear()
    while True:
        try:
            translate_worker._sq().get_nowait()
        except asyncio.QueueEmpty:
            break
    with db.session() as conn:
        conn.execute("DELETE FROM source_translations")
        conn.execute("DELETE FROM source_items")
        conn.execute("DELETE FROM sources WHERE id >= 9000")


def call(method: str, path: str) -> httpx.Response:
    async def run() -> httpx.Response:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://suk.test") as client:
            return await client.request(method, path)

    return asyncio.run(run())


def test_normalize_collapses_and_truncates() -> None:
    assert translator.normalize("  a\n\n b\t ") == "a b"
    assert len(translator.normalize("x" * 5000)) == translator.MAX_CHARS


def test_worth_translating_filters_noise() -> None:
    assert translator.worth_translating("SSIS-858 新人 専属デビュー")
    assert translator.worth_translating("[English] My First Time Vol.12")
    assert not translator.worth_translating("★★★★★ 12345")


def test_looks_untranslated() -> None:
    assert translator.looks_untranslated("SSIS-858 新人", "SSIS-858 新人")
    assert not translator.looks_untranslated("SSIS-858 新人", "SSIS-858 新人出道")


def test_parse_oneshot_and_deeplx() -> None:
    assert translator._parse_oneshot(
        '{"translations":[{"text":"甲"},{"text":"乙"}]}'.encode()
    ) == ["甲", "乙"]
    assert translator._parse_deeplx('{"code":200,"data":"甲"}'.encode(), 1) == ["甲"]
    with pytest.raises(translator.TranslateError):
        translator._parse_deeplx(b'{"code":429,"message":"too many"}', 1)


def test_translate_batch_sends_oneshot_payload(monkeypatch) -> None:
    seen: dict = {}

    async def fake_get(url, **kwargs):
        seen["url"] = url
        seen.update(kwargs)
        return b'{"translations":[{"text":"\xe4\xb8\x99"}]}', "application/json", url

    monkeypatch.setattr(translator.net, "get", fake_get)
    out = asyncio.run(translator.translate_batch(["新人"], provider="oneshot", target="zh-Hans"))
    assert out == ["丙"]
    assert seen["json_body"] == {"text": ["新人"], "target_lang": "zh-Hans"}
    assert seen["headers"]["Authorization"] == "None"
    assert seen["method"] == "POST"


def test_translate_batch_maps_429(monkeypatch) -> None:
    async def fake_get(url, **kwargs):
        request = httpx.Request("POST", url)
        raise httpx.HTTPStatusError(
            "429", request=request,
            response=httpx.Response(429, headers={"retry-after": "7"}, request=request),
        )

    monkeypatch.setattr(translator.net, "get", fake_get)
    with pytest.raises(translator.TranslateError) as err:
        asyncio.run(translator.translate_batch(["新人"]))
    assert err.value.status == 429
    assert err.value.retry_after == 7.0



def _seed_source(infohash: str, title: str, source_id: int = 9001) -> int:
    with db.session() as conn:
        conn.execute(
            "INSERT OR IGNORE INTO sources(id, name, url, kind, enabled, params) VALUES (?,?,?,?,?,?)",
            (source_id, f"tr-{source_id}", f"https://tr{source_id}.test/rss", "rss", 1,
             '{"title_language":"zh"}'),
        )
        conn.execute(
            "INSERT OR REPLACE INTO source_items(source_id, infohash, first_at, title, url, size_bytes)"
            " VALUES (?,?,?,?,?,?)",
            (source_id, infohash, NOW, title, f"https://tr{source_id}.test/{infohash}", 5 * 1024**3),
        )
    return source_id


def test_worker_marks_ok_and_not_needed(monkeypatch) -> None:
    _seed_source("a" * 40, "SSIS-858 新人 巨乳")
    _seed_source("b" * 40, "SSIS-858 新人 巨乳")

    async def fake_batch(texts, **kwargs):
        return ["SSIS-858 新人出道 巨乳" if "a" * 40 else texts[0], texts[0]]

    calls = 0

    async def per_one(texts, **kwargs):
        nonlocal calls
        calls += 1
        return ["SSIS-858 新人出道 巨乳" if calls == 1 else texts[0]]

    monkeypatch.setattr(translator, "translate_batch", per_one)
    first = asyncio.run(translate_worker.translate_one("a" * 40, source_id=9001))
    second = asyncio.run(translate_worker.translate_one("b" * 40, source_id=9001))
    assert first["ok_count"] == 1 and second["not_needed_count"] == 1
    over = repo.source_title_overrides([(9001, "a" * 40), (9001, "b" * 40)])
    assert over[(9001, "a" * 40)]["title_zh"] == "SSIS-858 新人出道 巨乳"
    assert over[(9001, "a" * 40)]["translation_status"] == "ok"
    assert over[(9001, "b" * 40)]["translation_status"] == "not_needed"
    assert repo.get("a" * 40) is None or repo.get("a" * 40).get("title_zh") is None


def test_worker_gives_up_after_five_failures(monkeypatch) -> None:
    _seed_source("c" * 40, "SSIS-858 新人 巨乳")

    async def fake_batch(texts, **kwargs):
        raise translator.TranslateError("boom")

    monkeypatch.setattr(translator, "translate_batch", fake_batch)
    for _ in range(5):
        with db.session() as conn:
            conn.execute("UPDATE source_items SET tr_next_at=0 WHERE infohash=?", ("c" * 40,))
        asyncio.run(translate_worker.translate_one("c" * 40, source_id=9001))
    with db.session() as conn:
        tr = dict(conn.execute("SELECT * FROM source_translations WHERE source_id=9001 AND infohash=?", ("c" * 40,)).fetchone())
    assert tr["attempts"] == 5
    assert tr["status"] == "giveup"


def test_retranslate_when_source_title_changes() -> None:
    _seed_source("d" * 40, "SSIS-858 旧标题")
    cur = repo.title_hash("SSIS-858 旧标题")
    repo.set_source_translation(9001, "d" * 40, "SSIS-858 旧译名", status="ok",
                                src_hash=cur, expected_src_hash=cur)
    over = repo.source_title_overrides([(9001, "d" * 40)])
    assert over[(9001, "d" * 40)]["title_zh"] == "SSIS-858 旧译名"
    with db.session() as conn:
        conn.execute("UPDATE source_items SET title=? WHERE source_id=9001 AND infohash=?",
                     ("SSIS-858 新标题", "d" * 40))
    over = repo.source_title_overrides([(9001, "d" * 40)])
    assert over[(9001, "d" * 40)]["title_zh"] is None
    assert over[(9001, "d" * 40)]["translation_status"] == "stale"


def test_api_translate_status_and_run() -> None:
    _seed_source("h" * 40, "SSIS-858 新人 巨乳")
    body = call("GET", "/api/translate").json()
    assert body["status"]["provider"] == "oneshot"
    assert {p["key"] for p in body["providers"]} == {"oneshot", "deeplx", "off"}
    assert body["targets"][0]["key"] == "zh-Hans"
    assert "queued" in body["worker"]
    assert "overview" in body

    run = call("POST", "/api/translate/run").json()
    assert run["ok"] is True
    assert run["queued"] >= 1


def test_api_test_translate_reports_result(monkeypatch) -> None:
    async def fake_batch(texts, **kwargs):
        return ["新人专属出道 巨乳 内射"]

    monkeypatch.setattr(translator, "translate_batch", fake_batch)
    body = call("POST", "/api/translate/test").json()
    assert body["ok"] is True
    assert body["result"] == "新人专属出道 巨乳 内射"
    assert body["provider"] == "oneshot"


def test_api_translate_one_torrent_requires_relations(monkeypatch) -> None:
    _seed_source("i" * 40, "SSIS-858 新人 巨乳")

    async def fake_batch(texts, **kwargs):
        return ["SSIS-858 新人出道 巨乳"]

    monkeypatch.setattr(translator, "translate_batch", fake_batch)
    body = call("POST", "/api/torrents/" + "i" * 40 + "/translate?source_id=9001").json()
    assert body["ok"] is True
    assert body["items"][0]["status"] == "ok"
    assert repo.get("i" * 40) is None or repo.get("i" * 40).get("title_zh") is None


def test_fts_table_has_title_zh_column() -> None:
    with db.session() as conn:
        cols = [r["name"] for r in conn.execute("PRAGMA table_info(torrents_fts)").fetchall()]
    assert "title_zh" in cols


def test_worker_requeues_on_429_without_burning_attempts(monkeypatch) -> None:
    _seed_source("j" * 40, "SSIS-858 新人 巨乳")

    async def fake_batch(texts, **kwargs):
        raise translator.TranslateError("too many requests", status=429, retry_after=5)

    monkeypatch.setattr(translator, "translate_batch", fake_batch)
    asyncio.run(translate_worker.translate_one("j" * 40, source_id=9001))
    with db.session() as conn:
        si = dict(conn.execute("SELECT * FROM source_items WHERE source_id=9001 AND infohash=?", ("j" * 40,)).fetchone())
    assert not si["tr_attempts"]
    assert si["tr_status"] == "pending"
    assert translator.PAUSED_UNTIL > time.time()


def test_translate_one_429_keeps_backoff_until_real_success(monkeypatch) -> None:
    _seed_source("k" * 40, "SSIS-858 新人 巨乳")
    translator.reset_pause()
    translate_worker.PAUSED_UNTIL = 0.0

    async def fail_429(texts, **kwargs):
        raise translator.TranslateError("too many requests", status=429, retry_after=5)

    monkeypatch.setattr(translator, "translate_batch", fail_429)
    asyncio.run(translate_worker.translate_one("k" * 40, source_id=9001))
    assert translator.FAILS == 1
    first_until = translator.PAUSED_UNTIL
    assert first_until > time.time()
    assert translate_worker.PAUSED_UNTIL == first_until

    asyncio.run(translate_worker.translate_one("k" * 40, source_id=9001))
    assert translator.FAILS == 2
    assert translator.PAUSED_UNTIL > first_until
    assert translate_worker.PAUSED_UNTIL == translator.PAUSED_UNTIL

    async def fail_other(texts, **kwargs):
        raise translator.TranslateError("upstream failed", status=500)

    monkeypatch.setattr(translator, "translate_batch", fail_other)
    asyncio.run(translate_worker.translate_one("k" * 40, source_id=9001))
    assert translator.FAILS == 3

    async def success(texts, **kwargs):
        return ["SSIS-858 新人出道 巨乳"]

    monkeypatch.setattr(translator, "translate_batch", success)
    out = asyncio.run(translate_worker.translate_one("k" * 40, source_id=9001))
    assert out["ok"] is True and out["ok_count"] == 1
    assert translator.FAILS == 0
    assert translator.PAUSED_UNTIL == 0.0
    assert translate_worker.PAUSED_UNTIL == 0.0
    assert translator.status()["paused"] is False
    assert translate_worker.status()["paused"] is False


def test_split_by_chars_keeps_groups_under_budget() -> None:
    groups = translator._split_by_chars(["a" * 100, "b" * 100, "c" * 100], 250)
    assert [len(g) for g in groups] == [2, 1]
    assert translator._split_by_chars([], 100) == []


def test_falls_back_when_primary_is_rate_limited(monkeypatch) -> None:
    calls: list[str] = []

    async def fake(name, texts, *, endpoint, target, timeout):
        calls.append(name)
        if name == "oneshot":
            raise translator.TranslateError("blocked", status=429)
        return [f"译:{t}" for t in texts]

    monkeypatch.setattr(translator, "_call_provider", fake)
    out = translator.__dict__["asyncio"].run(translator.translate_batch(["abc"])) if False else None
    out = asyncio.run(translator.translate_batch(["abc"]))
    assert out == ["译:abc"]
    assert calls == ["oneshot", "mymemory"]
    assert translator.LAST["provider"] == "mymemory"
    # 主通道进冷却，下一次直接跳过它
    assert [c["provider"] for c in translator.cooling()] == ["oneshot"]
    calls.clear()
    asyncio.run(translator.translate_batch(["def"]))
    assert calls == ["mymemory"]


def test_all_channels_down_raises_with_details(monkeypatch) -> None:
    async def fake(name, texts, *, endpoint, target, timeout):
        raise translator.TranslateError(f"{name} down", status=503)

    monkeypatch.setattr(translator, "_call_provider", fake)
    with pytest.raises(translator.TranslateError) as err:
        asyncio.run(translator.translate_batch(["abc"]))
    assert "oneshot down" in str(err.value) and "mymemory down" in str(err.value)


def test_parse_google_joins_segments() -> None:
    payload = b'[[["\u4f60\u597d","hello",null,null,10]],null,"en"]'
    assert translator._parse_google(payload) == "你好"


def test_parse_mymemory_handles_quota_and_text() -> None:
    assert translator._parse_mymemory(b'{"responseData":{"translatedText":"\u4f60\u597d"},"responseStatus":200}') == "你好"
    with pytest.raises(translator.TranslateError):
        translator._parse_mymemory(b'{"quotaFinished":true,"responseStatus":429}')


def test_translate_one_mixed_success_and_failure_keeps_backoff_until_clean_success(monkeypatch) -> None:
    h = "m" * 40
    _seed_source(h, "SSIS-858 新人 巨乳", source_id=9001)
    _seed_source(h, "SSIS-858 新人 巨乳", source_id=9002)
    translator.reset_pause()
    translate_worker.PAUSED_UNTIL = 0.0
    calls = 0

    async def mixed(texts, **kwargs):
        nonlocal calls
        calls += 1
        if calls == 1:
            return ["SSIS-858 新人出道 巨乳"]
        raise translator.TranslateError("too many requests", status=429, retry_after=5)

    monkeypatch.setattr(translator, "translate_batch", mixed)
    out = asyncio.run(translate_worker.translate_one(h))
    assert out["ok_count"] == 1 and out["failed_count"] == 0
    assert {i["status"] for i in out["items"]} == {"ok", "pending"}
    assert translator.FAILS == 1
    assert translator.PAUSED_UNTIL > time.time()
    assert translate_worker.PAUSED_UNTIL == translator.PAUSED_UNTIL
    assert translator.status()["paused"] is True
    assert translate_worker.status()["paused"] is True

    # A later call with only a real success clears both pause views.
    async def clean(texts, **kwargs):
        return ["SSIS-858 新人出道 巨乳"]

    monkeypatch.setattr(translator, "translate_batch", clean)
    _seed_source("n" * 40, "SSIS-858 新人 巨乳", source_id=9001)
    clean_out = asyncio.run(translate_worker.translate_one("n" * 40, source_id=9001))
    assert clean_out["ok"] is True
    assert translator.FAILS == 0
    assert translator.PAUSED_UNTIL == 0.0
    assert translate_worker.PAUSED_UNTIL == 0.0
    assert translator.status()["paused"] is False
    assert translate_worker.status()["paused"] is False


def test_translate_one_success_does_not_clear_newer_concurrent_failure(monkeypatch) -> None:
    h = "p" * 40
    _seed_source(h, "SSIS-858 新人 巨乳", source_id=9001)
    translator.reset_pause()
    translate_worker.PAUSED_UNTIL = 0.0

    async def concurrent_failure_then_success(texts, **kwargs):
        # Simulate another task recording a newer 429 while this provider call
        # is in flight; our later success must not overwrite it.
        translate_worker.record_failure("concurrent 429", status=429)
        return ["SSIS-858 新人出道 巨乳"]

    monkeypatch.setattr(translator, "translate_batch", concurrent_failure_then_success)
    out = asyncio.run(translate_worker.translate_one(h, source_id=9001))
    assert out["ok_count"] == 1
    assert translator.FAILS == 1
    assert translator.PAUSED_UNTIL > time.time()
    assert translate_worker.PAUSED_UNTIL == translator.PAUSED_UNTIL
    assert translator.status()["paused"] is True
    assert translate_worker.status()["paused"] is True


def test_auto_translate_success_clears_both_pause_views(monkeypatch) -> None:
    h = "q" * 40
    _seed_source(h, "SSIS-858 新人 巨乳", source_id=9001)
    translator.reset_pause()
    translate_worker.PAUSED_UNTIL = 0.0
    translate_worker.record_failure("synthetic 429", status=429)
    assert translator.PAUSED_UNTIL > time.time()
    assert translate_worker.PAUSED_UNTIL == translator.PAUSED_UNTIL

    async def ok_batch(texts, **kwargs):
        return ["SSIS-858 新人出道 巨乳"]

    monkeypatch.setattr(translator, "translate_batch", ok_batch)
    asyncio.run(translate_worker._translate_source_pairs([(9001, h, "SSIS-858 新人 巨乳")]))
    assert translator.FAILS == 0
    assert translator.PAUSED_UNTIL == 0.0
    assert translate_worker.PAUSED_UNTIL == 0.0
    assert translator.status()["paused"] is False
    assert translate_worker.status()["paused"] is False


def test_translate_one_mixed_success_and_ordinary_failure_keeps_existing_pause(monkeypatch) -> None:
    h = "r" * 40
    _seed_source(h, "SSIS-858 新人 巨乳", source_id=9001)
    _seed_source(h, "SSIS-858 新人 巨乳", source_id=9002)
    translator.reset_pause()
    translate_worker.PAUSED_UNTIL = 0.0
    for _ in range(3):
        translate_worker.record_failure("synthetic upstream", status=500)
    pause_before = translator.PAUSED_UNTIL
    assert translator.FAILS == 3 and pause_before > time.time()
    assert translate_worker.PAUSED_UNTIL == pause_before
    calls = 0

    async def mixed(texts, **kwargs):
        nonlocal calls
        calls += 1
        if calls == 1:
            return ["SSIS-858 新人出道 巨乳"]
        raise translator.TranslateError("upstream failed", status=500)

    monkeypatch.setattr(translator, "translate_batch", mixed)
    out = asyncio.run(translate_worker.translate_one(h))
    assert out["ok_count"] == 1 and out["failed_count"] == 1
    assert translator.FAILS == 4
    assert translator.PAUSED_UNTIL >= pause_before
    assert translate_worker.PAUSED_UNTIL == translator.PAUSED_UNTIL
    assert translator.status()["paused"] is True
    assert translate_worker.status()["paused"] is True
