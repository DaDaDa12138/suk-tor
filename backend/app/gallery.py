"""详情页图集：把种子描述里的图全部下下来，转成本地 WebP。

描述里的图有两种写法：裸链接（``https://host/upload/xxx.jpg``）和成组的缩略图
（``xxx_1_s.jpg``、``xxx_2_s.jpg`` …）。这些链接**几乎都不是图片本身**——直接
请求会返回一个看图页 HTML，真正的图在它的 ``og:image`` 里（和封面同一套两跳
逻辑，见 ``covers._og_image``）。

和封面不同，图集是「按需」抓的：用户点开详情才入队。一是磁盘友好（用户明确
关心主机占用），二是没人看的种子没必要耗流量。抓完的路径写进
``torrents.gallery_json``，前端拿到相对路径直接用 ``asset()`` 拼。
"""

from __future__ import annotations

import asyncio
import hashlib
import io
import json
import logging
import re
import shutil
import time
from typing import Any, Iterable
from urllib.parse import urlparse

from PIL import Image

from . import config, db, net, repo, security, settings_store

logger = logging.getLogger(__name__)

MAX_SIDE = 1280
QUALITY = 80

_IMG_EXT_RE = re.compile(r"\.(jpe?g|png|webp|gif|bmp|avif)(\?|$)", re.I)
_URL_RE = re.compile(r"https?://[^\s<>\"'()\[\]]+")
_SKIP_HOST_HINTS = ("sukebei.nyaa.si",)

queue: asyncio.Queue[str] = asyncio.Queue()
_queued: set[str] = set()

LAST_TICK: float = 0.0
DONE = 0
FAILED = 0
LAST_ERROR: str | None = None


def _clean(url: str) -> str:
    return url.strip().rstrip(".,;:)]")


def image_urls(text: str, limit: int = 10) -> list[str]:
    """按出现顺序取出描述里的图片链接（保留 ``_s`` 缩略图，它们是不同的图）。"""
    if not text:
        return []
    found: list[str] = []
    seen: set[str] = set()
    for raw in _URL_RE.findall(text):
        url = _clean(raw)
        low = url.lower()
        if not _IMG_EXT_RE.search(low):
            continue
        if any(h in low for h in _SKIP_HOST_HINTS):
            continue
        if any(x in low for x in ("favicon", "/logo", "avatar", "spacer", "pixel.", "flags/")):
            continue
        key = urlparse(url)._replace(query="").geturl()
        if key in seen:
            continue
        seen.add(key)
        found.append(url)
        if len(found) >= limit:
            break
    return found


def _to_webp(data: bytes) -> tuple[bytes, int, int] | None:
    try:
        img = Image.open(io.BytesIO(data))
        img.load()
    except Exception:  # noqa: BLE001 - 不是图片就放弃这张
        return None
    if img.mode not in ("RGB", "RGBA"):
        img = img.convert("RGB")
    img.thumbnail((MAX_SIDE, MAX_SIDE), Image.LANCZOS)
    out = io.BytesIO()
    img.save(out, "WEBP", quality=QUALITY, method=4)
    return out.getvalue(), img.width, img.height


async def _fetch_image(url: str, delay: float) -> bytes | None:
    """取一张图：直链就直接用，HTML 就看图页 → og:image 再来一次。"""
    from .covers import _og_image  # 复用两跳解析，避免逻辑分叉

    # 看图页和封面走同一档节奏（0.6s 起跑间隔），别用封面任务那档 2 秒：
    # 一张图要两跳，按 2 秒排的话五张图就是 20 秒。
    hop = min(delay, 0.6)
    body, ctype, _final = await net.get(url, delay=hop, max_bytes=config.MAX_IMAGE_BYTES)
    ctype = (ctype or "").lower()
    if "image" in ctype:
        return body
    if "html" not in ctype:
        return None
    og = _og_image(body.decode("utf-8", errors="replace"), url)
    if not og or og == url:
        return None
    if not await security.safe_image_url(
        og, strict=bool(settings_store.get("cover.strict_ssrf"))
    ):
        return None
    body, ctype, _final = await net.get(og, delay=min(delay, 0.3), max_bytes=config.MAX_IMAGE_BYTES)
    return body if "image" in (ctype or "").lower() else None


def _limit() -> int:
    try:
        limit = int(settings_store.get("gallery.max_images") or 10)
    except (TypeError, ValueError):
        limit = 10
    return max(1, min(limit, 30))


def _samples_list(raw: Any) -> list[str]:
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except (TypeError, ValueError):
            return []
    if not isinstance(raw, list):
        return []
    return [str(u) for u in raw if str(u).startswith("http")]


def source_urls(desc: Any, samples: Any, limit: int | None = None) -> list[str]:
    """Resolve the exact gallery input URL list for a source row/view."""
    lim = _limit() if limit is None else max(1, min(int(limit), 30))
    sample_urls = _samples_list(samples)
    return (sample_urls or image_urls(str(desc or "")))[:lim]


def input_key(urls: list[str]) -> str:
    raw = json.dumps(list(urls), ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:32]


def source_gallery_state(infohash: str, source_id: int) -> dict[str, Any]:
    snap = repo.source_detail_snapshot(infohash, int(source_id))
    urls = source_urls(snap.get("desc_text"), snap.get("samples"))
    fp = input_key(urls)
    local = snap.get("local") or {}
    status = local.get("gallery_status") if "gallery_status" in local else None
    recorded = local.get("gallery_input") if "gallery_input" in local else None
    if status in ("ok", "empty") and recorded is not None and recorded != fp:
        status = "empty" if not urls else "idle"
    return {
        "snapshot": snap,
        "urls": urls,
        "input_key": fp,
        "status": status,
        "recorded_input": recorded,
    }


def _dir(infohash: str, source_id: int | None = None):
    base = config.GALLERY_DIR / infohash
    if source_id is None:
        return base
    return base / f"source-{int(source_id)}"


def _clear_target(infohash: str, source_id: int | None = None) -> None:
    base = _dir(infohash, None)
    if source_id is not None:
        path = _dir(infohash, source_id)
        if path.is_dir() and path.resolve().parent == base.resolve():
            shutil.rmtree(path, ignore_errors=True)
        return
    if base.is_dir():
        for child in base.iterdir():
            if child.is_file():
                try:
                    child.unlink()
                except OSError:
                    pass


def clear_files(infohash: str) -> None:
    path = _dir(infohash)
    if path.is_dir() and path.resolve().parent == config.GALLERY_DIR.resolve():
        shutil.rmtree(path, ignore_errors=True)


async def _render_images(infohash: str, urls: list[str], folder: Any,
                         path_prefix: str, delay: float) -> list[dict[str, Any]]:
    sem = asyncio.Semaphore(2)

    async def fetch(index: int, url: str) -> tuple[int, bytes | None]:
        async with sem:
            try:
                return index, await _fetch_image(url, delay)
            except Exception as exc:  # noqa: BLE001 - 单张失败不影响其它
                global LAST_ERROR
                LAST_ERROR = str(exc)[:200]
                logger.debug("gallery %s: %s failed: %s", infohash[:8], index, exc)
                return index, None

    fetched = await asyncio.gather(*(fetch(i, u) for i, u in enumerate(urls)))
    images: list[dict[str, Any]] = []
    for index, raw in sorted(fetched, key=lambda pair: pair[0]):
        if not raw:
            continue
        converted = _to_webp(raw)
        if not converted:
            continue
        data, width, height = converted
        name = f"{index}.webp"
        (folder / name).write_bytes(data)
        images.append({"path": f"{path_prefix}/{name}", "w": width, "h": height})
    return images


async def process(infohash: str, *, force: bool = False, source_id: int | None = None) -> str:
    """抓一个种子的图集。返回状态：ok / empty / disabled / no-detail。

    With ``source_id`` the generation inputs are the source-local desc/samples
    and output is recorded only for that source; no source falls back to an
    unattributed historical global gallery.
    """
    global DONE, FAILED, LAST_ERROR, LAST_TICK
    LAST_TICK = time.time()
    if not settings_store.get("gallery.enabled"):
        return "disabled"

    row = repo.get(infohash)
    if not row:
        return "no-detail"
    delay = float(settings_store.get("cover.delay_sec") or 2.0)

    if source_id is not None:
        sid = int(source_id)
        state = source_gallery_state(infohash, sid)
        if (not force and state["status"] in ("ok", "empty")
                and state["recorded_input"] == state["input_key"]):
            return state["status"]
        urls = state["urls"]
        fp = state["input_key"]
        folder = _dir(infohash, sid)
        if not urls:
            _clear_target(infohash, sid)
            repo.set_gallery(infohash, [], "empty", source_id=sid, input_key=fp)
            return "empty"
        _clear_target(infohash, sid)
        folder.mkdir(parents=True, exist_ok=True)
        images = await _render_images(
            infohash, urls, folder, f"gallery/{infohash}/source-{sid}", delay,
        )
        if not images:
            _clear_target(infohash, sid)
            repo.set_gallery(infohash, [], "empty", source_id=sid, input_key=fp)
            FAILED += 1
            return "empty"
        repo.set_gallery(infohash, images, "ok", source_id=sid, input_key=fp)
        DONE += 1
        logger.info("gallery %s source %s: %d images", infohash[:8], sid, len(images))
        return "ok"

    if not force and row.get("gallery_status") in ("ok", "empty"):
        return row["gallery_status"]

    desc = row.get("desc_text") or ""
    # JavDB 详情页自带「剧照」（jdbstatic CDN 的原图直链），比从描述里猜链接可靠得多
    samples = _samples_list(row.get("samples"))
    if not desc and not samples:
        repo.set_gallery(infohash, [], "empty")
        return "empty"
    urls = source_urls(desc, samples)
    if not urls:
        repo.set_gallery(infohash, [], "empty")
        return "empty"

    folder = _dir(infohash)
    _clear_target(infohash)
    folder.mkdir(parents=True, exist_ok=True)
    images = await _render_images(
        infohash, urls, folder, f"gallery/{infohash}", delay,
    )
    if not images:
        _clear_target(infohash)
        repo.set_gallery(infohash, [], "empty")
        FAILED += 1
        return "empty"

    repo.set_gallery(infohash, images, "ok")
    DONE += 1
    logger.info("gallery %s: %d images", infohash[:8], len(images))
    return "ok"


def reset_pending() -> int:
    """进程重启后队列里的任务丢了，把卡在 pending 的标记放回 idle，等用户再点。"""
    with db.session() as conn:
        cur = conn.execute("UPDATE torrents SET gallery_status='idle' WHERE gallery_status='pending'")
        conn.execute(
            "UPDATE source_detail_fields SET value='idle' "
            "WHERE field='gallery_status' AND value='pending'"
        )
        return cur.rowcount or 0


def enqueue(infohash: str, source_id: int | None = None) -> bool:
    key = infohash if source_id is None else f"{infohash}|{int(source_id)}"
    if key in _queued:
        return False
    _queued.add(key)
    queue.put_nowait(infohash if source_id is None else (infohash, int(source_id)))
    return True


def enqueue_many(hashes: Iterable[str]) -> None:
    for h in hashes:
        enqueue(h)


async def worker_loop() -> None:
    global LAST_ERROR, FAILED
    while True:
        try:
            item = await asyncio.wait_for(queue.get(), timeout=5.0)
        except asyncio.TimeoutError:
            continue
        except asyncio.CancelledError:
            raise
        if isinstance(item, tuple):
            infohash, source_id = item
            key = f"{infohash}|{source_id}"
        else:
            infohash, source_id = item, None
            key = infohash
        try:
            if source_id is None:
                await asyncio.wait_for(process(infohash), timeout=config.HTTP_TIMEOUT * 6 + 20)
            else:
                await asyncio.wait_for(
                    process(infohash, source_id=source_id),
                    timeout=config.HTTP_TIMEOUT * 6 + 20,
                )
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001
            LAST_ERROR = str(exc)[:200]
            FAILED += 1
            logger.warning("gallery %s failed: %s", infohash[:8], exc)
            if source_id is None:
                repo.set_gallery(infohash, [], "error")
            else:
                repo.set_gallery(infohash, [], "error", source_id=source_id)
        finally:
            _queued.discard(key)


def status() -> dict[str, Any]:
    return {
        "queued": queue.qsize(),
        "done": DONE,
        "failed": FAILED,
        "error": LAST_ERROR,
        "enabled": bool(settings_store.get("gallery.enabled")),
    }
