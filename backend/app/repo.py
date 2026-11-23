from __future__ import annotations

import hashlib
import json
import logging
import re
import time
from typing import Any, Iterable

from . import db
from .numbering import normalize_query, parse_code, payload_key as make_payload_key
# 这几条查询搬到了 repo_payload.py，这里再导出一次：`repo.versions(...)` 之类的
# 调用点（api/feed.py、covers.py、translate_worker.py、测试）一行都不用改。
# 折叠物化的重算入口挂在 db 上（迁移和后台循环共用同一份 SQL）
from .db import rebuild_primary  # noqa: E402,F401  （再导出：feed/maintenance 直接 repo.rebuild_primary）
from .repo_payload import (  # noqa: E402  （放在这里是为了让 import 顺序与旧文件一致）
    duplicate_codes,
    duplicate_summary,
    payload_key_of,
    payload_sibling_cover,
    payload_sibling_translation,
    payload_siblings,
)
# 同理：JavDB 观众评分的读写放在 repo_rating.py，调用点照旧写 repo.set_rating(...)
from .repo_rating import (  # noqa: E402
    codes_needing_rating,
    forget_rating,
    rating_of,
    rating_stats,
    ratings_for,
    set_rating,
    top_rated,
)

logger = logging.getLogger(__name__)

# 慢查询计数（>=100ms 记一次），给 /api/metrics 用
SLOW_QUERIES = 0
SLOW_QUERY_MS = 100.0

# 只要在 qBittorrent 里存在过就算「下过」，包括后来被删掉的（removed）。
# 不然用户清理完硬盘，卡片上的「已添加」会全部消失，看起来像从来没下过。
DONE_STATUSES = ("added", "exists", "completed", "removed")


def title_hash(title: str) -> str:
    """标题指纹：标题被源站改写时，旧译文要作废重译。"""
    return hashlib.sha1(title.strip().encode("utf-8")).hexdigest()
_STATUS_SQL = "(" + ", ".join("'" + name + "'" for name in DONE_STATUSES) + ")"


def _tag_blob(tags: Any) -> str | None:
    """把标签列表存成 `|高清|字幕|`，方便用 LIKE '%|x|%' 精确匹配。"""
    if not tags:
        return None
    if isinstance(tags, str):
        tags = [t for t in tags.split("|") if t]
    cleaned = [str(t).strip() for t in tags if str(t).strip()]
    if not cleaned:
        return None
    return "|" + "|".join(dict.fromkeys(cleaned)) + "|"


def _samples_blob(value: Any) -> str | None:
    """剧照链接存成 JSON 字符串（JavDB 详情页的 tile-item 就是原图直链）。"""
    if not value:
        return None
    if isinstance(value, str):
        return value
    try:
        return json.dumps([str(v) for v in value if v], ensure_ascii=False)
    except TypeError:
        return None


def _refresh_primary(conn, keys: Iterable[str]) -> None:
    """只重算这几个番号的「留哪一条」，供 upsert 后立刻生效。

    全表重算 1.4 万行要 150ms，放在每个源入库后跑会拖慢轮询；
    而一批新条目通常只涉及几十个番号，按 key 过滤基本是毫秒级。
    """
    keys = [k for k in dict.fromkeys(keys) if k]
    if not keys:
        return
    marks = ",".join("?" * len(keys))
    conn.execute(f"UPDATE torrents SET is_primary = 0 WHERE primary_key IN ({marks})", keys)
    conn.execute(
        f"""UPDATE torrents SET is_primary = 1 WHERE rowid IN (
                SELECT rowid FROM (
                    SELECT rowid, ROW_NUMBER() OVER (
                        PARTITION BY primary_key
                        ORDER BY seeders DESC, size_bytes DESC, rowid) AS rn
                      FROM torrents WHERE primary_key IN ({marks}))
                 WHERE rn = 1)""",
        keys,
    )


def _sort_added(item: dict[str, Any], now: int) -> int:
    """「最新入库」的排序键：站点位次时间 > 首次见到 > 发布时刻。

    与 db._migrate 里的 COALESCE(site_rank_at, first_seen, published_at) 等价，
    改成真实列是为了能建索引（表达式排序 1.9 秒，索引后 0.0 秒）。
    """
    rank_at = item.get("site_rank_at")
    if not rank_at and item.get("site_rank") is not None:
        rank_at = now
    return int(rank_at or now or item.get("published_at") or 0)


def upsert_items(
    items: Iterable[dict[str, Any]], source_id: int | None = None
) -> list[str]:
    """Insert new torrents, refresh volatile fields. Returns newly added hashes."""
    items = list(items)
    now = int(time.time())
    new_hashes: list[str] = []
    with db.session() as conn:
        for item in items:
            code, code_key = parse_code(item["title"]) or (None, None)
            thash = title_hash(item["title"])
            exists = conn.execute(
                "SELECT 1 FROM torrents WHERE infohash=?", (item["infohash"],)
            ).fetchone()
            if not exists:
                new_hashes.append(item["infohash"])
                conn.execute(
                    """INSERT INTO torrents (
                        infohash, title, view_url, torrent_url, magnet, category_id, category_name,
                        code, code_key, size_bytes, seeders, leechers, completed, published_at,
                        trusted, remake, first_seen, last_seen, source_id, desc_text, tags, maker, samples,
                        title_src_hash, title_zh_status, site_rank, site_rank_at, payload_key,
                        primary_key, sort_added)
                       VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                    (
                        item["infohash"], item["title"], item["view_url"], item.get("torrent_url"),
                        item.get("magnet"), item.get("category_id"), item.get("category_name"),
                        code, code_key,
                        item.get("size_bytes", 0), item.get("seeders", 0), item.get("leechers", 0),
                        item.get("completed", 0), item["published_at"],
                        1 if item.get("trusted") else 0, 1 if item.get("remake") else 0,
                        now, now, source_id, item.get("desc_text"),
                        _tag_blob(item.get("tags")), item.get("maker"), _samples_blob(item.get("samples")),
                        thash, "pending",
                        item.get("site_rank"), item.get("site_rank_at") or (now if item.get("site_rank") is not None else None),
                        make_payload_key(code_key, item["infohash"], item.get("size_bytes", 0)),
                        item.get("code_key") or code_key or f"h:{item['infohash']}",
                        _sort_added(item, now),
                    ),
                )
            else:
                conn.execute(
                    """UPDATE torrents SET title=?, seeders=?, leechers=?, completed=?, last_seen=?,
                           code=COALESCE(?, code), code_key=COALESCE(?, code_key),
                           desc_text=COALESCE(desc_text, ?),
                           tags=COALESCE(?, tags), maker=COALESCE(?, maker),
                           samples=COALESCE(?, samples),
                           category_id=CASE WHEN source_id = ? OR category_id IS NULL
                                            THEN COALESCE(?, category_id) ELSE category_id END,
                           category_name=CASE WHEN source_id = ? OR category_name IS NULL
                                              THEN COALESCE(?, category_name) ELSE category_name END,
                           site_rank=COALESCE(?, site_rank),
                           site_rank_at=CASE WHEN ? IS NULL THEN site_rank_at ELSE ? END,
                           source_id=COALESCE(source_id, ?),
                           title_zh=CASE WHEN COALESCE(title_src_hash,'')=? THEN title_zh ELSE NULL END,
                           title_zh_status=CASE WHEN COALESCE(title_src_hash,'')=?
                               THEN COALESCE(title_zh_status,'pending') ELSE 'pending' END,
                           title_zh_attempts=CASE WHEN COALESCE(title_src_hash,'')=?
                               THEN COALESCE(title_zh_attempts,0) ELSE 0 END,
                           title_src_hash=?,
                           payload_key=COALESCE(?, payload_key),
                           primary_key=COALESCE(?, primary_key),
                           sort_added=COALESCE(?, sort_added)
                       WHERE infohash=?""",
                    (
                        item["title"], item.get("seeders", 0), item.get("leechers", 0),
                        item.get("completed", 0), now, code, code_key,
                        item.get("desc_text"), _tag_blob(item.get("tags")), item.get("maker"),
                        _samples_blob(item.get("samples")),
                        source_id, item.get("category_id"),
                        source_id, item.get("category_name"),
                        item.get("site_rank"), item.get("site_rank"), item.get("site_rank_at") or now,
                        source_id,
                        thash, thash, thash, thash,
                        make_payload_key(code_key, item["infohash"], item.get("size_bytes", 0)),
                        code_key or item.get("code_key") or f"h:{item['infohash']}",
                        _sort_added(item, now),
                        item["infohash"],
                    ),
                )
        # 折叠物化：本批涉及的番号重算「留哪一条」。全表重算 150ms，
        # 这里只碰本批的几十个 key，毫秒级，入库后首页立刻正确。
        _refresh_primary(
            conn,
            [(parse_code(it["title"]) or (None, None))[1] or f"h:{it['infohash']}" for it in items],
        )
    if source_id:
        # 多对多：同一个种子被「最新 / 榜单 / 标签页」都抓到时要能同时出现在各自源里
        with db.session() as conn:
            conn.executemany(
                "INSERT OR IGNORE INTO source_items(source_id, infohash, first_at) VALUES (?,?,?)",
                [(source_id, item["infohash"], now) for item in items],
            )
    if source_id:
        ranked = []
        for item in items:
            key = (parse_code(item["title"]) or (None, None))[1] or item.get("code_key")
            if key and item.get("site_rank") is not None:
                ranked.append((
                    key, item["site_rank"], item.get("site_rank_at") or now,
                    item.get("site_release_at"),
                ))
        if ranked:
            with db.session() as conn:
                conn.executemany(
                    """INSERT INTO site_codes (code_key, source_id, site_rank, site_rank_at,
                                                first_at, release_at)
                       VALUES (?,?,?,?,?,?)
                       ON CONFLICT(code_key, source_id) DO UPDATE SET
                           site_rank=excluded.site_rank,
                           site_rank_at=excluded.site_rank_at,
                           release_at=COALESCE(excluded.release_at, site_codes.release_at)""",
                    [(key, source_id, rank, at, at, rel) for key, rank, at, rel in ranked],
                )
    return new_hashes


def touch_site_ranks(pairs: Iterable[tuple[str, int]], at: int | None = None,
                    source_id: int | None = None, category_id: str | None = None,
                    category_name: str | None = None) -> int:
    """记下条目在番号站列表页的位次（0 = 第一页第一条）。

    站点会不断把老条目重新顶到首页，所以「最新」不能只靠 first_seen。
    被 has_code / skip_codes 跳过、没进详情页的条目也要更新，否则它们的位次永远停在上一次。
    """
    now = int(at or time.time())
    # pairs 允许 (番号, 位次) 或 (番号, 位次, 发售日)：站点列表上那天的日期就是发售日，
    # 同一个番号先在 nyaa 入库时那行只有「上传时刻」，站点视图要靠这一列才跟站点对得上。
    rows: list[tuple[int, int, str, int | None]] = []
    for pair in pairs:
        code, rank = pair[0], pair[1]
        release = pair[2] if len(pair) > 2 else None
        text = str(code or "").strip()
        if not text:
            continue
        parsed = parse_code(text)
        key = parsed[1] if parsed else normalize_query(text)
        if not key:
            continue
        try:
            rows.append((int(rank), now, key, int(release) if release else None))
        except (TypeError, ValueError):
            continue
    if not rows:
        return 0
    with db.session() as conn:
        # 位次只写 site_codes（按源隔离）。以前顺手 UPDATE torrents 会让 nyaa 那边
        # 的同一行也带上「JavDB 第 N 位 + 刚更新」，nyaa 视图的卡片就变成「更新 刚刚」。
        if source_id and not category_name:
            # 调用方没给分类就按来源自己的 scope 补（JavDB：有碼/無碼），
            # 免得站内条目落到 nyaa 的「Real Life - Videos」上
            from .sites import JD_SCOPE_LABEL

            src = conn.execute(
                "SELECT kind, params FROM sources WHERE id = ?", (source_id,)
            ).fetchone()
            if src and src["kind"] == "javdb":
                try:
                    scope = str((json.loads(src["params"] or "{}") or {}).get("scope") or "censored")
                except ValueError:
                    scope = "censored"
                category_id = category_id or scope
                category_name = JD_SCOPE_LABEL.get(scope)
        if source_id:
            # 站点视图：不管这个番号当初是从哪个源入库的，它出现在 JavDB 首页就算数
            conn.executemany(
                """INSERT INTO site_codes (code_key, source_id, site_rank, site_rank_at, first_at,
                                          category_id, category_name, release_at)
                   VALUES (?,?,?,?,?,?,?,?)
                   ON CONFLICT(code_key, source_id) DO UPDATE SET
                       site_rank=excluded.site_rank,
                       site_rank_at=excluded.site_rank_at,
                       category_id=COALESCE(excluded.category_id, site_codes.category_id),
                       category_name=COALESCE(excluded.category_name, site_codes.category_name),
                       release_at=COALESCE(excluded.release_at, site_codes.release_at)""",
                [
                    (key, source_id, rank, now, now, category_id or None, category_name or None, release)
                    for rank, _at, key, release in rows
                ],
            )
    return len(rows)


def list_torrents(
    *,
    page: int = 1,
    limit: int = 48,
    query: str = "",
    sort: str = "date",
    category: str = "",
    min_seeders: int = 0,
    cover: str = "any",
    min_size: int = 0,
    max_size: int = 0,
    code: str = "",
    source_id: int = 0,
    filter_id: str = "",
    days: int = 0,
    tag: str = "",
    maker: str = "",
    lang: str = "",
    hide_downloaded: bool = False,
    hide_viewed: bool = False,
    include_downloaded: bool = False,
    code_source_id: int = 0,
    all_versions: bool = False,
    min_year: int = 0,
    cursor: str = "",
    hide_before: int = 0,
) -> tuple[list[dict[str, Any]], int]:
    where: list[str] = []
    # 番号站要按「站点视图」筛：番号先被 nyaa 收录也一样要出现在 JavDB 这个源里，
    # 否则用户点开 JavDB 只看到「第一次入库时正好来自 JavDB」的那一小撮。
    join = ""
    join_params: list[Any] = []
    if code_source_id:
        join = " LEFT JOIN site_codes sc ON sc.code_key = t.code_key AND sc.source_id = ?"
        join_params.append(code_source_id)
    # 观众评分按番号 JOIN 进来（1:1，不影响下面的折叠窗口函数，也不改 total 口径）。
    # 没有 code_key 的行（素人 / 无码散图）天然 JOIN 不上，也就没有评分，符合预期。
    join += " LEFT JOIN code_ratings cr ON cr.code_key = t.code_key"
    params: list[Any] = []
    if query:
        from .numbering import normalize_query

        like = f"%{query}%"
        # 用户可能把番号连写（fc2ppv5004007）或带分隔符（FC2-PPV-5004007），两种都要能命中
        code_key = normalize_query(query)
        key_like = f"%{code_key}%" if code_key else "\u0000"
        stripped = query.strip()
        if db.FTS_ENABLED and len(stripped) >= 3:
            # 走 trigram 索引做子串匹配。注意不能写成
            #   rowid IN (...) OR infohash LIKE '%x%' OR code_key LIKE '%x%'
            # —— LIKE 那两个分支用不上索引，会把整表扫一遍，FTS 反而更慢。
            # 所以这里每个分支都必须能走索引：FTS 索引 / 主键等值 / code_key 范围。
            phrase = '"' + stripped.replace('"', '""') + '"'
            branches = ["t.rowid IN (SELECT rowid FROM torrents_fts WHERE torrents_fts MATCH ?)"]
            params.append(phrase)
            if re.fullmatch(r"[0-9a-fA-F]{40}", stripped):
                branches.append("infohash = ?")
                params.append(stripped.lower())
            if code_key:
                branches.append("(t.code_key >= ? AND t.code_key < ?)")
                params += [code_key, code_key + "\uffff"]
            where.append("(" + " OR ".join(branches) + ")")
        else:
            # 短查询（<3 字，如「巨乳」）走不了 trigram，用 LIKE 兜底；译文也要能搜到
            where.append("(t.title LIKE ? OR t.title_zh LIKE ? OR t.infohash LIKE ? OR t.code_key LIKE ?)")
            params += [like, like, like, key_like]
    if filter_id == "2":
        # Trusted only：站点只给可信发布者的条目
        where.append("trusted = 1")
    elif filter_id == "1":
        # No remakes：排除重制版（列表页/ RSS 的 nyaa:remake）
        where.append("COALESCE(remake, 0) = 0")
    if category:
        # 站点视图里分类要用来源自己的口径（JavDB 有碼/無碼），不是种子原始来源的 nyaa 分类
        col = "COALESCE(sc.category_id, t.category_id)" if code_source_id else "category_id"
        # 父分类（`2_0`）在站点里不会出现在条目的 categoryId 上，按前缀匹配整棵子树
        if category.endswith("_0"):
            where.append(f"{col} LIKE ?")
            params.append(category.split("_")[0] + "_%")
        else:
            where.append(f"{col} = ?")
            params.append(category)
    if min_seeders > 0:
        where.append("seeders >= ?")
        params.append(min_seeders)
    if min_size > 0:
        where.append("size_bytes >= ?")
        params.append(min_size)
    if max_size > 0:
        where.append("size_bytes <= ?")
        params.append(max_size)
    if tag:
        # tags 存成 |高清|字幕|，用两侧竖线保证是整词匹配（否则「巨」会命中「巨乳」）
        where.append("tags LIKE ?")
        params.append(f"%|{tag}|%")
    if maker:
        where.append("maker = ?")
        params.append(maker)
    if code:
        where.append("t.code_key = ?")
        params.append(code)
    if code_source_id:
        # 站点视图只显示「这个源自己抓到的种子」：番号出现在站点列表里、但当初是别的源
        # 入库的（nyaa 先发过），要等本源的详情页抓回来再出现——否则 JavDB 分类里会
        # 冒出 nyaa 的标题和做种数，看起来像抓串了源
        # 一个种子可以同时出现在多个源里（JavDB 的「最新」和「榜单/标签页」大量重叠），
        # 归属看 source_items 映射，而不是 torrents.source_id（那只是「第一个见到它的源」）
        where.append(
            "EXISTS(SELECT 1 FROM source_items si WHERE si.infohash = t.infohash AND si.source_id = ?)"
        )
        params.append(code_source_id)

    elif source_id:
        where.append(
            "EXISTS(SELECT 1 FROM source_items si WHERE si.infohash = t.infohash AND si.source_id = ?)"
        )
        params.append(source_id)
    if min_year:
        # 只要这年（含）以后发售的片：JavDB 的「最新」里混着被补种的老片
        import time as _time

        where.append("t.published_at >= ?")
        params.append(int(_time.mktime((min_year, 1, 1, 0, 0, 0, 0, 0, -1))))

    if days > 0:
        # 「最近 N 天」按「我们什么时候第一次见到它」算：JavDB 会新收录十几年前的老片，
        # 用发行日期算的话这些刚入库的条目会被判成「很久以前」而筛掉。
        # nyaa 的「时间」就是发布/回溯到的日期；番号站（kind != nyaa）用收录时间，
        # 否则 JavDB 新收录的老片会被「最近 24 小时」筛掉。
        where.append(
            """(CASE WHEN COALESCE((SELECT s.kind FROM sources s WHERE s.id = t.source_id), '')
                          = 'nyaa' THEN t.published_at
                     ELSE COALESCE(t.first_seen, t.published_at) END) >= ?"""
        )
        params.append(int(time.time()) - days * 86400)
    if lang == "zh":
        where.append("title_zh IS NOT NULL AND title_zh != ''")
    if hide_viewed:
        where.append("viewed_at IS NULL")
    if not include_downloaded:
        # 台账里的番号默认整条不显示（blocked=1 才算；用户解除后 blocked=0 就放出来）。
        # 没有番号的种子继续用 download_log 的 infohash 判定，避免误伤。
        where.append(
            """NOT EXISTS (SELECT 1 FROM downloaded_codes dc
                            WHERE dc.blocked = 1 AND dc.code_key = t.code_key
                              AND dc.last_at < ?)
                AND (t.code_key IS NOT NULL
                     OR NOT EXISTS (SELECT 1 FROM download_log d
                                     WHERE d.infohash = t.infohash AND d.status IN """
            + _STATUS_SQL
            + """))"""
        )
        # hide_before = 打开这一页的时间：只隐藏「上次刷新之前」就下载过的番号。
        # 滚动过程中刚点的下载继续显示（带绿色「已添加」），下次刷新页面才消失——
        # 既符合直觉，也不会因为列表突然变短让后面的页错位。
        params.append(hide_before or 2**31 - 1)
    elif hide_downloaded:
        # 兼容老链接 ?hide=1：只按「自己这个种子下过」挡，不看番号
        where.append(
            f"""NOT EXISTS (SELECT 1 FROM download_log d
                            WHERE d.infohash = t.infohash AND d.status IN {_STATUS_SQL})"""
        )
    if cover == "yes":
        where.append("cover_status = 'ok'")
    elif cover == "no":
        where.append("cover_status <> 'ok'")
    clause = (" WHERE " + " AND ".join(where)) if where else ""

    # 排序键 + 游标：无限滚动不能用 OFFSET——抓取一插新种子，整页就往下错位，
    # 下一页会把上一页末尾的条目再发一遍（用户看到的就是「滚动时又出现一遍」）。
    # 这里把排序用的列显式选出来（_k1/_k2/_rid），翻页时按「上一页最后一条」做
    # 字典序比较，插入/删除都不会让后面的页错位。
    if sort == "added":
        if code_source_id:
            keys = [
                ("COALESCE(sc.site_rank_at, t.site_rank_at, t.first_seen, t.published_at)", "desc"),
                ("COALESCE(sc.site_rank, t.site_rank, 1000000)", "asc"),
                ("t.rowid", "asc"),
            ]
        else:
            keys = [
                ("t.sort_added", "desc"),
                ("COALESCE(t.site_rank, 1000000)", "asc"),
                ("t.rowid", "asc"),
            ]
    elif sort == "seeders":
        keys = [("t.seeders", "desc"), ("t.published_at", "desc"), ("t.rowid", "desc")]
    elif sort == "leechers":
        keys = [("t.leechers", "desc"), ("t.published_at", "desc"), ("t.rowid", "desc")]
    elif sort == "size":
        keys = [("t.size_bytes", "desc"), ("t.rowid", "desc")]
    elif sort == "rating":
        # COALESCE(-1)：没有评分的排最后，别让 NULL 钻到前面；同分看人数，
        # 4.5/3000 人 比 4.5/3 人 更可信
        keys = [
            ("COALESCE(cr.score, -1)", "desc"),
            ("COALESCE(cr.votes, 0)", "desc"),
            ("t.rowid", "desc"),
        ]
    else:
        keys = [("t.published_at", "desc"), ("t.rowid", "desc")]
    dirs = [d for _e, d in keys]
    while len(keys) < 3:
        keys.append(("t.rowid", dirs[-1]))
        dirs.append(dirs[-1])
    order = ", ".join(
        f"x._{name} {d.upper()}" for name, d in zip(("k1", "k2", "rid"), dirs)
    )
    key_cols = (
        f", {keys[0][0]} AS _k1, {keys[1][0]} AS _k2, t.rowid AS _rid"
    )

    cursor_where = ""
    cursor_params: list[Any] = []
    if cursor:
        try:
            vals = [int(v) for v in json.loads(cursor)]
            if len(vals) != 3:
                raise ValueError
        except (ValueError, TypeError, json.JSONDecodeError):
            vals = []
        if vals:
            names = ("_k1", "_k2", "_rid")
            parts = []
            for i in range(3):
                eq = [f"x.{names[j]} = ?" for j in range(i)]
                op = "<" if dirs[i] == "desc" else ">"
                parts.append("(" + " AND ".join(eq + [f"x.{names[i]} {op} ?"]) + ")")
            cursor_where = " AND (" + " OR ".join(parts) + ")"
            cursor_params = []
            for i in range(3):
                cursor_params.extend(vals[:i] + [vals[i]])

    offset = max(0, (page - 1) * limit)
    site_cols = ""
    if code_source_id:
        site_cols = """,
                       sc.category_id AS site_category_id,
                       sc.category_name AS site_category_name,
                       sc.site_rank AS _sc_rank,
                       sc.site_rank_at AS _sc_rank_at,
                       sc.release_at AS site_release_at"""

    # 同一个番号常有 4K / 中字 / 720p 好几个种子（不同来源各发一遍）。默认按番号
    # 折叠成一张卡：留做种最多的那条，其余在详情弹窗的「版本」里。不折叠的话，
    # 同一部片会在相邻几页反复出现，翻页时看着像「上一页又回来了」。
    # 折叠必须在过滤之后的集合里做，否则「≥5GB」这类筛选会把整部片一起筛掉
    # （做种最多的那条是大体积、但被别的过滤条件挡掉时尤其明显）。
    # 折叠成一张卡：同番号只留做种最多的一条。
    #
    # 快路径：查询没有任何「行级条件」时，直接用物化好的 is_primary（写入期由
    # db.rebuild_primary / _refresh_primary 维护）。首页默认视图就是这条路，
    # 1.4 万行从 1.0 秒降到 0.2 秒。
    #
    # 慢路径：一旦带了体积/做种/标签/关键词/封面/已读这类行级条件，折叠就必须
    # 发生在**过滤之后**——否则「≥10GB」会把代表行（做种多的那条，往往是小体积）
    # 之外的兄弟整条筛掉，用户看到空列表。这时回退窗口函数，行为与优化前一致。
    row_level = bool(
        query or category or min_seeders or min_size or max_size or code
        or tag or maker or lang or days or min_year or filter_id
        or source_id or code_source_id
        or (cover and cover != "any") or hide_viewed
    )
    fast = not all_versions and not row_level
    rn_col = ""
    if not fast:
        rn_col = """,
                   ROW_NUMBER() OVER (
                       PARTITION BY COALESCE(t.code_key, 'h:' || t.infohash)
                       ORDER BY t.seeders DESC, t.size_bytes DESC, t.rowid ASC) AS _rn"""
    rating_cols = """,
                      cr.score AS rating, cr.votes AS rating_votes, cr.at AS rating_at, cr.status AS rating_status"""
    src = f"SELECT t.*{site_cols}{rating_cols}{rn_col}{key_cols} FROM torrents t{join}{clause}"
    pick = "" if all_versions else (" AND x.is_primary = 1" if fast else " AND x._rn = 1")

    global SLOW_QUERIES
    started = time.perf_counter()
    with db.session() as conn:
        if all_versions:
            total = conn.execute(
                f"SELECT COUNT(*) AS c FROM ({src}) x", join_params + params
            ).fetchone()["c"]
        else:
            # 折叠模式下总数 = 过滤后的番号数（没有番号的按 infohash 各算一条），
            # 比再跑一遍窗口函数快十几倍
            total = conn.execute(
                f"""SELECT COUNT(*) AS c FROM (
                        SELECT 1 FROM torrents t{join}{clause}
                         GROUP BY COALESCE(t.code_key, 'h:' || t.infohash))""",
                join_params + params,
            ).fetchone()["c"]
        rows = conn.execute(
            f"""SELECT x.*, EXISTS(SELECT 1 FROM download_log d WHERE d.infohash=x.infohash
                                   AND d.status IN {_STATUS_SQL}) AS downloaded,
                       (SELECT d.status FROM download_log d
                         WHERE d.infohash = x.infohash
                         ORDER BY d.added_at DESC, d.rowid DESC LIMIT 1) AS download_status,
                       (SELECT d.finished_at FROM download_log d
                         WHERE d.infohash = x.infohash AND d.finished_at IS NOT NULL
                         ORDER BY d.added_at DESC, d.rowid DESC LIMIT 1) AS download_finished_at,
                       EXISTS(SELECT 1 FROM downloaded_codes dc
                               WHERE dc.code_key IS NOT NULL AND dc.code_key = x.code_key) AS code_downloaded,
                       (SELECT COUNT(*) FROM torrents v
                         WHERE v.code_key IS NOT NULL AND v.code_key = x.code_key) AS variants,
                       (SELECT s.kind FROM sources s WHERE s.id = x.source_id) AS source_kind
                FROM ({src}) x WHERE 1=1{pick}{cursor_where} ORDER BY {order} LIMIT ?{"" if cursor_where else " OFFSET ?"}""",
            [*join_params, *params, *cursor_params, limit, *([] if cursor_where else [offset])],
        ).fetchall()
    if code_source_id:
        # 站点视图：分类按来源口径显示（有碼/無碼），别把 nyaa 的「Real Life - Videos」带进来；
        # 位次/更新也一律用本源的 site_codes——同一个种子可能先在 nyaa 入库，
        # torrents.site_rank_at 是「nyaa 那行」的时间，拿它当「站点更新」就串味了。
        rows = [
            {
                **dict(r),
                "category_id": r["site_category_id"] or r["category_id"],
                "category_name": r["site_category_name"] or r["category_name"],
                "site_rank": r["_sc_rank"] if r["_sc_rank"] is not None else r["site_rank"],
                "site_rank_at": r["_sc_rank_at"] if r["_sc_rank_at"] is not None else r["site_rank_at"],
            }
            for r in rows
        ]
    elapsed_ms = (time.perf_counter() - started) * 1000
    if elapsed_ms >= SLOW_QUERY_MS:
        SLOW_QUERIES += 1
        logger.warning(
            "slow query list_torrents %.0f ms (q=%r sort=%s page=%s limit=%s)",
            elapsed_ms, query, sort, page, limit,
        )
    return [dict(r) for r in rows], int(total)


def source_counts() -> dict[int, int]:
    """每个订阅源在库里有多少条（首页源切换条用）。"""
    with db.session() as conn:
        rows = conn.execute(
            """SELECT si.source_id, COUNT(*) AS c FROM source_items si
                 JOIN torrents t ON t.infohash = si.infohash
                GROUP BY si.source_id"""
        ).fetchall()
    return {int(r["source_id"]): int(r["c"]) for r in rows}


def category_counts() -> dict[str, int]:
    """库里有几条属于各分类（给分类下拉显示数量）。"""
    with db.session() as conn:
        rows = conn.execute(
            "SELECT category_id, COUNT(*) AS c FROM torrents WHERE category_id IS NOT NULL GROUP BY category_id"
        ).fetchall()
    return {r["category_id"]: int(r["c"]) for r in rows}


def versions(code_key: str) -> list[dict[str, Any]]:
    """同一番号的所有版本，按体积从大到小。"""
    with db.session() as conn:
        rows = conn.execute(
            f"""SELECT t.*, EXISTS(SELECT 1 FROM download_log d WHERE d.infohash=t.infohash
                                   AND d.status IN {_STATUS_SQL}) AS downloaded,
                       (SELECT d.status FROM download_log d
                         WHERE d.infohash = t.infohash
                         ORDER BY d.added_at DESC, d.rowid DESC LIMIT 1) AS download_status,
                       (SELECT d.finished_at FROM download_log d
                         WHERE d.infohash = t.infohash AND d.finished_at IS NOT NULL
                         ORDER BY d.added_at DESC, d.rowid DESC LIMIT 1) AS download_finished_at,
                       EXISTS(SELECT 1 FROM torrents v JOIN download_log d
                                ON d.infohash = v.infohash
                               WHERE v.code_key IS NOT NULL AND v.code_key = t.code_key
                                 AND d.status IN {_STATUS_SQL}) AS code_downloaded
                FROM torrents t WHERE t.code_key = ? ORDER BY t.size_bytes DESC""",
            (code_key,),
        ).fetchall()
    items = [dict(row) for row in rows]
    # 同一个 payload_key 的行其实是同一份文件（不同站/不同人重发），
    # 前端据此把「同尺寸 ×N」收成一组，别让人以为有 N 个不同版本。
    groups: dict[str, list[str]] = {}
    for row in items:
        key = row.get("payload_key")
        if key:
            groups.setdefault(key, []).append(row["infohash"])
    for row in items:
        key = row.get("payload_key")
        mates = [h for h in groups.get(key, []) if h != row["infohash"]] if key else []
        row["sibling_infohashes"] = mates
        row["payload_count"] = len(mates) + 1 if key else 1
    return items


def get(infohash: str) -> dict[str, Any] | None:
    with db.session() as conn:
        row = conn.execute("SELECT * FROM torrents WHERE infohash=?", (infohash,)).fetchone()
        if not row:
            return None
        data = dict(row)
        if data.get("source_id"):
            kind = conn.execute(
                "SELECT kind FROM sources WHERE id=?", (data["source_id"],)
            ).fetchone()
            data["source_kind"] = kind["kind"] if kind else None
        data["downloaded"] = bool(
            conn.execute(
                f"SELECT 1 FROM download_log WHERE infohash=? AND status IN {_STATUS_SQL}",
                (infohash,),
            ).fetchone()
        )
        last = conn.execute(
            """SELECT status, finished_at FROM download_log WHERE infohash=?
               ORDER BY added_at DESC, rowid DESC LIMIT 1""",
            (infohash,),
        ).fetchone()
        data["download_status"] = last["status"] if last else None
        done = conn.execute(
            "SELECT 1 FROM download_log WHERE infohash=? AND finished_at IS NOT NULL LIMIT 1",
            (infohash,),
        ).fetchone()
        data["download_finished_at"] = 1 if done else None
        code_key = data.get("code_key")
        sibling = None
        if code_key:
            sibling = conn.execute(
                "SELECT 1 FROM downloaded_codes WHERE code_key = ? LIMIT 1", (code_key,)
            ).fetchone()
        data["code_downloaded"] = bool(sibling)
    return data


def save_detail(infohash: str, *, desc_text: str, files: list[dict[str, str]],
                magnet: str | None, submitter: str | None) -> None:
    with db.session() as conn:
        conn.execute(
            """UPDATE torrents SET desc_text=?, files_json=?, magnet=COALESCE(?, magnet),
                   submitter=COALESCE(?, submitter), detail_at=? WHERE infohash=?""",
            (desc_text, json.dumps(files, ensure_ascii=False), magnet, submitter,
             int(time.time()), infohash),
        )


def set_cover(infohash: str, *, url: str | None, path: str | None, status: str,
              width: int | None = None, height: int | None = None) -> None:
    with db.session() as conn:
        conn.execute(
            """UPDATE torrents SET cover_url=?, cover_path=?, cover_status=?,
                   cover_w=COALESCE(?, cover_w), cover_h=COALESCE(?, cover_h)
               WHERE infohash=?""",
            (url, path, status, width, height, infohash),
        )


def set_gallery(infohash: str, images: list[dict[str, Any]], status: str) -> None:
    with db.session() as conn:
        conn.execute(
            "UPDATE torrents SET gallery_json=?, gallery_status=?, gallery_at=? WHERE infohash=?",
            (json.dumps(images, ensure_ascii=False) if images else None, status, int(time.time()), infohash),
        )


def set_gallery_status(infohash: str, status: str) -> None:
    with db.session() as conn:
        conn.execute("UPDATE torrents SET gallery_status=? WHERE infohash=?", (status, infohash))


def skip_covers(hashes: Iterable[str]) -> int:
    """把一批种子的封面直接标成「没有配图」。

    非 sukebei 的源（Knaben / TPB / 通用 RSS）给的是外站详情页：要么被
    Cloudflare 拦，要么干脆是 .torrent 直链，抓不出封面。与其让队列对每条
    发两轮请求再判失败（95 条要跑半小时），不如入库时一次标掉。
    """
    rows = list(hashes)
    if not rows:
        return 0
    marks = ",".join("?" * len(rows))
    with db.session() as conn:
        cur = conn.execute(
            f"""UPDATE torrents SET cover_status='none'
                 WHERE infohash IN ({marks}) AND COALESCE(cover_status,'pending') IN ('pending','idle')""",
            rows,
        )
        return cur.rowcount


def set_cover_status(infohash: str, status: str) -> None:
    with db.session() as conn:
        conn.execute("UPDATE torrents SET cover_status=? WHERE infohash=?", (status, infohash))


def fail_cover(infohash: str) -> str:
    with db.session() as conn:
        conn.execute("UPDATE torrents SET cover_attempts=cover_attempts+1 WHERE infohash=?",
                     (infohash,))
        row = conn.execute(
            "SELECT cover_attempts FROM torrents WHERE infohash=?", (infohash,)
        ).fetchone()
        attempts = row["cover_attempts"] if row else 99
        status = "missing" if attempts >= 2 else "pending"
        conn.execute("UPDATE torrents SET cover_status=? WHERE infohash=?", (status, infohash))
    return status


def reset_covers() -> list[str]:
    """把「失败 / 确认没图」的封面打回 pending，交给封面 worker 重抓。"""
    with db.session() as conn:
        rows = conn.execute(
            "SELECT infohash FROM torrents WHERE cover_status IN ('missing','none')"
        ).fetchall()
        conn.execute(
            "UPDATE torrents SET cover_status='pending', cover_attempts=0 "
            "WHERE cover_status IN ('missing','none')"
        )
    return [r["infohash"] for r in rows]


def pending_covers(limit: int = 200) -> list[str]:
    with db.session() as conn:
        rows = conn.execute(
            """SELECT infohash FROM torrents
               WHERE cover_status='pending' AND cover_attempts < 2
               ORDER BY published_at DESC LIMIT ?""",
            (limit,),
        ).fetchall()
    return [r["infohash"] for r in rows]


def count_pending_covers() -> int:
    with db.session() as conn:
        row = conn.execute(
            "SELECT COUNT(*) AS n FROM torrents WHERE cover_status='pending'"
        ).fetchone()
    return int(row["n"] if row else 0)


def published_map(hashes: Iterable[str]) -> dict[str, int]:
    """批量取发布时间，给封面队列排优先级用（新种子先抓）。"""
    items = [h for h in hashes if h]
    if not items:
        return {}
    marks = ",".join("?" * len(items))
    with db.session() as conn:
        rows = conn.execute(
            f"SELECT infohash, published_at FROM torrents WHERE infohash IN ({marks})",
            items,
        ).fetchall()
    return {r["infohash"]: int(r["published_at"] or 0) for r in rows}


def has_code_in_source(code: str, source_id: int) -> bool:
    """这个番号在本源里是否已经有种子（按源判重，别的源有不算）。"""
    from .numbering import normalize_query

    key = normalize_query(code)
    if not key or not source_id:
        return False
    with db.session() as conn:
        return conn.execute(
            """SELECT 1 FROM torrents t
                 JOIN source_items si ON si.infohash = t.infohash AND si.source_id = ?
                WHERE t.code_key = ? LIMIT 1""",
            (source_id, key),
        ).fetchone() is not None


def codes_in_source(source_id: int) -> set[str]:
    """该源已有的全部番号（一次取回，供列表页判重时查内存 set）。

    `has_code_in_source` 是「一条一次查询」，一页 60 条、六页就是 360 次往返；
    抓一轮 9 个 javdb 源等于几千次 DB 调用。这里一次取回整源番号，查 set 即可。
    """
    if not source_id:
        return set()
    with db.session() as conn:
        return {
            row["code_key"]
            for row in conn.execute(
                """SELECT DISTINCT t.code_key FROM torrents t
                     JOIN source_items si ON si.infohash = t.infohash AND si.source_id = ?
                    WHERE t.code_key IS NOT NULL AND t.code_key != ''""",
                (source_id,),
            )
        }


def has_code(code: str) -> bool:
    """这个番号是否已经在库里（用来避免重复抓详情页）。"""
    from .numbering import normalize_query

    key = normalize_query(code)
    if not key:
        return False
    with db.session() as conn:
        return conn.execute("SELECT 1 FROM torrents WHERE code_key=? LIMIT 1", (key,)).fetchone() is not None


def magnet_for(infohash: str) -> str | None:
    with db.session() as conn:
        row = conn.execute("SELECT magnet FROM torrents WHERE infohash=?", (infohash,)).fetchone()
    return row["magnet"] if row else None


def reset_filters() -> int:
    """把还在下/已下完的任务标回「未过滤」，让 video filter 重新套一遍。"""
    with db.session() as conn:
        cur = conn.execute(
            "UPDATE download_log SET filtered_at=NULL WHERE status IN ('added', 'exists')"
        )
        return cur.rowcount


def log_download(infohash: str, *, qbit_hash: str | None, savepath: str, category: str,
                 status: str, error: str | None = None, only_video: bool = False) -> None:
    with db.session() as conn:
        conn.execute(
            """INSERT INTO download_log(
                   infohash, qbit_hash, savepath, category, added_at, status, error, only_video)
               VALUES(?,?,?,?,?,?,?,?)""",
            (infohash, qbit_hash, savepath, category, int(time.time()), status, error,
             1 if only_video else 0),
        )


def mark_removed(infohash: str) -> None:
    with db.session() as conn:
        conn.execute(
            "UPDATE download_log SET status='removed' WHERE infohash=? AND status IN ('added','completed')",
            (infohash,),
        )
        # 台账不删：下过就一直挡着（blocked 保持 1），要重下得在设置页手动解除
        conn.execute(
            """UPDATE downloaded_codes SET status='removed', last_at=?
                WHERE code_key IN (SELECT code_key FROM torrents WHERE infohash=?)""",
            (int(time.time()), infohash),
        )


def adopt_download(infohash: str, *, savepath: str = "", category: str = "",
                   status: str = "added") -> bool:
    """qBittorrent 里已经有这个任务、但我们没记过（用户手动加的）——补一条记录。

    只对库里存在的种子调用，避免把别人的任务算进本项目。
    """
    with db.session() as conn:
        exists = conn.execute(
            "SELECT 1 FROM download_log WHERE infohash=? LIMIT 1", (infohash,)
        ).fetchone()
        if exists:
            return False
        conn.execute(
            """INSERT INTO download_log(
                   infohash, qbit_hash, savepath, category, added_at, status, error, only_video)
               VALUES(?,?,?,?,?,?,?,?)""",
            (infohash, infohash, savepath, category, int(time.time()), status, None, 0),
        )
    record_code_for(infohash, status=status)
    return True


def record_code(code_key: str, code: str, *, infohash: str | None = None,
                title: str | None = None, status: str = "added",
                finished_at: int | None = None) -> None:
    """把「这个番号发去下载了」写进台账。

    同一个番号再次发送只累加 times / 刷新 last_at，并把 blocked 重置为 1
    （用户可能先解除过、后来又下了一次）。title 只留作人工核对，不参与匹配。
    """
    if not code_key:
        return
    now = int(time.time())
    with db.session() as conn:
        conn.execute(
            """INSERT INTO downloaded_codes(
                   code_key, code, infohash, title, status, blocked, times,
                   first_at, last_at, finished_at)
               VALUES(?,?,?,?,?,1,1,?,?,?)
               ON CONFLICT(code_key) DO UPDATE SET
                   code        = COALESCE(NULLIF(excluded.code, ''), code),
                   infohash    = COALESCE(excluded.infohash, infohash),
                   title       = COALESCE(excluded.title, title),
                   status      = excluded.status,
                   blocked     = 1,
                   times       = times + 1,
                   last_at     = excluded.last_at,
                   finished_at = COALESCE(excluded.finished_at, finished_at)""",
            (code_key, code or code_key, infohash, title, status, now, now, finished_at),
        )


def record_code_for(infohash: str, *, status: str = "added",
                    finished_at: int | None = None) -> None:
    """按 infohash 查库里的番号再写台账（没有番号就跳过，交给 infohash 兜底）。"""
    from .numbering import normalize_query

    with db.session() as conn:
        row = conn.execute(
            "SELECT code, code_key, title FROM torrents WHERE infohash=?", (infohash,)
        ).fetchone()
    if not row:
        return
    key = row["code_key"] or normalize_query(row["code"] or "")
    if not key:
        return
    record_code(
        str(key), str(row["code"] or key), infohash=infohash, title=row["title"],
        status=status, finished_at=finished_at,
    )


def touch_code_status(code_key: str, status: str, *, finished_at: int | None = None) -> None:
    """只更新状态，不累加次数（完成监听、任务被删时用）。"""
    if not code_key:
        return
    with db.session() as conn:
        conn.execute(
            """UPDATE downloaded_codes
                  SET status=?, last_at=?,
                      finished_at=COALESCE(?, finished_at)
                WHERE code_key=?""",
            (status, int(time.time()), finished_at, code_key),
        )


def unblock_code(code_key: str) -> bool:
    """解除拦截：行保留（还知道下过），只是抓取时不再跳过。"""
    with db.session() as conn:
        cur = conn.execute(
            "UPDATE downloaded_codes SET blocked=0 WHERE code_key=?", (code_key,)
        )
        return cur.rowcount > 0


def unblock_all_codes() -> int:
    with db.session() as conn:
        cur = conn.execute("UPDATE downloaded_codes SET blocked=0 WHERE blocked=1")
        return cur.rowcount


def sync_site_categories() -> int:
    """把 site_codes 的分类补成来源自己的口径（JavDB：有碼 / 無碼）。

    老数据里同一个番号可能是 nyaa 先入库的，torrents.category_name 是
    「Real Life - Videos」，直接显示在 JavDB 源的详情里就串味了。
    """
    from .sites import JD_SCOPE_LABEL

    total = 0
    with db.session() as conn:
        sources = conn.execute(
            "SELECT id, params FROM sources WHERE kind = 'javdb'"
        ).fetchall()
        for src in sources:
            try:
                params = json.loads(src["params"] or "{}")
            except ValueError:
                params = {}
            scope = str(params.get("scope") or "censored")
            label = JD_SCOPE_LABEL.get(scope)
            if not label:
                continue
            cur = conn.execute(
                """UPDATE site_codes SET category_id = ?, category_name = ?
                    WHERE source_id = ? AND (category_name IS NULL OR category_name = '')""",
                (scope, label, int(src["id"])),
            )
            total += cur.rowcount or 0
            # 源自己名下的种子也顺手对齐：老数据里混进过 nyaa 的 2_2「Real Life - Videos」
            cur = conn.execute(
                """UPDATE torrents SET category_id = ?, category_name = ?
                    WHERE source_id = ? AND (category_id IS NULL OR category_id != ?)""",
                (scope, label, int(src["id"]), scope),
            )
            total += cur.rowcount or 0
        # 反过来：nyaa 名下的条目被 JavDB 的详情覆盖过分类（同一个 infohash 两边都有），
        # 这里按 nyaa 的口径纠回来——否则 nyaa 源里会冒出「無碼」这种不属于它的分类。
        cur = conn.execute(
            """UPDATE torrents SET category_id = '2_2', category_name = 'Real Life - Videos'
                WHERE source_id IN (SELECT id FROM sources WHERE kind = 'nyaa')
                  AND category_id IN ('censored', 'uncensored', 'fc2', 'western', 'anime')"""
        )
        total += cur.rowcount or 0
    return total


def code_blocked_set() -> set[str]:
    """抓取前一次性取出所有要跳过的番号。"""
    with db.session() as conn:
        rows = conn.execute(
            "SELECT code_key FROM downloaded_codes WHERE blocked=1"
        ).fetchall()
    return {str(r["code_key"]) for r in rows if r["code_key"]}


def code_downloaded(code_key: str) -> bool:
    if not code_key:
        return False
    with db.session() as conn:
        return conn.execute(
            "SELECT 1 FROM downloaded_codes WHERE code_key=? LIMIT 1", (code_key,)
        ).fetchone() is not None


def list_downloaded_codes(query: str = "", page: int = 1, limit: int = 50
                          ) -> tuple[list[dict[str, Any]], int]:
    where, params = "", []
    if query:
        where = " WHERE code LIKE ? OR code_key LIKE ? OR title LIKE ?"
        like = f"%{query.strip()}%"
        params = [like, like, like]
    offset = max(0, (page - 1) * limit)
    with db.session() as conn:
        total = conn.execute(
            f"SELECT COUNT(*) AS c FROM downloaded_codes{where}", params
        ).fetchone()["c"]
        rows = conn.execute(
            f"""SELECT * FROM downloaded_codes{where}
                ORDER BY last_at DESC LIMIT ? OFFSET ?""",
            [*params, limit, offset],
        ).fetchall()
    return [dict(r) for r in rows], int(total)


def record_skip(code_key: str, *, code: str = "", title: str = "", infohash: str = "",
                source_id: int | None = None, source_name: str = "") -> None:
    """抓取时被台账挡下的一条，用于设置页解释「为什么没出现」。"""
    with db.session() as conn:
        conn.execute(
            """INSERT INTO ingest_skips(
                   code_key, code, title, infohash, source_id, source_name, seen_at)
               VALUES(?,?,?,?,?,?,?)
               ON CONFLICT(code_key, infohash) DO UPDATE SET
                   seen_at=excluded.seen_at, source_name=excluded.source_name""",
            (code_key, code, title, infohash, source_id, source_name, int(time.time())),
        )


def list_skips(limit: int = 50) -> list[dict[str, Any]]:
    with db.session() as conn:
        rows = conn.execute(
            "SELECT * FROM ingest_skips ORDER BY seen_at DESC LIMIT ?", (limit,)
        ).fetchall()
    return [dict(r) for r in rows]


def prune_skips(days: int = 30) -> int:
    if days <= 0:
        return 0
    cutoff = int(time.time()) - days * 86400
    with db.session() as conn:
        cur = conn.execute("DELETE FROM ingest_skips WHERE seen_at < ?", (cutoff,))
        return cur.rowcount


def mark_viewed(infohash: str) -> None:
    """用户点开过详情页。只记第一次，后续打开不刷新时间。"""
    with db.session() as conn:
        conn.execute(
            "UPDATE torrents SET viewed_at = COALESCE(viewed_at, ?) WHERE infohash = ?",
            (int(time.time()), infohash.lower()),
        )


def mark_viewed_many(hashes: Iterable[str]) -> int:
    """批量标记「已浏览」：一次「已读至此」会把这一屏以上的几百条一起写掉。

    只写 `viewed_at IS NULL` 的，重复点不会刷新时间——否则排序/统计会跟着抖。
    """
    clean = [h.lower() for h in hashes if h]
    if not clean:
        return 0
    now = int(time.time())
    total = 0
    with db.session() as conn:
        for i in range(0, len(clean), 400):
            chunk = clean[i:i + 400]
            marks = ",".join("?" * len(chunk))
            cur = conn.execute(
                # 只认「还没标过」的行：SQLite 的 rowcount 会把值没变的行也算上，
                # 不加这个条件，重复点「已读至此」会一直报「已读 N 条」
                f"UPDATE torrents SET viewed_at = ? WHERE infohash IN ({marks}) AND viewed_at IS NULL",
                (now, *chunk),
            )
            total += cur.rowcount
    return total


def clear_cover_files(hashes: Iterable[str]) -> int:
    """封面文件删掉之后同步数据库：`cover_status='none'` 让列表回退到灰色占位砖，
    以后想找回来在「数据维护 → 重抓封面」里点一下就会重新排队（`reset_covers` 认 none）。"""
    clean = [h.lower() for h in hashes if h]
    if not clean:
        return 0
    total = 0
    with db.session() as conn:
        for i in range(0, len(clean), 400):
            chunk = clean[i:i + 400]
            marks = ",".join("?" * len(chunk))
            cur = conn.execute(
                "UPDATE torrents SET cover_path = NULL, cover_status = 'none' "
                f"WHERE infohash IN ({marks})",
                tuple(chunk),
            )
            total += cur.rowcount
    return total


def set_peers(infohash: str, *, seeders: int, leechers: int, completed: int = 0) -> None:
    """回填 tracker scrape 得到的做种/下载人数（番号站入库时这两列是 0）。"""
    with db.session() as conn:
        conn.execute(
            "UPDATE torrents SET seeders = ?, leechers = ?, completed = MAX(COALESCE(completed, 0), ?), peers_at = ? WHERE infohash = ?",
            (max(0, seeders), max(0, leechers), max(0, completed), int(time.time()), infohash),
        )


def apply_source_scope(scope: str, label: str, source_id: int) -> int:
    """把某个番号站来源下的老条目补上分类（有碼/無碼…）。"""
    with db.session() as conn:
        cur = conn.execute(
            """UPDATE torrents SET category_id = ?, category_name = ?
               WHERE source_id = ? AND (category_id IS NULL OR category_id != ?)""",
            (scope, label, source_id, scope),
        )
        return cur.rowcount or 0


def mark_meta_scanned(infohash: str) -> None:
    """把「抓过但什么都没有」的条目打个标记，避免回填任务反复请求同一页。"""
    with db.session() as conn:
        conn.execute(
            "UPDATE torrents SET tags=COALESCE(tags,''), samples=COALESCE(samples,'[]'), meta_at=? WHERE infohash=?",
            (int(time.time()), infohash),
        )


def rows_missing_meta(kind: str = "javdb", limit: int = 60) -> list[dict[str, Any]]:
    """还没解析出标签/片商的番号站条目（老数据补标签用）。"""
    with db.session() as conn:
        rows = conn.execute(
            """
            SELECT t.infohash, t.code_key, t.view_url FROM torrents t JOIN sources s ON s.id = t.source_id
            WHERE s.kind = ? AND t.view_url LIKE '%javdb%' AND t.meta_at IS NULL
            ORDER BY t.published_at DESC LIMIT ?
            """,
            (kind, limit),
        ).fetchall()
    return [dict(row) for row in rows]


def set_meta(
    infohash: str,
    *,
    tags: list[str] | None = None,
    maker: str | None = None,
    category_id: str | None = None,
    category_name: str | None = None,
    samples: list[str] | None = None,
) -> None:
    blob = _tag_blob(tags) if tags else None
    with db.session() as conn:
        conn.execute(
            """UPDATE torrents SET
                 tags = COALESCE(?, tags),
                 maker = COALESCE(?, maker),
                 category_id = COALESCE(?, category_id),
                 category_name = COALESCE(?, category_name),
                 samples = COALESCE(?, samples),
                 meta_at = ?
               WHERE infohash = ?""",
            (blob, maker or None, category_id or None, category_name or None,
             _samples_blob(samples), int(time.time()), infohash),
        )


# ---------- 标题翻译 ----------

def set_translation(
    infohash: str, title_zh: str | None, *, status: str = "ok", src_hash: str = ""
) -> None:
    with db.session() as conn:
        conn.execute(
            """UPDATE torrents SET title_zh=?, title_zh_status=?, title_zh_at=?, title_src_hash=?
               WHERE infohash=?""",
            (title_zh, status, int(time.time()), src_hash or None, infohash),
        )


def mark_translation_failed(infohash: str, *, status: str = "failed") -> int:
    """记一次失败；返回累计失败次数。"""
    with db.session() as conn:
        conn.execute(
            """UPDATE torrents SET title_zh_status=?, title_zh_attempts=COALESCE(title_zh_attempts,0)+1,
                   title_zh_at=? WHERE infohash=?""",
            (status, int(time.time()), infohash),
        )
        row = conn.execute(
            "SELECT COALESCE(title_zh_attempts,0) AS n FROM torrents WHERE infohash=?", (infohash,)
        ).fetchone()
    return int(row["n"]) if row else 0


def translation_targets(hashes: Iterable[str]) -> list[dict[str, Any]]:
    """给定 hash 里还需要翻译的那些（含标题与出版时间，供队列排序）。"""
    hashes = [h for h in hashes if h]
    if not hashes:
        return []
    out: list[dict[str, Any]] = []
    with db.session() as conn:
        for i in range(0, len(hashes), 400):
            chunk = hashes[i : i + 400]
            marks = ",".join("?" * len(chunk))
            rows = conn.execute(
                f"""SELECT infohash, title, published_at, title_src_hash FROM torrents
                    WHERE infohash IN ({marks})
                      AND title_zh IS NULL
                      AND COALESCE(title_zh_status,'pending') IN ('pending','failed')
                      AND COALESCE(title_zh_attempts,0) < 5""",
                chunk,
            ).fetchall()
            out.extend(dict(row) for row in rows)
    return out


def rows_missing_translation(limit: int = 200) -> list[dict[str, Any]]:
    with db.session() as conn:
        rows = conn.execute(
            """SELECT infohash, title, published_at, title_src_hash FROM torrents
               WHERE title_zh IS NULL
                 AND COALESCE(title_zh_status,'pending') IN ('pending','failed')
                 AND COALESCE(title_zh_attempts,0) < 5
               ORDER BY published_at DESC LIMIT ?""",
            (limit,),
        ).fetchall()
    return [dict(row) for row in rows]


def translation_stats() -> dict[str, int]:
    with db.session() as conn:
        rows = conn.execute(
            "SELECT COALESCE(title_zh_status,'pending') AS st, COUNT(*) AS n FROM torrents GROUP BY 1"
        ).fetchall()
    stats = {"done": 0, "pending": 0, "skip": 0, "failed": 0, "giveup": 0, "ok": 0}
    for row in rows:
        stats[row["st"]] = stats.get(row["st"], 0) + int(row["n"])
    stats["done"] = stats.get("ok", 0)
    return stats


def recent_translations(limit: int = 10) -> list[dict[str, Any]]:
    with db.session() as conn:
        rows = conn.execute(
            """SELECT infohash, title, title_zh FROM torrents
               WHERE title_zh IS NOT NULL AND title_zh != ''
               ORDER BY title_zh_at DESC LIMIT ?""",
            (limit,),
        ).fetchall()
    return [dict(row) for row in rows]


def facet_counts(kind: str = "javdb", source_id: int = 0) -> dict[str, Any]:
    """番号站条目的本地分面：分类（有码/无码…）、标签、片商，各带条数。"""
    # 指定了番号源就按「站点视图」统计：番号先被 nyaa 收录的那些也要算进有碼/無碼，
    # 否则 chip 上写 754、点进去却有 805 条（差的正是别的源先收到的同番号条目）。
    # 注意这时不能用 `JOIN sources ON s.id = t.source_id`——那会把别人的条目按 nyaa 过滤掉。
    if source_id and kind == "javdb":
        from_sql = "torrents t LEFT JOIN site_codes sc ON sc.code_key = t.code_key AND sc.source_id = ?"
        # 口径必须和列表一致：只算「本源真的抓到过」的种子。早先这里还有个
        # `OR sc.code_key IS NOT NULL`，把「只在站点列表里见过、没入库」的番号也算了进去，
        # 分面显示 64、列表只有 46，对不上。
        where_sql = (
            "EXISTS(SELECT 1 FROM source_items si WHERE si.infohash = t.infohash AND si.source_id = ?)"
            # 跟列表同一个口径：默认隐藏已下载番号，否则 chip 写 40、点进去只有 34
            " AND NOT EXISTS(SELECT 1 FROM downloaded_codes dc"
            " WHERE dc.blocked = 1 AND dc.code_key = t.code_key)"
        )
        params0: list[Any] = [source_id, source_id, source_id]
        cat_id = "COALESCE(sc.category_id, t.category_id)"
        cat_name = "COALESCE(sc.category_name, t.category_name)"
        # 同番号只算一条，而且要在「本源抓到的行」里挑，否则会挑到 nyaa 的那条，
        # 本源的番号被整条挤掉（46 条的源，分类 chip 只写 17）
        dedupe = """(t.code_key IS NULL OR t.infohash = (
               SELECT v.infohash FROM torrents v
                WHERE v.code_key = t.code_key
                  AND v.infohash IN (SELECT si2.infohash FROM source_items si2 WHERE si2.source_id = ?)
                ORDER BY v.seeders DESC, v.size_bytes DESC LIMIT 1))"""
    else:
        from_sql = "torrents t JOIN sources s ON s.id = t.source_id"
        where_sql = (
            "s.kind = ?" + (" AND t.source_id = ?" if source_id else "")
            + " AND NOT EXISTS(SELECT 1 FROM downloaded_codes dc"
              " WHERE dc.blocked = 1 AND dc.code_key = t.code_key)"
        )
        params0 = [kind, source_id] if source_id else [kind]
        cat_id = "t.category_id"
        cat_name = "t.category_name"
        dedupe = "1"
    with db.session() as conn:
        cats = conn.execute(
            f"""
            SELECT {cat_id} AS key, {cat_name} AS label, COUNT(*) AS count
            FROM {from_sql}
            WHERE {where_sql} AND {cat_id} IS NOT NULL AND {dedupe}
            GROUP BY 1, 2 ORDER BY count DESC
            """,
            params0,
        ).fetchall()
        rows = conn.execute(
            f"""
            SELECT t.tags FROM {from_sql}
            WHERE {where_sql} AND t.tags IS NOT NULL AND {dedupe}
            """,
            params0,
        ).fetchall()
        makers = conn.execute(
            f"""
            SELECT t.maker AS maker, COUNT(*) AS count
            FROM {from_sql}
            WHERE {where_sql} AND t.maker IS NOT NULL AND t.maker != '' AND {dedupe}
            GROUP BY 1 ORDER BY count DESC LIMIT 40
            """,
            params0,
        ).fetchall()
    tally: dict[str, int] = {}
    for row in rows:
        for tag in str(row["tags"]).strip("|").split("|"):
            if tag:
                tally[tag] = tally.get(tag, 0) + 1
    tags = [{"tag": tag, "count": count} for tag, count in tally.items()]
    tags.sort(key=lambda item: (-item["count"], item["tag"]))
    return {
        "categories": [dict(row) for row in cats],
        "tags": tags[:60],
        "makers": [dict(row) for row in makers],
    }


def downloaded_hashes() -> list[str]:
    with db.session() as conn:
        rows = conn.execute(
            f"SELECT DISTINCT infohash FROM download_log WHERE status IN {_STATUS_SQL}"
        ).fetchall()
    return [r["infohash"] for r in rows]


def feed_state(source: str) -> dict[str, Any] | None:
    with db.session() as conn:
        row = conn.execute("SELECT * FROM feed_state WHERE source=?", (source,)).fetchone()
    return dict(row) if row else None


def save_feed_state(source: str, *, error: str | None, count: int) -> None:
    now = int(time.time())
    with db.session() as conn:
        conn.execute(
            """INSERT INTO feed_state(source, last_run, last_ok, last_error, item_count)
               VALUES(?,?,?,?,?)
               ON CONFLICT(source) DO UPDATE SET last_run=excluded.last_run,
                 last_ok=CASE WHEN excluded.last_error IS NULL THEN excluded.last_run ELSE feed_state.last_ok END,
                 last_error=excluded.last_error, item_count=excluded.item_count""",
            (source, now, now if error is None else None, error, count),
        )


def stats() -> dict[str, Any]:
    with db.session() as conn:
        total = conn.execute("SELECT COUNT(*) c FROM torrents").fetchone()["c"]
        with_cover = conn.execute(
            "SELECT COUNT(*) c FROM torrents WHERE cover_status='ok'"
        ).fetchone()["c"]
        pending = conn.execute(
            "SELECT COUNT(*) c FROM torrents WHERE cover_status='pending'"
        ).fetchone()["c"]
        newest = conn.execute("SELECT MAX(published_at) m FROM torrents").fetchone()["m"]
    return {
        "total": int(total),
        "with_cover": int(with_cover),
        "pending_cover": int(pending),
        "newest": int(newest or 0),
    }
