"""R1a shadow bridge for the Rust bencode scrape parser.

Python parse_scrape stays authoritative. When rust.scrape_shadow is enabled we
send the *same bytes already fetched by Python* to the Rust binary and compare
shapes. Results only feed counters; they never touch the DB, sorting or qB.
Any missing binary, timeout, crash or mismatch silently falls back to Python.
Logs carry only short counts and elapsed milliseconds, never response bytes.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import time
from pathlib import Path

logger = logging.getLogger(__name__)

DEFAULT_TIMEOUT = 0.25
METRICS: dict[str, float | int] = {
    "calls": 0,
    "compared": 0,
    "matches": 0,
    "mismatches": 0,
    "failures": 0,
    "last_ms": 0.0,
    "max_ms": 0.0,
}


def _enabled() -> bool:
    try:
        from . import settings_store

        return bool(settings_store.get("rust.scrape_shadow", False))
    except Exception:  # noqa: BLE001
        return False


def _binary() -> str | None:
    env = os.environ.get("SUK_RUST_SCRAPE_BIN")
    if env:
        return env
    try:
        from . import settings_store

        configured = settings_store.get("rust.scrape_bin", "")
    except Exception:  # noqa: BLE001
        configured = ""
    if configured:
        return str(configured)
    candidate = Path(__file__).resolve().parents[2] / "rust" / "target" / "release" / "suk-scrape"
    return str(candidate) if candidate.exists() else None


async def _run(binary: str, raw: bytes) -> dict | None:
    proc = await asyncio.create_subprocess_exec(
        binary,
        stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.DEVNULL,
    )
    try:
        out, _ = await asyncio.wait_for(proc.communicate(raw), timeout=DEFAULT_TIMEOUT)
    except asyncio.TimeoutError:
        proc.kill()
        await proc.wait()
        raise
    if proc.returncode != 0:
        return None
    return json.loads(out.decode("utf-8", "replace") or "{}")


async def shadow_compare(raw: bytes, python_result: dict) -> None:
    """Compare Rust parser output with Python on the same bytes (no network)."""
    if not _enabled():
        return
    binary = _binary()
    if not binary:
        METRICS["failures"] += 1
        return
    METRICS["calls"] += 1
    started = time.perf_counter()
    try:
        rust_result = await _run(binary, raw)
    except Exception:  # noqa: BLE001 - shadow never affects Python path
        METRICS["failures"] += 1
        return
    elapsed = (time.perf_counter() - started) * 1000.0
    METRICS["last_ms"] = round(elapsed, 3)
    METRICS["max_ms"] = max(float(METRICS["max_ms"]), elapsed)
    if not isinstance(rust_result, dict):
        METRICS["failures"] += 1
        return
    METRICS["compared"] += 1
    if rust_result == python_result:
        METRICS["matches"] += 1
    else:
        METRICS["mismatches"] += 1
        logger.warning(
            "rust scrape shadow mismatch: python=%d rust=%d",
            len(python_result),
            len(rust_result),
        )


def status() -> dict:
    total = int(METRICS["compared"])
    return {
        "enabled": _enabled(),
        "binary": bool(_binary()),
        **METRICS,
        "match_rate": round(int(METRICS["matches"]) / total, 4) if total else None,
    }
