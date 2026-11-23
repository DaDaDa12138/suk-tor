from __future__ import annotations

import json
import os
import sqlite3
import time
from contextlib import contextmanager
from typing import Any, Iterator

from . import config

SCHEMA = """
CREATE TABLE IF NOT EXISTS torrents (
    infohash       TEXT PRIMARY KEY,
    title          TEXT NOT NULL,
    view_url       TEXT NOT NULL,
    torrent_url    TEXT,
    magnet         TEXT,
    category_id    TEXT,
    category_name  TEXT,
    code           TEXT,
    code_key       TEXT,
    size_bytes     INTEGER DEFAULT 0,
    seeders        INTEGER DEFAULT 0,
    leechers       INTEGER DEFAULT 0,
    completed      INTEGER DEFAULT 0,
    published_at   INTEGER NOT NULL,
    trusted        INTEGER DEFAULT 0,
    remake         INTEGER DEFAULT 0,
    submitter      TEXT,
    cover_url      TEXT,
    cover_path     TEXT,
    cover_status   TEXT DEFAULT 'pending',
    cover_attempts INTEGER DEFAULT 0,
    gallery_json   TEXT,
    gallery_status TEXT DEFAULT 'idle',
    gallery_at     INTEGER,
    desc_text      TEXT,
    tags           TEXT,
    maker          TEXT,
    samples        TEXT,
    meta_at        INTEGER,
    viewed_at      INTEGER,
    cover_w        INTEGER,
    cover_h        INTEGER,
    files_json     TEXT,
    detail_at      INTEGER,
    first_seen     INTEGER NOT NULL,
    last_seen      INTEGER NOT NULL,
    peers_at       INTEGER,
    title_zh       TEXT,
    title_zh_status TEXT DEFAULT 'pending',
    title_zh_at    INTEGER,
    title_zh_attempts INTEGER DEFAULT 0,
    title_src_hash TEXT
);
CREATE INDEX IF NOT EXISTS idx_torrents_pub   ON torrents(published_at DESC);
CREATE INDEX IF NOT EXISTS idx_torrents_cover ON torrents(cover_status, cover_attempts);
-- 列表默认按番号折叠：同一番号只留做种最多的那条，窗口函数要按这个顺序取
CREATE INDEX IF NOT EXISTS idx_torrents_code_rank ON torrents(code_key, seeders DESC, size_bytes DESC);



CREATE TABLE IF NOT EXISTS settings (
    key        TEXT PRIMARY KEY,
    value      TEXT NOT NULL,
    updated_at INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS download_log (
    id        INTEGER PRIMARY KEY AUTOINCREMENT,
    infohash  TEXT NOT NULL,
    qbit_hash TEXT,
    savepath  TEXT,
    category  TEXT,
    added_at  INTEGER NOT NULL,
    status    TEXT NOT NULL,
    error     TEXT,
    finished_at INTEGER,
    only_video  INTEGER DEFAULT 0,
    filtered_at INTEGER
);
CREATE INDEX IF NOT EXISTS idx_dl_hash ON download_log(infohash);

CREATE TABLE IF NOT EXISTS sources (
    id               INTEGER PRIMARY KEY AUTOINCREMENT,
    name             TEXT NOT NULL,
    url              TEXT NOT NULL,
    enabled          INTEGER NOT NULL DEFAULT 1,
    default_category TEXT,
    category         TEXT,
    filter           TEXT,
    kind             TEXT NOT NULL DEFAULT 'nyaa',
    params           TEXT NOT NULL DEFAULT '{}',
    created_at       INTEGER,
    last_run         INTEGER,
    last_count       INTEGER,
    last_error       TEXT
);

CREATE TABLE IF NOT EXISTS rules (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    name         TEXT NOT NULL,
    enabled      INTEGER DEFAULT 1,
    priority     INTEGER DEFAULT 100,
    pattern      TEXT DEFAULT '',
    exclude      TEXT DEFAULT '',
    min_size     INTEGER DEFAULT 0,
    max_size     INTEGER DEFAULT 0,
    min_seeders  INTEGER DEFAULT 0,
    category     TEXT DEFAULT '',
    savepath     TEXT DEFAULT '',
    tags         TEXT DEFAULT '',
    start_paused INTEGER,
    dry_run      INTEGER DEFAULT 0,
    max_per_run  INTEGER DEFAULT 3,
    created_at   INTEGER,
    last_match   INTEGER
);
CREATE TABLE IF NOT EXISTS rule_hits (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    rule_id    INTEGER,
    infohash   TEXT,
    title      TEXT,
    action     TEXT,
    detail     TEXT,
    created_at INTEGER
);
CREATE INDEX IF NOT EXISTS idx_hits_time ON rule_hits(created_at DESC);
CREATE TABLE IF NOT EXISTS notify_log (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    kind       TEXT,
    ref        TEXT,
    channel    TEXT,
    ok         INTEGER,
    detail     TEXT,
    created_at INTEGER
);
CREATE INDEX IF NOT EXISTS idx_notify_ref ON notify_log(kind, ref);
CREATE TABLE IF NOT EXISTS feed_state (
    source     TEXT PRIMARY KEY,
    last_run   INTEGER,
    last_ok    INTEGER,
    last_error TEXT,
    item_count INTEGER DEFAULT 0
);

-- 下载番号台账：一个番号一行，是「下过没有」的唯一真相。
-- blocked=1 表示抓取时跳过、首页默认不显示；用户可以在设置页解除（改 0，不删行）。
CREATE TABLE IF NOT EXISTS downloaded_codes (
    code_key    TEXT PRIMARY KEY,
    code        TEXT NOT NULL,
    infohash    TEXT,
    title       TEXT,
    status      TEXT NOT NULL,
    blocked     INTEGER NOT NULL DEFAULT 1,
    times       INTEGER NOT NULL DEFAULT 1,
    first_at    INTEGER NOT NULL,
    last_at     INTEGER NOT NULL,
    finished_at INTEGER,
    note        TEXT
);
-- 番号站在列表页看到的「番号 → 位次」。同一个番号可能先被 nyaa 收录（torrents.source_id
-- 是 nyaa 的源），但它在 JavDB 首页仍然是最新那批；这张表把「站点视图」和「入库来源」分开。
CREATE TABLE IF NOT EXISTS site_codes (
    code_key      TEXT NOT NULL,
    source_id     INTEGER NOT NULL,
    site_rank     INTEGER,
    site_rank_at  INTEGER,
    first_at      INTEGER,
    -- 这个源眼里的分类（JavDB：有碼 / 無碼）。同一个番号可能先被 nyaa 收录，
    -- 那时 torrents.category_id 是 nyaa 的 2_2「Real Life - Videos」，详情里就串味了。
    category_id   TEXT,
    category_name TEXT,
    -- 站点列表上写的发售日（JavDB 只有日期，落在当地 0 点）。
    -- 同一个种子常常先在 nyaa 入库，那行的 published_at 是「上传时刻」，
    -- 拿它当「发行」就跟站点对不上；站点视图改用这一列。
    release_at    INTEGER,
    PRIMARY KEY (code_key, source_id)
);
CREATE INDEX IF NOT EXISTS idx_sc_source ON site_codes(source_id, site_rank_at DESC, site_rank);

-- 种子 ↔ 订阅源：一个种子可以同时被「最新」「榜单」「标签页」抓到，归属是多对多。
-- torrents.source_id 只记「第一个见到它的源」，首页按源筛选要走这张表。
CREATE TABLE IF NOT EXISTS source_items (
    source_id INTEGER NOT NULL,
    infohash  TEXT NOT NULL,
    first_at  INTEGER,
    PRIMARY KEY (source_id, infohash)
);
CREATE INDEX IF NOT EXISTS idx_si_hash ON source_items(infohash);

CREATE INDEX IF NOT EXISTS idx_dc_last ON downloaded_codes(last_at DESC);
CREATE INDEX IF NOT EXISTS idx_dc_blocked ON downloaded_codes(blocked);

-- JavDB 观众评分：5 分制 + 评价人数。评分是「番号」的属性，不是种子的属性 ——
-- 同一部片常有 4K / 中字 / 720p 好几行，按 code_key 存一份，JOIN 出去所有行共享。
CREATE TABLE IF NOT EXISTS code_ratings (
    code_key TEXT PRIMARY KEY,
    score    REAL,
    votes    INTEGER NOT NULL DEFAULT 0,
    -- ok = 抓到了；missing = 站点上没有这条（无码/FC2/已下架）；error = 临时失败待重试
    status   TEXT NOT NULL,
    url      TEXT,
    at       INTEGER,
    attempts INTEGER NOT NULL DEFAULT 0,
    error    TEXT
);
CREATE INDEX IF NOT EXISTS idx_cr_status ON code_ratings(status, at);

-- 抓取阶段被台账挡掉的记录：只用于「为什么没抓到」的解释，不参与首页。
CREATE TABLE IF NOT EXISTS ingest_skips (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    code_key    TEXT NOT NULL,
    code        TEXT,
    title       TEXT,
    infohash    TEXT,
    source_id   INTEGER,
    source_name TEXT,
    seen_at     INTEGER NOT NULL,
    UNIQUE(code_key, infohash)
);
CREATE INDEX IF NOT EXISTS idx_skips_time ON ingest_skips(seen_at DESC);

-- 自带代理池：一个槽位 = 内核里的一条 HTTP 监听 = 一个出口 IP。
-- 被封（403/429）就换节点并冷却，成功后清零。节点维度的失败单独记，避免反复撞死节点。
CREATE TABLE IF NOT EXISTS proxy_slot (
    slot           TEXT PRIMARY KEY,
    port           INTEGER,
    node           TEXT,
    ip             TEXT,
    ok_at          INTEGER,
    fails          INTEGER NOT NULL DEFAULT 0,
    cooldown_until INTEGER NOT NULL DEFAULT 0,
    last_code      INTEGER,
    last_ms        INTEGER,
    note           TEXT
);
CREATE TABLE IF NOT EXISTS proxy_node (
    node           TEXT PRIMARY KEY,
    fails          INTEGER NOT NULL DEFAULT 0,
    cooldown_until INTEGER NOT NULL DEFAULT 0,
    ip             TEXT,
    ok_at          INTEGER,
    note           TEXT,
    delay_ms       INTEGER NOT NULL DEFAULT 0,
    tested_at      INTEGER NOT NULL DEFAULT 0,
    blocked        INTEGER NOT NULL DEFAULT 0,
    blocked_at     INTEGER NOT NULL DEFAULT 0,
    blocked_reason TEXT
);
"""

# v2：标题与中文译名一起进索引，搜「巨乳」和搜 SSIS-858 都能命中。
# 注意 external content 表要和 torrents 的列名对齐；升级由 _setup_fts 负责重建。
FTS_SCHEMA = """
CREATE VIRTUAL TABLE IF NOT EXISTS torrents_fts USING fts5(
    title, title_zh, tokenize='trigram', content='torrents', content_rowid='rowid'
);
CREATE TRIGGER IF NOT EXISTS torrents_fts_ai AFTER INSERT ON torrents BEGIN
    INSERT INTO torrents_fts(rowid, title, title_zh) VALUES (new.rowid, new.title, new.title_zh);
END;
CREATE TRIGGER IF NOT EXISTS torrents_fts_ad AFTER DELETE ON torrents BEGIN
    INSERT INTO torrents_fts(torrents_fts, rowid, title, title_zh)
        VALUES('delete', old.rowid, old.title, old.title_zh);
END;
CREATE TRIGGER IF NOT EXISTS torrents_fts_au AFTER UPDATE OF title, title_zh ON torrents BEGIN
    INSERT INTO torrents_fts(torrents_fts, rowid, title, title_zh)
        VALUES('delete', old.rowid, old.title, old.title_zh);
    INSERT INTO torrents_fts(rowid, title, title_zh) VALUES (new.rowid, new.title, new.title_zh);
END;
"""

DEFAULTS: dict[str, Any] = {
    "qbit.url": "http://127.0.0.1:8080",
    "qbit.username": "admin",
    "qbit.password_enc": "",
    "qbit.api_key_enc": "",
    "qbit.category": "suk",
    "qbit.savepath": str(config.DOWNLOAD_DIR),
    "qbit.tags": "suk",
    "qbit.start_paused": False,
    "qbit.trackers": "",
    "qbit.only_video": True,
    "qbit.drop_small_videos": True,
    "gallery.enabled": True,
    "gallery.max_images": 10,
    "qbit.small_video_mb": 200,
    "qbit.max_active": 0,
    "qbit.global_dl_limit": 0,
    "db.retain_days": 0,
    # 每天自动打包一份数据库+封面+图集，保留最近 N 份（0 = 关掉自动备份）
    "db.backup_keep": 7,
    "db.backup_hours": 24,
    # 封面/画廊默认不进备份（占九成体积、可重抓）；backup_max_mb=0 表示只按份数保留
    "db.backup_media": 0,
    "db.backup_max_mb": 2000,
    "db.last_backup": 0,
    # JavDB 观众评分：抓取节奏压得很慢（搜索端点实测连打几次就 403）。
    # daily_budget 是「每天最多发几个请求」，0 = 只靠抓详情页时顺带存，不主动补。
    "rating.enabled": True,
    "rating.interval_sec": 600,
    "rating.batch": 15,
    "rating.delay_ms": 4000,
    "rating.daily_budget": 600,
    # 评分会随人数增加而变：ok 的记录超过这么多天就重新排队（0 = 永不刷新）
    "rating.ttl_days": 30,
    # 失败的番号不是终点：attempts 用完后再等这么多天才重试一次（0 = 永不重试）。
    # 数据源的标题会写错（STD-02EXSP 的页面是 STD-026），笔误不该让一条记录永久死亡。
    "rating.error_ttl_days": 30,
    "rating.backoff_until": 0,
    "rating.backoff_hits": 0,
    "rating.used_day": 0,
    "rating.used_today": 0,
    # 自带代理池：设置页贴一条 Clash 订阅，项目自己拉起 mihomo 内核，
    # 展开成 N 个本地 HTTP 槽位（127.0.0.1:17901..），按域名白名单分流抓取。
    "net.proxy_enabled": False,
    "net.sub_url": "",
    "net.sub_hours": 6,
    "net.node_filter": "",
    "net.slots": 8,
    "net.proxy_hosts": "javdb.com,jdbstatic.com",
    "net.proxy_parallel": 4,
    "net.proxy_cooldown_sec": 1800,
    "net.rotate_on_block": True,
    "net.rotate_per_min": 20,
    "net.extra_proxies": "",
    "net.core_secret": "",
    "net.core_port": 19090,
    "net.slot_port_base": 17901,
    # 节点测活：定时用 mihomo 的 delay 接口给每个节点打分，死掉或太慢的直接拉黑，
    # 选路时跳过。max_delay_ms 是「响应慢」的界线，sweep_limit 是每轮测多少个
    # （2864 个节点全测要十几分钟，所以一轮只测最久没测的那批）。
    "net.max_delay_ms": 3000,
    "net.sweep_limit": 150,
    "net.sweep_parallel": 16,
    "net.sweep_hours": 2,
    "net.sweep_auto": True,
    "net.sweep_url": "https://javdb.com/robots.txt",
    "net.block_after_fails": 1,
    "net.last_sweep": 0,
    "net.unblock_hours": 12,
    "net.prune_hours": 24,
    "net.last_prune": 0,
    "feed.url": config.DEFAULT_RSS,
    "feed.interval_sec": 600,
    "feed.max_items": 300,
    "feed.javdb_interval_sec": 3600,
    "feed.skip_downloaded": True,
    "feed.skip_log_days": 30,
    # JavDB 列表里老片会被「补种 / 中字 / 无码破解」重新顶到第一页：设了年份就只收这年之后的
    "feed.javdb_min_year": 0,
    "translate.enabled": True,
    "translate.provider": "oneshot",
    "translate.endpoint": "https://oneshot-free.www.deepl.com/v1/translate",
    "translate.target": "zh-Hans",
    "translate.batch": 10,
    "translate.delay_sec": 2.0,
    "translate.fallback": "mymemory,google",
    "cover.enabled": True,
    "cover.delay_sec": 2.0,
    "cover.workers": 3,
    "cover.strict_ssrf": False,
    "ui.blur": True,
    "ui.page_size": 48,
    "notify.enabled": False,
    "notify.on_new": True,
    "notify.on_done": True,
    "notify.webhook": "",
    "notify.telegram": "",
    "notify.bark": "",
    "auth.enabled": True,
    "auth.username": "admin",
    "auth.password_hash": "",
    "auth.session_epoch": 0,
    "auth.token": "",
    "javdb.username": "",
    "javdb.password_enc": "",
    "javdb.cookie_enc": "",
    "javdb.cookie_at": "0",
    "javdb.banned_at": "0",
}


def connect() -> sqlite3.Connection:
    conn = sqlite3.connect(config.DB_PATH, timeout=30.0)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA synchronous=NORMAL")
    conn.execute("PRAGMA busy_timeout=30000")
    return conn


@contextmanager
def session() -> Iterator[sqlite3.Connection]:
    conn = connect()
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


# FTS5 的 trigram 分词器要 SQLite 3.34+ 且编译了 FTS5；拿不到就退回 LIKE。
FTS_ENABLED = False


def _migrate_cover_paths(conn: sqlite3.Connection) -> None:
    """把历史封面路径从绝对路径改成文件名（幂等）。"""
    rows = conn.execute(
        "SELECT infohash, cover_path FROM torrents WHERE cover_path LIKE '/%'"
    ).fetchall()
    for row in rows:
        conn.execute(
            "UPDATE torrents SET cover_path=? WHERE infohash=?",
            (os.path.basename(row["cover_path"]), row["infohash"]),
        )
    if rows:
        conn.commit()


FTS_VERSION_KEY = "fts.v2"


def _fts_columns(conn: sqlite3.Connection) -> set[str]:
    exists = conn.execute(
        "SELECT name FROM sqlite_master WHERE type='table' AND name='torrents_fts'"
    ).fetchone()
    if not exists:
        return set()
    return {row["name"] for row in conn.execute("PRAGMA table_info(torrents_fts)")}


def _setup_fts(conn: sqlite3.Connection) -> None:
    """建 trigram 索引；v1（只有 title）升级到 v2（title + title_zh）时重建。

    trigram 只能匹配 ≥3 个字符的子串，短查询仍走 LIKE（见 repo.list_torrents）。
    """
    global FTS_ENABLED
    cols = _fts_columns(conn)
    if cols and "title_zh" not in cols:
        # FTS5 的 external content 表不能 ALTER，只能整表重建
        for trig in ("torrents_fts_ai", "torrents_fts_ad", "torrents_fts_au"):
            conn.execute(f"DROP TRIGGER IF EXISTS {trig}")
        conn.execute("DROP TABLE IF EXISTS torrents_fts")
    try:
        conn.executescript(FTS_SCHEMA)
    except sqlite3.OperationalError:
        FTS_ENABLED = False
        return
    FTS_ENABLED = True
    done = conn.execute(
        "SELECT value FROM settings WHERE key=?", (FTS_VERSION_KEY,)
    ).fetchone()
    if not done:
        conn.execute("INSERT INTO torrents_fts(torrents_fts) VALUES('rebuild')")
        conn.execute(
            "INSERT INTO settings(key, value, updated_at) VALUES(?, ?, ?) "
            "ON CONFLICT(key) DO NOTHING",
            (FTS_VERSION_KEY, json.dumps("1"), int(time.time())),
        )
        conn.commit()


def _migrate(conn: sqlite3.Connection) -> None:
    """轻量迁移：老库缺列就地补，并把番号回填出来。"""
    from .numbering import parse_code, payload_key as make_payload_key

    cols = {row["name"] for row in conn.execute("PRAGMA table_info(torrents)")}
    if "code" not in cols:
        conn.execute("ALTER TABLE torrents ADD COLUMN code TEXT")
    if "code_key" not in cols:
        conn.execute("ALTER TABLE torrents ADD COLUMN code_key TEXT")
    if "tags" not in cols:
        conn.execute("ALTER TABLE torrents ADD COLUMN tags TEXT")
    if "maker" not in cols:
        conn.execute("ALTER TABLE torrents ADD COLUMN maker TEXT")
    if "payload_key" not in cols:
        conn.execute("ALTER TABLE torrents ADD COLUMN payload_key TEXT")
    # 同一份文件的去重键（番号 + 体积桶），见 numbering.payload_key
    conn.execute("CREATE INDEX IF NOT EXISTS idx_torrents_payload ON torrents(payload_key)")

    # 「折叠成一张卡」的物化：同番号只留做种最多的一条，其余留给详情弹窗的「版本」。
    # 原来靠窗口函数在查询期算，13907 行每次翻页都要整体排序 → 首屏 1 秒。
    # 改成写入期维护（feed 每轮刷新后 rebuild_primary），查询直接 is_primary=1。
    if "is_primary" not in cols:
        conn.execute("ALTER TABLE torrents ADD COLUMN is_primary INTEGER NOT NULL DEFAULT 1")
    if "primary_key" not in cols:
        conn.execute("ALTER TABLE torrents ADD COLUMN primary_key TEXT")
    # 「最新入库」的排序键：COALESCE(site_rank_at, first_seen, published_at)。
    # 表达式没法走索引，改成真实列，由 upsert / touch_site_ranks 维护。
    if "sort_added" not in cols:
        conn.execute("ALTER TABLE torrents ADD COLUMN sort_added INTEGER")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_torrents_primary ON torrents(is_primary, published_at DESC)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_torrents_primary_seen ON torrents(is_primary, first_seen DESC)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_torrents_added ON torrents(sort_added DESC)")
    # sort_added / primary_key 必须与来源列永远一致：别处（脚本、SQL 手改、测试）
    # 直接 UPDATE site_rank_at / code_key 时也要跟着变，否则排序和折叠会悄悄错位。
    # 触发器只在被监视的列出现时才跑，内部那条 UPDATE 不碰它们，不会递归。
    conn.executescript("""
        CREATE TRIGGER IF NOT EXISTS trg_torrents_sort_added
        AFTER UPDATE OF site_rank_at, first_seen, published_at ON torrents
        BEGIN
            UPDATE torrents
               SET sort_added = COALESCE(NEW.site_rank_at, NEW.first_seen, NEW.published_at)
             WHERE infohash = NEW.infohash;
        END;
        CREATE TRIGGER IF NOT EXISTS trg_torrents_primary_key
        AFTER UPDATE OF code_key ON torrents
        BEGIN
            UPDATE torrents
               SET primary_key = COALESCE(NEW.code_key, 'h:' || NEW.infohash)
             WHERE infohash = NEW.infohash;
        END;
    """)
    if "samples" not in cols:
        conn.execute("ALTER TABLE torrents ADD COLUMN samples TEXT")
    if "meta_at" not in cols:
        conn.execute("ALTER TABLE torrents ADD COLUMN meta_at INTEGER")
    if "viewed_at" not in cols:
        conn.execute("ALTER TABLE torrents ADD COLUMN viewed_at INTEGER")
    if "cover_w" not in cols:
        conn.execute("ALTER TABLE torrents ADD COLUMN cover_w INTEGER")
    if "cover_h" not in cols:
        conn.execute("ALTER TABLE torrents ADD COLUMN cover_h INTEGER")
    if "peers_at" not in cols:
        conn.execute("ALTER TABLE torrents ADD COLUMN peers_at INTEGER")
    if "source_id" not in cols:
        conn.execute("ALTER TABLE torrents ADD COLUMN source_id INTEGER")
    if "gallery_json" not in cols:
        conn.execute("ALTER TABLE torrents ADD COLUMN gallery_json TEXT")
    if "gallery_status" not in cols:
        conn.execute("ALTER TABLE torrents ADD COLUMN gallery_status TEXT DEFAULT 'idle'")
    if "gallery_at" not in cols:
        conn.execute("ALTER TABLE torrents ADD COLUMN gallery_at INTEGER")
    if "site_rank" not in cols:
        # 番号站列表页的位次（0 = 站点第一页第一条）与抓取到该位次的时间：
        # JavDB 的「最新」是最近更新，不是发行日期，首页要按这个位次还原站点顺序
        conn.execute("ALTER TABLE torrents ADD COLUMN site_rank INTEGER")
    if "site_rank_at" not in cols:
        conn.execute("ALTER TABLE torrents ADD COLUMN site_rank_at INTEGER")
    sc_cols = {r["name"] for r in conn.execute("PRAGMA table_info(site_codes)")}
    if "category_id" not in sc_cols:
        conn.execute("ALTER TABLE site_codes ADD COLUMN category_id TEXT")
    if "category_name" not in sc_cols:
        conn.execute("ALTER TABLE site_codes ADD COLUMN category_name TEXT")
    pn_cols = {r["name"] for r in conn.execute("PRAGMA table_info(proxy_node)")}
    for name, ddl in (
        ("delay_ms", "ALTER TABLE proxy_node ADD COLUMN delay_ms INTEGER NOT NULL DEFAULT 0"),
        ("tested_at", "ALTER TABLE proxy_node ADD COLUMN tested_at INTEGER NOT NULL DEFAULT 0"),
        ("blocked", "ALTER TABLE proxy_node ADD COLUMN blocked INTEGER NOT NULL DEFAULT 0"),
        ("blocked_at", "ALTER TABLE proxy_node ADD COLUMN blocked_at INTEGER NOT NULL DEFAULT 0"),
        ("blocked_reason", "ALTER TABLE proxy_node ADD COLUMN blocked_reason TEXT"),
    ):
        if name not in pn_cols:
            conn.execute(ddl)
    if "release_at" not in sc_cols:
        conn.execute("ALTER TABLE site_codes ADD COLUMN release_at INTEGER")
    if "title_zh" not in cols:
        conn.execute("ALTER TABLE torrents ADD COLUMN title_zh TEXT")
    if "title_zh_status" not in cols:
        conn.execute("ALTER TABLE torrents ADD COLUMN title_zh_status TEXT DEFAULT 'pending'")
    if "title_zh_at" not in cols:
        conn.execute("ALTER TABLE torrents ADD COLUMN title_zh_at INTEGER")
    if "title_zh_attempts" not in cols:
        conn.execute("ALTER TABLE torrents ADD COLUMN title_zh_attempts INTEGER DEFAULT 0")
    if "title_src_hash" not in cols:
        conn.execute("ALTER TABLE torrents ADD COLUMN title_src_hash TEXT")
    # 索引必须在补完列之后再建，否则老库 executescript(SCHEMA) 会先报 no such column
    conn.execute("CREATE INDEX IF NOT EXISTS idx_torrents_zh ON torrents(title_zh_status)")

    scols = {row["name"] for row in conn.execute("PRAGMA table_info(sources)")}
    if "category" not in scols:
        conn.execute("ALTER TABLE sources ADD COLUMN category TEXT")
    if "filter" not in scols:
        conn.execute("ALTER TABLE sources ADD COLUMN filter TEXT")
    if "kind" not in scols:
        conn.execute("ALTER TABLE sources ADD COLUMN kind TEXT NOT NULL DEFAULT 'nyaa'")
    if "params" not in scols:
        conn.execute("ALTER TABLE sources ADD COLUMN params TEXT NOT NULL DEFAULT '{}'")
    # 老库回填：从 RSS 地址里把 c= / f= 解析出来，界面上就能显示「哪个分类、哪档过滤」
    from .categories import parse_rss_url

    for row in conn.execute("SELECT id, url, category, filter FROM sources").fetchall():
        parsed = parse_rss_url(row["url"] or "")
        if not parsed:
            continue
        if row["category"] != parsed["category"] or row["filter"] != parsed["filter"]:
            conn.execute(
                "UPDATE sources SET category=?, filter=? WHERE id=?",
                (parsed["category"], parsed["filter"], row["id"]),
            )

    dcols = {row["name"] for row in conn.execute("PRAGMA table_info(download_log)")}
    if "finished_at" not in dcols:
        conn.execute("ALTER TABLE download_log ADD COLUMN finished_at INTEGER")
    if "only_video" not in dcols:
        conn.execute("ALTER TABLE download_log ADD COLUMN only_video INTEGER DEFAULT 0")
    if "filtered_at" not in dcols:
        conn.execute("ALTER TABLE download_log ADD COLUMN filtered_at INTEGER")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_torrents_code ON torrents(code_key)")

    missing = conn.execute("SELECT COUNT(*) AS c FROM torrents WHERE code_key IS NULL").fetchone()["c"]
    if missing:
        rows = conn.execute("SELECT infohash, title FROM torrents WHERE code_key IS NULL").fetchall()
        for row in rows:
            parsed = parse_code(row["title"])
            if parsed:
                conn.execute(
                    "UPDATE torrents SET code=?, code_key=? WHERE infohash=?",
                    (parsed[0], parsed[1], row["infohash"]),
                )

    # 番号规则升级（v2：日期式带厂牌后缀）后整表重算一次，幂等
    done = conn.execute("SELECT 1 FROM settings WHERE key='migration.numbering_v2'").fetchone()
    if not done:
        for row in conn.execute("SELECT infohash, title FROM torrents").fetchall():
            parsed = parse_code(row["title"])
            conn.execute(
                "UPDATE torrents SET code=?, code_key=? WHERE infohash=?",
                (parsed[0] if parsed else None, parsed[1] if parsed else None, row["infohash"]),
            )
        conn.execute(
            "INSERT OR REPLACE INTO settings(key, value, updated_at) VALUES('migration.numbering_v2','1',?)",
            (int(time.time()),),
        )

    # 下载番号台账 v1：把历史 download_log 按番号聚合进来（幂等）
    if not conn.execute(
        "SELECT 1 FROM settings WHERE key='migration.downloaded_codes_v1'"
    ).fetchone():
        statuses = "('added','exists','completed','removed')"
        conn.execute(
            f"""
            INSERT OR IGNORE INTO downloaded_codes(
                code_key, code, infohash, title, status, blocked, times,
                first_at, last_at, finished_at)
            SELECT t.code_key,
                   COALESCE(MAX(t.code), MAX(t.code_key)),
                   (SELECT d2.infohash FROM download_log d2
                      JOIN torrents t2 ON t2.infohash = d2.infohash
                     WHERE t2.code_key = t.code_key AND d2.status IN {statuses}
                     ORDER BY d2.added_at DESC LIMIT 1),
                   MAX(t.title),
                   (SELECT d3.status FROM download_log d3
                      JOIN torrents t3 ON t3.infohash = d3.infohash
                     WHERE t3.code_key = t.code_key AND d3.status IN {statuses}
                     ORDER BY d3.added_at DESC LIMIT 1),
                   1, COUNT(*), MIN(d.added_at), MAX(d.added_at), MAX(d.finished_at)
              FROM download_log d JOIN torrents t ON t.infohash = d.infohash
             WHERE t.code_key IS NOT NULL AND d.status IN {statuses}
             GROUP BY t.code_key
            """
        )
        conn.execute(
            "INSERT OR REPLACE INTO settings(key, value, updated_at) VALUES(?,?,?)",
            ("migration.downloaded_codes_v1", "1", int(time.time())),
        )

    # FC2 的 key 统一成 FC2<数字>（`FC2-PPV-5004007` 与 `FC2-5004007` 是同一部片）。
    # 老库里存的是 FC2PPV5004007，跟站点写进 site_codes 的 FC25004007 对不上，
    # 位次和分类就挂不上去。这里把三张表的旧 key 一起改写（幂等，只跑一次）。
    if not conn.execute(
        "SELECT 1 FROM settings WHERE key='migration.fc2_key_v1'"
    ).fetchone():
        for table in ("torrents", "site_codes", "downloaded_codes"):
            conn.execute(
                f"""UPDATE OR IGNORE {table}
                       SET code_key = 'FC2' || substr(code_key, 7)
                     WHERE code_key LIKE 'FC2PPV%' AND substr(code_key, 7) != ''
                       AND substr(code_key, 7) GLOB '[0-9]*'"""
            )
        conn.execute(
            "INSERT OR REPLACE INTO settings(key, value, updated_at) VALUES(?,?,?)",
            ("migration.fc2_key_v1", "1", int(time.time())),
        )

    # `FC2-5009781` 这种写法以前抽不出番号（只认 FC2-PPV-xxxxxxx），这些行的
    # code_key 是空的：站点把位次和分类写进 site_codes 后对不上，详情里就退回
    # nyaa 的分类。这里按新规则补一遍（幂等，只跑一次）。
    if not conn.execute(
        "SELECT 1 FROM settings WHERE key='migration.fc2_short_code'"
    ).fetchone():
        rows = conn.execute(
            "SELECT infohash, title FROM torrents WHERE code_key IS NULL AND title LIKE '%FC2%'"
        ).fetchall()
        fixed = 0
        for row in rows:
            parsed = parse_code(row["title"])
            if not parsed:
                continue
            conn.execute(
                "UPDATE torrents SET code=?, code_key=? WHERE infohash=?",
                (parsed[0], parsed[1], row["infohash"]),
            )
            fixed += 1
        conn.execute(
            "INSERT OR REPLACE INTO settings(key, value, updated_at) VALUES(?,?,?)",
            ("migration.fc2_short_code", str(fixed), int(time.time())),
        )

    # 老库：torrents.source_id 只是「第一个见到它的源」，先按它回填一份多对多映射，
    # 之后榜单 / 标签页再抓到时映射里会多出各自的 (source_id, infohash)
    if not conn.execute(
        "SELECT 1 FROM settings WHERE key='migration.source_items'"
    ).fetchone():
        conn.execute(
            """INSERT OR IGNORE INTO source_items(source_id, infohash, first_at)
               SELECT source_id, infohash, first_seen FROM torrents WHERE source_id IS NOT NULL"""
        )
        conn.execute(
            "INSERT OR REPLACE INTO settings(key, value, updated_at) VALUES(?,?,?)",
            ("migration.source_items", "1", int(time.time())),
        )

    # site_codes 新加的 release_at（站点发售日）：老库先从「本源入库的行」补一遍。
    # JavDB 行的 published_at 本来就是站点上的日期（当地 0 点），直接搬过来即可；
    # 没被站点自己抓到的番号留空，下一轮列表刷新会补上。
    if not conn.execute(
        "SELECT 1 FROM settings WHERE key='migration.site_release_at'"
    ).fetchone():
        conn.execute(
            """UPDATE site_codes SET release_at = (
                   SELECT t.published_at FROM torrents t
                    WHERE t.code_key = site_codes.code_key
                      AND t.source_id IN (SELECT id FROM sources WHERE kind = 'javdb')
                    ORDER BY t.published_at DESC LIMIT 1)
                WHERE release_at IS NULL"""
        )
        conn.execute(
            "INSERT OR REPLACE INTO settings(key, value, updated_at) VALUES(?,?,?)",
            ("migration.site_release_at", "1", int(time.time())),
        )

    # 老版本记 JavDB 位次时顺手 UPDATE 了 torrents，把 nyaa 那些行也写上了
    # 「站点第 N 位 + 抓取时间」，nyaa 视图的卡片因此显示「更新 刚刚」。
    # 位次现在只存 site_codes（按源隔离），这里把非番号站行上的残留清掉。
    if not conn.execute(
        "SELECT 1 FROM settings WHERE key='migration.clean_nyaa_site_rank'"
    ).fetchone():
        conn.execute(
            """UPDATE torrents SET site_rank = NULL, site_rank_at = NULL
                WHERE source_id IN (SELECT id FROM sources
                                     WHERE COALESCE(kind, 'nyaa') != 'javdb')"""
        )
        conn.execute(
            "INSERT OR REPLACE INTO settings(key, value, updated_at) VALUES(?,?,?)",
            ("migration.clean_nyaa_site_rank", "1", int(time.time())),
        )

    # 同一份文件只算一份：payload_key = 番号（或 infohash）+ 体积桶。
    # 加列在 init_db 里就地完成，这里只回填一次。
    if not conn.execute(
        "SELECT 1 FROM settings WHERE key='migration.payload_key_v1'"
    ).fetchone():
        rows = conn.execute("SELECT infohash, code_key, size_bytes FROM torrents").fetchall()
        payload = [
            (make_payload_key(row["code_key"], row["infohash"], row["size_bytes"] or 0), row["infohash"])
            for row in rows
        ]
        if payload:
            conn.executemany("UPDATE torrents SET payload_key=? WHERE infohash=?", payload)
        conn.execute(
            "INSERT OR REPLACE INTO settings(key, value, updated_at) VALUES(?,?,?)",
            ("migration.payload_key_v1", "1", int(time.time())),
        )

    # 折叠物化的一次性回填（之后由 feed 每轮 rebuild_primary 维护）
    if not conn.execute(
        "SELECT 1 FROM settings WHERE key='migration.is_primary_v1'"
    ).fetchone():
        conn.execute(
            "UPDATE torrents SET primary_key = COALESCE(code_key, 'h:' || infohash),"
            " sort_added = COALESCE(site_rank_at, first_seen, published_at)"
        )
        _rebuild_primary(conn)
        conn.execute(
            "INSERT OR REPLACE INTO settings(key, value, updated_at) VALUES(?,?,?)",
            ("migration.is_primary_v1", "1", int(time.time())),
        )

    # 早期版本建过一张空的分词表 t_fts，代码从来不读它，白占 schema。
    conn.execute("DROP TABLE IF EXISTS t_fts")


def _rebuild_primary(conn) -> int:
    """重算「每个番号留哪一条」。返回被标记为主行的条数。

    seeders 每轮刷新都会变，代表行会漂移，所以 feed 每轮结束都要跑一次；
    全表 UPDATE 在 1.4 万行上约 150ms，放在后台循环里不挡请求。
    """
    conn.execute("UPDATE torrents SET is_primary = 0")
    cur = conn.execute(
        """UPDATE torrents SET is_primary = 1 WHERE rowid IN (
               SELECT rowid FROM (
                   SELECT rowid, ROW_NUMBER() OVER (
                       PARTITION BY COALESCE(primary_key, 'h:' || infohash)
                       ORDER BY seeders DESC, size_bytes DESC, rowid) AS rn
                     FROM torrents)
                WHERE rn = 1)"""
    )
    return cur.rowcount


def rebuild_primary() -> int:
    with session() as conn:
        return _rebuild_primary(conn)


def init_db() -> None:
    with session() as conn:
        conn.executescript(SCHEMA)
        _migrate(conn)
        _migrate_cover_paths(conn)
        _setup_fts(conn)
        now = int(time.time())
        for key, value in DEFAULTS.items():
            conn.execute(
                "INSERT OR IGNORE INTO settings(key, value, updated_at) VALUES(?,?,?)",
                (key, json.dumps(value, ensure_ascii=False), now),
            )
