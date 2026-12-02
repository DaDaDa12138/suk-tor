#!/usr/bin/env python3
"""容器内看 Python 进程的内存分布。

  docker exec suk python /app/scripts/mem_probe.py            # 看自己（导入 app 后的基线）
  docker exec suk python /app/scripts/mem_probe.py --pid 7    # 看正在跑的 uvicorn（可能被 Yama 挡）

不启动服务、不写库；只读 /proc。
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys


def _status(pid: int) -> dict[str, int]:
    out: dict[str, int] = {}
    try:
        with open(f"/proc/{pid}/status", "r", encoding="ascii") as fh:
            for line in fh:
                if line.startswith(("VmRSS:", "VmHWM:", "VmSize:", "Threads:")):
                    key, _, rest = line.partition(":")
                    out[key.strip()] = int(rest.strip().split()[0])
    except OSError as exc:
        out["error"] = str(exc)
    return out


def _mappings(pid: int, limit: int = 12) -> list[tuple[int, str]]:
    rows: list[tuple[int, str]] = []
    try:
        header = ""
        with open(f"/proc/{pid}/smaps", "r", encoding="utf-8", errors="replace") as fh:
            for line in fh:
                if re.match(r"^[0-9a-f]+-[0-9a-f]+ ", line):
                    header = line.rstrip()
                elif line.startswith("Rss:"):
                    rows.append((int(line.split()[1]), header))
    except OSError as exc:
        return [(0, f"maps unavailable: {exc}")]
    rows.sort(reverse=True)
    return rows[:limit]


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--pid", type=int, default=0, help="默认 0 = 自己")
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args()
    pid = args.pid or os.getpid()
    st = _status(pid)
    maps = _mappings(pid)
    if args.json:
        print(json.dumps({"pid": pid, "status": st, "top": maps}, ensure_ascii=False))
        return 0
    print(f"pid={pid} rss={st.get('VmRSS', 0) / 1024:.1f}MB hwm={st.get('VmHWM', 0) / 1024:.1f}MB "
          f"threads={st.get('Threads', 0)}")
    for rss, line in maps:
        print(f"{rss / 1024:8.1f} MB  {line}")
    if maps and maps[0][0] == 0:
        print("提示：以非 root 运行时读别的进程 maps 会被 Yama 挡住；看自己用默认 --pid 0。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
