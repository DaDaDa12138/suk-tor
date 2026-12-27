from __future__ import annotations

import asyncio
import json

import pytest

from app import sites


def _run(coro):
    return asyncio.run(coro)


KN = {
    "hits": [
        {
            "title": "FC2PPV-4995343 &amp; more",
            "hash": "E1E76F7216D81E7A68896A4545034BA8509140D9",
            "magnetUrl": "magnet:?xt=urn:btih:4HTW64QW3APHU2EJNJCUKA2LVBIJCQGZ",
            "bytes": 4470000000,
            "date": "2026-10-30T09:09:02+00:00",
            "seeders": 4,
            "peers": 9,
            "grabs": 12,
            "category": "XXX / Video",
            "categoryId": [5001000, 5000000],
            "details": "https://www.tokyotosho.info/details.php?id=2133172",
        },
        {"title": "bad", "hash": "short", "bytes": 1},
    ]
}
TPB = [
    {
        "id": "123",
        "name": "The Hottest Girls In Porn 3",
        "info_hash": "4C2DF74893FF4A1C0DCB24A1447C8A359FCE3262",
        "leechers": "12",
        "seeders": "369",
        "size": "3696203513",
        "added": "1793552748",
        "category": "502",
    },
    {"id": "0", "name": "No results returned", "info_hash": "0" * 40},
]
RSS = """<?xml version="1.0"?><rss version="2.0" xmlns:torrent="https://example.org/torrent">
<channel><item>
<title>Hentai Pack 01</title>
<link>https://example.org/download/1.torrent</link>
<category>Hentai</category>
<description><![CDATA[<a href="magnet:?xt=urn:btih:MFRGGZDFMZTWQ2LKNNWG23TPOBYXE43U">magnet</a>
<size>123456</size><torrent:seeders>7</torrent:seeders>]]></description>
<pubDate>Tue, 10 Nov 2026 13:02:00 GMT</pubDate>
</item></channel></rss>"""


@pytest.fixture(autouse=True)
def _no_net(monkeypatch):
    async def fake_get(url, **kwargs):
        if "knaben" in url:
            return json.dumps(KN).encode(), "application/json", url
        if "apibay" in url:
            return json.dumps(TPB).encode(), "application/json", url
        return RSS.encode(), "application/rss+xml", url

    monkeypatch.setattr(sites.net, "get", fake_get)


def test_knaben_maps_fields():
    items = _run(sites.fetch("knaben", {"url": "https://api.knaben.org/v1", "params": {}}, limit=10))
    assert len(items) == 1  # 第二条 hash 不合法被丢掉
    item = items[0]
    assert item["infohash"] == "e1e76f7216d81e7a68896a4545034ba8509140d9"
    assert item["title"] == "FC2PPV-4995343 & more"  # HTML 实体已还原
    assert item["size_bytes"] == 4470000000
    assert item["seeders"] == 4
    assert item["leechers"] == 9
    assert item["category_name"] == "XXX / Video"
    assert item["published_at"] == 1793351342


def test_apibay_maps_fields_and_skips_empty_row():
    items = _run(sites.fetch("apibay", {"url": "https://apibay.org/q.php", "params": {"query": "porn"}}, limit=10))
    assert len(items) == 1
    item = items[0]
    assert item["infohash"] == "4c2df74893ff4a1c0dcb24a1447c8a359fce3262"
    assert item["category_name"] == "Porn / Movies"
    assert item["seeders"] == 369
    assert item["published_at"] == 1793552748


def test_generic_rss_reads_base32_magnet_and_size():
    items = sites.parse_generic_rss(RSS)
    assert len(items) == 1
    item = items[0]
    assert item["infohash"] == "6162636465666768696a6b6c6d6e6f7071727374"
    # <size> 字段是可信体积；enclosure length 只是附件字节数，不能当视频体积
    assert item["size_bytes"] == 123456
    assert item["seeders"] == 7
    assert item["category_name"] == "Hentai"


def test_unknown_kind_raises():
    with pytest.raises(ValueError):
        _run(sites.fetch("nope", {}, limit=1))


def test_presets_are_valid():
    assert len(sites.PRESETS) >= 3
    for preset in sites.PRESETS:
        assert preset["kind"] in sites.KINDS
        assert preset["key"] and preset["name"] and preset["note"]


LIST_HTML = """
<html><body><div class="movie-list">
  <a href="/v/AAA111" class="box" title="first">
    <div class="cover"><img src="https://c0.jdbstatic.com/covers/aa/AAA111.jpg"></div>
    <div class="video-title"><strong>SSIS-858</strong> タイトル one</div>
    <div class="meta">2026-10-06</div>
    <div class="tags has-addons"><span class="tag is-success">含磁鏈</span><span class="tag is-info">今日新種</span></div>
  </a>
  <a href="/v/BBB222" class="box" title="second">
    <div class="cover"><img src="https://c0.jdbstatic.com/covers/bb/BBB222.jpg"></div>
    <div class="video-title"><strong>ABW-249</strong> タイトル two</div>
    <div class="meta">10/07/2026</div>
    <div class="tags has-addons"><span class="tag is-info">Today</span></div>
  </a>
</div></body></html>
"""

DETAIL_HTML = """
<html><body>
  <h2 class="title">SSIS-858タイトル one</h2>
  <div class="panel-block"><strong>番號:</strong><span class="value">SSIS-858</span></div>
  <div class="magnet-name">
    <div class="item odd" data-size="4951" data-files="2" data-date="20261103">
      <a href="magnet:?xt=urn:btih:6c94bd28d2ad120c0634889463283552dd88afe3&amp;dn=x">
        <span class="name">x</span>
        <div class="tags"><span class="tag is-primary">高清</span><span class="tag is-warning">字幕</span></div>
      </a>
    </div>
  </div>
  <div class="panel-block"><strong>片商:</strong><span class="value"><a href="/makers/5458">DAHLIA</a></span></div>
  <div class="panel-block"><strong>類別:</strong><span class="value">
    <a href="/tags?c4=17">巨乳</a>, <a href="/tags?c7=28">單體作品</a>
  </span></div>
  <a class="navbar-link" href="/tags?c10=1">類別</a>
  <a class="navbar-item" href="/tags/uncensored?c10=1">無碼</a>
</body></html>
"""


def test_javdb_parses_list_and_detail(monkeypatch):
    calls = []

    async def fake_get(url, **kwargs):
        calls.append(url)
        if "/v/" in url:
            return DETAIL_HTML.encode(), "text/html", url
        return LIST_HTML.encode(), "text/html", url

    monkeypatch.setattr(sites.net, "get", fake_get)
    items = asyncio.run(
        sites.fetch("javdb", {"kind": "javdb", "params": {"scope": "censored", "pages": 1, "magnet_only": True}})
    )

    # 第二条没有「含磁鏈 / DL」标签，默认跳过
    assert len(items) == 1
    item = items[0]
    assert item["infohash"] == "6c94bd28d2ad120c0634889463283552dd88afe3"
    assert item["title"].startswith("SSIS-858 ")
    assert item["size_bytes"] == 4951 * 1024 * 1024
    assert item["desc_text"].startswith('<p><img src="https://c0.jdbstatic.com/covers/aa/AAA111.jpg"')
    assert item["view_url"] == "https://javdb.com/v/AAA111"
    assert any("censored?page=1" in url for url in calls)
    # 标签来自磁力块（高清/字幕）+ 详情页「類別」行，导航里的 /tags?c10=1 不算
    assert item["tags"] == ["高清", "字幕", "巨乳", "單體作品"]
    assert item["maker"] == "DAHLIA"
    assert item["category_id"] == "censored"
    assert item["category_name"] == "有碼"


def test_javdb_skips_known_codes(monkeypatch):
    async def fake_get(url, **kwargs):
        return LIST_HTML.encode(), "text/html", url

    monkeypatch.setattr(sites.net, "get", fake_get)
    items = asyncio.run(
        sites.fetch("javdb", {"kind": "javdb", "params": {"scope": "censored", "pages": 1}},
                    has_code=lambda code: code == "SSIS-858")
    )
    assert items == []


def test_javdb_accepts_english_date_format():
    assert sites._date_to_ts("10/06/2026") == sites._date_to_ts("2026-10-06")
    assert sites._date_to_ts("2026/10/06") == sites._date_to_ts("2026-10-06")


FRESH_HTML = """
<html><body><div class="movie-list">
  <a href="/v/AAA111" class="box">
    <div class="cover"><img src="https://c0.jdbstatic.com/covers/aa/AAA111.jpg"></div>
    <div class="video-title"><strong>SSIS-858</strong> today</div>
    <div class="meta">2026-10-06</div>
    <div class="tags"><span class="tag is-success">含磁鏈</span><span class="tag is-info">今日首種</span></div>
  </a>
  <a href="/v/BBB222" class="box">
    <div class="cover"><img src="https://c0.jdbstatic.com/covers/bb/BBB222.jpg"></div>
    <div class="video-title"><strong>ABW-249</strong> old</div>
    <div class="meta">2026-09-01</div>
    <div class="tags"><span class="tag is-success">含磁鏈</span></div>
  </a>
</div></body></html>
"""


def test_javdb_fresh_only_keeps_today_tags(monkeypatch):
    seen: list[dict] = []

    async def fake_get(url, **kwargs):
        seen.append(kwargs.get("headers") or {})
        if "/v/" in url:
            return DETAIL_HTML.encode(), "text/html", url
        return FRESH_HTML.encode(), "text/html", url

    monkeypatch.setattr(sites.net, "get", fake_get)
    items = asyncio.run(
        sites.fetch(
            "javdb",
            {"kind": "javdb", "params": {"scope": "censored", "pages": 1, "fresh_only": True, "cookie": "sess=abc"}},
        )
    )
    assert [i["title"].split()[0] for i in items] == ["SSIS-858"]
    # Cookie 透传到每一跳
    assert all(h.get("Cookie") == "sess=abc" for h in seen)


def test_javdb_fetches_details_even_without_tag(monkeypatch):
    """列表页没有「含磁鏈」标签的条目，详情页其实也有磁力——默认不再跳过。"""
    async def fake_get(url, **kwargs):
        if "/v/" in url:
            code = "ABW-249" if "BBB222" in url else "SSIS-858"
            return DETAIL_HTML.replace("SSIS-858", code).encode(), "text/html", url
        return LIST_HTML.encode(), "text/html", url

    monkeypatch.setattr(sites.net, "get", fake_get)
    items = asyncio.run(sites.fetch("javdb", {"kind": "javdb", "params": {"scope": "censored", "pages": 1}}))
    assert len(items) == 2


def test_javdb_parses_every_magnet_row_independently(monkeypatch):
    detail = """
    <html><body><h2 class="title">SSIS-858 x</h2><div class="magnet-name">
      <div class="item" data-size="1200"><a href="magnet:?xt=urn:btih:aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa">sd</a></div>
      <div class="item" data-size="9800"><a href="magnet:?xt=urn:btih:bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb">hd</a></div>
    </div></body></html>
    """

    async def fake_get(url, **kwargs):
        if "/v/" in url:
            return detail.encode(), "text/html", url
        return LIST_HTML.encode(), "text/html", url

    monkeypatch.setattr(sites.net, "get", fake_get)
    items = asyncio.run(sites.fetch("javdb", {"kind": "javdb", "params": {"scope": "censored", "pages": 1}}))
    by_hash = {item["infohash"]: item for item in items}
    assert set(by_hash) == {"a" * 40, "b" * 40}
    assert by_hash["a" * 40]["size_bytes"] == 1200 * 1024 * 1024
    assert by_hash["b" * 40]["size_bytes"] == 9800 * 1024 * 1024


def test_javdb_accepts_arbitrary_list_path(monkeypatch):
    seen: list[str] = []

    async def fake_get(url, **kwargs):
        seen.append(url)
        return LIST_HTML.encode(), "text/html", url

    monkeypatch.setattr(sites.net, "get", fake_get)
    asyncio.run(
        sites.fetch("javdb", {"kind": "javdb", "params": {"path": "/makers/abc", "pages": 2, "magnet_only": True}})
    )
    assert seen[0] == "https://javdb.com/makers/abc?page=1"
    assert seen[1] == "https://javdb.com/makers/abc?page=2"


def test_javdb_prefers_global_cookie_over_source_copy(monkeypatch):
    seen = []

    async def fake_get(url, **kwargs):
        seen.append((url, (kwargs.get("headers") or {}).get("Cookie")))
        if "/v/" in url:
            return DETAIL_HTML.encode(), "text/html", url
        return LIST_HTML.encode(), "text/html", url

    monkeypatch.setattr(sites.net, "get", fake_get)
    items = asyncio.run(
        sites.fetch(
            "javdb",
            {"kind": "javdb", "params": {"scope": "censored", "pages": 1, "cookie": "_jdb_session=stale"}},
            limit=5,
            cookie="_jdb_session=fresh",
        )
    )
    assert items
    # 全局（会自动续期）的 Cookie 优先，源里那份旧的只在没有全局时兜底
    assert all(cookie == "_jdb_session=fresh" for _url, cookie in seen)


def test_javdb_raises_when_list_page_has_no_boxes(monkeypatch):
    async def fake_get(url, **kwargs):
        return b"<html><body>\u767b\u5165</body></html>", "text/html", url

    monkeypatch.setattr(sites.net, "get", fake_get)
    try:
        asyncio.run(sites.fetch("javdb", {"kind": "javdb", "params": {"scope": "censored", "pages": 1}}))
    except RuntimeError as exc:
        assert "layout_or_empty" in str(exc) or "未重试匿名" in str(exc)
    else:  # pragma: no cover
        raise AssertionError("0 条时必须报错，否则源状态里只会看到 items 0、没有任何线索")


def test_parse_samples_reads_tile_items():
    """详情页「剧照」：a.tile-item 的 href 是原图（_l_），img 是缩略图（_s_）。"""
    from selectolax.lexbor import LexborHTMLParser

    tree = LexborHTMLParser(
        '<div class="preview-images">'
        '<a class="preview-video-container" href="/login"><img src="https://c0.jdbstatic.com/covers/aa/AAA.jpg"></a>'
        '<a class="tile-item" href="https://c0.jdbstatic.com/samples/aa/AAA_l_0.jpg">'
        '<img src="https://c0.jdbstatic.com/samples/aa/AAA_s_0.jpg"></a>'
        '<a class="tile-item" href="https://c0.jdbstatic.com/samples/aa/AAA_l_1.jpg">x</a>'
        "</div>"
    )
    assert sites._parse_samples(tree) == [
        "https://c0.jdbstatic.com/samples/aa/AAA_l_0.jpg",
        "https://c0.jdbstatic.com/samples/aa/AAA_l_1.jpg",
    ]


def test_javdb_fetches_details_serially(monkeypatch):
    """被 JavDB 风控 ban 过账号之后：详情页必须串行，且在飞请求不超过 1 个。"""
    active = 0
    peak = 0
    detail_calls = 0

    async def fake_get(url, **kwargs):
        nonlocal active, peak, detail_calls
        if "/v/" in url:
            detail_calls += 1
            active += 1
            peak = max(peak, active)
            await asyncio.sleep(0.02)
            active -= 1
            return DETAIL_HTML.encode(), "text/html", url
        return LIST_HTML.encode(), "text/html", url

    monkeypatch.setattr(sites.net, "get", fake_get)
    items = asyncio.run(
        sites.fetch("javdb", {"kind": "javdb", "params": {"scope": "censored", "pages": 1}})
    )
    assert items and detail_calls == 2
    assert peak == 1


def test_javdb_caps_details_per_run(monkeypatch):
    """翻 20 页会有两三百个番号，单轮只允许进 max_details 个详情页。"""
    html = LIST_HTML.replace(
        "</div></body>",
        '<a href="/v/CCC333" class="box"><div class="video-title"><strong>JUL-179</strong> t</div>'
        '<div class="meta">2026-10-08</div></a></div></body>',
    )
    detail_calls = 0

    async def fake_get(url, **kwargs):
        nonlocal detail_calls
        if "/v/" in url:
            detail_calls += 1
            return DETAIL_HTML.encode(), "text/html", url
        return html.encode(), "text/html", url

    monkeypatch.setattr(sites.net, "get", fake_get)
    asyncio.run(
        sites.fetch(
            "javdb",
            {"kind": "javdb", "params": {"scope": "censored", "pages": 1, "max_details": 2}},
        )
    )
    assert detail_calls == 2


def test_javdb_known_codes_are_rechecked_with_bounded_budget(monkeypatch):
    """已下载/已知番号不再永久跳过：本轮仍按预算复查，发现新版本。"""
    calls = []

    async def fake_get(url, **kwargs):
        calls.append(url)
        if "/v/" in url:
            code = "ABW-249" if "BBB222" in url else "SSIS-858"
            return DETAIL_HTML.replace("SSIS-858", code).encode(), "text/html", url
        return LIST_HTML.encode(), "text/html", url

    monkeypatch.setattr(sites.net, "get", fake_get)
    ranks: list[tuple[str, int, int | None]] = []
    stamps: list[int] = []
    stats: dict = {}
    from app import db
    db.init_db()
    with db.session() as conn:
        conn.execute("DELETE FROM detail_state WHERE source_id=777")
        for detail_key, code_key in (("AAA111", "SSIS858"), ("BBB222", "ABW249")):
            conn.execute(
                "INSERT INTO detail_state(source_id, detail_key, code_key, last_attempt_at,"
                " last_success_at, next_recheck_at, last_result, fail_count, cooldown_until)"
                " VALUES(?,?,?,?,?,?,?,?,?)",
                (777, detail_key, code_key, 1000, 1000, 0, "stored", 0, 0),
            )
    items = asyncio.run(
        sites.fetch(
            "javdb",
            {"id": 777, "kind": "javdb", "params": {"scope": "censored", "pages": 1}},
            skip_codes={"SSIS858"},
            stats_out=stats,
            rank_cb=lambda pairs, at=None: (ranks.extend(pairs), stamps.append(at)),
        )
    )
    detail_calls = [u for u in calls if "/v/" in u]
    assert len(detail_calls) == 2
    assert len(items) >= 2
    assert stats["works_scanned"] == 2
    assert stats["known_rechecks"] == 2
    assert [(c, r) for c, r, _rel in ranks] == [("SSIS-858", 0), ("ABW-249", 1)]
    assert all(rel for _c, _r, rel in ranks)
    assert all(item["site_rank"] in (0, 1) for item in items)
    assert all(item["site_rank_at"] == stamps[0] for item in items)


def test_javdb_min_year_skips_old_releases(monkeypatch):
    """站点会把补种的老片顶到第一页：设了 min_year 就在列表阶段丢掉，详情页一次都不请求。"""
    calls = []

    async def fake_get(url, **kwargs):
        calls.append(url)
        return LIST_HTML.encode(), "text/html", url

    monkeypatch.setattr(sites.net, "get", fake_get)
    ranks: list[tuple[str, int, int | None]] = []
    items = asyncio.run(
        sites.fetch(
            "javdb",
            {"kind": "javdb", "params": {"scope": "censored", "pages": 1}},
            min_year=2027,
            rank_cb=lambda pairs, at=None: ranks.extend(pairs),
        )
    )
    assert items == []
    assert [u for u in calls if "/v/" in u] == []
    # 位次仍要记：老片被过滤不代表站点顺序变了
    # 位次元组第三个元素是站点上写的发售日（同一行列表里的日期）
    assert [(c, r) for c, r, _rel in ranks] == [("SSIS-858", 0), ("ABW-249", 1)]
    assert all(rel for _c, _r, rel in ranks)
