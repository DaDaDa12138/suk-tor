"""请求耗时统计：给 /api/metrics 提供计数，慢请求单独打一条 warning。"""

from __future__ import annotations

import logging
import time
from collections import defaultdict
from typing import Any

logger = logging.getLogger(__name__)

SLOW_MS = 1000.0

_REQUESTS: dict[str, int] = defaultdict(int)
_SLOW = 0
_TOTAL_SECONDS = 0.0
_MAX_SECONDS = 0.0
_SLOWEST = ""


def record(method: str, path: str, status: int, seconds: float) -> None:
    global _SLOW, _TOTAL_SECONDS, _MAX_SECONDS, _SLOWEST
    _REQUESTS[f"{status // 100}xx"] += 1
    _TOTAL_SECONDS += seconds
    if seconds > _MAX_SECONDS:
        _MAX_SECONDS = seconds
        _SLOWEST = f"{method} {path}"
    if seconds * 1000 >= SLOW_MS:
        _SLOW += 1
        logger.warning("slow request %s %s -> %d in %.0f ms", method, path, status, seconds * 1000)
    else:
        logger.debug("%s %s -> %d in %.0f ms", method, path, status, seconds * 1000)


def summary() -> dict[str, Any]:
    return {
        "requests": dict(_REQUESTS),
        "slow": _SLOW,
        "seconds": round(_TOTAL_SECONDS, 3),
        "max_seconds": round(_MAX_SECONDS, 3),
        "slowest": _SLOWEST,
    }


def reset() -> None:
    """测试用：把计数清零。"""
    global _SLOW, _TOTAL_SECONDS, _MAX_SECONDS, _SLOWEST
    _REQUESTS.clear()
    _SLOW = 0
    _TOTAL_SECONDS = 0.0
    _MAX_SECONDS = 0.0
    _SLOWEST = ""


def now() -> float:
    return time.perf_counter()
