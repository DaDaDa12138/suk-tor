#!/usr/bin/env python3
"""回滚安全闸：在把 Suk-Tor 降级到旧镜像之前检查/收尾。

用法（在宿主机用目标镜像里的 python 执行，只打开 SQLite，不启动应用）：
  python rollback_gate.py --db /data/suk.db --target 2026-12-17e --min-safe 2026-12-17c

退出码：
  0  允许回滚（若目标版本不理解当前来源/证据授权契约，已先阻断所有待自动发送授权）
  3  禁止回滚（目标版本低于最低安全版本、别名/非规范版本、或数据库状态无法确认）
  2  参数/用法错误

严格版本规则：只接受规范 Docker tag `YYYY-MM-DD<小写字母>`；拒绝 latest/main、
带 v 前缀的别名、无后缀日期、大写字母或其它非规范 tag，避免用别名绕过比较。

为什么需要它：
  v2026-12-17b 及更早版本仍带 qBittorrent 控制能力，且没有 policy_state；
  v2026-12-17c 收敛为只读+提交，但仍会自动发送 policy_state='authorized' 的候补；
  v2026-12-17d/e 增加授权字段，却仍不理解 v17f 的来源绑定与 evidence_rev 契约。
  因此回滚到任何 < 2026-12-17f 的目标前，都必须把 waiting 的 authorized 行改为
  blocked，避免旧 worker 一启动就发送用户没有按当前契约明确授权的任务。
"""
from __future__ import annotations

import argparse
import datetime as _dt
import json
import re
import sqlite3
import sys

# Canonical image tag used by scripts/upgrade.sh: date + lowercase suffix (one or more letters).
TAG_RE = re.compile(r"^([0-9]{4}-[0-9]{2}-[0-9]{2})([a-z]+)$")
# First version that understands source-bound authorization + evidence_rev.
AUTH_CONTRACT_MIN = "2026-12-17f"
# First version with the auth_kind/... columns (v17d).
AUTH_COLUMNS_MIN = "2026-12-17d"
# First version with owner/CAS/monotonic smart-operation protection (v17l).
OP_PROTECT_MIN = "2026-12-17l"
# Known-bad release: its migration failed and it lacks operation protection.
OP_KNOWN_BAD = {"2026-12-17j"}


def _emit(payload: dict) -> None:
    print(json.dumps(payload, ensure_ascii=False))


def _canonical_tag(value: str) -> bool:
    m = TAG_RE.match(value or "")
    if not m:
        return False
    try:
        _dt.date.fromisoformat(m.group(1))
    except ValueError:
        return False
    return True


def _tag_order(value: str) -> tuple[str, int, str]:
    """Date first, then suffix length, then suffix: z < aa."""
    return (value[:10], len(value) - 10, value[10:])


def _table_exists(conn: sqlite3.Connection, name: str) -> bool:
    row = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (name,)
    ).fetchone()
    return row is not None


def _columns(conn: sqlite3.Connection, table: str) -> set[str]:
    return {str(r[1]) for r in conn.execute(f"PRAGMA table_info({table})").fetchall()}


def _schema_problem(conn: sqlite3.Connection, target: str) -> dict | None:
    """Return a fail-closed schema problem for the target's expectations.

    Newer columns are harmless when rolling back to an older binary; we therefore
    only require what the TARGET version must be able to read/interpret. A v17e
    database is valid for target v17e, while a target >= v17f must have the full
    v17f columns/tables.
    """
    if not _table_exists(conn, "deferred_downloads"):
        return {"reason": "数据库缺少 deferred_downloads 表，无法确认旧版本启动后不会自动发送；停止并人工复核。"}
    cols = _columns(conn, "deferred_downloads")
    core = {"status", "policy_state", "policy_reason", "claim_at", "claim_owner", "priority"}
    if not core.issubset(cols):
        return {
            "reason": "deferred_downloads 缺少安全回滚所需列（policy_state 等），无法确认状态；停止并人工复核。",
            "missing": sorted(core - cols),
        }
    if target >= AUTH_COLUMNS_MIN:
        auth_cols = {"auth_kind", "auth_at", "auth_hash", "auth_policy_version",
                     "auth_savepath", "auth_category"}
        if not auth_cols.issubset(cols):
            return {
                "reason": "目标版本要求授权字段（auth_kind/auth_hash 等），数据库缺少这些列；停止并人工复核。",
                "missing": sorted(auth_cols - cols),
            }
    if target >= AUTH_CONTRACT_MIN:
        v17f_cols = {"auth_source_id", "evidence_rev"}
        if not v17f_cols.issubset(cols):
            return {
                "reason": "目标版本要求 v17f 来源/证据授权字段（auth_source_id/evidence_rev），数据库缺少；停止并人工复核。",
                "missing": sorted(v17f_cols - cols),
            }
        for table in ("detail_pending", "source_rounds"):
            if not _table_exists(conn, table):
                return {"reason": f"目标版本要求 {table} 表，数据库缺少；停止并人工复核。", "missing": [table]}
        si_cols = _columns(conn, "source_items")
        if "size_conflict" not in si_cols:
            return {"reason": "目标版本要求 source_items.size_conflict 列，数据库缺少；停止并人工复核。",
                    "missing": ["source_items.size_conflict"]}
        ds_cols = _columns(conn, "detail_state")
        missing = {"attempted_signal_key", "attempted_signal_at"} - ds_cols
        if missing:
            return {"reason": "目标版本要求 detail_state 的尝试信号列，数据库缺少；停止并人工复核。",
                    "missing": sorted(missing)}
    return None


def gate(db_path: str, target: str, min_safe: str) -> int:
    if not _canonical_tag(target) or not _canonical_tag(min_safe):
        _emit({"ok": False, "action": "invalid_tag", "target": target, "min_safe": min_safe,
               "reason": "版本必须是规范 tag YYYY-MM-DD<小写字母>；拒绝 latest/main/v 前缀等别名。"})
        return 2
    if _tag_order(target) < _tag_order(min_safe):
        _emit({
            "ok": False,
            "action": "forbid_rollback",
            "target": target,
            "min_safe": min_safe,
            "reason": (
                f"回滚目标 {target} 低于最低安全版本 {min_safe}：旧版本仍带 qB 控制或未受保护的自动发送，"
                "禁止自动回滚；请停止服务并人工复核。"
            ),
        })
        return 3

    try:
        conn = sqlite3.connect(db_path, timeout=10.0)
    except sqlite3.Error as exc:
        _emit({"ok": False, "action": "db_unavailable", "target": target, "error": str(exc)})
        return 3
    try:
        problem = _schema_problem(conn, target)
        if problem:
            _emit({"ok": False, "action": "schema_unknown", "target": target, **problem})
            return 3

        if target in OP_KNOWN_BAD:
            _emit({
                "ok": False,
                "action": "forbid_rollback_known_bad",
                "target": target,
                "reason": (
                    "v2026-12-17j 已知升级迁移失败且缺少操作归属/CAS/单调状态保护，禁止回滚到该版本；"
                    "请选择 v17k 或更新的安全版本，或停止服务人工复核。"
                ),
            })
            return 3

        if _tag_order(target) < _tag_order(OP_PROTECT_MIN) and _table_exists(conn, "smart_operations"):
            cols = _columns(conn, "smart_operations")
            if {"status"} <= cols:
                unresolved = int(conn.execute(
                    "SELECT COUNT(*) FROM smart_operations WHERE status IN ('in_progress','uncertain')"
                ).fetchone()[0])
                if unresolved:
                    _emit({
                        "ok": False,
                        "action": "forbid_rollback_unresolved",
                        "target": target,
                        "unresolved": unresolved,
                        "reason": (
                            f"存在 {unresolved} 条未确认（in_progress/uncertain）的智能发送记录，"
                            f"目标 {target} 缺少操作归属/CAS/单调状态保护；禁止回滚，"
                            "请先在当前版本核对发送历史，或停止服务人工复核（不要清空未确认记录）。"
                        ),
                    })
                    return 3

        # 旧契约（< v17f）的 worker 不校验来源绑定/evidence_rev；任何 waiting 的
        # authorized 行都可能被它们自动发送，必须先阻断。v17e 作为目标同样适用。
        needs_block = (_tag_order(target) < _tag_order(AUTH_CONTRACT_MIN)
                       or _tag_order(target) <= _tag_order(min_safe))
        blocked = 0
        if needs_block:
            cur = conn.execute(
                "UPDATE deferred_downloads "
                "SET policy_state='blocked', "
                "    policy_reason='回滚前阻断：需人工复核后重新授权', "
                "    priority=0, claim_at=0, claim_owner=NULL "
                "WHERE status='waiting' AND policy_state='authorized'"
            )
            blocked = int(cur.rowcount or 0)
            conn.commit()
            remaining = conn.execute(
                "SELECT COUNT(*) FROM deferred_downloads WHERE status='waiting' AND policy_state='authorized'"
            ).fetchone()[0]
            if remaining:
                _emit({
                    "ok": False,
                    "action": "block_incomplete",
                    "target": target,
                    "blocked": blocked,
                    "remaining_authorized": remaining,
                })
                return 3
            _emit({
                "ok": True,
                "action": "block_pending_authorized",
                "target": target,
                "min_safe": min_safe,
                "blocked": blocked,
                "remaining_authorized": 0,
            })
            return 0

        _emit({"ok": True, "action": "allow", "target": target, "min_safe": min_safe})
        return 0
    except sqlite3.Error as exc:
        _emit({"ok": False, "action": "db_error", "target": target, "error": str(exc)})
        return 3
    finally:
        conn.close()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Suk-Tor 回滚安全闸")
    parser.add_argument("--db", required=True)
    parser.add_argument("--target", required=True)
    parser.add_argument("--min-safe", default="2026-12-17c")
    args = parser.parse_args(argv)
    return gate(args.db, args.target, args.min_safe)


if __name__ == "__main__":
    sys.exit(main())
