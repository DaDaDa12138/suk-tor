# Suk 架构与运行审查（2026-12）

这份文档回答两个问题：**系统现在由哪些部分组成**，以及**哪些地方在真实运行中出过问题**。
设计取舍的历史细节仍在 [DESIGN.md](DESIGN.md)，这里只保留当前状态与结论。

## 1. 总览

```text
sources (RSS / JavDB / JavBus API / nyaa / Knaben / TPB)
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
| 数据 | `repo*.py`、`db.py`、`schema.py`、`settings_store.py`、`time_evidence.py` | SQL、迁移、物化列、设置缓存、来源时区/日历日换算 |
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
5. **时间字段各司其职。** `published_at` 保留旧语义（nyaa 是 RSS 发帖时刻，番号站是番号发售日）；新字段 `torrent_posted_at` 是种子发布时刻，`source_published_at` 是源站明确给出的绝对发布时间或分享时间，`time_kind` / `time_precision` / `time_source` / `time_conflict` / `time_raw` 记录口径、精度、来源、冲突与原始证据。没有绝对时间时写 NULL，不拿 `now` 或首次发现冒充发布时间；`first_seen` / `source_items.first_at` 只表示首次发现。来源时区统一由 `time_evidence.py` 给出：JavDB 与 JavBus 为 Asia/Shanghai，RSS/Sukebei 等其它源为 UTC；日精度按来源地日历日比较，`min_year` 年份边界也按 Asia/Shanghai 计算，不跟宿主机时区漂移。v2026-12-18d 起同一 hash 的发布时间证据按来源分别 reconcile：日精度与同日精确时间兼容，分钟精度按分钟桶、小时精度按小时桶比较，秒精度要求相等；证据精度只向更细方向补全（day < hour < minute < second），不兼容才记 `time_conflict=1`，冲突时间不采纳、保留 `time_raw`（上限 500 字符，按排序去重合并，不无限增长），不借用其它来源或全局聚合；已有冲突后即使补到兼容的更高精度，也只细化派生时间并保留全部冲突 raw，不清冲突、不改 raw。JavBus 的 `shareDate` 是来源分享时间，源视图与 DTO 只放 `source_published_at`，不冒充种子级 `torrent_posted_at`。全局合并把显式种子发布时间（RSS 上传、JavDB 详情时间）与 share-only 回退视为不同事件：显式时间优先且顺序无关，后到的 share-only 不覆盖显式时间、不制造跨事件冲突；只有 share-only 证据时保留带标签的 `source_published` 回退。全局 `sort=date` 只在 `time_kind='source_published'` 且 `time_conflict=0` 时采用可信发布时间 `COALESCE(torrent_posted_at, source_published_at)`，缺失回退 `first_seen`；源站视图只采用该源确认且无冲突的 `source_published`，缺失回退本源 `first_at`。`sort=published` 排除冲突并降级为 unknown 排最后，默认按组内最新可信时间，日期筛选使用同一表达式；按日范围聚合把 `day@Asia/Shanghai` / `day@UTC` 编码进 `_g_prec` 避免额外窗口函数，游标签名 `time_v=4`。旧库未经验证的 `time_kind='source'`（`time_source='legacy_source'`）迁移时降级为 `unknown/legacy_unverified`，只有正常采集拿到明确证据才升级为 `source_published`。`sort=published` 只看发布时间，`sort=first_seen` 只看首次发现，`sort=source_order` 只在当前 JavDB 来源视图使用该来源的站点位次（最新完整样本行优先，历史留榜行排后；其它视图回退 `date`，不泄漏全局 rank）；单源 `sort=added` 对非 JavDB 来源用 `source_items.first_at`，混合/全局 `sort=added` 用 `torrents.first_seen`（同值按 infohash 稳定），单个 JavDB 源显式 `added` 保留旧 `sort_added`/`site_rank` 兼容分支，混合 `added` 不受站点 rank 或采样时间影响。时间范围筛选与所选排序维度一致，`days` 使用服务端冻结锚点的闭区间 `[anchor-days*86400, anchor]`，追加比锚点更新的条目不会进入已冻结窗口。分组折叠取组内 MAX 时间，并由 `_g_time/_g_hash/_g_kind/_g_prec` 返回组时间、对应 infohash、类型与精度；游标为 `["v4", sha1(排序/筛选/模式签名), k1,k2,rowid,anchor]`，`source_order` 与单个 JavDB 来源的显式 `added` 签名另绑定持久 `sources.rank_sample_version`（`rank_sample`，每次完整采样写榜位时同事务递增；同秒换位也会失效），签名不匹配或旧版游标返回 400 `cursor_invalid`，前端丢弃游标从第一页重载；不宣称跨请求的通用数据库快照一致性。
6. **JavDB 多版本与有界增量复检。** `sites_javdb._fetch_javdb` 逐个解析 magnet 锚点：最多检查 200 个锚点，按「1–10 GiB 且体积大的优先」保留最多 40 个提交解析（清晰度不参与），并记录 `anchors_total/invalid/duplicate/truncated/submitted`；1–10 GiB 之外仍保留为未入选记录。体积用 `Decimal` 精确换算（1 GiB 含、10 GiB 不含），只在确认的 DOM 行容器内读取 size/tag/time，不扫整页父文本；作品标题 `work_title` 与版本标题 `title` 分开保存。详情身份用 `/v/<id>`（回退 `code:<code_key>`），`detail_state(source_id, detail_key)` 记录 `signal_key`、TTL（默认 24h）、失败退避与下次复检；列表日期/标签变化触发一次有界优先复检，新作品优先分配详情预算。扫描到但被预算推迟的详情写入 `detail_pending(source_id, detail_key)`；待复检行按首次、信号变化、到期、尝试未完成、未知、已覆盖待清理、冷却中分类，只有真正需要复检的行才参与调度，已成功且未到期的覆盖行会在有界对账中删除；下一轮按「新作品 40% / 待复检 30% / 到期 30%」公平分配并允许补满（小预算按自然轮次轮转三类）；硬冷却（429/认证/Retry-After/退避）先于信号变化判断，冷却期内不因列表变化发起详情请求。`attempted_signal_key/attempted_signal_at` 记录本次尝试，只有成功提交后才写入 `signal_key/signal_at` 并清理 pending；`next_recheck_at` 也只在真实成功后推进。同一次采集内相同详情共享 600 秒缓存（最多 64 条），缓存键包含来源、范围与认证上下文哈希，不把不同 Cookie 的结果混用；每个来源仍独立建立 `source_items` 关系、排名与 `first_seen`。429/认证失败立即停止剩余详情、`backfill_meta` 以及同一站点后续来源；`http_requests/detail_requests/details_attempted/details_committed/backfill_requests` 统计真实请求（含 `backfill_meta`）。`last_success` 只在 `db.atomic()` 内版本、来源关系与 `detail_state` 一起提交成功后写入（提交函数不再吞异常；缓存命中的成功也会补建 detail_state）；持久化失败标 `persist_failed` 并在 300 秒后重试。单轮全部计划详情失败才让源失败，部分失败保留成功条目且不推进 `last_ok`；每轮成功/失败/部分失败都写 `source_rounds`（每源保留最近 50 轮，健康面板展示最近 5 轮）。规则路径只记录命中，不自动加种。
7. **选种只依据版本自身证据。** `selector.py` 对同番号每个 infohash 独立评估：体积必须满足 1 GiB ≤ size < 10 GiB、hash 合法、来源属于已启用的配置源；清晰度只读该版本自己的标题与 `version_tags`（4K/2160p 最高，1080p、720p 依次；通用「HD」只标「高清标签（具体分辨率未知）」不再当作 720p；冲突或未知降级），不把作品标题、同组其他版本或全站标签套过来。`repo.apply_source_evidence` 在按来源查询版本时严格使用该来源 `source_items` 的 size/magnet/title/version_tags/work_title/time，缺失关系标 `evidence_missing`，不借用全局或其它来源字段；同源重观测到不同体积标 `size_conflict=1` 并阻止发送。来源证据哈希 `evidence_rev`（来源、infohash、番号、体积、磁力与冲突标记）随查询返回，前端发送/候补必须携带 `source_id + evidence_rev`，由 `selector.resolve_candidate` 统一校验来源关系、启用状态、证据版本、大小与策略，列表、版本弹窗、立即发送与候补登记共用同一判定。`versions_for_codes/versions/version_rows` 支持 `source_id` 过滤。`GET /api/feed` 的 `preferred=preferred|excluded` 服务端静态视图按番号、1–10 GiB、启用来源关系与来源证据冲突筛选；`selector.scope_versions` 按当前搜索/分类/体积/做种/时间/标签等条件过滤候选版本，`static_best` 只从当前有效候选集里推荐，`all_versions` 模式不附带推荐并展示每个 hash 自己的体积/做种。无番号或证据缺失/冲突的条目不可发送。状态分 available / insufficient / unprobed / expired；清晰度只作展示，冲突或未知都不进入资格判定；资格只看有效 hash、来源/番号关系、可信 1–10 GiB 体积与体积/身份/范围冲突。实测做种达到 `qbit.deferred_min_seeders` 且资格通过的版本即 `sendable`，未探测不视为死种。`GET /api/codes/{code_key}/live` 按需有界探测并返回每版 seeders/leechers/completed、推荐与原因；缓存 5 分钟（LRU 64、并发 4、single-flight），静态推荐只依据库内证据，实时结论以探测结果为准。

### 7.1 版本级证据（v2026-12-17m）

清晰度只由该版本自己的 `version_title_raw`（JavDB 行内锚点标签）与 `version_tags` 计算，证据写入 `quality_evidence` JSON（family/label/confidence/evidence）；作品标题 `work_title` 永不参与。4K/2160p/uhd 归同一 4K 族，1080p/fhd、720p、480p、360p 各自成族，多个族并存记 `quality_conflict`（360p+480p 不再折叠）；通用 HD/SD 只作标签不判分辨率。旧记录缺少版本级证据时清晰度按未知处理（`legacy_shared_title`），不沿用共享标题。JavDB 解析：`data-size` 裸数字按源站 MiB 语义换算，文本体积必须带单位且严格整数；体积/时间（仅带时区的绝对时间或日精度，否则留空记 `first_seen` 代理）解析失败记未知，绝不猜。同一详情内同 hash 多行只在非冲突字段合并，体积/标签/时间不一致记冲突计数；行容器必须只包含该 hash 的锚点。`source_items`/`torrents` 新增 `version_title_raw/quality_evidence/quality_conflict/time_conflict/size_raw/time_raw`，`evidence_rev` 覆盖这些字段。`sites_javdb` 的 `_submit_rank` 在 v2026-12-18b 起按 1–10 GiB 内体积降序排序，清晰度不参与；`_JD_MAX_ANCHORS=200`、`_JD_MAX_SUBMIT=40` 与详情预算不变。v2026-12-18b 起 `evaluate()` 不再因清晰度冲突或未知、时间冲突拒绝发送：资格只看有效 hash、来源/番号关系、可信体积范围与体积/身份/范围冲突，清晰度与时间只作展示，也不进入原因与漏斗。
8. **qB 只读 + 仅提交种子。** `qbit.py` 用白名单限定请求：登录、版本、`torrents/info`、`sync/maindata`、`torrents/categories`、`torrents/files`、`torrents/properties` 与 `torrents/add`；未知请求直接失败关闭。提交只发送 urls（及可选 savepath/category），分类必须已存在，不创建/修改远端分类、标签、暂停、限速或偏好；旧控制接口返回 410。旧版视频过滤循环已移除；`deferred` 只对通过策略且明确授权的到期记录提交，旧库候补标 `legacy_review`，需显式重新登记；规则路径只记录、不写 qB。立即发送失败（做种不足 `availability_insufficient`、探测未知 `probe_unknown`、重复检查不可用 `duplicate_check_unavailable`）只返回机器可读错误码，不写入或重置任何候补、不授权未来发送；只有 `POST /api/deferred/wait` 或显式 requeue 才记录 `auth_kind/auth_at/auth_hash/auth_policy_version/auth_savepath/auth_category`，发送时沿用登记时目标目录。前端下载页只读同步状态，暂停/继续/删除/限速均在 qBittorrent 操作。
9. **采集源健康读快照，重试走同一把锁。** `sources` 增加 `last_ok` / `last_new`（旧库 NULL 表示尚无记录，不伪造成功）；`GET /api/sources/health` 一次聚合所有源，不返回 URL/params，错误经 `redact.sanitize_error` 去掉 URL、凭据、Header 与堆栈。`POST /api/sources/{id}/retry` 只启动后台单源任务，和 `feed.loop` 共用 `_refresh_lock`，受全局退避、JavDB 刷新间隔、限流冷却与手动冷却约束；重复提交返回 busy，不并发抓取。`sources.mark_run` 只持久化白名单内的数值统计（`http_requests/detail_requests/detail_cache_hits/signal_changed/anchors_*/stopped_early/backfill_*/versions_*/detail_state_committed/details_attempted/details_committed/works_new/works_signal_changed/works_due/pending_total/pending_oldest_at/partial_error` 等），不保存 URL、磁力或任意文本；健康快照另给每源与全局的覆盖摘要（扫描/已尝试/已持久化/待复检/覆盖率/最早等待）与最近 5 轮 `source_rounds`，全部来自已落库计数，不额外请求源站；`feed.status` 在单源长抓取期间以 `RUNNING_SINCE` 的 900 秒宽限期保持 `alive=true`，避免超过 120 秒的 JavDB 轮次误报后台停摆。
10. **候补队列是带认领的持久状态机。** `deferred_downloads` 增加 `last_check_at` / `seeders_known` / `claim_at` / `claim_owner` / `priority` / `policy_state` / `policy_reason` 与授权证据列 `auth_kind/auth_at/auth_hash/auth_policy_version/auth_savepath/auth_category/auth_source_id/evidence_rev`；`enqueue` 默认只产生 `legacy_review`，只有显式登记并解析出 `source_id + evidence_rev` 才写 `authorized` 并快照目标目录。`GET /api/deferred` 用绑定参数分页（默认 50，最大 200）、按 infohash 唯一 tie-breaker 稳定排序，搜索转义 LIKE 通配符，`status=""` 表示全部历史；响应同时给匹配总数与全局 stats。发送、取消、重新登记共用 `deferred.mutation_lock`，每条任务通过 `claim_at` CAS 认领；到期、认领与最终发送前都在锁内重新读取最新版本证据并校验 `auth_kind/auth_hash/auth_policy_version/auth_source_id/evidence_rev`、来源启用/关系、目标目录、大小、清晰度与活种策略，不信任候补登记时的快照；证据版本或来源变化时阻断发送并要求重新登记。不同 infohash 同番号不再互相取消（只对完全相同的 infohash 判重）；qB `info` 读失败按重复状态未知处理，绝不继续 `add`；qB 超时后先按 infohash 回查，已存在才标 `sent`，未确认则保留 `waiting` 并延后复检，不会盲目重发。`sent` 表示已确认存在于 qB，不等于下载完成，不能复活；`cancelled` / `expired` 必须显式 `action=requeue` 才重置 `attempts` / `first_at`。旧库 waiting 记录带 `legacy_review` 策略标记，不自动发送，需显式重新登记；迁移会把缺少 `auth_source_id/evidence_rev` 的旧 `authorized` 等待记录降级为 `legacy_review`，`stats.review` 只按完整授权字段计算已授权数，保证统计与 `public_item` 一致。所有错误经 `redact.sanitize_error` 脱敏；终态备注不附带失败建议。
11. **版本列表与台账按 infohash 对齐。** `repo.versions_for_codes` 批量返回同番号全部版本（可按来源过滤并叠加该来源证据），`codes_for_hashes` 从 `torrents` 与 `downloaded_codes` 回填番号；实时任务卡片显示番号与版本数，但下载/发送仍以具体 infohash 为单位，近似体积只提示「可能重复」不做强去重。卡片主按钮是「一键发送」，点击后由服务端按体积优先自动实测并提交一个候选；版本选择/精确发送仍通过版本弹窗，用户确认的 hash 必须等于提交的 hash；无番号条目不可发送。列表 `all_versions` 模式按独立 hash 分页，分组模式按 group key 分页。

12. **智能下载在服务端选版，并只提交一次。** `POST /api/downloads/smart` 接受 `request_id`、模式（`work` / `exact`）、目标与 `scope_token`；令牌由 `GET /api/feed/scope` 按当前筛选条件签发，绑定用户、模式、目标与规范化范围，带版本与 600 秒过期。服务端从当前列表范围重取候选（v2026-12-18c 起 `CANDIDATE_READ_MAX=2000`，候选专用 SQL 按体积降序取前 2000 行并返回总数与截断标记），按来源证据筛选有效 hash、启用来源/番号、1–10 GiB 可信体积且无体积/身份/范围冲突的版本；每批最多 24 个独立 infohash，总探测预算 48 个，同一 hash 多来源只探测一次，缺失/超时记为未知；已有达标实测时只继续探测体积不小于当前最佳体积的未测候选，否则继续探测未测候选。排序为体积降序、实测做种降序、hash/来源升序，清晰度、置信度、时间、完成数不参与资格、排序、截断与原因；只有实测做种达到 `qbit.min_seeders` 才可选，比较不完整时在候选摘要中标注 `limited_comparison` 及未实测更大/同体积候选数量。请求记录持久化在 `smart_operations`（stage 为 preparing/probing/before_submit/submitting/done 或 uncertain，保存选中版本、来源证据、范围、候选摘要、目标配置指纹与检查/结束时间），重放返回原结果，并发返回 `busy`；探测在锁外，最终在 `deferred.mutation_lock` 内重新校验令牌、范围、证据、阈值与 qB 状态。提交前必须先写入选中版本与目标配置指纹（失败则未提交），发送后本地台账写入失败只标 `uncertain`，不降级为 failed；qB 已有同 hash 返回 `already_present`；工作模式同番号已有其他版本或本地历史返回 `duplicate_review`；添加超时只按精确 hash 回查，确认存在才算成功，否则 `uncertain`。未确认/in_progress 记录会阻止同番号或同 hash 的智能下载、手动发送与候补自动发送，直到只读核对确认存在并补台账；核对只查选中 hash 与原目标配置，不重发、不改远端。范围令牌 v2 绑定 `sort`/`hide_before`，探测缓存有 300 秒 TTL 与 256 条上限，scrape 缺少 complete 的条目视为未知而不是 0 做种。不创建候补、不授权未来发送，qB 仍只允许 `torrents/add` 一次 POST。

### 12.1 候选一致性、漏斗与提交闸门（v2026-12-17m）

列表 SQL（`repo_list.list_torrents`）与 `selector.scope_versions` 对 `max_rating`/`max_size` 采用同一语义（未评分不满足 `max_rating`，未知体积不满足 `max_size`）。智能发送的候选、范围令牌、版本弹窗与卡片漏斗共用同一候选集；排序先看可信体积、再看实测做种，清晰度/置信度/时间只作展示，不参与 tie-break；静态推荐与实测结果分开标注。`candidate_summary` 包含 `unique_hashes/included/excluded/probed/verified/below/unprobed/available/unknown/reason_codes/primary_reasons/truncated/scope_total`，恒等：`included+excluded=unique_hashes`、`verified<=probed<=included`、`verified=available+below+unknown`，`unprobed` 只计符合条件但未入池的 hash，`unknown` 只计已探测未确认的 hash；旧账本没有这些字段时不补零。最终提交在 `deferred.mutation_lock` 内按**实际选中 hash** 重新检查当前范围（必要时单 hash 精确查询，避免 500 行截断误判），不在范围内则 `scope_changed` 且不自动改用其他候选。qB 目标配置由 `settings_store.qbit_config_snapshot()` 从服务端设置计算规范化 URL、保存路径、分类、认证模式与凭据的 HMAC 指纹（`target_fp/auth_fp/config_fp`），不信任客户端自报；配置 PUT 与提交临界区共用 `deferred.mutation_lock`，在开始、最终 await 后、`before_submit` 写入后与 `add` 前各校验一次，变化即不调用 `add`。`_op_settle_stale` 只把处于提交前阶段（空/preparing/probing/selecting/before_submit）的旧 `in_progress` 记录 CAS 为 `not_sent`；`submitting` 等不可判定阶段保持 `in_progress`/未知，绝不超时自动放行。

### 12.2 分层补测、最大确认与提交去向（v2026-12-18c）

`repo_list.list_torrents(candidate_mode=True)` 与 `smart.scope_candidates_meta` 使用候选专用 SQL：按可信体积降序（同体积 infohash/rowid 升序）读取前 `CANDIDATE_READ_MAX=2000` 行并返回总数与截断标记，不再先取全量再排序。智能发送按体积分层探测：每批最多 24 个独立 hash，总预算 48；若当前已实测出达标候选，则只继续探测体积不小于当前最佳体积的未测候选，否则继续探测未测候选；只比较了部分候选（范围截断、存在未测更大/同体积候选）时 `limited_comparison=true`，仅在确实没有未测更大/同体积候选时 `maximum_confirmed=true`。`_finalize_smart` 在提交前用候选快照（infohash/来源/体积/证据版本）与范围截断标记复核，变化即 `evidence_changed` 且不调用 `add`。`smart_operations.submit_disposition` 持久化提交去向：`confirmed_not_sent`（提交前失败或已结算未发送）、`not_attempted`（未知但可证未调用 add）、`may_have_submitted`（提交阶段超时/不确定）、`confirmed_present`（已发送或 qB 已存在）；旧记录空值不推断。只有 `confirmed_not_sent` 或 `not_attempted` 才允许卡片重新发起，`may_have_submitted` 只显示查看发送记录。

### 12.3 提交去向与可信发布时间（v2026-12-18d）

`submit_disposition` 与旧记录口径收紧：只有持久化的 `not_attempted` / `confirmed_not_sent` 能证明未提交；`may_have_submitted`（含 `submitting`/`uncertain` 与无法确认归属的记录）只能只读核对。旧版把 `empty` 阶段当作可结算的提交前阶段，v2026-12-18d 起 `PRE_SUBMIT_STAGES` 只包含 `preparing/probing/selecting/before_submit`，`empty`、旧 `failed/not_sent` 与无去向记录不再推断为未提交；失去执行所有权的记录回退为 `unknown` 且去向留空，不降级为未提交。qB 配置不可用时先重放已存在的 `request_id` 账本，再确定返回 `unknown` + `not_attempted`（本次未调用 add），不覆盖既有已发送记录。`smart.ts` 的 `smartProvenNotSent` 只认这两个可证状态，卡片状态/按钮/徽标共用同一判定。

可信发布时间由 `repo.time_compatible/reconcile_time` 与 `repo._merge_global_time` 在写入时按来源时区和事件类型核对，`repo_list._publish_expr` 在读取时强制 `time_kind='source_published' AND time_conflict=0`；`api/feed.py` 对冲突或非可信行把 `torrent_posted_at/source_published_at` 序列化为 NULL，并返回 `time_kind=unknown`、`time_precision=unknown`、`time_is_proxy=true`，同时保留 `time_conflict/time_raw` 供展示。JavBus 源视图的 `source_published_at` 取 `shareDate`，`torrent_posted_at` 为 NULL（shareDate 不是种子级发布时间）。`time_date/time_tz` 与 `group_time_date/group_time_tz` 按可信有效时间保留日期精度下的来源地日历日与 IANA 时区（JavDB/JavBus 为 Asia/Shanghai，RSS 为 UTC）。`source_health` 的版本证据计数新增 `time_trusted`，与 `unknown_time`/`time_conflict` 分开统计。

13. **回滚安全闸门。** `scripts/rollback_gate.py` 设定最低安全版本 `2026-12-17c`（只读+提交边界）与授权契约版本 `2026-12-17f`。目标 tag 必须匹配 `YYYY-MM-DDx`，`latest/main/v` 前缀、无后缀或非法日期一律拒绝；`upgrade.sh` / `rollback.sh` 先停止 worker 再通过运行中的新镜像执行闸门。目标低于最低安全版本、或缺少对应表结构（`policy_state`、授权列、`auth_source_id/evidence_rev`、`detail_pending/source_rounds`、`size_conflict`、`attempted_signal_*` 等）时禁止回滚并停止服务等待人工复核；回滚目标早于 `2026-12-17f` 或等于最低安全版本时，把等待中且已授权的记录改为 `blocked`（保留记录与历史，不发送），`2026-12-17e` 在自身 schema 上兼容并执行同样阻断；`2026-12-17f` 及以后可直接回滚。不会自动回滚到 `2026-12-17b` 或更早版本。生产升级前另做 SQLite 备份恢复点。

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


## 5. v2026-12-19c 采集可信度与发现查询

- **JavDB 详情身份**：`identity_mismatch` 与 `list_layout`/`unknown_result` 归入失败集合（`DETAIL_FAILURE_RESULTS`）；只有身份确认的结果才可提交、写评分或清除 pending。列表 0 条不再匿名重试或自动重登；429/401/403 直接停止本轮。详情请求按 `key|scope|auth_ctx` 缓存并单飞，scope 只做投影，错误不缓存。
- **安全传输**：后台 RSS 与预检共用 `safefetch`，逐跳校验协议/主机/端口与全部解析 IP，连接固定到已校验 IP 并携带正确 Host/SNI，重定向先校验后访问，大小/时间/重定向有界，拒绝私网/回环/链路本地/元数据地址；代理按出口策略处理，不跨源转发凭据。
- **同一条目证据与预检绑定**：预检候选必须由同一条目提供合法 40 位 hash、BTIH 一致的 magnet、可信 1–10 GiB 体积与可识别番号；`metadata_only`/`partial`/`empty` 分开，预检结果带 `config_revision`，URL/类型/范围变更后旧结果失效。
- **逐来源翻译**：新增 `source_translations(source_id, infohash, ...)`，按来源偏好 `title_language`（original/zh）入队；未配置翻译服务或未授权时零外发，不跨源复用译文，旧记录缺失状态为原文/待处理。
- **采集分类**：`source_health` 使用实际轮次结果区分 `new_versions/new_relation/no_new/legal_empty/metadata_only/partial/identity_pending/unknown`；近 24 小时发现计数来自 `repo_list.discover_counts`，按本库首次收录时间与精确 hash 去重，不使用发布时间。
- **发现 API**：`GET /api/feed?discover=<category>&days=N` 返回服务端锚点与分类计数，类别 `all/new_work/new_version/new_relation/downloaded_new`；分页游标绑定锚点，来源视图按 `source_items.first_at` 窗口。
- **迁移**：新增 `source_translations` 表为幂等 `CREATE TABLE IF NOT EXISTS`，不改旧表结构与历史记录；升级前仍需 SQLite 恢复点与隔离副本预检。


## 6. v2026-12-19d 发现作用域、翻译修订与版本工作台

- **统一发现判定**：新增 `backend/app/discovery.py`，集中实现 `normalize_discover`、`window`、`predicate_sql/membership` 与 `event_at`。新收录作品/新增版本/有下载历史新版本要求全局 `torrents.first_seen` 落在 [start, anchor] 且番号在窗口前无记录；新来源关系允许旧 hash 的启用来源 `source_items.first_at` 落在窗口；来源视图只使用所选来源自己的关系时间，禁用来源不参与。分类是事件定义，不是发布时间；同 hash 多来源全局只算一次。
- **查询与游标**：`repo_list.list_torrents(discover=...)` 强制 `sort=discovered`，按事件时间倒序、hash/rowid 稳定排序；游标签名加入 discover（v4），窗口锚点由服务端返回。`discover_facets` 返回窗口原始计数与当前筛选命中计数/分组数，分类计数保留其它筛选。`/api/feed` 对非法 discover 返回 400 `discover_invalid`。
- **推荐与发送同作用域**：`selector.scope_versions` 接受 discover/days/anchor；按 discovered 排序时 days 过滤使用事件时间而非发布时间。`/api/feed` 的卡片推荐、`scoped_version_count`、版本弹窗与智能发送的 scope token 使用同一组参数；`smart.SCOPE_VERSION=3`，旧 token 安全失效。
- **逐来源翻译修订**：`source_translations` 的目标与状态只读 `source_items.title`，计算该来源自己的 `src_hash`；`set_source_translation` 允许新修订覆盖旧译文并重置失败计数，失败按修订计数，5 次后放弃；worker 在调用翻译服务前与写入前两次校验来源启用、中文偏好与当前修订，迟到的旧响应丢弃。设置/健康面板显示偏好与 ok/pending/stale/failed/giveup/skip 计数。
- **JavDB 详情证据**：`sites_javdb` 区分显式空磁力容器（合法空）与结构未知/权限页不可读；后者保持失败与退避，不刷新成功时间、不写评分。评分解析保留未知票数为 `None`（库内 -1 哨兵），支持千分位；结构变化记 `rating_schema_changed` 并保留旧有效评分；`source_health` 暴露对应计数。
- **版本工作台与底栏**：版本弹窗支持「本窗口/全部已知」显式切换、2–3 版本并排对比（只读已加载数据）与来源选择；操作栏移到 `Modal` 的独立 `footer`，不再 sticky 覆盖滚动内容。表格/手机断点下按钮触控高度 ≥44px。
- **迁移**：无新表、无破坏性结构变更；仅沿用 v2026-12-19c 的幂等 `source_translations` 表与旧表数据。旧 scope token 与旧游标因版本号升级自然失效。


## 7. v2026-12-19e 关注作品、版本三层作用域与评分证据

- **关注数据**：新增幂等表 `work_watchlist(user, code_key, followed_at, read_through, read_keys, updated_at)` 与 `idx_watch_code`；按用户隔离，关注只记录番号，不改变下载或发送授权。事件来自现有版本/来源关系，按时间与稳定键去重；标记已阅记录读取边界与键，撤销只恢复该边界，不伪造事件时间。
- **关注 API/UI**：`/api/watchlist` 列表（tab/q/sort/分页）、`/unread`、`/{code_key}` 增删查、`/{code_key}/events` 与 `/read`、`/read/undo`；关注页支持有更新/全部/已阅、搜索、排序、查看版本、展开事件、标为已阅/撤销、取消关注；未读角标只读 `/api/watchlist/unread`。种子库与新发现可叠加 `watch=true` 过滤。
- **版本三层作用域**：`GET /api/codes/{key}` 与前端版本弹窗区分「当前筛选命中 / 本窗口全部事件 / 全部已知版本」，发现窗口下「本窗口」仅用于查看，列表与一键发送保持当前筛选命中范围；浏览层只读，不回退到其它版本。`lang` 只影响展示偏好，不传入种子库作用域，避免无译文的库被过滤为空。
- **发现展示**：新发现分类计数显示窗口计数/当前筛选命中；窗口文案统一为「近 24 小时 / 近 7 天」，移动端收起说明与汇总行，保留分类与筛选入口。
- **JavDB 评分证据**：评分解析统一支持简体/繁体中文与英文的「分数 + 人数」标注、千分位与 0 票；没有明确人数标注时不把裸数字当票数；结构未知/权限页保持失败，不刷新成功时间、不写评分。
- **修复**：关注卡片标题优先作品标题而非代表种子标题；封面路径兼容裸文件名；版本弹窗不再因为展示语言参数而误用严格中文过滤导致 0 条；评分解析补充多语言与 0 票回归测试。
- **性能与限制**：本地合成 22k/44k 基准中既有 default/preferred p95 回归在 10% 内（44k default 重跑 p95 +1.6%）；新发现 discover=all 因跨表事件判定明显更慢（22k p95 ~1.6s，44k ~2.1s），属于已知取舍；未改生产抓取频率与发送逻辑。
- **迁移**：仅新增 `work_watchlist` 幂等表与索引；不改旧表结构，不做历史回填。升级前仍需 SQLite 恢复点与隔离副本预检。

## 8. v2026-12-20a 快速视图、关注筛选与发现读路径

- **关注筛选真正进入 SQL**：`repo_list.list_torrents` 新增参数化成员关系 `EXISTS (SELECT 1 FROM work_watchlist ww WHERE ww.user=? AND ww.code_key=t.code_key)`，列表、counts、facet 与 `count_only` 路径共享同一 WHERE；`watch_user` 只由服务端认证身份派生，`watch_rev` 进入游标签名。`watchlist.watch_revision` 对关注集合的 code_key/followed_at/revision/watch_id 做摘要，取消关注、重新关注或标阅都会改变修订，旧 cursor/scope token 自然失效。`smart.SCOPE_VERSION` 升到 4，候选校验、最终写前复核均重新检查成员关系，未关注作品不会被签发范围覆盖。
- **关注未读精确标阅**：`mark_read` 只把用户明确提交的事件 key 写入 `read_keys`，不再推进 `read_through`，因此只标较新事件不会吞掉较早或同秒事件；每次标阅递增 `revision`（CAS `WHERE revision=?`）。返回短期 HMAC 撤销凭证，绑定用户、作品、`watch_id`、`followed_at`、操作后 revision 与前次状态；`restore_read` 校验凭证与当前 revision 后 CAS 写回，过期、重放、另一个标签页已更新或取消后重新关注都会拒绝。
- **关注列表批量化**：`watchlist.list_works` 先按用户一次取关注行，`events_for_codes` 按 code 批量生成事件，代表种子行按每 200 个 code 分块批量读取（含最近下载状态、已下载台账、启用来源标记），避免逐作品 N+1 查询；API 路由用 `asyncio.to_thread` 调用同步 SQLite，较重请求不阻塞事件循环。事件仍保留已停用来源历史，但明确标记来源状态与体积证据，不视为发送候选。
- **关注事件证据**：新增关系事件检查来源启用与来源级大小证据，不借用全局 `t.size_bytes`；同秒事件按稳定键排序去重；已下载作品台账与当前 qB 状态、历史发送状态分开呈现。
- **发现查询读路径**：`discover_counts` 由五次独立扫描合并为一次条件 `COUNT(DISTINCT CASE ...)`；`discover_facets` 使用 `list_torrents(count_only=True)` 只做计数，不取宽行、不排序、不计算窗口编号；发现排序的 `relwin` 由逐行相关子查询改为按窗口与启用来源一次聚合后 LEFT JOIN；窗口表达式只使用服务端锚点与字面量整数，绑定顺序保持稳定。
- **来源内搜索隔离**：来源视图（`source_view`）的全文/短词搜索只匹配 `si.title`、该来源自己的有效译文、infohash 与 code_key，不再回退到全局 `t.title`，不借用其它来源的标题。
- **译文与评分证据**：`set_source_translation`/`mark_source_translation_failed` 在 IMMEDIATE 事务内 JOIN sources 复核来源存在、启用与中文偏好，即使没有 expected_src_hash 也执行；评分成功更新对 url/verified_detail_id 使用 COALESCE，失败尝试不会覆盖最近一次可信成功的评分出处。
- **快速视图（前端本地方案）**：新增 `frontend/src/quickViews.ts` 与 `QuickViewsBar.tsx`。内置三个只读模板：全部优选、近24h新版本（相对窗口，每次应用取新锚点）、只看关注；用户方案保存在 `localStorage` 的 `suk.feed.quickviews.v1.<user>`，按账号隔离。存储结构带 version=1，读入时白名单清洗字段、名称去重（最多 24 字）、最多 20 个方案、最多固定 3 个；只保存可重现的查询语义（搜索、来源/分类、体积、做种、评分、历史、关注、优选、时间与排序、发现类别/天数），不保存 scope token、cursor、页码、hash、磁力、qB 地址、路径或授权状态。损坏或未知版本数据直接失效为空，不会放宽成全库。已删除/禁用的来源方案显式提示并要求编辑重选；应用方案重置第一页并重新签发范围，额外手动修改筛选时显示「已调整」。
- **迁移**：新增 `work_watchlist.watch_id`（关注实例标识）与 `revision`（乐观并发版本）列、`code_ratings.attempt_url`/`attempt_detail_id`（最近尝试位置，与可信评分出处分开），并新增索引 `idx_si_source_first(source_id, first_at, infohash)`；均采用幂等 ALTER TABLE / CREATE INDEX IF NOT EXISTS，旧记录保留原有已阅状态，不批量推断未读。`smart.SCOPE_VERSION=4` 使旧 scope token 失效，需要用户重新点击发送。


## 9. v2026-12-21a 采集失败证据、同站闸门与来源诊断工作台

- **结构化原因与阶段**：新增 `backend/app/collect_reasons.py`，统一枚举 `rate_limited/auth_fail/detail_permission_denied/timeout/network_error/list_layout/identity_mismatch/parse_error/detail_structure_unknown/detail_partial/persist_failed/unknown_result` 与阶段 `list/detail/metadata-rating/persist`，并提供异常分类 `classify_exception`、`retry_after_seconds` 与主导原因 `dominant_reason`。`sources._safe_stats` 只白名单数字计数、outcome、stop_reason、stop_stage 与 reasons 字典；`source_rounds.stats` 内保存 outcome/reasons，不新增列。
- **同站冷却闸门**：`collect_reasons.get_gate/set_gate/clear_gate` 把同站访问限制（`collect.site_gates`）持久化到 settings。JavDB 列表或详情 429/401/403/权限提示、评分回填与元数据回填触发闸门后，`feed.refresh_source`、`feed.refresh_all`、`feed.retry_block_reason`、`ratings.backfill`、`sites_javdb.backfill_meta` 都先检查同一闸门；后台轮询跳过该站，手动重试返回剩余冷却时间，不再继续请求。成功且无停止原因时清除闸门。
- **计数守恒**：JavDB 计划详情数 = 已尝试 + 缓存命中 + 未尝试；已尝试 = 已确认（成功 + 合法空）+ 失败。列表请求在发起前计数，异常也计入；权限提示只在登录表单带动作/提交按钮、强提示短语或短文本/标题区域出现时判定，不再把任意含 password 输入框的页面误判为权限页。全部失败且无任何确认时按 blocked 记账，部分失败保留已抓取版本并记 partial。
- **只读轮次 API**：`GET /api/sources/health/rounds?source_id=&limit=&offset=` 与 `GET /api/sources/health/rounds/{round_id}?source_id=` 返回白名单轮次（id、时间、ok、outcome、stop_reason/stage、reasons、数字统计）；不返回 URL、Cookie、请求头、异常堆栈或原始错误。`/api/sources/health` 增加最新轮次 id、证据质量 `recorded/missing/not_applicable`、当前闸门、下次允许时间与 outcome/reasons。
- **前端工作台**：`SourceHealthPanel.tsx` 重写为平板优先的主从布局（1024×768 约 30/70，834×1194 两栏，≤699 列表→详情→返回），异常优先排序、搜索与筛选、单源当前结果/阶段/原因/建议下一步、最近轮次分页切换与更早/更新/返回最新、历史轮次缺失提示、计划与已尝试守恒核对、实时待复检积压单独标注、技术统计折叠。轮询只在页面可见时运行，刷新不重置已选历史；请求失败保留上次成功数据与时间戳。设置页来源管理增加「查看诊断」深链（`/?source_health=<id>`），种子库面板可跳转编辑来源。
- **性能与迁移**：本地 45k 结构对照，health p95 93.19→101.69ms（+9.1%，仍低于 10% 预算），feed p95 441.04→440.62ms（-0.1%）；新增轮次查询 p95 2.74ms。无表结构变更、无数据回填；旧轮次没有结构化 reasons 时前端明确显示「该轮未记录结构化原因」而不是编造原因。

## 10. v2026-12-21b JavDB 详情身份三态、身份摘要与 Rust R0

- **身份核验三态**：`sites_javdb.DetailIdentity` 只产出 `matched` / `mismatched` / `unreadable`，证据只允许 `panel_label`（真实 `番號`/`番号` 标签下的 `span.value`，标签先做 NFKC 与空白/冒号归一）、`title_prefix`（`h2.title` 开头的完整番号前缀）、`canonical`、`structured_attribute`、`none`。仅 `matched` 才允许解析磁力、保存评分并推进详情成功提交；`mismatched` 记 `identity_mismatch`，`unreadable` 记 `detail_structure_unknown`，两者都保留 `detail_pending` 待复检，绝不改用页面上出现的其他番号或做模糊匹配。登录/权限页的判断优先于身份核验，仍保持 `detail_permission_denied` 停止闸门。
- **日期型数字番号修复**：`numbering.normalize_detail_code` 仅用于详情身份核验，接受 `FC2/FC2-PPV`、带字母前缀与 6 位日期+2/3 位序号（可带字母/数字后缀且须含字母）的完整单 token 番号；不接受 "番号 + 多余文字"，也不放宽通用搜索归一 `normalize_query`。修复数字型日期番号（如 `121626-001`、`112826_01`）因旧归一返回 None 被误判为身份不一致。
- **证据计数与 API 白名单**：fetch/round 统计新增并只暴露 `identity_matched`、`identity_mismatched`、`identity_unreadable`、`identity_evidence_panel_label`、`identity_evidence_title_prefix`、`identity_evidence_canonical`、`identity_evidence_structured_attribute`，均为白名单整数；原始页面文本、番号声明、URL、Cookie 与异常文本不会进入统计或 API。`source_health` 结果类型对不一致与无法确认使用 `identity_pending`，evidence 汇总按源参与计数；旧记录缺失时返回 null，不伪造 0。
- **诊断工作台摘要**：`SourceHealthPanel` 在所选轮次详情中显示「身份核验摘要」：一致/不一致/无法确认与四类证据计数，并分别就不一致（可能链接指向错误作品，不会改用页面番号）与无法确认（结构变化/权限页/标签写法未知，不是合法空结果）给出建议；只有一致时提示继续核验并保存评分；旧轮次显示「未记录」而非 0。保留轮次选择、历史提示、深链与窄屏折叠布局。
- **Rust R0**：新增 Cargo workspace `rust/`（edition 2021，`unsafe_code = "forbid"`，仅 serde/serde_json）。`suk-core` 提供 `IdentityStatus`、`IdentityEvidence`、`CollectorReason`（与 Python `collect_reasons.REASONS` 对齐）、保留用途的 `SubmitDisposition` 与严格枚举反序列化；共享夹具 `contracts/identity-fixtures/cases.json` 同时被 Python 与 Rust 验证。R0 不连接网络、SQLite、qBittorrent 或 torrents/add，不改变运行时行为。后续阶段见 `docs/RUST-ROADMAP.md`。
- **CI/发布门禁**：`ci.yml` 新增 `rust` job（cargo fmt --check、clippy -D warnings、cargo test --locked）；`release.yml` 新增调用同一 `ci.yml` 的 `ci` job，镜像与 Release 依赖该 job，Rust 契约失败即阻止发布。

## 11. v2026-12-21c 标题中文化闭环、待发送生命周期与 Rust R1a

- **逐来源翻译队列**：`source_items` 新增 `tr_status/tr_src_hash/tr_attempts/tr_next_at/tr_updated_at` 与索引 `idx_si_translation(source_id, tr_status, tr_next_at, first_at, infohash)`，并以 SQLite 触发器在插入时置 `pending`、标题更新时把已有译文置 `stale` 并清空 `tr_src_hash`。`translate_worker.enqueue_sources` 按来源公平、可续传地回扫未完成状态；`repo.source_translation_stats_many` 一次 GROUP BY 统计各来源覆盖，`translation_overview` 只聚合启用来源的 `source_translations` 最新有效修订；覆盖率为 `(ok + not_needed) / translatable_scope_total`，另列 pending/stale/failed/giveup。`POST /api/translate/run` 改为 `translate_worker.backfill_all`（仅排队，不调用外部服务）；`POST /api/torrents/{infohash}/translate` 必须带 `source_id`，未带时对全部启用来源逐一执行并逐项返回。`GET /api/translate` 使用 15 秒内存缓存。429 不消耗条目重试次数，非限流失败指数退避加 jitter，超过上限记 giveup；配置关闭时零外发。
- **全局中文优先策略**：迁移只更新来源配置：启用来源若没有显式覆盖标记（`title_language_explicit`），置 `title_language=zh`、`title_language_explicit=true`、`title_language_config_version=1`；用户显式「保留原文」的来源保持不变。迁移不调用外部翻译服务，不伪造译文。
- **统一显示标题**：`repo.apply_effective_titles` 按当前行的来源与 infohash 附带 `title_zh/title_original/translation_status/translation_source_id/translation_revision_valid`；推荐版本携带与其自身来源证据一致的中文标题，绝不借用代表行或其它来源的译文。种子库卡片、详情、版本列表、对比、新发现、关注页、待发送与发送历史统一以中文为主标题、原文为次级行；搜索同时匹配中文与原文；翻译不改变排序、发送资格、infohash、番号与来源证据。
- **待发送生命周期**：`deferred_downloads` 新增 `lifecycle_state`（`authorized_waiting/review_required/archived/sent/confirmed_present/cancelled/expired`）、`scope`（`exact_hash/work_code`）与作品级授权快照列（`auth_code_key/auth_rule_version/auth_sources_json/auth_size_min/auth_size_max/auth_min_seeders/auth_expires_at/auth_operator/archived_at/archive_reason/terminal_reason/last_reconcile_at/last_reconcile_reason/selected_hash/selected_source_id/selected_rev/preview_token`）。迁移把 `status='waiting'` 且非 `policy_state='authorized'` 的记录置为 `review_required`；旧 API 字段 `waiting`/`review` 保留兼容映射，新前端以生命周期字段为准。`/api/deferred` 增加按授权状态、终态原因与年龄桶聚合；`/api/deferred/work/preview` 与 `/confirm` 实现按番号批量授权（单次最多 50，确认必须携带成功预览 token，并重新计算候选，hash/来源/证据版本变化即拒绝）；`/api/deferred/archive`、`/restore`、`/reconcile` 提供批量软归档、恢复与只读归并。作品级授权 worker 只查本地库、跨任务 singleflight 并有预算地探测，每轮最多 50 个到期、最多提交 2 个，最终复核仍走 `selector` 与 qB 白名单。
- **Rust R1a**：新增 `rust/suk-scrape` 只读 crate（bencode/tracker scrape 解析，输入上限 1 MiB、嵌套深度 32、整数范围、重复 key、非 20 字节 infohash 等 fail-closed 校验，`unsafe_code = "forbid"`），与 Python `peers.parse_scrape` 共享 fixture 对照。`backend/app/rust_scrape.py` 提供同字节 shadow 桥接：仅在 `rust.scrape_shadow` 开启时以子进程调用，默认关闭；超时、二进制缺失、崩溃或结果不一致时 Python 路径照常工作；只记录计数与脱敏短标识，不写库、不影响排序或发送。镜像不复制 Rust 二进制。

## 12. v2026-12-22a 来源质量摘要、解析证据修复与 R1a 成熟度

- **做种与时间证据**：`feedparse.py` 的 `ParseResult` 增加 `evidence` 计数；做种值区分 `provided/zero/missing/conflict` 与来源（`torznab_attr/field/description`），多个不同值记 `conflicts["seeders"]` 且 `seeders=None`，明确 0 不再被后续字段覆盖。时区明确的午夜保留 `second` 精度；源发布时间、文章日期、首次观测分开统计，仅文章日期不再漏记发布时间缺失。`kind` 在截断、丢弃条目或存在无磁力条目时为 `partial`，`metadata_only` 不再满足 `ParseResult.ok`。
- **入库结果口径**：`sites._fetch_rss` 把 `feed_*` 解析证据写入来源统计；`feed.refresh_source` 对 `metadata_only` 记失败轮次与 `ok_metadata`，对 RSS `partial` 记 `partial_error`，不把合法 XML 直接当作完整成功。`sources._STAT_KEYS` 只白名单数字/枚举，闸门拦截轮次带 `gate_blocked=1`。
- **真实尝试与共享闸门分离**：`source_health.snapshot` 从最近轮次中取第一条非 `gate_blocked` 的轮次作为上次真实尝试；共享闸门只影响排期与可用性，不再覆盖每个来源自己的最近结果。`_status_for` 仅在真实尝试因该闸门失败时返回 `rate_limited/auth`；新增 `metadata_only` 状态并计入需关注。
- **质量摘要与缓存**：`summary.quality` 返回独立来源/同站组、已知记录（torrents.first_seen 与 source_items.first_at 的 7 天窗口）、未知证据（最近轮次证据计数，明确不是独立记录数）、上次实际结果、共享冷却组与翻译覆盖/异常/供应商限流。`snapshot_cached` 使用 35 秒短缓存并暴露 `cache {ttl_sec,age_sec,hit}`，`mark_run/record_round` 提交后清缓存；`_recent_rounds_many` 把每源 N 次查询合并为一次。`SourceHealthPanel` 主从布局新增「来源覆盖及质量摘要」，移动端默认折叠、桌面/平板展开，缓存年龄可见。
- **Rust R1a 成熟度**：`suk-scrape` 仍为默认关闭的只读 shadow；新增 `zero.bin`/`mixed_invalid.bin` 中性 fixture，Python `peers._decode` 改为拒绝尾随字节以与 Rust fail-closed 对齐。子进程单次调用基准 p95 0.737ms，批量/常驻方案因状态与回退成本暂无净收益证据，不进入生产路径。


## 13. v2026-12-22b 来源状态与全局退避分离

- `source_health._status_for` 不再读取 worker 的全局 `backoff_remaining`；来源状态只按该来源最近一次真实尝试（`_recent_rate_limit_wait` 基于来源自己的最近错误与 `last_run`）判定。后台采集循环的全局退避只影响 `retry_allowed/next_run_at` 与 worker 区域显示，同站共享闸门继续只影响排期与可用性。
- 来源条目 `backoff_remaining` 改为来源自身的限流等待；全局退避在 `worker.backoff_remaining` 单独暴露。回归测试覆盖「全局退避存在时最近成功来源保持正常」与「来源自身 429 仍为被限流」。


## 14. v2026-12-22c 数据与维护总览、来源健康缓存指纹与实时调度

- **只读数据与维护总览**：新增 `GET /api/maintenance/overview?refresh=` 与 `maintenance.overview()`，30 秒缓存。聚合数据目录分类用量（有界扫描：最多 120000 条目、深度 8，跳过符号链接与跨挂载点，不返回路径/文件名）、最近 200 份备份摘要、外部恢复点说明、持久化完整性记录（无记录时明确 unknown）、翻译覆盖与待确认候补；刷新请求遵守 TTL，TTL 内返回 `refresh_blocked=true` 与剩余时间，不触发清理、备份写入或删除。
- **来源健康缓存**：`source_health._CACHE` 增加变更指纹、版本号与锁。`_load_sources_for_cache()` 只读 sources 行（不再调用 `repo.source_counts()` 全库计数）；`_sources_fp()` 对来源关键字段生成指纹，来源保存/删除通过 `sources._bust_health_cache()` 清缓存。`_apply_live()` 只复制 items/summary 并基于当前时钟实时重算状态、调度、退避、同站闸门与重试许可；轮次历史、待复检计划、翻译/发现等重活计数继续复用缓存。`snapshot_cached(refresh)` 永不绕过 TTL；单飞锁避免并发重算；重算失败时返回上次成功快照并标 `stale/stale_error`；`_cache_view()` 暴露 `cache{ttl_sec,age_sec,ttl_remaining_sec,hit,stale,refresh_requested,refresh_blocked,version,data_as_of}`。
- **前端**：新增 `DataMaintenancePanel.tsx`（设置页「数据与维护」组），页面可见时每 30 秒读取总览，失败保留上次成功数据与时间戳；刷新按钮只读。`SourceHealthPanel` 显示缓存版本/聚合时间与 TTL 提示，刷新被 TTL 拦截时明确提示；新增旧记录/闸门拦截轮次类型与「最近真实尝试」展示；质量摘要将「配置来源」与独立站点口径分开说明。
- **性能**：本地 37k/50k 及 10 倍轮次夹具（TestClient，15 样本）冷请求 p95 相对基线均在 +10% 内（37k -0.6%，50k +2.8%，37k-x10 +3.4%，50k-x10 -11.5%）；热请求 p95 4.1–5.9ms（基线 2.8–4.2ms，均为个位数毫秒）。`_load_sources_for_cache` 从约 11ms 降到 <1ms，`_apply_live` 从全量 deepcopy 改为选择性复制。
- **迁移**：无数据库结构变更、无数据回填、无新配置项；沿用已有 `db.integrity_*` 设置键（仅测试/外部记录写入，当前没有自动完整性扫描）。
## 15. v2026-12-22d 来源诊断首屏与维护口径补全

- 来源健康质量摘要默认折叠：QualitySummary 仅显示两行摘要（配置来源、正常、需关注、已知记录、翻译覆盖），展开后显示完整证据口径；不改变接口字段或缓存。
- 顶部状态芯片与筛选页签共用 filter 状态；新增 metadata 筛选，对应 item.status === "metadata_only"，与需关注口径保持一致。
- 移动端（<=699px）进入来源详情时隐藏列表汇总、worker、质量摘要与筛选工具条，首屏直接显示返回按钮与当前结果；打开详情滚动到顶部，返回时恢复列表滚动位置。
- 维护总览翻译卡读取 translate_worker.status() 与 translator.status()：补充 ok/not_needed、供应商与状态、暂停原因与时间、统计截至；不返回原始异常文本。候补卡补充 cancelled。
- 无数据库迁移、无新后台任务、无抓取/发送/候补逻辑变化。

## 16. v2026-12-23a 外部 API 候选连接与平板设置

- **候选连接隔离**：`backend/app/external_api.py` 只管理 `external_api.candidate` 与加密令牌 `external_api.token_enc`，不注册 `sites.KINDS`、不写 `sources`/`torrents`/`source_items`，不参与采集循环、来源健康统计或 qB 发送。候选角色仅 `candidate_only`/`authorized_metadata`，授权状态 `unknown`/`verified`/`revoked`；`production_enabled` 在 API 与 Rust 类型中恒为 `false`，没有资源、磁力或封面抓取适配器。
- **管理员手动健康检查**：`POST /api/external-api/candidate/check` 需要管理员会话；仅当存在令牌且 `health_contract=metadata_health_v1` 时允许。检查只请求精确源站的 `/healthz`，`safefetch` 以 `https_only=True`、`allow_redirects=False`、`accept=application/json`、64 KiB 上限与 8 秒超时执行；401/403、429、302、5xx、HTML、超时、不可达、地址拒绝与响应过大均映射为固定类型与中文建议，原始异常文本不落库。`_parse_health` 只接受 JSON、布尔 `ok`、长度受限的 `service`/`version` 与限定枚举的授权字段；未知字段在 Rust 解析器中拒绝。
- **并发与缓存**：候选状态读取缓存 10 秒，不触发网络；检查使用进程内 single-flight 与 10 秒冷却。无后台轮询、无自动检查、无外部请求队列。`/api/settings` 只暴露 `external_api.token_set`，候选配置与令牌不会下发到通用设置响应；保存时留空保留令牌，轮换会重置最近检查并递增凭据版本，清除需要显式确认。
- **审计**：新增 `audit_events` 表（actor/action/target/result/detail）与时间索引；保存、清除令牌、清除候选、健康检查写入固定动作与短结果，不包含源站地址、令牌、Cookie、原始响应或异常栈。
- **前端与平板布局**：设置页「采集与筛选」加入 `ExternalApiCandidatePanel`（查看/配置/编辑/清除/检查）；来源健康工作台加入只读 `ExternalApiCandidateBar`，显示「外部 API：候选／未验证／授权待确认」并可跳转设置，不参与来源计数。761–900px 设置导航由纵向五条改为可换行紧凑分段（834×1194 下导航高度 228→44px）；「数据与维护」拆为「只读总览 / 维护设置」，只读总览不渲染全局保存栏并移除重复标题，切换子页签保留其它分组未保存修改。
- **Rust 契约**：`suk-core::external_api` 严格反序列化角色、授权状态、健康契约与检查结果；未知字段、未知枚举与超长字段失败，错误不回显输入值；`contracts/external-api-fixtures/health-cases.json` 为 Python/Rust 共用中性夹具。
- **迁移与限制**：`db.init_db` 幂等创建 `audit_events` 及索引，无数据回填、无既有表修改；未验证真实自建 API，未接入真实数据，也未做性能基准。

## 17. v2026-12-23c JavBus API 列表连接检查

- **契约**：`backend/app/external_api.py` 新增 `javbus_api_v1`，与 `metadata_health_v1` 并列；仍只属于 `candidate_only` 候选连接，不注册 `sites.KINDS`、不写 `sources`/`torrents`/`source_items`，不参与调度或 qB 发送。
- **固定请求**：管理员手动检查只请求精确源站的 `GET /api/movies?page=1&magnet=all`，使用 `j-auth-token` 请求头（不发送 Bearer、Cookie 或查询参数令牌）；`safefetch` 以 `https_only=True`、`allow_redirects=False`、`accept=application/json`、256 KiB 上限与 8 秒超时执行。
- **响应校验**：`_parse_javbus_movies` 要求 JSON 对象、`movies` 数组（每条含受限 id/title/date 与可选 tags）和 `pagination` 对象（currentPage/hasNextPage/nextPage/pages）；只返回页数与条数聚合，不保存 id、标题、图片、标签或 URL。
- **结果映射**：200 且结构有效 -> 连接可用、鉴权已验证、授权范围未验证；302 登录跳转、401/403 -> 鉴权被拒绝；429、5xx、404、超时、不可达、地址拒绝、过大与结构不符均映射为固定类型和中文建议。`authorization_status` 不因接口鉴权通过而变成「授权已确认」。
- **并发与前端**：沿用 10 秒状态缓存、single-flight 与 10 秒冷却；设置页契约下拉新增 JavBus 选项，按钮显示「检查连接」，来源健康工作台只读候选条不变。Rust `HealthContract` 同步增加 `JavbusApiV1`，`allows_manual_check` 允许两种固定非内容契约。
- **验证与限制**：2026-12-23 对用户提供的真实 JavBus API 实例执行一次列表检查，HTTP 200、30 条，未访问详情/磁力/封面接口；令牌与源站不写入仓库、文档、日志或审计。仍无采集适配器、无资源写入、无自动调度，数据授权待确认。


## 18. v2026-12-23e JavBus API 正式源生命周期

- **候选到正式源**：`backend/app/external_api.py` 新增 `activate_formal`、`check_formal`、`set_formal_enabled`、`revoke_formal`；创建要求显式确认授权、角色 `authorized_metadata`、授权状态 `verified`、`javbus_api_v1` 契约、当前连接检查通过且凭据版本一致。创建结果默认停用，启用前需单独检查当前连接。
- **严格降级**：凭据轮换、源站/契约变化、授权范围或依据变化、角色退回、撤销与停用都会使旧检查失效或使正式源降级；撤销只作用于目标来源。`_degrade_formal(..., revoke_auth=True)` 会同步清除授权确认与启用时间。
- **迁移与调度**：`sources` 新增 `external_*` 列（API、源站、契约、授权状态/范围/依据/时间、凭据版本、证据版本、连接结果/时间/HTTP/消息/凭据版本、启用时间）；`feed.javbus_interval_sec` 默认 21600、范围 1800–86400；`feed` 对 javbus 使用 900 秒采集预算与独立间隔，沿用同站冷却、全局抓取锁与单源重试限制。
- **适配器**：`backend/app/sites_javbus.py` 只访问固定列表、详情与磁力路径，`j-auth-token` 鉴权，256 KiB / 12 秒、不跟随跳转；现行页范围 `max_pages` 1–3（默认 1）/ `max_details` 1–30（默认 12），磁力响应最多 200 行且不再预截前 20；显式 `sortBy=date&sortOrder=desc`、本地验证/去重/排序与磁力检查点见 §38。只有真实磁力（40 位 infohash）、正体积与 `shareDate` 才入库，`seeders=0`，时间口径 `source_published`，不编造评分。
- **来源健康**：缓存指纹与来源快照纳入 `external_*` 字段；正式源条目附带 `formal` 状态（授权/凭据版本/连接/上限/下一步），覆盖摘要增加 `coverage.external` 计数（列表/影片/详情成功/失败/磁力/拒绝/入库）。
- **前端**：设置页集中管理候选与正式源（显式授权确认、创建默认停用、逐源检查/启用/停用/撤销、授权重新确认）；来源健康面板显示正式源与外部覆盖；来源管理对正式源隐藏通用编辑/删除并引导到外部 API 管理。
- **Rust 契约**：`suk-core::external_api` 新增 `FormalSourceState` / `FormalAction` / `FormalSourceMetadata` 状态机，测试锁定「连接通过 ≠ 已启用 ≠ 可合法使用资源」、撤销后不可用、旧凭据与未知状态拒绝。
- **验证与限制**：后端 720 passed；前端 156 passed（tsc/build 通过）；Rust fmt/clippy/test 通过（21 个测试）。本地真实 API 端到端验证使用临时目录、公共 DNS 解析覆盖与显式合成授权记录，产出 15 条测试入库；生产数据授权未确认，不启用真实采集。


## 19. v2026-12-23g JavBus 数据契约、来源覆盖与可恢复游标

- **上游字段分层**：`sites_javbus.py` 将上游 DTO 与来源证据分开处理。`Property{id,name}` 提取 `name` 与稳定 `id`；旧字符串格式按 legacy 计数；`null` 为空值；错误类型、空名称或超长值拒绝并计入 `javbus_meta_invalid`，不再把整个对象转成字符串。
- **体积证据**：同时解析磁力 `size` 文本（1024 进制）与 `numberSize`；两者在 0.5% 容差内采用 `numberSize`，不一致记 `size_conflict=1` 且不择优，仅文本/仅数值分别采用，缺失保持未知。超过 1 TiB 视为不可信。
- **时间证据**：`shareDate` 按秒/分/日/ISO/时区完整解析，不再截取前 10 字符；非法或缺失保留条目并标为 `time_kind=unknown`，由现有浏览/发送规则处理。作品发售日期仅接受 `YYYY-MM-DD` / `YYYY/MM/DD`，与来源发布时间独立。
- **活跃度未知**：上游没有 peer 计数；`torrents` 新增 `seeders_known`，JavBus 入库写 0，API 序列化输出 `seeders_known`，卡片/详情/版本弹窗显示「活跃度未知」而非 0。旧库中正式源全 0 且无 `peers_at` 的行做有界回填为未知；不覆盖其他来源或实测真 0。
- **可恢复检查点**：JavBus 批次游标存入 settings（`javbus.cursor.v2.<source_id>`），指纹含来源、源站、凭据修订、授权状态、契约与上限；只在 `upsert_items` 事务成功后提交，失败保留旧游标。详情失败继续前进，磁力失败停在当前作品并下轮重试；达到 limit 时停在该作品页内偏移。
- **覆盖与漏斗**：新增 `GET /api/sources/{id}/coverage` 与 `repo_list.source_coverage`，同一快照返回来源关系、distinct hash、作品组、缺种子行/身份问题、体积互斥桶（冲突>未知>区间外>区间内）、时间桶、活跃度未知/已知，以及默认/全部/优选/未入选作品组计数；前端「数据覆盖」使用服务端过滤并保留当前来源。
- **发现与翻译口径**：`source_health.discovery` 拆分 `new_hashes`、`new_versions`（已有作品新版本）、`new_relation`、`new_work`；技术统计新增 `ingest_new_hashes/ingest_new_relations/ingest_existing_relations/ingest_updated/ingest_unchanged` 与 JavBus 全部计数器，翻译待处理=等待+原文更新待重译+失败。
- **Rust 契约**：`suk-core::javbus` 提供 `parse_work` 纯解析（不联网/不写库），类型覆盖可空 `Property`、`SizeEvidence::{Known,Conflict,Unknown}`、`TimeEvidence`、`PeerEvidence::Unknown`、`MetaStats`；`contracts/javbus-fixtures/work-cases.json` 为 Python/Rust 共用中性夹具；`CollectorReason` 同步新增授权撤销/地址拒绝/契约不符三项。
- **验证**：后端 728 passed，前端 158 passed（24 文件），Rust fmt/clippy/test 通过；CI 三 job 覆盖新增测试与 fixture。


## 20. v2026-12-23h 来源覆盖同口径、身份别名与不可变发布

- **同快照覆盖**：`repo_list.source_coverage` 在单个 `db.atomic()` 读事务内完成关系、distinct hash、原始组、逻辑组与全部视图计数；`days` 无显式锚点时只固定一次 `window_anchor`。`views` 同时返回 `default/total/all/with_downloaded/preferred/excluded`，`funnel` 拆分用户筛选、隐藏已下载、优选口径与当前视图排除；`filters` 回显保留显式 `false`/`0`。`GET /api/sources/{id}/coverage` 校验 `preferred/sort/cover/min_size/max_size/min_rating` 等参数，非法值 fail closed。
- **来源筛选摘要**：FeedPage 在来源筛选后调用覆盖接口，显示「当前可见作品 / 来源记录 / 独立版本」；展开项复用同一响应解释默认显隐、版本归组、已下载过滤、优选排除与体积/时间/活跃度证据，不把来源关系数当作卡片总数。
- **身份别名只读解释**：`backend/app/identity.py` 对既有 `code_key` 做证据驱动判定（`verified` / `ambiguous` / `unresolved`）：候选需归一化一致、每候选 `code` 归一化一致、标题包含展示番号；冲突或证据不足不合并。列表搜索、`/api/codes/{code}`、版本弹窗、`/api/codes/{code}/live` 与关注共享该判定；原始行、`code_key`、授权与发送范围不变，ambiguous 不任意选一个。
- **游标原子性**：JavBus 批次游标在 `upsert_items` 同一 SQLite 事务内提交；提交失败抛 `persist_failed` 并回滚 items。游标指纹包含来源/源站/凭据修订/授权状态/契约/上限/启用/外部 API/参数摘要，修订或配置变化即失效重扫。
- **体积证据有界修复**：迁移只处理 `sources.kind='javbus'` 且 `size_conflict=1` 的 `source_items`：旧 `size_bytes` 等于同一 `size_raw` 的十进制解析时，改为 1024 进制并清冲突；若该源是 torrent 主来源，同步修正其 `size_bytes`。其他来源与实测真 0 不动。
- **不可变发布与回滚**：`scripts/release_remote.py` 以 `image@sha256:...` 部署，`.suk-release.json` 保存 current/previous 的 tag、digest、image_id；同 tag 同 digest 仅重启且不推进 previous，同 tag 不同 digest 拒绝，新 tag 新 digest 健康后推进 previous。回滚只接受不同 digest、≥最低安全版本、通过停服务/回滚闸与健康校验的目标；`upgrade.sh`/`rollback.sh` 保留停服务与 `worker 已停止` 闸门，`run_gate` 使用 `--network none`。本地 `release.sh` 只产出 `candidate-...`，CI `release.yml` 在完整 CI 后发布并拒绝移动已存在 tag。
- **Rust 契约**：`suk-core::identity` 镜像身份别名三态与证据不变量，`contracts/identity-fixtures/alias-cases.json` 为 Python/Rust 共用中性 fixture；仍为只读解析，不参与排序、发送或写库。
- **验证**：后端 753 passed，前端 159 passed（tsc/build 通过），Rust fmt/clippy/test 通过；新增游标原子性、身份契约、覆盖快照/显式 false/无效参数与发布回滚失败路径测试。


## 21. v2026-12-23i 发布工具链补丁

- `scripts/release_remote.py` 的 digest 解析兼容 buildx 0.13：`{{json .Manifest.Digest}}` 优先，`--format` 被忽略时从 `Digest:` 表格回退；同 tag 不同 digest 在停止服务前拒绝。
- `Release image` 工作流在 Release 创建后用 `gh release edit` 追加 `nick404/suk@sha256:...`；已发布 tag 仍不可移动。
- 应用行为与 v2026-12-23h 相同；h 镜像已发布但未部署，生产从 g 直升 i，首次升级 previous 为空，i 健康后写入 g。


## 22. v2026-12-23j 列表身份别名提示

- `/api/feed` 批量调用 `identity.resolve_many(code_keys)`，为每条作品附加只读 `identity`（verified / ambiguous / unresolved），与 `/api/codes/{code}`、搜索和关注共用同一判定。
- `TorrentCard` 对 verified 多 key 显示「别名 <其他 key>」，对 ambiguous 显示「可能重复，待核验」；不合并原始行、不修改 `code_key`、不改变授权与发送范围。
- 版本弹窗继续显示同一解释；`repo.versions_for_codes` 的别名展开使卡片 `version_count` 与弹窗独立 hash 数一致。


## 23. v2026-12-23k JavBus 来源证据修复与搜索

- **posted_at 证据**：`repo.upsert_items` 对非 JavDB 来源只在 `torrent_posted_at > 0` 时采用它，否则使用 `source_published_at` 或 `published_at`。JavBus 的 `torrent_posted_at=0` 不再把 `source_items.posted_at` 写成刷新时间。
- **一次性证据修复（现行保守口径）**：`db._migrate_javbus_evidence_v1` 只对 `sources.kind='javbus'` 的既有 `source_items` 生效，由 `migration.javbus_evidence_v1` 标记只执行一次（重复启动幂等；旧 marker 缺审计时只补一次计数记录，不伪造样本）。迁移只修复 `time_conflict=0` 且 `time_raw` 不含 `|` 的干净行：按单一可解析 `shareDate` 恢复 `posted_at`、`time_kind='source_published'`、`time_precision`、`time_source='javbus_share_date'`。迁移不覆盖 `first_at`/`first_seen`，不改 `time_raw`/`size_raw`，不清除任何已记录的 `time_conflict` 或 `size_conflict`；本函数写入的 `size` 修复计数恒为 0，不再推断或清除体积冲突。独立的 `db._migrate_javbus_size_evidence` 仍按「旧 `size_bytes` 精确等于同一 `size_raw` 十进制解析」的有界条件修复 JavBus 体积误冲突（见上文体积证据有界修复）；本函数不代替它。冲突、未知、非法值与其他来源保持原状。
- **搜索兼容**：`repo_list.list_torrents` 的 FTS 与短查询分支都追加原始 `code_key` 精确匹配；身份解析得到单 key 时也参与 `IN`，`START-679`/`START679` 等写法可命中同一已存记录。搜索不改 `code_key`、不合并记录。
- **验证（当时版本）**：后端 756 passed；只读生产副本修复 time=47、size=17，source 14 的 47 条关系冲突归零，coverage 与 feed 在 include_downloaded/preferred 组合下均为 7 个作品组。现行迁移口径见上文「一次性证据修复（现行保守口径）」与独立的体积修复函数。


## 24. v2026-12-23l 真实读快照、来源证据审计与别名作用域

- **显式只读快照**：`db.read_snapshot()` 先 `PRAGMA query_only=ON`，再 `BEGIN` 并执行一次 `SELECT 1`；块内所有 SELECT 共用同一 SQLite 快照。同 asyncio task 嵌套复用，子 task 独立连接；异常回滚并关闭。`session()` 在快照内加入只读连接；`atomic()` 在快照内拒绝。`snapshot_info(conn)` 返回快照打开时的 `as_of` 与连接本地的 `data_version` 诊断值；`data_version` 是 SQLite 连接级计数器，不能跨 HTTP 请求/连接比较，也不能作为同一快照的凭证。
- **覆盖与列表**：`repo_list.source_coverage` 在单个 `read_snapshot()` 内完成聚合、身份解析、视图计数与 `list_torrents`。返回 `source_groups`（按 `source_items.source_code_key`）、`projection_changed_relations`、`as_of`、`data_version`、`views_consistent`；`funnel` 不再用 `max(0, …)` 掩盖不满足单调关系的筛选，返回 `null` 表示不适用。`GET /api/sources/{id}/coverage` 回显有效 `window_anchor`、显式 false/0、`query_signature`；`/api/feed` 在快照内完成列表、证据叠加与身份解析，返回 `as_of`、`data_version`、`query_signature`，ETag 排除 `as_of`。
- **来源投影**：`source_items.source_code_key` 保存来源自己看到的番号 key；`repo.upsert_items` 写入，`apply_source_evidence` 与 `/api/feed` 暴露 `source_code_key`/`projection_changed`。其他来源改写全局 `torrents.code_key` 时，来源原始组不再漂移；`source_groups` 与全局 `groups`、全来源 `logical_groups` 分单位展示。
- **证据审计**：JavBus time/size 迁移保留原始 raw、前后值、原因、revision、scope 与最多 40 条样本；旧 k marker 缺审计时只补一次计数记录（`audit_recovered_from_marker`），不伪造旧样本。`size` 迁移只更新精确 `source_id` 的 torrent，不误伤其他同 kind 来源。`shareDate` 日精度跨轮稳定，日期变化保留冲突与双 raw。
- **作用域隔离**：`selector.version_rows(exact_key=...)` 与 `resolve_candidate` 使用 exact key；`deferred` 浏览/预览可用 verified alias，确认保存 chosen exact key，复检与发送前复核 exact。旧 normalized `work_code` 授权通过 `selected_hash` 恢复该 hash 自己的 exact key，无法证明时 fail closed；不自动扩权、不改写旧记录。
- **前端**：覆盖条显示当前原始分组/来源逻辑作品（全来源）/独立版本/来源关系；来源工作台显示来源原始组、全局投影组、逻辑组（全来源）、当前筛选命中、投影改写、`as_of`、轮次证据质量与最近 3 轮；版本弹窗区分当前筛选命中（含只读别名）与当前原始组。覆盖请求支持 loading、错误重试与旧响应取消。
- **验证与性能**：后端 769 passed，前端 164 passed，Rust 24 tests；隔离旧库副本 integrity ok、二次 init 幂等。15 runs 副本基准：coverage 20 SQL / p50 223.62ms、feed 14 SQL / p50 201.48ms、source_health 39 SQL / p50 315.63ms；写 1000 行 0.123s。生产 k 只读基线 coverage p50 513.57ms、feed p50 476.31ms。


## 25. v2026-12-23m JavBus 作品级元数据与公开 API 契约

- **公开字段矩阵**：`backend/app/javbus_field_inventory.json` 登记 5 类公开路由、68 个字段的 endpoint/类型/可空/语义层/当前解析/存储/DTO/UI/policy/native coverage/test；`docs/JAVBUS-FIELD-MATRIX.md` 为人类可读版本。`/api/movies`、`/api/movies/{id}`、`/api/magnets/{id}` 为 enabled；机器清单与 `workmeta.CAPABILITIES` 的 `/api/movies/search` 已同步为 `on_demand`（仅发送兜底按需调用，不参与默认采集；见 §38）；`/api/stars/{id}` 为 excluded。机器清单与 `workmeta.CAPABILITIES` 由契约测试锁定。
- **作品模型**：新增来源作用域表 `source_works`、`source_properties`、`source_work_properties`、`source_work_tags`、`source_work_relations`、`source_work_versions`、`source_work_fields`。`source_works` 以 `(source_id, work_key)` 为键，不按全局番号合并；多源同作品不互相覆盖。`source_work_versions` 只连接本地已存在的 `source_items`；无版本的 metadata-only 行不创建 torrent、不进入发送范围。
- **解析与证据**：`sites_javbus._work_meta` 从列表 + 匹配详情构建作品：title 优先详情，date 解析为 Asia/Shanghai 日精度并保留 raw，videoLength 校验 0/负/超 1000/非数字为 invalid，稳定 `Property{id,name}` 写 `source_properties`，旧字符串标 `legacy=1`；`img` 仅 SHA1 不透明引用，`imageSize` 校验，`similarMovies` 只保留同源已存在目标的有限关联，`samples` 仅计数，`gid/uc` 与 `star_profile` 标 excluded。每个 `WORK_FIELDS` 都有状态/来源/原因/raw。
- **版本字段**：`source_items` 新增 `magnet_id`、`is_hd`、`has_subtitle`；HD/字幕使用 1/0/NULL 三态；磁力 id 不参与发送优先级。`upsert_javbus_works` 在 items 与 cursor 同一事务内持久化；`metadata_revision` 随规范化字段、属性、标签、关联与字段证据变化递增，`metadata_hash` 可对账；移除的 similar 关系在重建时删除。
- **迁移**：`_migrate_javbus_workmeta_v1` 只对 `sources.kind='javbus'` 的旧行按 `source_code_key`/global code_key 回填标题、work_id、版本关系、字段缺失状态与 marker/audit；没有结构化证据时不编造日期、时长、属性、封面尺寸。
- **API/筛选**：`/api/feed` 返回 `work` DTO；`GET /api/sources/{id}/works` 返回来源作品（含 metadata-only 与字段证据）；coverage 返回 `metadata` 计数、capabilities 与字段标签。`work_prop=role:property_id` 只匹配 `legacy=0` 的稳定属性，`work_prop_mode=all|any` 为 AND/OR，无 source 时 fail closed；非法 token 400。属性点击只查本地，不触发上游请求。
- **前端**：卡片显示作品资料（时长/导演/演员/状态），详情显示作品 ID、状态、发售日/精度、时长、封面尺寸、稳定属性 chips（legacy 禁用）、有限关联；版本弹窗显示 magnet_id、HD/字幕三态；来源工作台显示作品/仅元数据/有版本/稳定属性计数、字段完整度、5 类 capability 与仅元数据作品列表；筛选条支持多属性 AND/OR 切换与清空。
- **跨请求版本**：`data_version` 是 SQLite 连接本地诊断，不能跨 HTTP 请求比较；`/api/feed` 与 `/api/sources/{id}/coverage` 各自标注 `as_of`，不再展示跨请求“数据版本一致”暗示。同请求内仍使用 `db.read_snapshot()`。
- **验证**：后端 776 passed，前端 24 files/168 passed，Rust 24 tests；旧库副本 integrity ok、二次 init 幂等；source 14 回填 7 个作品/47 条版本关系。副本基准 coverage 25 SQL/p50 252.70ms、feed 21 SQL/p50 227.48ms、source_health 39 SQL/p50 330.72ms；相对 l 基线增加来自作品元数据分组查询，无逐行 N+1。


## 26. v2026-12-23q 列表批量身份解析

- `identity.resolve_many()` 现在先把库内全部 `code_key` 归一化一次（`norm_map`）再传给每一行的 `_resolve_with()`；`resolve_alias()` 单键路径不变。判定语义（verified / ambiguous / unresolved 与返回的 `keys`）与逐键解析逐项一致。生产 feed `limit=48` 的服务端耗时从约 2.9s 降到约 0.3–0.4s。

## 27. v2026-12-23r 下载状态双层语义、超大确认、筛选工作区、来源选择与按需兜底

- **下载状态**：`repo_list.attach_download_semantics(rows)` 批量（一次 `identity.resolve_many` + 两条按 `code_key` 的 SQL）为每行挂 `download_state`（never/active/completed/removed/added/unknown，来自同一 infohash 的 `download_log` 最新状态与进度）、`exact_downloaded`、`same_code_history{exists,count,current_hash_in_history,last_at,ambiguous}`；`count` 只算同番号其它 hash，ambiguous 组不合并。`list_torrents`/`scope_versions` 新增 `hide_exact_downloaded`、`hide_code_history`（SQL 层 NOT EXISTS），进入 `/api/feed/scope` 的签名。新增只读 `GET /api/downloads/history`（只读本地 `download_log`+`downloaded_codes`，不触 qB）。
- **超大确认**：`selector.evaluate` 对 `size >= MAX_BYTES` 给 `oversize_confirmation_required` 与 `oversize_confirmable`（仅在其它硬条件都通过时）；`smart.py` 新增 `mint_confirmation_token/verify_confirmation_token`（HMAC，300s，绑定 user/h/size/evidence_rev/scope_digest/qB target_fp）、`promote_oversize`、`_oversize_gate`；work 模式只返回 `oversize_available`，exact 模式首次返回 `confirmation_required`，带 token 时逐项重核后把候选标记 `oversize_ok` 并沿 `_rank_available`/`_finalize_smart`/snapshot 传播（否则 probe 重算会把 >10 GiB 再次判为不 eligible）。`api/downloads.add_download` 同样两次确认，`allow_oversize` 之类字段被 Pydantic extra=forbid 拒绝。
- **来源选择**：`repo_list.attach_source_relations(rows, source_id)` 一条 grouped 查询（无 N+1）为每行挂最多 8 条 `source_relations`（`source_id/display_name/kind/enabled/via/has_magnet/size_bytes/evidence_status/can_send/selected/reason/needs_confirmation`）；`can_send = eligible or oversize_confirmable`；按 selected、大小排序。`serialize` 输出该字段。
- **按需兜底**：新增 `backend/app/fallback.py`（`FALLBACK_BUDGET=20s`，只接受启用的 `javbus` 来源，严格校验番号/磁链/hash/大小/授权）与 `sites_javbus.fetch_work`（search→detail→magnets，按精确番号匹配）。`_run_smart` 在所选来源无候选时先兜底（`need_fb`），成功则把新行并入 scope；失败映射为三句用户文案；观测字段 `fallback_*` 并入成功响应。兜底写入只针对所选来源，不覆盖其它来源，随后仍走同一 selector/确认/qB 最终核验。
- **前端**：`TorrentCard.downloadBadge` 双层语义；`DownloadHistoryModal`（只读）；`OversizeConfirm`（大小/来源/hash/核验时间/保存目标，取消/确认发送）；`FeedToolbar` 新增「下载历史」筛选与全屏 ≤1024px 筛选工作区（`.filter-body` 独立滚动、sticky 底部操作、chip 行横向滚动）；卡片来源 pill + 选择器（`source_relations`）与同番号历史软提示；`handleSmart`/`App.download` 处理 `confirmation_required`（新 request_id + token）。
- **验证**：后端 802 passed，前端 26 files/187 passed，Rust 24 tests；无 schema 迁移。

## 28. v2026-12-23t 下载记录统一、筛选工作台与列表性能

- **历史事实**：`backend/app/history.py` 是唯一事实来源。`attach(rows)` 对每行挂 `current_hash_seen` / `current_hash_confirmed` / `current_hash_completed` / `current_hash_state` / `work_history_exists` / `known_other_hash_count` / `ledger_only` / `unknown_hash_history` / `ambiguous`；`scope(conn)` 产出 `{seen_hashes, done_hashes, history_keys, history_hashes, unknown_keys}` 供 `repo_list.list_torrents` 的 SQL 谓词（`json_each`）使用；`selector.scope_versions` 调 `has_history/current_seen/current_confirmed/is_unknown`。身份组用 `identity.resolve_many` 的 verified 组，组内所有 code_key 共享历史。`history` 过滤取值：`in_qb | current | other | no_history | unknown | not_current`。`scope()` 只在带历史过滤时调用（全库 key 做一次 `resolve_many`，约 0.2–0.3s）。
- **列表 SQL**：`hide_exact_downloaded` → `t.infohash NOT IN json_each(done_hashes)`；`hide_code_history`/`no_history` → `(t.code_key IS NULL OR t.code_key NOT IN json_each(history_keys)) AND t.infohash NOT IN json_each(history_hashes)`；`same_code_new`/`other` → `((t.code_key IN history_keys) OR t.infohash IN history_hashes) AND t.infohash NOT IN json_each(done_hashes)`；`current` → `t.infohash IN seen_hashes`；`unknown` → `t.code_key IN unknown_keys`。
- **性能**：`repo_list._grouped_page` 两步分组分页（step1 `GROUP BY` + `COUNT(*) OVER ()` 取当页组键与 total；step2 只对当页组键做 `ROW_NUMBER()` 选代表行并 JOIN `t2` 取宽行）；`_ROW_TAIL_SQL` 抽出 9 个相关子查询供 grouped / 旧路径共用；`identity._resolve_with` 接受 `index=(keys_set, by_norm)`（`resolve_many` 一次建索引）；`numbering.normalize_query` 加 `lru_cache(65536)`。快照库 default48：p50 1678→879ms、p95 1805→1022ms（−43.4%）。
- **历史 API**：`GET /api/downloads/history` 的 items 增 `group`（current/other/ledger）与 `groups` 计数；`DownloadHistoryModal` 三段展示。新增只读分页 `GET /api/torrents/{infohash}/relations?source_id=&limit=&offset=`（`repo_list.list_source_relations`）；`attach_source_relations` 返回 `source_relations_total` / `source_relations_truncated`；`SourceRelationsModal` 展示证据与「查看其他来源版本（只读）」。
- **前端筛选工作台**：`FeedToolbar` 用 `committed` 快照 + `draft`；`apply()` 调 `applyFilterPatch(draftPatch(draft))` 并 `scrollTo(0,0)`；取消/Esc 丢弃；重置只重置草稿；底部「已修改 N 项」。布局：>1024 popover、561–1024 居中双列面板、≤560 全屏单列（`100dvh` + safe-area，body 独立滚动，按钮 ≥44px）。`urlState` 删除 `dl`，`history` 扩为 7 值并做旧 URL 迁移（`dls=exact→not_current`、`dls=history→no_history`、`same_code_new→other`、`showdl=0→no_history`），冲突时 `takeFeedNotice()` 提示。
- **兜底事务**：`fallback.javbus_fallback` 在同一个 `db.atomic()` 内先复核来源 `kind/enabled`，再 `upsert_items` + `upsert_javbus_works`；事务内被撤销 → `authorization_revoked`，异常 → `persist_failed`。
- **Rust 契约**：`rust/suk-core/src/history.rs`（`HistoryState`、`HistoryVerdict`、`SourceEvidence`、`SendReadiness`、`ConfirmationNeed`、`HistoryFacts`、`history_verdict`、`send_readiness`、`confirmation_need`、`OVERSIZE_THRESHOLD_BYTES`）；`contracts/history-fixtures.json` 18 例，Python 镜像在 `backend/app/history.py`。
- **验证**：后端 818 passed，前端 27 files/195 passed，Rust `cargo test -p suk-core` 通过；无 schema 迁移。

## 29. v2026-12-23u 超大确认框内容高度与文案统一

- `OversizeConfirm` 去掉 `fixed`（详情弹窗用的固定 88vh 外框），Modal 按内容高度渲染；`.modal:has(.oversize-confirm)` 限 `max-height: calc(100dvh - 24px)` 并在内容过长时由 `.modal-body` 自身滚动。
- 大小只显示 `bytes(size)` 一个值；说明改「超过默认 10 GiB 只是额外确认…」；无核验时间显示「核验时间未知」。无接口、数据、授权语义变化。
- 验证：前端 27 files/195 passed、tsc 与 build 通过；后端 818 passed（无后端改动）；无 schema 迁移。

## 30. v2026-12-23v 下载记录筛选进入 scope 指纹与来源覆盖

- `smart.HISTORY_FILTERS`（`no_history` / `same_code_new` / `in_qb` / `current` / `other` / `unknown` / `not_current`）成为唯一白名单；`smart.normalize_scope()` 与 `api/sources.get_source_coverage()` 都改用它，不再把 t 新增的 `current` / `other` / `unknown` / `not_current` 静默丢成空值。
- 影响：按「其他版本历史」等新值筛选后，`/api/feed/scope` 的 scope token 指纹、`/api/sources/{id}/coverage` 的 `views` 与 `/api/feed` 列表用同一过滤语义。无 schema 迁移、无 qB 写入路径变化。
- 验证：后端 819 passed（新增 `test_scope_and_coverage_accept_unified_history_values`）；前端无改动（195 passed 沿 u）。

## 31. v2026-12-23w 列表筛选与分页可用性

- **excluded 超时根因**：`repo_list.list_torrents` 的 `preferred == "excluded"` 分支用 `NOT EXISTS (SELECT 1 FROM torrents t2 WHERE COALESCE(t2.code_key,'h:'||t2.infohash) = COALESCE(t.code_key,'h:'||t.infohash) AND COALESCE(sibling_pref,0)=1)` 判断组内无优选；EXPLAIN 显示 `SCAN t` 之后 `CORRELATED SCALAR SUBQUERY → SCAN t2`，每行全表扫，61k 行快照 >60s 超时。现改为 `NOT IN (SELECT COALESCE(t2.code_key,'h:'||t2.infohash) FROM torrents t2 [JOIN source_items si2 ON si2.infohash=t2.infohash AND si2.source_id=?] WHERE {sibling_pref} GROUP BY 1)`：子查询只算一次（PLAN：`LIST SUBQUERY … SCAN t2 … TEMP B-TREE FOR GROUP BY`），组级补集定义不变（`preferred + excluded = all` 按 folded 组口径）。来源视图继续只用 `si2.source_id` 自己的证据。
- **分组游标总数**：`_grouped_page` 的 `total` 改为 `int(g_rows[0]["_total"]) if g_rows else None`（游标页同样复用第一页窗口计数），仅空尾页回退 `COUNT(*) … GROUP BY group_expr`。
- **前端查询状态**：`useFeedPagination` 新增 `loadKind`（initial/scope/refresh）、`errorKind`/`moreErrorKind`、`resultSig`/`stale`、`cancel()`、`FEED_TIMEOUT_MS=30_000`；切筛选保留旧 items 并置 `stale`，新结果回来整体替换；`seq` + `AbortController` 防过期覆盖与重复请求；下一页失败只写 `moreError`。`api.req()` 支持 `timeoutMs` 与外部 `signal`，超时/取消分别抛 `code=timeout|cancelled` 的 `ApiError`。`FeedPage` 横幅显示「上一次筛选结果」/刷新中/失败 + 重试 + `恢复上一有效筛选`（按 `resultSig` 取 `FeedState` 快照），底部显示「已加载 N / 共 M 条」；覆盖条在新筛选期间保留旧数字并标 `按新筛选更新中…`。
- **验证**：后端 826 passed（新增 `test_excluded_scope.py` 8 例），前端 27 files/201 passed + build；快照库 excluded count 702ms / 首页 48 条 1311ms / 全版本 1647ms，preferred 857ms，默认 537ms。无 schema 迁移。

## 32. v2026-12-23x 窄屏来源选择器挂到 body

- 现象：≤640px 的 `.src-picker` 是 `position: fixed` 的底部浮层，但 DOM 在 `.card` 内；`.card:hover { transform: translateY(-2px) }` 与 `.feed-block { contain: layout }` 都会成为 fixed 的包含块，`.card { overflow: hidden }` 再把浮层下半截裁掉。w 加了「静态证据」说明与「查看来源证据详情」按钮后内容变高，320px 下按钮落到裁剪区外（`elementFromPoint` 命中卡片的发送按钮），不可点。
- 修复：`TorrentCard.tsx` 新增 `PickerPortal`（`matchMedia("(max-width: 640px)")` + `change` 监听，窄屏 `createPortal(children, document.body)`）；宽屏仍渲染在原位置（卡片内 popover），role/aria 与回调不变。
- 验证：前端 27 files / 203 passed（新增窄屏 portal 与宽屏不 portal 两例），`tsc` 通过；320×800 本地实测选择器相对视口定位、父节点为 BODY，按钮点击打开来源关系弹窗。无后端、数据与 schema 改动。

## 33. v2026-12-23y 来源关系表窄屏横向滚动

- 现象：`SourceRelationsModal` 的 4 列表格（实测 598px）直接放在 `.source-relations`（`overflow: visible`）里，320 / 393 视口被弹窗裁掉「大小 / 证据」「发送前预检」两列，且无滚动条。
- 修复：表格外包 `<div className="dh-table-wrap">`（与 `DownloadHistoryModal` 同一容器，`overflow-x: auto`；≤640px 表格 `min-width: 480px`），复用既有 CSS，无新增样式。
- 验证：前端 27 files / 204 passed（新增「关系表包在横向滚动容器里」），`tsc` 通过；320×800 实测 `.dh-table-wrap` 宽 262 / `scrollWidth` 480，滚到最右可见 4 列。无后端与数据改动。

## 34. v2026-12-23z 来源关系表窄屏滑动提示

纯展示补丁：`SourceRelationsModal` 在关系表上方增加 `.dh-scroll-hint`（默认 `display:none`，≤640px 显示），提示窄屏表格可横向滑动。表格容器（`.dh-table-wrap`，`overflow-x:auto`）、列、分页、数据与接口不变；无 schema 迁移，无契约变更。

## 35. v2026-12-23aa JavBus 作品资料闭环

- **缺陷 A（资料被版本条件阻挡）**：`sites_javbus.fetch()`/`fetch_work()` 原先在详情身份匹配后先查 `gid`/`uc`，缺任一即抛 `detail_structure_unknown` 或返回 `work: None`，`_work_meta()` 不执行。现在 `_work_meta()` 先执行、作品进 `works` 并计 `javbus_details_ok`；缺索引时 `fetch()` 只 `_bump(javbus_versions_blocked)` 并跳过该作品的磁力阶段（不抛错、不造版本、不扩大请求），`fetch_work()` 返回 `ok:false` 但带 `work`，`fallback.javbus_fallback()` 据此落 metadata-only 资料并标 `fallback_metadata_only=1`。
- **缺陷 B（部分详情擦掉可信资料）**：`repo.upsert_javbus_works` 改为读旧行/子表 → `workmeta.merge_work(old, new, now)` → 用合并结果算 `canonical_hash` 决定 `metadata_revision`（等值不增）→ 写回。`workmeta.field_merge(new, old, truncated)` 规则：`valid`/`empty`/`excluded` 可覆盖，其余状态只写 `attempt_status`/`attempt_at`；`_work_meta` 区分 `[]`（`empty`）与 `None`（`missing`）；截断列表（>40 关联、>20 演员、>20 标签）与旧值取并集，`similarMovies: []` 仍权威清空关系。`source_works` 加 `attempt_status`/`attempt_at`，`source_work_fields` 加 `truncated`/`attempt_status`/`attempt_at`（`_migrate_javbus_workmeta_v2` 幂等补列）。
- **P0 来源作品资料工作台**：`GET /api/sources/{id}/works` 新增 `status` 过滤、`summary`（by_status/with_versions/metadata_only/filtered_total）、字段证据 attempt/observed_at/truncated；新增 `GET /api/sources/{id}/works/{work_key}` 返回单作品资料、字段证据与本地版本。前端 `SourceWorkbenchModal` 从来源健康工作台与种子库卡片来源选择器两处打开：状态 tab、本地搜索、有界分页、字段证据展开、本地版本、空态/失败/取消/重试；≥1024 双栏、<1024 钻取、≤640 全屏单列 + 横滑表格 + 44px + safe-area。
- **Rust 契约**：`suk-core::workmeta` 提供 `FieldStatus`（8 值）、`decide`、`MetadataStatus`/`merged_metadata_status`、`PropertyIdentity`/`property_identity`，与 Python `field_merge`/`merged_metadata_status`/`property_identity` 共用 `contracts/javbus-fixtures/workmeta-cases.json`；不参与网络/写库/授权/发送。
- **验证**：后端 841 passed（新增 `test_workmeta_merge.py` 10 例、`test_workmeta_contract.py` 5 例）；Rust `cargo test --locked` + clippy + fmt；前端 28 files/210 passed + tsc + build。

## 36. v2026-12-23ab 作品资料工作台窄屏搜索框高度

- 现象：`SourceWorkbenchModal` 在 ≤640px 工具栏改为纵向后，`.wk-search { flex: 1 1 220px }` 的 `flex-basis` 变成高度 220px，搜索框与状态 tab 之间约 176px 空白，首屏只剩搜索框与 tab。
- 修复：`styles.css` 的 `@media (max-width: 640px)` 内新增 `.wk-search { flex: none; }`（320×800 实测搜索框 220→44px、工具栏 274→98px）。
- 无组件、接口、数据、schema 或 Rust 契约改动。

## 37. 2026-12-27 工作区三源时间/排序/分页审查（未连接真实源）

> 以下为工作区源码、合成测试与冻结联合验收记录状态（`/tmp/opencode/suk-three-source-acceptance/final-run/frozen/`），不代表真实上游、生产部署或已上线；冻结验收使用真实本地 API 与合成数据。冻结之后前端诊断补修最终 **285 passed** 与构建通过；后端补修（JavDB 无效列表盒、单源来源身份隔离、单源分页查询重复扫描、移除两个持久化 UDF 表达式索引）本次定向回归 **176 passed**（本地；不并入历史冻结 1000 passed）。旧式不注册新 `suk_*` UDF 的 SQLite 连接已在本地合成迁移副本实际写入/更新 `source_items`/`site_codes` 成功（非上一版正式镜像、非生产）。完整审查与排查见 [THREE-SOURCE-INTEGRATION-REVIEW.md](THREE-SOURCE-INTEGRATION-REVIEW.md)。

- **时区统一**：`time_evidence.py` 统一来源时区：JavDB/JavBus 为 Asia/Shanghai，RSS/Sukebei 等为 UTC；日精度比较、`min_year` 年份边界、`time_date/time_tz`、`group_time_date/group_time_tz` 使用同一映射。分钟/小时精度按桶比较，秒精度精确相等；只有更细精度可细化。JavBus `shareDate` 仅作 `source_published_at`（share-only），全局合并中显式种子发布时间优先且顺序无关，不制造跨事件冲突。
- **排序与窗口**：`sort=source_order` 仅当前 JavDB 来源视图有效，最新完整样本行优先、历史留榜行排后；`source_order` 与单个 JavDB 来源显式 `added`（含 `source_id` 单源兼容与 `code_source_id` 站点视图）游标签名绑定 `rank_sample = sources.rank_sample_version`，非 JavDB/混合视图回退 `date`。单源 `added` 对非 JavDB 来源用 `source_items.first_at`；混合 `added` 用 `torrents.first_seen` 且不受 rank 污染；单个 JavDB 源显式 `added` 保留旧 `sort_added`/`site_rank` 兼容。`days` 使用冻结锚点闭区间。游标 v4 绑定筛选/排序/模式/锚点，变化返回 400 `cursor_invalid`。
- **JavDB 空页、骨架与未知结构**：`_list_page_state` 区分 `items/empty/unknown`；真正空容器或明确空态文案为合法 `empty`，容器内无文本子元素（骨架/加载占位）为 `unknown`。首屏 `empty` 提交 0 条快照（`list_empty=1`、调用 `rank_cb([], at)`）：清旧 `site_rank_current`、保留历史 `site_rank/rank_at`、同事务递增 `rank_sample_version` 并使 `source_order`/JavDB 单源 `added` 旧游标失效；后页 `empty` 结束并提交前面页完整样本；骨架/未知结构记 `list_layout=1` 并失败，不调用 `rank_cb`，保留原快照与版本，不写部分快照。
- **JavDB 历史榜位与迁移**：一次完整列表采样将旧行 `site_rank_current` 置 0，本次出现行置 1，并在同一 SQLite 事务内递增 `sources.rank_sample_version`；同轮重复番号保留首次位次；离开列表的历史位次与采样时间保留但不排到当前样本前；列表失败不写部分 rank 快照。新库与旧库迁移的 `site_rank_current` 默认均为 0、`sources.rank_sample_version` 默认 0；启动时不变量把缺少真实 `site_rank` 或 `site_rank_at>0` 的 current 行清 0，上一迭代有真实 rank+采样时间的可信行保留，显式 historical 不动，不回填/不猜测当前榜。`/api/feed` 来源视图（或行带标记时）暴露 `site_rank`、`site_rank_at`、`site_rank_current`（bool）、`site_rank_state`（`current`/`historical`/`none`）；仅 rank 非空且 `site_rank_at` 非空且 `>0` 时承认证据，仅发售日/无采样证据不得 current（返回 false/none）；混合视图不暴露该组字段。
- **Sukebei 页间重叠**：RSS 按小写 infohash 去重；`feed_items_dropped` 为泛丢弃量（同页+跨页重复，`entries_seen - kept`），`feed_cross_page_overlap` 只记跨页重复；不增加请求、不改变短页停止与回溯预算。历史补采仍按 `feed.max_items` 从列表第 1 页重扫，最多 12 页/轮，无持久游标。
- **JavBus 续扫对齐**：游标新增同页稳定作品 ID `anchor`/`last_id`；仅在本轮第一页命中时对齐，锚点缺失先退 `last_id`，两者都缺保持旧 offset 有界续扫；回绕清空锚点。不保证头部新条目马上出现或无漏采；`javbus_cursor_realigned`/`javbus_cursor_anchor_miss` 后端入库、白名单、轮次与健康接口已通过本地合成测试。
- **JavBus 番号规范化与同源回填**：写读统一使用规范番号（SQL `suk_code_key`）；旧横线键（如 `SSIS-406`）与规范键（`SSIS406`）在 feed/code/versions/site_codes 匹配时不重复；release-only 写 `site_codes` 使用规范 key 且 `site_rank_current=0`。`source_items.source_code_key` 与 `migration.site_release_at` 只按本源自己的标题/版本文本回填，不读全局 `torrents.code_key/title`、不借其它来源同番号日期；无证据保持空/NULL，marker 幂等。
- **单源分页与 UDF 索引兼容**：新版移除两个持久化 UDF 表达式索引（`idx_sc_source_norm` / `idx_si_source_code_norm`），迁移副本会 `DROP` 它们；保留普通 `source_id` 索引、批次范围过滤与计数裁剪。旧式不注册新 `suk_*` UDF 的 SQLite 连接已在本地合成迁移副本实际写入/更新 `source_items`/`site_codes` 成功（**非上一版正式镜像、非生产**）。性能相关仅本地合成数据查询计划/批次裁剪断言，不记录旧索引加速数字。
- **诊断 JSON 与冻结验收**：原始轮次 `stats` 键为 `feed_entries_seen/feed_items_kept/feed_items_dropped/feed_cross_page_overlap` 与 `javbus_cursor_realigned/javbus_cursor_anchor_miss`；`/api/sources/health` 映射到 `coverage.parser.entries_seen/items_kept/items_dropped/cross_page_overlap` 与 `coverage.external.cursor_realigned/cursor_anchor_miss`，并保留 `last_stats.<原始键>`、`rounds[].stats.<原始键>`；`/api/sources/health/rounds` 返回 `items[].stats.<原始键>`。`source_health._stat` 缺键返回 `None`（JSON null）、真实 0 保留 0，`coverage_pct` 恒为 null。历史冻结联合验收：后端全量 `1000 passed`；前端 `284 passed`（32 files）、`tsc`/`vite build` 通过；迁移矩阵 `7/7`；浏览器 `41` 项检查（18 截图；167 请求全部 `127.0.0.1`；外部 0；控制台错误 0；161×200 + 1×400 预期 stale cursor）；后端 fixture 109、双排序游标 19 项通过。使用真实本地 API（`127.0.0.1:8798`）+ 合成数据；联合脚本禁用 `IntersectionObserver` sentinel 自动触底，改用「加载更多」按钮验证。冻结之后前端诊断补修最终 **285 passed**、`tsc`/`vite build` 通过（健康面板按 `kind=nyaa` 分页 RSS / `kind=rss` 通用 RSS 区分指标与文案，旧缺值「未知」、真实 0 保留）；后端补修 JavDB 无效列表盒、单源来源身份隔离与单源分页查询重复扫描，本次定向回归 **176 passed**（本地；文件为 `sites_javdb.py`/`db.py`/`repo.py`/`repo_list.py`/`selector.py` 与 `test_subscription_pagination_regression.py`、`test_time_evidence_javbus.py`），`git diff --check` 通过，不将历史冻结 `1000 passed` 当作补修结果；新版移除两个持久化 UDF 表达式索引，保留普通 `source_id` 索引与批次范围/计数裁剪；旧式不注册新 UDF 的 SQLite 连接已在本地合成迁移副本实际写入/更新 `source_items`/`site_codes`（非上一版正式镜像、非生产）；性能相关仅本地合成数据查询计划/批次裁剪断言，不记录旧索引加速数字，不代表生产数据。真实 JavBus API、JavDB/Sukebei 线上状态与生产部署未验证。
- **前端榜位/游标语义（当前契约；冻结验收已覆盖）**：`siteRankOf` 只在来源视图解析 `site_rank_state=current/historical/none`；旧响应缺状态字段但有 rank 时降级显示「采样状态未记录」，不推断为 current；混合视图隐藏位次；卡片/详情展示与已提交 `resultSourceView` 口径由冻结浏览器验收覆盖。游标 `cursor_invalid` 同秒换位版本 2→3 触发真实 HTTP 400，自动以同查询无游标重载首屏并显示「游标已失效，已按当前筛选重新加载第一页」；失败保留旧列表并阻断续页、连续失效停止自动重试、普通同查询刷新失败保留旧游标、A→B→A 查询往返阻断与晚到旧响应丢弃按当前测试/冻结验收记录（详见审查文档 §6.3）。

## 38. 2026-12-27 JavBus API v2.1.6/main 数据覆盖补修

> 本节依据已交付后端与本地合成测试整理；未访问生产、凭据、浏览器或真实上游。旧候选快照（按需双截止修复前）后端全量 **1031 passed**；最后 **52 项定向回归**与 1031 有重叠，不可相加；前端 **307 passed**，`tsc`/`vite build` 通过；按需双截止修复后的最终测试结果待原作者修复冻结后补充，不预填。

- **上游契约与默认口径**：`ovnrain/javbus-api` main / v2.1.6 的 `GET /api/movies` 支持 `type=normal|uncensored`；SUK 不传 `type`，仍按上游默认 `normal`。列表/详情/磁力请求沿用 `max_pages` 1–3（默认 1）、`max_details` 1–30（默认 12）、256 KiB/12 秒、不跟随跳转、同站冷却/全局锁/`feed.javbus_interval_sec` 既有预算。
- **磁力请求与响应限制**：`/api/magnets/{movieId}` 必须带 `movieId`+`gid/uc`；显式请求 `sortBy=date&sortOrder=desc`（上游 v2.1.6 默认 size-desc 且缺失值日期比较不完整），但本地验证/排序为权威。响应最多 200 行（`MAX_MAGNETS_RESPONSE=200` 结构保护），超过按结构未知失败；`MAX_MAGNETS_PER_WORK=20` 仅旧游标指纹兼容，不再预截前 20。上游无全站最新磁力端点，不能承诺全站最新或完整覆盖。
- **先验证、去重、再排序**：对响应每一行先验证（对象、40 位 infohash、正体积、时间证据），非法行计 `javbus_magnets_rejected`；按 infohash 去重（同 hash 优先可证最新 `shareDate`，平局/未知保留首行）并计 `javbus_magnets_duplicate`；去重后本地按可证 `shareDate` 新→旧、未知在后保持上游相对顺序。
- **磁力检查点与调度**：游标 `javbus.cursor.v2.<source_id>` 保存 `page/offset/wraps/anchor/last_id`、`magnet`（`work_id/anchor/last_hash/offset`）、`head`、`recheck`/`recheck_magnet`、`lane`、`seen`，与 items/works 同事务提交，失败保留旧检查点并回滚本轮结果。磁力续扫按 `anchor` → `last_hash+1` → 有界 `offset` 定位；位置变化/缺锚点/旧状态不兼容分别计 `javbus_magnet_realigned`/`javbus_magnet_anchor_miss`/`javbus_magnet_cursor_reset`。
- **头部短扫与旧作品复查**：调度分 `history`/`head`/`recheck` 三条 lane，共用既有 `max_pages`/`max_details`/`limit` 预算；`max_details>=3` 时 head/recheck 各 `max(1, max_details//5)`，history 取剩余；不足 3 时按轮换顺序分配，剩余预算同序复用。头部短扫发现页首新增前缀（`head.pending` 上限 500）按配额处理，不重写历史位置；回绕后或既有已回绕游标把本源已知作品加入持久 `recheck` 队列（上限 5000，`seen` 上限 5000）轮转复查；`recheck` 队列满时失败作品按退避让出槽位，允许队列外健康作品进入本轮。均为有界补采，不保证无限积压或全量覆盖，不增加请求。
- **诊断**：新增 `javbus_magnets_duplicate`、`javbus_magnet_realigned`、`javbus_magnet_anchor_miss`、`javbus_magnet_cursor_reset`、`javbus_magnets_too_many`、`javbus_response_too_large`、`javbus_timeouts` 进入 `sources._STAT_KEYS`、`source_rounds` 与 `/api/sources/health`；旧 `javbus_cursor_realigned/anchor_miss` 保留。前端新字段与分享日期/时间精度证据已接入。
- **按需搜索状态**：`/api/movies/search` 已由 `fetch_work` 在发送兜底按需调用（search→detail→magnets，仅用户明确发送且所选 JavBus 来源无合格候选时），不参与后台默认采集；本地作品工作台搜索仍读 `source_works`。按需兜底共享总截止时间；超时/失败时保留已解析作品元数据（metadata-only，不造版本、不入发送），取消信号继续向上传播。机器清单/`workmeta.CAPABILITIES` route status 已同步为 `on_demand`。
- **逐来源证据**：SourceOption 按来源批量读取发售日/时间证据（无 N+1），不跨来源借用；前端按来源展示分享日期/发售日/时间精度证据。
- **验证与生产抽样边界（旧候选快照，按需双截止修复前）**：后端全量 **1031 passed**（本地合成测试；含 `test_javbus_magnets.py`、`test_javbus_scheduling.py`、`test_javbus_cursor_atomic.py`、`test_feed_collection_phase2.py`、`test_sites_javbus.py` 等新增/更新用例）；最后 **52 项定向回归**与 1031 有重叠，**不可相加**（覆盖逐来源 SourceOption 证据、满队列失败让槽、按需截止保留元数据等最终收尾）。前端 **307 passed**，`tsc`/`vite build` 通过。上述不属于历史冻结 1000/284/7/7/41。按需双截止取消清理修复后的最终测试结果待原作者修复并冻结后补充，**不预填**。生产只读探针记录本库最新 JavBus 分享日 12-24、已配置上游抽样 12-26，仅记录为**抽样差距**，没有分页全量结论，不表示本补修已上线或构成全站最新保证。
