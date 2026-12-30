from __future__ import annotations

import asyncio
import contextlib
import logging
import time
import logging.handlers
from contextlib import asynccontextmanager
from typing import Any, Awaitable, Callable

from fastapi import FastAPI, Request
from starlette.middleware.gzip import GZipMiddleware
from fastapi.responses import (
    FileResponse,
    HTMLResponse,
    JSONResponse,
    PlainTextResponse,
)
from fastapi.staticfiles import StaticFiles

from . import health as health_mod
from . import (auth, config, covers, db, deferred, feed, gallery, javdb_auth, maintenance, metrics, net,
               notify, ratings, observability, peers, proxy_pool, proxycore, repo, settings_store,
               sources, translate_worker, translator)
from .api import bootstrap as bootstrap_api
from .api import auth as auth_api
from .api import external_api as external_api_api
from .api import javdb as javdb_api, watch as watch_api
from .api import categories as categories_api
from .api import codes as codes_api
from .api import downloads as downloads_api
from .api import duplicates as duplicates_api
from .api import feed as feed_api
from .api import maintenance as maintenance_api
from .api import net as net_api
from .api import notify as notify_api
from .api import ratings as ratings_api
from .api import rules as rules_api
from .api import settings as settings_api
from .api import smart as smart_api
from .api import sources as sources_api
from .api import translate as translate_api

LOG_FORMAT = "%(asctime)s %(levelname)-7s %(name)s: %(message)s"
logger = logging.getLogger("suk")


def setup_logging() -> None:
    """uvicorn 的 dictConfig 会 disable 已有 logger，所以在 lifespan 里重建一次。

    同时落一份文件（data/logs/suk.log，2MB × 3 轮转），后台任务出问题时才有据可查。
    """
    logging.basicConfig(level=logging.INFO, format=LOG_FORMAT, force=True)
    root = logging.getLogger()
    target = str(config.LOG_DIR / "suk.log")
    if not any(getattr(h, "baseFilename", "") == target for h in root.handlers):
        handler = logging.handlers.RotatingFileHandler(
            target, maxBytes=2_000_000, backupCount=3, encoding="utf-8"
        )
        handler.setFormatter(logging.Formatter(LOG_FORMAT))
        root.addHandler(handler)
    logging.getLogger("httpx").setLevel(logging.WARNING)
    for name in ("suk", "app", "app.feed", "app.covers"):
        logging.getLogger(name).disabled = False
        logging.getLogger(name).propagate = True


async def _supervise(
    name: str, factory: Callable[[], Awaitable[None]], initial_backoff: float = 5.0
) -> None:
    """Restart a background loop if it ever exits or raises."""
    backoff = initial_backoff
    while True:
        try:
            await factory()
            logger.warning("background task %s exited, restarting in %.0fs", name, backoff)
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001 - supervisor must survive anything
            logger.exception("background task %s crashed, restarting in %.0fs", name, backoff)
        await asyncio.sleep(backoff)
        backoff = min(backoff * 2, 60.0)


@asynccontextmanager
async def lifespan(app: FastAPI):
    config.ensure_dirs()
    setup_logging()
    # 必须在任何 SQLite 迁移/默认写入或会话/范围令牌签发之前完成：
    # 已有密钥校验权限/格式及既有密文可用性；全新实例原子生成 0600 随机密钥；
    # 旧密文/凭据但缺钥或密钥错配时直接拒绝启动，数据库保持原样。
    settings_store.preflight_startup()
    db.init_db()
    # db.init_db() 之后才写初始化 marker；这里同时再次校验密钥并保留合法旧钥。
    settings_store.ensure_secret_key()
    # 启动时全表校一次 is_primary：正常写路径已经增量维护，这一步只兜住
    # 历史遗留/异常退出造成的个别漂移，不放在每分钟的抓取轮询里。
    try:
        db.rebuild_primary()
    except Exception as exc:  # noqa: BLE001
        logger.warning("startup rebuild_primary failed: %s", exc)
    auth.ensure_defaults()
    sources.seed_default()
    gallery.reset_pending()
    # 站点视图的分类（有碼/無碼）在 site_codes 里；老行没写过的，启动时按来源 scope 补齐
    try:
        repo.sync_site_categories()
    except Exception as exc:  # noqa: BLE001
        logger.warning("site category sync skipped: %s", exc)
    # 老版本把 JavDB Cookie 复制进源里；这份旧 Cookie 会盖住全局 Cookie，导致抓取 0 条
    try:
        javdb_auth.apply_to_sources("")
    except Exception as exc:  # noqa: BLE001
        logger.warning("javdb source cookie cleanup skipped: %s", exc)
    if config.WORKERS:
        try:
            proxy_pool.sync_slots()
        except Exception as exc:  # noqa: BLE001
            logger.warning("proxy slots sync skipped: %s", exc)
    tasks = []
    if config.WORKERS:
        covers.enqueue_many(repo.pending_covers(500))
        # 重启后把待翻译的条目重新排一遍：队列是内存里的，重启就空了
        try:
            translate_worker.enqueue_sources(5000)
        except Exception as exc:  # noqa: BLE001
            logger.warning("translate enqueue skipped: %s", exc)
        tasks = [
            asyncio.create_task(_supervise("feed-loop", feed.loop), name="feed-loop"),
            asyncio.create_task(_supervise("cover-worker", covers.worker_loop), name="cover-worker"),
            asyncio.create_task(_supervise("gallery-worker", gallery.worker_loop), name="gallery-worker"),
            asyncio.create_task(_supervise("done-watcher", notify.watcher_loop), name="done-watcher"),
            asyncio.create_task(_supervise("peers", peers.loop), name="peers"),
            asyncio.create_task(_supervise("javdb-auth", javdb_auth.loop), name="javdb-auth"),
            asyncio.create_task(_supervise("maintenance", maintenance.daily_loop), name="maintenance"),
            asyncio.create_task(_supervise("backup", maintenance.backup_loop), name="backup"),
            asyncio.create_task(_supervise("ratings", ratings.loop), name="ratings"),
            asyncio.create_task(_supervise("proxy-core", proxycore.core_loop), name="proxy-core"),
            asyncio.create_task(_supervise("translate-worker", translate_worker.worker_loop),
                                name="translate-worker"),
            asyncio.create_task(_supervise("deferred", deferred.loop), name="deferred"),
        ]
    else:
        logger.warning("background workers disabled (SUK_WORKERS=0): 只提供页面与 API，不主动抓取")
    app.state.tasks = tasks
    for task in tasks:
        task.add_done_callback(_task_done)
    # 按 2026-12 的策略：除用户点击下载外，不在后台改 qBittorrent 的任何状态。
    logger.info("suk started on http://%s:%s", config.HOST, config.PORT)
    try:
        yield
    finally:
        for task in tasks:
            task.cancel()
        for task in tasks:
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await task
        proxycore.stop()
        await net.close()
        downloads_api.reset_shared()
        logger.info("suk stopped")


app = FastAPI(
    title="Suk",
    version="1.0.0",
    lifespan=lifespan,
    root_path=config.ROOT_PATH,
    docs_url="/api/docs" if config.ROOT_PATH == "" else None,
    openapi_url="/api/openapi.json" if config.ROOT_PATH == "" else None,
)


@app.exception_handler(settings_store.SecretKeyError)
async def _secret_key_error_handler(request: Request, exc: settings_store.SecretKeyError) -> JSONResponse:
    # 不返回路径、格式细节或任何密钥材料；拒绝所有依赖密钥的操作。
    return JSONResponse(status_code=503, content={"detail": "服务密钥不可用，已拒绝操作"})


@app.middleware("http")
async def _timing_middleware(request, call_next):
    # 最后注册的中间件在最外层：这里能统计到包含鉴权失败在内的所有请求
    started = observability.now()
    response = await call_next(request)
    elapsed = observability.now() - started
    route = getattr(request.scope.get("route"), "path", "") or ""
    observability.record(request.method, request.url.path, response.status_code, elapsed, route)
    response.headers["X-Response-Time"] = f"{elapsed * 1000:.0f}ms"
    # 低风险安全头；CSP 等前端资源确认后再单独加
    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    response.headers.setdefault("Referrer-Policy", "same-origin")
    response.headers.setdefault("X-Frame-Options", "DENY")
    return response


@app.middleware("http")
async def _auth_middleware(request, call_next):
    return await auth.guard(request, call_next)

# 30 KB 的列表 JSON gzip 后约 6 KB；静态 JS/CSS 也一并受益
app.add_middleware(GZipMiddleware, minimum_size=1024)

app.include_router(javdb_api.router)
app.include_router(auth_api.router)
app.include_router(categories_api.router)
app.include_router(codes_api.router)
app.include_router(duplicates_api.router)
app.include_router(feed_api.router)
app.include_router(downloads_api.router)
app.include_router(smart_api.router)
app.include_router(settings_api.router)
app.include_router(rules_api.router)
app.include_router(external_api_api.router)
app.include_router(sources_api.router)
app.include_router(maintenance_api.router)
app.include_router(bootstrap_api.router)
app.include_router(net_api.router)
app.include_router(notify_api.router)
app.include_router(ratings_api.router)
app.include_router(translate_api.router)
app.include_router(watch_api.router)


def _task_done(task: asyncio.Task) -> None:
    if task.cancelled():
        return
    exc = task.exception()
    if exc is not None:
        logger.error("background task %s died: %r", task.get_name(), exc)


@app.get("/api/health/live")
async def health_live() -> dict[str, Any]:
    """Process liveness only: cheap and independent of key/DB readiness."""
    return {"ok": True, "live": True}


@app.get("/api/health/ready")
async def health_ready() -> JSONResponse:
    """Readiness: service key must exist, be private and have valid format."""
    ready = settings_store.secret_key_available()
    content: dict[str, Any] = {"ok": ready, "ready": ready}
    if not ready:
        content["detail"] = "服务密钥不可用，未就绪"
    return JSONResponse(status_code=200 if ready else 503, content=content)


@app.get("/api/health")
async def health(probe_qbit: bool = False) -> Any:
    # /api/health 继续提供完整状态快照；密钥不可用时明确按就绪失败返回 503，
    # 纯进程 liveness 由 /api/health/live 单独提供，避免把二者混为一谈。
    if not settings_store.secret_key_available():
        return JSONResponse(
            status_code=503,
            content={"ok": False, "live": True, "ready": False,
                     "detail": "服务密钥不可用，未就绪"},
        )
    return await health_mod.snapshot(probe_qbit=probe_qbit)


@app.get("/api/metrics", include_in_schema=False)
async def prometheus_metrics():
    """Prometheus 文本格式，给 scrape 用（受访问口令保护，口令走 X-Suk-Token 或 Bearer 请求头）。"""
    body = await asyncio.to_thread(metrics.render)
    return PlainTextResponse(body)


@app.get("/api/config")
async def ui_config() -> dict[str, Any]:
    settings = settings_store.public_settings()
    return {
        "blur": bool(settings.get("ui.blur", False)),
        "page_size": int(settings.get("ui.page_size", 48)),
        "interval": int(settings.get("feed.interval_sec", 600)),
    }


class CachedStaticFiles(StaticFiles):
    """给静态资源补 Cache-Control：Starlette 只发 etag/last-modified。"""

    def __init__(self, *args, cache_control: str, **kwargs):
        self.cache_control = cache_control
        super().__init__(*args, **kwargs)

    async def get_response(self, path: str, scope):
        response = await super().get_response(path, scope)
        if response.status_code in (200, 304):
            response.headers.setdefault("cache-control", self.cache_control)
        return response


config.ensure_dirs()
app.mount(
    "/covers",
    CachedStaticFiles(
        directory=str(config.COVER_DIR),
        cache_control="public, max-age=86400, stale-while-revalidate=604800",
    ),
    name="covers",
)
app.mount(
    "/gallery",
    CachedStaticFiles(
        directory=str(config.GALLERY_DIR),
        cache_control="public, max-age=86400, stale-while-revalidate=604800",
    ),
    name="gallery",
)

dist = config.FRONTEND_DIST
if (dist / "assets").is_dir():
    app.mount(
        "/assets",
        CachedStaticFiles(
            directory=str(dist / "assets"),
            cache_control="public, max-age=31536000, immutable",
        ),
        name="assets",
    )


@app.get("/{full_path:path}", include_in_schema=False)
async def spa(request: Request, full_path: str):
    if full_path.startswith("api/"):
        return JSONResponse({"detail": "Not Found"}, status_code=404)
    index = dist / "index.html"
    if index.is_file():
        html = index.read_text(encoding="utf-8")
        root = (request.scope.get("root_path") or config.ROOT_PATH or "").rstrip("/")
        if root:
            # 子路径部署：<base> 让 ./assets 与 api/xxx 都解析到 /suk/ 下面
            html = html.replace("<head>", f'<head>\n    <base href="{root}/" />', 1)
        return HTMLResponse(html, headers={"cache-control": "no-store"})
    return JSONResponse(
        {
            "detail": "前端尚未构建",
            "hint": "cd frontend && pnpm install && pnpm build",
            "dist": str(dist),
        },
        status_code=503,
    )
