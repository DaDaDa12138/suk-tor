"""请求耗时统计：给 /api/metrics 提供计数，慢请求单独打一条 warning。"""

from __future__ import annotations

import logging
import threading
import time
from collections import defaultdict
from typing import Any

logger = logging.getLogger(__name__)

SLOW_MS = 1000.0

# uvicorn 在有 to_thread 的路径上会跨线程调 record；计数器必须加锁，
# 否则 defaultdict 的自增与 summary 的 dict() 快照会撞出 RuntimeError。
_LOCK = threading.Lock()
_REQUESTS: dict[str, int] = defaultdict(int)
_ROUTES: dict[str, dict[str, float]] = {}
_SLOW = 0
_TOTAL_SECONDS = 0.0
_MAX_SECONDS = 0.0
_SLOWEST = ""


def record(method: str, path: str, status: int, seconds: float, route: str = "") -> None:
    global _SLOW, _TOTAL_SECONDS, _MAX_SECONDS, _SLOWEST
    slow = seconds * 1000 >= SLOW_MS
    label = f"{method} {route or path}"
    with _LOCK:
        _REQUESTS[f"{status // 100}xx"] += 1
        _TOTAL_SECONDS += seconds
        if seconds > _MAX_SECONDS:
            _MAX_SECONDS = seconds
            _SLOWEST = f"{method} {path}"
        bucket = _ROUTES.get(label)
        if bucket is None:
            bucket = _ROUTES[label] = {"count": 0.0, "seconds": 0.0, "slow": 0.0}
        bucket["count"] += 1
        bucket["seconds"] += seconds
        if slow:
            _SLOW += 1
            bucket["slow"] += 1
    # 日志放锁外，避免慢 IO 挡住其它请求
    if slow:
        logger.warning("slow request %s %s -> %d in %.0f ms", method, path, status, seconds * 1000)
    else:
        logger.debug("%s %s -> %d in %.0f ms", method, path, status, seconds * 1000)


def summary() -> dict[str, Any]:
    with _LOCK:
        routes = {
            key: {
                "count": int(val["count"]),
                "seconds": round(val["seconds"], 3),
                "slow": int(val["slow"]),
            }
            for key, val in _ROUTES.items()
        }
        return {
            "requests": dict(_REQUESTS),
            "slow": _SLOW,
            "seconds": round(_TOTAL_SECONDS, 3),
            "max_seconds": round(_MAX_SECONDS, 3),
            "slowest": _SLOWEST,
            "routes": dict(sorted(routes.items(), key=lambda kv: kv[1]["seconds"], reverse=True)),
        }


def reset() -> None:
    """测试用：把计数清零。"""
    global _SLOW, _TOTAL_SECONDS, _MAX_SECONDS, _SLOWEST
    with _LOCK:
        _REQUESTS.clear()
        _ROUTES.clear()
        _SLOW = 0
        _TOTAL_SECONDS = 0.0
        _MAX_SECONDS = 0.0
        _SLOWEST = ""


def now() -> float:
    return time.perf_counter()
