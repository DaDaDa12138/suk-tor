"""v2026-12-19b: read-only subscription preflight and evidence boundaries."""

from __future__ import annotations

import pytest

from app import db, feedparse, preflight, repo
from tests.test_api import call

RSS = """<?xml version="1.0"?><rss version="2.0" xmlns:torznab="http://torznab.com/schemas/2015/feed"><channel><title>t</title>
<item><title>ABC-001 sample</title>
<link>https://example.org/view/1</link>
<guid>https://example.org/view/1</guid>
<description><![CDATA[<a href="magnet:?xt=urn:btih:aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa">m</a><size>5 GiB</size>]]></description>
<enclosure url="https://example.org/a.torrent" type="application/x-bittorrent" length="999999999"/>
<pubDate>Tue, 10 Nov 2026 13:02:00 GMT</pubDate></item>
</channel></rss>"""


def test_preflight_rejects_private_loopback_credentials_and_scheme(monkeypatch) -> None:
    import socket

    real_getaddrinfo = preflight.socket.getaddrinfo

    def local_getaddrinfo(host, port, *args, **kwargs):
        # Normal resolution for the synthetic external host, without public DNS.
        if host == "example.org":
            return [
                (socket.AF_INET, socket.SOCK_STREAM, socket.IPPROTO_TCP, "",
                 ("93.184.216.34", port))
            ]
        return real_getaddrinfo(host, port, *args, **kwargs)

    monkeypatch.setattr(preflight.socket, "getaddrinfo", local_getaddrinfo)
    for url, code in [
        ("http://127.0.0.1/rss", "blocked_address"),
        ("http://localhost/rss", "blocked_address"),
        ("http://[::1]/rss", "blocked_address"),
        ("file:///etc/passwd", "invalid_scheme"),
        ("https://user:pass@example.org/rss", "credentials_in_url"),
    ]:
        with pytest.raises(preflight.PreflightError) as exc:
            preflight.validate_url(url)
        assert exc.value.code == code


def test_preflight_classifies_metadata_only_and_hash_conflict() -> None:
    conflict = RSS.replace("<item>", '<item><torznab:attr name="infohash" value="bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb"/>')
    result = feedparse.parse_feed(conflict)
    assert result.conflicts.get("hash_magnet") == 1
    status, readable, candidates = preflight._classify(result)
    assert status in ("metadata_only", "empty")
    assert readable is True and candidates is False
    ok = feedparse.parse_feed(RSS)
    status2, readable2, candidates2 = preflight._classify(ok)
    assert status2 == "readable" and readable2 and candidates2


def test_preflight_enclosure_length_is_not_payload_size() -> None:
    only_enclosure = """<?xml version="1.0"?><rss version="2.0"><channel><item>
<title>NOCODE item</title>
<link>https://example.org/view/2</link>
<guid>https://example.org/view/2</guid>
<enclosure url="https://example.org/a.torrent" type="application/x-bittorrent" length="999999999"/>
<description><![CDATA[magnet:?xt=urn:btih:cccccccccccccccccccccccccccccccccccccccc]]></description>
</item></channel></rss>"""
    result = feedparse.parse_feed(only_enclosure)
    assert result.items[0]["size_bytes"] == 0
    assert result.items[0]["time_kind"] == "unknown"
    assert result.missing_fields.get("size", 0) == 1


def test_preflight_redirect_is_validated_before_next_hop(monkeypatch) -> None:
    seen: list[str] = []

    class FakeResp:
        status_code = 302
        headers = {"location": "http://127.0.0.1/internal"}

        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return False

    class FakeClient:
        def __init__(self, *a, **kw):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return False

        def stream(self, method, url, **kw):
            seen.append(url)
            return FakeResp()

    import httpx
    from app import safefetch
    monkeypatch.setattr(safefetch.httpx, "AsyncClient", FakeClient)
    async def fake_resolve(host, port):
        return ["93.184.216.34"]
    monkeypatch.setattr(safefetch, "resolve", fake_resolve)
    real_validate = safefetch.validate
    def fake_validate(u, allowed, ips=None, **kwargs):
        if "127.0.0.1" in u:
            raise safefetch.SafeFetchError("blocked_address", "blocked")
        return real_validate(u, allowed, ["93.184.216.34"], **kwargs)
    monkeypatch.setattr(safefetch, "validate", fake_validate)
    with pytest.raises(preflight.PreflightError) as exc:
        import asyncio
        asyncio.run(preflight._fetch_bounded("https://example.org/rss"))
    assert exc.value.code == "blocked_address"
    assert len(seen) == 1


def test_preflight_endpoint_is_read_only_and_returns_no_titles(monkeypatch) -> None:
    db.init_db()
    before_sources = len(repo_source_ids())
    before_torrents = db_count("torrents")

    async def fake_fetch(url: str):
        return RSS.encode(), "application/rss+xml", url

    monkeypatch.setattr(preflight, "validate_url", lambda u: (u, "example.org", 443, "93.184.216.34", "/rss"))
    monkeypatch.setattr(preflight, "_fetch_bounded", fake_fetch)
    body = call("POST", "/api/sources/preflight", json={"kind": "rss", "url": "https://example.org/rss"}).json()
    assert body["ok"] is True and body["status"] == "readable" and body["has_candidates"] is True
    assert body["counts"]["entries"] == 1 and body["counts"]["valid_hash"] == 1
    assert "title" not in body and "ABC-001" not in str(body)
    assert body["message"] == "" and "error" not in body
    assert len(repo_source_ids()) == before_sources
    assert db_count("torrents") == before_torrents


def test_preflight_endpoint_rejects_private_without_network(monkeypatch) -> None:
    called = []

    async def fake_fetch(url: str):
        called.append(url)
        return b"", "", url

    monkeypatch.setattr(preflight, "_fetch_bounded", fake_fetch)
    body = call("POST", "/api/sources/preflight", json={"kind": "rss", "url": "http://127.0.0.1/rss"}).json()
    assert body["ok"] is False and body["status"] == "rejected"
    assert called == []


def repo_source_ids():
    with db.session() as conn:
        return [r["id"] for r in conn.execute("SELECT id FROM sources")]


def db_count(table: str) -> int:
    with db.session() as conn:
        return int(conn.execute(f"SELECT COUNT(*) c FROM {table}").fetchone()["c"])


def test_history_filters_use_exact_hash_and_never_bind_old_ledger() -> None:
    from app import repo_list
    from app.main import app
    import app.api.downloads as downloads_api

    h1, h2, h3 = "d" * 40, "e" * 40, "f" * 40
    items = [
        {"infohash": h1, "title": "HIST-001 old", "size_bytes": 4 * 1024**3, "seeders": 10, "view_url": "https://example.org/view/" + h1, "magnet": "magnet:?xt=urn:btih:" + h1},
        {"infohash": h2, "title": "HIST-001 new", "size_bytes": 5 * 1024**3, "seeders": 8, "view_url": "https://example.org/view/" + h2, "magnet": "magnet:?xt=urn:btih:" + h2},
        {"infohash": h3, "title": "NEW-002 fresh", "size_bytes": 6 * 1024**3, "seeders": 9, "view_url": "https://example.org/view/" + h3, "magnet": "magnet:?xt=urn:btih:" + h3},
    ]
    with db.session() as conn:
        conn.execute("DELETE FROM torrents WHERE infohash IN (?,?,?)", (h1, h2, h3))
        conn.execute("DELETE FROM downloaded_codes WHERE code_key IN ('HIST001','NEW002')")
        conn.execute("DELETE FROM download_log WHERE infohash IN (?,?,?)", (h1, h2, h3))
    repo.upsert_items(items)
    with db.session() as conn:
        conn.execute(
            "INSERT INTO downloaded_codes (code_key, code, infohash, title, status, blocked, times, first_at, last_at) VALUES ('HIST001','HIST-001',?, 'old', 'done', 1, 1, 1, 1)",
            (h1,),
        )
        conn.execute(
            "INSERT INTO download_log (infohash, added_at, status) VALUES (?, 1, 'added')", (h1,)
        )
    try:
        no_hist = call("GET", "/api/feed?history=no_history&include_downloaded=1&all_versions=1&limit=100").json()
        assert [i["infohash"] for i in no_hist["items"]] == [h3]
        same_code = call("GET", "/api/feed?history=same_code_new&include_downloaded=1&all_versions=1&limit=100").json()
        assert [i["infohash"] for i in same_code["items"]] == [h2]

        async def fake_snapshot():
            return ([h1, h3], "")

        old = downloads_api.qb_readonly_snapshot
        downloads_api.qb_readonly_snapshot = fake_snapshot
        try:
            in_qb = call("GET", "/api/feed?history=in_qb&include_downloaded=1&all_versions=1&limit=100").json()
            assert {i["infohash"] for i in in_qb["items"]} == {h1, h3}

            async def broken_snapshot():
                return (None, "qb down")

            downloads_api.qb_readonly_snapshot = broken_snapshot
            bad = call("GET", "/api/feed?history=in_qb&include_downloaded=1&all_versions=1&limit=100")
            assert bad.status_code == 503
            assert bad.json()["code"] == "qb_unavailable"
        finally:
            downloads_api.qb_readonly_snapshot = old
    finally:
        with db.session() as conn:
            conn.execute("DELETE FROM torrents WHERE infohash IN (?,?,?)", (h1, h2, h3))
            conn.execute("DELETE FROM downloaded_codes WHERE code_key IN ('HIST001','NEW002')")
            conn.execute("DELETE FROM download_log WHERE infohash IN (?,?,?)", (h1, h2, h3))


def test_preflight_unsupported_format_is_format_error_not_empty() -> None:
    r = feedparse.ParseResult(kind="unsupported_format", message="响应是 HTML 而非 RSS/Atom XML")
    assert preflight._classify(r) == ("format_error", False, False)
