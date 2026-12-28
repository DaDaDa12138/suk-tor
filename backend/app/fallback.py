"""On-demand JavBus fallback for an explicit send (v2026-12-23r).

Triggered only when the user explicitly sends a code/version and the selected
source has no eligible candidate.  It calls the already-authorized JavBus API
adapter for ONE exact work, validates identity, persists the rows idempotently
under that source (never overwriting another source's evidence), and returns
the hashes so the normal selector / probe / oversize / qB final gate decide.
"""
from __future__ import annotations

import asyncio
import logging
import re
import time
from typing import Any

from . import db, repo, sites_javbus, sources

logger = logging.getLogger("app.fallback")

FALLBACK_BUDGET = 20.0
_CODE_NORM = re.compile(r"[^A-Za-z0-9]")


def _empty() -> dict[str, Any]:
    return {"fallback_attempted": False, "fallback_result": "not_attempted",
            "fallback_count": 0, "fallback_reason": "", "fallback_latency_ms": 0}


def _norm(value: Any) -> str:
    return _CODE_NORM.sub("", str(value or "")).upper()


def _finish(info: dict[str, Any], started: float) -> dict[str, Any]:
    info["fallback_latency_ms"] = int((time.monotonic() - started) * 1000)
    return info


async def javbus_fallback(source_id: int, code_key: str) -> dict[str, Any]:
    """One on-demand JavBus lookup for a send whose selected source has no candidate."""
    started = time.monotonic()
    info = _empty()
    try:
        sid = int(source_id or 0)
    except (TypeError, ValueError):
        sid = 0
    src = sources.get_source(sid) if sid else None
    if not src or str(src.get("kind") or "") != "javbus" or not int(src.get("enabled") or 0):
        return _finish(info, started)
    code = str(code_key or "").strip()
    if not code:
        return _finish(info, started)
    info["fallback_attempted"] = True
    # One absolute 20s network deadline shared by search/detail/magnet.  The
    # adapter owns the only timer, so a slow cancellation cleanup after a
    # magnet-stage timeout cannot race an outer wait_for and lose parsed work.
    network_deadline = started + max(0.0, float(FALLBACK_BUDGET))
    try:
        with sites_javbus.on_demand_deadline_at(network_deadline):
            res = await sites_javbus.fetch_work(src, code)
    except asyncio.CancelledError:
        raise
    except asyncio.TimeoutError:
        info.update(fallback_result="unavailable", fallback_reason="timeout")
        return _finish(info, started)
    except Exception as exc:  # noqa: BLE001 - a fallback must never break the send path
        logger.warning("javbus fallback failed: %s", type(exc).__name__)
        info.update(fallback_result="unavailable", fallback_reason="error")
        return _finish(info, started)
    res = res if isinstance(res, dict) else {}
    reason = str(res.get("reason") or "")
    work = res.get("work") if isinstance(res.get("work"), dict) else None
    items = [i for i in (res.get("items") or []) if isinstance(i, dict)]
    # A valid work detail with no usable magnet index / no magnet is NOT a
    # failed lookup: keep the work metadata (metadata-only, never a version,
    # never a send candidate) and report the version-stage reason separately.
    metadata_only = False
    metadata_reasons = ("detail_structure_unknown", "no_magnet",
                        "response_too_many", "response_too_large", "timeout")
    if not res.get("ok"):
        if reason in ("no_work", "invalid_code", "identity_mismatch",
                      "authorization_revoked", "auth_fail"):
            info.update(fallback_result=reason, fallback_reason=reason)
            return _finish(info, started)
        if work is not None:
            # Detail metadata is valid even when the version stage failed or
            # overflowed the bounded response; persist metadata-only.
            metadata_only = True
        elif reason in metadata_reasons:
            info.update(fallback_result=reason, fallback_reason=reason)
            return _finish(info, started)
        else:
            info.update(fallback_result="unavailable", fallback_reason=(reason or "unavailable")[:40])
            return _finish(info, started)
    # Identity: every row must carry the requested code (normalized) and a hash.
    wanted = _norm(code)
    good = [i for i in items if _norm(i.get("code") or i.get("code_key")) == wanted
            and str(i.get("infohash") or "")]
    if not good and not metadata_only:
        info.update(fallback_result="identity_mismatch", fallback_reason="identity_mismatch")
        return _finish(info, started)
    revoked = False
    try:
        # Both writes (items + work metadata/evidence) land in ONE transaction.
        # Re-check authorization inside the transaction: a source disabled while
        # the HTTP fetch was in flight must not be written to.
        with db.atomic() as conn:
            row = conn.execute("SELECT kind, enabled FROM sources WHERE id = ?", (sid,)).fetchone()
            if row is None or str(row["kind"] or "") != "javbus" or not int(row["enabled"] or 0):
                revoked = True
            else:
                if good:
                    repo.upsert_items(good, source_id=sid)
                if work is not None:
                    repo.upsert_javbus_works(sid, [work])
    except Exception as exc:  # noqa: BLE001
        logger.warning("javbus fallback persist failed: %s", type(exc).__name__)
        info.update(fallback_result="unavailable", fallback_reason="persist_failed")
        return _finish(info, started)
    if revoked:
        info.update(fallback_result="authorization_revoked", fallback_reason="authorization_revoked")
        return _finish(info, started)
    if metadata_only or not good:
        # Rate limiting is a real magnet-stage result, not an empty magnet list;
        # keep parsed work metadata metadata-only but do not rewrite the reason.
        stage_reason = (
            "rate_limited"
            if reason == "rate_limited"
            else reason if reason in metadata_reasons else "no_magnet"
        )
        info.update(fallback_result=stage_reason, fallback_reason=stage_reason)
        info["fallback_metadata_only"] = 1
        return _finish(info, started)
    info.update(fallback_result="ok", fallback_count=len(good))
    info["hashes"] = [str(i["infohash"]) for i in good]
    return _finish(info, started)
