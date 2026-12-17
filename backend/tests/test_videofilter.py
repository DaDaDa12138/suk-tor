"""视频过滤 worker 已移除：不再对 qBittorrent 任务文件做任何写操作。"""

from __future__ import annotations

import inspect

from app import videofilter


def test_video_filter_is_disabled_stub() -> None:
    info = videofilter.status()
    assert info["enabled"] is False
    assert info["removed"] is True
    assert not hasattr(videofilter, "apply_filter")
    assert not hasattr(videofilter, "plan_skip")


def test_filter_loop_is_a_noop() -> None:
    assert inspect.iscoroutinefunction(videofilter.filter_loop)
