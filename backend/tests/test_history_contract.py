"""v2026-12-23t: shared neutral fixtures for history / evidence / confirmation.

Python (`app.history`) and Rust (`suk-core::history`) must agree on every case
in ``contracts/history-fixtures.json``; the TypeScript DTO carries the same
field names the fixture uses.
"""
from __future__ import annotations

import json
from pathlib import Path

from app import history

FIXTURE = Path(__file__).resolve().parents[2] / "contracts" / "history-fixtures.json"


def _data() -> dict:
    return json.loads(FIXTURE.read_text())


def test_history_verdict_matches_rust_contract() -> None:
    data = _data()
    assert data["contract"] == "download_history_contract_v1"
    for case in data["history_cases"]:
        assert history.verdict(case["input"]) == case["expected"], case["name"]


def test_send_readiness_matches_rust_contract() -> None:
    data = _data()
    for case in data["readiness_cases"]:
        got = history.send_readiness(**case["input"])
        assert got == case["expected"], case["name"]


def test_confirmation_need_matches_rust_contract() -> None:
    data = _data()
    for case in data["confirmation_cases"]:
        got = history.confirmation_need(case["size_bytes"])
        assert got == case["expected"], case["name"]


def test_threshold_constants_agree() -> None:
    data = _data()
    assert history.OVERSIZE_THRESHOLD_BYTES == 10 * 1024 ** 3
    assert history.OVERSIZE_THRESHOLD_BYTES == 10737418240
    assert data["confirmation_cases"][2]["size_bytes"] == history.OVERSIZE_THRESHOLD_BYTES
