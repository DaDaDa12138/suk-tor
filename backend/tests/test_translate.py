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
    translate_worker._queued.clear()
    while True:
        try:
            translate_worker._q().get_nowait()
        except asyncio.QueueEmpty:
            break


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


def test_worker_marks_ok_and_skip(monkeypatch) -> None:
    _seed("a" * 40, "SSIS-858 新人 巨乳")
    _seed("b" * 40, "SSIS-858 新人 巨乳")
    pairs = [(row["infohash"], row["title"]) for row in repo.translation_targets(["a" * 40, "b" * 40])]
    assert len(pairs) == 2

    async def fake_batch(texts, **kwargs):
        return ["SSIS-858 新人出道 巨乳", texts[1]]  # 第二条原样返回 → skip

    monkeypatch.setattr(translator, "translate_batch", fake_batch)
    asyncio.run(translate_worker._translate_pairs(pairs))

    first = repo.get("a" * 40)
    second = repo.get("b" * 40)
    assert first["title_zh"] == "SSIS-858 新人出道 巨乳"
    assert first["title_zh_status"] == "ok"
    assert second["title_zh"] is None
    assert second["title_zh_status"] == "skip"


def test_worker_gives_up_after_five_failures(monkeypatch) -> None:
    _seed("c" * 40, "SSIS-858 新人 巨乳")

    async def fake_batch(texts, **kwargs):
        raise translator.TranslateError("boom")

    monkeypatch.setattr(translator, "translate_batch", fake_batch)
    for _ in range(5):
        with db.session() as conn:
            conn.execute(
                "UPDATE torrents SET title_zh_status='pending' WHERE infohash=?", ("c" * 40,)
            )
        asyncio.run(translate_worker._translate_pairs([("c" * 40, "SSIS-858 新人 巨乳")]))

    row = repo.get("c" * 40)
    assert row["title_zh_attempts"] == 5
    assert row["title_zh_status"] == "giveup"


def test_retranslate_when_source_title_changes() -> None:
    _seed("d" * 40, "SSIS-858 旧标题")
    repo.set_translation("d" * 40, "SSIS-858 旧译名", status="ok",
                         src_hash=repo.title_hash("SSIS-858 旧标题"))
    assert repo.get("d" * 40)["title_zh"] == "SSIS-858 旧译名"

    _seed("d" * 40, "SSIS-858 新标题")
    row = repo.get("d" * 40)
    assert row["title_zh"] is None
    assert row["title_zh_status"] == "pending"
    assert row["title_zh_attempts"] == 0


def test_search_matches_chinese_title() -> None:
    _seed("e" * 40, "SSIS-858 新人 巨乳")
    repo.set_translation("e" * 40, "SSIS-858 初恋 巨乳", status="ok",
                         src_hash=repo.title_hash("SSIS-858 新人 巨乳"))

    short, _total = repo.list_torrents(query="初恋")  # 2 字 → LIKE 分支
    assert [r["infohash"] for r in short] == ["e" * 40]

    long_rows, _ = repo.list_torrents(query="初恋 巨乳")  # ≥3 字 → FTS trigram
    assert [r["infohash"] for r in long_rows] == ["e" * 40]


def test_lang_zh_only_returns_translated() -> None:
    _seed("f" * 40, "SSIS-858 已翻译")
    _seed("g" * 40, "SSIS-858 没翻译")
    repo.set_translation("f" * 40, "SSIS-858 已翻译", status="ok",
                         src_hash=repo.title_hash("SSIS-858 已翻译"))
    rows, total = repo.list_torrents(lang="zh")
    assert [r["infohash"] for r in rows] == ["f" * 40]
    assert total == 1


def test_api_translate_status_and_run() -> None:
    _seed("h" * 40, "SSIS-858 新人 巨乳")
    body = call("GET", "/api/translate").json()
    assert body["status"]["provider"] == "oneshot"
    assert {p["key"] for p in body["providers"]} == {"oneshot", "deeplx", "off"}
    assert body["targets"][0]["key"] == "zh-Hans"
    assert "queued" in body["worker"]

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


def test_api_translate_one_torrent(monkeypatch) -> None:
    _seed("i" * 40, "SSIS-858 新人 巨乳")

    async def fake_batch(texts, **kwargs):
        return ["SSIS-858 新人出道 巨乳"]

    monkeypatch.setattr(translator, "translate_batch", fake_batch)
    body = call("POST", "/api/torrents/" + "i" * 40 + "/translate").json()
    assert body["ok"] is True
    assert repo.get("i" * 40)["title_zh"] == "SSIS-858 新人出道 巨乳"


def test_fts_table_has_title_zh_column() -> None:
    with db.session() as conn:
        cols = [r["name"] for r in conn.execute("PRAGMA table_info(torrents_fts)").fetchall()]
    assert "title_zh" in cols


def test_worker_requeues_on_429_without_burning_attempts(monkeypatch) -> None:
    _seed("j" * 40, "SSIS-858 新人 巨乳")

    async def fake_batch(texts, **kwargs):
        raise translator.TranslateError("too many requests", status=429, retry_after=5)

    monkeypatch.setattr(translator, "translate_batch", fake_batch)
    asyncio.run(translate_worker._translate_pairs([("j" * 40, "SSIS-858 新人 巨乳")]))

    row = repo.get("j" * 40)
    assert not row["title_zh_attempts"]
    assert row["title_zh_status"] == "pending"
    assert translate_worker.queue_size() >= 1
    assert translator.PAUSED_UNTIL > time.time()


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
