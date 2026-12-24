#!/usr/bin/env python3
"""Read-only coverage/feed/source-workbench benchmark.

Measures SQL statement count, snapshot read-hold, p50/p95 latency, peak Python
allocation and write throughput on a *copy* of a database.  The production
database is never opened for writing.

  SUK_DATA_DIR=/tmp/sukbench .venv/bin/python scripts/bench_coverage.py \
      --data-dir /tmp/sukbench --source-id 14 --init

``--init`` applies the current schema/migrations to the copy first; omit it for
a database that is already current.
"""
from __future__ import annotations

import argparse
import json
import math
import os
import statistics
import sys
import time
import tracemalloc
import uuid
from pathlib import Path

BASE = Path(__file__).resolve().parents[1]


def _p95(values: list[float]) -> float:
    ordered = sorted(values)
    if len(ordered) == 1:
        return ordered[0]
    return ordered[min(len(ordered) - 1, math.ceil(0.95 * len(ordered)) - 1)]


def _timed(fn, runs: int, warmup: int) -> list[float]:
    for _ in range(warmup):
        fn()
    samples: list[float] = []
    for _ in range(runs):
        started = time.perf_counter()
        fn()
        samples.append((time.perf_counter() - started) * 1000.0)
    return samples


def _traced(db, fn) -> dict:
    """Run one call while counting SQL and timing BEGIN/COMMIT."""
    original = db.connect
    state = {"count": 0, "begin": None, "commit": None, "first": None, "last": None}

    def connect():
        conn = original()

        def trace(sql: str) -> None:
            now = time.perf_counter()
            state["count"] += 1
            if state["first"] is None:
                state["first"] = now
            state["last"] = now
            head = sql.lstrip().upper()
            if head.startswith("BEGIN"):
                state["begin"] = now
            elif head.startswith("COMMIT"):
                state["commit"] = now

        conn.set_trace_callback(trace)
        return conn

    db.connect = connect
    try:
        fn()
    finally:
        db.connect = original
    hold = None
    if state["begin"] is not None and state["commit"] is not None:
        hold = (state["commit"] - state["begin"]) * 1000.0
    span = None
    if state["first"] is not None and state["last"] is not None:
        span = (state["last"] - state["first"]) * 1000.0
    return {"sql_count": state["count"], "snapshot_hold_ms": hold, "db_span_ms": span}


def _peak_memory(fn) -> float:
    tracemalloc.start()
    try:
        fn()
        _current, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()
    return peak / (1024.0 * 1024.0)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--data-dir", default=os.environ.get("SUK_DATA_DIR", "data"))
    ap.add_argument("--source-id", type=int, default=0)
    ap.add_argument("--runs", type=int, default=15)
    ap.add_argument("--warmup", type=int, default=3)
    ap.add_argument("--init", action="store_true")
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args()

    data_dir = Path(args.data_dir).resolve()
    os.environ["SUK_DATA_DIR"] = str(data_dir)
    os.environ["SUK_WORKERS"] = "0"
    sys.path.insert(0, str(BASE / "backend"))

    from app import config, db, identity, repo, repo_list, source_health  # noqa: E402
    from app import sources  # noqa: E402

    if not Path(config.DB_PATH).exists():
        raise SystemExit(f"数据库不存在：{config.DB_PATH}")
    if args.init:
        db.init_db()

    with db.session() as conn:
        if args.source_id:
            row = conn.execute(
                "SELECT id, name, kind FROM sources WHERE id=?", (args.source_id,)
            ).fetchone()
            if not row:
                raise SystemExit(f"来源不存在：{args.source_id}")
            sid, sname, skind = int(row["id"]), row["name"], row["kind"]
        else:
            row = conn.execute(
                """SELECT s.id, s.name, s.kind, COUNT(*) AS n
                     FROM sources s JOIN source_items si ON si.source_id=s.id
                    GROUP BY s.id ORDER BY n DESC LIMIT 1"""
            ).fetchone()
            if not row:
                raise SystemExit("数据库里没有带来源记录的源")
            sid, sname, skind = int(row["id"]), row["name"], row["kind"]
        totals = {
            "torrents": conn.execute("SELECT COUNT(*) FROM torrents").fetchone()[0],
            "source_items": conn.execute("SELECT COUNT(*) FROM source_items").fetchone()[0],
            "relations": conn.execute(
                "SELECT COUNT(*) FROM source_items WHERE source_id=?", (sid,)
            ).fetchone()[0],
        }

    def coverage() -> None:
        repo_list.source_coverage(sid, include_downloaded=True, preferred="all")

    def feed() -> None:
        # Mirror the endpoint: one explicit read snapshot for the list and its
        # source overlay/identity reads.
        with db.read_snapshot():
            rows, _total = repo_list.list_torrents(
                page=1, limit=48, source_id=sid, include_downloaded=True, preferred=""
            )
            rows = repo.apply_source_evidence(rows, sid)
            codes = [r["code_key"] for r in rows if r.get("code_key")]
            if codes:
                identity.resolve_many(codes)

    def health() -> None:
        source_health.clear_cache()
        source_health.snapshot()

    scenarios = {
        "coverage": coverage,
        "feed": feed,
        "source_health": health,
    }
    results = []
    for label, fn in scenarios.items():
        samples = _timed(fn, args.runs, args.warmup)
        traced = _traced(db, fn)
        memory = _peak_memory(fn)
        result = {
            "scenario": label,
            "sql_count": traced["sql_count"],
            "snapshot_hold_ms": None if traced["snapshot_hold_ms"] is None else round(traced["snapshot_hold_ms"], 2),
            "db_span_ms": None if traced["db_span_ms"] is None else round(traced["db_span_ms"], 2),
            "p50_ms": round(statistics.median(samples), 2),
            "p95_ms": round(_p95(samples), 2),
            "peak_py_mib": round(memory, 2),
        }
        results.append(result)
        print(
            f"{label:14s} sql={result['sql_count']:4d} "
            f"p50={result['p50_ms']:7.2f}ms p95={result['p95_ms']:7.2f}ms "
            f"hold={result['snapshot_hold_ms']} span={result['db_span_ms']} "
            f"mem={result['peak_py_mib']}MiB",
            file=sys.stderr,
        )

    # Bounded write throughput on the same disposable copy.
    suffix = uuid.uuid4().hex
    bench_source = int(sources.save_source({
        "name": f"Bench writes {suffix}", "kind": "nyaa",
        "url": f"https://example.invalid/{suffix}/rss",
    })["id"])
    items = []
    for i in range(1000):
        infohash = f"{uuid.uuid4().hex}{i:08x}"[:40]
        code = f"BN{suffix[:6]}{i:04d}"
        items.append({
            "infohash": infohash, "title": f"{code} Synthetic", "code": code,
            "code_key": code, "size_bytes": 8 * 1024 ** 3, "seeders": 1,
            "leechers": 0, "completed": 0, "seeders_known": True,
            "magnet": f"magnet:?xt=urn:btih:{infohash}",
            "view_url": f"https://example.invalid/view/{infohash}",
        })
    started = time.perf_counter()
    repo.upsert_items(items, source_id=bench_source)
    write_seconds = time.perf_counter() - started
    write = {
        "rows": len(items),
        "seconds": round(write_seconds, 3),
        "rows_per_s": round(len(items) / write_seconds, 1),
    }

    payload = {
        "db": str(config.DB_PATH),
        "source": {"id": sid, "name": sname, "kind": skind},
        "totals": totals,
        "runs": args.runs,
        "results": results,
        "write": write,
    }
    if args.json:
        print(json.dumps(payload, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
