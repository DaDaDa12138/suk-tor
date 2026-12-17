from __future__ import annotations

import asyncio
import hashlib
import json
import re
import time
from typing import Any

from fastapi import APIRouter, HTTPException, Request, Response
from fastapi.responses import JSONResponse
from pydantic import BaseModel

from .. import deferred, feed, notify, qbit, redact, repo, selector, settings_store, videofilter

router = APIRouter()

_shared: qbit.QbitClient | None = None
_shared_key: tuple[str, str, str] | None = None
# hashes added recently: qBittorrent may not list them yet
_recent: dict[str, float] = {}
# qBittorrent 是远端服务，一次列表要 1 秒左右；前端每 3 秒轮一次。
# 这里做 5 秒的短缓存 + ETag：轮询时多数请求直接命中缓存，内容没变就是 304。
_CACHE_TTL = 5.0
# 缓存的是「qBittorrent 的原始任务列表」这一份远端快照，
# 不是最终响应：本地 download_log 会随轮询被清理（mark_removed），
# 若把 local 集合算进 key，第二秒的请求就会因为 key 变了而白跑一趟。
_cache: dict[str, Any] = {"key": None, "at": 0.0, "rows": None}


def invalidate_cache() -> None:
    _cache["at"] = 0.0
    _cache["rows"] = None


def shared_client() -> qbit.QbitClient:
    global _shared, _shared_key
    key = settings_store.qbit_credentials()
    if _shared is None or _shared_key != key:
        if _shared is not None:
            asyncio.create_task(_shared.close())
        _shared = qbit.QbitClient(*key)
        _shared_key = key
    return _shared


def reset_shared() -> None:
    global _shared, _shared_key
    if _shared is not None:
        asyncio.create_task(_shared.close())
    _shared = None
    _shared_key = None


class DownloadRequest(BaseModel):
    infohash: str
    savepath: str | None = None
    category: str | None = None
    tags: str | None = None
    start_paused: bool | None = None
    only_video: bool | None = None


class BulkRequest(BaseModel):
    action: str
    hashes: list[str] = []


class RetryRequest(BaseModel):
    action: str = "retry"


_HASH_RE = re.compile(r"^[0-9a-f]{40}$")


def _safe_detail(value: Any) -> str:
    return redact.sanitize_error(value, limit=240)


async def _find_duplicate(
    client: qbit.QbitClient, row: dict[str, Any]
) -> tuple[str, dict[str, Any] | None] | None:
    """这个种子（或同一份文件的兄弟行）是不是已经在 qBittorrent 里了。

    qBittorrent 连不上时返回 None（照常添加）——排查连接问题不该顺带堵住下载。
    """
    try:
        rows = await client.info()
    except Exception:  # noqa: BLE001 - 与原先 QbitError 一样，交给后面的添加路径报错
        return None
    existing = {(item.get("hash") or "").lower() for item in rows}
    me = (row.get("infohash") or "").lower()
    if me in existing:
        return ("已在 qBittorrent 任务列表里", None)
    for mate in repo.payload_siblings(row.get("payload_key"), me):
        if (mate.get("infohash") or "").lower() in existing:
            label = mate.get("code") or (mate.get("title") or "")[:40]
            return (f"同一份文件已在下载列表（{label}，体积几乎一样）", mate)
    return None


@router.post("/api/downloads")
async def add_download(body: DownloadRequest) -> dict[str, Any]:
    row = repo.get(body.infohash.lower())
    if not row:
        raise HTTPException(status_code=404, detail="torrent not found")

    settings = settings_store.get_all()
    savepath = body.savepath if body.savepath is not None else str(settings.get("qbit.savepath") or "")
    category = body.category if body.category is not None else str(settings.get("qbit.category") or "")
    tags = body.tags if body.tags is not None else str(settings.get("qbit.tags") or "")
    start_paused = (
        body.start_paused
        if body.start_paused is not None
        else bool(settings.get("qbit.start_paused"))
    )

    only_video = (
        body.only_video
        if body.only_video is not None
        else bool(settings.get("qbit.only_video"))
    )

    magnet = row.get("magnet") or ""
    javdb = row.get("source_kind") == "javdb"
    if javdb:
        # 20 GiB 以上不发送；JavDB 的裸磁力补公共 tracker，否则 qB 只能靠 DHT。
        if int(row.get("size_bytes") or 0) > selector.HARD_MAX_BYTES:
            raise HTTPException(status_code=400, detail="该种子超过 20 GiB，已拒绝发送")
        if not magnet or "tr=" not in magnet:
            magnet = feed.build_magnet(row["infohash"], row["title"])
    if not magnet:
        magnet = feed.build_magnet(row["infohash"], row["title"])
    client = shared_client()

    # 手动发送与后台复检/取消/重新登记共用一把锁：发送前重新去重，发送后按真实
    # 结果落账，避免「快照还没更新时取消/补发同时发生」互相覆盖。
    async with deferred.mutation_lock():
        # 发送前先去重：qBittorrent 收下重复的种子不会报错，但会把同一份数据再下一遍。
        # 两种情况都算重复——① 这个 hash 已经在任务列表里；② 番号相同、体积几乎相同
        # （同一个文件被两个站各发一遍，payload_key 相同）的兄弟行已经在列表里。
        duplicate = await _find_duplicate(client, row)
        if duplicate is not None:
            reason, mate = duplicate
            repo.log_download(
                row["infohash"], qbit_hash=row["infohash"], savepath=savepath,
                category=category, status="exists", error=reason[:300],
            )
            # 台账照样记一笔：用户确实要过这个番号，只是这份文件已经有了
            repo.record_code_for(row["infohash"], status="exists")
            deferred.mark(row["infohash"], "sent", error=reason)
            return {
                "ok": True,
                "infohash": row["infohash"],
                "name": row["title"],
                "already": True,
                "reason": reason,
                "duplicate_of": (mate or {}).get("infohash"),
            }

        if javdb:
            # 发送前确认一次：没有做种的裸磁力不再交给 qB，避免任务列表里堆死种。
            stats = await selector.live_stats([row])
            stat = stats.get(row["infohash"])
            if not stat or int(stat.get("seeders") or 0) < selector.MIN_LIVE_SEEDERS:
                queued = dict(row)
                queued.update(
                    seeders=int((stat or {}).get("seeders") or 0),
                    leechers=int((stat or {}).get("leechers") or 0),
                    completed=int((stat or {}).get("completed") or 0),
                )
                deferred.enqueue(
                    queued, error="手动发送时 tracker 无做种", checked=True,
                    seeders_known=stat is not None,
                )
                raise HTTPException(
                    status_code=409,
                    detail="当前 tracker 未发现可用做种，已登记候补；后台会定期复检，活跃后自动发送",
                )

        try:
            await client.ensure_category(category, savepath)
            added = await client.add(
                magnet, savepath=savepath, category=category, tags=tags,
                start_paused=start_paused,
            )
        except Exception as exc:  # noqa: BLE001 - 超时/断线可能已经送达，先核对再报错
            safe = _safe_detail(str(exc))
            exists = False
            try:
                current = await client.info()
                present = {str(item.get("hash") or "").lower() for item in current}
                mates = (
                    repo.payload_siblings(row.get("payload_key"), row["infohash"].lower())
                    if row.get("payload_key") else []
                )
                exists = row["infohash"].lower() in present or any(
                    str(m.get("infohash") or "").lower() in present for m in mates
                )
            except Exception:  # noqa: BLE001 - 查不到就按失败记录，交给用户重试
                exists = False
            if exists:
                reason = "发送异常后确认 qB 中已存在"
                repo.log_download(
                    row["infohash"], qbit_hash=row["infohash"], savepath=savepath,
                    category=category, status="exists", error=reason,
                )
                repo.record_code_for(row["infohash"], status="exists")
                deferred.mark(row["infohash"], "sent", error=reason)
                _recent[row["infohash"]] = time.time()
                invalidate_cache()
                return {
                    "ok": True,
                    "infohash": row["infohash"],
                    "name": row["title"],
                    "already": True,
                    "reason": reason,
                }
            repo.log_download(
                row["infohash"], qbit_hash=None, savepath=savepath, category=category,
                status="failed", error=safe,
            )
            raise HTTPException(status_code=502, detail=safe) from exc

        repo.log_download(
            row["infohash"], qbit_hash=row["infohash"], savepath=savepath,
            category=category, status="added", only_video=only_video,
        )
        # 台账：按番号记一笔（只记番号，重复发送只累加次数）
        repo.record_code_for(row["infohash"], status="added")
        deferred.mark(row["infohash"], "sent", error="手动发送成功")
        _recent[row["infohash"]] = time.time()
        invalidate_cache()
        return {
            "ok": True,
            "infohash": row["infohash"],
            "name": row["title"],
            "already": not added,
        }


@router.post("/api/downloads/{infohash}/limit")
async def set_limit(infohash: str, body: dict[str, Any]) -> dict[str, Any]:
    """单任务限速；bps <= 0 表示跟随全局。"""
    try:
        bps = int(body.get("bps") or 0)
    except (TypeError, ValueError):
        raise HTTPException(status_code=400, detail="bps 必须是整数") from None
    client = shared_client()
    try:
        await client.set_download_limit([infohash.lower()], bps)
    except qbit.QbitError as exc:
        raise HTTPException(status_code=502, detail=_safe_detail(str(exc))) from exc
    return {"ok": True, "infohash": infohash.lower(), "bps": max(0, bps)}


@router.post("/api/downloads/bulk")
async def bulk_action(body: BulkRequest) -> dict[str, Any]:
    """批量暂停/继续：范围由调用方明确给出，逐项汇报部分失败。"""
    action = str(body.action or "").strip().lower()
    if action not in ("stop", "start"):
        raise HTTPException(status_code=400, detail="action 只能是 stop 或 start")
    seen: set[str] = set()
    hashes: list[str] = []
    for raw in body.hashes:
        h = str(raw or "").strip().lower()
        if not _HASH_RE.fullmatch(h):
            raise HTTPException(status_code=400, detail="hashes 中包含无效的 infohash")
        if h not in seen:
            seen.add(h)
            hashes.append(h)
    if not hashes:
        raise HTTPException(status_code=400, detail="没有要操作的任务")
    if len(hashes) > 500:
        raise HTTPException(status_code=400, detail="一次最多操作 500 个任务")

    client = shared_client()
    sem = asyncio.Semaphore(4)

    async def one(h: str) -> tuple[str, str | None]:
        async with sem:
            try:
                if action == "stop":
                    await client.stop([h])
                else:
                    await client.start([h])
                return h, None
            except Exception as exc:  # noqa: BLE001 - 单个失败不影响其余任务
                return h, _safe_detail(str(exc)) or "操作失败"

    results = await asyncio.gather(*(one(h) for h in hashes))
    succeeded = [h for h, err in results if err is None]
    failed = [{"infohash": h, "error": err} for h, err in results if err is not None]
    if succeeded:
        invalidate_cache()
    return {
        "ok": True,
        "action": action,
        "total": len(hashes),
        "succeeded": succeeded,
        "failed": failed,
    }


@router.post("/api/downloads/filter-all")
async def filter_all() -> dict[str, Any]:
    """改了阈值/开关之后，把现有任务全部重新过滤一遍（30 秒内由后台 worker 执行）。"""
    return {"ok": True, "requeued": videofilter.requeue()}


@router.post("/api/downloads/{infohash}/filter")
async def apply_filter(infohash: str) -> dict[str, Any]:
    """手动对某个任务套用「只下视频」（元数据未到时返回 no-metadata）。"""
    client = shared_client()
    try:
        result = await videofilter.apply_video_filter(
            client, infohash.lower(), ad_max_bytes=videofilter.ad_bytes()
        )
    except qbit.QbitError as exc:
        raise HTTPException(status_code=502, detail=_safe_detail(str(exc))) from exc
    if result not in ("no-metadata",):
        videofilter.mark_filtered(infohash.lower(), result)
    invalidate_cache()
    return {"ok": True, "result": result}


@router.get("/api/deferred")
async def list_deferred(status: str = "waiting", limit: int = 100, offset: int = 0,
                        q: str = "", sort: str = "next_at") -> dict[str, Any]:
    """死种候补列表：默认只看等待复检的，status 传空串看全部。

    分页 + 搜索 + 白名单排序；stats 始终是全局计数，total 是当前筛选的匹配数。
    """
    try:
        page = deferred.list_page(status=status, limit=limit, offset=offset, q=q, sort=sort)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=_safe_detail(str(exc))) from exc
    return {
        "ok": True,
        "stats": deferred.stats(),
        "items": deferred.public_items(page["items"]),
        "total": page["total"],
        "limit": page["limit"],
        "offset": page["offset"],
        "status": page["status"],
        "q": page["q"],
        "sort": page["sort"],
        "has_more": page["has_more"],
    }


@router.delete("/api/deferred/{infohash}")
async def cancel_deferred(infohash: str) -> dict[str, Any]:
    result = await deferred.cancel(infohash.lower())
    if not result.get("ok"):
        raise HTTPException(status_code=int(result.get("http") or 400),
                            detail=result.get("error") or "取消失败")
    return {
        "ok": True,
        "infohash": infohash.lower(),
        "item": result.get("item"),
        "already": bool(result.get("already")),
    }


@router.post("/api/deferred/{infohash}/retry")
async def retry_deferred(infohash: str,
                         body: RetryRequest | None = None) -> JSONResponse:
    action = (body.action if body is not None else "retry") or "retry"
    result = await deferred.retry(infohash.lower(), action=action)
    if not result.get("ok"):
        raise HTTPException(status_code=int(result.get("http") or 400),
                            detail=result.get("error") or "重试失败")
    return JSONResponse(status_code=202, content={
        "ok": True,
        "infohash": infohash.lower(),
        "started": bool(result.get("started")),
        "action": result.get("action"),
        "item": result.get("item"),
    })


def _sync_ledger(rows: list[dict[str, Any]], local: list[str], found: set[str]) -> set[str]:
    """把 qBittorrent 快照对到本地台账；返回最新的「本地已下过」集合。

    在 ``asyncio.to_thread`` 里跑，内部全是同步 SQLite 调用。

    关键点：qBittorrent 可能在完成瞬间就把任务删掉（种子自动清理），
    所以进度必须每一轮都落库；任务消失时用最后一次进度判断是
    「下完了」还是「刚添加就被删」。
    """
    local_set = set(local)
    completed: list[str] = []
    known = repo.known_hashes(h for h in found if h not in local_set)
    progress: list[tuple[str, float]] = []
    last_progress: dict[str, float] = {}
    for row in rows:
        h = (row.get("hash") or "").lower()
        if not h:
            continue
        value = float(row.get("progress") or 0)
        last_progress[h] = value
        if h in local_set:
            progress.append((h, value))
            if value >= 0.999:
                completed.append(h)
        elif h in known:
            # 用户在 qBittorrent 里手动加过、但本站没记过：补一条，首页才能标「已添加」
            done = value >= 0.999
            if repo.adopt_download(
                h,
                savepath=str(row.get("save_path") or ""),
                category=str(row.get("category") or ""),
                status="completed" if done else "added",
            ):
                local_set.add(h)
                progress.append((h, value))
        elif value >= 0.999:
            # 不是本站发起的任务也要记进度：用户在 qB 里放进来、完成后再删，
            # 至少能补一条「已下载」而不是完全看不见。
            progress.append((h, value))
    if progress:
        repo.set_download_progress(progress)
    if completed:
        notify.mark_completed_many(completed)
    now = time.time()
    stale = [h for h in local if h not in found and now - _recent.get(h, 0) > 120]
    if stale:
        # 本轮的快照里已经没有这些任务了：进度只能查上一轮落库的值
        saved = repo.download_progress(stale)
        done = [h for h in stale if max(last_progress.get(h, 0), saved.get(h, 0)) >= 0.999]
        gone = [h for h in stale if h not in done]
        if done:
            notify.mark_completed_many(done)
        if gone:
            repo.mark_removed_many(gone)
    return local_set


@router.get("/api/downloads")
async def list_downloads(request: Request) -> Response:
    local = repo.downloaded_hashes()
    category = str(settings_store.get("qbit.category") or "")
    key = settings_store.qbit_credentials()
    now = time.time()
    if _cache["rows"] is not None and _cache["key"] == key and now - _cache["at"] < _CACHE_TTL:
        rows = _cache["rows"]
    else:
        client = shared_client()
        try:
            # 一次请求拿全部：原来 local + category 要打两次 qBittorrent（远端单程 ~0.5s）
            rows = await client.info()
        except qbit.QbitError as exc:
            return _respond(request, {"ok": False, "error": _safe_detail(str(exc)), "items": []})
        _cache.update({"key": key, "at": now, "rows": rows})

    found = {(row.get("hash") or "").lower() for row in rows}
    # 本地台账对账涉及多次 SQLite 读写，放到线程池，别卡事件循环
    local_set = await asyncio.to_thread(_sync_ledger, rows, local, found)

    # 只要「本项目下过的」或「设置里那个分类」的任务；qBittorrent 里别人的任务不显示
    rows = [
        row
        for row in rows
        if (row.get("hash") or "").lower() in local_set
        or (category and row.get("category") == category)
    ]
    rows.sort(key=lambda row: row.get("added_on") or 0, reverse=True)
    codes = await asyncio.to_thread(
        repo.codes_for_hashes, [(info.get("hash") or "").lower() for info in rows]
    )
    items = []
    for info in rows:
        h = (info.get("hash") or "").lower()
        code_info = codes.get(h) or {}
        items.append(
            {
                "infohash": h,
                "name": info.get("name"),
                "state": info.get("state"),
                "progress": info.get("progress", 0),
                "size": info.get("size", 0),
                "downloaded": info.get("downloaded", 0),
                "dlspeed": info.get("dlspeed", 0),
                "upspeed": info.get("upspeed", 0),
                "eta": info.get("eta", 0),
                "num_seeds": info.get("num_seeds", 0),
                "num_leechs": info.get("num_leechs", 0),
                "save_path": info.get("save_path"),
                "category": info.get("category"),
                "dl_limit": info.get("dl_limit", 0),
                "tracked": h in local_set,
                "code": code_info.get("code") or "",
                "code_key": code_info.get("code_key") or "",
                "added_on": info.get("added_on", 0),
            }
        )
    return _respond(request, {"ok": True, "items": items})


@router.post("/api/downloads/{infohash}/stop")
async def stop_download(infohash: str) -> dict[str, Any]:
    await _call(lambda c: c.stop([infohash.lower()]))
    return {"ok": True}


@router.post("/api/downloads/{infohash}/start")
async def start_download(infohash: str) -> dict[str, Any]:
    await _call(lambda c: c.start([infohash.lower()]))
    return {"ok": True}


@router.delete("/api/downloads/{infohash}")
async def delete_download(infohash: str, delete_files: bool = False) -> dict[str, Any]:
    await _call(lambda c: c.delete([infohash.lower()], delete_files=delete_files))
    repo.mark_removed(infohash.lower())
    return {"ok": True}


@router.post("/api/downloads/reconcile")
async def reconcile() -> dict[str, Any]:
    """拿 qBittorrent 现在真正在的任务，把本地下载日志的错账纠正过来。"""
    client = shared_client()
    try:
        rows = await client.info()
    except qbit.QbitError as exc:
        return {"ok": False, "error": _safe_detail(str(exc))}
    present = {(row.get("hash") or "").lower() for row in rows}
    stats = repo.reconcile_downloads(present)
    _cache.update({"rows": None, "key": None, "at": 0})
    return {"ok": True, "in_qbit": len(present), **stats}


def _respond(request: Request, payload: dict[str, Any]) -> Response:
    body = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    etag = 'W/"' + hashlib.md5(body).hexdigest()[:32] + '"'
    headers = {"ETag": etag, "Cache-Control": "no-cache"}
    inm = request.headers.get("if-none-match") or ""
    if inm and (inm.strip() == etag or etag in [part.strip() for part in inm.split(",")]):
        return Response(status_code=304, headers=headers)
    return Response(content=body, media_type="application/json", headers=headers)


async def _call(fn) -> None:
    client = shared_client()
    try:
        await fn(client)
    except qbit.QbitError as exc:
        raise HTTPException(status_code=502, detail=_safe_detail(str(exc))) from exc
    invalidate_cache()
