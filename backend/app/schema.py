"""建表语句。

拆出 `db.py` 只是为了让那个文件回到「连接 + 迁移 + 事务」的体量；
这些 DDL 除了加表加列以外不改逻辑。
"""

from __future__ import annotations

SCHEMA = """
CREATE TABLE IF NOT EXISTS torrents (
    infohash       TEXT PRIMARY KEY,
    title          TEXT NOT NULL,
    work_title     TEXT,
    view_url       TEXT NOT NULL,
    torrent_url    TEXT,
    magnet         TEXT,
    category_id    TEXT,
    category_name  TEXT,
    source_scope TEXT,
    code           TEXT,
    code_key       TEXT,
    size_bytes     INTEGER DEFAULT 0,
    seeders        INTEGER DEFAULT 0,
    leechers       INTEGER DEFAULT 0,
    completed      INTEGER DEFAULT 0,
    -- 0 = 来源没有提供可信活跃度（未知），1 = 实测/来源上报（含真 0）
    seeders_known  INTEGER NOT NULL DEFAULT 1,
    published_at   INTEGER NOT NULL,
    -- 源站「发帖/上架」时间：nyaa 是 RSS pubDate；番号站没有精确发帖时间，
    -- 用本源第一次看到它的时刻（first_seen）近似，绝不能用番号发售日。
    source_posted_at INTEGER,
    torrent_posted_at INTEGER,
    source_published_at INTEGER,
    version_tags TEXT,
    version_title_raw TEXT,
    quality_evidence TEXT,
    quality_conflict INTEGER NOT NULL DEFAULT 0,
    time_conflict INTEGER NOT NULL DEFAULT 0,
    size_raw TEXT,
    time_raw TEXT,
    time_kind TEXT,
    time_precision TEXT,
    time_source TEXT,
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
    cover_hash     TEXT,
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
-- 同一张图被大量不同番号复用 = 站点广告图，选图时按 content hash 拒掉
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
    progress  REAL DEFAULT 0,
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
    -- Monotonic version incremented inside the same transaction as every
    -- completed JavDB list rank sample; used to invalidate rank-based cursors.
    rank_sample_version INTEGER NOT NULL DEFAULT 0,
    last_run         INTEGER,
    last_count       INTEGER,
    last_error       TEXT,
    last_ok          INTEGER,
    last_new         INTEGER,
    last_stats       TEXT,
    -- v2026-12-23e: formal external source binding (never contains credentials)
    external_api     INTEGER NOT NULL DEFAULT 0,
    external_origin  TEXT,
    external_contract TEXT,
    external_auth_status TEXT DEFAULT 'unknown',
    external_auth_scope TEXT,
    external_auth_evidence TEXT,
    external_auth_verified_at INTEGER,
    external_credential_revision INTEGER DEFAULT 0,
    external_evidence_version INTEGER DEFAULT 0,
    external_service_instance TEXT,
    external_upstream_identity TEXT,
    external_connection_result TEXT,
    external_connection_at INTEGER,
    external_connection_http INTEGER,
    external_connection_message TEXT,
    external_connection_credential_revision INTEGER DEFAULT 0,
    external_enabled_at INTEGER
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
    want_tags    TEXT DEFAULT '',
    exclude_tags TEXT DEFAULT '',
    want_maker   TEXT DEFAULT '',
    min_score    REAL DEFAULT 0,
    min_votes    INTEGER DEFAULT 0,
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
-- 死种候补：手动发送时实时 scrape 不到做种，就先记在这里。
-- 后台按 next_at 复检；有足够做种后自动补发到 qBittorrent。
-- status: waiting / sent / cancelled / expired
CREATE TABLE IF NOT EXISTS deferred_downloads (
    infohash   TEXT PRIMARY KEY,
    code_key   TEXT,
    code       TEXT,
    title      TEXT,
    size_bytes INTEGER NOT NULL DEFAULT 0,
    source_id  INTEGER,
    payload_key TEXT,
    seeders    INTEGER NOT NULL DEFAULT 0,
    leechers   INTEGER NOT NULL DEFAULT 0,
    completed  INTEGER NOT NULL DEFAULT 0,
    status     TEXT NOT NULL DEFAULT 'waiting',
    attempts   INTEGER NOT NULL DEFAULT 0,
    first_at   INTEGER NOT NULL,
    last_at    INTEGER NOT NULL,
    next_at    INTEGER NOT NULL,
    sent_at    INTEGER,
    error      TEXT,
    last_check_at  INTEGER,
    seeders_known  INTEGER NOT NULL DEFAULT 0,
    claim_at       INTEGER NOT NULL DEFAULT 0,
    claim_owner    TEXT,
    priority       INTEGER NOT NULL DEFAULT 0,
    policy_state   TEXT NOT NULL DEFAULT 'legacy_review',
    policy_reason  TEXT,
    auth_kind      TEXT,
    auth_at        INTEGER,
    auth_hash      TEXT,
    auth_policy_version TEXT,
    auth_savepath  TEXT,
    auth_category  TEXT,
    -- 用户明确选定的来源与证据版本；发送前必须重新核对，旧记录为空时不得自动发送。
    auth_source_id INTEGER,
    evidence_rev   TEXT,
    -- v2026-12-21c：候补生命周期与 work_code 授权快照。
    lifecycle_state TEXT NOT NULL DEFAULT '',
    scope TEXT NOT NULL DEFAULT 'exact_hash',
    auth_code_key TEXT,
    auth_rule_version TEXT,
    auth_sources_json TEXT NOT NULL DEFAULT '[]',
    auth_size_min INTEGER,
    auth_size_max INTEGER,
    auth_min_seeders INTEGER,
    auth_expires_at INTEGER,
    auth_operator TEXT,
    archived_at INTEGER,
    archive_reason TEXT,
    terminal_reason TEXT,
    last_reconcile_at INTEGER,
    last_reconcile_reason TEXT,
    selected_hash TEXT,
    selected_source_id INTEGER,
    selected_rev TEXT,
    preview_token TEXT,
    task_revision INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_deferred_due ON deferred_downloads(status, next_at);

-- 智能下载的幂等记录：request_id 绑定用户、目标与筛选范围指纹；重放返回同一结果，
-- 进程重启或请求超时也不会让同一个 request_id 二次提交。
CREATE TABLE IF NOT EXISTS smart_operations (
    request_id   TEXT PRIMARY KEY,
    user         TEXT NOT NULL,
    fingerprint  TEXT NOT NULL,
    mode         TEXT NOT NULL,
    code_key     TEXT,
    infohash     TEXT,
    status       TEXT NOT NULL,
    result_json  TEXT NOT NULL DEFAULT '{}',
    created_at   INTEGER NOT NULL,
    updated_at   INTEGER NOT NULL,
    stage         TEXT NOT NULL DEFAULT '',
    selected_json TEXT NOT NULL DEFAULT '{}',
    selected_infohash TEXT,
    selected_source_id INTEGER,
    evidence_rev  TEXT,
    target_json   TEXT NOT NULL DEFAULT '{}',
    config_fp     TEXT,
    scope_json    TEXT NOT NULL DEFAULT '{}',
    summary_json  TEXT NOT NULL DEFAULT '{}',
    policy_version INTEGER NOT NULL DEFAULT 1,
    check_at      INTEGER,
    resolved_at   INTEGER,
    last_error    TEXT,
    submit_disposition TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_smart_operations_code ON smart_operations(user, mode, code_key, updated_at);

-- 番号站在列表页看到的「番号 → 位次」。同一个番号可能先被 nyaa 收录（torrents.source_id
-- 是 nyaa 的源），但它在 JavDB 首页仍然是最新那批；这张表把「站点视图」和「入库来源」分开。
CREATE TABLE IF NOT EXISTS site_codes (
    code_key      TEXT NOT NULL,
    source_id     INTEGER NOT NULL,
    site_rank     INTEGER,
    site_rank_at  INTEGER,
    -- 1 = code was present in this source's latest completed list sample;
    -- 0 = historical rank retained from an older completed sample.
    site_rank_current INTEGER NOT NULL DEFAULT 0,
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
-- Normalized lookup index: source-scoped rank/release/year queries search only
-- the current source's canonical key instead of scanning historical site rows.

-- 种子 ↔ 订阅源：一个种子可以同时被「最新」「榜单」「标签页」抓到，归属是多对多。
-- torrents.source_id 只记「第一个见到它的源」，首页按源筛选要走这张表。
CREATE TABLE IF NOT EXISTS source_items (
    source_id INTEGER NOT NULL,
    infohash  TEXT NOT NULL,
    -- 本源自己看到的番号 key；不随其他来源更新 torrents.code_key 而改变。
    source_code_key TEXT,
    first_at  INTEGER,
    -- 本源的上架时间：nyaa 用种子发布时刻；番号站没有精确值，用本源首次看到的时间。
    posted_at INTEGER,
    -- 本源看到的那份标题 / 详情页：同一个种子可能先在 nyaa 入库，
    -- 站点视图要用本源自己的标题与链接，不能把 nyaa 的地址带过去。
    title     TEXT,
    url       TEXT,
    size_bytes INTEGER,
    magnet     TEXT,
    version_tags TEXT,
    version_title_raw TEXT,
    quality_evidence TEXT,
    quality_conflict INTEGER NOT NULL DEFAULT 0,
    time_conflict INTEGER NOT NULL DEFAULT 0,
    size_raw TEXT,
    time_raw TEXT,
    work_title TEXT,
    time_kind TEXT,
    time_precision TEXT,
    time_source TEXT,
    -- 本源自己上报的大小与全局/其他源冲突时置 1；未解决前不参与发送。
    size_conflict INTEGER NOT NULL DEFAULT 0,
    -- v2026-12-21c：按来源标题修订维护的翻译队列（源内译文，绝不跨来源借用）。
    tr_status TEXT NOT NULL DEFAULT 'pending',
    tr_src_hash TEXT NOT NULL DEFAULT '',
    tr_attempts INTEGER NOT NULL DEFAULT 0,
    tr_next_at INTEGER NOT NULL DEFAULT 0,
    tr_updated_at INTEGER NOT NULL DEFAULT 0,
    -- v2026-12-23m: stable upstream version id and tri-state flags; NULL is unknown,
    -- 0 is an explicit false (do not collapse false into missing).
    magnet_id TEXT,
    is_hd INTEGER,
    has_subtitle INTEGER,
    PRIMARY KEY (source_id, infohash)
);
CREATE INDEX IF NOT EXISTS idx_si_hash ON source_items(infohash);

-- Per-source write evidence for detail-page fields that live in the shared
-- torrents row.  Presence of a row means that source wrote the field; the value
-- is the source-local observation.  Shared hash-level fields (cover/files/...)
-- do not use this table.
CREATE TABLE IF NOT EXISTS source_detail_fields (
    source_id INTEGER NOT NULL,
    infohash  TEXT NOT NULL,
    field     TEXT NOT NULL,
    value     TEXT,
    updated_at INTEGER NOT NULL,
    PRIMARY KEY (source_id, infohash, field)
);
CREATE INDEX IF NOT EXISTS idx_sdf_hash_field ON source_detail_fields(infohash, field);

-- v2026-12-23m: source-scoped work metadata.  Work identity is the source's own
-- upstream id (JavBus movie id), never a global code_key or one infohash.
CREATE TABLE IF NOT EXISTS source_works (
    source_id INTEGER NOT NULL,
    work_key TEXT NOT NULL,
    work_id TEXT NOT NULL,
    title TEXT,
    title_source TEXT,
    release_date TEXT,
    release_date_raw TEXT,
    release_precision TEXT,
    release_at INTEGER,
    duration_min INTEGER,
    duration_status TEXT,
    cover_ref TEXT,
    cover_width INTEGER,
    cover_height INTEGER,
    cover_status TEXT,
    sample_count INTEGER,
    metadata_status TEXT,
    metadata_revision INTEGER NOT NULL DEFAULT 1,
    metadata_hash TEXT,
    observed_at INTEGER,
    updated_at INTEGER,
    attempt_status TEXT,
    attempt_at INTEGER,
    PRIMARY KEY (source_id, work_key)
);
CREATE INDEX IF NOT EXISTS idx_sw_release ON source_works(source_id, release_at);
CREATE INDEX IF NOT EXISTS idx_sw_title ON source_works(source_id, title);

-- Stable Property dictionary.  Legacy string-only values are never inserted here:
-- they have no upstream id and stay on the work row as legacy=1.
CREATE TABLE IF NOT EXISTS source_properties (
    source_id INTEGER NOT NULL,
    role TEXT NOT NULL,
    property_id TEXT NOT NULL,
    name TEXT NOT NULL,
    name_zh TEXT,
    first_seen_at INTEGER,
    last_seen_at INTEGER,
    updated_at INTEGER,
    PRIMARY KEY (source_id, role, property_id)
);
CREATE INDEX IF NOT EXISTS idx_sp_name ON source_properties(source_id, role, name);

CREATE TABLE IF NOT EXISTS source_work_properties (
    source_id INTEGER NOT NULL,
    work_key TEXT NOT NULL,
    role TEXT NOT NULL,
    property_id TEXT NOT NULL DEFAULT '',
    name TEXT NOT NULL,
    name_key TEXT NOT NULL DEFAULT '',
    legacy INTEGER NOT NULL DEFAULT 0,
    observed_at INTEGER,
    revision INTEGER NOT NULL DEFAULT 1,
    PRIMARY KEY (source_id, work_key, role, property_id, name_key)
);
CREATE INDEX IF NOT EXISTS idx_swp_prop ON source_work_properties(source_id, role, property_id);

CREATE TABLE IF NOT EXISTS source_work_tags (
    source_id INTEGER NOT NULL,
    work_key TEXT NOT NULL,
    tag TEXT NOT NULL,
    tag_key TEXT NOT NULL,
    observed_at INTEGER,
    PRIMARY KEY (source_id, work_key, tag_key)
);

-- Only local, already-known related works are linked.  Never auto-fetch relations.
CREATE TABLE IF NOT EXISTS source_work_relations (
    source_id INTEGER NOT NULL,
    work_key TEXT NOT NULL,
    related_work_key TEXT NOT NULL,
    relation TEXT NOT NULL DEFAULT 'similar',
    observed_at INTEGER,
    PRIMARY KEY (source_id, work_key, related_work_key, relation)
);

CREATE TABLE IF NOT EXISTS source_work_versions (
    source_id INTEGER NOT NULL,
    work_key TEXT NOT NULL,
    infohash TEXT NOT NULL,
    first_at INTEGER,
    last_at INTEGER,
    PRIMARY KEY (source_id, work_key, infohash)
);
CREATE INDEX IF NOT EXISTS idx_swv_hash ON source_work_versions(source_id, infohash);

-- Per-field evidence.  status is one of valid/empty/missing/invalid/conflict/
-- unknown/excluded/not_supported; persisted and displayed are derived counts,
-- not values.  attempt_status/attempt_at record the newest observation even
-- when it did not replace the stored trusted value (v2026-12-23aa).
CREATE TABLE IF NOT EXISTS source_work_fields (
    source_id INTEGER NOT NULL,
    work_key TEXT NOT NULL,
    field TEXT NOT NULL,
    status TEXT NOT NULL,
    source TEXT,
    reason TEXT,
    raw_value TEXT,
    observed_at INTEGER,
    revision INTEGER NOT NULL DEFAULT 1,
    truncated INTEGER NOT NULL DEFAULT 0,
    attempt_status TEXT,
    attempt_at INTEGER,
    PRIMARY KEY (source_id, work_key, field)
);
CREATE INDEX IF NOT EXISTS idx_swf_status ON source_work_fields(source_id, field, status);

-- Incremental JavDB detail state: bounded TTL/cooldown per normalized detail identity.
CREATE TABLE IF NOT EXISTS detail_state (
    source_id INTEGER NOT NULL,
    detail_key TEXT NOT NULL,
    code_key TEXT,
    last_attempt_at INTEGER,
    last_success_at INTEGER,
    next_recheck_at INTEGER NOT NULL DEFAULT 0,
    last_result TEXT,
    fail_count INTEGER NOT NULL DEFAULT 0,
    cooldown_until INTEGER NOT NULL DEFAULT 0,
    signal_key TEXT,
    signal_at INTEGER,
    -- 已尝试解析但尚未成功提交的信号；只有提交成功后才推进 signal_key。
    attempted_signal_key TEXT,
    attempted_signal_at INTEGER,
    PRIMARY KEY (source_id, detail_key)
);
CREATE INDEX IF NOT EXISTS idx_detail_recheck ON detail_state(source_id, next_recheck_at);

-- 持久化的有界待复检计划：列表已看到但本轮详情预算不足的条目，后续轮次公平补查。
CREATE TABLE IF NOT EXISTS detail_pending (
    source_id INTEGER NOT NULL,
    detail_key TEXT NOT NULL,
    code_key TEXT,
    code TEXT,
    title TEXT,
    view_url TEXT,
    date_text TEXT,
    site_rank INTEGER,
    signal_key TEXT,
    first_seen_at INTEGER,
    last_seen_at INTEGER,
    last_attempt_at INTEGER,
    PRIMARY KEY (source_id, detail_key)
);
CREATE INDEX IF NOT EXISTS idx_detail_pending_seen ON detail_pending(source_id, last_attempt_at, first_seen_at);

-- 每轮采集摘要（最多保留最近若干轮），供采集源状态面板展示覆盖率与趋势。
CREATE TABLE IF NOT EXISTS source_rounds (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    source_id INTEGER NOT NULL,
    at INTEGER NOT NULL,
    ok INTEGER NOT NULL DEFAULT 0,
    stats TEXT
);
CREATE INDEX IF NOT EXISTS idx_source_rounds_source ON source_rounds(source_id, id DESC);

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
    error    TEXT,
    attempt_status TEXT,
    attempted_at INTEGER,
    consecutive_failures INTEGER NOT NULL DEFAULT 0,
    retry_after INTEGER,
    verified_detail_id TEXT,
    attempt_url TEXT,
    attempt_detail_id TEXT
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

CREATE TABLE IF NOT EXISTS source_translations (
    source_id INTEGER NOT NULL,
    infohash TEXT NOT NULL,
    title_zh TEXT,
    status TEXT NOT NULL DEFAULT 'pending',
    src_hash TEXT,
    attempts INTEGER NOT NULL DEFAULT 0,
    updated_at INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (source_id, infohash)
);

CREATE TABLE IF NOT EXISTS work_watchlist (
    user TEXT NOT NULL,
    code_key TEXT NOT NULL,
    followed_at INTEGER NOT NULL,
    read_through INTEGER NOT NULL DEFAULT 0,
    read_keys TEXT NOT NULL DEFAULT '[]',
    updated_at INTEGER NOT NULL,
    revision INTEGER NOT NULL DEFAULT 0,
    watch_id TEXT NOT NULL DEFAULT '',
    PRIMARY KEY (user, code_key)
);
CREATE INDEX IF NOT EXISTS idx_watch_code ON work_watchlist(code_key);

CREATE TABLE IF NOT EXISTS audit_events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    at INTEGER NOT NULL,
    actor TEXT NOT NULL,
    action TEXT NOT NULL,
    target TEXT NOT NULL,
    result TEXT NOT NULL,
    detail TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_audit_events_at ON audit_events(at DESC);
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
