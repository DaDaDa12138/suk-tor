#!/usr/bin/env python3
"""回滚安全闸：在把 Suk-Tor 降级到旧镜像之前检查/收尾。

用法（在宿主机用目标镜像里的 python 执行，只打开 SQLite，不启动应用）：
  python rollback_gate.py --db /data/suk.db --target 2026-12-17c --min-safe 2026-12-17c

退出码：
  0  允许回滚（若 target <= 最低安全版本，已先阻断所有待自动发送授权）
  3  禁止回滚（目标版本低于最低安全版本，或数据库状态无法确认）
  2  参数/用法错误

为什么需要它：
  v2026-12-17b 及更早版本仍带 qBittorrent 控制能力，且没有 policy_state；
  v2026-12-17c 虽已收敛为只读+提交，但仍会自动发送 policy_state='authorized' 的候补。
  自动回滚默认只能退到最低安全版本，并且必须在旧版本启动前把待自动发送行改为
  policy_state='blocked'，避免旧 worker 一启动就发出用户没有明确授权的新任务。
"""
from __future__ import annotations

import argparse
import json
import re
import sqlite3
import sys

TAG_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")


def _emit(payload: dict) -> None:
    print(json.dumps(payload, ensure_ascii=False))


def _table_exists(conn: sqlite3.Connection, name: str) -> bool:
    row = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (name,)
    ).fetchone()
    return row is not None


def _columns(conn: sqlite3.Connection, table: str) -> set[str]:
    return {str(r[1]) for r in conn.execute(f"PRAGMA table_info({table})").fetchall()}


def gate(db_path: str, target: str, min_safe: str) -> int:
    if not TAG_RE.match(target or "") or not TAG_RE.match(min_safe or ""):
        _emit({"ok": False, "action": "invalid_tag", "target": target, "min_safe": min_safe})
        return 2
    if target < min_safe:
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
        if not _table_exists(conn, "deferred_downloads"):
            _emit({
                "ok": False,
                "action": "schema_unknown",
                "target": target,
                "reason": "数据库缺少 deferred_downloads 表，无法确认旧版本启动后不会自动发送；停止并人工复核。",
            })
            return 3
        cols = _columns(conn, "deferred_downloads")
        required = {"status", "policy_state", "policy_reason", "claim_at", "claim_owner", "priority"}
        if not required.issubset(cols):
            _emit({
                "ok": False,
                "action": "schema_unknown",
                "target": target,
                "reason": "deferred_downloads 缺少安全回滚所需列（policy_state 等），无法确认状态；停止并人工复核。",
                "missing": sorted(required - cols),
            })
            return 3

        blocked = 0
        if target <= min_safe:
            # 旧版本只认 'authorized' 会自动发送；先把所有 waiting 授权行改成 blocked。
            # sent/cancelled/expired 终态不改；已存在的 blocked/legacy_review 不动。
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
