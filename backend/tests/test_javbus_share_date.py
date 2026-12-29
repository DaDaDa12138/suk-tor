"""Share-date parsing boundaries and their effect on a synthetic JavBus round."""
from __future__ import annotations

import asyncio
from datetime import datetime
from zoneinfo import ZoneInfo

import pytest

from app import config, covers, db, feed, settings_store, sites_javbus, source_health, sources, translate_worker

SHANGHAI = ZoneInfo("Asia/Shanghai")
UTC = ZoneInfo("UTC")


@pytest.mark.parametrize("raw", ["9999-12-31T16:00Z", "0001-01-01T00:00+14:00"])
def test_unrepresentable_shanghai_time_is_invalid(raw):
    stats = {}
    assert sites_javbus._parse_share_time(raw, stats) == (None, "unknown", "invalid")
    assert stats == {"javbus_time_invalid": 1}


@pytest.mark.parametrize(("raw", "expected", "precision"), [
    ("2024-02-29T020305Z", datetime(2024, 2, 29, 2, 3, 5, tzinfo=UTC), "second"),
    ("20240229T160000z", datetime(2024, 3, 1, tzinfo=SHANGHAI), "second"),
    ("2024-02-29T0203+0800", datetime(2024, 2, 29, 2, 3, tzinfo=SHANGHAI), "minute"),
    ("2024-02-29 000000+08:00", datetime(2024, 2, 29, tzinfo=SHANGHAI), "second"),
    ("2024-02-29T020305.123Z", datetime(2024, 2, 29, 2, 3, 5, tzinfo=UTC), "second"),
    ("2024-02-29T02:03+08:00:00", datetime(2024, 2, 29, 2, 3, tzinfo=SHANGHAI), "minute"),
    ("2024-02-29X02:03:05", datetime(2024, 2, 29, 2, 3, 5, tzinfo=SHANGHAI), "second"),
    ("2024-W09-4T0203", datetime(2024, 2, 29, 2, 3, tzinfo=SHANGHAI), "minute"),
    ("20240229", datetime(2024, 2, 29, tzinfo=SHANGHAI), "day"),
    ("2024/02/29", datetime(2024, 2, 29, tzinfo=SHANGHAI), "day"),
    ("9999-12-31T15:59Z", datetime(9999, 12, 31, 23, 59, tzinfo=SHANGHAI), "minute"),
])
def test_iso_clock_precision_ignores_timezone_text(raw, expected, precision):
    stats = {}
    assert sites_javbus._parse_share_time(raw, stats) == (int(expected.timestamp()), precision, "ok")
    assert stats == {"javbus_time_ok": 1, f"javbus_time_{precision}": 1}


@pytest.mark.parametrize("raw", ["2023-02-29", "2024-02-29T026005Z", "2024-02-29T020305ZZ"])
def test_invalid_formats_remain_invalid(raw):
    stats = {}
    assert sites_javbus._parse_share_time(raw, stats) == (None, "unknown", "invalid")
    assert stats == {"javbus_time_invalid": 1}


@pytest.fixture
def local_db(tmp_path, monkeypatch):
    try:
        with monkeypatch.context() as patch:
            patch.setattr(config, "DB_PATH", tmp_path / "javbus-share-date.db")
            settings_store.invalidate()
            source_health.clear_cache()
            db.init_db()
            settings_store.set_many({"auth.enabled": False})
            yield
    finally:
        settings_store.invalidate()
        source_health.clear_cache()


def test_bad_share_time_keeps_versions_and_committed_round(local_db, monkeypatch):
    with db.session() as conn:
        source_id = conn.execute(
            "INSERT INTO sources(name,url,kind,created_at) VALUES(?,?,?,?)",
            ("Synthetic dates", "https://example.invalid", "javbus", 1),
        ).lastrowid
    movie = {"id": "SYN-088", "title": "Synthetic dates", "date": "2020-01-01"}
    raw_dates = ("9999-12-31T16:00Z", "2024-02-29T160000Z", "0001-01-01T00:00+14:00")
    magnets = [
        {"link": f"magnet:?xt=urn:btih:{i:040x}", "shareDate": value, "size": "2GB"}
        for i, value in enumerate(raw_dates, 1)
    ]

    async def fake_json(url, *, stage, **kwargs):
        if stage == "list":
            return {"movies": [movie], "pagination": {"currentPage": 1, "hasNextPage": False}}
        if stage == "detail":
            return {**movie, "gid": "synthetic-g", "uc": "synthetic-u"}
        assert stage == "magnet"
        return magnets

    monkeypatch.setattr(sites_javbus.external_api, "_token", lambda: "synthetic")
    monkeypatch.setattr(sites_javbus, "_get_json", fake_json)
    monkeypatch.setattr(covers, "enqueue_many", lambda *args: None)
    monkeypatch.setattr(translate_worker, "enqueue_source_hashes", lambda *args: None)
    result = asyncio.run(feed.refresh_source(sources.get_source(source_id)))
    assert result["ok"]
    round_row = source_health.rounds_for_source(source_id, limit=1)["items"][0]
    for stats in (result["stats"], round_row["stats"]):
        assert stats["items_returned"] == 3
        assert stats["javbus_time_invalid"] == 2
        assert stats["javbus_time_ok"] == stats["javbus_time_second"] == 1
        assert stats["javbus_time_day"] == 0
        assert stats["javbus_share_valid"] == 1
        assert stats["javbus_latest_share_ymd"] == 20240301
    with db.session() as conn:
        rows = conn.execute("SELECT time_kind,time_precision,time_raw FROM source_items "
                            "WHERE source_id=? ORDER BY infohash", (source_id,)).fetchall()
    assert [tuple(row) for row in rows] == [
        ("unknown", "unknown", raw_dates[0]),
        ("source_published", "second", raw_dates[1]),
        ("unknown", "unknown", raw_dates[2]),
    ]
