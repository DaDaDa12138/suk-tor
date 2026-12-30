"""分类与过滤选项。"""

from __future__ import annotations

import threading
import time
from typing import Any

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from .. import categories, db, feed, repo, sources

router = APIRouter()


@router.get("/api/categories")
async def get_categories() -> dict[str, Any]:
    counts = repo.category_counts()
    items = []
    for entry in categories.list_categories():
        row = dict(entry)
        row["label"] = categories.label(entry["id"])
        if entry["id"].endswith("_0") and entry["id"] != "0_0":
            # 父分类的条数 = 所有子分类之和，点它也能一次看到整棵子树
            prefix = entry["id"].split("_")[0] + "_"
            row["count"] = sum(v for k, v in counts.items() if k.startswith(prefix))
        else:
            row["count"] = int(counts.get(entry["id"], 0))
        items.append(row)
    return {
        "categories": items,
        "filters": categories.list_filters(),
        "base": categories.BASE,
        "counts": counts,
    }


@router.get("/api/categories/rss")
async def build_rss(c: str = "2_2", f: str = "2", q: str = "") -> dict[str, str]:
    try:
        return {"url": categories.rss_url(c, f, q)}
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


class FetchRequest(BaseModel):
    category: str = "2_2"
    filter: str = "2"
    query: str = ""


@router.post("/api/categories/fetch")
async def fetch_category(payload: FetchRequest) -> dict[str, Any]:
    """首页点某个还没数据的分类时调用：没有对应订阅源就建一个，然后立刻抓一轮。"""
    try:
        url = categories.rss_url(payload.category, payload.filter, payload.query)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    rows = sources.list_sources()
    existing = next((row for row in rows if row["url"] == url), None)
    # 同一个分类换了过滤档：改这条源的地址，而不是再建一条（否则两档会互相顶掉、内容重复）
    same_cat = next((row for row in rows if row.get("category") == payload.category), None)
    created = False
    if existing is None and same_cat is not None and payload.query.strip() == "":
        sources.save_source(
            {"name": same_cat["name"], "url": url, "enabled": True,
             "default_category": same_cat.get("default_category")},
            same_cat["id"],
        )
        existing = sources.get_source(same_cat["id"]) or same_cat
    if existing is None:
        try:
            existing = sources.save_source(
                {"name": categories.label(payload.category), "url": url, "enabled": True}
            )
        except ValueError as exc:  # 并发点了两次，地址已被另一路加过
            existing = next((row for row in sources.list_sources() if row["url"] == url), None)
            if existing is None:
                raise HTTPException(status_code=400, detail=str(exc)) from exc
        created = True
    elif not existing["enabled"]:
        sources.save_source(
            {"name": existing["name"], "url": url, "enabled": True,
             "default_category": existing.get("default_category")},
            existing["id"],
        )
        existing = sources.get_source(existing["id"]) or existing

    try:
        result = await feed.refresh_source(existing)
    except Exception as exc:  # 网络/解析失败：源已留下，下次轮询会重试
        raise HTTPException(status_code=502, detail=f"抓取失败：{exc}") from exc
    return {"ok": True, "created": created, "source_id": existing["id"], **result}


# 分面要跑三组带子查询的 GROUP BY（实测 700ms），但它的输入只有两样：
# 「过滤条件」和「已下载台账」。首页每次刷新都会调它（切源、切分类都要重算），
# 所以按 (source_id, 台账版本) 缓存 30 秒，台账一动立刻失效。
_FACET_TTL = 30.0
_facet_cache: dict[tuple, tuple[float, dict[str, object]]] = {}
_facet_cache_lock = threading.Lock()
_facet_inflight: dict[tuple, "_FacetInflight"] = {}


class _FacetInflight:
    """One in-flight facet computation for a cache key (same-key single-flight)."""

    __slots__ = ("event", "data", "error")

    def __init__(self) -> None:
        self.event = threading.Event()
        self.data: dict[str, object] | None = None
        self.error: BaseException | None = None


def _codes_stamp() -> tuple[int, int, int]:
    """台账版本：条数 + 被挡条数 + 最后变动时间。写台账时这三样必然变一样。"""
    with db.session() as conn:
        row = conn.execute(
            "SELECT COUNT(*) AS n, COALESCE(SUM(blocked), 0) AS b,"
            " COALESCE(MAX(last_at), 0) AS t FROM downloaded_codes"
        ).fetchone()
    return int(row["n"]), int(row["b"]), int(row["t"])


@router.get("/api/javdb/facets")
def javdb_facets(source_id: int = 0) -> dict[str, object]:
    """JavDB 条目的本地分面：有码/无码、标签（高清、字幕、巨乳…）、片商。"""
    key = (source_id, _codes_stamp(), repo.metadata_generation())
    while True:
        started = time.monotonic()
        with _facet_cache_lock:
            hit = _facet_cache.get(key)
            if hit and started - hit[0] < _FACET_TTL:
                return hit[1]
            flight = _facet_inflight.get(key)
            if flight is None:
                flight = _FacetInflight()
                _facet_inflight[key] = flight
                owner = True
            else:
                owner = False
        if not owner:
            flight.event.wait()
            if flight.error is not None:
                # The owner failed: drop its result and let this request retry
                # (it may become the next owner), so failures are never cached.
                continue
            assert flight.data is not None
            return flight.data
        try:
            data = repo.facet_counts("javdb", source_id)
        except BaseException as exc:
            with _facet_cache_lock:
                if _facet_inflight.get(key) is flight:
                    _facet_inflight.pop(key, None)
                flight.error = exc
                flight.event.set()
            raise
        with _facet_cache_lock:
            _facet_cache.clear()  # 只留最新一份，别让旧 key 越攒越多
            _facet_cache[key] = (started, data)
            if _facet_inflight.get(key) is flight:
                _facet_inflight.pop(key, None)
            flight.data = data
            flight.event.set()
        return data
