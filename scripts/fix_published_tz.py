#!/usr/bin/env python
"""一次性修复：把历史 `published_at` 从"按本机时区解释"纠正回 UTC。

背景
----
sukebei 的 RSS 把 pubDate 写成 `Sat, 07 Nov 2026 09:38:49 -0000`。
RFC 2822 里 `-0000` 表示"时区未知"，Python 的 `parsedate_to_datetime()` 会返回
naive datetime；早期版本的 `feed.parse_rss()` 直接 `.timestamp()`，于是按宿主机时区
解释（本机是 Asia/Shanghai，UTC+8），整批发布时间被写早了 8 小时 —— 表现就是
"刚发布的种子显示 9 小时前"。

修复分两步：
1. `feed.parse_rss()` 已改为把 naive 时间当作 UTC（见 `backend/app/feed.py`）；
2. 本脚本把已经写进库里的旧数据整体平移回正确值。

脚本带幂等标记（settings 表 `migration.published_tz_v1`），重复执行不会二次平移。

用法
----
    .venv/bin/python scripts/fix_published_tz.py            # 执行
    .venv/bin/python scripts/fix_published_tz.py --dry-run  # 只看影响行数
    .venv/bin/python scripts/fix_published_tz.py --offset 28800   # 手动指定秒数
"""

from __future__ import annotations

import argparse
import datetime as dt
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))

from app import config, db, settings_store  # noqa: E402

MARKER = "migration.published_tz_v1"


def local_offset_seconds() -> int:
    """宿主机当前 UTC 偏移（本机为 +28800 秒）。"""
    return int(dt.datetime.now().astimezone().utcoffset().total_seconds())


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--offset", type=int, default=None, help="平移秒数，默认取宿主机 UTC 偏移")
    ap.add_argument("--force", action="store_true", help="忽略幂等标记，强制再跑一次")
    args = ap.parse_args()

    db.init_db()
    offset = args.offset if args.offset is not None else local_offset_seconds()

    with db.session() as conn:
        total = conn.execute("SELECT COUNT(*) FROM torrents").fetchone()[0]
        done = conn.execute(
            "SELECT value FROM settings WHERE key=?", (MARKER,)
        ).fetchone()

    print(f"数据库: {config.DB_PATH}")
    print(f"记录数: {total}   平移量: {offset:+d}s   已完成标记: {done[0] if done else '无'}")

    if done and not args.force:
        print("已经修复过，跳过（要重跑加 --force）。")
        return 0
    if total == 0:
        print("库里没有数据，无需处理。")
        return 0
    if offset == 0:
        print("宿主机时区就是 UTC，历史数据没有偏移，只写标记。")
    if args.dry_run:
        print("dry-run：未写入。")
        return 0

    with db.session() as conn:
        conn.execute("UPDATE torrents SET published_at = published_at + ?", (offset,))
        sample = conn.execute(
            "SELECT title, published_at FROM torrents ORDER BY published_at DESC LIMIT 3"
        ).fetchall()

    settings_store.set_many({MARKER: str(offset)})
    print("已平移。最新三条:")
    for row in sample:
        when = dt.datetime.fromtimestamp(row["published_at"], dt.timezone.utc).astimezone(config.TZ)
        print(f"  {when:%Y-%m-%d %H:%M:%S} {config.TZ_NAME}  {row['title'][:52]}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
