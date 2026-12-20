"""标题翻译队列。

和封面 worker 同一套思路：优先翻最新条目（用户先看到的先有中文），
每 60 秒回扫一次数据库，避免「入队发生在别的进程里」导致条目永远 pending
（封面那边就踩过这个坑：docker exec 里入队，主进程队列里没有）。
"""

from __future__ import annotations

import asyncio
import logging
import time
from typing import Any

from . import repo, translator

logger = logging.getLogger(__name__)

_queue: asyncio.PriorityQueue[tuple[int, int, str, str]] | None = None
_queued: set[str] = set()
_seq = 0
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


def _q() -> asyncio.PriorityQueue[tuple[int, int, str, str]]:
    global _queue
    if _queue is None:
        _queue = asyncio.PriorityQueue()
    return _queue


def _push(infohash: str, title: str, published_at: int) -> None:
    global _seq
    if not infohash or infohash in _queued:
        return
    _seq += 1
    _queued.add(infohash)
    _q().put_nowait((-int(published_at or 0), _seq, infohash, title))


def enqueue_many(hashes: list[str] | set[str] | tuple[str, ...]) -> int:
    rows = repo.translation_targets(list(hashes))
    for row in rows:
        _push(row["infohash"], row["title"], row.get("published_at") or 0)
    return len(rows)


def enqueue_all(limit: int = 20000) -> int:
    rows = repo.rows_missing_translation(limit)
    for row in rows:
        _push(row["infohash"], row["title"], row.get("published_at") or 0)
    return len(rows)



def _sq() -> asyncio.PriorityQueue[tuple[int, int, int, str, str]]:
    global _source_queue
    if _source_queue is None:
        _source_queue = asyncio.PriorityQueue()
    return _source_queue


def _service_configured() -> bool:
    cfg = translator.settings()
    return bool(cfg.get("enabled")) and cfg.get("provider") != "off"


def _source_eligible(source_id: int) -> bool:
    """Enabled AND opted into 中文优先 at this exact moment."""
    from . import sources

    src = sources.get_source(int(source_id))
    if not src or not src.get("enabled"):
        return False
    params = src.get("params") if isinstance(src.get("params"), dict) else {}
    return str(params.get("title_language") or "original").lower() == "zh"


def _push_source(source_id: int, infohash: str, title: str, published_at: int) -> None:
    global _source_seq
    key = (int(source_id), str(infohash))
    if not infohash or key in _source_queued or not _source_eligible(source_id):
        return
    _source_seq += 1
    _source_queued.add(key)
    _sq().put_nowait((-int(published_at or 0), _source_seq, int(source_id), str(infohash), title))


def enqueue_source_hashes(source_id: int | None, hashes: list[str] | set[str] | tuple[str, ...]) -> int:
    """Queue source-scoped translations only for sources opted into 中文优先."""
    if not source_id or not _service_configured():
        return 0
    rows = repo.source_translation_targets(int(source_id), list(hashes))
    for row in rows:
        _push_source(int(source_id), row["infohash"], row["title"], row.get("published_at") or 0)
    return len(rows)


def enqueue_sources(limit: int = 200) -> int:
    """Bounded rescan over zh-enabled sources; never a whole-library backfill."""
    if not _service_configured():
        return 0
    from . import sources

    added = 0
    for src in sources.list_sources():
        if added >= limit:
            break
        params = src.get("params") if isinstance(src.get("params"), dict) else {}
        if str(params.get("title_language") or "original").lower() != "zh":
            continue
        rows = repo.rows_missing_source_translation(int(src["id"]), limit - added)
        for row in rows:
            _push_source(int(src["id"]), row["infohash"], row["title"], row.get("published_at") or 0)
        added += len(rows)
    return added


def source_queue_size() -> int:
    return _sq().qsize()


def queue_size() -> int:
    return _q().qsize() + _sq().qsize()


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
    }


async def _take(batch: int) -> list[tuple[str, str]]:
    q = _q()
    first = await q.get()
    items = [first]
    while len(items) < batch:
        try:
            items.append(q.get_nowait())
        except asyncio.QueueEmpty:
            break
    out: list[tuple[str, str]] = []
    for _prio, _seqno, infohash, title in items:
        _queued.discard(infohash)
        out.append((infohash, title))
    return out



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
    """Translate one source's titles into its own map. Never crosses sources.

    Every batch is re-gated before the provider call and re-checked on return:
    the source must still be enabled with 中文优先, and the source item's own
    title revision must still equal the revision that was sent. A late answer
    for an older title is dropped instead of overwriting the current row.
    """
    global RUNS, DONE, FAILED, SKIPPED, LAST_ERROR, PAUSED_UNTIL

    if not _service_configured():
        return
    pairs = [(sid, h, t) for sid, h, t in pairs
             if _source_eligible(sid) and translator.worth_translating(t)]
    if not pairs:
        return
    current = _current_source_titles(pairs)
    fresh: list[tuple[int, str, str, str]] = []
    for sid, infohash, title in pairs:
        row = current.get((sid, infohash))
        if not row:
            continue
        cur_hash = str(row.get("src_hash") or "")
        if cur_hash != repo.title_hash(title):
            # The queue entry is stale; enqueue the current title instead.
            if row.get("title") and translator.worth_translating(str(row["title"])):
                _push_source(sid, infohash, str(row["title"]), int(row.get("published_at") or 0))
            continue
        fresh.append((sid, infohash, title, cur_hash))
    if not fresh:
        return
    RUNS += 1
    titles = [t for _sid, _h, t, _hash in fresh]
    try:
        results = await translator.translate_batch(titles)
    except translator.TranslateError as exc:
        LAST_ERROR = str(exc)
        translator.note_failure(str(exc), status=exc.status)
        PAUSED_UNTIL = translator.PAUSED_UNTIL
        current_after = _current_source_titles([(s, h, t) for s, h, t, _ in fresh])
        if exc.status == 429:
            for sid, infohash, title, sent_hash in fresh:
                if not _source_eligible(sid):
                    continue
                row = current_after.get((sid, infohash))
                if not row:
                    continue
                cur_hash = str(row.get("src_hash") or "")
                if cur_hash == sent_hash:
                    _push_source(sid, infohash, title, 0)
                elif row.get("title"):
                    _push_source(sid, infohash, str(row["title"]), int(row.get("published_at") or 0))
            return
        for sid, infohash, title, sent_hash in fresh:
            row = current_after.get((sid, infohash))
            if not row or str(row.get("src_hash") or "") != sent_hash:
                continue
            attempts = repo.mark_source_translation_failed(
                sid, infohash, status="failed", src_hash=sent_hash,
                expected_src_hash=sent_hash,
            )
            if attempts <= 0:
                continue
            if attempts >= 5:
                repo.set_source_translation(sid, infohash, None, status="giveup",
                                            src_hash=sent_hash, expected_src_hash=sent_hash)
            FAILED += 1
        return
    translator.note_success()
    PAUSED_UNTIL = 0.0
    current_after = _current_source_titles([(s, h, t) for s, h, t, _ in fresh])
    for (sid, infohash, title, sent_hash), out in zip(fresh, results):
        if not _source_eligible(sid):
            continue
        row = current_after.get((sid, infohash))
        if not row or str(row.get("src_hash") or "") != sent_hash:
            # Stale late response for an older revision: reject it.
            if row and row.get("title") and translator.worth_translating(str(row["title"])):
                _push_source(sid, infohash, str(row["title"]), int(row.get("published_at") or 0))
            continue
        out = (out or "").strip()
        if not out or translator.looks_untranslated(title, out):
            if repo.set_source_translation(sid, infohash, None, status="skip",
                                            src_hash=sent_hash, expected_src_hash=sent_hash):
                SKIPPED += 1
            continue
        if repo.set_source_translation(sid, infohash, out, status="ok",
                                       src_hash=sent_hash, expected_src_hash=sent_hash):
            DONE += 1

async def _translate_pairs(pairs: list[tuple[str, str]]) -> None:
    """翻一批：成功写 ok，上游原样返回的标 skip，失败记 attempts。"""
    global RUNS, DONE, FAILED, SKIPPED, LAST_ERROR, PAUSED_UNTIL

    pairs = [(h, t) for h, t in pairs if translator.worth_translating(t)]
    if not pairs:
        return

    # 同一份文件、标题字面完全相同的兄弟行：译文可以照抄，不用再问上游。
    # （标题不同的不能抄——那不是同一条描述，抄过去安错了。）
    left: list[tuple[str, str]] = []
    for infohash, title in pairs:
        src_hash = repo.title_hash(title)
        mate = repo.payload_sibling_translation(repo.payload_key_of(infohash), infohash, src_hash)
        if mate:
            repo.set_translation(infohash, mate, status="ok", src_hash=src_hash)
            SKIPPED += 1
        else:
            left.append((infohash, title))
    pairs = left
    if not pairs:
        return
    RUNS += 1
    titles = [t for _h, t in pairs]
    try:
        results = await translator.translate_batch(titles)
    except translator.TranslateError as exc:
        LAST_ERROR = str(exc)
        translator.note_failure(str(exc), status=exc.status)
        PAUSED_UNTIL = translator.PAUSED_UNTIL
        if exc.status == 429:
            # 限流不是这些条目的错：原样放回队列，等暂停结束后再翻，不消耗重试次数
            for infohash, title in pairs:
                _push(infohash, title, 0)
            logger.warning("translate rate limited (%d items requeued): %s", len(pairs), exc)
            return
        for infohash, title in pairs:
            attempts = repo.mark_translation_failed(infohash, status="failed")
            if attempts >= 5:
                repo.set_translation(infohash, None, status="giveup", src_hash=repo.title_hash(title))
            FAILED += 1
        logger.warning("translate batch failed (%d items): %s", len(pairs), exc)
        return

    translator.note_success()
    PAUSED_UNTIL = 0.0
    for (infohash, title), out in zip(pairs, results):
        out = (out or "").strip()
        if not out or translator.looks_untranslated(title, out):
            repo.set_translation(infohash, None, status="skip", src_hash=repo.title_hash(title))
            SKIPPED += 1
            continue
        repo.set_translation(infohash, out, status="ok", src_hash=repo.title_hash(title))
        DONE += 1


async def translate_one(infohash: str) -> dict[str, Any]:
    """详情页「立即翻译」用：不排队，直接翻这一条。"""
    row = repo.get(infohash)
    if not row:
        return {"ok": False, "error": "没有这个种子"}
    title = str(row.get("title") or "")
    if not translator.worth_translating(title):
        repo.set_translation(infohash, None, status="skip", src_hash=repo.title_hash(title))
        return {"ok": False, "error": "标题里没有可翻译的文字"}
    try:
        out = (await translator.translate_batch([title]))[0].strip()
    except translator.TranslateError as exc:
        if exc.status != 429:
            repo.mark_translation_failed(infohash)
        translator.note_failure(str(exc), status=exc.status)
        return {"ok": False, "error": str(exc)}
    if not out or translator.looks_untranslated(title, out):
        repo.set_translation(infohash, None, status="skip", src_hash=repo.title_hash(title))
        return {"ok": False, "error": "上游认为这条不需要翻译"}
    translator.note_success()
    repo.set_translation(infohash, out, status="ok", src_hash=repo.title_hash(title))
    return {"ok": True, "title": title, "title_zh": out}


async def _worker() -> None:
    global LAST_TICK
    while True:
        batch = translator.settings()["batch"]
        if time.time() < translator.PAUSED_UNTIL:
            LAST_TICK = time.time()
            await asyncio.sleep(min(60.0, max(1.0, translator.PAUSED_UNTIL - time.time())))
            continue
        is_source = _sq().qsize() > 0
        try:
            if is_source:
                source_pairs = await asyncio.wait_for(_take_source(batch), timeout=15.0)
            else:
                # 队列空的时候也要保持心跳，否则 status() 会误报 worker 死了
                pairs = await asyncio.wait_for(_take(batch), timeout=15.0)
        except asyncio.TimeoutError:
            LAST_TICK = time.time()
            continue
        LAST_TICK = time.time()
        try:
            if is_source:
                await _translate_source_pairs(source_pairs)
            else:
                await _translate_pairs(pairs)
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001
            global LAST_ERROR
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
