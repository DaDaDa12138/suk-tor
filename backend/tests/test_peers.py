import asyncio

from app import peers, repo


def test_decode_and_parse_scrape():
    raw = (
        b"d5:filesd20: \x99\xea\xa2a\xef\xb5<\x90\xc8 p1\xea\x1d<\x06\xc5\xb6\x1f"
        b"d8:completei44e10:downloadedi532e10:incompletei243eeee"
    )
    parsed = peers.parse_scrape(raw)
    assert parsed["2099eaa261efb53c90c8207031ea1d3c06c5b61f"] == {
        "seeders": 44,
        "leechers": 243,
        "completed": 532,
    }


def test_parse_scrape_survives_garbage():
    assert peers.parse_scrape(b"<html>nope</html>") == {}


def test_scrape_keeps_the_best_tracker(monkeypatch):
    calls = []

    async def fake_get(url, **kwargs):
        calls.append(url)
        if "opentrackr" in url:
            return b"d5:filesd20:" + bytes.fromhex("aa" * 20) + b"d8:completei1e10:incompletei2e10:downloadedi3eeee", "text/plain", url
        return b"d5:filesd20:" + bytes.fromhex("aa" * 20) + b"d8:completei9e10:incompletei8e10:downloadedi7eeee", "text/plain", url

    monkeypatch.setattr(peers.net, "get", fake_get)
    stats = asyncio.run(peers.scrape(["aa" * 20]))
    assert stats["aa" * 20]["seeders"] == 9
    assert len(calls) == 2


def test_refresh_once_writes_peers(monkeypatch):
    monkeypatch.setattr(peers, "_targets", lambda limit: ["bb" * 20])

    async def fake_scrape(hashes):
        return {"bb" * 20: {"seeders": 12, "leechers": 5, "completed": 99}}

    monkeypatch.setattr(peers, "scrape", fake_scrape)
    monkeypatch.setattr(asyncio, "sleep", _fast_sleep)
    written = {}

    def fake_set_many(items):
        rows = list(items)
        written.update(
            {"infohash": rows[0][0], "seeders": rows[0][1], "leechers": rows[0][2], "completed": rows[0][3]}
        )
        return len(rows)

    monkeypatch.setattr(peers.repo, "set_peers_many", fake_set_many)
    assert asyncio.run(peers.refresh_once()) == 1
    assert written == {"infohash": "bb" * 20, "seeders": 12, "leechers": 5, "completed": 99}


async def _fast_sleep(_seconds):
    return None


def test_targets_includes_stale_rows(monkeypatch):
    """查过但超过 6 小时的条目要重新进队列，否则做种数永远是第一次那个值。"""
    import time as _time

    from app import db, repo

    old = int(_time.time()) - 8 * 3600
    with db.session() as conn:
        conn.execute(
            "INSERT OR REPLACE INTO sources (id, name, url, enabled, kind, params) VALUES (?, ?, ?, 1, 'javdb', '{}')",
            (901, "test-javdb", "javdb://test"),
        )
        conn.execute(
            "INSERT OR REPLACE INTO torrents (infohash, title, view_url, published_at, first_seen, last_seen, seeders, peers_at, source_id) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            ("cc" * 20, "stale one", "https://example.com/v/1", int(_time.time()), 0, 0, 7, old, 901),
        )
        conn.execute(
            "INSERT OR REPLACE INTO torrents (infohash, title, view_url, published_at, first_seen, last_seen, seeders, peers_at, source_id) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            ("dd" * 20, "fresh one", "https://example.com/v/2", int(_time.time()), 0, 0, 7, int(_time.time()), 901),
        )
    found = peers._targets(500)
    assert "cc" * 20 in found
    assert "dd" * 20 not in found


def test_sync_qbit_writes_swarm_numbers(monkeypatch):
    written = []

    class FakeClient:
        async def info(self):
            return [
                {"hash": "ee" * 20, "num_complete": 21, "num_incomplete": 4},
                {"hash": "ff" * 20, "num_complete": 0, "num_incomplete": 0},
            ]

    monkeypatch.setattr("app.qbit.client_from_settings", lambda: FakeClient())
    def fake_set_many(items):
        rows = list(items)
        written.extend((row[0], row[1], row[2]) for row in rows)
        return len(rows)

    monkeypatch.setattr(peers.repo, "set_peers_many", fake_set_many)
    assert asyncio.run(peers.sync_qbit()) == 1
    assert written == [("ee" * 20, 21, 4)]
