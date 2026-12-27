"""JavDB 观众评分：把「番号 → 4.53 分 / 620 人评价」抓进 `code_ratings`。

两条入口，成本差很多：

1. **免费**：抓 JavDB 详情页时顺带解析（`sites._detail` / `sites.backfill_meta`），
   页面本来就要下载，评分只是同一棵树上的另一个节点，零额外请求。
2. **补抓**（本模块）：番号在库里、但详情页从没抓过（多半是 nyaa 先收录的片）。
   这时要 `/search?q=CODE&f=all` 先换出 `/v/xxxx` 再进详情页，一个番号两次请求。

第 2 条路要克制：实测搜索端点连打五次左右就返回 **403**（同一时刻详情页还是 200），
所以这里串行、限速（默认 4 秒/请求）、带指数退避与每日预算。宁可一周慢慢补完，
也不要把出口 IP 打进黑名单——那会连累列表页抓取，得不偿失。

不会用登录 Cookie：库里那份 `javdb.cookie_enc` 已经过期，带上它反而会被 302 到
`/login`（页面 33 KB、没有磁力块）；匿名访问**有码**条目是够用的。无码 / FC2 的详情页
匿名会直接跳登录页 —— 那种记成 ``login`` 状态，不再重试，配好 JavDB 账号后删掉记录即可重来。
"""

from __future__ import annotations

import asyncio
import logging
import random
import threading
import re
import time
from typing import Any
from urllib.parse import quote, urlparse

import httpx
from selectolax.lexbor import LexborHTMLParser as HTMLParser

from . import collect_reasons as cr, config, net, proxy_pool, repo, settings_store
from .numbering import normalize_query, parse_code
from .sites import _JD_BASE, _JD_HEADERS, _parse_rating_info, _detail_identity

logger = logging.getLogger("app.ratings")

#: 被搜索端点挡下来之后最多退避到多久（秒）
SEARCH_FAIL_LIMIT = 4
MAX_BACKOFF = 6 * 3600
#: 搜索结果里最多翻几条详情页去核对番号（第一条经常是「合集」，不是目标）
MAX_CANDIDATES = 3
#: 单次请求的网络超时
TIMEOUT = 30.0


class Blocked(Exception):
    """搜索/详情被限流（403/429）。

    ``search=True`` 表示撞的是 ``/search``：详情页还能用，所以只要还有「已知链接」的
    番号可抓，就不该让一次搜索限流把整轮停下来。``search=False`` 才是真该全局退避的情况。
    """

    def __init__(self, message: str = "", *, search: bool = False, retry_after: int = 0) -> None:
        super().__init__(message)
        self.search = search
        self.retry_after = max(0, int(retry_after or 0))


class BudgetExhausted(RuntimeError):
    """今日评分请求预算已用完（手动与批量共用同一预算）。"""


_BUDGET_LOCK = threading.Lock()


def _setting(key: str, default: Any = None) -> Any:
    value = settings_store.get(key, default)
    return default if value is None else value


def _delay() -> float:
    """请求间隔（秒）+ 一点抖动：固定节奏比随机节奏更容易被风控认出来。"""
    base = max(2.0, float(_setting("rating.delay_ms", 4000)) / 1000)
    return base + random.uniform(0.2, 1.2)


def _today() -> int:
    return int(time.time()) // 86400


def _budget_left() -> int:
    budget = int(_setting("rating.daily_budget", 600) or 0)
    if budget <= 0:
        return 0
    used = int(_setting("rating.used_today", 0) or 0) if int(_setting("rating.used_day", 0) or 0) == _today() else 0
    return max(0, budget - used)


def _reserve_budget(count: int = 1) -> None:
    """Atomically reserve request budget BEFORE sending the HTTP request.

    Manual single-code fetches and background batches share this same counter,
    so concurrent lanes can never overspend or race past the daily cap.
    """
    with _BUDGET_LOCK:
        budget = int(_setting("rating.daily_budget", 600) or 0)
        if budget <= 0:
            raise BudgetExhausted("今日评分请求预算为 0")
        day = _today()
        used = int(_setting("rating.used_today", 0) or 0) if int(_setting("rating.used_day", 0) or 0) == day else 0
        if used >= budget:
            raise BudgetExhausted("今日评分预算已用完")
        settings_store.set_many({"rating.used_day": day, "rating.used_today": used + count})


def _backoff_until() -> int:
    return int(_setting("rating.backoff_until", 0) or 0)


def _block_state(now: int | None = None) -> dict[str, Any] | None:
    """Combined rating backoff + JavDB site gate; effective wait is the longer one."""
    at = int(time.time() if now is None else now)
    gate = cr.get_gate("javdb", at)
    gate_until = int(gate["until"]) if gate else 0
    backoff_until = _backoff_until()
    until = max(gate_until, backoff_until)
    if until <= at:
        return None
    return {
        "reason": "gate" if gate_until >= backoff_until else "backoff",
        "remaining": until - at,
        "until": until,
        "gate": gate,
    }


def blocked_remaining(now: int | None = None) -> int:
    """Remaining seconds until both rating backoff and JavDB site gate clear."""
    state = _block_state(now)
    return int(state["remaining"]) if state else 0


def _set_backoff(hits: int) -> int:
    """第 n 次撞墙：120 * 2^(n-1) 秒，最长 6 小时。"""
    until = int(time.time()) + min(MAX_BACKOFF, 120 * (2 ** max(0, min(6, hits - 1))))
    settings_store.set_many({"rating.backoff_until": until, "rating.backoff_hits": hits})
    logger.warning("javdb rate limited, backing off %ds (hit #%d)", until - int(time.time()), hits)
    return until


def format_code(code_key: str) -> str:
    """库里的 key 是连写的（`REAL906` / `FC24920518`），站点上带分隔符。

    `REAL906` → `REAL-906`；`FC24920518` → `FC2-PPV-4920518`（FC2 在 JavDB 上按
    PPV 编号收录，`FC2-4920518` 这种写法搜不到）。
    """
    key = (code_key or "").strip().upper()
    if not key:
        return ""
    fc2 = re.fullmatch(r"FC2(\d{6,8})", key)
    if fc2:
        return f"FC2-PPV-{fc2.group(1)}"
    m = re.fullmatch(r"([0-9]*[A-Z]+)(\d+)", key)
    if m:
        return f"{m.group(1)}-{m.group(2)}"
    return key


def _is_trusted_javdb_response(exc: BaseException) -> bool:
    """True only when the actual HTTP response URL is on a JavDB host."""
    response = getattr(exc, "response", None)
    raw_url = getattr(response, "url", None)
    if not raw_url:
        request = getattr(response, "request", None)
        raw_url = getattr(request, "url", None)
    try:
        parsed = urlparse(str(raw_url or ""))
        host = (parsed.hostname or "").rstrip(".").lower()
    except Exception:  # noqa: BLE001
        return False
    if parsed.scheme not in ("http", "https"):
        return False
    return host == "javdb.com" or host.endswith(".javdb.com")


async def _get(url: str, *, proxy: str | None = None, slot: str | None = None) -> str:
    """带节奏的一次请求；403/429 抛 Blocked，其它错误也往上抛给调用方计数。

    ``proxy`` 非空就走代理槽位（同一条链路上的列表页请求不受影响）。
    """
    _reserve_budget(1)
    try:
        raw, _ctype, _final = await net.get(
            url, delay=_delay(), headers=dict(_JD_HEADERS), timeout=TIMEOUT,
            proxy=proxy, slot=slot,
            # 搜索绝不退回直连：本机出口早被 javdb 记过，退回去只是白挨一次 403
            direct_fallback=False,
        )
    except httpx.HTTPStatusError as exc:
        status = exc.response.status_code if exc.response is not None else 0
        if status in (401, 403, 429, 451):
            # Rating backoff stays global as before; only a trusted JavDB
            # response URL may write the shared JavDB site gate.
            _set_backoff(int(_setting("rating.backoff_hits", 0) or 0) + 1)
            if _is_trusted_javdb_response(exc):
                reason = "rate_limited" if status == 429 else "auth_fail"
                cr.set_gate("javdb", reason, retry_after=cr.retry_after_seconds(exc),
                            stage="metadata-rating")
            raise Blocked(str(status)) from exc
        raise
    return raw.decode("utf-8", errors="replace")


def _detail_code(tree: Any) -> str:
    """详情页「番號: MIGD-625」里的番号，用来防止「搜错片」。"""
    for block in tree.css("div.panel-block"):
        label = block.css_first("strong")
        if label is None or not label.text(strip=True).startswith("番號"):
            continue
        value = block.css_first("span.value")
        if value is not None:
            return value.text(strip=True)
    return ""


def _same_code(expected: str, found: str) -> bool:
    """Exact normalized identity only.

    No suffix/slug or omitted-prefix heuristics: a near match is another work
    (or an unverified page) and must not be used to write the rating.
    """
    if not expected or not found:
        return False
    want, got = normalize_query(expected), normalize_query(found)
    return bool(want and got and want == got)


async def _search_urls(code_key: str, *, proxy: str | None = None, slot: str | None = None) -> list[str]:
    """搜索结果里「标题确实以这个番号开头」的详情页链接。"""
    query = quote(format_code(code_key) or code_key)
    try:
        html = await _get(f"{_JD_BASE}/search?q={query}&f=all", proxy=proxy, slot=slot)
    except Blocked as exc:
        raise Blocked(str(exc), search=True) from exc
    tree = HTMLParser(html)
    wanted = (format_code(code_key) or code_key).upper()
    token_re = re.compile(r"^" + re.escape(wanted) + r"(?![A-Z0-9])")
    out: list[str] = []
    for box in tree.css("div.movie-list a.box"):
        href = (box.attributes.get("href") or "").strip()
        title = box.css_first("div.video-title")
        text = (title.text(strip=True) if title else "").upper().strip()
        if not href.startswith("/v/"):
            continue
        if token_re.match(text):
            out.append(f"{_JD_BASE}{href}")
        if len(out) >= MAX_CANDIDATES:
            break
    return out


async def fetch_one(code_key: str, url: str | None = None, *,
                     proxy: str | None = None, slot: str | None = None,
                     retries: int = 4) -> dict[str, Any]:
    """带换节点的单条抓取：被 403/429 挡住就换一个出口再试，最多 retries 次。

    搜索被限流时**尤其**要换节点：javdb 的搜索一个 IP 打一两次就 403，但
    `on_block` 换的是组里的节点（端口不变、出口 IP 变），换完就能继续搜。
    """
    state = _block_state()
    if state:
        raise Blocked(
            "site_gate" if state["reason"] == "gate" else "backoff",
            retry_after=int(state["remaining"]),
        )
    last: Exception | None = None
    for attempt in range(max(1, retries)):
        try:
            return await _fetch_once(code_key, url, proxy=proxy, slot=slot)
        except (httpx.TransportError, OSError) as exc:
            # 代理节点自己挂了：换一个节点再来，别拿同一出口硬撞
            last = exc
            if not slot or attempt + 1 >= retries:
                raise
            node = await proxy_pool.on_block(slot, code=0)
            if node:
                logger.info("代理不可用，换节点重试 %s（第 %d 次）：%s", code_key, attempt + 1, node)
                continue
            picked = proxy_pool.pick("javdb.com")
            if not picked:
                raise
            slot, proxy = picked
            logger.info("代理不可用，换槽位重试 %s（第 %d 次）：%s", code_key, attempt + 1, slot)
            continue
        except Blocked:
            # 403/429 是明确的限流信号：立即停手交给上层全局退避，不换代理重试。
            raise
    raise last if last else RuntimeError("fetch failed")


async def _fetch_once(code_key: str, url: str | None = None, *,
                      proxy: str | None = None, slot: str | None = None) -> dict[str, Any]:
    """抓一个番号。``url`` 给了就直接进详情页，否则先搜索换链接。

    返回 ``{"code_key", "status", "score", "votes", "url", "error"}``，
    同时把结果写进 `code_ratings`（ok / missing / error 三态）。
    """
    tried: list[str] = []
    candidates = [url] if url else []
    if not candidates:
        candidates = await _search_urls(code_key, proxy=proxy, slot=slot)
        if not candidates:
            repo.set_rating(code_key, None, None, status="missing", error="搜索没有匹配结果")
            return {"code_key": code_key, "status": "missing", "score": None,
                    "votes": None, "url": None, "error": "no match"}

    last_error = ""
    for candidate in candidates[:MAX_CANDIDATES]:
        tried.append(candidate)
        try:
            html = await _get(candidate, proxy=proxy, slot=slot)
        except Blocked:
            raise
        except (httpx.TransportError, OSError):
            # 代理节点/链路本身出问题：这不算「这个页面抓不到」，冒泡给 fetch_one 换节点
            raise
        except Exception as exc:  # noqa: BLE001
            last_error = f"{type(exc).__name__}: {exc}"[:200]
            continue
        tree = HTMLParser(html)
        # 登录页也有几个 div.panel-block，但里面既没有 strong 也没有 value；
        # 真正的详情页每一块都是「<strong>番號:</strong><span class="value">…」。
        # 所以判据是「有没有带 strong 标签的块」，而不是「有没有 panel-block」。
        if not any(b.css_first("strong") is not None for b in tree.css("div.panel-block")):
            # 整页没有一块「番號 / 評分」信息，基本就是被 302 到 /login 的登录页。
            # 这种条目（无码、FC2）匿名看不到，重试只会白烧预算，记成 login 停下。
            repo.set_rating(code_key, None, None, url=candidate, status="login",
                            error="需要登录：这一页匿名看不到",
                            detail_id=_detail_identity(candidate, code_key))
            return {"code_key": code_key, "status": "login", "score": None,
                    "votes": None, "url": candidate, "error": "需要登录"}
        found = _detail_code(tree)
        if not _same_code(code_key, found):
            last_error = f"番号不符：页面是 {found or '空'}"
            continue
        info = _parse_rating_info(tree)
        score, votes = info.get("score"), info.get("votes")
        detail_id = _detail_identity(candidate, code_key)
        if not score:
            if info.get("status") == "schema_changed":
                repo.set_rating(code_key, None, None, url=candidate, status="error",
                                error="评分结构变化或无法解析", detail_id=detail_id)
                return {"code_key": code_key, "status": "error", "score": None,
                        "votes": votes, "url": candidate, "error": "rating schema changed"}
            repo.set_rating(code_key, None, votes, url=candidate, status="missing",
                            error="页面没有评分", detail_id=detail_id)
            return {"code_key": code_key, "status": "missing", "score": None,
                    "votes": votes, "url": candidate, "error": "no score"}
        repo.set_rating(code_key, score, votes, url=candidate, detail_id=detail_id)
        return {"code_key": code_key, "status": "ok", "score": score,
                "votes": votes, "url": candidate, "error": ""}

    repo.set_rating(code_key, None, None, url=tried[-1] if tried else None,
                    status="error", error=last_error or "解析失败",
                    detail_id=_detail_identity(tried[-1], code_key) if tried else None)
    return {"code_key": code_key, "status": "error", "score": None, "votes": None,
            "url": tried[-1] if tried else None, "error": last_error}


async def backfill(limit: int | None = None) -> dict[str, Any]:
    """补一批。返回 ``{tried, ok, missing, error, blocked, reason, budget_left}``。

    ``blocked=True`` 表示撞上限流并已经写好退避；调用方（loop / 手动按钮）据此提示。
    """
    result: dict[str, Any] = {"tried": 0, "ok": 0, "missing": 0, "error": 0, "login": 0,
                              "blocked": False, "search_blocked": False,
                              "reason": "", "budget_left": 0}
    if not bool(_setting("rating.enabled", True)):
        result["reason"] = "评分抓取已关闭"
        return result
    now = int(time.time())
    block = _block_state(now)
    if block:
        result["blocked"] = True
        if block["reason"] == "gate":
            gate = block["gate"]
            result["reason"] = (
                f"同站访问限制冷却中（{gate['label']}），约 {block['remaining']} 秒后再试"
            )
        else:
            result["reason"] = f"被限流，{block['remaining']} 秒后再试"
        return result
    left = _budget_left()
    result["budget_left"] = left
    if left <= 0:
        result["reason"] = "今日预算已用完"
        return result

    batch = int(limit or _setting("rating.batch", 15) or 15)
    batch = max(1, min(batch, left, 200))
    ttl = int(_setting("rating.ttl_days", 30) or 0)
    error_ttl = int(_setting("rating.error_ttl_days", 30) or 0)
    # 先只挑「已经有详情页链接」的：一个番号 1 次请求，完全不碰 /search。
    # 搜索端点比详情页敏感得多（实测详情页 200 的同时 /search 已经在 403），
    # 所以只要有免搜索的活儿，就不去敲那个门。
    known = repo.codes_needing_rating(batch, ttl_days=ttl, error_ttl_days=error_ttl, only_known_url=True)
    rows = known or repo.codes_needing_rating(batch, ttl_days=ttl, error_ttl_days=error_ttl)
    if not rows:
        result["reason"] = "没有待抓的番号"
        return result

    hits = int(_setting("rating.backoff_hits", 0) or 0)

    # 代理池开着就多路并发：一个槽位就是一个独立出口 IP，被挡掉一条不连累其它条。
    # 关着就退回单路直连，行为和 22a 完全一致。
    lanes: list[tuple[str | None, str | None]] = [(None, None)]
    if proxy_pool.enabled():
        free = [row for row in proxy_pool.snapshot() if row["url"] and row["cooldown"] == 0]
        # 先把失败少、最近成功过的槽位排前面，别把烂出口放进 lanes
        free.sort(key=lambda row: (int(row.get("fails") or 0), -int(row.get("ok_at") or 0)))
        width = min(proxy_pool.parallel(), len(free))
        if width > 1:
            lanes = [(free[i]["slot"], free[i]["url"]) for i in range(width)]
    result["lanes"] = len(lanes)
    queue = [(row, lanes[i % len(lanes)]) for i, row in enumerate(rows)]

    async def one(item: tuple[dict, tuple[str | None, str | None]]) -> tuple[str, Any, str]:
        row, (slot, proxy) = item
        code_key = row["code_key"]
        try:
            data = await fetch_one(code_key, row.get("url"), proxy=proxy, slot=slot,
                                   retries=3 if slot else 1)
            return ("ok", data, code_key)
        except Blocked as exc:
            return ("blocked", exc, code_key)
        except BudgetExhausted as exc:
            return ("budget", exc, code_key)
        except Exception as exc:  # noqa: BLE001
            return ("error", exc, code_key)

    stop = False
    search_fails = 0
    width = len(lanes)
    for start in range(0, len(queue), width):
        if stop:
            break
        chunk = queue[start:start + width]
        outcomes = await asyncio.gather(*(one(item) for item in chunk))
        for kind, payload, code_key in outcomes:
            if kind == "blocked":
                result["blocked"] = True
                result["search_blocked"] = bool(getattr(payload, "search", False))
                result["reason"] = "评分来源限流或访问受限，已停止本轮"
                # _get already sets cooldown for real HTTP 403/429/451; keep the
                # invariant for injected/test clients that raise Blocked directly.
                if _backoff_until() <= int(time.time()):
                    _set_backoff(hits + 1)
                stop = True
                break
            if kind == "budget":
                result["reason"] = "今日预算已用完"
                stop = True
                break
            if kind == "error":
                logger.warning("rating fetch failed %s: %s", code_key, payload)
                repo.set_rating(code_key, None, None, status="error", error=str(payload)[:200])
                result["error"] += 1
                result["tried"] += 1
                continue
            hits = 0
            search_fails = 0
            result["tried"] += 1
            result[payload["status"]] = result.get(payload["status"], 0) + 1
        if stop:
            break
        if _budget_left() <= 0:
            result["reason"] = "今日预算已用完"
            break

    if hits == 0 and not result["blocked"] and _backoff_until():
        # 成功跑完一批就把退避清掉，别让一次历史限流永远挂着
        settings_store.set_many({"rating.backoff_until": 0, "rating.backoff_hits": 0})
    result["budget_left"] = _budget_left()
    logger.info("rating backfill: %s", {k: v for k, v in result.items() if k != "budget_left"})
    return result


async def loop(interval: int = 600) -> None:
    """后台循环：每 interval 秒补一批。任何异常都不能把循环打死。"""
    await asyncio.sleep(45)  # 启动时先让列表页/封面这些正事跑起来
    while True:
        try:
            if config.DB_PATH.exists():
                await backfill()
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001
            logger.warning("rating loop error: %s", exc)
        await asyncio.sleep(max(60, int(_setting("rating.interval_sec", interval) or interval)))


def status() -> dict[str, Any]:
    """给 /api/ratings 与设置面板用：统计 + 队列状态。"""
    stats = repo.rating_stats()
    stats.update({
        "enabled": bool(_setting("rating.enabled", True)),
        "interval_sec": int(_setting("rating.interval_sec", 600) or 600),
        "batch": int(_setting("rating.batch", 15) or 15),
        "delay_ms": int(_setting("rating.delay_ms", 4000) or 4000),
        "daily_budget": int(_setting("rating.daily_budget", 600) or 0),
        "ttl_days": int(_setting("rating.ttl_days", 30) or 0),
        "used_today": int(_setting("rating.used_today", 0) or 0)
        if int(_setting("rating.used_day", 0) or 0) == _today() else 0,
        "budget_left": _budget_left(),
        "backoff_until": _backoff_until(),
    })
    return stats
