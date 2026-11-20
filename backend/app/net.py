from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from typing import Any, AsyncIterator

import httpx

from . import config

_client: httpx.AsyncClient | None = None
_lock = asyncio.Lock()


async def client() -> httpx.AsyncClient:
    global _client
    if _client is None:
        async with _lock:
            if _client is None:
                _client = httpx.AsyncClient(
                    timeout=httpx.Timeout(config.HTTP_TIMEOUT, connect=8.0),
                    follow_redirects=True,
                    headers={
                        "User-Agent": config.USER_AGENT,
                        "Accept-Language": "en-US,en;q=0.8,ja;q=0.6",
                    },
                    limits=httpx.Limits(max_connections=8, max_keepalive_connections=4),
                )
    return _client


async def close() -> None:
    global _client
    if _client is not None:
        await _client.aclose()
        _client = None


class HostThrottle:
    """同一 host 上最多 N 个请求同时在飞，且相邻两次「起跑」至少间隔 delay 秒。

    早先是整段串行（拿锁 → 等间隔 → 请求 → 放锁），一张封面要两跳就是 2×delay；
    现在只约束「起跑节奏」，响应可以重叠，平均速率仍是 1 请求 / delay 秒，
    对站点并不更激进，但冷启动时间大约减半。
    """

    def __init__(self, concurrency: int = 2) -> None:
        self.concurrency = max(1, concurrency)
        self._sem: dict[tuple[str, int], asyncio.Semaphore] = {}
        self._last: dict[str, float] = {}
        self._start = asyncio.Lock()

    @asynccontextmanager
    async def slot(self, host: str, delay: float, concurrency: int | None = None) -> AsyncIterator[None]:
        size = max(1, int(concurrency or self.concurrency))
        sem = self._sem.setdefault((host, size), asyncio.Semaphore(size))
        await sem.acquire()
        try:
            loop = asyncio.get_running_loop()
            async with self._start:
                gap = delay - (loop.time() - self._last.get(host, 0.0))
                if gap > 0:
                    await asyncio.sleep(gap)
                self._last[host] = loop.time()
            yield
        finally:
            sem.release()


throttle = HostThrottle()


async def get(url: str, *, delay: float = 0.0, max_bytes: int | None = None,
              concurrency: int | None = None, method: str = "GET",
              json_body: Any | None = None,
              headers: dict[str, str] | None = None,
              timeout: float | None = None) -> tuple[bytes, str, str]:
    """GET/POST with per-host throttle and an optional streaming size cap.

    ``concurrency`` 只放大「同时在飞」的数量，不改起跑间隔，平均速率还是
    1 请求 / delay 秒；详情页这种「等得久、单页很轻」的请求可以调高一点。

    ``method`` / ``json_body`` / ``timeout`` 是给 JSON 接口用的（Knaben 的
    搜索是 POST JSON），默认值保持原来的 GET 行为不变。
    """
    from urllib.parse import urlparse

    host = urlparse(url).hostname or ""
    c = await client()
    kwargs: dict[str, Any] = {}
    if timeout:
        kwargs["timeout"] = httpx.Timeout(timeout, connect=8.0)
    if json_body is not None:
        kwargs["json"] = json_body
    if headers:
        kwargs["headers"] = headers
    async with throttle.slot(host, delay, concurrency):
        if max_bytes is None:
            resp = await c.request(method, url, **kwargs)
            resp.raise_for_status()
            return resp.content, resp.headers.get("content-type", ""), str(resp.url)

        chunks: list[bytes] = []
        size = 0
        async with c.stream(method, url, **kwargs) as resp:
            resp.raise_for_status()
            async for chunk in resp.aiter_bytes(65536):
                size += len(chunk)
                if size > max_bytes:
                    raise ValueError(f"response larger than {max_bytes} bytes")
                chunks.append(chunk)
            return b"".join(chunks), resp.headers.get("content-type", ""), str(resp.url)
