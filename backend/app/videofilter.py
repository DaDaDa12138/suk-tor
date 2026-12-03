"""只下视频：把种子里的图片 / 说明 / 广告文件跳过。

站点上的种子经常夹带一堆 jpg、url、html、nfo，甚至整包截图目录。全下下来既
占空间又拖慢速度，所以添加之后按扩展名把非视频文件设成 priority=0。

除了非视频文件，还有一种更阴的：**广告本身就是 mp4**。典型样本是
``18+游戏大全(996gg.cc)-七龍珠H版-…等.mp4``，1.9 MB，塞在 2~3 GB 的正片旁边，
扩展名是视频所以老的按扩展名过滤完全放它过去。判定不能只看绝对体积——FC2 的
正片经常被切成 ``_2.mp4``、``_3.mp4`` 分卷，几百 MB 一个，一刀切会把正片砍掉。
实测 64 个多视频种子：广告全部 ≤ 最大视频的 0.04%，真实分卷最低 5.3%，中间是
空的，所以用「小于 N MB **且** 小于最大视频的 2%」两个条件一起卡（见 ``AD_RATIO``）。

注意时序：magnet 刚加进去时 qBittorrent 还没有元数据，`torrents/files` 是空
数组；这时不能判"没有视频"，只能等下一轮。所以这里做成轮询（见
``filter_loop``），每 30 秒看一遍还没过滤过的任务，拿到文件列表就动手。
"""

from __future__ import annotations

import asyncio
import logging
import time
from typing import Any

from . import db, qbit, repo, settings_store

logger = logging.getLogger(__name__)

VIDEO_EXT = {
    "mp4", "mkv", "avi", "wmv", "mov", "m4v", "ts", "m2ts", "mts", "webm",
    "flv", "mpg", "mpeg", "rmvb", "rm", "vob", "iso", "divx", "asf", "3gp",
}
SUB_EXT = {"srt", "ass", "ssa", "vtt", "sub", "idx"}
# 这些后缀即使不是视频也值得留着：字幕、播放器需要的索引
KEEP_EXT = VIDEO_EXT | SUB_EXT

# 广告 mp4 相对「最大视频文件」的体积上限。实测广告 ≤0.04%、真实分卷 ≥5.3%，
# 取 2% 留足两头余量。
AD_RATIO = 0.02


def ext_of(name: str) -> str:
    base = name.replace("\\", "/").rsplit("/", 1)[-1]
    if "." not in base:
        return ""
    return base.rsplit(".", 1)[-1].lower()


def _size_of(item: dict[str, Any]) -> int:
    try:
        return max(0, int(item.get("size") or 0))
    except (TypeError, ValueError):
        return 0


def ad_ids(files: list[dict[str, Any]], *, ad_max_bytes: int = 0,
           ad_ratio: float = AD_RATIO) -> set[int]:
    """挑出「像广告的小视频」的文件 id。

    两个条件同时满足才算：体积小于 ``ad_max_bytes``，且小于最大视频的 ``ad_ratio``。
    只有一个视频文件时一律不动（否则整包可能被误判成广告）；体积数据缺失也不动。
    """
    if ad_max_bytes <= 0:
        return set()
    videos: list[tuple[int, int]] = []
    for index, item in enumerate(files):
        if ext_of(str(item.get("name") or "")) not in VIDEO_EXT:
            continue
        videos.append((int(item.get("index", index)), _size_of(item)))
    if len(videos) < 2:
        return set()
    biggest = max(size for _, size in videos)
    if biggest <= 0:
        return set()
    picked = {
        index for index, size in videos
        if 0 < size < ad_max_bytes and size < biggest * ad_ratio
    }
    # 最大的那个永远不满足 ratio 条件，所以不会出现"全部被跳过"的空包
    return picked


def plan_skip(files: list[dict[str, Any]], *, ad_max_bytes: int = 0
              ) -> tuple[list[int], int, int]:
    """返回 (要跳过的 id 列表, 视频文件数, 总文件数)。"""
    ads = ad_ids(files, ad_max_bytes=ad_max_bytes)
    skip: list[int] = []
    videos = 0
    for index, item in enumerate(files):
        fid = int(item.get("index", index))
        name = str(item.get("name") or "")
        ext = ext_of(name)
        if ext in VIDEO_EXT:
            videos += 1
            if fid in ads:
                skip.append(fid)
            continue
        if ext in SUB_EXT:
            continue
        skip.append(fid)
    return skip, videos, len(files)


def ad_bytes() -> int:
    """当前设置下广告视频的绝对体积上限（字节）。0 = 关闭。"""
    if not settings_store.get("qbit.drop_small_videos"):
        return 0
    try:
        mb = float(settings_store.get("qbit.small_video_mb") or 0)
    except (TypeError, ValueError):
        mb = 0.0
    return int(mb * 1024 * 1024) if mb > 0 else 0


async def apply_video_filter(client: qbit.QbitClient, infohash: str,
                             *, ad_max_bytes: int = 0) -> str:
    """给一个任务套用「只下视频」。返回结果标记，便于日志/测试。"""
    files = await client.files(infohash)
    if not files:
        return "no-metadata"
    skip, videos, total = plan_skip(files, ad_max_bytes=ad_max_bytes)
    if videos == 0:
        return "no-video"  # 整个种子没有视频，宁可全下也别下成空目录
    if not skip:
        return "clean"
    await client.skip_files(infohash, skip)
    ads = len(ad_ids(files, ad_max_bytes=ad_max_bytes))
    logger.info(
        "video filter %s: skip %d/%d files (%d ads)",
        infohash[:8], len(skip), total, ads,
    )
    return f"skipped {len(skip)}/{total}"


# ---- 后台轮询 ----------------------------------------------------------

LAST_TICK: float = 0.0
DONE = 0
SKIPPED = 0
RUNS = 0
LAST_ERROR: str | None = None
FAILED: set[str] = set()


def pending(limit: int = 20) -> list[str]:
    with db.session() as conn:
        rows = conn.execute(
            """SELECT DISTINCT infohash FROM download_log
               WHERE only_video=1 AND filtered_at IS NULL
                 AND status IN ('added', 'exists')
               LIMIT ?""",
            (limit,),
        ).fetchall()
    return [r["infohash"] for r in rows if r["infohash"] not in FAILED]


def requeue() -> int:
    """清掉过滤标记，下一轮 tick 会重新判定（改了阈值之后用）。"""
    FAILED.clear()
    return repo.reset_filters()


def mark_filtered(infohash: str, detail: str = "") -> None:
    with db.session() as conn:
        conn.execute(
            "UPDATE download_log SET filtered_at=? WHERE infohash=? AND filtered_at IS NULL",
            (int(time.time()), infohash),
        )


async def tick() -> int:
    global LAST_TICK, DONE, SKIPPED, RUNS, LAST_ERROR
    LAST_TICK = time.time()
    RUNS += 1
    hashes = pending()
    if not hashes:
        LAST_ERROR = None
        return 0
    limit = ad_bytes()

    client = qbit.client_from_settings()
    touched = 0
    last_error: str | None = None
    try:
        for infohash in hashes:
            try:
                result = await apply_video_filter(client, infohash, ad_max_bytes=limit)
            except Exception as exc:  # noqa: BLE001
                if "404" in str(exc):
                    # 任务已经从 qBittorrent 里删掉了。标记为已处理，否则每次重启都会再撞一次 404。
                    # 这是正常竞态，不该写进健康页的错误字段里长期显示。
                    mark_filtered(infohash, "gone")
                    continue
                last_error = str(exc)[:200]
                # 连续失败就不停重试同一个任务了，等下次刷新再加回来
                FAILED.add(infohash)
                logger.warning("video filter %s failed: %s", infohash[:8], exc)
                continue
            if result == "no-metadata":
                continue
            mark_filtered(infohash, result)
            touched += 1
            if result.startswith("skipped"):
                SKIPPED += 1
            DONE += 1
    finally:
        await client.close()
    LAST_ERROR = last_error
    return touched


async def filter_loop(interval: int = 30) -> None:
    while True:
        try:
            await tick()
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001
            logger.warning("video filter tick failed: %s", exc)
        await asyncio.sleep(interval)


def status() -> dict[str, Any]:
    return {
        "last_tick": int(LAST_TICK) if LAST_TICK else None,
        "filtered": DONE,
        "skipped_torrents": SKIPPED,
        "pending": len(pending()) if LAST_TICK else 0,
        "runs": RUNS,
        "ad_max_bytes": ad_bytes(),
        "error": LAST_ERROR,
        "enabled": bool(settings_store.get("qbit.only_video")),
    }
