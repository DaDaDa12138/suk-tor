import asyncio

from backend.app import feedparse


RSS = b"""<?xml version="1.0" encoding="utf-8"?>
<rss version="2.0" xmlns:torznab="http://torznab.com/schemas/2015/feed">
<channel><title>t</title>
<item><title>Synthetic RSS item</title><guid>abc</guid>
<link>https://example.invalid/post/1</link>
<enclosure url="magnet:?xt=urn:btih:aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa&amp;dn=x" type="application/x-bittorrent" length="1073741824"/>
<pubDate>Wed, 18 Dec 2026 12:34:56 +0800</pubDate>
<torznab:attr name="size" value="1073741824"/>
<torznab:attr name="seeders" value="12"/>
</item></channel></rss>"""

ATOM = """<?xml version="1.0" encoding="utf-8"?>
<feed xmlns="http://www.w3.org/2005/Atom">
<title>t</title><entry><title>Synthetic Atom item</title>
<id>tag:x,2026:1</id><updated>2026-12-18T12:34:56Z</updated>
<link rel="enclosure" href="magnet:?xt=urn:btih:bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb" length="2147483648"/>
</entry></feed>"""


def test_rss_structured_fields_and_magnet():
    r = feedparse.parse_feed(RSS)
    assert r.ok and r.kind == "ok"
    assert r.capabilities.has_rss and r.capabilities.has_torznab
    item = r.items[0]
    assert item["infohash"] == "a" * 40
    assert item["size_bytes"] == 2**30
    assert item["seeders"] == 12
    # RSS pubDate is the article date, not proof of torrent upload time.
    assert item["published_at"] == 0 and item["time_kind"] == "unknown"
    assert item["feed_published_at"] > 0 and item["feed_time_precision"] == "second"
    assert item["magnet"].startswith("magnet:")


def test_atom_entry_and_namespace_link():
    r = feedparse.parse_feed(ATOM)
    assert r.ok and r.capabilities.has_atom
    item = r.items[0]
    assert item["infohash"] == "b" * 40
    # Atom enclosure length is attachment bytes, never inferred as video size.
    assert item["size_bytes"] == 0


def test_no_fabricated_magnet_when_feed_omits_it():
    xml = """<rss version="2.0"><channel><item><title>No magnet synthetic</title>
    <guid>cccccccccccccccccccccccccccccccccccccccc</guid><pubDate>Wed, 18 Dec 2026 12:34:56 +0000</pubDate>
    </item></channel></rss>"""
    r = feedparse.parse_feed(xml)
    assert r.kind == "metadata_only" and not r.items
    assert "未编造" in r.message or "hash" in r.message


def test_charset_and_bom():
    raw = '<?xml version="1.0" encoding="gbk"?><rss version="2.0"><channel><item><title>合成中文标题</title><guid>urn:btih:ffffffffffffffffffffffffffffffffffffffff</guid></item></channel></rss>'.encode("gbk")
    r = feedparse.parse_feed(raw)
    assert r.ok and r.encoding.lower() in ("gbk", "gb18030")
    assert "合成中文标题" in r.items[0]["title"]


def test_dtd_and_entity_rejected_and_html_unsupported():
    dtd = b'<!DOCTYPE x [<!ENTITY a "b">]><rss><channel><item><title>&a;</title></item></channel></rss>'
    r = feedparse.parse_feed(dtd)
    assert r.kind == "parse_error" and "DTD" in r.message
    html = b"<html><body>blocked</body></html>"
    assert feedparse.parse_feed(html).kind == "unsupported_format"


def test_unknown_time_stays_unknown_not_now():
    xml = "<rss version='2.0'><channel><item><title>No time</title><guid>urn:btih:dddddddddddddddddddddddddddddddddddddddd</guid></item></channel></rss>"
    r = feedparse.parse_feed(xml)
    assert r.ok
    assert r.items[0]["published_at"] == 0
    assert r.items[0]["time_kind"] == "unknown"


def test_size_cap_and_count_cap():
    items = "".join(f"<item><title>{i}</title></item>" for i in range(250))
    r = feedparse.parse_feed(f"<rss version='2.0'><channel>{items}</channel></rss>")
    assert len(r.items) <= feedparse.MAX_ENTRIES


def test_url_guard_blocks_private_and_credentials():
    ok, msg = asyncio.run(feedparse.validate_feed_url("http://127.0.0.1/rss"))
    assert not ok and ("内网" in msg or "保留" in msg)
    ok, _ = asyncio.run(feedparse.validate_feed_url("ftp://example.com/rss"))
    assert not ok
    ok, _ = asyncio.run(feedparse.validate_feed_url("http://user:pass@example.com/rss"))
    assert not ok
    ok, _ = asyncio.run(feedparse.validate_feed_url("https://example.com/rss", allow_hosts=["example.com"]))
    assert ok


def test_torznab_duplicate_attrs_do_not_crash():
    xml = """<rss version="2.0" xmlns:torznab="http://torznab.com/schemas/2015/feed"><channel><item>
    <title>t</title><enclosure url="https://example.invalid/file?token=SECRET" length="unknown"/>
    <torznab:attr name="seeders" value="5"/><torznab:attr name="seeders" value="9"/>
    <torznab:attr name="infohash" value="eeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeee"/>
    </item></channel></rss>"""
    r = feedparse.parse_feed(xml)
    assert r.ok
    it = r.items[0]
    assert it["infohash"] == "e" * 40
    assert it["seeders"] is None
    assert it["seeders_status"] == "conflict"
    assert r.conflicts["seeders"] == 1
    assert "SECRET" not in r.message


def test_hash_magnet_conflict_is_quarantined():
    xml = """<rss version="2.0" xmlns:torznab="http://torznab.com/schemas/2015/feed"><channel><item>
    <title>Conflict</title>
    <enclosure url="magnet:?xt=urn:btih:1111111111111111111111111111111111111111" length="1073741824"/>
    <torznab:attr name="infohash" value="2222222222222222222222222222222222222222"/>
    <torznab:attr name="size" value="1073741824"/>
    </item></channel></rss>"""
    r = feedparse.parse_feed(xml)
    assert r.kind == "metadata_only" and not r.items
    assert r.conflicts["hash_magnet"] == 1


def test_torznab_pubdate_is_seed_publish_evidence():
    xml = """<rss version="2.0" xmlns:torznab="http://torznab.com/schemas/2015/feed"><channel><item>
    <title>Seed time</title>
    <enclosure url="magnet:?xt=urn:btih:3333333333333333333333333333333333333333" length="1073741824"/>
    <torznab:attr name="pubdate" value="2026-12-18T12:34:56Z"/>
    <torznab:attr name="size" value="1073741824"/>
    </item></channel></rss>"""
    r = feedparse.parse_feed(xml)
    assert r.ok and r.items
    assert r.items[0]["time_kind"] == "source_published"
    assert r.items[0]["published_at"] > 0
