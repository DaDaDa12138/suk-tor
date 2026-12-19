"""首屏一次拿全。

原来打开种子库要发 9 个请求：`/api/auth`、`/api/health`、`/api/settings`、
`/api/sources`、`/api/sources/presets`、`/api/categories`、`/api/feed`、
`/api/javdb/facets`，外加 `sort=added` 触发的第二次 `/api/feed`。

其中前 6 个跟「筛选条件」完全无关——换分类、换源、翻页都不会让它们变。这里把
它们收成两个：

- `GET /api/bootstrap`      → auth + health + settings（未登录时 settings 留空）
- `GET /api/bootstrap/meta` → sources + presets + categories + filters

`meta` 单独留一个是因为切 tab 回来、点「同步」之后只需要刷这一份，不必再算一遍
`health`（里面有 5 次全表 count）。
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Request

from .. import categories as categories_mod
from .. import health as health_mod
from .. import repo, settings_store, sites, sources
from .auth import _status

router = APIRouter()


def _categories_payload() -> dict[str, Any]:
    counts = repo.category_counts()
    items = []
    for entry in categories_mod.list_categories():
        row = dict(entry)
        row["label"] = categories_mod.label(entry["id"])
        if entry["id"].endswith("_0") and entry["id"] != "0_0":
            # 父分类的条数 = 所有子分类之和，点它也能一次看到整棵子树
            prefix = entry["id"].split("_")[0] + "_"
            row["count"] = sum(v for k, v in counts.items() if k.startswith(prefix))
        else:
            row["count"] = int(counts.get(entry["id"], 0))
        items.append(row)
    return {"categories": items, "filters": categories_mod.list_filters(), "counts": counts}


def _presets_payload() -> dict[str, Any]:
    return {
        "items": sites.PRESETS,
        "kinds": [{"key": k, "label": sites.KIND_LABEL[k]} for k in sites.KINDS],
    }


@router.get("/api/bootstrap")
async def bootstrap(request: Request) -> dict[str, Any]:
    state = _status(request)
    return {
        "auth": state,
        "health": await health_mod.snapshot(),
        # 没登录或还没完成首次安全设置时，别把设置发出去（含订阅链接、路径这些）
        "settings": settings_store.public_settings()
        if state["authenticated"] and not state["setup_required"]
        else {},
    }


@router.get("/api/bootstrap/meta")
async def meta() -> dict[str, Any]:
    rows = [sources.public_row(row) for row in sources.list_sources()]
    return {
        "sources": {"items": rows, "count": len(rows)},
        "presets": _presets_payload(),
        "categories": _categories_payload(),
    }
