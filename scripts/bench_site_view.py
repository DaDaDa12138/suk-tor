#!/usr/bin/env python3
"""站点视图（JavDB 分类页）基准：repo.list_torrents(code_source_id=...) + serialize。

站点视图比首页多走一次 source_items 归属查询，且因为带 source 条件会落到窗口函数
慢路径，是列表接口里最贵的一条。这个脚本用生产库副本量它，改查询前后各跑一次。

  SUK_DATA_DIR=/tmp/suk-bench .venv/bin/python scripts/bench_site_view.py
  SUK_DATA_DIR=/tmp/suk-bench .venv/bin/python scripts/bench_site_view.py --source-id 5
"""

from __future__ import annotations

import argparse
import json
import os
import statistics
import sys
import time
from pathlib import Path


def _pct(values: list[float], q: float) -> float:
    if len(values) == 1:
        return values[0]
    return statistics.quantiles(values, n=100)[int(q) - 1]


def _pick_source(conn) -> tuple[int, str, int]:
    row = conn.execute(
        """SELECT s.id, s.name, COUNT(*) AS n
             FROM sources s JOIN source_items si ON si.source_id = s.id
            WHERE s.kind = 'javdb'
            GROUP BY s.id ORDER BY n DESC LIMIT 1"""
    ).fetchone()
    if not row:
        raise SystemExit("库里没有 javdb 源")
    return int(row["id"]), row["name"], int(row["n"])


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--data-dir", default=os.environ.get("SUK_DATA_DIR", "data"))
    ap.add_argument("--source-id", type=int, default=0)
    ap.add_argument("--runs", type=int, default=15)
    ap.add_argument("--warmup", type=int, default=3)
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args()

    os.environ["SUK_DATA_DIR"] = str(Path(args.data_dir).resolve())
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))

    from app import config, db, repo  # noqa: E402
    from app.api.feed import serialize  # noqa: E402

    if not Path(config.DB_PATH).exists():
        raise SystemExit(f"找不到数据库：{config.DB_PATH}")

    with db.session() as conn:
        if args.source_id:
            row = conn.execute("SELECT id, name FROM sources WHERE id = ?", (args.source_id,)).fetchone()
            if not row:
                raise SystemExit(f"源不存在：{args.source_id}")
            sid, name = int(row["id"]), row["name"]
        else:
            sid, name, _n = _pick_source(conn)
        total = conn.execute("SELECT COUNT(*) FROM torrents").fetchone()[0]

    scenarios = {
        "site_date": {"page": 1, "limit": 48, "sort": "date"},
        "site_added": {"page": 1, "limit": 48, "sort": "added"},
        "site_seeders": {"page": 1, "limit": 48, "sort": "seeders"},
        "site_page2": {"page": 2, "limit": 48, "sort": "date"},
    }

    print(f"db={config.DB_PATH} torrents={total} source={sid}:{name}", file=sys.stderr)
    results = []
    for label, params in scenarios.items():
        call = dict(params, code_source_id=sid)
        for _ in range(args.warmup):
            repo.list_torrents(**call)
        samples: list[float] = []
        rows = 0
        for _ in range(args.runs):
            started = time.perf_counter()
            items, _count = repo.list_torrents(**call)
            [serialize(r) for r in items]
            samples.append((time.perf_counter() - started) * 1000)
            rows = len(items)
        result = {
            "scenario": label,
            "rows": rows,
            "p50_ms": round(statistics.median(samples), 2),
            "p95_ms": round(_pct(samples, 95), 2),
            "max_ms": round(max(samples), 2),
        }
        results.append(result)
        print(
            f"{label:14s} rows={rows:3d} p50={result['p50_ms']:7.2f}ms "
            f"p95={result['p95_ms']:7.2f}ms max={result['max_ms']:7.2f}ms",
            file=sys.stderr,
        )

    if args.json:
        print(json.dumps({"source_id": sid, "torrents": total, "results": results}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
