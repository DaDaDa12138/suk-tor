"""订阅源适配器共用的小工具。

搬出来的理由：`_hex_from_btih` 同时被 sites.py（nyaa/knaben/apibay/RSS 用）和
sites_javdb.py（列表页的磁力链）需要。如果 sites_javdb 反过来 `from .sites import`，
两边就循环导入了。
"""
from __future__ import annotations

from typing import Any


def to_int(value: Any) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return 0


def hex_from_btih(raw: str) -> str | None:
    """32 位 base32 的 btih 转 40 位 hex；已经是 hex 就小写返回。"""
    if len(raw) == 40:
        return raw.lower()
    if len(raw) == 32:
        from .feed import _btih

        try:
            return _btih(f"magnet:?xt=urn:btih:{raw}")
        except Exception:  # noqa: BLE001
            return None
    return None
