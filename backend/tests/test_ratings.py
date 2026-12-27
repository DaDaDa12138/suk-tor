"""JavDB 评分：解析、体积无关的键、队列选择、限流退避。

跑测试时不出网：所有涉及 HTTP 的地方都 monkeypatch 掉，只验证「解析 + 落库 +
排队 + 退避」这套逻辑。真实抓取靠 `scripts/backfill_ratings.py` 手动跑。
"""
from __future__ import annotations

import asyncio
import re
import time

import pytest

from app import config, db, ratings, repo, settings_store, sites
from app.numbering import payload_key


def wipe() -> None:
    with db.session() as conn:
        conn.execute("DELETE FROM torrents")
        conn.execute("DELETE FROM source_items")
        conn.execute("DELETE FROM code_ratings")


@pytest.fixture()
def clean(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "COVER_DIR", tmp_path / "covers")
    (tmp_path / "covers").mkdir(parents=True, exist_ok=True)
    db.init_db()
    wipe()
    # 设置是全局的，前一例留下的退避/预算会串味
    settings_store.set_many({"rating.enabled": True, "rating.batch": 15,
                             "rating.delay_ms": 4000, "rating.daily_budget": 600,
                             "rating.ttl_days": 30, "rating.backoff_until": 0,
                             "rating.backoff_hits": 0, "rating.used_day": 0,
                             "rating.used_today": 0})
    yield
    wipe()


def _title_for(code_key: str) -> str:
    """库里的 key 是连写的，站点的标题是带分隔符的；upsert 只从标题推 key。"""
    m = re.fullmatch(r"([0-9]*[A-Z]+)(\d+)", code_key)
    return f"{m.group(1)}-{m.group(2)} 测试标题" if m else f"{code_key} 测试标题"


def _item(code_key: str, infohash: str, **kw) -> dict:
    item = {
        "infohash": infohash,
        "title": _title_for(code_key),
        "size_bytes": kw.pop("size_bytes", 5 * 1024**3),
        "seeders": kw.pop("seeders", 5),
        "leechers": 1,
        "completed": 3,
        "published_at": kw.pop("published_at", 1_700_000_000),
        "source_id": 1,
        "site": "javdb",
        "category_id": "1",
        "category_name": "有碼",
        "view_url": f"https://example.invalid/{infohash}",
        "magnet": "magnet:?xt=urn:btih:" + infohash,
        "code": _title_for(code_key).split(" ")[0],
        "code_key": code_key,
        "trusted": 0,
    }
    item.update(kw)
    return item


def _detail_html(code: str, score_text: str) -> str:
    return f"""
    <html><body>
      <div class="panel-block"><strong>番號:</strong>
        <span class="value">{code}</span></div>
      <div class="panel-block"><strong>評分:</strong>
        <span class="value"><span class="score-stars"><i class="icon-star"></i>×4</span>
        &nbsp;{score_text}</span></div>
    </body></html>
    """


# ---------------------------------------------------------------- 解析


def test_parse_rating_chinese_and_english():
    zh = sites.HTMLParser(_detail_html("MIGD-625", "4.53分, 由620人評價"))
    assert sites._parse_rating(zh) == (4.53, 620)

    en = sites.HTMLParser(_detail_html("MIGD-625", "4.4, by 143 users"))
    assert sites._parse_rating(en) == (4.4, 143)


def test_parse_rating_without_score_is_none():
    tree = sites.HTMLParser("<div class='panel-block'><strong>評分:</strong></div>")
    assert sites._parse_rating(tree) == (None, None)
    assert sites._parse_rating_info(tree)["status"] == "schema_changed"


def test_parse_rating_unknown_votes_and_thousands_separator():
    missing = sites.HTMLParser(_detail_html("MIGD-625", "4.4分"))
    info = sites._parse_rating_info(missing)
    assert info == {"score": 4.4, "votes": None, "status": "ok"}
    thousands = sites.HTMLParser(_detail_html("MIGD-625", "4.4分, 由1,234人評價"))
    assert sites._parse_rating_info(thousands)["votes"] == 1234


# ---------------------------------------------------------------- 落库


def test_set_rating_upsert_and_missing(clean):
    repo.set_rating("SSIS858", 4.53, 620, url="https://javdb.com/v/abc")
    row = repo.rating_of("SSIS858")
    assert float(row["score"]) == pytest.approx(4.53)
    assert int(row["votes"]) == 620
    assert row["status"] == "ok"

    # 第二次抓到时人数变了，分数也要跟着更新，而不是被忽略
    repo.set_rating("SSIS858", 4.61, 700)
    row = repo.rating_of("SSIS858")
    assert float(row["score"]) == pytest.approx(4.61)
    assert row["votes"] == 700
    assert row["attempts"] == 2
    # 这次没给 url，已有的 url 不能被冲成 NULL
    assert row["url"] == "https://javdb.com/v/abc"

    # 后续一次没有分数：只记录本次尝试为 missing，上次有效分数保留
    repo.set_rating("SSIS858", None, 0)
    row = repo.rating_of("SSIS858")
    assert row["status"] == "ok"
    assert row["attempt_status"] == "missing"
    assert float(row["score"]) == pytest.approx(4.61)
    assert row["votes"] == 700


def test_rating_stats_counts_by_status(clean):
    repo.set_rating("AAA111", 4.2, 30)
    repo.set_rating("BBB222", None, 0, status="missing")
    repo.set_rating("CCC333", None, 0, status="error")
    stats = repo.rating_stats()
    assert stats["rated"] == 1
    assert stats["missing"] == 1
    assert stats["error"] == 1
    assert stats["attempt_missing"] == 1
    assert stats["attempt_error"] == 1


# ---------------------------------------------------------------- 队列


def test_codes_needing_rating_skips_fresh_and_retries_errors(clean):
    repo.upsert_items([_item("AAA111", "a" * 40), _item("BBB222", "b" * 40),
                       _item("CCC333", "c" * 40)])
    repo.set_rating("AAA111", 4.2, 30)                     # 刚抓过，不该再排队
    repo.set_rating("BBB222", None, 0, status="error")      # 失败过：还要重试
    keys = [row["code_key"] for row in repo.codes_needing_rating(5, ttl_days=30)]
    assert "AAA111" not in keys
    assert "BBB222" in keys
    assert "CCC333" in keys


def test_codes_needing_rating_prefers_known_url(clean):
    repo.upsert_items([_item("AAA111", "a" * 40), _item("BBB222", "b" * 40)])
    repo.set_rating("AAA111", None, 0, status="error", url=None)
    with db.session() as conn:
        conn.execute("UPDATE code_ratings SET url = 'https://javdb.com/v/known' WHERE code_key = 'AAA111'")
    rows = repo.codes_needing_rating(2, ttl_days=30)
    assert rows[0]["code_key"] == "AAA111"       # 有详情页链接的排前面，省一次搜索
    assert rows[0]["url"] == "https://javdb.com/v/known"


def test_error_rows_come_back_after_error_ttl(clean):
    """attempts 用完不是终点：失败久了要重新排队（数据源的标题会写错）。"""
    repo.upsert_items([_item("AAA111", "a" * 40)])
    repo.set_rating("AAA111", None, 0, status="error")
    with db.session() as conn:
        conn.execute("UPDATE code_ratings SET attempts = 3, consecutive_failures = 3")
    assert not repo.codes_needing_rating(5, ttl_days=30, error_ttl_days=30)   # 刚失败，不重试
    with db.session() as conn:
        conn.execute("UPDATE code_ratings SET at = ?, attempted_at = ?", (int(time.time()) - 40 * 86400, int(time.time()) - 40 * 86400))
    assert repo.codes_needing_rating(5, ttl_days=30, error_ttl_days=30)       # 40 天前的事，再来一次
    assert not repo.codes_needing_rating(5, ttl_days=30, error_ttl_days=0)    # 0 = 永不重试


def test_codes_needing_rating_respects_ttl(clean):
    repo.upsert_items([_item("AAA111", "a" * 40)])
    repo.set_rating("AAA111", 4.2, 30)
    with db.session() as conn:
        conn.execute("UPDATE code_ratings SET at = ?, attempted_at = ?", (int(time.time()) - 40 * 86400, int(time.time()) - 40 * 86400))
    assert repo.codes_needing_rating(5, ttl_days=30)          # 过期了要重抓
    assert not repo.codes_needing_rating(5, ttl_days=90)      # 90 天有效期内不抓


# ---------------------------------------------------------------- 补抓与限流


def test_format_code_for_search(clean):
    assert ratings.format_code("REAL906") == "REAL-906"
    assert ratings.format_code("FC24920518") == "FC2-PPV-4920518"
    assert ratings.format_code("SSIS-858") == "SSIS-858"


def test_backfill_writes_rating_from_search(clean, monkeypatch):
    repo.upsert_items([_item("REAL906", "a" * 40)])

    async def fake_search(code_key, **_kwargs):
        return ["https://javdb.com/v/real906"]

    async def fake_get(url, **_kwargs):
        assert url == "https://javdb.com/v/real906"
        return _detail_html("REAL-906", "4.7分, 由88人評價")

    monkeypatch.setattr(ratings, "_search_urls", fake_search)
    monkeypatch.setattr(ratings, "_get", fake_get)
    monkeypatch.setattr(ratings, "_delay", lambda: 0.0)
    settings_store.set_many({"rating.used_day": ratings._today(), "rating.used_today": 0})

    out = asyncio.run(ratings.backfill(5))
    assert out["ok"] == 1 and out["blocked"] is False
    row = repo.rating_of("REAL906")
    assert row["status"] == "ok"
    assert float(row["score"]) == pytest.approx(4.7)
    assert row["votes"] == 88
    assert row["url"] == "https://javdb.com/v/real906"


def test_backfill_skips_wrong_code(clean, monkeypatch):
    """搜索结果第一条经常是合集：番号对不上就不能把它的分数安上去。"""
    repo.upsert_items([_item("REAL906", "a" * 40)])

    async def fake_search(code_key, **_kwargs):
        return ["https://javdb.com/v/wrong"]

    async def fake_get(url, **_kwargs):
        return _detail_html("OTHER-111", "4.9分, 由10人評價")

    monkeypatch.setattr(ratings, "_search_urls", fake_search)
    monkeypatch.setattr(ratings, "_get", fake_get)
    settings_store.set_many({"rating.used_day": ratings._today(), "rating.used_today": 0})

    out = asyncio.run(ratings.backfill(5))
    assert out["ok"] == 0 and out["error"] == 1
    assert repo.rating_of("REAL906")["status"] == "error"


@pytest.mark.parametrize(
    ("expected", "found", "same"),
    [
        ("SCUTE1585", "scute-1585", True),
        ("SCUTE1585", "scute-1585-yuna", False),
        ("CREAM1585", "CREAM-1585-YUNA", False),
        ("SIRO57", "SIRO5715", False),
        ("REAL906", "OTHER-111", False),
        ("REAL906", "REAL-906", True),
        ("300MIUM1456", "MIUM-1456", False),
        ("SSNI392", "NI-392", False),
        ("", "REAL-906", False),
        ("REAL906", "", False),
    ],
)
def test_same_code_is_exact_normalized_identity_only(expected, found, same):
    assert ratings._same_code(expected, found) is same


def test_backfill_marks_login_page_without_retry(clean, monkeypatch):
    """无码 / FC2 的详情页匿名叫 302 到 /login：整页没有 panel-block，记成 login 不再重试。"""
    repo.upsert_items([_item("REAL906", "a" * 40)])

    async def fake_search(code_key, **_kwargs):
        return ["https://javdb.com/v/needslogin"]

    async def fake_get(url, **_kwargs):
        return "<html><head><title>登入 | JavDB</title></head><body><form></form></body></html>"

    monkeypatch.setattr(ratings, "_search_urls", fake_search)
    monkeypatch.setattr(ratings, "_get", fake_get)
    settings_store.set_many({"rating.used_day": ratings._today(), "rating.used_today": 0})

    out = asyncio.run(ratings.backfill(5))
    assert out["login"] == 1
    assert repo.rating_of("REAL906")["status"] == "login"
    # login 不再排队：下一轮不该再挑到它
    assert not repo.codes_needing_rating(5, ttl_days=30)


def test_search_block_does_not_stop_known_url_rows(clean, monkeypatch):
    """搜索端点 403 时，只要还有「已知详情页链接」的番号，就该继续抓而不是整轮停手。"""
    repo.upsert_items([
        _item("AAA111", "a" * 40, view_url="https://javdb.com/v/known1"),
        _item("BBB222", "b" * 40, view_url="https://javdb.com/v/known2"),
        _item("CCC333", "c" * 40),
    ])
    async def fake_search(code_key, **_kwargs):
        raise ratings.Blocked("403", search=True)

    async def fake_get(url, **_kwargs):
        return _detail_html("AAA-111", "4.4, by 143 users")

    monkeypatch.setattr(ratings, "_search_urls", fake_search)
    monkeypatch.setattr(ratings, "_get", fake_get)
    settings_store.set_many({"rating.used_day": ratings._today(), "rating.used_today": 0,
                             "rating.backoff_until": 0, "rating.backoff_hits": 0})

    out = asyncio.run(ratings.backfill(2))
    assert out["tried"] == 2
    assert out["blocked"] is False
    assert settings_store.get("rating.backoff_until", 0) == 0


def test_get_treats_401_as_auth_block_and_gate(clean, monkeypatch):
    """401 与 403/429/451 一样是明确访问限制，不能记成普通 error 后继续重试。"""
    import httpx

    from app import collect_reasons as cr

    settings_store.set_many({"collect.site_gates": {}, "rating.used_day": ratings._today(),
                             "rating.used_today": 0, "rating.backoff_until": 0,
                             "rating.backoff_hits": 0})
    req = httpx.Request("GET", "https://javdb.com/v/example")
    resp = httpx.Response(401, request=req)

    async def fake_get(*_args, **_kwargs):
        raise httpx.HTTPStatusError("401 Unauthorized", request=req, response=resp)

    monkeypatch.setattr(ratings.net, "get", fake_get)
    try:
        with pytest.raises(ratings.Blocked):
            asyncio.run(ratings._get("https://javdb.com/v/example"))
        gate = cr.get_gate("javdb")
        assert gate and gate["reason"] == "auth_fail"
        assert settings_store.get("rating.backoff_until", 0) > int(time.time())
    finally:
        settings_store.set_many({"collect.site_gates": {}, "rating.backoff_until": 0,
                                 "rating.backoff_hits": 0})


def _status_error(status: int, final_url: str):
    import httpx

    req = httpx.Request("GET", final_url)
    resp = httpx.Response(status, request=req)
    return httpx.HTTPStatusError(f"{status} error", request=req, response=resp)


def _reset_rating_gate_settings() -> None:
    settings_store.set_many({"collect.site_gates": {}, "rating.used_day": ratings._today(),
                             "rating.used_today": 0, "rating.backoff_until": 0,
                             "rating.backoff_hits": 0})


@pytest.mark.parametrize(
    ("url", "status", "gate_reason"),
    [
        ("https://javdb.com/v/x", 401, "auth_fail"),
        ("https://www.javdb.com/v/x", 429, "rate_limited"),
        ("https://sub.javdb.com/v/x", 451, "auth_fail"),
        ("https://javdb.com./v/x", 403, "auth_fail"),
    ],
)
def test_get_gate_only_for_trusted_javdb_response_hosts(
    clean, monkeypatch, url: str, status: int, gate_reason: str
):
    from app import collect_reasons as cr

    _reset_rating_gate_settings()
    exc = _status_error(status, url)

    async def fake_get(*_args, **_kwargs):
        raise exc

    monkeypatch.setattr(ratings.net, "get", fake_get)
    try:
        with pytest.raises(ratings.Blocked):
            asyncio.run(ratings._get(url))
        gate = cr.get_gate("javdb")
        assert gate and gate["reason"] == gate_reason
        assert settings_store.get("rating.backoff_until", 0) > int(time.time())
    finally:
        settings_store.set_many({"collect.site_gates": {}, "rating.backoff_until": 0,
                                 "rating.backoff_hits": 0})


@pytest.mark.parametrize(
    "url",
    [
        "https://eviljavdb.com/v/x",
        "https://javdb.com.evil.test/v/x",
        "https://notjavdb.com/javdb.com/v/x",
        "https://javdb.com@evil.test/v/x",
    ],
)
def test_get_does_not_gate_for_non_javdb_response_host(clean, monkeypatch, url: str):
    from app import collect_reasons as cr

    _reset_rating_gate_settings()
    exc = _status_error(403, url)

    async def fake_get(*_args, **_kwargs):
        raise exc

    monkeypatch.setattr(ratings.net, "get", fake_get)
    try:
        with pytest.raises(ratings.Blocked):
            asyncio.run(ratings._get(url))
        assert cr.get_gate("javdb") is None
        assert settings_store.get("rating.backoff_until", 0) > int(time.time())
    finally:
        settings_store.set_many({"collect.site_gates": {}, "rating.backoff_until": 0,
                                 "rating.backoff_hits": 0})


def test_get_uses_actual_response_url_after_redirect(clean, monkeypatch):
    from app import collect_reasons as cr

    # JavDB 请求重定向到外部主机后收到 403：不能污染 JavDB 站点闸门，但保留评分退避。
    _reset_rating_gate_settings()
    exc = _status_error(403, "https://cdn.example.test/v/x")

    async def fake_external(*_args, **_kwargs):
        raise exc

    monkeypatch.setattr(ratings.net, "get", fake_external)
    try:
        with pytest.raises(ratings.Blocked):
            asyncio.run(ratings._get("https://javdb.com/v/x"))
        assert cr.get_gate("javdb") is None
        assert settings_store.get("rating.backoff_until", 0) > int(time.time())
    finally:
        settings_store.set_many({"collect.site_gates": {}, "rating.backoff_until": 0,
                                 "rating.backoff_hits": 0})

    # 反向：外部请求重定向到 JavDB 后收到 403，按最终响应主机设置站点闸门。
    _reset_rating_gate_settings()
    exc2 = _status_error(403, "https://javdb.com/v/x")

    async def fake_javdb(*_args, **_kwargs):
        raise exc2

    monkeypatch.setattr(ratings.net, "get", fake_javdb)
    try:
        with pytest.raises(ratings.Blocked):
            asyncio.run(ratings._get("https://cdn.example.test/redirect"))
        gate = cr.get_gate("javdb")
        assert gate and gate["reason"] == "auth_fail"
    finally:
        settings_store.set_many({"collect.site_gates": {}, "rating.backoff_until": 0,
                                 "rating.backoff_hits": 0})


def test_fetch_one_respects_site_gate_after_backoff_expires(clean, monkeypatch):
    """评分退避先到期时，JavDB 站点闸门仍在冷却也不能发请求。"""
    from app import collect_reasons as cr

    now = int(time.time())
    settings_store.set_many({"collect.site_gates": {}, "rating.backoff_until": now - 5,
                             "rating.backoff_hits": 0})
    cr.set_gate("javdb", "rate_limited", retry_after=300, stage="metadata-rating", now=now)
    called: list[int] = []

    async def must_not_fetch(*_args, **_kwargs):
        called.append(1)
        raise AssertionError("site gate must block before any network request")

    monkeypatch.setattr(ratings, "_fetch_once", must_not_fetch)
    try:
        with pytest.raises(ratings.Blocked) as exc:
            asyncio.run(ratings.fetch_one("REAL906", url="https://javdb.com/v/x"))
        assert called == []
        assert exc.value.retry_after >= 295
        assert ratings.blocked_remaining(now) >= 295
    finally:
        settings_store.set_many({"collect.site_gates": {}, "rating.backoff_until": 0,
                                 "rating.backoff_hits": 0})


def test_effective_block_remaining_uses_longer_of_backoff_and_gate(clean):
    from app import collect_reasons as cr

    now = int(time.time())
    try:
        settings_store.set_many({"collect.site_gates": {}, "rating.backoff_until": now + 120,
                                 "rating.backoff_hits": 1})
        cr.set_gate("javdb", "rate_limited", retry_after=300, stage="metadata-rating", now=now)
        assert 298 <= ratings.blocked_remaining(now) <= 300

        settings_store.set_many({"collect.site_gates": {}, "rating.backoff_until": now + 300,
                                 "rating.backoff_hits": 1})
        cr.set_gate("javdb", "rate_limited", retry_after=120, stage="metadata-rating", now=now)
        assert 298 <= ratings.blocked_remaining(now) <= 300
    finally:
        settings_store.set_many({"collect.site_gates": {}, "rating.backoff_until": 0,
                                 "rating.backoff_hits": 0})


def test_manual_rating_endpoint_reports_longer_gate_wait(clean, monkeypatch):
    import httpx

    from app import collect_reasons as cr
    from app.main import app

    now = int(time.time())
    settings_store.set_many({"collect.site_gates": {}, "rating.backoff_until": now + 120,
                             "rating.backoff_hits": 1})
    cr.set_gate("javdb", "rate_limited", retry_after=300, stage="metadata-rating", now=now)

    async def must_not_fetch(*_args, **_kwargs):
        raise AssertionError("manual rating endpoint must not reach network while gated")

    monkeypatch.setattr(ratings, "_fetch_once", must_not_fetch)

    async def call():
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://suk.test") as client:
            return await client.post("/api/ratings/REAL906")

    try:
        resp = asyncio.run(call())
        assert resp.status_code == 429
        detail = resp.json()["detail"]
        nums = [int(x) for x in re.findall(r"\d+", detail)]
        assert nums and 295 <= nums[-1] <= 300
    finally:
        settings_store.set_many({"collect.site_gates": {}, "rating.backoff_until": 0,
                                 "rating.backoff_hits": 0})


def test_backfill_uses_longer_of_backoff_and_gate(clean):
    from app import collect_reasons as cr

    now = int(time.time())
    settings_store.set_many({"collect.site_gates": {}, "rating.backoff_until": now + 300,
                             "rating.backoff_hits": 1, "rating.used_day": ratings._today(),
                             "rating.used_today": 0})
    cr.set_gate("javdb", "rate_limited", retry_after=120, stage="metadata-rating", now=now)
    try:
        out = asyncio.run(ratings.backfill(5))
        assert out["blocked"] is True
        nums = [int(x) for x in re.findall(r"\d+", out["reason"])]
        assert nums and nums[-1] >= 295
    finally:
        settings_store.set_many({"collect.site_gates": {}, "rating.backoff_until": 0,
                                 "rating.backoff_hits": 0})


def test_backfill_sets_backoff_when_blocked(clean, monkeypatch):
    repo.upsert_items([_item("REAL906", "a" * 40)])

    async def fake_search(code_key, **_kwargs):
        return ["https://javdb.com/v/real906"]

    async def fake_get(url, **_kwargs):
        raise ratings.Blocked("403")

    monkeypatch.setattr(ratings, "_search_urls", fake_search)
    monkeypatch.setattr(ratings, "_get", fake_get)
    settings_store.set_many({"rating.used_day": ratings._today(), "rating.used_today": 0,
                             "rating.backoff_until": 0, "rating.backoff_hits": 0})

    out = asyncio.run(ratings.backfill(5))
    assert out["blocked"] is True
    assert settings_store.get("rating.backoff_until", 0) > time.time()
    # 退避期间再调用直接返回，不发请求
    again = asyncio.run(ratings.backfill(5))
    assert again["tried"] == 0 and again["blocked"] is True


def test_backfill_stops_when_disabled(clean):
    settings_store.set_many({"rating.enabled": False})
    out = asyncio.run(ratings.backfill(5))
    assert out["tried"] == 0
    assert "关闭" in out["reason"]
    settings_store.set_many({"rating.enabled": True})


def test_backfill_respects_daily_budget(clean):
    settings_store.set_many({"rating.used_day": ratings._today(), "rating.used_today": 600,
                             "rating.daily_budget": 600})
    out = asyncio.run(ratings.backfill(5))
    assert out["tried"] == 0
    assert "预算" in out["reason"]


# ---------------------------------------------------------------- 与列表/接口的衔接


def test_feed_rows_carry_rating_and_sort(clean):
    repo.upsert_items([_item("AAA111", "a" * 40), _item("BBB222", "b" * 40)])
    repo.set_rating("AAA111", 4.2, 30)
    rows, total = repo.list_torrents(limit=10, sort="rating")
    assert total == 2
    assert [row["code_key"] for row in rows] == ["AAA111", "BBB222"]
    assert float(rows[0]["rating"]) == pytest.approx(4.2)
    assert rows[1]["rating"] is None


def test_payload_key_still_works_with_rating(clean):
    """评分是按番号存的，跟「同一份文件」的体积桶互不影响。"""
    assert payload_key("AAA111", "a" * 40, 5 * 1024**3) == payload_key("AAA111", "b" * 40, 5 * 1024**3)


def test_transport_error_swaps_node_instead_of_direct(clean, monkeypatch):
    """代理节点自己挂了要换节点重试——不能退回直连，本机出口早被 javdb 记过。"""
    import httpx

    from app import proxy_pool

    repo.upsert_items([_item("REAL906", "a" * 40)])
    calls: list[str] = []
    rotated: list[str] = []

    async def fake_search(code_key, **_kwargs):
        return ["https://javdb.com/v/real906"]

    async def fake_get(url, **kwargs):
        calls.append(url)
        if len(calls) == 1:
            raise httpx.ConnectError("proxy down")
        return _detail_html("REAL-906", "4.5分, 由100人評價")

    async def fake_on_block(slot, code=None):
        rotated.append(slot)
        return "node-b"

    monkeypatch.setattr(ratings, "_search_urls", fake_search)
    monkeypatch.setattr(ratings, "_get", fake_get)
    monkeypatch.setattr(proxy_pool, "on_block", fake_on_block)
    settings_store.set_many({"rating.used_day": ratings._today(), "rating.used_today": 0})

    row = asyncio.run(ratings.fetch_one("REAL906", proxy="http://127.0.0.1:17901", slot="suk-01"))
    assert row["status"] == "ok"
    assert rotated == ["suk-01"]
    assert len(calls) == 2
