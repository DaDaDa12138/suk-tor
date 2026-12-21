#!/usr/bin/env python3
"""CI 迁移矩阵：用不可变历史 tag 的真实 DDL 生成旧库，再跑当前 init_db 校验。

不读取生产数据；所有库都在临时目录里由 git archive <tag> backend 的旧代码
init_db 生成，再自适应插入少量合成业务行。检查：integrity_check、外键、
表/列/索引齐全、业务行/账本/来源证据/授权字段/未确认操作保留、重复初始化幂等、
半迁移补齐，以及新增列必须在相关索引之前。
"""
from __future__ import annotations

import argparse
import json
import os
import pathlib
import re
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import time

TAGS_DEFAULT = ["v2026-12-17c", "v2026-12-17f", "v2026-12-17i", "v2026-12-17k"]
H = "a" * 40


def _run(cmd, cwd=None, env=None) -> None:
    p = subprocess.run(cmd, cwd=cwd, env=env, text=True, capture_output=True)
    if p.returncode != 0:
        raise RuntimeError("command failed: " + " ".join(cmd) + "\n" + p.stdout[-2000:] + "\n" + p.stderr[-2000:])


def _archive_tag(root: pathlib.Path, tag: str, dest: pathlib.Path) -> None:
    dest.mkdir(parents=True, exist_ok=True)
    p1 = subprocess.Popen(["git", "-C", str(root), "archive", tag, "backend"], stdout=subprocess.PIPE)
    p2 = subprocess.Popen(["tar", "-x", "-C", str(dest)], stdin=p1.stdout)
    assert p1.stdout is not None
    p1.stdout.close()
    p2.communicate()
    if p1.wait() != 0 or p2.returncode != 0:
        raise RuntimeError("git archive failed for " + tag)


def _init_db(code_root: pathlib.Path, data_dir: pathlib.Path, env_extra: dict | None = None) -> None:
    data_dir.mkdir(parents=True, exist_ok=True)
    env = os.environ.copy()
    env.update({"SUK_DATA_DIR": str(data_dir), "PYTHONPATH": str(code_root / "backend")})
    if env_extra:
        env.update(env_extra)
    _run([sys.executable, "-c", "from app import db; db.init_db()"], cwd=str(code_root / "backend"), env=env)


def _table_exists(conn, table: str) -> bool:
    return conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)).fetchone() is not None


def _insert(conn, table: str, values: dict) -> bool:
    if not _table_exists(conn, table):
        return False
    info = list(conn.execute(f"PRAGMA table_info({table})"))
    cols = {r[1] for r in info}
    row = {k: v for k, v in values.items() if k in cols}
    for _cid, name, typ, notnull, dflt, pk in info:
        if name in row or pk or not notnull or dflt is not None:
            continue
        t = (typ or "").upper()
        row[name] = 0 if any(x in t for x in ("INT", "REAL", "NUM")) else ""
    if not row:
        return False
    names = ",".join(row)
    marks = ",".join("?" for _ in row)
    conn.execute(f"INSERT INTO {table} ({names}) VALUES ({marks})", list(row.values()))
    return True


def _seed(conn, now: int) -> dict[str, int]:
    counts: dict[str, int] = {}

    def add(table: str, values: dict) -> None:
        if _insert(conn, table, values):
            counts[table] = counts.get(table, 0) + 1

    add("sources", {"id": 1, "name": "Matrix source", "url": "https://example.test/matrix",
                    "enabled": 1, "kind": "javdb", "params": "{}", "created_at": now - 1000})
    add("torrents", {"infohash": H, "title": "MAT-001 Matrix 1080p", "code": "MAT-001",
                     "code_key": "MAT001", "size_bytes": 5 * 1024**3, "seeders": 7,
                     "published_at": now - 3600, "first_seen": now - 7200, "last_seen": now - 60,
                     "is_primary": 1, "source_id": 1, "view_url": "https://example.test/v/" + H})
    add("source_items", {"source_id": 1, "infohash": H, "first_at": now - 7200,
                         "posted_at": now - 3600, "title": "MAT-001 Matrix 1080p",
                         "size_bytes": 5 * 1024**3, "size_conflict": 0})
    add("site_codes", {"code_key": "MAT001", "source_id": 1, "site_rank": 1,
                       "site_rank_at": now - 3600, "first_at": now - 7200})
    add("deferred_downloads", {"infohash": H, "code_key": "MAT001", "code": "MAT-001",
                               "title": "MAT-001 Matrix 1080p", "size_bytes": 5 * 1024**3,
                               "source_id": 1, "status": "waiting", "policy_state": "authorized",
                               "first_at": now - 7200, "last_at": now - 60, "next_at": now + 60,
                               "priority": 5, "auth_kind": "explicit_wait", "auth_at": now - 100,
                               "auth_hash": H, "auth_policy_version": 2,
                               "auth_savepath": "/downloads", "auth_category": "suk",
                               "auth_source_id": 1, "evidence_rev": "matrix-evidence-rev"})
    add("download_log", {"infohash": H, "qbit_hash": H, "savepath": "/downloads",
                         "category": "suk", "added_at": now - 100, "status": "added"})
    add("downloaded_codes", {"code_key": "MAT001", "code": "MAT-001", "infohash": H,
                             "title": "MAT-001 Matrix 1080p", "status": "added",
                             "first_at": now - 100, "last_at": now - 100})
    add("detail_pending", {"source_id": 1, "detail_key": "MAT001", "code_key": "MAT001",
                           "code": "MAT-001", "title": "MAT-001", "view_url": "https://example.test/v/" + H,
                           "first_seen_at": now - 100, "last_seen_at": now - 50})
    add("detail_state", {"source_id": 1, "detail_key": "MAT001", "code_key": "MAT001",
                         "last_attempt_at": now - 200, "last_success_at": now - 200,
                         "next_recheck_at": now + 3600, "last_result": "stored", "fail_count": 0})
    add("source_rounds", {"source_id": 1, "at": now - 30, "ok": 1, "stats": "{}"})
    add("smart_operations", {"request_id": "matrix-op-1", "user": "matrix", "fingerprint": "fp-matrix",
                             "mode": "work", "code_key": "MAT001", "infohash": "",
                             "status": "uncertain", "result_json": "{}",
                             "created_at": now - 300, "updated_at": now - 200,
                             "stage": "uncertain", "selected_json": json.dumps({"infohash": H}),
                             "selected_infohash": H, "selected_source_id": 1,
                             "evidence_rev": "matrix-evidence-rev", "target_json": "{}",
                             "config_fp": "fp", "policy_version": 2, "owner_token": "matrix-owner",
                             "heartbeat_at": now - 200, "target_fp": "tfp", "auth_fp": "afp"})
    return counts


def _schema_snapshot(db_path: pathlib.Path) -> dict:
    conn = sqlite3.connect(db_path)
    try:
        tables = {r[0] for r in conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'")}
        cols = {t: [r[1] for r in conn.execute(f"PRAGMA table_info({t})")] for t in tables}
        idx = {r[0] for r in conn.execute(
            "SELECT name FROM sqlite_master WHERE type='index' AND name NOT LIKE 'sqlite_%'")}
        return {"tables": tables, "columns": cols, "indexes": idx}
    finally:
        conn.close()


def _verify_migrated(db_path: pathlib.Path, fresh: dict, seeded: dict[str, int], old_had_ops: bool,
                     old_had_selected: bool, old_had_policy: bool) -> list[str]:
    errors: list[str] = []
    conn = sqlite3.connect(db_path)
    try:
        integrity = conn.execute("PRAGMA integrity_check").fetchone()[0]
        if integrity != "ok":
            errors.append(f"integrity_check={integrity}")
        fk = conn.execute("PRAGMA foreign_key_check").fetchall()
        if fk:
            errors.append(f"foreign_key_check={fk[:3]}")
        snap = _schema_snapshot(db_path)
        fts = {t for t in fresh["tables"] if t.startswith("torrents_fts")}
        missing_tables = (fresh["tables"] - fts) - snap["tables"]
        if missing_tables:
            errors.append(f"missing tables: {sorted(missing_tables)}")
        for table, cols in fresh["columns"].items():
            if table.startswith("torrents_fts") or table not in snap["columns"]:
                continue
            missing = set(cols) - set(snap["columns"][table])
            if missing:
                errors.append(f"{table} missing columns: {sorted(missing)}")
        missing_idx = {i for i in fresh["indexes"] if not i.startswith("sqlite_")} - snap["indexes"]
        if missing_idx:
            errors.append(f"missing indexes: {sorted(missing_idx)}")
        for table, expected in seeded.items():
            n = conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
            if n != expected:
                errors.append(f"{table} row count {n} != {expected}")
        d = conn.execute("SELECT status, policy_state FROM deferred_downloads WHERE infohash=?", (H,)).fetchone()
        # v2026-12-21c: valid authorized waiting rows become authorized_waiting;
        # legacy rows without valid authorization become review_required and never auto-send.
        expected_status = "authorized_waiting" if old_had_policy else "review_required"
        expected_policy = "authorized" if old_had_policy else "legacy_review"
        if not d or d[0] != expected_status or d[1] != expected_policy:
            errors.append(f"deferred row not preserved: {d}")
        t = conn.execute("SELECT title, code_key, size_bytes FROM torrents WHERE infohash=?", (H,)).fetchone()
        if not t or t[1] != "MAT001" or t[2] != 5 * 1024**3:
            errors.append(f"torrent row not preserved: {t}")
        si = conn.execute("SELECT size_conflict FROM source_items WHERE infohash=?", (H,)).fetchone()
        if not si or si[0] != 0:
            errors.append(f"source evidence not preserved: {si}")
        log = conn.execute("SELECT status FROM download_log WHERE infohash=?", (H,)).fetchone()
        if not log or log[0] != "added":
            errors.append(f"download ledger not preserved: {log}")
        if old_had_ops:
            op = conn.execute("SELECT status, selected_infohash FROM smart_operations WHERE request_id='matrix-op-1'").fetchone()
            expected_sel = H if old_had_selected else None
            if not op or op[0] != "uncertain" or op[1] != expected_sel:
                errors.append(f"unresolved operation not preserved: {op}")
        else:
            n = conn.execute("SELECT COUNT(*) FROM smart_operations").fetchone()[0]
            if n != 0:
                errors.append(f"unexpected smart_operations rows: {n}")
    finally:
        conn.close()
    return errors


def _static_column_before_index(root: pathlib.Path) -> list[str]:
    src = (root / "backend" / "app" / "db.py").read_text()
    errors: list[str] = []
    for m in re.finditer(r"ALTER TABLE smart_operations ADD COLUMN (\w+)", src):
        col = m.group(1)
        for im in re.finditer(r"CREATE INDEX[^\"']*ON smart_operations\(([^)]*)\)", src):
            if col in im.group(1) and im.start() < m.start():
                errors.append(f"index on smart_operations({col}) created before ALTER")
    return errors


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--root", default=str(pathlib.Path(__file__).resolve().parents[1]))
    ap.add_argument("--tags", default=",".join(TAGS_DEFAULT))
    ap.add_argument("--json-out", default="")
    args = ap.parse_args()
    root = pathlib.Path(args.root).resolve()
    tags = [t.strip() for t in args.tags.split(",") if t.strip()]
    now = int(time.time())
    report: dict = {"ok": True, "cases": [], "errors": []}
    tmp = pathlib.Path(tempfile.mkdtemp(prefix="suk-migration-matrix-"))
    try:
        cur_code = tmp / "current"
        (cur_code / "backend").mkdir(parents=True)
        shutil.copytree(root / "backend" / "app", cur_code / "backend" / "app")
        fresh_dir = tmp / "fresh-data"
        _init_db(cur_code, fresh_dir)
        _init_db(cur_code, fresh_dir)
        fresh_db = fresh_dir / "suk.db"
        fresh_snap = _schema_snapshot(fresh_db)
        errs = []
        conn = sqlite3.connect(fresh_db)
        if conn.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
            errs.append("empty db integrity_check failed")
        conn.close()
        report["cases"].append({"case": "empty+repeat", "ok": not errs, "errors": errs})
        report["errors"].extend(errs)

        for tag in tags:
            case_errs: list[str] = []
            code_dir = tmp / (tag + "-code")
            _archive_tag(root, tag, code_dir)
            data_dir = tmp / (tag + "-data")
            _init_db(code_dir, data_dir)
            old_db = data_dir / "suk.db"
            old_had_ops = False
            old_had_selected = False
            old_had_policy = False
            conn = sqlite3.connect(old_db)
            try:
                old_had_ops = _table_exists(conn, "smart_operations")
                if old_had_ops:
                    old_op_cols = {r[1] for r in conn.execute("PRAGMA table_info(smart_operations)")}
                    old_had_selected = "selected_infohash" in old_op_cols
                old_def_cols = {r[1] for r in conn.execute("PRAGMA table_info(deferred_downloads)")}
                old_had_policy = "policy_state" in old_def_cols and "auth_kind" in old_def_cols
                seeded = _seed(conn, now)
                conn.commit()
            finally:
                conn.close()
            _init_db(cur_code, data_dir)
            _init_db(cur_code, data_dir)
            case_errs.extend(_verify_migrated(old_db, fresh_snap, seeded, old_had_ops, old_had_selected, old_had_policy))
            report["cases"].append({"case": tag, "ok": not case_errs, "errors": case_errs,
                                    "seeded": seeded, "old_had_smart_operations": old_had_ops})
            report["errors"].extend(f"{tag}: {e}" for e in case_errs)

        partial_dir = tmp / "partial"
        (partial_dir / "backend").mkdir(parents=True)
        shutil.copytree(root / "backend" / "app", partial_dir / "backend" / "app")
        pdata = tmp / "partial-data"
        _init_db(partial_dir, pdata)
        pdb = pdata / "suk.db"
        conn = sqlite3.connect(pdb)
        conn.execute("DROP TABLE smart_operations")
        conn.execute("CREATE TABLE smart_operations (request_id TEXT PRIMARY KEY, user TEXT NOT NULL, fingerprint TEXT NOT NULL, mode TEXT NOT NULL, code_key TEXT, infohash TEXT, status TEXT NOT NULL, result_json TEXT NOT NULL DEFAULT '{}', created_at INTEGER NOT NULL, updated_at INTEGER NOT NULL, stage TEXT NOT NULL DEFAULT '')")
        conn.execute("INSERT INTO smart_operations(request_id,user,fingerprint,mode,code_key,infohash,status,created_at,updated_at,stage) VALUES('partial-1','u','fp','work','MAT001','','in_progress',1,2,'submitting')")
        conn.commit()
        conn.close()
        _init_db(partial_dir, pdata)
        conn = sqlite3.connect(pdb)
        try:
            cols = {r[1] for r in conn.execute("PRAGMA table_info(smart_operations)")}
            need = {"selected_infohash", "target_fp", "auth_fp", "owner_token", "heartbeat_at", "policy_version"}
            if not need <= cols:
                case_errs = [f"partial migration missing {sorted(need - cols)}"]
            else:
                row = conn.execute("SELECT status, stage FROM smart_operations WHERE request_id='partial-1'").fetchone()
                case_errs = [] if row == ("in_progress", "submitting") else [f"partial row changed: {row}"]
                idx = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='index'")}
                if "idx_smart_operations_unresolved" not in idx:
                    case_errs.append("partial migration missing unresolved index")
        finally:
            conn.close()
        report["cases"].append({"case": "partial-smart-operations", "ok": not case_errs, "errors": case_errs})
        report["errors"].extend(case_errs)

        static_errs = _static_column_before_index(root)
        if static_errs:
            report["errors"].extend(static_errs)
        report["cases"].append({"case": "column-before-index", "ok": not static_errs, "errors": static_errs})
        report["ok"] = not report["errors"]
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    text = json.dumps(report, ensure_ascii=False, indent=2)
    print(text)
    if args.json_out:
        pathlib.Path(args.json_out).write_text(text)
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
