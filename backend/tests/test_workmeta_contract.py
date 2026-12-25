"""Shared neutral work-metadata contract fixture (Python side).

The same fixture is asserted by ``rust/suk-core/tests/workmeta_contract.rs``.
It pins the pure merge / observation decisions introduced in v2026-12-23aa:
field merge winner, truncated-list union, metadata status and property identity.
"""
from __future__ import annotations

import json
from pathlib import Path

from app import workmeta

FIXTURE = Path(__file__).resolve().parents[2] / "contracts" / "javbus-fixtures" / "workmeta-cases.json"


def _doc() -> dict:
    return json.loads(FIXTURE.read_text(encoding="utf-8"))


def test_workmeta_fixture_statuses_match_python():
    doc = _doc()
    assert doc["contract"] == "javbus_workmeta_v1"
    assert doc["field_statuses"] == list(workmeta.FIELD_STATUSES)
    assert doc["authoritative_statuses"] == list(workmeta.AUTHORITATIVE_STATUSES)
    # A status outside the vocabulary is contract drift, not an implicit value.
    for status in doc["field_statuses"]:
        assert status in workmeta.FIELD_STATUSES


def test_workmeta_fixture_merge_cases_match_python():
    doc = _doc()
    cases = doc["merge_cases"]
    assert len(cases) >= 64  # every (new, old) status pair at least once
    for case in cases:
        got = workmeta.field_merge(
            case["new_status"], case["old_status"], case["truncated"])
        assert got == case["expect"], case["name"]
        # The attempt is always the new observation, never the stored value.
        assert got["attempt_status"] == case["new_status"], case["name"]
        # A non-authoritative observation never erases a trusted stored value.
        if case["old_status"] in workmeta.AUTHORITATIVE_STATUSES and \
                case["new_status"] not in workmeta.AUTHORITATIVE_STATUSES:
            assert got["winner"] == "old", case["name"]
            assert got["status"] == case["old_status"], case["name"]


def test_workmeta_fixture_metadata_status_cases_match_python():
    doc = _doc()
    for case in doc["metadata_status_cases"]:
        got = workmeta.merged_metadata_status(
            case["date"], case["duration"], case["new_status"], case["old_status"])
        assert got == case["expect"], case["name"]


def test_workmeta_fixture_property_identity_cases_match_python():
    doc = _doc()
    for case in doc["property_cases"]:
        got = workmeta.property_identity(
            case["property_id"], case["name"], case["legacy"])
        assert got == case["expect"], case["name"]
        if got["kind"] == "legacy":
            assert "property_id" not in got, case["name"]


def test_workmeta_merge_work_uses_the_contract_decisions():
    """The real merge path follows the pure contract (no second rule set)."""
    old = {
        "work_key": "SYN-0001", "work_id": "SYN-0001", "title": "Synthetic Work",
        "release_date": "2022-05-20", "release_precision": "day", "release_at": 1653004800,
        "duration_min": 123, "duration_status": "valid", "metadata_status": "detail",
        "properties": [], "tags": [], "similar": [], "has_versions": True,
        "fields": {
            "title": {"status": "valid", "source": "javbus_api", "reason": "",
                      "raw_value": "Synthetic Work", "observed_at": 1, "revision": 1},
            "date": {"status": "valid", "source": "javbus_api", "reason": "",
                     "raw_value": "2022-05-20", "observed_at": 1, "revision": 1},
            "video_length": {"status": "valid", "source": "javbus_api", "reason": "",
                             "raw_value": 123, "observed_at": 1, "revision": 1},
            "genres": {"status": "valid", "source": "javbus_api", "reason": "",
                       "raw_value": 1, "observed_at": 1, "revision": 1},
        },
    }
    new = {
        "work_key": "SYN-0001", "work_id": "SYN-0001", "title": "",
        "release_date": None, "duration_min": None, "metadata_status": "partial",
        "properties": [{"role": "genre", "property_id": "g2", "name": "Synthetic Genre",
                        "legacy": False}],
        "tags": [], "similar": [],
        "fields": {
            "title": {"status": "missing", "source": "javbus_api", "reason": "", "raw_value": None},
            "date": {"status": "missing", "source": "javbus_api", "reason": "", "raw_value": None},
            "video_length": {"status": "invalid", "source": "javbus_api", "reason": "",
                             "raw_value": None},
            "genres": {"status": "missing", "source": "javbus_api", "reason": "", "raw_value": None},
        },
    }
    merged = workmeta.merge_work(old, new, now=100)
    assert merged["title"] == "Synthetic Work"
    assert merged["release_date"] == "2022-05-20"
    assert merged["duration_min"] == 123
    assert merged["metadata_status"] == "detail"
    for field in ("title", "date", "video_length", "genres"):
        assert merged["fields"][field]["attempt_status"] == new["fields"][field]["status"], field
        assert merged["fields"][field]["attempt_at"] == 100, field
    assert merged["fields"]["title"]["observed_at"] == 1
    assert merged["fields"]["title"]["revision"] == 1
