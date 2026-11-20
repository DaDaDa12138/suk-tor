"""分类与过滤选项。"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from .. import categories, feed, repo, sources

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


@router.get("/api/javdb/facets")
def javdb_facets(source_id: int = 0) -> dict[str, object]:
    """JavDB 条目的本地分面：有码/无码、标签（高清、字幕、巨乳…）、片商。"""
    return repo.facet_counts("javdb", source_id)
