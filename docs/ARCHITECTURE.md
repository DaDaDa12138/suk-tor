# Suk 架构与运行审查（2026-12）

这份文档回答两个问题：**系统现在由哪些部分组成**，以及**哪些地方在真实运行中出过问题**。
设计取舍的历史细节仍在 [DESIGN.md](DESIGN.md)，这里只保留当前状态与结论。

## 1. 总览

```text
sources (RSS / JavDB / nyaa / Knaben / TPB)
        │  feed.loop 每 10 分钟一轮
        ▼
sites.fetch ──► repo.upsert_items ──► SQLite (data/suk.db, WAL)
                    │                    │
                    ├─ covers.enqueue    ├─ FTS5 trigram（标题搜索）
                    ├─ translate.enqueue ├─ downloaded_codes / download_log（台账）
                    └─ rules.apply_new   └─ source_items（源归属）
        │
        ▼
FastAPI (/api/feed, /api/bootstrap, /api/downloads …)
        │  单进程 uvicorn，14 个 _supervise 后台循环
        ▼
React 19 SPA（Vite，/assets 长缓存）+ /covers、/gallery 静态文件
        │
        ▼
qBittorrent（只读状态 + 仅提交种子）+ mihomo（HTTP 代理池）+ 通知通道
```

### 后端分层

| 层 | 主要文件 | 职责 |
| --- | --- | --- |
| 入口/生命周期 | `backend/app/main.py` | 初始化 DB、鉴权、源、封面队列；启动/监督后台循环；中间件、静态文件、SPA fallback |
| API | `backend/app/api/*.py` | 86 条路由；参数校验、鉴权、序列化、ETag |
| 领域 | `feed.py`、`covers.py`、`gallery.py`、`sites*.py`、`rules.py`、`ratings.py`、`translate_worker.py` | 抓取、封面、图集、规则、评分、翻译 |
| 数据 | `repo*.py`、`db.py`、`schema.py`、`settings_store.py` | SQL、迁移、物化列、设置缓存 |
| 外部 | `qbit.py`、`net.py`、`proxy_pool.py`、`proxycore.py`、`notify.py`、`backup.py` | qB、HTTP/代理、mihomo、通知、备份 |

### 前端

- `App.tsx`：顶栏、四个 tab（种子库 / 下载 / 规则 / 设置）、`ErrorBoundary`。
- `FeedPage.tsx`：只负责编排；筛选在 `hooks/useFeedFilters.ts`，分页/静默合并在 `hooks/useFeedPagination.ts`，工具栏在 `FeedToolbar.tsx`。
- `DetailModal.tsx`、`TorrentCard.tsx`、`DownloadsPage.tsx`、`DeferredWorkbench.tsx`、`RulesPage.tsx`、`SettingsPage.tsx`。
- 状态三层：URL（可分享）→ localStorage（`suk.feed.filters.v3`）→ 组件状态；`readFeedState` 以 URL 优先。

### 数据流的关键点

1. **源归属不是种子属性。** 同一 infohash 可能同时出现在 nyaa 和 JavDB；`torrents` 只存首见源，站点视图必须读 `source_items(source_id, infohash)` 的标题/链接，不能直接序列化 `view_url`。
2. **折叠是写入期物化。** `primary_key`（番号或 `h:infohash`）决定同组只显示一条；`is_primary` 由 `upsert_items` 与 `set_peers_many` 增量维护，启动时全表校准一次。
3. **台账只追加事实。** 完成/移除用批量 `complete_downloads` / `mark_removed_many`，不改 `downloaded_codes.times`、`last_at`；否则每次轮询都像「又下载了一次」，并让分面缓存持续失效。
4. **封面是异步队列。** `covers.process` 选图（竖版优先、跨番号广告图过滤）→ Pillow 转 WebP → 写 `cover_path/cover_hash`；失败有 attempts/重试上限。
5. **时间字段各司其职。** `published_at` 保留旧语义（nyaa 是 RSS 发帖时刻，番号站是番号发售日）；新字段 `torrent_posted_at` 是种子发布时刻，`source_published_at` 是源站明确给出的绝对发布时间，`time_kind` / `time_precision` / `time_source` 记录口径与精度。没有绝对时间时写 NULL，不拿 `now` 或首次发现冒充发布时间；`first_seen` / `source_items.first_at` 只表示首次发现。全局 `sort=date` 按可信发布时间 `COALESCE(torrent_posted_at, source_published_at, 旧版源站发帖时间)`，缺失排最后；源站视图只采用该源确认的 `source_published`。`sort=published` 只看发布时间，`sort=first_seen` 只看首次发现，`sort=source_order` 用站点位次；时间范围筛选与所选排序维度一致。分组折叠取组内 MAX 时间，但保留代表条目的来源。
6. **JavDB 多版本与增量复检。** `sites_javdb._fetch_javdb` 逐个解析 magnet 锚点（每个作品最多 40 个），每个版本独立保存 infohash、体积、清晰度标签、来源与可信时间；1–10 GiB 之外仍保留为未入选记录，不在入库前丢弃。旧番号不再永久跳过：`detail_state(source_id, detail_key)` 记录最近复检与失败次数，默认 TTL 24 小时（`feed.javdb_recheck_ttl_sec`），失败按 300 秒 × 2^(n-1) 退避、最长 6 小时；新作品优先分配详情预算。单轮全部计划详情失败才让源失败，部分失败保留成功条目且不推进 `last_ok`。规则路径只记录命中，不自动加种。
7. **选种只依据版本自身证据。** `selector.py` 对同番号每个 infohash 独立评估：体积必须满足 1 GiB ≤ size < 10 GiB、hash 合法、来源属于已配置源；清晰度只读该版本自己的标题与 `version_tags`（4K/2160p 最高，1080p、720p 依次；冲突或未知降级），不把同组其他版本的标签套过来。状态分 available / insufficient / unprobed / expired；只有已实测达到 `qbit.deferred_min_seeders` 的版本才 `sendable`，未探测不视为死种。`GET /api/codes/{code_key}/live` 按需有界探测并返回每版 seeders/leechers/completed、推荐与原因；缓存 5 分钟（LRU 64、并发 4、single-flight），静态推荐只依据库内证据，实时结论以探测结果为准。
8. **qB 只读 + 仅提交种子。** `qbit.py` 用白名单限定请求：登录、版本、`torrents/info`、`sync/maindata`、`torrents/categories`、`torrents/files`、`torrents/properties` 与 `torrents/add`；未知请求直接失败关闭。提交只发送 urls（及可选 savepath/category），分类必须已存在，不创建/修改远端分类、标签、暂停、限速或偏好；旧控制接口返回 410。旧版视频过滤循环已移除；`deferred` 只对通过策略且明确授权的到期记录提交，旧库候补标 `legacy_review`，需显式重新登记；规则路径只记录、不写 qB。前端下载页只读同步状态，暂停/继续/删除/限速均在 qBittorrent 操作。
9. **采集源健康读快照，重试走同一把锁。** `sources` 增加 `last_ok` / `last_new`（旧库 NULL 表示尚无记录，不伪造成功）；`GET /api/sources/health` 一次聚合所有源，不返回 URL/params，错误经 `redact.sanitize_error` 去掉 URL、凭据、Header 与堆栈。`POST /api/sources/{id}/retry` 只启动后台单源任务，和 `feed.loop` 共用 `_refresh_lock`，受全局退避、JavDB 刷新间隔、限流冷却与手动冷却约束；重复提交返回 busy，不并发抓取。
10. **候补队列是带认领的持久状态机。** `deferred_downloads` 增加 `last_check_at` / `seeders_known` / `claim_at` / `claim_owner` / `priority` / `policy_state` / `policy_reason`，`GET /api/deferred` 用绑定参数分页（默认 50，最大 200）、按 infohash 唯一 tie-breaker 稳定排序，搜索转义 LIKE 通配符，`status=""` 表示全部历史；响应同时给匹配总数与全局 stats。发送、取消、重新登记共用 `deferred.mutation_lock`，每条任务通过 `claim_at` CAS 认领；qB 超时后先按 infohash 回查，已存在才标 `sent`，未确认则保留 `waiting` 并延后复检，不会盲目重发。`sent` 表示已确认存在于 qB，不等于下载完成，不能复活；`cancelled` / `expired` 必须显式 `action=requeue` 才重置 `attempts` / `first_at`。旧库 waiting 记录带 `legacy_review` 策略标记，不自动发送，需显式重新登记。所有错误经 `redact.sanitize_error` 脱敏；终态备注不附带失败建议。
11. **版本列表与台账按 infohash 对齐。** `repo.versions_for_codes` 批量返回同番号全部版本，`codes_for_hashes` 从 `torrents` 与 `downloaded_codes` 回填番号；实时任务卡片显示番号与版本数，但下载/发送仍以具体 infohash 为单位，近似体积只提示「可能重复」不做强去重。

## 2. 运行循环

`SUK_WORKERS=1`（默认）时启动：feed、cover、gallery、done-watcher、peers、javdb-auth、maintenance、backup、ratings、proxy-core、translate、deferred。每个都套 `_supervise`，循环退出或抛异常会退避重启；`SUK_WORKERS=0` 只提供页面/API。

| 循环 | 周期 | 失败表现 |
| --- | --- | --- |
| feed | 10 分钟（JavDB 按源节流） | 单源失败写 `feed_state.error`，不拖垮其它源；成功清零连续失败计数，手动重试与轮询串行 |
| peers | 30 分钟 | tracker 失败跳过；更新 seeders 后立即重算 primary |
| covers/gallery | 队列驱动 | 失败标 `failed`，超过 attempts 不再重试 |
| maintenance | 6 小时检查，24 小时执行 | 清理旧行/封面，VACUUM 可选 |
| backup | 30 分钟检查，按小时数执行 | sqlite backup API + tar，保留份数/字节上限 |
| translate | 30 秒 | 429 暂停/冷却，单条失败标 failed |
| deferred | 60 秒 | 只复检通过策略且明确授权的到期候补，做种数达到阈值后仅提交种子；每轮最多发送 2 条，认领 + 互斥串行，失败 2 倍退避最长 6 小时；超时先回查 qB；旧库 `legacy_review` 需显式重新登记 |

## 3. 本次审查发现并修复的问题

### 3.1 五个运行 bug 与四个性能问题

| 位置 | 现象 | 原因 | 修复 |
| --- | --- | --- | --- |
| `maintenance.py:213` | 每 6 小时 `maintenance loop failed: name 'mem' is not defined` | 用了 `mem.trim` 但没导入 | 导入 `mem`；加回归测试 |
| `sites_javdb.py:348/445` | 异常分支 `NameError: logger` | 模块没有 logger | 补 `logging.getLogger(__name__)` |
| `gallery.py:238` | 图集失败时 `UnboundLocalError: FAILED` | `worker_loop` 赋值全局但没 `global` | 补 `global LAST_ERROR, FAILED`；加回归测试 |
| `videofilter.py` | 健康页长期显示 `torrents/files -> 404` | 404 是任务被 qB 删除的正常竞态，却写进 `LAST_ERROR` 且永不清理 | 404 不写错误；每轮结束用本轮结果覆盖 `LAST_ERROR` |
| `peers.py` | `last_run=1503119`（不是 epoch） | 用 `loop.time()` 单调时钟 | 改 `time.time()` |
| `repo.set_peers` | `bad_primary=2`（同番号代表行不是做种最多） | 只更新 seeders，不重算 primary | 新增 `set_peers_many`，批量写后按受影响 key 重算 |
| `db._rebuild_primary` | 每轮 feed 一次 500ms 写事务，慢查询 500–700ms | 先全表 `is_primary=0` 再写回；22k 行全部重写 | 临时表选赢家，只更新状态变化的行；不再每轮跑，启动时校准 |
| `repo_list` | 站点视图 150–180ms | 窗口函数物化 `t.*`；`EXISTS` 逐行探测 | 窄窗口（rowid + 排序键）+ `JOIN source_items`；p95 111→49ms |
| `feed.backfill` | 每 10 分钟 `slow query list_torrents 489–544ms` | 补历史用 `list_torrents(limit=1)` 数源条目，冷缓存把 count 放大到 500ms | 新增 `repo.source_item_count`（主键 count），补历史不再走列表查询 |

### 3.2 数据检查

生产（2026-12-03 22:30，23,012 行）：`quick_check=ok`，`log_missing_torrent=0`，`dc_missing_code=0`，`ok_no_file=0`，`no_primary/multi_primary=0`，`bad_primary` 修复前 2、03d 后 0；`future_pub=18` 为外站发布时间超前，展示层不据此排序。`downloaded_codes` 的 `removed` 行保留旧 `last_at`，避免「已下载」条目在会话中途重新出现。

### 3.3 未列入 bug、但需要知道的限制

- `ratings` 的 `451 Unavailable For Legal Reasons` 是 JavDB 风控，不是代码异常；重试会加重封禁，保持跳过。
- `javdb_auth` 的 OCR 识别率本身有限（约 30%），账号密码登录是兜底，主要靠 Cookie；`ocr_ready` 只在真正加载模型后才为 true，启动时为 false 是正常的。
- `all_versions` 仍会扫全表（README/DESIGN 已记录为取舍），本次没有改。
- `FeedPage` 的 `showDl` 默认 true；老 localStorage 键已升到 v3，避免 v2 写下的 `false` 继续压住默认值。

## 4. 发布与回滚

生产只在远端主机：`/opt/suk`，容器 `suk` 只监听回环端口，OpenResty 反代 `suk.example.com`。本地只做构建、测试、镜像验证。

```bash
# 本地验证
.venv/bin/python -m pytest -q
cd frontend && npx vitest run --silent && npx tsc --noEmit && npm run build

# 构建/推送（显式 tag；latest 也指向同一 digest）
TAG=2026-12-03b PUSH=1 scripts/release.sh 2026-12-03b

# 远端升级（脚本先 pull tag 再 retag latest，并校验运行中 Image ID）
HOST=root@<host> SSH_PORT=<port> scripts/upgrade.sh 2026-12-03b

# 回滚
HOST=root@<host> SSH_PORT=<port> scripts/rollback.sh
```

升级脚本会检查容器实际运行的镜像 ID；如果 compose 里写死了旧 tag，会判 `stale-image` 并回滚，而不是把「旧容器还 healthy」当成功。
