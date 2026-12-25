"""合成测试：回滚安全闸（不触碰真实生产，只操作临时 SQLite）。

覆盖：升级失败时禁止回滚到低于最低安全版本、回滚到旧契约版本前阻断待自动发送、
v17e 作为回滚目标兼容、严格版本/别名拒绝、schema fail-closed、更新版本允许、
脚本内嵌闸门与「停 worker 后校验」。
"""
from __future__ import annotations

import base64
import importlib.util
import json
import pathlib
import re
import sqlite3

import pytest

ROOT = pathlib.Path(__file__).resolve().parents[2]
GATE_PATH = ROOT / "scripts" / "rollback_gate.py"
SPEC = importlib.util.spec_from_file_location("rollback_gate", GATE_PATH)
gate_mod = importlib.util.module_from_spec(SPEC)
assert SPEC.loader is not None
SPEC.loader.exec_module(gate_mod)


def _db(tmp_path, *, with_policy=True, schema="v17f"):
    path = tmp_path / "suk.db"
    conn = sqlite3.connect(path)
    cols = "status TEXT, policy_state TEXT, policy_reason TEXT, claim_at INTEGER DEFAULT 0, claim_owner TEXT, priority INTEGER DEFAULT 0"
    if not with_policy:
        cols = "status TEXT"
    elif schema in ("v17e", "v17f"):
        cols += (", auth_kind TEXT, auth_at INTEGER, auth_hash TEXT, auth_policy_version TEXT,"
                 " auth_savepath TEXT, auth_category TEXT")
    if schema == "v17f" and with_policy:
        cols += ", auth_source_id INTEGER, evidence_rev TEXT"
    conn.execute(f"CREATE TABLE deferred_downloads (infohash TEXT PRIMARY KEY, {cols})")
    if schema == "v17f":
        conn.execute("CREATE TABLE detail_pending (source_id INTEGER, detail_key TEXT)")
        conn.execute("CREATE TABLE source_rounds (id INTEGER PRIMARY KEY, source_id INTEGER)")
        conn.execute("CREATE TABLE source_items (source_id INTEGER, infohash TEXT, size_conflict INTEGER DEFAULT 0)")
        conn.execute("CREATE TABLE detail_state (source_id INTEGER, detail_key TEXT, attempted_signal_key TEXT, attempted_signal_at INTEGER)")
    elif schema == "v17e":
        conn.execute("CREATE TABLE source_items (source_id INTEGER, infohash TEXT)")
        conn.execute("CREATE TABLE detail_state (source_id INTEGER, detail_key TEXT)")
    conn.commit()
    conn.close()
    return path


def _row(path, h, status, policy, claim_at=0, priority=0):
    conn = sqlite3.connect(path)
    conn.execute(
        "INSERT INTO deferred_downloads (infohash, status, policy_state, policy_reason, claim_at, claim_owner, priority) "
        "VALUES (?, ?, ?, '', ?, ?, ?)",
        (h, status, policy, claim_at, "old-owner" if claim_at else None, priority),
    )
    conn.commit()
    conn.close()


def _rows(path):
    conn = sqlite3.connect(path)
    rows = {
        r[0]: {"status": r[1], "policy_state": r[2], "claim_at": r[3], "priority": r[4]}
        for r in conn.execute("SELECT infohash, status, policy_state, claim_at, priority FROM deferred_downloads")
    }
    conn.close()
    return rows


def _gate(capsys, path, target, min_safe="2026-12-17c"):
    code = gate_mod.gate(str(path), target, min_safe)
    out = capsys.readouterr().out.strip().splitlines()
    return code, json.loads(out[-1])


def test_upgrade_failure_rollback_to_v17b_is_forbidden_and_stops_old_worker(tmp_path, capsys):
    path = _db(tmp_path)
    _row(path, "a" * 40, "waiting", "authorized", claim_at=123, priority=5)
    before = _rows(path)
    code, payload = _gate(capsys, path, "2026-12-17b")
    assert code == 3
    assert payload["action"] == "forbid_rollback"
    assert "低于最低安全版本" in payload["reason"]
    assert _rows(path) == before  # 禁止时不能悄悄改库


def test_rollback_to_v17c_blocks_only_waiting_authorized_and_survives_restart(tmp_path, capsys):
    path = _db(tmp_path)
    _row(path, "a" * 40, "waiting", "authorized", claim_at=123, priority=9)
    _row(path, "b" * 40, "waiting", "blocked", claim_at=0, priority=1)
    _row(path, "c" * 40, "sent", "authorized")
    _row(path, "d" * 40, "cancelled", "authorized")
    _row(path, "e" * 40, "expired", "authorized")

    code, payload = _gate(capsys, path, "2026-12-17c")
    assert code == 0
    assert payload["action"] == "block_pending_authorized"
    assert payload["blocked"] == 1
    rows = _rows(path)
    assert rows["a" * 40] == {"status": "waiting", "policy_state": "blocked", "claim_at": 0, "priority": 0}
    assert rows["b" * 40]["policy_state"] == "blocked"
    assert rows["c" * 40] == {"status": "sent", "policy_state": "authorized", "claim_at": 0, "priority": 0}
    assert rows["d" * 40]["status"] == "cancelled"
    assert rows["e" * 40]["status"] == "expired"

    # 模拟旧版本 worker 重启：due 查询按 status=waiting AND policy_state='authorized'，
    # 阻断后应为 0，不会在旧进程启动时自动发送。
    conn = sqlite3.connect(path)
    due = conn.execute(
        "SELECT COUNT(*) FROM deferred_downloads WHERE status='waiting' AND policy_state='authorized' AND priority>=0"
    ).fetchone()[0]
    conn.close()
    assert due == 0

    # 重复执行（再次重启/再次回滚）幂等，不再改动任何行。
    code2, payload2 = _gate(capsys, path, "2026-12-17c")
    assert code2 == 0 and payload2["blocked"] == 0
    assert _rows(path) == rows


def test_rollback_to_v17e_is_compatible_and_blocks_old_contract_sends(tmp_path, capsys):
    path = _db(tmp_path, schema="v17e")
    _row(path, "a" * 40, "waiting", "authorized", claim_at=7, priority=4)
    code, payload = _gate(capsys, path, "2026-12-17e")
    assert code == 0
    assert payload["action"] == "block_pending_authorized"
    assert payload["blocked"] == 1
    rows = _rows(path)
    assert rows["a" * 40] == {"status": "waiting", "policy_state": "blocked", "claim_at": 0, "priority": 0}


def test_rollback_to_v17f_allows_without_mutation_on_v17f_schema(tmp_path, capsys):
    path = _db(tmp_path)
    _row(path, "a" * 40, "waiting", "authorized", claim_at=1, priority=3)
    before = _rows(path)
    code, payload = _gate(capsys, path, "2026-12-17f")
    assert code == 0
    assert payload["action"] == "allow"
    assert _rows(path) == before


def test_multi_letter_tag_suffix_is_accepted_and_orders_after_single_letter(tmp_path, capsys):
    path = _db(tmp_path)
    code, payload = _gate(capsys, path, "2026-12-23aa")
    assert code == 0
    assert payload["action"] == "allow"
    # z < aa: the same-day multi-letter suffix is newer, not older.
    code2, payload2 = _gate(capsys, path, "2026-12-23z", min_safe="2026-12-23aa")
    assert code2 == 3 and payload2["action"] == "forbid_rollback"
    code3, payload3 = _gate(capsys, path, "2026-12-23aa", min_safe="2026-12-23z")
    assert code3 == 0 and payload3["action"] == "allow"
    code4, payload4 = _gate(capsys, path, "2026-12-23z", min_safe="2026-12-24a")
    assert code4 == 3 and payload4["action"] == "forbid_rollback"


@pytest.mark.parametrize("alias", ["latest", "main", "v2026-12-17e", "2026-12-17", "2026-12-17E", "2026-13-01a", "2026-12-17e-extra"])
def test_non_canonical_versions_and_aliases_are_rejected(tmp_path, capsys, alias):
    path = _db(tmp_path)
    code, payload = _gate(capsys, path, alias)
    assert code == 2
    assert payload["action"] == "invalid_tag"


def test_old_schema_without_policy_state_fails_closed(tmp_path, capsys):
    path = _db(tmp_path, with_policy=False)
    code, payload = _gate(capsys, path, "2026-12-17c")
    assert code == 3
    assert payload["action"] == "schema_unknown"


def test_target_v17f_on_v17e_schema_fails_closed(tmp_path, capsys):
    path = _db(tmp_path, schema="v17e")
    code, payload = _gate(capsys, path, "2026-12-17f")
    assert code == 3
    assert payload["action"] == "schema_unknown"
    assert "auth_source_id" in payload.get("missing", [])


def test_missing_deferred_table_fails_closed(tmp_path, capsys):
    path = tmp_path / "empty.db"
    sqlite3.connect(path).close()
    code, payload = _gate(capsys, path, "2026-12-17c")
    assert code == 3
    assert payload["action"] == "schema_unknown"


def test_both_scripts_embed_same_gate_and_min_safe_version():
    source = GATE_PATH.read_bytes()
    for name in ("upgrade.sh", "rollback.sh"):
        text = (ROOT / "scripts" / name).read_text()
        assert "MIN_SAFE_TAG=${MIN_SAFE_TAG:-2026-12-17c}" in text
        m = re.search(r"GATE_B64='([A-Za-z0-9+/=]+)'", text)
        assert m, name
        assert base64.b64decode(m.group(1)) == source
        assert "docker compose stop suk" in text  # 无安全回滚目标时必须停服务
        assert "worker 已停止" in text  # 停 worker 后再跑闸门
        assert "^[0-9]{4}-[0-9]{2}-[0-9]{2}[a-z]+$" in text  # 严格版本/别名校验（支持多字母后缀）


def _db_with_ops(tmp_path, ops):
    path = _db(tmp_path)
    conn = sqlite3.connect(path)
    conn.execute("CREATE TABLE smart_operations (request_id TEXT PRIMARY KEY, status TEXT NOT NULL, selected_infohash TEXT, stage TEXT)")
    for request_id, status in ops:
        conn.execute("INSERT INTO smart_operations(request_id,status,stage) VALUES(?,?,?)", (request_id, status, status))
    conn.commit()
    conn.close()
    return path


def test_rollback_to_known_bad_v17j_is_always_rejected(tmp_path, capsys):
    path = _db_with_ops(tmp_path, [])
    code, payload = _gate(capsys, path, "2026-12-17j")
    assert code == 3
    assert payload["action"] == "forbid_rollback_known_bad"
    assert "v2026-12-17j" in payload["reason"]


def test_unresolved_operation_blocks_rollback_to_pre_v17l(tmp_path, capsys):
    path = _db_with_ops(tmp_path, [("req-u1", "uncertain"), ("req-u2", "in_progress"), ("req-u3", "sent")])
    _row(path, "a" * 40, "waiting", "authorized")
    before = _rows(path)
    code, payload = _gate(capsys, path, "2026-12-17i")
    assert code == 3
    assert payload["action"] == "forbid_rollback_unresolved"
    assert payload["unresolved"] == 2
    assert _rows(path) == before  # 拒绝时不能清空未确认记录或改授权
    conn = sqlite3.connect(path)
    statuses = dict(conn.execute("SELECT request_id, status FROM smart_operations"))
    conn.close()
    assert statuses == {"req-u1": "uncertain", "req-u2": "in_progress", "req-u3": "sent"}


def test_no_unresolved_operation_allows_rollback_to_v17i(tmp_path, capsys):
    path = _db_with_ops(tmp_path, [("req-s1", "sent"), ("req-s2", "already_present")])
    _row(path, "a" * 40, "waiting", "authorized")
    before = _rows(path)
    code, payload = _gate(capsys, path, "2026-12-17i")
    assert code == 0 and payload["action"] == "allow"
    assert _rows(path) == before


def test_v17l_target_allows_with_unresolved_operation(tmp_path, capsys):
    path = _db_with_ops(tmp_path, [("req-u1", "uncertain")])
    _row(path, "a" * 40, "waiting", "authorized")
    before = _rows(path)
    code, payload = _gate(capsys, path, "2026-12-17l")
    assert code == 0 and payload["action"] == "allow"
    assert _rows(path) == before
