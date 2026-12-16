import asyncio
from app import db, feed, repo, settings_store
from app.feed import build_magnet, parse_rss, parse_size

SAMPLE = """<?xml version="1.0" encoding="utf-8"?>
<rss version="2.0" xmlns:nyaa="https://sukebei.nyaa.si/xmlns/nyaa">
<channel>
  <title>Sukebei</title>
  <item>
    <title>Example &amp; Title</title>
    <link>https://sukebei.nyaa.si/download/123.torrent</link>
    <guid isPermaLink="true">https://sukebei.nyaa.si/view/123</guid>
    <pubDate>Sat, 07 Nov 2026 06:01:57 -0000</pubDate>
    <nyaa:seeders>12</nyaa:seeders>
    <nyaa:leechers>3</nyaa:leechers>
    <nyaa:downloads>99</nyaa:downloads>
    <nyaa:infoHash>ABCDEF0123456789ABCDEF0123456789ABCDEF01</nyaa:infoHash>
    <nyaa:categoryId>2_2</nyaa:categoryId>
    <nyaa:category>Real Life - Videos</nyaa:category>
    <nyaa:size>1.5 GiB</nyaa:size>
    <nyaa:trusted>Yes</nyaa:trusted>
    <nyaa:remake>No</nyaa:remake>
  </item>
</channel>
</rss>
"""


def test_parse_rss_fields():
    items = parse_rss(SAMPLE)
    assert len(items) == 1
    item = items[0]
    assert item["title"] == "Example & Title"
    assert item["infohash"] == "abcdef0123456789abcdef0123456789abcdef01"
    assert item["seeders"] == 12
    assert item["leechers"] == 3
    assert item["completed"] == 99
    assert item["size_bytes"] == int(1.5 * 1024**3)
    assert item["category_id"] == "2_2"
    assert item["trusted"] is True
    assert item["remake"] is False
    assert item["magnet"].startswith("magnet:?xt=urn:btih:abcdef0123456789abcdef0123456789abcdef01")


def test_parse_size_units():
    assert parse_size("1.5 GiB") == int(1.5 * 1024**3)
    assert parse_size("700 MB") == 700 * 1000**2
    assert parse_size("12,345 KB") == 12345 * 1000
    assert parse_size(None) == 0
    assert parse_size("garbage") == 0


def test_build_magnet_encodes_title_and_trackers():
    magnet = build_magnet("a" * 40, "hello world/测试")
    assert "dn=hello%20world%2F%E6%B5%8B%E8%AF%95" in magnet
    assert "tr=http%3A%2F%2Fsukebei.tracker.wf%3A8888%2Fannounce" in magnet


def test_parse_rss_pubdate_unknown_offset_is_utc():
    """RSS 用 "-0000"（RFC 2822: 时区未知），sukebei 实际是 UTC。

    以前 parsedate_to_datetime 返回 naive datetime，.timestamp() 按本机时区解释，
    整批发布时间会偏一个 UTC 偏移（上海 +8 就是"新种子显示 8 小时前"）。
    """
    import calendar

    items = parse_rss(SAMPLE)
    assert items[0]["published_at"] == calendar.timegm((2026, 11, 7, 6, 1, 57))


LISTING_HTML = """
<html><body><table class="torrent-list"><tbody>
<tr class="success">
  <td><a href="/?c=2_2"><img src="/static/img/icons/sukebei/2_2.png" alt="Real Life - Videos"></a></td>
  <td colspan="2"><a href="/view/4754944" title="+++ [FHD] GMA-107 テスト">+++ [FHD] GMA-107 テスト</a></td>
  <td class="text-center"><a href="/download/4754944.torrent">dl</a>
      <a href="magnet:?xt=urn:btih:612F6CB8604DC150B9AC83631E5D5E6C255759CC&amp;dn=x">m</a></td>
  <td class="text-center">5.8 GiB</td>
  <td class="text-center" data-timestamp="1793986954">2026-11-06 17:42</td>
  <td class="text-center">133</td><td class="text-center">196</td><td class="text-center">1050</td>
</tr>
<tr>
  <td><a href="/?c=2_2"><img src="/static/img/icons/sukebei/2_2.png" alt="Real Life - Videos"></a></td>
  <td colspan="2"><a href="/view/4754945" title="BASE32">BASE32</a></td>
  <td class="text-center">
      <a href="magnet:?xt=urn:btih:MFRGGZDFMZTWQ2LKNNWG23TPOBYXE43U&amp;dn=y">m</a></td>
  <td class="text-center">1.2 GiB</td>
  <td class="text-center" data-timestamp="1793986999">2026-11-06 17:43</td>
  <td class="text-center">1</td><td class="text-center">2</td><td class="text-center">3</td>
</tr>
<tr><td>只解析 td 不足 8 列的行要跳过</td></tr>
</tbody></table></body></html>
"""


def test_parse_listing_reads_cells():
    items = feed.parse_listing(LISTING_HTML)
    assert len(items) == 2
    first = items[0]
    assert first["infohash"] == "612f6cb8604dc150b9ac83631e5d5e6c255759cc"
    assert first["title"].startswith("+++ [FHD] GMA-107")
    assert first["size_bytes"] == int(5.8 * 1024**3)
    assert (first["seeders"], first["leechers"], first["completed"]) == (133, 196, 1050)
    assert first["published_at"] == 1793986954
    assert first["category_id"] == "2_2"
    assert first["category_name"] == "Real Life - Videos"
    assert first["trusted"] is True
    assert first["magnet"].startswith("magnet:?xt=urn:btih:612f6cb8")
    # 第二行不是 trusted，且 base32 的 btih 要转成 40 位 hex
    assert items[1]["trusted"] is False
    assert items[1]["infohash"] == "6162636465666768696a6b6c6d6e6f7071727374"


def test_listing_url_keeps_category_filters():
    assert feed.listing_url("https://sukebei.nyaa.si/?page=rss&c=2_2&f=2", 3) == (
        "https://sukebei.nyaa.si/?c=2_2&f=2&p=3"
    )
    # 没有 c 参数的源（比如自定义搜索 RSS）无法回溯
    assert feed.listing_url("https://example.com/rss?q=x", 2) is None


def test_backfill_fills_until_target(monkeypatch):
    import asyncio

    from app import db, repo, settings_store

    db.init_db()
    with db.session() as conn:
        conn.execute("DELETE FROM torrents")
        conn.execute("DELETE FROM source_items")
    settings_store.set_many({"feed.max_items": "5"})

    calls: list[str] = []

    async def fake_get(url, delay=0.0, **kw):
        calls.append(url)
        return LISTING_HTML.encode(), "text/html", url

    monkeypatch.setattr(feed.net, "get", fake_get)
    monkeypatch.setattr(
        repo,
        "list_torrents",
        lambda *a, **kw: (_ for _ in ()).throw(AssertionError("backfill 不该走列表查询")),
    )
    source = {"id": 1, "name": "Real Life - Videos", "url": "https://sukebei.nyaa.si/?page=rss&c=2_2&f=2"}
    result = asyncio.run(feed.backfill(source))

    assert result["ok"] is True
    assert result["new"] == 2
    assert result["total"] == 2
    assert calls[0].endswith("?c=2_2&f=2&p=1")
    # 这一页只有 2 行（<20）→ 判定为末页，不再继续翻
    assert len(calls) == 1
    settings_store.set_many({"feed.max_items": "0"})


def test_backfill_disabled_when_target_zero(monkeypatch):
    import asyncio

    from app import settings_store

    settings_store.set_many({"feed.max_items": "0"})

    async def boom(*a, **kw):  # 不该被调用
        raise AssertionError("target=0 时不应发请求")

    monkeypatch.setattr(feed.net, "get", boom)
    result = asyncio.run(feed.backfill({"id": 1, "name": "x", "url": "https://sukebei.nyaa.si/?page=rss&c=2_2"}))
    assert result["skipped"] == "disabled"


def test_refresh_source_enqueues_covers(monkeypatch):
    """手动抓一轮（/api/categories/fetch）也要给新条目排封面，否则永远停在 pending。"""
    import asyncio

    from app import covers, feed, repo

    async def fake_get(url, delay=0.0, max_bytes=None):
        return SAMPLE.encode(), "application/rss+xml", url

    queued: list[str] = []
    monkeypatch.setattr(feed.net, "get", fake_get)
    monkeypatch.setattr(covers, "enqueue_many", lambda hashes: queued.extend(hashes))
    db.init_db()
    with db.session() as conn:
        conn.execute("DELETE FROM torrents")
    result = asyncio.run(feed.refresh_source({"id": 1, "name": "t", "url": "https://sukebei.nyaa.si/?page=rss&c=2_2&f=2"}))
    assert result["ok"] is True
    assert result["new"] >= 1
    assert queued and set(queued) == set(result["hashes"])


def test_refresh_source_skips_downloaded_code(monkeypatch):
    """台账里有的番号：不入库、不排封面，返回里记 skipped。"""
    body = SAMPLE.replace("Example &amp; Title", "+++ SIRO-5715 test").encode()
    infohash = "abcdef0123456789abcdef0123456789abcdef01"

    async def fake_get(url, delay=0.0, max_bytes=None, **kw):
        return body, "text/xml", url

    monkeypatch.setattr(feed.net, "get", fake_get)
    with db.session() as conn:
        conn.execute("DELETE FROM torrents WHERE infohash=?", (infohash,))
        conn.execute("DELETE FROM ingest_skips")
    repo.record_code("SIRO5715", "SIRO-5715", infohash="0" * 40)
    try:
        out = asyncio.run(feed.refresh_source({"name": "t", "url": "https://x/rss"}))
        assert out["ok"] is True
        assert out["skipped"] == 1
        assert out["new"] == 0
        assert repo.get(infohash) is None
        skips = repo.list_skips()
        assert skips and skips[0]["code_key"] == "SIRO5715"

        # 关掉开关就照常入库
        settings_store.set_many({"feed.skip_downloaded": False})
        out = asyncio.run(feed.refresh_source({"name": "t", "url": "https://x/rss"}))
        assert out["skipped"] == 0
        assert out["new"] == 1
        assert repo.get(infohash) is not None
    finally:
        settings_store.set_many({"feed.skip_downloaded": True})
        with db.session() as conn:
            conn.execute("DELETE FROM torrents WHERE infohash=?", (infohash,))
            conn.execute("DELETE FROM download_log")
            conn.execute("DELETE FROM downloaded_codes")
            conn.execute("DELETE FROM ingest_skips")


def test_nyaa_pages_fetch_until_short_page(monkeypatch):
    """一页满 75 条就继续翻页，短页停；重复 infohash 只留一条。"""
    from app import db, feed, settings_store

    db.init_db()
    settings_store.set_many({"feed.nyaa_pages": 3})

    def entry(index: int, hash_hex: str) -> str:
        return f"""<item><title>t{index}</title>
          <link>https://sukebei.nyaa.si/download/{index}.torrent</link>
          <guid>https://sukebei.nyaa.si/view/{index}</guid>
          <nyaa:seeders>1</nyaa:seeders><nyaa:leechers>0</nyaa:leechers>
          <nyaa:infoHash>{hash_hex}</nyaa:infoHash>
          <nyaa:categoryId>2_2</nyaa:categoryId><nyaa:size>1 GiB</nyaa:size>
          <pubDate>Mon, 24 Nov 2026 00:00:00 +0000</pubDate></item>"""

    page1 = "".join(entry(i, f"{i:040x}") for i in range(75))
    page2 = entry(90, f"{90:040x}") + entry(91, f"{0:040x}")  # 第二条与第一页重复
    calls: list[str] = []

    async def fake_get(url, **_kw):
        calls.append(url)
        body = page1 if "p=" not in url else page2
        xml = f'<?xml version="1.0"?><rss version="2.0" xmlns:nyaa="https://sukebei.nyaa.si/xmlns/nyaa"><channel>{body}</channel></rss>'
        return xml.encode(), "application/xml", url

    monkeypatch.setattr(feed.net, "get", fake_get)
    got = __import__("asyncio").run(feed._fetch_nyaa_pages("https://sukebei.nyaa.si/?page=rss"))
    assert len(calls) == 2 and "p=2" in calls[1]
    assert len(got) == 76


def test_javdb_oversize_versions_are_dropped_before_upsert():
    """20 GiB 以上连入库都不做；边界值 20 GiB 本身保留。"""
    from app import selector

    items = [
        {"infohash": "a" * 40, "size_bytes": 8 * 1024**3},
        {"infohash": "b" * 40, "size_bytes": selector.HARD_MAX_BYTES},
        {"infohash": "c" * 40, "size_bytes": selector.HARD_MAX_BYTES + 1},
    ]
    kept, dropped = feed._drop_oversize(items)
    assert [i["infohash"] for i in kept] == ["a" * 40, "b" * 40]
    assert dropped == 1
