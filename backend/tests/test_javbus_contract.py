"""Shared neutral JavBus contract fixture (Python side).

The same fixture is asserted by ``rust/suk-core/tests/javbus_contract.rs``.
It contains only synthetic values: no real titles, hashes, tokens, or site URLs.
"""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from app import sites_javbus

FIXTURE = Path(__file__).resolve().parents[2] / "contracts" / "javbus-fixtures" / "work-cases.json"


def _cases():
    doc = json.loads(FIXTURE.read_text(encoding="utf-8"))
    assert doc["contract"] == "javbus_api_v1"
    return doc["cases"]


def _size_source(case: dict, conflict: bool) -> str:
    text_ok = sites_javbus._parse_size_text(case["magnet"].get("size")) > 0
    number = case["magnet"].get("numberSize")
    number_ok = (
        isinstance(number, (int, float))
        and not isinstance(number, bool)
        and 0 < int(round(number)) <= sites_javbus.MAX_PLAUSIBLE_SIZE
    )
    if text_ok and number_ok:
        return "both" if not conflict else ""
    if text_ok:
        return "text_only"
    if number_ok:
        return "number_only"
    return ""


@pytest.mark.parametrize("case", _cases(), ids=lambda c: c["name"])
def test_javbus_contract_fixture(case):
    stats: dict = {}
    item = sites_javbus._work_item(
        case["movie"], case["detail"], case["magnet"], stats
    )
    assert item is not None
    expected = case["expected"]

    assert item["infohash"] == expected["infohash"]
    assert item["title"] == expected["title"]
    assert item["code"] == expected["code"]
    assert (item["maker"] or None) == expected["maker"]
    assert item["tags"] == expected["tags"]
    assert item["version_tags"] == expected["version_tags"]
    assert item["desc_text"] == expected["desc_text"]

    size = expected["size"]
    if size["kind"] == "known":
        assert item["size_bytes"] == size["bytes"]
        assert item["size_conflict"] == 0
        assert _size_source(case, False) == size["source"]
    elif size["kind"] == "conflict":
        assert item["size_bytes"] == 0
        assert item["size_conflict"] == 1
        assert sites_javbus._parse_size_text(case["magnet"].get("size")) == size["text_bytes"]
        assert int(round(case["magnet"]["numberSize"])) == size["number_bytes"]
    else:
        assert item["size_bytes"] == 0
        assert item["size_conflict"] == 0

    share = expected["share_time"]
    assert (item["source_published_at"] or None) == share["timestamp"]
    assert item["time_precision"] == share["precision"]
    assert item["_share_status"] == share["status"]

    release_raw = case["detail"].get("date") or case["movie"].get("date")
    _ts, release_status = sites_javbus._parse_date(release_raw, {})
    assert (item["published_at"] or None) == expected["release_date"]["timestamp"]
    assert release_status == expected["release_date"]["status"]

    assert item["time_kind"] == expected["time_kind"]
    assert item["published_at"] == expected["published_at"]
    assert item["source_published_at"] == expected["source_published_at"]
    assert expected["peers"] == {"kind": "unknown"}
    assert item["seeders_known"] is False
    assert item["seeders"] == 0 and item["leechers"] == 0 and item["completed"] == 0

    meta = expected["meta"]
    assert stats.get("javbus_meta_ok", 0) == meta["ok"]
    assert stats.get("javbus_meta_invalid", 0) == meta["invalid"]
    assert stats.get("javbus_meta_missing", 0) == meta["missing"]
    assert stats.get("javbus_meta_legacy", 0) == meta["legacy"]
