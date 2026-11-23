#!/usr/bin/env python3
"""备份命令行：

    python scripts/backup.py                 # 备份到 data/backups，保留最近 7 份
    python scripts/backup.py --keep 14       # 保留 14 份
    python scripts/backup.py --media         # 连封面和图集一起打（体积大一个量级）
    python scripts/backup.py --verify data/backups/suk-20260101-120000.tar.gz

在 Docker 部署里直接用 ./scripts/backup.sh，把结果留在宿主机 ./data/backups。
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))

from app import backup  # noqa: E402


def main() -> int:
    parser = argparse.ArgumentParser(description="Suk 数据备份")
    parser.add_argument("--out", default=None, help="输出目录，默认 data/backups")
    parser.add_argument("--keep", type=int, default=7, help="保留最近几份，0 = 不清理")
    parser.add_argument("--data", default=None, help="数据目录，默认 SUK_DATA_DIR 或 ./data")
    parser.add_argument("--verify", default=None, help="只校验一个已有备份")
    parser.add_argument("--media", action="store_true",
                        help="连封面和图集一起打（默认 slim：只有库 + secret.key）")
    args = parser.parse_args()

    if args.verify:
        print(json.dumps(backup.verify(args.verify), ensure_ascii=False))
        return 0

    result = backup.run(out_dir=args.out, keep=args.keep, data_dir=args.data,
                        media=args.media)
    print(json.dumps(result, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
