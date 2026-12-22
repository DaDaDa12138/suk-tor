"""R1a parity: Python parse_scrape and shared fixtures match the Rust parser."""

from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path

import pytest

from app import rust_scrape
from app.peers import parse_scrape

FIXTURES = Path(__file__).resolve().parents[2] / "rust" / "fixtures"


def test_shared_fixtures_match_python_parser():
    expected = json.loads((FIXTURES / "expected.json").read_text())
    for path in sorted(FIXTURES.glob("*.bin")):
        assert parse_scrape(path.read_bytes()) == expected[path.stem], path.name


def _rust_binary() -> str | None:
    env = os.environ.get("SUK_RUST_SCRAPE_BIN")
    if env and Path(env).exists():
        return env
    for name in ("debug", "release"):
        candidate = FIXTURES.parent / "target" / name / "suk-scrape"
        if candidate.exists():
            return str(candidate)
    return None


def test_shadow_bridge_compares_without_changing_python(monkeypatch):
    binary = _rust_binary()
    if not binary:
        pytest.skip("rust suk-scrape binary not built")
    monkeypatch.setenv("SUK_RUST_SCRAPE_BIN", binary)
    monkeypatch.setattr(rust_scrape, "_enabled", lambda: True)
    raw = (FIXTURES / "valid.bin").read_bytes()
    parsed = parse_scrape(raw)
    before = dict(rust_scrape.METRICS)
    asyncio.run(rust_scrape.shadow_compare(raw, parsed))
    assert rust_scrape.METRICS["calls"] == before["calls"] + 1
    assert rust_scrape.METRICS["mismatches"] == before["mismatches"]
    assert parse_scrape(raw) == parsed


def test_shadow_bridge_missing_binary_is_safe(monkeypatch):
    monkeypatch.setenv("SUK_RUST_SCRAPE_BIN", "/nonexistent/suk-scrape")
    monkeypatch.setattr(rust_scrape, "_enabled", lambda: True)
    before = dict(rust_scrape.METRICS)
    asyncio.run(rust_scrape.shadow_compare(b"junk", {}))
    assert rust_scrape.METRICS["mismatches"] == before["mismatches"]


def test_rust_binary_matches_python_on_all_neutral_fixtures():
    import subprocess
    binary = _rust_binary()
    if not binary:
        pytest.skip("rust suk-scrape binary not built")
    expected = json.loads((FIXTURES / "expected.json").read_text())
    for path in sorted(FIXTURES.glob("*.bin")):
        out = subprocess.run([binary], input=path.read_bytes(), capture_output=True, timeout=5)
        assert out.returncode == 0, path.name
        assert json.loads(out.stdout.decode() or "{}") == expected[path.stem], path.name
        assert parse_scrape(path.read_bytes()) == expected[path.stem], path.name
