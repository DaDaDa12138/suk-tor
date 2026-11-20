"""站点分类与过滤选项。

分类 id 形如 `2_2`（父_子），`x_0` 表示整个父分类；过滤 `f` 是 0/1/2。
这张表是从站点首页的 `<select name="c">` / `<select name="f">` 里抄下来的
（2026-11 实测，RSS 对父分类同样有效：`c=2_0` 会同时返回 2_1 与 2_2 的条目，
每条的 `nyaa:categoryId` 仍然是真实叶子分类）。
"""

from __future__ import annotations

from typing import Any
from urllib.parse import parse_qs, urlencode, urlsplit, urlunsplit

BASE = "https://sukebei.nyaa.si/"

CATEGORIES: list[dict[str, Any]] = [
    {"id": "0_0", "name": "全部分类", "parent": None, "depth": 0},
    {"id": "1_0", "name": "Art", "parent": None, "depth": 0},
    {"id": "1_1", "name": "Anime", "parent": "1_0", "depth": 1},
    {"id": "1_2", "name": "Doujinshi", "parent": "1_0", "depth": 1},
    {"id": "1_3", "name": "Games", "parent": "1_0", "depth": 1},
    {"id": "1_4", "name": "Manga", "parent": "1_0", "depth": 1},
    {"id": "1_5", "name": "Pictures", "parent": "1_0", "depth": 1},
    {"id": "2_0", "name": "Real Life", "parent": None, "depth": 0},
    {"id": "2_1", "name": "Photobooks and Pictures", "parent": "2_0", "depth": 1},
    {"id": "2_2", "name": "Videos", "parent": "2_0", "depth": 1},
]

FILTERS: list[dict[str, str]] = [
    {"id": "0", "name": "No filter（含搬运/重制）"},
    {"id": "1", "name": "No remakes（排除重制）"},
    {"id": "2", "name": "Trusted only（只信得过的发布者）"},
]

_IDS = {c["id"] for c in CATEGORIES}
_FILTER_IDS = {f["id"] for f in FILTERS}


def label(category_id: str | None) -> str:
    """`2_2` → `Real Life · Videos`；未知 id 原样返回。"""
    if not category_id:
        return ""
    entry = next((c for c in CATEGORIES if c["id"] == category_id), None)
    if not entry:
        return category_id
    if entry["parent"]:
        parent = next((c for c in CATEGORIES if c["id"] == entry["parent"]), None)
        if parent and parent["id"] != "0_0":
            return f"{parent['name']} · {entry['name']}"
    return entry["name"]


def rss_url(category: str = "2_2", filter_id: str = "2", query: str = "") -> str:
    """拼 RSS 地址。父分类（`x_0`）也支持；`query` 会做 URL 编码。"""
    if category not in _IDS:
        raise ValueError(f"未知分类：{category}")
    if filter_id not in _FILTER_IDS:
        raise ValueError(f"未知过滤：{filter_id}")
    params: list[tuple[str, str]] = [("page", "rss"), ("c", category), ("f", filter_id)]
    if query.strip():
        params.append(("q", query.strip()))
    return BASE + "?" + urlencode(params)


def parse_rss_url(url: str) -> dict[str, str] | None:
    """把 RSS 地址反解成分类/过滤/关键词，供设置页回显。非 sukebei 地址返回 None。"""
    parts = urlsplit(url.strip())
    if "sukebei.nyaa.si" not in parts.netloc:
        return None
    qs = parse_qs(parts.query)
    category = (qs.get("c") or [""])[0]
    filter_id = (qs.get("f") or ["0"])[0]
    return {
        "category": category if category in _IDS else "",
        "filter": filter_id if filter_id in _FILTER_IDS else "0",
        "query": (qs.get("q") or [""])[0],
    }


def list_categories() -> list[dict[str, Any]]:
    return [dict(c) for c in CATEGORIES]


def list_filters() -> list[dict[str, str]]:
    return [dict(f) for f in FILTERS]


def rebuild(url: str, *, category: str | None = None, filter_id: str | None = None,
            query: str | None = None) -> str:
    """在已有 RSS 地址上改一个参数，其余保持不变（保持用户手改的其它参数）。"""
    parts = urlsplit(url.strip())
    qs = parse_qs(parts.query, keep_blank_values=True)
    if category is not None:
        qs["c"] = [category]
    if filter_id is not None:
        qs["f"] = [filter_id]
    if query is not None:
        if query.strip():
            qs["q"] = [query.strip()]
        else:
            qs.pop("q", None)
    qs.setdefault("page", ["rss"])
    flat: list[tuple[str, str]] = []
    for key, values in qs.items():
        for value in values:
            flat.append((key, value))
    return urlunsplit((parts.scheme or "https", parts.netloc, parts.path, urlencode(flat), ""))
