"""已停用：本版本起 qBittorrent 只读 + 仅提交，不再读取文件列表或改文件优先级。
保留模块名仅为兼容旧导入；任何入口都不会启动过滤任务或写 qB。"""
from __future__ import annotations

from typing import Any


def status() -> dict[str, Any]:
    return {"enabled": False, "running": False, "runs": 0, "ad_max_bytes": 0, "removed": True}


async def filter_loop() -> None:
    return None


async def run_once() -> dict[str, Any]:
    return {"ok": False, "removed": True}
