"""Shared timezone helpers for source time evidence.

JavDB and JavBus publish naive calendar times in Asia/Shanghai; RSS/Sukebei
timestamps are absolute UTC instants.  Keeping the mapping in one place makes
write-time reconciliation, SQL filters/group keys and API DTO dates agree.
"""
from __future__ import annotations

from datetime import datetime
from typing import Any
from zoneinfo import ZoneInfo

TZ_SHANGHAI = "Asia/Shanghai"
TZ_UTC = "UTC"


def source_timezone_name(source: Any) -> str:
    value = str(source or "")
    if value.startswith(("javdb", "javbus")):
        return TZ_SHANGHAI
    return TZ_UTC


def source_timezone(source: Any) -> ZoneInfo:
    return ZoneInfo(source_timezone_name(source))


def calendar_date(ts: Any, source: Any) -> str:
    return datetime.fromtimestamp(int(ts), tz=source_timezone(source)).date().isoformat()


def year_start_ts(year: Any) -> int:
    """Start of a calendar year in the site's Asia/Shanghai timezone."""
    return int(datetime(int(year), 1, 1, tzinfo=ZoneInfo(TZ_SHANGHAI)).timestamp())
