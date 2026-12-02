from __future__ import annotations

import os
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

# 全站时区固定为上海：日志、后台任务、任何本地时间格式化都用它，避免跟着宿主机/容器漂移。
TZ_NAME = "Asia/Shanghai"
TZ = timezone(timedelta(hours=8))
os.environ["TZ"] = TZ_NAME
try:  # POSIX 下让 C 库（日志时间戳等）也跟着切
    time.tzset()
except AttributeError:  # pragma: no cover - Windows 没有 tzset
    pass


def now_local() -> datetime:
    """当前上海时间（带 tzinfo）。"""
    return datetime.now(TZ)

BASE_DIR = Path(__file__).resolve().parents[2]
DATA_DIR = Path(os.environ.get("SUK_DATA_DIR", BASE_DIR / "data")).resolve()
COVER_DIR = DATA_DIR / "covers"
GALLERY_DIR = DATA_DIR / "gallery"
DOWNLOAD_DIR = DATA_DIR / "downloads"
LOG_DIR = DATA_DIR / "logs"
DB_PATH = DATA_DIR / "suk.db"
SECRET_PATH = DATA_DIR / "secret.key"
FRONTEND_DIST = BASE_DIR / "frontend" / "dist"

HOST = os.environ.get("SUK_HOST", "0.0.0.0")
# 反代到子路径时设成 /suk（不带尾斜杠）；FastAPI 用它拼 openapi/docs 与重定向
ROOT_PATH = (os.environ.get("SUK_ROOT_PATH") or "").strip().rstrip("/")

# 后台循环（RSS 轮询、封面、翻译、tracker、维护…）总开关。
# 本地开发/测试机设 SUK_WORKERS=0：只提供页面与 API，不主动出去抓任何东西，
# 避免和远端生产实例重复请求同一批站点（同一个 JavDB 账号挂两个 IP 尤其危险）。
WORKERS = (os.environ.get("SUK_WORKERS", "1").strip().lower() not in ("0", "off", "false", "no"))
PORT = int(os.environ.get("SUK_PORT", "8787"))

USER_AGENT = (
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/130.0.0.0 Safari/537.36"
)
SITE = "https://sukebei.nyaa.si"
DEFAULT_RSS = f"{SITE}/?page=rss&c=2_2&f=2"

# Politeness: sukebei robots.txt asks for Crawl-delay 5.
MIN_FETCH_DELAY = 1.5
MAX_IMAGE_BYTES = 8 * 1024 * 1024
HTTP_TIMEOUT = 20.0
# 每个 SQLite 连接的页缓存上限（MB）。上限不是预分配；调小可换内存。
SQLITE_CACHE_MB = max(2, min(256, int(os.environ.get("SUK_SQLITE_CACHE_MB", "32"))))

for _d in (DATA_DIR, COVER_DIR, GALLERY_DIR, DOWNLOAD_DIR, LOG_DIR):
    _d.mkdir(parents=True, exist_ok=True)


def ensure_dirs() -> None:
    for path in (DATA_DIR, COVER_DIR, GALLERY_DIR, DOWNLOAD_DIR, LOG_DIR):
        path.mkdir(parents=True, exist_ok=True)
