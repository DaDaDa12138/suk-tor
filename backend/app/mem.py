"""进程内存读数与归还。

Python 进程的 RSS 由三部分组成：解释器堆、C 扩展（Pillow/SQLite）的分配、以及
glibc 为多线程保留的 arena。第三部分在负载过去后不会自动还给内核——一次 2 万行
的窗口排序、一轮封面解码都可能留下几十 MB 的空洞，看起来就像「内存泄漏」。

这里只做两件小事：读 `/proc/self/status` 给指标用；在重活之后调用 `malloc_trim`
把空闲的堆顶还给系统。不做强制 gc，也不碰第三方分配器。
"""

from __future__ import annotations

import ctypes
import logging
import os

logger = logging.getLogger(__name__)

_libc = None
_trim_checked = False


def _status() -> dict[str, int]:
    out: dict[str, int] = {}
    try:
        with open("/proc/self/status", "r", encoding="ascii") as fh:
            for line in fh:
                if line.startswith(("VmRSS:", "VmHWM:")):
                    key, _, rest = line.partition(":")
                    out[key.strip()] = int(rest.strip().split()[0])
    except (OSError, ValueError):
        pass
    return out


def rss_mb() -> float:
    """当前 RSS（MB），读不到时返回 0。"""
    return round(_status().get("VmRSS", 0) / 1024, 1)


def hwm_mb() -> float:
    """历史峰值 RSS（MB）。"""
    return round(_status().get("VmHWM", 0) / 1024, 1)


def trim() -> float:
    """把 glibc 空闲堆还给内核，返回归还后的 RSS（MB）。

    非 glibc（musl/macOS）上直接跳过；失败只记一次 debug，不影响主流程。
    """
    global _libc, _trim_checked
    if not _trim_checked:
        _trim_checked = True
        try:
            _libc = ctypes.CDLL("libc.so.6")
            _libc.malloc_trim.argtypes = [ctypes.c_size_t]
            _libc.malloc_trim.restype = ctypes.c_int
        except (OSError, AttributeError):
            _libc = None
            logger.debug("malloc_trim unavailable on this platform")
    if _libc is not None:
        try:
            _libc.malloc_trim(0)
        except Exception:  # noqa: BLE001 - 归还失败不值得中断任务
            logger.debug("malloc_trim failed", exc_info=True)
    return rss_mb()


def snapshot() -> dict[str, float | int]:
    """给 /api/health 与指标用的一行摘要。"""
    st = _status()
    return {
        "rss_mb": round(st.get("VmRSS", 0) / 1024, 1),
        "hwm_mb": round(st.get("VmHWM", 0) / 1024, 1),
        "pid": os.getpid(),
    }
