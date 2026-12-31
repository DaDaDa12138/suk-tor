"""JavDB 番号站的抓取与解析。

从 sites.py 拆出来：整块 480 行（列表页 / 详情页 / 评分 / 预览图 / 分集 / 元数据
回填 / 代理选路），而它跟 nyaa、knaben、apibay、通用 RSS 没有任何共享状态，
只是共用 `fetch()` 的分发入口。

外部调用点（feed.py、covers.py、ratings.py、api/javdb.py、测试）仍然写
`sites.xxx` —— sites.py 把这几个名字再导出了一次。
"""
from __future__ import annotations

import asyncio
import hashlib
import html
import math
import json
import logging
import re
import time
import unicodedata
from dataclasses import dataclass
from typing import Any
from urllib.parse import quote, urlsplit

from selectolax.lexbor import LexborHTMLParser as HTMLParser

from . import collect_reasons as cr, config, db, evidence, net, repo
from .sites_util import hex_from_btih as _hex_from_btih, to_int as _int

logger = logging.getLogger(__name__)



_JD_BOX = "div.movie-list a.box"
_JD_LIST_EMPTY_MARKERS = frozenset({
    "暫無資料", "暫無數據", "暫無結果", "暫無內容",
    "暂无数据", "暂无结果", "暂无资料", "暂无内容",
    "沒有資料", "沒有結果", "没有数据", "没有结果",
    "NO RESULTS", "NOTHING FOUND", "NO DATA",
})


def _list_page_state(tree: Any) -> str:
    """Return items|empty|unknown for one JavDB list page."""
    if tree.css(_JD_BOX):
        return "items"
    container = tree.css_first("div.movie-list")
    if container is not None:
        text = container.text(strip=True)
        # selectolax's css("*") includes the container itself; iter() walks
        # descendants only, so a truly empty container has no child elements.
        has_children = any(
            not str(getattr(node, "tag", "") or "").startswith("-")
            for node in container.iter()
        )
        if not has_children and not text:
            # A truly empty list container is an explicit empty page.
            return "empty"
        if not text:
            # Textless child elements (skeleton/loading placeholders) are not an
            # explicit empty list; they are an unknown structure.
            return "unknown"
        if not container.css("a") and text.upper() in _JD_LIST_EMPTY_MARKERS:
            return "empty"
    else:
        body = tree.css_first("body") or tree.root
        text = str(body.text(strip=True) if body is not None else "").strip()
        if text and text.upper() in _JD_LIST_EMPTY_MARKERS:
            return "empty"
    return "unknown"
_JD_BASE = "https://javdb.com"
# 请求节奏：JavDB 对高频抓取有风控（账号被 ban 过一次）。这里把并发压到 1，
# 相邻请求间隔拉到 2 秒以上 —— 一个番号 3 次请求，一分钟最多 20 来个页面。
_JD_LIST_DELAY = 2.0
_JD_DETAIL_DELAY = 2.5
_JD_MAX_DETAILS = 60
_JD_MAX_ANCHORS = 200
_JD_MAX_SUBMIT = 40


def _submit_rank_key(it: dict[str, Any]) -> tuple[int, int]:
    """40 条提交上限的排序键：1–10 GiB 内体积大的优先，清晰度不参与。"""
    size = int(it.get("size_bytes") or 0)
    in_range = 1 if (1 * 1024**3 <= size < 10 * 1024**3) else 0
    return (in_range, size if in_range else -size)
# Cross-source parsed-detail cache for one collection cycle (bounded, short TTL).
# A detail page is shared; each source still commits its own relations/rank/time.
_DETAIL_CACHE: dict[str, tuple[float, list[dict[str, Any]], str, dict[str, Any]]] = {}
_DETAIL_CACHE_TTL = 600
_DETAIL_CACHE_MAX = 64
_DETAIL_LOCKS: dict[str, asyncio.Lock] = {}
#: JavDB 会按 UA 切中英文界面（中文的日期是 `2026-10-06`，英文是 `10/06/2026`，
#: 「含磁鏈」也会变成「DL」）。这里固定用浏览器 UA，拿中文界面省掉一堆格式分支。
_JD_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
    ),
    "Accept-Language": "zh-CN,zh;q=0.9,ja;q=0.8",
}


_DETAIL_ID_RE = re.compile(r"/v/([^/?#]+)")


def _detail_identity(view_url: str, code_key: str) -> str:
    """Stable per-source detail identity: the /v/<id> token, never just the work code."""
    m = _DETAIL_ID_RE.search(str(view_url or ""))
    if m:
        return m.group(1).strip()
    return f"code:{code_key}" if code_key else ""


def _parse_rating_info(detail: Any) -> dict[str, Any]:
    """Parse the rating line with explicit unknown/schema evidence.

    Returns {"score": float|None, "votes": int|None, "status": "ok"|"empty"|"schema_changed"}.
    Votes missing from a readable rating line stay None (never a fabricated 0).
    """
    node = detail.css_first("span.score-stars")
    if node is None or node.parent is None:
        # A rating panel without the expected score node means the page layout
        # changed; no rating panel at all is a legal absence.
        rating_panel = False
        try:
            for block in detail.css("div.panel-block"):
                label = block.css_first("strong")
                if label and ("評分" in label.text(strip=True) or "评分" in label.text(strip=True)
                              or "rating" in label.text(strip=True).lower()):
                    rating_panel = True
                    break
        except Exception:  # noqa: BLE001
            rating_panel = False
        return {"score": None, "votes": None,
                "status": "schema_changed" if rating_panel else "empty"}
    text = node.parent.text(strip=True)
    # 星星本身也带文字（「×4」），粘在分数前面会变成 44.53：按它的原文前缀切掉
    stars_text = node.text(strip=True) or ""
    if stars_text and text.startswith(stars_text):
        text = text[len(stars_text):].lstrip()
    elif stars_text:
        text = text.replace(stars_text, " ", 1)
    # Score must be the leading token of the rating line (after the star text):
    # an arbitrary number such as "12/34" or a vote count is not a score.
    match = re.match(
        r"\s*(\d+(?:\.\d+)?)(?:\s*/\s*5(?:\.0)?)?(?=\s|,|，|、|分|由|by|$)", text, re.I)
    if not match:
        return {"score": None, "votes": None, "status": "schema_changed"}
    try:
        score = float(match.group(1))
    except ValueError:
        return {"score": None, "votes": None, "status": "schema_changed"}
    votes_m = re.search(r"(?:由|by)\s*([0-9][0-9,\s]*?)\s*(?:人|users?)", text, re.I)
    count: int | None = None
    if votes_m:
        raw_votes = votes_m.group(1).strip()
        if re.fullmatch(r"\d+", raw_votes) or re.fullmatch(r"\d{1,3}(?:[, ]\d{3})+", raw_votes):
            count = int(re.sub(r"[, ]", "", raw_votes))
    if score <= 0 or score > 5.0 or not math.isfinite(score):
        return {"score": None, "votes": count, "status": "empty"}
    return {"score": round(score, 2), "votes": count, "status": "ok"}


def _parse_rating(detail: Any) -> tuple[float | None, int | None]:
    """Backward-compatible pair; unknown votes are None, never a fabricated 0."""
    info = _parse_rating_info(detail)
    return info["score"], info["votes"]


_IDENTITY_CODE_LABELS = {"番號", "番号"}


@dataclass(frozen=True)
class DetailIdentity:
    """Strict identity proof from the detail page, independent of the candidate."""
    status: str          # matched | mismatched | unreadable
    evidence: str        # panel_label | title_prefix | none
    claimed: str = ""    # internal only; never persisted or returned to clients


def _identity_label_text(text: str) -> str:
    return re.sub(r"[\s:：]+", "", unicodedata.normalize("NFKC", text or ""))


def _detail_claimed_code(detail: Any) -> str:
    """Code printed by the detail page itself (never the list candidate code)."""
    for block in detail.css("div.panel-block"):
        label = block.css_first("strong")
        if not label or _identity_label_text(label.text(strip=True)) not in _IDENTITY_CODE_LABELS:
            continue
        value = block.css_first("span.value")
        if value is not None:
            return value.text(strip=True) or ""
        text = block.text(strip=True).replace(label.text(strip=True), "", 1).strip()
        return text
    return ""


def _detail_identity_result(detail: Any, code_key: str) -> DetailIdentity:
    """Panel label first, then a strict title prefix. No fuzzy or substring proof."""
    from .numbering import normalize_detail_code, normalize_detail_title_prefix

    want = normalize_detail_code(code_key or "")
    claimed = _detail_claimed_code(detail)
    if claimed.strip():
        got = normalize_detail_code(claimed)
        if not got or not want:
            return DetailIdentity("unreadable", "none", claimed)
        return DetailIdentity("matched" if got == want else "mismatched", "panel_label", claimed)
    title_node = detail.css_first("h2.title")
    title = html.unescape(title_node.text(strip=False)) if title_node else ""
    got = normalize_detail_title_prefix(title)
    if got and want:
        return DetailIdentity("matched" if got == want else "mismatched", "title_prefix", "")
    return DetailIdentity("unreadable", "none", "")


def _detail_identity_ok(detail: Any, code_key: str) -> bool:
    """Backward-compatible boolean: only a strict match may proceed."""
    return _detail_identity_result(detail, code_key).status == "matched"


def _identity_counts(identity: DetailIdentity) -> dict[str, int]:
    counts = {
        f"identity_{identity.status}": 1,
        "identity_evidence_canonical": 0,
        "identity_evidence_structured_attribute": 0,
    }
    if identity.evidence != "none":
        counts[f"identity_evidence_{identity.evidence}"] = 1
    return counts


def _parse_samples(detail: Any, limit: int = 20) -> list[str]:
    """详情页顶部的「剧照」：`div.preview-images a.tile-item` 的 href 就是原图直链
    （`https://c0.jdbstatic.com/samples/xx/ID_l_0.jpg`），img 是同一张的 `_s_` 小图。
    这些是 jdbstatic CDN 的静态图，不需要两跳，直接下就行。"""
    out: list[str] = []
    for a in detail.css("div.preview-images a.tile-item"):
        href = (a.attributes.get("href") or "").strip()
        if not href.startswith("http"):
            continue
        if href not in out:
            out.append(href)
        if len(out) >= limit:
            break
    return out


def _parse_meta_fields(detail: Any) -> dict[str, Any]:
    """Parse page metadata while keeping field presence separate from emptiness.

    ``*_present`` means the page actually exposed that field's panel/anchor
    (even when it contains no values); absence means upstream did not expose
    the field at all and callers must preserve the source's previous value.
    """
    genres = [
        a.text(strip=True)
        for a in detail.css('a[href^="/tags?c"]')
        if a.text(strip=True) and a.attributes.get("href") != "/tags?c10=1"
    ]
    genres_panel = False
    maker_panel = False
    maker = ""
    for block in detail.css("div.panel-block"):
        label = block.css_first("strong")
        if not label:
            continue
        label_text = label.text(strip=True)
        if label_text.startswith(("類別", "类别")):
            genres_panel = True
        if label_text.startswith("片商") and not maker_panel:
            maker_panel = True
            link = block.css_first('a[href^="/makers/"]')
            if link:
                maker = link.text(strip=True)
    return {
        "genres": genres,
        "genres_present": bool(genres_panel or genres),
        "maker": maker,
        "maker_present": maker_panel,
    }


def _parse_meta(detail: Any, *, scope: str = "") -> dict[str, Any]:
    """从详情页抠出「類別」标签、片商、磁力块标签。

    Missing upstream fields return ``None`` (unobserved / preserve old source
    value); explicitly present-but-empty fields return ``[]`` / ``""`` (clear).
    """
    fields = _parse_meta_fields(detail)
    magnet_tags = [t.text(strip=True) for t in detail.css("div.magnet-name span.tag") if t.text(strip=True)]
    tags = list(dict.fromkeys(magnet_tags + fields["genres"]))
    tags_present = bool(fields["genres_present"] or magnet_tags)
    maker_present = bool(fields["maker_present"])
    rating, rating_votes = _parse_rating(detail)
    return {
        "tags": tags if tags_present else None,
        "maker": fields["maker"] if maker_present else None,
        "samples": _parse_samples(detail),
        "category_id": scope or None,
        "category_name": JD_SCOPE_LABEL.get(scope) if scope else None,
        # 评分不是 torrents 的列，调用方（backfill_meta）会先 pop 掉再写台账
        "rating": rating,
        "rating_votes": rating_votes,
    }


def _pick(url: str) -> tuple[str | None, str | None]:
    """代理池开着、且这个域名在白名单里，才返回 ``(代理地址, 槽位)``；否则直连。

    关掉开关时 ``pick`` 直接返回 None —— 行为和没有这个功能时一模一样。
    """
    from . import proxy_pool
    from urllib.parse import urlparse

    picked = proxy_pool.pick(urlparse(url).hostname or "")
    if not picked:
        return None, None
    slot, proxy = picked
    return proxy, slot


async def backfill_meta(limit: int = 40, stats_out: dict[str, Any] | None = None) -> int:
    """给已经入库、但还没有标签的 JavDB 条目补一次详情页元数据。

    Requests made here are counted in the caller's scrape budget and stop on
    rate-limit/auth failures instead of hammering the site.
    """
    stats = stats_out if stats_out is not None else {}
    stats.setdefault("backfill_requests", 0)
    stats.setdefault("http_requests", 0)
    stats.setdefault("backfill_stopped", 0)
    stats.setdefault("backfill_attempted", 0)
    stats.setdefault("backfill_success", 0)
    stats.setdefault("backfill_failed", 0)
    gate = cr.get_gate("javdb")
    if gate:
        stats["backfill_stopped"] = 1
        stats["stop_reason"] = gate["reason"]
        stats["stop_stage"] = "metadata-rating"
        return 0
    # 先把「分類」对齐：老条目入库时 category_id 还是 'javdb'，按来源的 scope 补成 有碼/無碼
    for source in _javdb_sources():
        scope = str((source.get("params") or {}).get("scope") or "censored")
        repo.apply_source_scope(scope, JD_SCOPE_LABEL.get(scope, "JavDB"), int(source["id"]))
    rows = repo.rows_missing_meta("javdb", min(limit, 30))
    if not rows:
        return 0
    # 详情页是公开的；带登录 Cookie 反而可能被判定为「会话失效」返回登录页
    # （实测：带 Cookie 32915 字节 / 无 panel-block，不带 71219 字节 / 11 个 panel-block）
    async def one(row: dict[str, Any]) -> int:
        meta: dict[str, Any] = {}
        proxy, slot = _pick(row["view_url"])
        for headers in (dict(_JD_HEADERS), {}):
            try:
                stats["backfill_requests"] += 1
                stats["backfill_attempted"] += 1
                stats["http_requests"] += 1
                raw, _c, _f = await net.get(
                    row["view_url"], delay=_JD_DETAIL_DELAY,
                    headers=headers or None, timeout=config.HTTP_TIMEOUT,
                    proxy=proxy, slot=slot,
                )
            except Exception as exc:  # noqa: BLE001
                reason, retry_after = cr.classify_exception(exc)
                stats["backfill_failed"] += 1
                cr.add_reason(stats, reason, 1)
                if reason in cr.BLOCKING_REASONS:
                    cr.set_gate("javdb", reason, retry_after=retry_after, stage="metadata-rating")
                    stats["stop_reason"] = reason
                    stats["stop_stage"] = "metadata-rating"
                    return -1
                continue
            detail = HTMLParser(raw.decode("utf-8", errors="replace"))
            if not _detail_identity_ok(detail, row.get("code_key") or ""):
                return 0
            try:
                meta = _parse_meta(detail)
            except Exception as exc:  # noqa: BLE001 - parse failure stays retryable
                logger.warning("javdb metadata parse failed %s: %s", row.get("infohash", "")[:8], exc)
                stats["backfill_failed"] += 1
                return 0
            if meta["tags"] or meta["maker"]:
                break
        if not meta or (
            meta.get("tags") is None
            and meta.get("maker") is None
            and not meta.get("samples")
        ):
            # 详情页啥都没解析到（页面删了/结构变了）：打个已扫描标记，别每轮重试同一批
            repo.mark_meta_scanned(row["infohash"], source_id=row.get("source_id"))
            return 0
        score = meta.pop("rating", None)
        votes = meta.pop("rating_votes", 0)
        repo.set_meta(row["infohash"], source_id=row.get("source_id"), **meta)
        if score and row.get("code_key"):
            repo.set_rating(row["code_key"], score, votes, url=row.get("view_url"),
                            detail_id=_detail_identity(row.get("view_url", ""), row.get("code_key", "")))
        stats["backfill_success"] += 1
        return 1

    # 逐条抓，别并发：补数据不值得把账号搭进去
    total = 0
    for row in rows:
        got = await one(row)
        if got < 0:
            stats["backfill_stopped"] = 1
            break
        total += got
    return total


def _javdb_sources() -> list[dict[str, Any]]:
    try:
        from . import sources

        return [row for row in sources.list_sources() if (row.get("kind") or "") == "javdb"]
    except Exception:  # noqa: BLE001
        return []


JD_SCOPE_LABEL = {
    "ranking": "榜單",
    "censored": "有碼",
    "uncensored": "無碼",
    "western": "歐美",
    "fc2": "FC2",
    "anime": "動漫",
}


_JD_SCOPE_LABEL = JD_SCOPE_LABEL


DETAIL_FAILURE_RESULTS = frozenset({
    "attempt", "rate_limited", "timeout", "auth_fail", "network_error",
    "parse_error", "persist_failed", "identity_mismatch", "list_layout", "unknown_result",
    "detail_structure_unknown", "detail_permission_denied", "detail_partial",
})


_PERMISSION_HINTS = (
    "權限不足", "权限不足", "請先登入", "请先登录", "請登入", "请登录",
    "登入後", "登录后", "access denied", "permission denied", "forbidden",
    "you must be logged in", "login to continue", "captcha", "驗證碼", "验证码",
    "訪問受限", "访问受限", "存取被拒",
)


_PERMISSION_STRONG = (
    "權限不足", "权限不足", "access denied", "permission denied",
    "you must be logged in", "login to continue", "存取被拒", "訪問受限", "访问受限",
)
_PERMISSION_WEAK = (
    "請先登入", "请先登录", "請登入", "请登录", "登入後", "登录后", "captcha", "驗證碼", "验证码",
)


def _detail_permission_hint(detail: Any) -> bool:
    """True only for an explicit permission/login placeholder page.

    A bare password input or generic footer wording ("登录后可收藏") is not
    enough: the password field must sit in a real login form, and weak wording
    only counts in prominent nodes or on a short placeholder page.
    """
    try:
        for form in detail.css("form"):
            if form.css_first("input[type=password]") is None:
                continue
            action = str(form.attributes.get("action") or "").lower()
            has_submit = form.css_first('button, input[type=submit], button[type=submit]') is not None
            if action or has_submit or "login" in action:
                return True
        text = detail.text(separator=" ", strip=True).lower()
        if any(hint in text for hint in _PERMISSION_STRONG):
            return True
        nodes = detail.css("title, h1, h2, h3, .alert, .notice, .error, .message, .panel-title")
        prominent = " ".join(
            (node.text(separator=" ", strip=True) or "") for node in nodes
        ).lower()
        if any(hint in prominent for hint in _PERMISSION_WEAK):
            return True
        # Short placeholder pages may carry the hint as the only body text.
        return len(text) <= 240 and any(hint in text for hint in _PERMISSION_WEAK)
    except Exception:  # noqa: BLE001
        return False


def _in_page_chrome(node: Any) -> bool:
    """True for nav/header/footer shell where generic login links/forms live."""
    cur = node
    for _ in range(6):
        if cur is None:
            return False
        tag = str(getattr(cur, "tag", "") or "").lower()
        attrs = getattr(cur, "attributes", None) or {}
        classes = str(attrs.get("class") or "").lower().split()
        if tag in ("nav", "header", "footer") or ("navbar" in classes) or ("footer" in classes):
            return True
        cur = getattr(cur, "parent", None)
    return False


def _list_permission_hint(tree: Any) -> bool:
    """Strong login/permission evidence in main list content (diagnostic only).

    Generic navigation links, footer login forms, search forms and maintenance
    templates are excluded so they keep their existing empty/skeleton/list_layout
    classification.
    """
    try:
        for form in tree.css("form"):
            if _in_page_chrome(form):
                continue
            if form.css_first("input[type=password]") is None:
                continue
            action = str(form.attributes.get("action") or "").lower()
            has_submit = form.css_first('button, input[type=submit], button[type=submit]') is not None
            if action or has_submit or "login" in action:
                return True
        prominent_nodes = tree.css("title, h1, h2, h3, .alert, .notice, .error, .message, .panel-title")
        prominent = " ".join(
            (node.text(separator=" ", strip=True) or "") for node in prominent_nodes
            if not _in_page_chrome(node)
        ).lower()
        if any(hint in prominent for hint in _PERMISSION_STRONG + _PERMISSION_WEAK):
            return True
        body = tree.css_first("body") or tree.root
        text = str(body.text(separator=" ", strip=True) if body is not None else "").lower()
        return len(text) <= 240 and any(hint in text for hint in _PERMISSION_STRONG)
    except Exception:  # noqa: BLE001
        return False


_DETAIL_MAGNET_SCOPES = (
    "#magnets-content", "#magnets", ".magnets", ".magnet-list",
    ".magnet-name", ".movie-magnets", "table.magnet-table",
)
# 磁力区之外只接受明确带有“磁力空态”专用语义的节点；通用 alert/notice/
# message 等全页通知不参与判定。
_DETAIL_MAGNET_EMPTY_SCOPES = (".magnet-empty", ".magnet-empty-state")
_DETAIL_EMPTY_EXCLUDE_TAGS = frozenset({
    "a", "button", "title", "h1", "h2", "h3", "h4", "h5", "h6", "script", "style",
})
_DETAIL_EMPTY_EXCLUDE_CLASSES = frozenset({"help", "hint", "tips", "faq"})
_DETAIL_EMPTY_MARKERS = (
    re.compile(r"暫\s*無\s*磁\s*力(?:\s*鏈\s*接)?"),
    re.compile(r"暂\s*无\s*磁\s*力(?:\s*链\s*接)?"),
    re.compile(r"沒\s*有\s*磁\s*力"),
    re.compile(r"没\s*有\s*磁\s*力"),
    re.compile(r"無\s*磁\s*力\s*鏈\s*接"),
    re.compile(r"无\s*磁\s*力\s*链\s*接"),
    re.compile(r"(?<![A-Za-z0-9_])no\s+magnets(?![A-Za-z0-9_])", re.I),
    re.compile(r"(?<![A-Za-z0-9_])no\s+magnet\s+links(?![A-Za-z0-9_])", re.I),
)


def _detail_node_excluded(node: Any) -> bool:
    """Unified exclusion: candidate itself or any ancestor is link/help/title."""
    cur = node
    while cur is not None:
        tag = str(getattr(cur, "tag", "") or "").lower()
        if tag in _DETAIL_EMPTY_EXCLUDE_TAGS:
            return True
        attrs = getattr(cur, "attributes", None) or {}
        classes = str(attrs.get("class") or "").split()
        if any(cls in _DETAIL_EMPTY_EXCLUDE_CLASSES for cls in classes):
            return True
        cur = getattr(cur, "parent", None)
    return False


def _detail_standalone_marker_text(node: Any) -> str:
    """Return node text without links/headings/help fragments, for full-match."""
    try:
        if _detail_node_excluded(node):
            return ""
        fragment = HTMLParser(node.html or "")
        for excluded in list(fragment.css("*")):
            if _detail_node_excluded(excluded):
                try:
                    excluded.decompose()
                except Exception:  # noqa: BLE001
                    pass
        return fragment.text(separator=" ", strip=True)
    except Exception:  # noqa: BLE001
        return ""


def _detail_magnet_structure(detail: Any, anchors: list[Any],
                             permission_hint: bool = False) -> str:
    """Return anchors|permission|empty|unknown.

    A magnet container alone is not proof of an empty list: renamed anchors,
    lazy loading and permission placeholders all keep the container.  Only an
    explicit empty marker in a known magnet area or a dedicated magnet-empty
    node is a legal empty result.  The marker must be the node's standalone
    text (links/headings/help sentences never count), not a page-wide substring.
    Chinese markers tolerate whitespace between characters; English markers
    ignore case but keep word boundaries and word separation.
    """
    if anchors:
        return "anchors"
    if permission_hint:
        return "permission"
    try:
        for selector in _DETAIL_MAGNET_SCOPES + _DETAIL_MAGNET_EMPTY_SCOPES:
            for node in detail.css(selector):
                text = _detail_standalone_marker_text(node)
                if text and any(marker.fullmatch(text) for marker in _DETAIL_EMPTY_MARKERS):
                    return "empty"
    except Exception:  # noqa: BLE001
        pass
    return "unknown"
DETAIL_SUCCESS_RESULTS = frozenset({
    "stored", "all_out_of_range", "no_valid_versions", "no_magnet",
})


def detail_need_decision(state: dict[str, Any] | None, pending: dict[str, Any] | None,
                         now: int, signal: str | None = None) -> dict[str, Any]:
    """Classify one source-local detail need from detail_state + detail_pending.

    Categories are mutually exclusive primary states; cooldown is a subset flag
    on first/changed/due/incomplete. "unknown" means evidence is insufficient to
    call a committed success covered, so the pending row is retained.
    """
    state = dict(state or {})
    pending = dict(pending or {})
    now = int(now)
    cur_signal = str(signal if signal is not None else (
        pending.get("signal_key") or state.get("attempted_signal_key") or state.get("signal_key") or ""))
    committed = str(state.get("signal_key") or "")
    attempted_at = int(state.get("last_attempt_at") or pending.get("last_attempt_at") or 0)
    success_at = int(state.get("last_success_at") or 0)
    fail_count = int(state.get("fail_count") or 0)
    last_result = str(state.get("last_result") or "")
    cooldown = int(state.get("cooldown_until") or 0) > now
    next_at = int(state.get("next_recheck_at") or 0)
    signal_changed = bool(cur_signal and committed and cur_signal != committed)
    if not success_at:
        category = "incomplete" if attempted_at else "first"
    elif fail_count > 0 or (attempted_at > success_at and last_result in DETAIL_FAILURE_RESULTS):
        category = "incomplete"
    elif signal_changed:
        category = "changed"
    elif next_at <= now:
        category = "due"
    elif not cur_signal or not committed:
        category = "unknown"
    else:
        category = "covered"
    real = category in ("first", "changed", "due", "incomplete")
    return {
        "category": category,
        "pending": real or category == "unknown",
        "actionable": bool(real and not cooldown),
        "cooldown": bool(cooldown),
        "signal_changed": signal_changed,
        "first_seen_at": int(pending.get("first_seen_at") or 0),
    }


_PENDING_JOIN_SELECT = """
    SELECT p.*, s.last_attempt_at AS st_last_attempt_at,
           s.last_success_at AS st_last_success_at,
           s.next_recheck_at AS st_next_recheck_at,
           s.last_result AS st_last_result, s.fail_count AS st_fail_count,
           s.cooldown_until AS st_cooldown_until, s.signal_key AS st_signal_key,
           s.signal_at AS st_signal_at,
           s.attempted_signal_key AS st_attempted_signal_key,
           s.attempted_signal_at AS st_attempted_signal_at
      FROM detail_pending p
      LEFT JOIN detail_state s
        ON s.source_id=p.source_id AND s.detail_key=p.detail_key
     WHERE p.source_id=?
"""


def _state_from_joined(row: Any) -> dict[str, Any]:
    return {str(k)[3:]: row[k] for k in row.keys() if str(k).startswith("st_")}


def _joined_pending_rows(conn: Any, source_id: int, limit: int = 5000) -> list[Any]:
    return conn.execute(
        _PENDING_JOIN_SELECT + " ORDER BY p.first_seen_at ASC, p.detail_key ASC LIMIT ?",
        (source_id, int(limit)),
    ).fetchall()


def _pending_stats_conn(conn: Any, source_id: int, now: int) -> dict[str, int]:
    """Classify pending rows with explicit scan/truncation metadata.

    The classification loop is bounded (5000 rows, oldest first). When the
    physical backlog is larger, the returned counters describe only that
    scanned prefix and MUST NOT be presented as a complete zero/plan.
    """
    total_rows = int(conn.execute(
        "SELECT COUNT(*) FROM detail_pending WHERE source_id=?", (source_id,)
    ).fetchone()[0] or 0)
    physical_oldest = int(conn.execute(
        "SELECT COALESCE(MIN(first_seen_at), 0) FROM detail_pending WHERE source_id=?", (source_id,)
    ).fetchone()[0] or 0)
    rows = _joined_pending_rows(conn, source_id)
    scanned = len(rows)
    truncated = total_rows > scanned
    counts = {"first": 0, "changed": 0, "due": 0, "incomplete": 0, "unknown": 0, "covered": 0}
    cooldown = 0
    actionable = 0
    oldest = 0
    redundant_oldest = 0
    age_1d = age_3d = age_7d = 0
    for row in rows:
        state = _state_from_joined(row)
        decision = detail_need_decision(state, dict(row), now, signal=row["signal_key"])
        cat = decision["category"]
        counts[cat] = counts.get(cat, 0) + 1
        first_seen = int(row["first_seen_at"] or 0)
        if cat == "covered":
            if first_seen and (redundant_oldest == 0 or first_seen < redundant_oldest):
                redundant_oldest = first_seen
            continue
        if cat in ("first", "changed", "due", "incomplete"):
            if first_seen and (oldest == 0 or first_seen < oldest):
                oldest = first_seen
            if decision["cooldown"]:
                cooldown += 1
            else:
                actionable += 1
            if first_seen:
                age = now - first_seen
                if age >= 86400:
                    age_1d += 1
                if age >= 3 * 86400:
                    age_3d += 1
                if age >= 7 * 86400:
                    age_7d += 1
    return {
        "pending_total": counts["first"] + counts["changed"] + counts["due"] + counts["incomplete"],
        "pending_first": counts["first"],
        "pending_changed": counts["changed"],
        "pending_due": counts["due"],
        "pending_incomplete": counts["incomplete"],
        "pending_unknown": counts["unknown"],
        "pending_redundant": counts["covered"],
        "pending_cooldown": cooldown,
        "pending_actionable": actionable,
        "pending_oldest_at": oldest,
        "pending_age_1d": age_1d,
        "pending_age_3d": age_3d,
        "pending_age_7d": age_7d,
        "pending_total_rows": total_rows,
        "pending_scanned": scanned,
        "pending_truncated": 1 if truncated else 0,
        "pending_complete": 0 if truncated else 1,
        "pending_physical_oldest_at": physical_oldest,
        "pending_redundant_oldest_at": redundant_oldest,
    }


def javdb_pending_stats(source_id: int | None, now: int | None = None) -> dict[str, int]:
    """Read-only, bounded classification of the current source-local pending plan."""
    if not source_id:
        return {}
    at = int(now or time.time())
    with db.session() as conn:
        return _pending_stats_conn(conn, int(source_id), at)


def _schedulable_pending_rows(conn: Any, source_id: int, now: int, limit: int = 2000) -> list[Any]:
    """Pending rows that may still be actionable, skipping covered/cooldown rows in SQL.

    Filtering before LIMIT prevents a long prefix of hard-cooldown or already
    covered metadata rows from starving later eligible backlog entries.
    """
    return conn.execute(
        _PENDING_JOIN_SELECT + """
          AND COALESCE(s.cooldown_until, 0) <= ?
          AND NOT (
              s.last_success_at IS NOT NULL
              AND COALESCE(s.fail_count, 0) = 0
              AND NOT (
                  COALESCE(s.last_attempt_at, 0) > s.last_success_at
                  AND COALESCE(s.last_result, '') IN
                      ('attempt','rate_limited','timeout','auth_fail','network_error','parse_error','persist_failed','identity_mismatch','list_layout','unknown_result')
              )
              AND NOT (
                  COALESCE(NULLIF(p.signal_key, ''), NULLIF(s.attempted_signal_key, ''),
                           NULLIF(s.signal_key, ''), '') <> ''
                  AND COALESCE(s.signal_key, '') <> ''
                  AND COALESCE(NULLIF(p.signal_key, ''), NULLIF(s.attempted_signal_key, ''),
                               NULLIF(s.signal_key, ''), '') <> COALESCE(s.signal_key, '')
              )
              AND COALESCE(s.next_recheck_at, 0) > ?
          )
         ORDER BY p.first_seen_at ASC, p.detail_key ASC LIMIT ?
        """,
        (source_id, now, now, int(limit)),
    ).fetchall()

class JavDBListError(cr.CollectorStop):
    """List page produced no parseable boxes; classified, never force-relogin."""

    def __init__(self, message: str) -> None:
        super().__init__("list_layout", stage="list", message=message)


# CSS 'i' folds ASCII only. Use the same scheme boundary for discovery and
# row isolation, or a mixed-case sibling can lend its size to another hash.
_JD_MAGNET_ANCHOR = 'a[href^="magnet:?" i]'


def _anchor_hash(node: Any) -> tuple[str | None, str]:
    # Lexbor has already decoded HTML entities. Preserve the query verbatim.
    href = node.attributes.get("href") or ""
    if re.search(r"[\x00-\x20\x7f]|%(?![0-9a-fA-F]{2})", href):
        return None, href
    # The optional URI fragment is neither hash evidence nor part of the magnet query.
    query = href[len("magnet:?"):].partition("#")[0]
    values = re.findall(r"(?:^|&)xt=urn:btih:([^&]*)", query, re.ASCII | re.I)
    if len(values) != 1 or not re.fullmatch(r"[0-9a-fA-F]{40}|[a-zA-Z2-7]{32}", values[0]):
        return None, href
    return _hex_from_btih(values[0]), "magnet:?" + query


# Read-time config failure messages: fixed, whitelisted key only, never echo raw
# values or exception text into persisted error/health snapshots.
JAVDB_CONFIG_MESSAGES = {
    "pages": "JavDB 来源参数配置无效：pages 必须为整数，本次未发起请求",
    "max_details": "JavDB 来源参数配置无效：max_details 必须为整数，本次未发起请求",
}
JAVDB_CONFIG_ADVICES = {
    "pages": "来源参数配置无效：检查 pages 是否为 1–20 的整数；本次未发起请求。",
    "max_details": "来源参数配置无效：检查 max_details 是否为 1–200 的整数；本次未发起请求。",
}
JAVDB_CONFIG_ADVICE_BY_MESSAGE = {
    JAVDB_CONFIG_MESSAGES[key]: JAVDB_CONFIG_ADVICES[key] for key in JAVDB_CONFIG_MESSAGES
}


def _javdb_config_int(params: dict[str, Any], key: str, default: int, low: int, high: int) -> int:
    """Preserve legacy int(raw or default) coercion/clamp; fail typed on int-only errors."""
    raw = params.get(key)
    try:
        value = int(raw or default)
    except (TypeError, ValueError, OverflowError):
        raise cr.CollectorStop(
            "unknown_result", stage="config", message=JAVDB_CONFIG_MESSAGES[key],
        ) from None
    return max(low, min(high, value))


async def _fetch_javdb(source: dict[str, Any], limit: int, *, has_code=None, cookie: str = "",
                       skip_codes: set[str] | None = None, rank_cb=None,
                       min_year: int = 0, stats_out: dict[str, Any] | None = None) -> list[dict[str, Any]]:
    """JavDB list + detail with per-magnet multi-version parsing and bounded incremental rechecks.

    Permanent has_code / skip_codes skips are gone: downloaded or known codes can still
    expose a new version. Detail identity is deduped across lists/categories and governed
    by detail_state TTL/cooldown + a bounded budget (new works first, budget reserved for
    known rechecks).
    """
    from selectolax.lexbor import LexborHTMLParser as HTMLParser
    from . import db, settings_store
    from .numbering import normalize_query, parse_code
    from datetime import datetime, timezone
    from zoneinfo import ZoneInfo

    params = source.get("params") or {}
    scope = str(params.get("scope") or "censored")
    if scope not in ("censored", "uncensored", "western", "fc2", "ranking"):
        scope = "censored"
    path = str(params.get("path") or "").strip()
    if path and not path.startswith("/"):
        path = "/" + path
    if not path:
        path = f"/{scope}"
    pages = _javdb_config_int(params, "pages", 1, 1, 20)
    max_details = _javdb_config_int(params, "max_details", _JD_MAX_DETAILS, 1, 200)
    magnet_only = bool(params.get("magnet_only", False))
    fresh_only = bool(params.get("fresh_only", False))
    cookie = str(cookie or params.get("cookie") or "").strip()
    headers = dict(_JD_HEADERS)
    if cookie:
        headers["Cookie"] = cookie
    rank_at = int(time.time())
    source_id = int(source.get("id") or 0)
    stats = stats_out if stats_out is not None else {}
    stats.setdefault("lists_scanned", 0)
    stats.setdefault("works_scanned", 0)
    stats.setdefault("details_planned", 0)
    stats.setdefault("details_success", 0)
    stats.setdefault("details_failed", 0)
    stats.setdefault("details_empty", 0)
    stats.setdefault("magnets_parsed", 0)
    stats.setdefault("out_of_range", 0)
    stats.setdefault("unknown_size", 0)
    stats.setdefault("unknown_time", 0)
    stats.setdefault("skipped_cooldown", 0)
    stats.setdefault("skipped_budget", 0)
    stats.setdefault("known_rechecks", 0)
    stats.setdefault("known_recheck_success", 0)
    stats.setdefault("known_recheck_failed", 0)
    stats.setdefault("invalid_hash", 0)
    stats.setdefault("detail_requests", 0)
    stats.setdefault("http_requests", 0)
    stats.setdefault("anchors_total", 0)
    stats.setdefault("anchors_invalid", 0)
    stats.setdefault("anchors_duplicate", 0)
    stats.setdefault("anchors_truncated", 0)
    stats.setdefault("anchors_submitted", 0)
    stats.setdefault("quality_unknown", 0)
    stats.setdefault("quality_conflict", 0)
    stats.setdefault("size_conflict", 0)
    stats.setdefault("time_conflict", 0)
    stats.setdefault("time_trusted", 0)
    stats.setdefault("duplicate_conflict", 0)
    stats.setdefault("stopped_early", 0)
    stats.setdefault("lists_failed", 0)
    stats.setdefault("details_attempted", 0)
    stats.setdefault("details_unattempted", 0)
    stats.setdefault("detail_structure_unknown", 0)
    stats.setdefault("detail_permission_denied", 0)
    stats.setdefault("identity_matched", 0)
    stats.setdefault("identity_mismatched", 0)
    stats.setdefault("identity_unreadable", 0)
    stats.setdefault("identity_evidence_panel_label", 0)
    stats.setdefault("identity_evidence_title_prefix", 0)
    stats.setdefault("identity_evidence_canonical", 0)
    stats.setdefault("identity_evidence_structured_attribute", 0)
    stats.setdefault("rating_saved", 0)
    stats.setdefault("rating_schema_changed", 0)
    stats.setdefault("rating_unknown_votes", 0)
    stats.setdefault("works_new", 0)
    stats.setdefault("works_signal_changed", 0)
    stats.setdefault("works_due", 0)
    stats.setdefault("pending_total", 0)
    stats.setdefault("pending_oldest_at", 0)
    stats.setdefault("pending_first", 0)
    stats.setdefault("pending_changed", 0)
    stats.setdefault("pending_due", 0)
    stats.setdefault("pending_incomplete", 0)
    stats.setdefault("pending_unknown", 0)
    stats.setdefault("pending_redundant", 0)
    stats.setdefault("pending_cooldown", 0)
    stats.setdefault("pending_actionable", 0)
    stats.setdefault("pending_reconciled", 0)
    stats.setdefault("pending_age_1d", 0)
    stats.setdefault("pending_age_3d", 0)
    stats.setdefault("pending_age_7d", 0)
    stats.setdefault("plan_fresh", 0)
    stats.setdefault("plan_pending", 0)
    stats.setdefault("plan_due", 0)

    def _list_box_entry(node: Any) -> tuple[str, str, str, str] | None:
        """One validation shared by page-state and rank/sample extraction.

        Parses only the URL path (query/fragment excluded) and requires an
        actual /v/<non-empty detail id>, a non-empty code, and a normalized
        code key.  Supports normal relative links and JavDB absolute links.
        """
        raw_href = str(node.attributes.get("href") or "").strip()
        if not raw_href:
            return None
        try:
            parts = urlsplit(raw_href)
            hostname = parts.hostname
            username = parts.username
            password = parts.password
        except ValueError:
            # Malformed href (invalid IPv6/NFKC netloc) is an invalid list
            # item, not an unhandled unknown_result. All-invalid pages still
            # reach list_layout via page_identities == 0.
            return None
        if parts.scheme or parts.netloc:
            scheme = parts.scheme.lower()
            if scheme and scheme not in ("http", "https"):
                return None
            host = (hostname or "").lower()
            if not (host == "javdb.com" or host.endswith(".javdb.com")):
                return None
            if username or password:
                return None
            path = parts.path
            view_url = raw_href if scheme else f"https:{raw_href}"
        else:
            if not raw_href.startswith("/v/"):
                return None
            path = parts.path
            view_url = _JD_BASE + raw_href
        match = re.fullmatch(r"/v/([^/]+)", path)
        detail_id = match.group(1).strip() if match else ""
        if not detail_id:
            return None
        code_node = node.css_first("div.video-title strong")
        code = code_node.text(strip=True) if code_node else ""
        if not code:
            return None
        parsed_code = parse_code(code)
        code_key = parsed_code[1] if parsed_code else normalize_query(code)
        if not code_key:
            return None
        return view_url, code, code_key, detail_id

    async def collect(use_headers: dict[str, str]) -> tuple[list[dict[str, Any]], int, list[tuple[str, int, int | None]]]:
        found: list[dict[str, Any]] = []
        ranks: list[tuple[str, int, int | None]] = []
        boxes = 0
        seen = 0
        for page in range(1, pages + 1):
            if len(found) >= max(limit * 2, limit + 20):
                break
            sep = "&" if "?" in path else "?"
            url = f"{_JD_BASE}{path}{sep}page={page}"
            list_proxy, list_slot = _pick(url)
            try:
                raw, _ctype, _final = await net.get(
                    url, delay=_JD_LIST_DELAY, headers=use_headers, timeout=config.HTTP_TIMEOUT,
                    proxy=list_proxy, slot=list_slot,
                )
            except Exception as exc:  # noqa: BLE001
                stats["lists_failed"] += 1
                stats["http_requests"] += 1
                reason, retry_after = cr.classify_exception(exc)
                if reason == "unknown_result":
                    reason = "network_error"
                if reason == "rate_limited":
                    msg = "javdb 列表被限流（429），停止本轮，不绕过限制"
                elif reason == "auth_fail":
                    msg = "javdb 列表拒绝访问（401/403），停止本轮，不自动重登"
                else:
                    msg = f"javdb 列表抓取失败（{reason}），停止本轮"
                raise cr.CollectorStop(reason, stage="list", retry_after=retry_after,
                                       message=msg) from exc
            stats["lists_scanned"] += 1
            stats["http_requests"] += 1
            tree = HTMLParser(raw.decode("utf-8", errors="replace"))
            nodes = tree.css(_JD_BOX)
            if not nodes:
                state = _list_page_state(tree)
                if state == "unknown":
                    stats["list_layout"] = 1
                    if _list_permission_hint(tree):
                        # Diagnostic-only: keep list_layout/non-blocking/gate
                        # semantics; make the login/permission evidence explicit.
                        if boxes > 0:
                            raise JavDBListError(
                                "javdb 列表后页返回登录或权限提示页，"
                                "保留上一轮完整榜位，未重试匿名/自动登录；"
                                "请更新登录态或检查来源权限"
                            )
                        raise JavDBListError(
                            "javdb 列表返回登录或权限提示页，"
                            "未重试匿名/自动登录；请更新登录态或检查来源权限"
                        )
                    if boxes > 0:
                        raise JavDBListError(
                            "javdb 列表后页结构无法解析（layout_or_empty），"
                            "保留上一轮完整榜位，未重试匿名/自动登录"
                        )
                    raise JavDBListError(
                        "javdb 列表结构无法解析（layout_or_empty），未重试匿名/自动登录"
                    )
                # Explicit empty page: legal end-of-list marker, never a layout error.
                break
            # A page containing a.box nodes is only a real items page when at
            # least one box passes the same link + detail-id + code validation
            # used for rank/sample extraction.
            page_identities = sum(1 for node in nodes if _list_box_entry(node) is not None)
            if page_identities == 0:
                stats["list_layout"] = 1
                if boxes > 0:
                    raise JavDBListError(
                        "javdb 列表后页结构无法解析（layout_or_empty），"
                        "保留上一轮完整榜位，未重试匿名/自动登录"
                    )
                raise JavDBListError(
                    "javdb 列表结构无法解析（layout_or_empty），未重试匿名/自动登录"
                )
            boxes += len(nodes)
            for node in nodes:
                rank = seen
                seen += 1
                entry = _list_box_entry(node)
                if entry is None:
                    continue
                view_url, code, code_key, detail_id = entry
                meta = node.css_first("div.meta")
                date_text = meta.text(strip=True) if meta else ""
                ranks.append((code, rank, _date_ts_or_none(date_text)))
                if min_year:
                    year = _year_of(date_text)
                    if year and year < min_year:
                        continue
                tags = {t.text(strip=True) for t in node.css("div.tags span.tag")}
                if magnet_only and not ({"含磁鏈", "含磁链", "DL"} & tags):
                    continue
                if fresh_only and not ({"今日新種", "今日首種", "Today", "New"} & tags):
                    continue
                img = node.css_first("div.cover img")
                cover = (img.attributes.get("src") or "") if img else ""
                title_node = node.css_first("div.video-title")
                title = html.unescape(title_node.text(strip=True)) if title_node else code
                found.append({
                    "view_url": view_url,
                    "detail_key": detail_id,
                    "code": code,
                    "code_key": code_key,
                    "title": title,
                    "cover": cover,
                    "date_text": date_text,
                    "site_rank": rank,
                    "site_rank_at": rank_at,
                    "signal": f"{date_text}|{'|'.join(sorted(tags))}",
                })
        return found, boxes, ranks

    candidates, boxes, ranks = await collect(headers)
    if boxes == 0:
        # Explicit empty list page only (unknown structures already raised above).
        stats["list_empty"] = 1
    if rank_cb is not None and (ranks or stats.get("list_empty")):
        try:
            rank_cb(ranks, rank_at)
        except Exception as exc:  # noqa: BLE001
            logger.warning("javdb rank write failed: %s", exc)

    # Dedupe detail identity across pages/categories within this run.
    unique: dict[str, dict[str, Any]] = {}
    for cand in candidates:
        unique.setdefault(cand["detail_key"], cand)
    stats["works_scanned"] = len(candidates)
    stats["works_unique"] = len(unique)

    try:
        ttl = max(3600, min(7 * 86400, int(settings_store.get("feed.javdb_recheck_ttl_sec") or 86400)))
    except Exception:  # noqa: BLE001
        ttl = 86400
    now = int(time.time())
    states: dict[str, dict[str, Any]] = {}
    if source_id:
        try:
            with db.session() as conn:
                for row in conn.execute(
                    "SELECT * FROM detail_state WHERE source_id=?", (source_id,)
                ).fetchall():
                    states[str(row["detail_key"])] = dict(row)
        except Exception:  # noqa: BLE001
            states = {}

    # Persistent bounded pending plan. The SQL filter skips already-covered and
    # hard-cooldown metadata before LIMIT, so a blocked prefix cannot starve
    # later eligible backlog rows. Classification uses the same pure helper as
    # sync, scheduling and the health panel.
    pending_rows: list[Any] = []
    if source_id:
        try:
            with db.session() as conn:
                pending_rows = _schedulable_pending_rows(conn, source_id, now)
        except Exception:  # noqa: BLE001
            pending_rows = []
    pending_cands: dict[str, dict[str, Any]] = {}
    for row in pending_rows:
        p = dict(row)
        key = str(p.get("detail_key") or "")
        if not key:
            continue
        pending_cands[key] = {
            "view_url": p.get("view_url") or "", "detail_key": key,
            "code": p.get("code") or "", "code_key": p.get("code_key") or "",
            "title": p.get("title") or "", "cover": "", "date_text": p.get("date_text") or "",
            "site_rank": p.get("site_rank"), "site_rank_at": None,
            "signal": p.get("signal_key") or "",
            "pending_since": int(p.get("first_seen_at") or 0),
            "last_attempt_at": p.get("last_attempt_at"),
        }
    new_cands: list[dict[str, Any]] = []
    due_known: list[dict[str, Any]] = []
    signal_changed: list[dict[str, Any]] = []
    pending_due: list[dict[str, Any]] = []
    unknown_cands: list[dict[str, Any]] = []
    for key, cand in unique.items():
        state = states.get(key)
        cooldown = int((state or {}).get("cooldown_until") or 0)
        if cooldown > now:
            # Hard server-side cooldown always beats a list signal change.
            stats["skipped_cooldown"] += 1
            continue
        pc = pending_cands.get(key)
        if pc is not None:
            cand["pending_since"] = int(pc.get("pending_since") or 0)
        else:
            cand["pending_since"] = now
        decision = detail_need_decision(state, pc, now, signal=cand.get("signal"))
        category = decision["category"]
        if category == "covered":
            continue
        if decision["cooldown"]:
            stats["skipped_cooldown"] += 1
            continue
        if category == "unknown":
            unknown_cands.append(cand)
        elif category == "first":
            if pc is not None:
                pending_due.append(cand)
            else:
                new_cands.append(cand)
        elif category == "changed":
            signal_changed.append(cand)
        elif category == "incomplete":
            pending_due.append(cand)
        elif category == "due":
            due_known.append(cand)
    seen_keys = set(unique)
    for key, pc in pending_cands.items():
        if key in seen_keys:
            continue
        state = states.get(key)
        decision = detail_need_decision(state, pc, now, signal=pc.get("signal"))
        category = decision["category"]
        if category == "covered" or decision["cooldown"]:
            continue
        if category == "due":
            due_known.append(pc)
        elif category == "unknown":
            unknown_cands.append(pc)
        else:
            # first/changed/incomplete away from the current list remain backlog.
            pending_due.append(pc)
    # Fair bounded allocation: 40% new/signal, 30% persistent backlog (oldest
    # first), 30% TTL-due known works (least recently checked first). With
    # max_details=1/2 rotate the starting pool across rounds so backlog is not
    # permanently crowded out by fresh works.
    fresh_pool = signal_changed + new_cands
    pending_due.sort(key=lambda c: (int(c.get("pending_since") or 0), c["detail_key"]))
    due_known.sort(key=lambda c: (int((states.get(c["detail_key"]) or {}).get("last_success_at") or 0),
                                  int((states.get(c["detail_key"]) or {}).get("last_attempt_at") or 0),
                                  c["detail_key"]))
    plan: list[dict[str, Any]] = []
    if max_details < 3:
        round_idx = 0
        if source_id:
            try:
                with db.session() as conn:
                    row = conn.execute(
                        "SELECT COUNT(*) AS c FROM source_rounds WHERE source_id=?", (source_id,)
                    ).fetchone()
                    round_idx = int(row["c"] or 0)
            except Exception:  # noqa: BLE001
                round_idx = 0
        pools = [("fresh", fresh_pool), ("pending", pending_due), ("due", due_known)]
        rotated = pools[round_idx % 3:] + pools[:round_idx % 3]
        for _name, pool in rotated:
            if len(plan) >= max_details:
                break
            if pool:
                plan.append(pool[0])
        planned_keys = {c["detail_key"] for c in plan}
        for _name, pool in rotated:
            for c in pool:
                if len(plan) >= max_details:
                    break
                if c["detail_key"] not in planned_keys:
                    plan.append(c)
                    planned_keys.add(c["detail_key"])
    else:
        q_fresh = max(1, int(max_details * 0.4))
        q_pending = max(1, int(max_details * 0.3))
        q_due = max(1, max_details - q_fresh - q_pending)
        plan = fresh_pool[:q_fresh] + pending_due[:q_pending] + due_known[:q_due]
        planned_keys = {c["detail_key"] for c in plan}
        for pool in (fresh_pool, pending_due, due_known):
            for c in pool:
                if len(plan) >= max_details:
                    break
                if c["detail_key"] not in planned_keys:
                    plan.append(c)
                    planned_keys.add(c["detail_key"])
    plan = plan[:max_details]
    planned_keys = {c["detail_key"] for c in plan}
    fresh_keys = {c["detail_key"] for c in fresh_pool}
    backlog_keys = {c["detail_key"] for c in pending_due}
    due_keys = {c["detail_key"] for c in due_known}
    stats["plan_fresh"] = sum(1 for c in plan if c["detail_key"] in fresh_keys)
    stats["plan_pending"] = sum(1 for c in plan if c["detail_key"] in backlog_keys)
    stats["plan_due"] = sum(1 for c in plan if c["detail_key"] in due_keys)
    stats["signal_changed"] = len(signal_changed)
    stats["works_new"] = len(new_cands)
    stats["works_signal_changed"] = len(signal_changed)
    stats["works_due"] = len(due_known)
    stats["works_unknown"] = len(unknown_cands)
    stats["details_planned"] = len(plan)
    stats["skipped_budget"] = sum(
        1 for c in fresh_pool + pending_due + due_known if c["detail_key"] not in planned_keys
    )

    def _pending_sync() -> None:
        """Reconcile the pending plan with the list + committed state.

        - New/changed/unknown/unfinished works are upserted (first_seen kept).
        - Already covered successes are NOT re-added; stale covered rows are
          deleted across the whole source, not just this list page.
        - Attempted failures and old unattempted backlog stay eligible.
        """
        if not source_id:
            return
        try:
            with db.session() as conn:
                existing = {
                    str(r["detail_key"]): int(r["first_seen_at"] or 0)
                    for r in conn.execute(
                        "SELECT detail_key, first_seen_at FROM detail_pending WHERE source_id=?",
                        (source_id,),
                    ).fetchall()
                }
                for key, cand in unique.items():
                    pc = {"first_seen_at": existing.get(key, now), "signal_key": cand.get("signal") or ""}
                    decision = detail_need_decision(states.get(key), pc, now, signal=cand.get("signal"))
                    if decision["category"] == "covered":
                        conn.execute(
                            "DELETE FROM detail_pending WHERE source_id=? AND detail_key=?",
                            (source_id, key),
                        )
                        continue
                    conn.execute(
                        """INSERT INTO detail_pending(source_id, detail_key, code_key, code,
                               title, view_url, date_text, site_rank, signal_key,
                               first_seen_at, last_seen_at)
                           VALUES(?,?,?,?,?,?,?,?,?,?,?)
                           ON CONFLICT(source_id, detail_key) DO UPDATE SET
                               code_key=excluded.code_key, code=excluded.code,
                               title=excluded.title, view_url=excluded.view_url,
                               date_text=excluded.date_text, site_rank=excluded.site_rank,
                               signal_key=excluded.signal_key, last_seen_at=excluded.last_seen_at""",
                        (source_id, key, cand.get("code_key"), cand.get("code"),
                         str(cand.get("title") or "")[:240], cand.get("view_url"),
                         cand.get("date_text"), cand.get("site_rank"),
                         str(cand.get("signal") or "")[:240],
                         int(existing.get(key) or now), now),
                    )
                # Reconcile every remaining pending row, including rows no longer
                # present in the current list page: a committed success that is
                # not signal-changed and not TTL-due must not stay in backlog.
                removed = 0
                for row in _joined_pending_rows(conn, source_id):
                    decision = detail_need_decision(
                        _state_from_joined(row), dict(row), now, signal=row["signal_key"])
                    if decision["category"] == "covered":
                        cur = conn.execute(
                            "DELETE FROM detail_pending WHERE source_id=? AND detail_key=?",
                            (source_id, row["detail_key"]),
                        )
                        removed += cur.rowcount or 0
                stats["pending_reconciled"] = int(removed)
                stats.update(_pending_stats_conn(conn, source_id, now))
        except Exception as exc:  # noqa: BLE001
            logger.warning("detail_pending sync failed: %s", exc)

    _pending_sync()

    def _state_write(key: str, **values: Any) -> None:
        if not source_id:
            return
        try:
            with db.session() as conn:
                conn.execute(
                    """INSERT INTO detail_state(source_id, detail_key, code_key, last_attempt_at,
                           last_success_at, next_recheck_at, last_result, fail_count, cooldown_until,
                           signal_key, signal_at, attempted_signal_key, attempted_signal_at)
                       VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)
                       ON CONFLICT(source_id, detail_key) DO UPDATE SET
                           last_attempt_at=excluded.last_attempt_at,
                           last_success_at=COALESCE(excluded.last_success_at, detail_state.last_success_at),
                           next_recheck_at=excluded.next_recheck_at,
                           last_result=excluded.last_result,
                           fail_count=excluded.fail_count,
                           cooldown_until=excluded.cooldown_until,
                           signal_key=COALESCE(excluded.signal_key, detail_state.signal_key),
                           signal_at=COALESCE(excluded.signal_at, detail_state.signal_at),
                           attempted_signal_key=COALESCE(excluded.attempted_signal_key, detail_state.attempted_signal_key),
                           attempted_signal_at=COALESCE(excluded.attempted_signal_at, detail_state.attempted_signal_at)""",
                    (
                        source_id, key, values.get("code_key"),
                        values.get("last_attempt_at"), values.get("last_success_at"),
                        values.get("next_recheck_at", 0), values.get("last_result"),
                        values.get("fail_count", 0), values.get("cooldown_until", 0),
                        values.get("signal_key"), values.get("signal_at"),
                        values.get("attempted_signal_key"), values.get("attempted_signal_at"),
                    ),
                )
        except Exception as exc:  # noqa: BLE001
            logger.warning("detail_state write failed: %s", exc)

    _ABS_TIME_RE = re.compile(
        r"^(\d{4})[-/](\d{1,2})[-/](\d{1,2})(?:[ T](\d{1,2}):(\d{2})(?::(\d{2}))?)?(Z|[+-]\d{2}:?\d{2})?$"
    )
    SRC_TZ = ZoneInfo("Asia/Shanghai")

    def _parse_abs_time(text: str) -> tuple[int | None, str, str]:
        raw = (text or "").strip()
        if not raw or len(raw) > 40:
            return None, "unknown", ""
        m = _ABS_TIME_RE.match(raw)
        if not m:
            return None, "unknown", ""
        y, mo, d = int(m.group(1)), int(m.group(2)), int(m.group(3))
        hh = int(m.group(4) or 0)
        mm = int(m.group(5) or 0)
        ss = int(m.group(6) or 0)
        tz = m.group(7)
        try:
            if tz:
                if tz == "Z":
                    tzi = timezone.utc
                else:
                    sign = 1 if tz[0] == "+" else -1
                    tz = tz[1:].replace(":", "")
                    tzi = timezone(sign * __import__("datetime").timedelta(hours=int(tz[:2]), minutes=int(tz[2:])))
            elif m.group(4) is not None:
                # A clock time without an explicit offset cannot be trusted as an
                # absolute publish time; date-only values remain day precision.
                return None, "unknown", ""
            else:
                tzi = SRC_TZ
            dt = datetime(y, mo, d, hh, mm, ss, tzinfo=tzi)
            ts = int(dt.timestamp())
            if ts > int(time.time()) + 86400:
                return None, "unknown", ""
            if m.group(4) is None:
                precision = "day"
            elif m.group(6) is None:
                precision = "minute"
            else:
                precision = "second"
            return ts, precision, "javdb_detail"
        except Exception:  # noqa: BLE001
            return None, "unknown", ""

    def _parse_size(raw: str, *, bare_mb: bool = False) -> int:
        """Strict exact integer bytes via Decimal.

        Text must be a complete "<number> <unit>" value; negatives, NaN/Inf,
        comma-grouped or truncated/ambiguous strings are rejected (0 = unknown).
        A bare number is accepted ONLY for JavDB's own data-size attribute, whose
        established source semantics are MiB (existing fixtures: 4951 -> 4951 MiB).
        GB/GiB (and MB/MiB, TB/TiB) keep this source's binary multiplier semantics.
        """
        from decimal import Decimal, InvalidOperation
        text = (raw or "").strip()
        if not text or len(text) > 60:
            return 0
        if re.search(r"(?<![a-z])(?:nan|inf)(?![a-z])", text, re.I) or "-" in text or "," in text:
            return 0
        unit_re = re.compile(r"^(\d+(?:\.\d+)?)\s*(TiB|TB|GiB|GB|MiB|MB|KiB|KB|B)$", re.I)
        m = unit_re.match(text)
        try:
            if m:
                value = Decimal(m.group(1))
                mult = {
                    "tib": 1024**4, "tb": 1024**4, "gib": 1024**3, "gb": 1024**3,
                    "mib": 1024**2, "mb": 1024**2, "kib": 1024, "kb": 1024, "b": 1,
                }[m.group(2).lower()]
                if value <= 0 or not value.is_finite():
                    return 0
                return int(value * mult)
            if bare_mb and re.fullmatch(r"\d+(?:\.\d+)?", text):
                value = Decimal(text)
                if value <= 0 or not value.is_finite():
                    return 0
                return int(value * 1024 * 1024)
        except (InvalidOperation, ValueError, ArithmeticError):
            return 0
        return 0

    def _row_time(row: Any) -> str:
        # ONLY a time that is actually present in this confirmed detail DOM row.
        for attr in ("data-time", "data-timestamp", "data-created-at"):
            if row.attributes.get(attr):
                return str(row.attributes.get(attr))
        for sel in ("time", "span.time", "span[data-time]", ".time"):
            node = row.css_first(sel)
            if node is not None:
                raw = node.attributes.get("datetime") or node.attributes.get("data-time") or node.text(strip=True)
                if raw:
                    return str(raw)
        return ""

    async def _detail(cand: dict[str, Any]) -> tuple[list[dict[str, Any]], str, dict[str, int]]:
        d_proxy, d_slot = _pick(cand["view_url"])
        detail_raw = None
        try:
            stats["detail_requests"] += 1
            stats["http_requests"] += 1
            detail_raw, _c, _f = await net.get(
                cand["view_url"], delay=_JD_DETAIL_DELAY, headers=headers,
                timeout=config.HTTP_TIMEOUT, proxy=d_proxy, slot=d_slot,
            )
        except Exception as exc:  # noqa: BLE001
            reason, retry_after = cr.classify_exception(exc)
            if reason not in ("rate_limited", "auth_fail", "timeout", "network_error"):
                reason = "network_error"
            return [], reason, {"fail": 1, "_retry_after": retry_after}
        detail = HTMLParser(detail_raw.decode("utf-8", errors="replace"))
        anchors = detail.css(f"div.magnet-name {_JD_MAGNET_ANCHOR}")
        has_page = detail.css_first("h2.title") is not None or detail.css_first("div.panel-block") is not None
        permission_hint = _detail_permission_hint(detail)
        if not has_page:
            reason = "detail_permission_denied" if permission_hint else "parse_error"
            return [], reason, {
                "empty": 1, "fail": 1,
                "detail_permission_denied": 1 if reason == "detail_permission_denied" else 0}
        identity = _detail_identity_result(detail, cand.get("code_key") or "")
        ident_counts = _identity_counts(identity)
        if identity.status != "matched":
            if permission_hint:
                return [], "detail_permission_denied", {
                    "empty": 1, "fail": 1, "detail_permission_denied": 1}
            if identity.status == "mismatched":
                return [], "identity_mismatch", {
                    "empty": 1, "fail": 1, "identity_mismatch": 1, **ident_counts}
            return [], "detail_structure_unknown", {
                "empty": 1, "fail": 1, "detail_structure_unknown": 1, **ident_counts}
        detail_id = _detail_identity(cand.get("view_url", ""), cand.get("code_key", ""))
        structure = _detail_magnet_structure(detail, anchors, permission_hint)
        if structure == "permission":
            return [], "detail_permission_denied", {
                "empty": 0, "fail": 1, "detail_permission_denied": 1}
        if structure == "unknown":
            return [], "detail_structure_unknown", {
                "empty": 0, "fail": 1, "detail_structure_unknown": 1, **ident_counts}
        checked = [(a, *_anchor_hash(a)) for a in anchors[:_JD_MAX_ANCHORS]]
        if checked and not any(h for _, h, _ in checked):
            # Malformed links alone cannot confirm a detail or authorize a rating.
            invalid = {"fail": 1, "anchors_total": len(anchors), "invalid_hash": len(checked),
                       "truncated": len(anchors) - len(checked), **ident_counts}
            if permission_hint:
                return [], "detail_permission_denied", {**invalid, "detail_permission_denied": 1}
            if invalid["truncated"]:
                return [], "detail_partial", invalid
            return [], "detail_structure_unknown", {**invalid, "detail_structure_unknown": 1}
        rating_info = _parse_rating_info(detail)
        rating_probe, rating_votes = rating_info.get("score"), rating_info.get("votes")
        rating_counts = {
            "rating_saved": 0,
            "rating_schema_changed": 1 if rating_info.get("status") == "schema_changed" else 0,
            "rating_unknown_votes": 1 if (rating_probe is not None and rating_votes is None) else 0,
        }
        # A verified, readable detail page may contribute a rating; permission
        # hints and unknown structure never write, even if a number was parsed.
        if rating_probe is not None and not permission_hint:
            try:
                key = cand.get("code_key")
                if key:
                    repo.set_rating(key, rating_probe, rating_votes, url=cand["view_url"],
                                    detail_id=detail_id)
                    rating_counts["rating_saved"] = 1
            except Exception as exc:  # noqa: BLE001
                logger.warning("save rating failed: %s", exc)
        if not anchors:
            counts = {"empty": 1, "fail": 0, **rating_counts, **ident_counts}
            return [], "no_magnet", counts

        detail_title = detail.css_first("h2.title")
        full_title = html.unescape(detail_title.text(strip=True)) if detail_title else cand["title"]
        code = cand["code"]
        # Verified detail: only formatting normalization (space after the code token).
        if code and full_title.startswith(code) and len(full_title) > len(code) and not full_title[len(code)].isspace():
            full_title = f"{code} {full_title[len(code):]}"

        try:
            meta_fields = _parse_meta_fields(detail)
            samples = _parse_samples(detail)
        except Exception as exc:  # noqa: BLE001 - keep old source metadata and retry
            logger.warning("javdb detail metadata parse failed %s: %s", cand.get("code_key", ""), exc)
            return [], "parse_error", {
                "empty": 0, "fail": 1, "parse_error": 1, **ident_counts}
        genres = meta_fields["genres"]
        genres_present = bool(meta_fields["genres_present"])
        maker = meta_fields["maker"]
        maker_present = bool(meta_fields["maker_present"])
        release_ts = _date_ts_or_none(cand["date_text"])
        counts = {"parsed": 0, "out_of_range": 0, "unknown_size": 0, "unknown_time": 0,
                  "invalid_hash": 0, "anchors_total": len(anchors), "duplicate": 0,
                  "quality_unknown": 0, "quality_conflict": 0, "size_conflict": 0,
                  "time_conflict": 0, "time_trusted": 0, "duplicate_conflict": 0,
                  "truncated": max(0, len(anchors) - _JD_MAX_ANCHORS), **ident_counts}
        items: list[dict[str, Any]] = []
        by_hash: dict[str, int] = {}

        def _node_hashes(node: Any) -> set[str]:
            found: set[str] = set()
            try:
                anchors_in = node.css(_JD_MAGNET_ANCHOR)
            except Exception:  # noqa: BLE001
                anchors_in = []
            for a in anchors_in:
                hh, _h = _anchor_hash(a)
                if hh:
                    found.add(hh)
            return found

        # Enumerate a bounded metadata window (200 anchors), then keep at most 40
        # submissions prioritized so bad/out-of-range rows cannot hide a valid 41st.
        for anchor, infohash, href in checked:
            if not infohash:
                counts["invalid_hash"] += 1
                continue
            # Assert a UNIQUE-hash container: bind size/tags/time only to an ancestor
            # whose magnet anchors all resolve to this same infohash. If a broad row
            # mixes sibling hashes, fall back to the tightest unique ancestor and
            # leave evidence unknown instead of borrowing another version's data.
            row_node = anchor.parent if anchor.parent is not None else anchor
            cur = anchor.parent
            best = None
            for _depth in range(6):
                if cur is None:
                    break
                classes = (cur.attributes.get("class") or "").split()
                has_tag = cur.css_first("span.tag") is not None
                has_size = bool(cur.attributes.get("data-size")) or cur.css_first(".size, span.size") is not None
                evidence_here = has_tag or has_size or "item" in classes
                unique_here = not (_node_hashes(cur) - {infohash})
                if evidence_here and unique_here:
                    best = cur
                if "item" in classes:
                    break
                if "magnet-name" in classes:
                    parent_cls = (cur.parent.attributes.get("class") or "").split() if cur.parent is not None else []
                    if "item" not in parent_cls:
                        break
                cur = cur.parent
            if best is not None:
                row_node = best
            else:
                node = anchor.parent
                while node is not None and (_node_hashes(node) - {infohash}):
                    node = node.parent
                row_node = node if node is not None else anchor
            size_raw = ""
            size_from_attr = False
            if row_node is not None:
                size_raw = row_node.attributes.get("data-size") or ""
                size_from_attr = bool(size_raw)
                if not size_raw:
                    size_attr = row_node.css_first("[data-size]")
                    if size_attr is not None:
                        size_raw = size_attr.attributes.get("data-size") or ""
                        size_from_attr = bool(size_raw)
                if not size_raw:
                    size_node = row_node.css_first(".size, span.size")
                    if size_node is not None:
                        size_raw = size_node.text(strip=True)
            if not size_raw:
                # Some layouts put the size in the magnet-name meta line of this row.
                meta = row_node.css_first(".meta, span.meta") if row_node is not None else None
                size_raw = meta.text(strip=True) if meta is not None else ""
            size_bytes = _parse_size(size_raw, bare_mb=size_from_attr)
            version_tags = [
                t.text(strip=True) for t in row_node.css("span.tag") if t.text(strip=True)
            ] if row_node is not None else []
            tags_observed = bool(genres_present or version_tags)
            item_tags = (
                list(dict.fromkeys(version_tags + genres)) if tags_observed else None
            )
            anchor_label = html.unescape(anchor.text(strip=True)) if anchor is not None else ""
            time_raw = _row_time(row_node) if row_node is not None else ""
            t_post, t_prec, t_source = _parse_abs_time(time_raw)

            if infohash in by_hash:
                counts["duplicate"] += 1
                ex = items[by_hash[infohash]]
                merged_conflict = False
                if size_bytes > 0:
                    if int(ex.get("size_bytes") or 0) <= 0:
                        ex["size_bytes"] = size_bytes
                        ex["size_raw"] = size_raw[:120]
                    elif int(ex["size_bytes"]) != size_bytes:
                        ex["size_conflict"] = 1
                        counts["size_conflict"] += 1
                        merged_conflict = True
                old_tags = list(ex.get("version_tags") or [])
                if version_tags:
                    if old_tags and set(old_tags) != set(version_tags):
                        ex["quality_conflict"] = 1
                        counts["quality_conflict"] += 1
                        merged_conflict = True
                        ex["version_tags"] = list(dict.fromkeys(old_tags + version_tags))
                    elif not old_tags:
                        ex["version_tags"] = version_tags
                old_raw = str(ex.get("version_title_raw") or "")
                if anchor_label:
                    if old_raw and old_raw.strip().lower() != anchor_label.strip().lower():
                        ex["quality_conflict"] = 1
                        counts["quality_conflict"] += 1
                        merged_conflict = True
                    elif not old_raw:
                        ex["version_title_raw"] = anchor_label[:300]
                if t_post is not None:
                    old_t = int(ex.get("torrent_posted_at") or ex.get("source_published_at") or 0)
                    old_trusted = old_t > 0 and str(ex.get("time_kind") or "") == "source_published"
                    old_conflict = int(ex.get("time_conflict") or 0)
                    old_time_raw = str(ex.get("time_raw") or "")
                    ranked = {"day": 1, "hour": 2, "minute": 3, "second": 4}
                    if old_trusted:
                        if repo.time_compatible(
                            old_t, str(ex.get("time_precision") or "unknown"),
                            str(ex.get("time_source") or "unknown"), t_post, t_prec, t_source,
                        ):
                            if old_conflict:
                                # A compatible refinement after a conflict may refine
                                # the instant, but must keep every counter-evidence raw.
                                ex["time_raw"] = repo._combine_time_raw(old_time_raw, time_raw)
                            if ranked.get(t_prec, 0) > ranked.get(str(ex.get("time_precision") or ""), 0):
                                ex["torrent_posted_at"] = t_post
                                ex["source_published_at"] = t_post
                                ex["time_precision"] = t_prec
                                ex["time_source"] = t_source
                                if not old_conflict:
                                    ex["time_raw"] = time_raw[:120]
                        else:
                            ex["time_conflict"] = 1
                            counts["time_conflict"] += 1
                            merged_conflict = True
                            ex["time_raw"] = repo._combine_time_raw(old_time_raw, time_raw)
                    else:
                        ex["torrent_posted_at"] = t_post
                        ex["source_published_at"] = t_post
                        ex["time_kind"] = "source_published"
                        ex["time_precision"] = t_prec
                        ex["time_source"] = t_source
                        ex["time_raw"] = time_raw[:120]
                if merged_conflict:
                    counts["duplicate_conflict"] += 1
                q_merged = evidence.compute_quality(
                    str(ex.get("version_title_raw") or ""),
                    " ".join(ex.get("version_tags") or []),
                )
                if int(ex.get("quality_conflict") or 0) and not q_merged["conflict"]:
                    q_merged = dict(q_merged)
                    q_merged["conflict"] = True
                    q_merged["tier"] = 0
                    q_merged["confidence"] = "conflict"
                    q_merged["label"] = "清晰度证据冲突（同 hash 多条记录不一致）"
                ex["quality_evidence"] = evidence.dumps(q_merged)
                ex["quality_conflict"] = 1 if (q_merged["conflict"] or int(ex.get("quality_conflict") or 0)) else 0
                continue

            if t_post is None:
                counts["unknown_time"] += 1
            if size_bytes <= 0:
                counts["unknown_size"] += 1
            elif not (1 * 1024**3 <= size_bytes < 10 * 1024**3):
                counts["out_of_range"] += 1
            counts["parsed"] += 1
            version_title = full_title
            if anchor_label and anchor_label.lower() not in full_title.lower():
                version_title = f"{full_title} [{anchor_label[:80]}]"
            q = evidence.compute_quality(anchor_label[:300], " ".join(version_tags))
            if int(q.get("tier") or 0) <= 0 and not q.get("conflict"):
                counts["quality_unknown"] += 1
            item = {
                "infohash": infohash,
                "title": version_title,
                "view_url": cand["view_url"],
                "torrent_url": None,
                "magnet": href,
                "category_id": scope,
                "category_name": JD_SCOPE_LABEL.get(scope, "JavDB"),
                "tags": item_tags,
                "version_tags": version_tags,
                "version_title_raw": anchor_label[:300],
                "quality_evidence": evidence.dumps(q),
                "quality_conflict": 1 if q["conflict"] else 0,
                "size_conflict": 0,
                "time_conflict": 0,
                "size_raw": size_raw[:120],
                "time_raw": time_raw[:120],
                "code": code,
                "code_key": cand.get("code_key"),
                "maker": maker if maker_present else None,
                "samples": samples,
                "size_bytes": size_bytes,
                "seeders": 0,
                "leechers": 0,
                "completed": 0,
                "published_at": release_ts or 0,
                "site_release_at": release_ts,
                "torrent_posted_at": t_post,
                "source_published_at": t_post,
                "time_kind": "source_published" if t_post is not None else "first_seen",
                "time_precision": t_prec if t_post is not None else "second",
                "time_source": t_source if t_post is not None else "first_seen_proxy",
                "trusted": True,
                "remake": False,
                "desc_text": f'<p><img src="{cand["cover"]}" alt="{code}"></p>' if cand["cover"] else None,
                "site_rank": cand.get("site_rank"),
                "site_rank_at": cand.get("site_rank_at"),
                "detail_key": cand["detail_key"],
                "work_title": full_title,
            }
            by_hash[infohash] = len(items)
            items.append(item)
        if len(items) > _JD_MAX_SUBMIT:
            def _submit_rank(it: dict[str, Any]) -> tuple[int, int]:
                return _submit_rank_key(it)
            dropped = len(items) - _JD_MAX_SUBMIT
            items = sorted(items, key=_submit_rank, reverse=True)[:_JD_MAX_SUBMIT]
            counts["truncated"] += dropped
        counts["submitted"] = len(items)
        # 可信发布时间：明确给出且无冲突的版本；与未知/冲突分开统计。
        counts["time_trusted"] = sum(
            1 for it in items
            if str(it.get("time_kind") or "") == "source_published"
            and not int(it.get("time_conflict") or 0)
            and int(it.get("torrent_posted_at") or it.get("source_published_at") or 0) > 0
        )
        result = "stored" if items else ("all_out_of_range" if counts["parsed"] else "no_valid_versions")
        # A bounded window with more anchors than we parsed cannot prove the
        # whole work has no valid version; never advance pending as success.
        if not items and counts["truncated"] > 0:
            result = "detail_partial"
        return items, result, counts

    out: list[dict[str, Any]] = []
    stats.setdefault("_detail_success", [])
    for cand in plan:
        key = cand["detail_key"]
        state = states.get(key) or {}
        known = bool(state.get("last_attempt_at"))
        if known:
            stats["known_rechecks"] += 1
        fail_count = int(state.get("fail_count") or 0)
        auth_ctx = hashlib.sha1((cookie or "").encode("utf-8", "ignore")).hexdigest()[:12]
        cache_key = f"{key}|{scope}|{auth_ctx}"
        cached = _DETAIL_CACHE.get(cache_key)
        cache_hit = bool(cached and now - cached[0] <= _DETAIL_CACHE_TTL)
        if cache_hit and cached is not None and cached[2] in DETAIL_SUCCESS_RESULTS:
            _ts, cached_items, result, cached_counts = cached
            items = [{**it, "site_rank": cand.get("site_rank"),
                      "site_rank_at": cand.get("site_rank_at")} for it in cached_items]
            counts = dict(cached_counts)
            stats["detail_cache_hits"] = stats.get("detail_cache_hits", 0) + 1
        else:
            # Attempt is recorded separately from committed signal/next_check.
            stats["details_attempted"] += 1
            _state_write(key, code_key=cand["code_key"], last_attempt_at=now,
                         last_result="attempt", next_recheck_at=int(state.get("next_recheck_at") or 0),
                         fail_count=fail_count, cooldown_until=int(state.get("cooldown_until") or 0),
                         attempted_signal_key=cand.get("signal"), attempted_signal_at=now)
            if source_id:
                try:
                    with db.session() as conn:
                        conn.execute(
                            """UPDATE detail_pending SET last_attempt_at=?
                                WHERE source_id=? AND detail_key=?""",
                            (now, source_id, key),
                        )
                except Exception:  # noqa: BLE001
                    pass
            # Single-flight per source/auth/detail: a concurrent caller waits for
            # the first fetch instead of issuing a duplicate site request.
            lock = _DETAIL_LOCKS.setdefault(cache_key, asyncio.Lock())
            async with lock:
                cached2 = _DETAIL_CACHE.get(cache_key)
                if cached2 and now - cached2[0] <= _DETAIL_CACHE_TTL and cached2[2] in DETAIL_SUCCESS_RESULTS:
                    _ts, cached_items, result, cached_counts = cached2
                    items = [{**it, "site_rank": cand.get("site_rank"),
                              "site_rank_at": cand.get("site_rank_at")} for it in cached_items]
                    counts = dict(cached_counts)
                    cache_hit = True
                    stats["detail_cache_hits"] = stats.get("detail_cache_hits", 0) + 1
                else:
                    items, result, counts = await _detail(cand)
            if result in DETAIL_SUCCESS_RESULTS:
                _DETAIL_CACHE[cache_key] = (now, [dict(it) for it in items], result, dict(counts))
                if len(_DETAIL_CACHE) > _DETAIL_CACHE_MAX:
                    oldest = sorted(_DETAIL_CACHE.items(), key=lambda kv: kv[1][0])[:len(_DETAIL_CACHE) - _DETAIL_CACHE_MAX]
                    for k, _v in oldest:
                        _DETAIL_CACHE.pop(k, None)
        stats["magnets_parsed"] += counts.get("parsed", 0)
        stats["out_of_range"] += counts.get("out_of_range", 0)
        stats["unknown_size"] += counts.get("unknown_size", 0)
        stats["unknown_time"] += counts.get("unknown_time", 0)
        stats["invalid_hash"] += counts.get("invalid_hash", 0)
        stats["anchors_total"] += counts.get("anchors_total", 0)
        stats["anchors_invalid"] += counts.get("invalid_hash", 0)
        stats["anchors_duplicate"] += counts.get("duplicate", 0)
        stats["anchors_truncated"] += counts.get("truncated", 0)
        stats["anchors_submitted"] += counts.get("submitted", 0)
        stats["quality_unknown"] += counts.get("quality_unknown", 0)
        stats["quality_conflict"] += counts.get("quality_conflict", 0)
        stats["size_conflict"] += counts.get("size_conflict", 0)
        stats["time_conflict"] += counts.get("time_conflict", 0)
        stats["time_trusted"] += counts.get("time_trusted", 0)
        stats["duplicate_conflict"] += counts.get("duplicate_conflict", 0)
        stats["detail_structure_unknown"] += counts.get("detail_structure_unknown", 0)
        stats["detail_permission_denied"] += counts.get("detail_permission_denied", 0)
        stats["identity_matched"] += counts.get("identity_matched", 0)
        stats["identity_mismatched"] += counts.get("identity_mismatched", 0)
        stats["identity_unreadable"] += counts.get("identity_unreadable", 0)
        stats["identity_evidence_panel_label"] += counts.get("identity_evidence_panel_label", 0)
        stats["identity_evidence_title_prefix"] += counts.get("identity_evidence_title_prefix", 0)
        stats["identity_evidence_canonical"] += counts.get("identity_evidence_canonical", 0)
        stats["identity_evidence_structured_attribute"] += counts.get("identity_evidence_structured_attribute", 0)
        stats["rating_saved"] += counts.get("rating_saved", 0)
        stats["rating_schema_changed"] += counts.get("rating_schema_changed", 0)
        stats["rating_unknown_votes"] += counts.get("rating_unknown_votes", 0)
        if result not in DETAIL_SUCCESS_RESULTS:
            fail_count += 1
            backoff = min(6 * 3600, 300 * (2 ** min(fail_count - 1, 6)))
            stats["details_failed"] += 1
            if known:
                stats["known_recheck_failed"] += 1
            cr.add_reason(stats, result if result in cr.REASONS else "unknown_result", 1)
            _state_write(key, code_key=cand["code_key"], last_attempt_at=now, last_result=result,
                         next_recheck_at=now + backoff, fail_count=fail_count,
                         cooldown_until=now + backoff)
            if result in cr.BLOCKING_REASONS:
                stats["stopped_early"] += 1
                stats["stop_reason"] = result
                stats["stop_stage"] = "detail"
                stats["_stop_retry_after"] = int(counts.get("_retry_after") or 0)
                break
            continue
        if not items:
            stats["details_empty"] += 1
        else:
            stats["details_success"] += 1
        if known:
            stats["known_recheck_success"] += 1
        # Success is only committed after the items are persisted (feed calls
        # javdb_commit_success). A failed DB commit must not look like a fresh scrape.
        if result not in DETAIL_SUCCESS_RESULTS:
            continue
        stats["_detail_success"].append({
            "detail_key": key, "code_key": cand["code_key"], "result": result, "ttl": ttl,
            "signal": str(cand.get("signal") or ""), "signal_at": now,
            "cache_hit": bool(cache_hit), "attempted_at": now,
        })
        out.extend(items)
    stats["details_unattempted"] = max(0, int(stats.get("details_planned") or 0)
                                       - int(stats.get("details_attempted") or 0)
                                       - int(stats.get("detail_cache_hits") or 0))
    if source_id:
        try:
            with db.session() as conn:
                stats.update(_pending_stats_conn(conn, source_id, now))
        except Exception:  # noqa: BLE001
            pass

    return out


def javdb_commit_success(source_id: int | None, entries: list[dict[str, Any]],
                          now: int | None = None, details: dict[str, int] | None = None) -> int:
    """Commit detail_state success + pending removal in the caller's transaction.

    Must run inside the same db.atomic() as item persistence; exceptions are
    intentionally NOT swallowed so a failed commit cannot look like success.
    A cache hit has no new attempt row, so the upsert creates the state row and
    commits the current list signal directly.
    """
    if not source_id or not entries:
        return 0
    at = int(now or time.time())
    committed = outqueued = missing = 0
    with db.session() as conn:
        for e in entries:
            key = str(e.get("detail_key") or "")
            if not key:
                continue
            ttl = int(e.get("ttl") or 86400)
            result = str(e.get("result") or "")
            # Fail closed: an unknown/mismatched result must never delete pending
            # or advance last_success_at.
            if result not in DETAIL_SUCCESS_RESULTS:
                continue
            sig = str(e.get("signal") or "")[:240]
            sig_at = int(e.get("signal_at") or at)
            attempted_at = int(e.get("attempted_at") or at)
            code_key = e.get("code_key")
            cache_hit = bool(e.get("cache_hit"))
            if cache_hit:
                conn.execute(
                    """INSERT INTO detail_state(source_id, detail_key, code_key,
                           last_attempt_at, last_success_at, next_recheck_at, last_result,
                           fail_count, cooldown_until, signal_key, signal_at,
                           attempted_signal_key, attempted_signal_at)
                       VALUES(?,?,?,NULL,?,?,?,0,0,?,?,NULL,NULL)
                       ON CONFLICT(source_id, detail_key) DO UPDATE SET
                           last_success_at=excluded.last_success_at,
                           next_recheck_at=excluded.next_recheck_at,
                           last_result=excluded.last_result,
                           fail_count=0, cooldown_until=0,
                           signal_key=excluded.signal_key, signal_at=excluded.signal_at""",
                    (int(source_id), key, code_key, at, at + ttl, result, sig, sig_at),
                )
            else:
                conn.execute(
                    """INSERT INTO detail_state(source_id, detail_key, code_key,
                           last_attempt_at, last_success_at, next_recheck_at, last_result,
                           fail_count, cooldown_until, signal_key, signal_at,
                           attempted_signal_key, attempted_signal_at)
                       VALUES(?,?,?,?,?,?,?,0,0,?,?,?,?)
                       ON CONFLICT(source_id, detail_key) DO UPDATE SET
                           last_success_at=excluded.last_success_at,
                           next_recheck_at=excluded.next_recheck_at,
                           last_result=excluded.last_result,
                           fail_count=0, cooldown_until=0,
                           signal_key=COALESCE(detail_state.attempted_signal_key, excluded.signal_key, detail_state.signal_key),
                           signal_at=COALESCE(detail_state.attempted_signal_at, excluded.signal_at, detail_state.signal_at),
                           last_attempt_at=COALESCE(detail_state.last_attempt_at, excluded.last_attempt_at)""",
                    (int(source_id), key, code_key, attempted_at, at, at + ttl, result,
                     sig, sig_at, sig or None, sig_at),
                )
            committed += 1
            cur = conn.execute(
                "DELETE FROM detail_pending WHERE source_id=? AND detail_key=?",
                (int(source_id), key),
            )
            removed = cur.rowcount or 0
            outqueued += removed
            if not removed:
                missing += 1
    if details is not None:
        details["detail_committed"] = committed
        details["detail_outqueued"] = outqueued
        details["detail_missing"] = missing
    return committed


def javdb_commit_failed(source_id: int | None, entries: list[dict[str, Any]], now: int | None = None) -> int:
    """DB persistence failed after a successful scrape: retry soon, never wait full TTL."""
    if not source_id or not entries:
        return 0
    at = int(now or time.time())
    try:
        with db.session() as conn:
            conn.executemany(
                """UPDATE detail_state SET next_recheck_at=?, cooldown_until=?,
                       last_result='persist_failed', fail_count=COALESCE(fail_count,0)+1
                   WHERE source_id=? AND detail_key=?""",
                [(at + 300, at + 300, int(source_id), str(e.get("detail_key") or "")) for e in entries],
            )
        return len(entries)
    except Exception as exc:  # noqa: BLE001
        logger.warning("detail_state failure commit failed: %s", exc)
        return 0

def _year_of(text: str) -> int:
    """从 `2026-10-06` / `10/07/2026` 这类列表日期里取年份，取不到返回 0。"""
    match = re.match(r"\s*(\d{4})[-/]", text or "") or re.search(r"[-/](\d{4})\s*$", text or "")
    return int(match.group(1)) if match else 0


def _date_ts_or_none(text: str) -> int | None:
    """Date-only work release date -> UTC seconds at 00:00 Asia/Shanghai.
    Never depends on the host timezone; parse failure stays None (unknown)."""
    part = (text or "").strip()[:10]
    if not part:
        return None
    from datetime import datetime
    from zoneinfo import ZoneInfo

    for fmt in ("%Y-%m-%d", "%m/%d/%Y", "%Y/%m/%d"):
        try:
            dt = datetime.strptime(part, fmt).replace(tzinfo=ZoneInfo("Asia/Shanghai"))
            return int(dt.timestamp())
        except ValueError:
            continue
    return None


def _date_to_ts(text: str) -> int:
    """`2026-10-06` → UTC 秒（按 JST/上海所在的东八区当天 0 点算，足够排序用）。"""
    return _date_ts_or_none(text) or int(time.time())

async def search_cover(code: str) -> str | None:
    """按番号在 JavDB 搜索页找第一张封面（只读搜索页，不进详情）。

    用于补抓「DMM 没有、描述里也没有图」的番号（FC2、素人系列大多属于这类）。
    搜索结果第一屏就有 ``div.item div.cover img``，一次请求就够，节奏按
    ``_JD_LIST_DELAY`` 走——JavDB 对高频抓取会 ban 账号。
    """
    code = (code or "").strip()
    if not code:
        return None
    url = f"{_JD_BASE}/search?q={quote(code)}&f=all"
    from . import javdb_auth  # 延迟导入：javdb_auth → sources → sites 会绕回来

    headers = dict(_JD_HEADERS)
    cookie = javdb_auth.stored_cookie()
    if cookie:
        # 没 Cookie 的搜索页 403；正式源的 Cookie 是带 Cloudflare 放行的那一份
        headers["Cookie"] = cookie
    try:
        # 搜索补图是「一条一条慢慢补」的后台活，别跟列表抓取共用 2s 节奏：
        # 2026-11-25 批量补封面时把账号刷进了临时停用，恢复要 24h。
        body, _ctype, _final = await net.get(url, delay=max(5.0, _JD_LIST_DELAY), headers=headers)
    except Exception:  # noqa: BLE001 - 单条失败不能拖垮整批补抓
        return None
    tree = HTMLParser(body)
    want = code.upper().replace("_", "-")
    for item in tree.css("div.item"):
        title_node = item.css_first("div.video-title")
        if title_node is None:
            continue
        if want not in title_node.text().upper().replace("_", "-"):
            continue
        img = item.css_first("div.cover img") or item.css_first("img")
        src = (img.attributes.get("src") or "") if img is not None else ""
        if src.startswith("//"):
            return "https:" + src
        if src.startswith("http"):
            return src
    return None
