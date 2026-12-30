"""按来源标题修订维护的翻译队列（v2026-12-21c）。

核心约束：
- 每条 source_items 的标题只写本源 source_translations，绝不跨来源或写全局。
- tr_* 是队列/展示的索引列；source_translations 是译文账本。
- 429 不消耗尝试次数；其他错误有界指数退避；成功后旧修订自动失效。
"""

from __future__ import annotations

import asyncio
import logging
import time
from typing import Any

from . import repo, translator

logger = logging.getLogger(__name__)

_source_queue: asyncio.PriorityQueue[tuple[int, int, int, str, str]] | None = None
_source_queued: set[tuple[int, str]] = set()
_source_seq = 0

LAST_TICK = 0.0
RUNS = 0
DONE = 0
FAILED = 0
SKIPPED = 0
LAST_ERROR = ""
PAUSED_UNTIL = 0.0

_OVERVIEW_CACHE: tuple[float, dict[str, Any]] | None = None


def reset_pause() -> None:
    """Explicit config reset clears both the provider and worker pause views."""
    global PAUSED_UNTIL
    translator.reset_pause()
    PAUSED_UNTIL = 0.0


def record_failure(error: str, *, status: int = 0) -> None:
    """Record one real provider failure and keep both pause views in sync."""
    global LAST_ERROR, PAUSED_UNTIL
    LAST_ERROR = str(error)[:200]
    translator.note_failure(str(error), status=status)
    PAUSED_UNTIL = translator.PAUSED_UNTIL


def record_success(expected_version: int) -> bool:
    """Clear both pause views only when no newer failure intervened."""
    global PAUSED_UNTIL
    if not translator.note_success(expected_version=expected_version):
        return False
    PAUSED_UNTIL = 0.0
    return True


def _sq() -> asyncio.PriorityQueue[tuple[int, int, int, str, str]]:
    global _source_queue
    if _source_queue is None:
        _source_queue = asyncio.PriorityQueue()
    return _source_queue


def _service_configured() -> bool:
    cfg = translator.settings()
    return bool(cfg.get("enabled")) and cfg.get("provider") != "off"


def _source_eligible(source_id: int) -> bool:
    """Enabled AND effective 中文优先 (explicit original override wins)."""
    from . import sources

    src = sources.get_source(int(source_id))
    if not src or not src.get("enabled"):
        return False
    params = src.get("params") if isinstance(src.get("params"), dict) else {}
    return str(params.get("title_language") or "zh").lower() != "original"


def _push_source(source_id: int, infohash: str, title: str, published_at: int) -> None:
    global _source_seq
    key = (int(source_id), str(infohash))
    if not infohash or key in _source_queued:
        return
    _source_seq += 1
    _source_queued.add(key)
    _sq().put_nowait((-int(published_at or 0), _source_seq, int(source_id), str(infohash), title))


def enqueue_source_hashes(source_id: int | None, hashes: list[str] | set[str] | tuple[str, ...]) -> int:
    """Queue source-scoped translations for newly committed items."""
    if not source_id or not _service_configured():
        return 0
    rows = repo.source_translation_targets(int(source_id), list(hashes))
    for row in rows:
        _push_source(int(source_id), row["infohash"], row["title"], row.get("published_at") or 0)
    return len(rows)


def enqueue_sources(limit: int = 200) -> int:
    """Fair bounded rescan: every eligible source gets a share each pass."""
    if not _service_configured() or limit <= 0:
        return 0
    from . import sources

    eligible = []
    for src in sources.list_sources():
        params = src.get("params") if isinstance(src.get("params"), dict) else {}
        if src.get("enabled") and str(params.get("title_language") or "zh").lower() != "original":
            eligible.append(int(src["id"]))
    if not eligible:
        return 0
    per = max(1, limit // len(eligible))
    added = 0
    left = list(eligible)
    while left and added < limit:
        progressed = False
        for sid in list(left):
            if added >= limit:
                break
            rows = repo.rows_missing_source_translation(sid, min(per, limit - added))
            for row in rows:
                _push_source(sid, row["infohash"], row["title"], row.get("published_at") or 0)
            added += len(rows)
            if rows:
                progressed = True
            else:
                left.remove(sid)
        if not progressed:
            break
    return added


def backfill_all(limit: int = 5000) -> dict[str, Any]:
    """POST /api/translate/run: enqueue all enabled sources' missing work."""
    overview = repo.translation_overview()
    queued = enqueue_sources(int(limit)) if _service_configured() else 0
    totals = overview.get("totals") or {}
    missing = int(totals.get("pending", 0)) + int(totals.get("stale", 0)) + int(totals.get("failed", 0))
    return {
        "ok": True, "queued": queued, "total": missing,
        "status": {k: int(totals.get(k, 0)) for k in
                   ("total", "ok", "not_needed", "pending", "stale", "failed", "giveup")},
        "coverage_pct": totals.get("coverage_pct", 0.0),
        "configured": _service_configured(),
        "sources": overview.get("source_count", 0),
    }


def source_queue_size() -> int:
    return _sq().qsize()


def queue_size() -> int:
    return source_queue_size()


def _overview_cached() -> dict[str, Any]:
    global _OVERVIEW_CACHE
    now = time.time()
    if _OVERVIEW_CACHE and now - _OVERVIEW_CACHE[0] < 15.0:
        return _OVERVIEW_CACHE[1]
    try:
        overview = repo.translation_overview()
    except Exception:  # noqa: BLE001
        overview = {"totals": {}, "sources": [], "source_count": 0}
    _OVERVIEW_CACHE = (now, overview)
    return overview


def status() -> dict[str, Any]:
    tick_age = int(time.time() - LAST_TICK) if LAST_TICK else None
    return {
        "alive": bool(LAST_TICK and time.time() - LAST_TICK < 180),
        "tick_age": tick_age,
        "queued": queue_size(),
        "queued_sources": source_queue_size(),
        "runs": RUNS,
        "done": DONE,
        "failed": FAILED,
        "skipped": SKIPPED,
        "error": LAST_ERROR,
        "paused": time.time() < PAUSED_UNTIL,
        "last": dict(translator.LAST),
        "overview": _overview_cached(),
    }


async def _take_source(batch: int) -> list[tuple[int, str, str]]:
    q = _sq()
    first = await q.get()
    items = [first]
    while len(items) < batch:
        try:
            items.append(q.get_nowait())
        except asyncio.QueueEmpty:
            break
    out: list[tuple[int, str, str]] = []
    for _prio, _seqno, source_id, infohash, title in items:
        _source_queued.discard((source_id, infohash))
        out.append((source_id, infohash, title))
    return out


def _current_source_titles(pairs: list[tuple[int, str, str]]) -> dict[tuple[int, str], dict[str, Any]]:
    out: dict[tuple[int, str], dict[str, Any]] = {}
    by_source: dict[int, list[str]] = {}
    for sid, infohash, _title in pairs:
        by_source.setdefault(int(sid), []).append(str(infohash))
    for sid, hashes in by_source.items():
        for infohash, row in repo.source_item_revisions(sid, hashes).items():
            out[(sid, infohash)] = row
    return out


async def _translate_source_pairs(pairs: list[tuple[int, str, str]]) -> None:
    """Translate one source's titles into its own map. Never crosses sources."""
    global RUNS, DONE, FAILED, SKIPPED, LAST_ERROR, PAUSED_UNTIL

    if not _service_configured():
        return
    current = _current_source_titles(pairs)
    fresh: list[tuple[int, str, str, str]] = []
    for sid, infohash, title in pairs:
        if not _source_eligible(sid):
            continue
        row = current.get((sid, infohash))
        if not row:
            continue
        cur_hash = str(row.get("src_hash") or "")
        if cur_hash != repo.title_hash(title):
            if row.get("title"):
                _push_source(sid, infohash, str(row["title"]), int(row.get("published_at") or 0))
            continue
        if not translator.worth_translating(title):
            if repo.set_source_translation(sid, infohash, None, status="not_needed",
                                            src_hash=cur_hash, expected_src_hash=cur_hash):
                SKIPPED += 1
            continue
        fresh.append((sid, infohash, title, cur_hash))
    if not fresh:
        return
    RUNS += 1
    titles = [t for _sid, _h, t, _hash in fresh]
    version_before = translator.state_version()
    try:
        results = await translator.translate_batch(titles)
    except translator.TranslateError as exc:
        record_failure(str(exc), status=exc.status)
        if exc.status == 429:
            # Rate limit is not the item's fault: no attempt consumed, retry after pause.
            for sid, infohash, title, sent_hash in fresh:
                repo.reschedule_source_translation(sid, infohash, src_hash=sent_hash,
                                                    delay_sec=max(60.0, PAUSED_UNTIL - time.time()))
            logger.warning("translate rate limited (%d items requeued): %s", len(fresh), exc)
            return
        current_after = _current_source_titles([(s, h, t) for s, h, t, _ in fresh])
        for sid, infohash, title, sent_hash in fresh:
            row = current_after.get((sid, infohash))
            if not row or str(row.get("src_hash") or "") != sent_hash:
                continue
            attempts = repo.mark_source_translation_failed(
                sid, infohash, status="failed", src_hash=sent_hash,
                expected_src_hash=sent_hash,
            )
            if attempts > 0:
                FAILED += 1
        return
    record_success(version_before)
    current_after = _current_source_titles([(s, h, t) for s, h, t, _ in fresh])
    for (sid, infohash, title, sent_hash), out in zip(fresh, results):
        if not _source_eligible(sid):
            continue
        row = current_after.get((sid, infohash))
        if not row or str(row.get("src_hash") or "") != sent_hash:
            if row and row.get("title"):
                _push_source(sid, infohash, str(row["title"]), int(row.get("published_at") or 0))
            continue
        out = (out or "").strip()
        if not out or translator.looks_untranslated(title, out):
            if repo.set_source_translation(sid, infohash, None, status="not_needed",
                                            src_hash=sent_hash, expected_src_hash=sent_hash):
                SKIPPED += 1
            continue
        if repo.set_source_translation(sid, infohash, out, status="ok",
                                       src_hash=sent_hash, expected_src_hash=sent_hash):
            DONE += 1


def _relation_rows(infohash: str, source_id: int | None) -> list[dict[str, Any]]:
    from . import db

    sql = """SELECT si.source_id, si.infohash, si.title, s.name, s.enabled, s.params
               FROM source_items si JOIN sources s ON s.id = si.source_id
              WHERE si.infohash = ? AND s.enabled = 1"""
    params: list[Any] = [infohash]
    if source_id is not None:
        sql += " AND si.source_id = ?"
        params.append(int(source_id))
    sql += " ORDER BY si.source_id"
    with db.session() as conn:
        return [dict(r) for r in conn.execute(sql, params).fetchall()]


async def translate_one(infohash: str, source_id: int | None = None) -> dict[str, Any]:
    """Per-torrent translate: explicit source, or every enabled relation.

    Never writes the global torrents.title_zh. Returns one result per relation.
    """
    global LAST_ERROR, PAUSED_UNTIL
    infohash = str(infohash or "").lower()
    rows = _relation_rows(infohash, source_id)
    if not rows:
        return {"ok": False, "error": "没有可翻译的来源记录", "items": []}
    if not _service_configured():
        return {"ok": False, "error": "翻译服务未配置或已关闭", "items": []}
    results: list[dict[str, Any]] = []
    any_ok = False
    provider_succeeded = False
    provider_failed = False
    version_before = translator.state_version()
    for rel in rows:
        sid = int(rel["source_id"])
        title = str(rel["title"] or "")
        src_hash = repo.title_hash(title)
        params = rel.get("params") if isinstance(rel.get("params"), dict) else {}
        item = {"source_id": sid, "source_name": rel.get("name"),
                "title_original": title, "status": "pending", "title_zh": None}
        if str(params.get("title_language") or "zh").lower() == "original":
            item["status"] = "original"
            item["error"] = "该来源已显式选择保留原文"
            results.append(item)
            continue
        if not title or not translator.worth_translating(title):
            repo.set_source_translation(sid, infohash, None, status="not_needed",
                                        src_hash=src_hash, expected_src_hash=src_hash)
            item["status"] = "not_needed"
            results.append(item)
            continue
        try:
            out = (await translator.translate_batch([title]))[0].strip()
            provider_succeeded = True
        except translator.TranslateError as exc:
            provider_failed = True
            record_failure(str(exc), status=exc.status)
            if exc.status == 429:
                repo.reschedule_source_translation(sid, infohash, src_hash=src_hash,
                                                    delay_sec=max(60.0, PAUSED_UNTIL - time.time()))
                item["status"] = "pending"
            else:
                repo.mark_source_translation_failed(sid, infohash, status="failed",
                                                    src_hash=src_hash, expected_src_hash=src_hash)
                item["status"] = "failed"
            item["error"] = str(exc)
            results.append(item)
            continue
        if not out or translator.looks_untranslated(title, out):
            repo.set_source_translation(sid, infohash, None, status="not_needed",
                                        src_hash=src_hash, expected_src_hash=src_hash)
            item["status"] = "not_needed"
            results.append(item)
            continue
        if repo.set_source_translation(sid, infohash, out, status="ok",
                                       src_hash=src_hash, expected_src_hash=src_hash):
            item["status"] = "ok"
            item["title_zh"] = out
            any_ok = True
        else:
            item["status"] = "stale"
            item["error"] = "标题已变化，译文未写入"
        results.append(item)
    # Only a real success with no failure in this call may clear both pause views,
    # and only if no concurrent failure advanced the state generation meanwhile.
    if provider_succeeded and not provider_failed:
        record_success(version_before)
    return {"ok": any_ok, "infohash": infohash, "items": results,
            "ok_count": sum(1 for r in results if r["status"] == "ok"),
            "failed_count": sum(1 for r in results if r["status"] == "failed"),
            "not_needed_count": sum(1 for r in results if r["status"] == "not_needed"),
            "skipped_count": sum(1 for r in results if r["status"] in ("original", "stale"))}


async def _worker() -> None:
    global LAST_TICK
    while True:
        batch = translator.settings()["batch"]
        if time.time() < translator.PAUSED_UNTIL:
            LAST_TICK = time.time()
            await asyncio.sleep(min(60.0, max(1.0, translator.PAUSED_UNTIL - time.time())))
            continue
        try:
            source_pairs = await asyncio.wait_for(_take_source(batch), timeout=15.0)
        except asyncio.TimeoutError:
            LAST_TICK = time.time()
            continue
        LAST_TICK = time.time()
        try:
            await _translate_source_pairs(source_pairs)
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001
            LAST_ERROR = str(exc)[:200]
            logger.exception("translate worker error: %s", exc)
        delay = translator.settings()["delay"]
        if delay > 0:
            await asyncio.sleep(delay)


async def _rescan() -> None:
    while True:
        await asyncio.sleep(60.0)
        try:
            if _service_configured():
                added = enqueue_sources(200)
                if added:
                    logger.info("translate rescan: +%d item(s)", added)
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001
            logger.warning("translate rescan failed: %s", exc)


async def worker_loop() -> None:
    global LAST_TICK
    LAST_TICK = time.time()
    await asyncio.gather(_worker(), _rescan())
