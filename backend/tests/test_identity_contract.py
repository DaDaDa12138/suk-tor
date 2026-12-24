"""Shared neutral fixture: Python and Rust must make the same alias decision."""
from __future__ import annotations

import json
import sqlite3
from pathlib import Path

from app import identity


def test_identity_alias_cases_match_shared_contract() -> None:
    path = Path(__file__).resolve().parents[2] / "contracts/identity-fixtures/alias-cases.json"
    data = json.loads(path.read_text(encoding="utf-8"))
    assert data["contract"] == "work_identity_alias_v1"
    for case in data["cases"]:
        conn = sqlite3.connect(":memory:")
        conn.row_factory = sqlite3.Row
        conn.execute("CREATE TABLE torrents(code_key TEXT, code TEXT, title TEXT)")
        for row in case["rows"]:
            conn.execute(
                "INSERT INTO torrents(code_key, code, title) VALUES(?,?,?)",
                (row.get("code_key"), row.get("code"), row.get("title")),
            )
        all_keys = [r[0] for r in conn.execute("SELECT DISTINCT code_key FROM torrents").fetchall()]
        got = identity._resolve_with(conn, case["requested"], all_keys)
        expected = case["expected"]
        assert got["status"] == expected["status"], case["name"]
        assert got["keys"] == expected["keys"], case["name"]
        assert got["canonical_key"] == expected["canonical_key"], case["name"]
        assert got["reason"] == expected["reason"], case["name"]
        conn.close()
