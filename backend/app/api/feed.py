from __future__ import annotations

import asyncio
import hashlib
import json
import time
from typing import Any
from urllib.parse import quote

from fastapi import APIRouter, HTTPException, Query, Request, Response
from pydantic import BaseModel

from .. import covers, detail, feed, gallery, repo, settings_store

router = APIRouter()


def serialize(row: dict[str, Any]) -> dict[str, Any]:
    cover_ok = row.get("cover_status") == "ok"
    site_kind = row.get("site_kind")
    site_url = row.get("site_url")
    view_url = site_url or row["view_url"]
    if site_kind == "javdb" and not site_url:
        # 老数据没存本源详情页：至少不要把人带回 nyaa。
        # 有些标题解析不出番号（MURIKURI 这类），退到标题首词搜索。
        term = row.get("code") or row.get("code_key") or (str(row.get("title") or "").split() or [""])[0]
        if term:
            view_url = f"https://javdb.com/search?q={quote(term)}&f=all"
    return {
        "infohash": row["infohash"],
        "title": row.get("site_title") or row["title"],
        "title_zh": row.get("title_zh"),
        "title_zh_status": row.get("title_zh_status") or "pending",
        "view_url": view_url,
        "size_bytes": row.get("size_bytes") or 0,
        "seeders": row.get("seeders") or 0,
        "leechers": row.get("leechers") or 0,
        "completed": row.get("completed") or 0,
        "published_at": row.get("published_at") or 0,
        # 源站上架/发帖时间：默认「最新发布」排序用它，而不是番号发售日。
        # 站点视图优先本源记录（source_items.posted_at）。
        "posted_at": row.get("site_posted_at") or row.get("source_posted_at") or row.get("published_at") or 0,
        # 「我们第一次见到它」的时间：JavDB 会新收录很老的片，前端用它算「收录多久前」
        "first_seen": row.get("first_seen") or row.get("published_at") or 0,
        "source_kind": site_kind or row.get("source_kind"),
        # 手动发送撞到死种后，后台已登记候补；卡片按钮显示「已登记」并禁用。
        "deferred": bool(row.get("deferred_waiting")),
        # 番号站列表页的位次与抓取时间：首页按它还原站点顺序，卡片用它算「更新多久前」
        "site_rank": row.get("site_rank"),
        "site_rank_at": row.get("site_rank_at"),
        # 站点列表上写的发售日（JavDB 只有日期）。同一个种子常在 nyaa 先入库，
        # 那行的 published_at 是上传时刻；站点视图的「发行」要用这一列才跟站点一致。
        "site_release_at": row.get("site_release_at"),
        "category_id": row.get("category_id"),
        "category_name": row.get("category_name"),
        # 番号站自己的口径（有碼/無碼/歐美/FC2/動漫/榜單），跟 category_id 是两套体系
        "source_scope": row.get("source_scope"),
        "tags": [t for t in str(row.get("tags") or "").strip("|").split("|") if t],
        "maker": row.get("maker"),
        "trusted": bool(row.get("trusted")),
        "remake": bool(row.get("remake")),
        # 相对路径：子路径部署（<base href="/suk/">）时也能取到图
        "cover": f"covers/{row['infohash']}.webp?v={(row.get('cover_hash') or '')[:8]}" if cover_ok else None,
        "cover_status": row.get("cover_status") or "pending",
        "code": row.get("code"),
        "code_key": row.get("code_key"),
        # 同一份文件（同番号 + 同体积桶）的其它种子：详情页把它们收成「同尺寸 ×N」
        "payload_key": row.get("payload_key"),
        "payload_count": int(row.get("payload_count") or 1),
        "sibling_infohashes": row.get("sibling_infohashes") or [],
        "variants": int(row.get("variants") or 0),
        # JavDB 观众评分（按番号存一份，同一番号的所有版本共享）；没抓到就是 None
        "rating": row.get("rating"),
        "rating_votes": row.get("rating_votes"),
        "rating_at": row.get("rating_at"),
        "rating_status": row.get("rating_status"),
        "downloaded": bool(row.get("downloaded")),
        # added / exists = 在 qBittorrent 里；completed = 下完了；removed = 加过但后来删了
        "download_status": row.get("download_status"),
        "download_finished_at": row.get("download_finished_at"),
        # qB 自动清理任务后，这是「到底下完没有」的唯一证据（0..1）
        "download_progress": float(row.get("download_progress") or 0) or None,
        # 同一番号的其它版本下过（4K 下过、720p 也会亮标）
        "code_downloaded": bool(row.get("code_downloaded")),
        # 番号维度台账的最终状态：completed / added / removed
        "code_status": row.get("code_status"),
        # JavDB 的预售条目：发行日期在未来，展示层标一下，别让人以为时间错了
        "upcoming": bool(row.get("published_at") and row["published_at"] > int(time.time()) + 86400),
        # 点开过详情页（首页可据此隐藏已浏览）
        "viewed": bool(row.get("viewed_at")),
        "cover_w": row.get("cover_w"),
        "cover_h": row.get("cover_h"),
        "source_id": row.get("source_id"),
    }


def _etag_for(body: bytes) -> str:
    """弱 ETag：同一个 JSON 得到同一个值，gzip 之后也算同一份内容。"""
    return 'W/"' + hashlib.md5(body).hexdigest()[:32] + '"'


def _etag_matches(header: str | None, etag: str) -> bool:
    if not header:
        return False
    header = header.strip()
    if header == "*":
        return True
    target = etag[2:] if etag.startswith("W/") else etag
    for part in header.split(","):
        part = part.strip()
        if part.startswith("W/"):
            part = part[2:]
        if part == target:
            return True
    return False


@router.get("/api/feed")
async def get_feed(
    request: Request,
    page: int = Query(1, ge=1),
    limit: int = Query(48, ge=1, le=200),
    q: str = "",
    sort: str = "date",
    category: str = "",
    scope: str = "",
    min_seeders: int = 0,
    cover: str = "any",
    min_size: int = Query(0, ge=0),
    max_size: int = Query(0, ge=0),
    code: str = "",
    source_id: int = 0,
    filter: str = "",
    days: int = Query(0, ge=0, le=365),
    tag: str = "",
    maker: str = "",
    min_rating: float = Query(0, ge=0, le=5),
    max_rating: float = Query(0, ge=0, le=5),
    unrated: bool = False,
    lang: str = "",
    hide_downloaded: bool = False,
    hide_viewed: bool = False,
    include_downloaded: bool = False,
    all_versions: bool = False,
    min_year: int = Query(0, ge=0, le=2100),
    cursor: str = "",
    hide_before: int = Query(0, ge=0),
) -> Response:
    def _work() -> Response:
        # 番号站的源按「站点视图」（site_codes）筛：番号先被别的源收录，也要能在这里看到，
        # 否则首页永远缺一块，看起来就像「没有更新」。
        code_source_id = 0
        if source_id:
            from .. import sources as sources_mod

            src = sources_mod.get_source(source_id)
            if src and (src.get("kind") or "nyaa") == "javdb":
                code_source_id = source_id
        rows, total = repo.list_torrents(
            page=page, limit=limit, query=q.strip(), sort=sort,
            code_source_id=code_source_id,
            category=category, scope=scope, min_seeders=min_seeders, cover=cover,
            min_size=min_size, max_size=max_size, code=code.strip(), source_id=source_id,
            hide_downloaded=hide_downloaded,
            hide_viewed=hide_viewed,
            include_downloaded=include_downloaded,
            all_versions=all_versions,
            min_year=min_year,
            cursor=cursor,
            hide_before=hide_before,
            filter_id=filter if filter in ("0", "1", "2") else "",
            days=days,
            tag=tag.strip()[:40],
            maker=maker.strip()[:80],
            min_rating=min_rating,
            max_rating=max_rating,
            unrated=unrated,
            lang=lang if lang in ("zh", "src") else "",
        )
        # 游标：拿最后一条的排序键做下一页的起点。无限滚动用游标，不再用 page/offset，
        # 抓取插入新条目时也不会让后面的页重复或漏条。
        next_cursor = ""
        if rows and len(rows) >= limit:
            last = rows[-1]
            next_cursor = json.dumps([last.get("_k1"), last.get("_k2"), last.get("_rid")])
        payload = {
            "items": [serialize(r) for r in rows],
            "total": total,
            "page": page,
            "pages": max(1, (total + limit - 1) // limit),
            "next_cursor": next_cursor,
        }
        body = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        etag = _etag_for(body)
        headers = {
            "ETag": etag,
            # 每次都回来问一句，但内容没变就只有 304 的头
            "Cache-Control": "no-cache",
        }
        if _etag_matches(request.headers.get("if-none-match"), etag):
            return Response(status_code=304, headers=headers)
        return Response(content=body, media_type="application/json", headers=headers)

    return await asyncio.to_thread(_work)


@router.get("/api/codes/{code_key}")
async def get_code(code_key: str) -> dict[str, Any]:
    """同一番号的所有版本（按体积从大到小）。"""
    def _work() -> dict[str, Any]:
        from ..numbering import normalize_query

        key = normalize_query(code_key) or code_key.strip().upper()
        rows = repo.versions(key)
        if not rows:
            raise HTTPException(status_code=404, detail="code not found")
        return {
            "code": rows[0].get("code") or key,
            "code_key": key,
            "items": [serialize(row) for row in rows],
        }

    return await asyncio.to_thread(_work)


@router.get("/api/torrents/{infohash}")
async def get_torrent(infohash: str, refresh: bool = False) -> dict[str, Any]:
    row = await detail.fetch_detail(infohash.lower(), force=refresh)
    if not row:
        raise HTTPException(status_code=404, detail="torrent not found")
    data = serialize(row)
    data.update(
        {
            "desc_text": row.get("desc_text") or "",
            "files": json.loads(row["files_json"]) if row.get("files_json") else [],
            "magnet": row.get("magnet"),
            "submitter": row.get("submitter"),
            "torrent_url": row.get("torrent_url"),
            "images": json.loads(row["gallery_json"]) if row.get("gallery_json") else [],
            "samples": json.loads(row["samples"]) if row.get("samples") else [],
            "gallery_status": row.get("gallery_status") or "idle",
        }
    )
    return data


@router.post("/api/covers/retry")
async def retry_covers() -> dict[str, Any]:
    """把失败 / 没图的封面重新排队（图床换了策略、描述被作者补了图之后用得上）。"""
    count = covers.requeue_failed()
    return {"ok": True, "requeued": count}


@router.post("/api/torrents/{infohash}/gallery")
async def build_gallery(infohash: str, refresh: bool = False) -> dict[str, Any]:
    """把描述里的图入队。前端点开详情后调用，抓完再轮询详情即可。"""
    row = repo.get(infohash.lower())
    if not row:
        raise HTTPException(status_code=404, detail="torrent not found")
    if not settings_store.get("gallery.enabled"):
        return {"ok": False, "status": "disabled"}
    if not refresh and row.get("gallery_status") in ("ok", "empty"):
        return {"ok": True, "status": row["gallery_status"]}
    if not row.get("desc_text"):
        # 详情还没抓过，先抓一次再入队
        row = await detail.fetch_detail(infohash.lower(), force=False)
        if not row:
            raise HTTPException(status_code=404, detail="torrent not found")
    repo.set_gallery_status(row["infohash"], "pending")
    queued = gallery.enqueue(row["infohash"])
    return {"ok": True, "status": "pending", "queued": queued}


@router.post("/api/torrents/{infohash}/viewed")
async def mark_viewed(infohash: str) -> dict[str, Any]:
    """前端点开详情页时调用：记成「已浏览」，供首页的隐藏已浏览使用。"""
    if not repo.get(infohash.lower()):
        raise HTTPException(status_code=404, detail="torrent not found")
    repo.mark_viewed(infohash)
    return {"ok": True}


class ReadUptoBody(BaseModel):
    """「已读至此」：把这一屏以上的种子一次性记成已浏览。

    传 infohash 列表而不是「截止到第几条」，是因为前端列表可能被折叠（同番号留一条）、
    被筛选过，位置对服务端没有意义；hash 是唯一能对上的东西。
    """

    hashes: list[str] = []
    purge_covers: bool = True


@router.post("/api/feed/read-upto")
async def read_upto(body: ReadUptoBody) -> dict[str, Any]:
    clean = [h.strip().lower() for h in body.hashes if h and len(h.strip()) == 40][:2000]
    if not clean:
        raise HTTPException(status_code=400, detail="hashes 不能为空")

    def _work() -> tuple[int, int, int]:
        viewed = repo.mark_viewed_many(clean)
        purged = 0
        freed = 0
        if body.purge_covers:
            # 封面是本机磁盘上的 webp，几百张就是几十 MB；既然不再显示，顺手删掉
            purged, freed = covers.purge(clean)
        return viewed, purged, freed

    viewed, purged, freed = await asyncio.to_thread(_work)
    return {"ok": True, "viewed": viewed, "purged": purged, "freed_bytes": freed}


@router.post("/api/torrents/{infohash}/refresh")
async def refresh_torrent(infohash: str) -> dict[str, Any]:
    row = await detail.fetch_detail(infohash.lower(), force=True)
    if not row:
        raise HTTPException(status_code=404, detail="torrent not found")
    covers.enqueue(row["infohash"])
    return {"ok": True}


@router.post("/api/refresh")
async def refresh_feed() -> dict[str, Any]:
    return await feed.refresh_all()
