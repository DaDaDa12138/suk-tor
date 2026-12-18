from __future__ import annotations

import asyncio
import logging
from contextlib import asynccontextmanager
from typing import Any, AsyncIterator

import httpx

_log = logging.getLogger("suk.net")

from . import config

_clients: dict[str, httpx.AsyncClient] = {}
_lock = asyncio.Lock()


def _make(proxy: str | None) -> httpx.AsyncClient:
    kwargs: dict[str, Any] = {}
    if proxy:
        # httpx 0.28 已经不支持 per-request proxy，只能一个出口一个 client
        kwargs["proxy"] = proxy
        kwargs["trust_env"] = False
    return httpx.AsyncClient(
        timeout=httpx.Timeout(config.HTTP_TIMEOUT, connect=8.0, pool=30.0),
        follow_redirects=True,
        headers={
            "User-Agent": config.USER_AGENT,
            "Accept-Language": "en-US,en;q=0.8,ja;q=0.6",
        },
        # 每条出口的连接池给宽一点：8 条并发时 8 个连接会被占满，调大以后不会再 PoolTimeout
        limits=httpx.Limits(max_connections=32, max_keepalive_connections=8),
        **kwargs,
    )


async def client(proxy: str | None = None) -> httpx.AsyncClient:
    """``proxy`` 非空时返回该出口专用的 client（每条代理一个连接池）。"""
    key = proxy or ""
    existing = _clients.get(key)
    if existing is not None:
        return existing
    async with _lock:
        existing = _clients.get(key)
        if existing is None:
            existing = _make(proxy)
            _clients[key] = existing
    return existing


async def drop(proxy: str | None) -> None:
    """丢掉某个出口的连接池。

    换了节点以后池里的 keepalive 连接指向的还是上一个出口，复用它们只会再错一次。
    """
    item = _clients.pop(proxy or "", None)
    if item is not None:
        try:
            await item.aclose()
        except Exception:  # noqa: BLE001 - 关不掉也不该影响本次请求
            pass


async def close() -> None:
    while _clients:
        _key, item = _clients.popitem()
        try:
            await item.aclose()
        except Exception:  # noqa: BLE001 - 关闭失败（含跨事件循环）不该影响退出
            pass


class HostThrottle:
    """同一 host 上最多 N 个请求同时在飞，且相邻两次「起跑」至少间隔 delay 秒。

    早先是整段串行（拿锁 → 等间隔 → 请求 → 放锁），一张封面要两跳就是 2×delay；
    现在只约束「起跑节奏」，响应可以重叠，平均速率仍是 1 请求 / delay 秒，
    对站点并不更激进，但冷启动时间大约减半。
    """

    def __init__(self, concurrency: int = 2) -> None:
        self.concurrency = max(1, concurrency)
        # One semaphore per logical host, regardless of which concurrency
        # argument a caller passes or which proxy exit is used.
        self._sem: dict[str, asyncio.Semaphore] = {}
        self._last: dict[str, float] = {}
        self._start = asyncio.Lock()

    @asynccontextmanager
    async def slot(self, host: str, delay: float, concurrency: int | None = None) -> AsyncIterator[None]:
        size = max(1, int(concurrency or self.concurrency))
        sem = self._sem.get(host)
        if sem is None:
            sem = asyncio.Semaphore(size)
            self._sem[host] = sem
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
              timeout: float | None = None,
              proxy: str | None = None,
              slot: str | None = None,
              direct_fallback: bool = True) -> tuple[bytes, str, str]:
    """GET/POST with per-host throttle and an optional streaming size cap.

    ``concurrency`` 只放大「同时在飞」的数量，不改起跑间隔，平均速率还是
    1 请求 / delay 秒；详情页这种「等得久、单页很轻」的请求可以调高一点。

    ``method`` / ``json_body`` / ``timeout`` 是给 JSON 接口用的（Knaben 的
    搜索是 POST JSON），默认值保持原来的 GET 行为不变。

    ``proxy`` / ``slot``：走代理池时传入。代理本身连不上会记账、顺手换掉那个
    节点；``direct_fallback`` 为真时再直连试一次（代理是加速器，不能变成单点
    故障）。对 javdb 的搜索要传 ``False``：直连用的是本机出口，那里早被记过，
    退回去只是多挨一次 403 并加重封禁。对方站点返回 4xx 则照常抛给调用方。
    """
    from urllib.parse import urlparse

    host = urlparse(url).hostname or ""
    kw: dict[str, Any] = {}
    if timeout:
        kw["timeout"] = httpx.Timeout(timeout, connect=8.0)
    if json_body is not None:
        kw["json"] = json_body
    if headers:
        kw["headers"] = headers

    async def attempt(px: str | None) -> tuple[bytes, str, str]:
        c = await client(px)
        async with throttle.slot(host or px or "", delay, concurrency):
            if max_bytes is None:
                resp = await c.request(method, url, **kw)
                resp.raise_for_status()
                return resp.content, resp.headers.get("content-type", ""), str(resp.url)

            chunks: list[bytes] = []
            size = 0
            async with c.stream(method, url, **kw) as resp:
                resp.raise_for_status()
                async for chunk in resp.aiter_bytes(65536):
                    size += len(chunk)
                    if size > max_bytes:
                        raise ValueError(f"response larger than {max_bytes} bytes")
                    chunks.append(chunk)
                return b"".join(chunks), resp.headers.get("content-type", ""), str(resp.url)

    if not proxy:
        return await attempt(None)
    try:
        return await attempt(proxy)
    except httpx.HTTPStatusError as exc:
        # 站点层面的拒绝（403/429）：记账后原样抛出，换节点由调用方决定
        if slot:
            from . import proxy_pool

            proxy_pool.report(slot, ok=False, code=exc.response.status_code)
        raise
    except (httpx.TransportError, OSError) as exc:
        if slot:
            from . import proxy_pool

            # 节点本身连不上：记账并把节点换掉（换不掉时 on_block 里已经记过账了）
            try:
                node = await proxy_pool.on_block(slot, code=0)
            except Exception:  # noqa: BLE001 - 换节点失败不该影响本次请求的走向
                node = None
                proxy_pool.report(slot, ok=False)
            if node:
                # 换了节点，同一个端口背后的出口 IP 已经变了，值得再试一次。
                # 不试的话，「这个节点坏了、下一个是好的」会被直接降级成直连——
                # 而直连用的正是被站点记过的那台机器。
                await drop(proxy)
                try:
                    return await attempt(proxy)
                except (httpx.TransportError, OSError) as again:
                    proxy_pool.report(slot, ok=False)
                    exc = again
        if not direct_fallback:
            raise exc
        _log.warning("代理 %s 不可用（%s），本次改走直连", proxy, exc.__class__.__name__)
        return await attempt(None)
