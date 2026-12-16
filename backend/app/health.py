"""`/api/health` 的载荷构造。

原来这段写在 `main.py` 的路由函数里。首屏合并请求（`/api/bootstrap`）也要
同一份数据，而 `api/bootstrap.py` 反过来 import main 会成环——所以抽出来。
"""

from __future__ import annotations

import time
from typing import Any

from . import (
    config,
    covers,
    deferred,
    feed,
    gallery,
    javdb_auth,
    maintenance,
    mem,
    notify,
    peers,
    repo,
    settings_store,
    translate_worker,
    videofilter,
)


async def snapshot(probe_qbit: bool = False) -> dict[str, Any]:
    source = str(settings_store.get("feed.url") or config.DEFAULT_RSS)
    data: dict[str, Any] = {
        "ok": True,
        "timezone": config.TZ_NAME,
        "server_time": int(time.time()),
        "server_time_local": config.now_local().isoformat(timespec="seconds"),
        "db": repo.stats(),
        "feed": repo.feed_state(source),
        "notify": notify.status(),
        "peers": peers.status(),
        "javdb": javdb_auth.status(),
        "videofilter": videofilter.status(),
        "gallery": gallery.status(),
        "maintenance": maintenance.status(),
        "translate": translate_worker.status(),
        "deferred": deferred.status(),
        "workers": config.WORKERS,
        "process": mem.snapshot(),
        "worker": {
            "feed": feed.status(),
            "covers": covers.status(),
            "interval_sec": int(settings_store.get("feed.interval_sec") or 600),
        },
    }
    if probe_qbit:
        from . import qbit

        data["qbit"] = await qbit.probe()
    return data
