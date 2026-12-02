#!/usr/bin/env python3
"""列表接口基准：直接量 repo.list_torrents + serialize，不含网络与鉴权。

在容器里跑（镜像已带 backend 与真实 /data）：
  docker run --rm -v /opt/suk/data:/data nick404/suk:latest \
      python /app/scripts/bench_feed.py --data-dir /data

本地：
  SUK_DATA_DIR=data .venv/bin/python scripts/bench_feed.py
"""

from __future__ import annotations

import argparse
import json
import os
import statistics
import sys
import time
from pathlib import Path

SCENARIOS: dict[str, dict] = {
    "default": {"page": 1, "limit": 48, "sort": "date"},
    "page2": {"page": 2, "limit": 48, "sort": "date"},
    "sort_added": {"page": 1, "limit": 48, "sort": "added"},
    "sort_seeders": {"page": 1, "limit": 48, "sort": "seeders"},
    "min_size_2g": {"page": 1, "limit": 48, "min_size": 2 * 1024**3},
    "hide_downloaded": {"page": 1, "limit": 48, "hide_downloaded": True},
    "all_versions": {"page": 1, "limit": 48, "all_versions": True},
    "search_ssis": {"page": 1, "limit": 48, "query": "SSIS"},
}


def _pct(values: list[float], q: float) -> float:
    if len(values) == 1:
        return values[0]
    return statistics.quantiles(values, n=100)[int(q) - 1]


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--data-dir", default=os.environ.get("SUK_DATA_DIR", "data"))
    ap.add_argument("--runs", type=int, default=15)
    ap.add_argument("--warmup", type=int, default=3)
    ap.add_argument("--only", default="", help="逗号分隔的场景名")
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args()

    os.environ["SUK_DATA_DIR"] = str(Path(args.data_dir).resolve())
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))

    from app import config, db  # noqa: E402
    from app.api.feed import serialize  # noqa: E402
    from app import repo  # noqa: E402

    if not Path(config.DB_PATH).exists():
        raise SystemExit(f"找不到数据库：{config.DB_PATH}")
    with db.session() as conn:
        rows = conn.execute("SELECT COUNT(*) FROM torrents").fetchone()[0]
    size_mb = Path(config.DB_PATH).stat().st_size / 1024 / 1024
    print(f"db={config.DB_PATH} rows={rows} size={size_mb:.1f}MB", file=sys.stderr)

    names = [n.strip() for n in args.only.split(",") if n.strip()] or list(SCENARIOS)
    results = []
    for name in names:
        params = SCENARIOS[name]
        for _ in range(args.warmup):
            repo.list_torrents(**params)
        samples: list[float] = []
        count = 0
        for _ in range(args.runs):
            started = time.perf_counter()
            items, _total = repo.list_torrents(**params)
            payload = [serialize(r) for r in items]
            samples.append((time.perf_counter() - started) * 1000)
            count = len(payload)
        row = {
            "scenario": name,
            "rows": count,
            "p50_ms": round(statistics.median(samples), 2),
            "p95_ms": round(_pct(samples, 95), 2),
            "max_ms": round(max(samples), 2),
        }
        results.append(row)
        print(
            f"{name:16s} rows={count:3d} p50={row['p50_ms']:7.2f}ms "
            f"p95={row['p95_ms']:7.2f}ms max={row['max_ms']:7.2f}ms",
            file=sys.stderr,
        )

    if args.json:
        print(json.dumps({"rows": rows, "db_mb": round(size_mb, 1), "results": results}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
