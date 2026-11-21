#!/usr/bin/env python3
"""把 JavDB 观众评分灌进库里（手动/一次性）。

日常不用跑这个：后台 loop 每 10 分钟补一批，抓 JavDB 列表时也会顺带把评分存下。
这个脚本的用处是**第一次铺量**——库里有 2000 多个番号只有 nyaa 的种子，等后台慢慢补
要好几天，手动跑一次能立刻把封面上的星星点亮。

    SUK_DATA_DIR=/path/to/data python scripts/backfill_ratings.py --limit 200
    SUK_DATA_DIR=/path/to/data python scripts/backfill_ratings.py --all --delay 2500

撞上限流（403）会自动停下并写好退避，隔几小时再跑就行——不要改大并发去硬顶，
搜索端点被封会连累列表页抓取。
"""
from __future__ import annotations

import argparse
import asyncio
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))

from app import db, ratings, settings_store  # noqa: E402


def main() -> int:
    ap = argparse.ArgumentParser(description="补抓 JavDB 观众评分")
    ap.add_argument("--limit", type=int, default=150, help="本次最多抓多少个番号（默认 150）")
    ap.add_argument("--all", action="store_true", help="一直抓到没有待抓的（可能很久）")
    ap.add_argument("--batch", type=int, default=0, help="每批多少个（默认用设置里的 rating.batch）")
    ap.add_argument("--delay", type=int, default=0, help="请求间隔毫秒（默认用设置里的值）")
    ap.add_argument("--dry-run", action="store_true", help="只看还有多少待抓，不发请求")
    args = ap.parse_args()

    db.init_db()
    patch: dict[str, int] = {}
    if args.delay > 0:
        patch["rating.delay_ms"] = args.delay
    if args.batch > 0:
        patch["rating.batch"] = args.batch
    if patch:
        settings_store.set_many(patch)

    status = ratings.status()
    print(f"有番号 {status['codes']} 个：已评分 {status['rated']}，待抓 {status['pending']}，"
          f"今日预算剩 {status['budget_left']}")
    if args.dry_run:
        for row in ratings.repo.codes_needing_rating(10):
            print("  ", row["code_key"], row.get("url") or "(要搜索)")
        return 0

    remaining = args.limit if not args.all else 10**9
    return asyncio.run(_run(remaining))


async def _run(remaining: int) -> int:
    """整个循环跑在同一个事件循环里。

    早先每批一个 ``asyncio.run``，httpx 的共享客户端会绑在上一批的 loop 上，
    第二批立刻报 ``RuntimeError: Event loop is closed``——所以这里只开一个 loop。
    """
    total = {"tried": 0, "ok": 0, "missing": 0, "error": 0}
    failures = 0
    while remaining > 0:
        step = min(remaining, max(1, int(settings_store.get("rating.batch", 15) or 15)))
        out = await ratings.backfill(step)
        if out["blocked"]:
            print(f"被限流：{out['reason']}；已写退避，过几小时再跑")
            return 2
        if out["tried"] == 0:
            print(f"停下来：{out['reason'] or '没有待抓的番号'}")
            break
        for key in ("tried", "ok", "missing", "error"):
            total[key] += int(out.get(key) or 0)
        remaining -= out["tried"]
        failures = failures + 1 if out["error"] else 0
        print(f"  累计 尝试 {total['tried']}｜成功 {total['ok']}｜无分 {total['missing']}｜"
              f"失败 {total['error']}｜预算剩 {out['budget_left']}")
        if failures >= 5:
            print("连续 5 批都有失败，先停下看看是不是限流/改版")
            return 3
        if out["budget_left"] <= 0:
            print("今日预算用完，明天继续（或临时调大 rating.daily_budget）")
            break

    stats = ratings.status()
    print(f"完成：已评分 {stats['rated']} / {stats['codes']}，平均 "
          f"{stats['avg_score'] if stats['avg_score'] else '—'} 分")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
