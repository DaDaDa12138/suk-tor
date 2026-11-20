"""极小号的 DeepL「oneshot」代理，给 Suk 自己做翻译出口。

为什么需要它：Suk 直连 ``oneshot-free.www.deepl.com`` 也能用，但把这条链路
收进一个本机容器之后——

* 只有一个出口，几个实例可以共用（远端同时跑 dev / prod 时不用各发一份）；
* 自带 LRU 缓存，同一条标题不会重复打到上游；
* 并发与重试集中在这一层，上游 429 时由它退避，Suk 那边只看到一次慢请求。

注意：它**不产生**译文，仍然转发给 DeepL；DeepL 挂了它一样翻译不了。

对外协议刻意做成和 DLX / DeepLX-Serverless 一致：
``POST /translate {"text": str|list, "target_lang": "zh-Hans"}``
→ ``{"code": 200, "data": [str, ...], "method": "oneshot-proxy"}``
所以 Suk 的 ``translate.provider=deeplx`` + ``endpoint=http://oneshot:6119`` 就能用。
"""

from __future__ import annotations

import asyncio
import logging
import os
import time
from collections import OrderedDict
from typing import Any

import httpx
from fastapi import FastAPI
from fastapi.responses import JSONResponse

logger = logging.getLogger("oneshot-proxy")
logging.basicConfig(level=os.environ.get("LOG_LEVEL", "INFO"))

UPSTREAM = os.environ.get("ONESHOT_UPSTREAM", "https://oneshot-free.www.deepl.com/v1/translate")
TIMEOUT = float(os.environ.get("ONESHOT_TIMEOUT", "20"))
MAX_TOTAL_CHARS = int(os.environ.get("ONESHOT_MAX_CHARS", "3000"))
MAX_TEXT_CHARS = int(os.environ.get("ONESHOT_MAX_TEXT_CHARS", "1500"))
RETRIES = int(os.environ.get("ONESHOT_RETRIES", "2"))
CACHE_SIZE = int(os.environ.get("ONESHOT_CACHE", "5000"))
CONCURRENCY = int(os.environ.get("ONESHOT_CONCURRENCY", "2"))

app = FastAPI(title="suk oneshot proxy", docs_url=None, redoc_url=None)

_cache: "OrderedDict[tuple[str, str], str]" = OrderedDict()
_sem = asyncio.Semaphore(max(1, CONCURRENCY))
_client: httpx.AsyncClient | None = None
_stats: dict[str, Any] = {
    "requests": 0,
    "upstream_calls": 0,
    "cache_hits": 0,
    "errors": 0,
    "last_error": "",
    "last_at": 0,
    "started": int(time.time()),
}


class UpstreamError(Exception):
    def __init__(self, message: str, *, status: int = 0, retry_after: float = 0.0) -> None:
        super().__init__(message)
        self.status = status
        self.retry_after = retry_after


def _client_get() -> httpx.AsyncClient:
    global _client
    if _client is None:
        _client = httpx.AsyncClient(
            timeout=TIMEOUT,
            headers={
                "Authorization": "None",
                "Content-Type": "application/json",
                "Accept": "*/*",
                "User-Agent": "suk-oneshot-proxy/1.0",
            },
        )
    return _client


def _cache_get(text: str, target: str) -> str | None:
    key = (text, target)
    if key in _cache:
        _cache.move_to_end(key)
        _stats["cache_hits"] += 1
        return _cache[key]
    return None


def _cache_put(text: str, target: str, value: str) -> None:
    if not value:
        return
    _cache[(text, target)] = value
    _cache.move_to_end((text, target))
    while len(_cache) > CACHE_SIZE:
        _cache.popitem(last=False)


def _groups(texts: list[str]) -> list[list[str]]:
    out: list[list[str]] = []
    current: list[str] = []
    size = 0
    for text in texts:
        cost = len(text) + 8
        if current and size + cost > MAX_TOTAL_CHARS:
            out.append(current)
            current, size = [], 0
        current.append(text)
        size += cost
    if current:
        out.append(current)
    return out


async def _post(group: list[str], target: str) -> list[str]:
    last: Exception | None = None
    for attempt in range(RETRIES + 1):
        try:
            async with _sem:
                _stats["upstream_calls"] += 1
                resp = await _client_get().post(
                    UPSTREAM, json={"text": group, "target_lang": target}
                )
            if resp.status_code == 429:
                raise UpstreamError("上游限流（429）", status=429)
            if resp.status_code >= 400:
                raise UpstreamError(f"上游返回 {resp.status_code}：{resp.text[:160]}", status=resp.status_code)
            data = resp.json()
            rows = data.get("translations") if isinstance(data, dict) else None
            if not isinstance(rows, list) or len(rows) != len(group):
                raise UpstreamError(f"上游返回格式不对：{str(data)[:160]}")
            return [str((row or {}).get("text") or "") for row in rows]
        except (httpx.HTTPError, ValueError, UpstreamError) as exc:
            last = exc
            status = getattr(exc, "status", 0)
            if status in (429, 503) or status >= 500 or isinstance(exc, httpx.HTTPError):
                if attempt < RETRIES:
                    await asyncio.sleep(0.6 * (attempt + 1))
                    continue
            break
    assert last is not None
    raise last


@app.post("/translate")
async def translate(payload: dict[str, Any]) -> JSONResponse:
    _stats["requests"] += 1
    raw = payload.get("text")
    if isinstance(raw, str):
        texts = [raw]
    elif isinstance(raw, list):
        texts = [str(x) for x in raw]
    else:
        return JSONResponse(status_code=400, content={"code": 400, "message": "text 必须是字符串或字符串数组"})
    target = str(payload.get("target_lang") or "zh-Hans")
    texts = [t[:MAX_TEXT_CHARS] for t in texts]

    out: list[str | None] = [_cache_get(t, target) for t in texts]
    missing = [t for t, hit in zip(texts, out) if hit is None]
    if missing:
        try:
            for group in _groups(list(dict.fromkeys(missing))):
                try:
                    got = await _post(group, target)
                except UpstreamError as exc:
                    _stats["errors"] += 1
                    _stats["last_error"] = str(exc)
                    _stats["last_at"] = int(time.time())
                    return JSONResponse(
                        status_code=exc.status if exc.status in (429, 503) else 502,
                        content={"code": exc.status or 502, "message": str(exc)},
                    )
                for source, value in zip(group, got):
                    _cache_put(source, target, value)
        except Exception as exc:  # noqa: BLE001
            _stats["errors"] += 1
            _stats["last_error"] = str(exc)
            _stats["last_at"] = int(time.time())
            return JSONResponse(status_code=502, content={"code": 502, "message": str(exc)})
        out = [_cache_get(t, target) for t in texts]

    data = [value if value is not None else "" for value in out]
    _stats["last_at"] = int(time.time())
    return JSONResponse(content={"code": 200, "data": data, "method": "oneshot-proxy", "target_lang": target})


@app.get("/health")
async def health() -> dict[str, Any]:
    return {
        "ok": True,
        "upstream": UPSTREAM,
        "cached": len(_cache),
        "concurrency": CONCURRENCY,
        **_stats,
    }
