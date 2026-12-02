from __future__ import annotations

import asyncio
import hashlib
import io
import logging
import os
import re
import shutil
import time
from pathlib import Path
from typing import Any, Iterable
from urllib.parse import unquote, urljoin, urlparse

from PIL import Image
from selectolax.lexbor import LexborHTMLParser as HTMLParser

from . import config, detail, mem, net, repo, security, settings_store

logger = logging.getLogger(__name__)

_IMG_EXT_RE = re.compile(r"\.(jpe?g|png|webp|gif|bmp|avif)(\?|$)", re.I)
_URL_RE = re.compile(r"https?://[^\s<>\"'()\[\]]+")
_IMG_TAG_RE = re.compile(r"<img[^>]+src=[\"']([^\"']+)[\"']", re.I)

# 按发布时间排优先级：新种子先抓。否则冷启动时队列是 FIFO，
# 首页最新那几十条要等最久，用户看到的是「封面抓取中…」的占位图。
queue: asyncio.PriorityQueue[tuple[int, int, str]] = asyncio.PriorityQueue()
_queued: set[str] = set()
_seq = 0


def enqueue(infohash: str, published_at: int = 0) -> None:
    global _seq
    if infohash in _queued:
        return
    _queued.add(infohash)
    _seq += 1
    # 负号让发布时间晚的排在前面；_seq 保证同时间戳稳定排序（也避免比较 infohash）
    queue.put_nowait((-int(published_at or 0), _seq, infohash))


def enqueue_many(hashes: Iterable[str]) -> None:
    fresh = [h for h in hashes if h not in _queued]
    if not fresh:
        return
    stamps = repo.published_map(fresh)
    for h in fresh:
        enqueue(h, stamps.get(h, 0))


# DMM 的官方封面 CDN：番号 SSIS-858 -> https://pics.dmm.co.jp/digital/video/ssis00858/ssis00858pl.jpg
# 这个地址是公开的、不需要登录，Knaben / TPB 这类聚合源里的 JAV 条目靠它补封面。
# 命中率看厂牌：DVDMS / EBOD 这类标准厂牌基本都有；FSDSS / ID 会返回 19378 字节的占位图。
_DMM_HOST = "pics.dmm.co.jp"
_DMM_MIN_BYTES = 25_000
_CODE_RE = re.compile(r"^([A-Za-z]{2,7})-?(\d{2,5})$")


def dmm_urls(code: str | None) -> list[str]:
    """按番号猜 DMM 封面地址；不是「字母-数字」型番号（FC2、日期式）就返回空。"""
    if not code:
        return []
    match = _CODE_RE.match(code.strip())
    if not match:
        return []
    cid = f"{match.group(1).lower()}{int(match.group(2)):05d}"
    return [f"https://{_DMM_HOST}/digital/video/{cid}/{cid}pl.jpg"]


def has_cover_hint(code: str | None, desc_text: str | None) -> bool:
    """这条种子有没有可能抓到封面（DMM 番号 或 描述里有图）。"""
    return bool(dmm_urls(code) or cover_candidates(desc_text or ""))


def _upgrade_thumb(url: str) -> str:
    """图床的 /th/ 是缩略图，/i/ 才是原图（imagetwist / imx 这一族都是这个规律）。"""
    if "/th/" in url and "/i/" not in url:
        return url.replace("/th/", "/i/", 1)
    return url


def cover_candidates(text: str) -> list[str]:
    if not text:
        return []
    found: list[str] = []
    for raw in _IMG_TAG_RE.findall(text) + _URL_RE.findall(text):
        url = _upgrade_thumb(raw.strip().rstrip(".,;:)"))
        low = url.lower()
        if not _IMG_EXT_RE.search(low):
            continue
        if "_s.jpg" in low or "_s.png" in low or "_s.webp" in low:
            continue
        if "sukebei.nyaa.si" in low:
            continue
        if any(x in low for x in _JUNK_HINTS):
            continue
        if any(x in low for x in ("favicon", "/logo", "avatar", "spacer", "pixel.")):
            continue
        if url not in found:
            found.append(url)
    return found[:4]


# 图片托管页（imagetwist / imx.to / pixhost 等）没有 og:image 时，退回扫 <img>。
# 这些站点的页面里除了真图还有一堆装饰图（关闭按钮 cerrar.png、logo.svg、缩略图 /th/），
# 早先的实现取"第一个 http 图片"，结果抓到的是关闭按钮，真正的图反而丢了。
_JUNK_HINTS = (
    "logo", "icon", "avatar", "spacer", "pixel", "cerrar", "close", "banner", "blank",
    "loading", "default", "/imgs/", "/static/", "button", "arrow", "spinner", "grey_",
    # 外站描述里的「宣传图」：TPB 那批条目经常塞一张 apiplayer 的 static_flyer.jpg
    "flyer", "placeholder", "noimage", "no-image", "coming-soon", "watermark",
)


def _img_url(raw: str, base: str) -> str:
    value = (raw or "").strip()
    if not value:
        return ""
    if value.startswith("//"):
        return f"{urlparse(base).scheme or 'https'}:{value}"
    if value.startswith(("http://", "https://")):
        return value
    return urljoin(base or "", value)


def _pick_image(tree: Any, base: str) -> str | None:
    """从 HTML 里挑最像"正片图"的那张：跳过装饰图，优先大尺寸、同域、非缩略图。"""
    base_host = urlparse(base).hostname or ""
    best: str | None = None
    best_score = 0
    for img in tree.css("img"):
        attrs = img.attributes
        url = _img_url(attrs.get("src") or attrs.get("data-src") or attrs.get("data-original") or "", base)
        if not url:
            continue
        low = url.lower()
        if not _IMG_EXT_RE.search(low):
            continue
        if any(hint in low for hint in _JUNK_HINTS):
            continue
        score = 1
        if base_host and base_host in low:
            score += 2
        if "/th/" in low or "/thumb" in low or "_s." in low:
            score -= 3
        try:
            width = int(attrs.get("width") or 0)
            height = int(attrs.get("height") or 0)
        except (TypeError, ValueError):
            width = height = 0
        if width and height:
            area = width * height
            if area >= 250_000:
                score += 5
            elif area >= 40_000:
                score += 3
            elif max(width, height) <= 160:
                score -= 4
        if (attrs.get("id") or "") == "image" or "main" in (attrs.get("class") or ""):
            score += 3
        if score > best_score:
            best, best_score = url, score
    return best


def _og_image(page: str, base: str = "") -> str | None:
    tree = HTMLParser(page)
    for sel in ('meta[property="og:image"]', 'meta[name="twitter:image"]'):
        node = tree.css_first(sel)
        if node and node.attributes.get("content"):
            return _img_url(node.attributes["content"], base)
    node = tree.css_first('link[rel="image_src"]')
    if node and node.attributes.get("href"):
        return _img_url(node.attributes["href"], base)
    return _pick_image(tree, base)


def _normalize(raw: bytes) -> tuple[bytes, int, int, str]:
    img = Image.open(io.BytesIO(raw))
    img.load()
    if img.mode in ("RGBA", "LA", "P"):
        background = Image.new("RGB", img.size, (17, 17, 19))
        converted = img.convert("RGBA")
        background.paste(converted, mask=converted.split()[-1])
        img = background
    else:
        img = img.convert("RGB")
    img.thumbnail((600, 900), Image.LANCZOS)
    out = io.BytesIO()
    img.save(out, format="WEBP", quality=82, method=4)
    data = out.getvalue()
    # content hash：同一张广告图会被成百上千个番号复用，入库前用它挡掉
    digest = hashlib.sha1(data).hexdigest()
    return data, img.width, img.height, digest


# 图片站熔断：同一个 host 连续失败到阈值就先拉黑一段时间，
# 否则一张坏图会让整队封面在同一个域名上反复超时。
_BREAKER_THRESHOLD = 5
_BREAKER_COOLDOWN = 30 * 60
_host_fails: dict[str, int] = {}
_host_blocked_until: dict[str, float] = {}


def _host_of(url: str) -> str:
    # 有些图床地址是百分号编码的（%73%31%35...），不还原的话熔断器按编码串记账，
    # 日志里也认不出是哪个站。
    return unquote(urlparse(url).hostname or "").lower()


def host_blocked(url: str) -> bool:
    host = _host_of(url)
    until = _host_blocked_until.get(host, 0.0)
    if until and until > time.time():
        return True
    if until:
        _host_blocked_until.pop(host, None)
        _host_fails[host] = 0
    return False


def _host_fail(url: str) -> None:
    host = _host_of(url)
    fails = _host_fails.get(host, 0) + 1
    _host_fails[host] = fails
    if fails >= _BREAKER_THRESHOLD:
        _host_blocked_until[host] = time.time() + _BREAKER_COOLDOWN
        logger.warning("cover host %s tripped breaker after %d failures", host, fails)


def _host_ok(url: str) -> None:
    host = _host_of(url)
    _host_fails[host] = 0
    _host_blocked_until.pop(host, None)


def breaker_state() -> dict[str, dict[str, Any]]:
    now = time.time()
    out: dict[str, dict[str, Any]] = {}
    for host, fails in _host_fails.items():
        until = _host_blocked_until.get(host, 0.0)
        if fails or until > now:
            out[host] = {"fails": fails, "blocked_for": max(0, int(until - now))}
    return out


async def _fetch_candidate(url: str) -> tuple[bytes, str] | None:
    if host_blocked(url):
        logger.debug("cover host %s blocked, skip %s", _host_of(url), url[:80])
        return None
    strict = bool(settings_store.get("cover.strict_ssrf", False))
    if not await security.safe_image_url(url, strict=strict):
        return None
    delay = float(settings_store.get("cover.delay_sec") or 2.0)
    host = urlparse(url).hostname or ""
    host_delay = delay if "sukebei" in host else 0.6
    try:
        body, ctype, final = await net.get(url, delay=host_delay, max_bytes=config.MAX_IMAGE_BYTES)
    except Exception:  # noqa: BLE001 - try the next candidate
        _host_fail(url)
        return None
    _host_ok(url)
    ctype = (ctype or "").split(";")[0].strip().lower()
    if ctype.startswith("image/"):
        return body, final
    if "html" in ctype or body[:15].lstrip().lower().startswith(b"<!doctype"):
        try:
            page = body.decode("utf-8", errors="replace")
        except Exception:  # noqa: BLE001
            return None
        og = _og_image(page, final)
        if not og:
            return None
        if not await security.safe_image_url(og, strict=strict):
            return None
        try:
            body2, ctype2, final2 = await net.get(og, delay=0.3, max_bytes=config.MAX_IMAGE_BYTES)
        except Exception:  # noqa: BLE001
            return None
        if (ctype2 or "").split(";")[0].strip().lower().startswith("image/"):
            return body2, final2
    return None


_MIN_SIDE = 200


def _score(width: int, height: int) -> tuple[int, int]:
    """选图打分：正片（竖版）优先，其次接近方图，最后才是横版包装图。

    以前直接按像素面积取最大，600×404 的 DMM 包装图面积 242k，
    必然压过 300×400 的正封（120k），于是列表里全是横版 DVD 封底。
    """
    if width < _MIN_SIDE or height < _MIN_SIDE:
        return (-1, 0)
    ratio = height / width
    if ratio >= 1.2:
        tier = 3
    elif ratio >= 1.0:
        tier = 2
    else:
        tier = 1
    return (tier, width * height)


async def _best_image(urls: list[str], infohash: str) -> list[tuple[int, int, bytes, str]]:
    """按「正片优先」排序返回所有候选，交给调用方逐张做广告图判定。"""
    ranked: list[tuple[int, int, bytes, str]] = []
    seen: set[str] = set()
    for url in urls:
        try:
            result = await asyncio.wait_for(
                _fetch_candidate(url), timeout=config.HTTP_TIMEOUT * 3 + 10
            )
        except asyncio.TimeoutError:
            logger.warning("cover fetch timed out for %s (%s)", infohash[:12], url[:80])
            continue
        if not result:
            continue
        raw, final_url = result
        if _DMM_HOST in url and len(raw) < _DMM_MIN_BYTES:
            continue  # DMM 没有这个番号时会给一张 19378 字节的灰图
        try:
            with Image.open(io.BytesIO(raw)) as probe:
                width, height = probe.size
        except Exception:  # noqa: BLE001 - broken image, try next
            continue
        tier, area = _score(width, height)
        if tier < 0:
            continue
        key = hashlib.sha1(raw).hexdigest()
        if key in seen:
            continue
        seen.add(key)
        ranked.append((tier, area, raw, final_url))
    ranked.sort(key=lambda item: (item[0], item[1]), reverse=True)
    return ranked




def _copy_from_sibling(row: dict[str, Any]) -> bool:
    """把同 payload 兄弟行的封面文件复制过来。成功返回 True。"""
    src = repo.payload_sibling_cover(row.get("payload_key"), row["infohash"])
    if src and repo.banner_hash(str(src.get("cover_hash") or "")):
        return False  # 兄弟行自己就是广告图，别复制
    if not src:
        return False
    src_name = str(src.get("cover_path") or "")
    if not src_name:
        return False
    # 库里存的是文件名；历史数据有绝对路径，这里同样只认封面目录里的
    cover_dir = config.COVER_DIR
    src_path = cover_dir / Path(src_name).name
    dst_path = cover_dir / f"{row['infohash']}.webp"
    if not src_path.exists() or src_path == dst_path:
        return False
    # 同一个文件的两个番号视图指向同一张图：优先硬链接，磁盘上只留一份数据块
    # （删掉其中一个名字不会影响另一个）；跨文件系统时退回真复制。
    try:
        tmp = dst_path.with_suffix(".link")
        tmp.unlink(missing_ok=True)
        try:
            os.link(src_path, tmp)
            os.replace(tmp, dst_path)
        except OSError:
            tmp.unlink(missing_ok=True)
            shutil.copyfile(src_path, dst_path)
    except OSError as exc:
        logger.warning("link cover %s -> %s failed: %s", src_path, dst_path, exc)
        return False
    repo.set_cover(
        row["infohash"],
        url=str(src.get("cover_url") or ""),
        path=dst_path.name,
        status="ok",
        width=int(src.get("cover_w") or 0),
        height=int(src.get("cover_h") or 0),
        cover_hash=str(src.get("cover_hash") or "") or None,
    )
    return True




async def _accept_image(
    ranked: list[tuple[int, int, bytes, str]], infohash: str
) -> tuple[tuple[bytes, int, int, str, str] | None, bool]:
    """按序逐张规范化；同一张图被 >=5 个番号复用就认定是广告，跳过。

    返回 ``(best, banner_only)``。``banner_only`` 为真表示候选全都因为
    「多番号同图」被判成广告——这种行应当直接标 none，而不是无限 pending。
    """
    tried = 0
    for _tier, _area, raw, final_url in ranked:
        tried += 1
        try:
            webp, width, height, digest = await asyncio.to_thread(_normalize, raw)
        except Exception:  # noqa: BLE001 - 坏图换下一张
            continue
        if repo.banner_hash(digest):
            logger.info("skip banner cover for %s: %s", infohash[:12], digest[:12])
            continue
        return (webp, width, height, digest, final_url), False
    return None, bool(ranked) and tried == len(ranked)


async def process(infohash: str) -> str:
    if not settings_store.get("cover.enabled", True):
        return "disabled"
    row = repo.get(infohash)
    if not row:
        return "missing"
    if row["cover_status"] == "ok":
        return "ok"

    # 0) 同一份文件的另一个种子已经抓好封面：直接复制文件，一次请求都不发。
    #    同一份片被两个站重发时封面本来就是同一张图。
    if _copy_from_sibling(row):
        return "ok"

    # 1) 番号能对上 DMM 就直接取官方封面：一次请求、不用抓详情页，比描述里的图还准
    best, banners = await _accept_image(await _best_image(dmm_urls(row.get("code")), infohash), infohash)
    if best is None and banners:
        repo.set_cover_status(infohash, "none")
        return "none"
    if best is None:
        # 2) 退回描述里的图（Sukebei 的看图页、Knaben 的截图站都走这条路）
        if row.get("desc_text") is None:
            row = await detail.fetch_detail(infohash) or row
        candidates = cover_candidates(row.get("desc_text") or "")
        if not candidates:
            # 描述里根本没有图（很多发布者只写文字，详情页也没有图）：标 none，别让它一直 pending
            repo.set_cover_status(infohash, "none")
            return "none"
        best, banners = await _accept_image(await _best_image(candidates[:3], infohash), infohash)
        if best is None and banners:
            repo.set_cover_status(infohash, "none")
            return "none"

    if best is None:
        return repo.fail_cover(infohash)

    webp, width, height, digest, final_url = best
    path = config.COVER_DIR / f"{infohash}.webp"
    path.write_bytes(webp)
    # 只存文件名：data/ 目录整体搬家（备份、Docker 卷）后绝对路径会失效，
    # 之前就是因为存了绝对路径，拷贝一份库到别处清理时删掉了原库的封面。
    repo.set_cover(infohash, url=final_url, path=path.name, status="ok",
                   width=width, height=height, cover_hash=digest)
    return "ok"


_HASH_RE = re.compile(r"^[0-9a-f]{40}$")


def purge(hashes: Iterable[str]) -> tuple[int, int]:
    """删掉这些种子的本地封面文件，返回 (删掉几个, 释放多少字节)。

    只认 `data/covers/<infohash>.webp` 这种文件名——数据库里存的是文件名，
    历史上曾经存过绝对路径，所以这里一律用 infohash 重新拼，不信任库里的字符串。
    """
    removed = 0
    freed = 0
    done: list[str] = []
    for infohash in hashes:
        key = str(infohash or "").lower()
        if not _HASH_RE.match(key):
            continue
        path = config.COVER_DIR / f"{key}.webp"
        try:
            size = path.stat().st_size
            path.unlink()
            removed += 1
            freed += size
        except FileNotFoundError:
            pass
        except OSError:  # noqa: BLE001 文件被占用/权限问题：跳过，别让整批失败
            logger.warning("封面删除失败：%s", path, exc_info=True)
            continue
        done.append(key)
    if done:
        repo.clear_cover_files(done)
    return removed, freed


LAST_TICK: float = 0.0
DONE = 0
FAILED = 0
LAST_ERROR: str | None = None


def _tick() -> None:
    global LAST_TICK
    LAST_TICK = time.time()


def status() -> dict[str, Any]:
    now = time.time()
    return {
        "alive": bool(LAST_TICK) and (now - LAST_TICK) < 120,
        "tick_age": round(now - LAST_TICK, 1) if LAST_TICK else None,
        "queued": len(_queued),
        "hosts": breaker_state(),
        "workers": worker_count(),
        "done": DONE,
        "failed": FAILED,
        "pending": repo.count_pending_covers(),
        "error": LAST_ERROR,
    }


def requeue_failed() -> int:
    """手动重抓：清掉失败标记重新排队（`_queued` 里残留的 hash 也要一并放掉）。"""
    hashes = repo.reset_covers()
    for infohash in hashes:
        _queued.discard(infohash)
    enqueue_many(hashes)
    return len(hashes)


def worker_count() -> int:
    """并发跑几个封面任务。每张封面要两跳（看图页 → 真图），串行时约 4 秒一张。"""
    try:
        value = int(settings_store.get("cover.workers") or 3)
    except (TypeError, ValueError):
        value = 3
    return max(1, min(value, 6))


async def _worker(index: int) -> None:
    global DONE, FAILED, LAST_ERROR
    _tick()
    await asyncio.sleep(2.0 + index * 0.3)
    while True:
        try:
            _prio, _seq_no, infohash = await asyncio.wait_for(queue.get(), timeout=5.0)
        except asyncio.TimeoutError:
            _tick()
            continue
        _tick()
        try:
            await process(infohash)
            DONE += 1
        except Exception as exc:  # noqa: BLE001 - never kill the worker
            FAILED += 1
            LAST_ERROR = f"{infohash[:12]}: {type(exc).__name__}: {exc}"[:300]
            logger.exception("cover worker failed for %s", infohash)
        finally:
            _queued.discard(infohash)
            queue.task_done()
            # 封面解码是 Pillow 的 C 分配：一轮下来 glibc 往往攒着几十 MB 空洞。
            # 每 50 张归还一次，RSS 曲线不会一路往上爬。
            if DONE and DONE % 50 == 0:
                await asyncio.to_thread(mem.trim)
        await asyncio.sleep(0.15)


async def _rescan() -> None:
    """定期把库里仍 pending 的条目补进队列。

    为什么需要：入队发生在「入库」那一刻，如果那一步之后进程重启、或者入队代码在
    另一个进程里跑过（比如 docker exec 里手动抓一轮），这些条目就永远停在 pending，
    既不重试也不报错。扫描本身很便宜（走索引），enqueue 又靠 `_queued` 去重。
    """
    while True:
        await asyncio.sleep(60.0)
        try:
            await rescan_once()
        except Exception as exc:  # noqa: BLE001 - never kill the worker
            logger.warning("cover rescan failed: %s", exc)


async def rescan_once(limit: int = 300) -> int:
    pending = await asyncio.to_thread(repo.pending_covers, limit)
    fresh = [h for h in pending if h not in _queued]
    if fresh:
        logger.info("cover rescan: %d pending items re-queued", len(fresh))
        enqueue_many(fresh)
    return len(fresh)


async def worker_loop() -> None:
    count = worker_count()
    logger.info("cover workers: %d", count)
    await asyncio.gather(*(_worker(i) for i in range(count)), _rescan())
