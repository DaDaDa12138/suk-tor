# v2026-12-21c 发布说明

状态：已发布并部署（后续由 v2026-12-21d 补丁取代）
代码提交：97bfb16d3fbce9ed86ab374fbb518d438d94780c · 源码 tag：v2026-12-21c（同提交）

## 新增

### 种子库标题中文化闭环
- 全局「种子库中文标题」策略默认中文优先：启用来源若没有显式覆盖标记，迁移后置 `title_language=zh`、`title_language_explicit=true`、`title_language_config_version=1`；来源级仍可显式「保留原文」，迁移不覆盖用户显式选择。迁移只改配置，不调用外部翻译服务。
- 每个启用来源的 `source_items` 按自身标题修订维护逐来源翻译队列（`tr_status` / `tr_src_hash` / `tr_attempts` / `tr_next_at` / `tr_updated_at`）：插入即 `pending`，标题更新把已有译文置 `stale` 并清空修订哈希，迟到响应不能覆盖新修订；不跨来源借译文。
- 已中文、纯番号/技术 token 或按规则无需翻译的标题记 `not_needed`，计入覆盖完成。覆盖率统一为 `(ok + not_needed) / translatable_scope_total`，同时单列 `pending / stale / failed / giveup`；供应商关闭、限流或失败时保留原文并如实显示状态，不伪造译文或 100%。
- 设置页显示真实全库覆盖率与各状态计数，并可「继续回填」。`POST /api/translate/run` 改为逐来源、全启用范围的排队回填，返回本次排队数、覆盖总数与状态计数，不再只调用旧的全局 `torrents.title_zh` 队列；`POST /api/torrents/{infohash}/translate` 必须带 `source_id`，未带时对全部启用来源逐一执行并逐项返回，绝不在无来源上下文时写一份全局译文。`GET /api/translate` 使用 15 秒内存缓存。
- 统一「有效显示标题」模型（`title_zh/title_original/translation_status/translation_source_id/translation_revision_valid`），种子库卡片、详情、版本列表、版本对比、新发现、关注页、待发送与发送历史以中文为主标题、原文为次级行；推荐版本携带与其自身来源证据一致的中文标题，代表 hash 切换、来源视图与无来源上下文分支不借用其他 hash/来源的译文。搜索同时命中中文与原文；排序、发送资格、infohash、番号与来源证据不因翻译改变。

### 待发送生命周期拆分与按番号批量授权
- `deferred_downloads` 新增显式生命周期：`authorized_waiting`（已授权等待）、`review_required`（需确认）、`archived`（已归档）、`sent/confirmed_present`（已发送/已存在）、`cancelled/expired`（已终止）。现有 `status='waiting'` 且非授权的记录迁移为 `review_required`，不自动复活、不自动重新授权、不物理删除；旧 API 字段保留兼容映射，新前端以生命周期字段为准。
- `/api/deferred` 增加按授权状态、终态原因与年龄桶（<1 天、1–7 天、8–30 天、>30 天）聚合。下载页改为四个清晰视图：「已授权等待」「需确认」「已归档/已终止」「已发送」，默认不把历史需复核冒充正在运行的任务。
- 新增 `scope=work_code` 作品级授权：只有用户在预览中明确选择「按番号等待活跃版本并发送」后才成立。授权快照保存规范化 `code_key`、规则版本、允许的启用来源范围、1–10 GiB 体积策略、最低做种、有效期、qB 目标（保存路径与分类）、授权时间与操作者；UI 明确提示后台可能在同番号的不同来源/不同 infohash 间选择当前最优活跃版本，并展示候选列表、预计选择、排除原因与授权数量。
- 批量预览与批量确认：`POST /api/deferred/work/preview` 与 `/confirm`，单次最多 50 条；确认必须携带成功预览的 token，并在确认时重新计算候选，hash、来源或证据版本变化即拒绝；未预览成功、番号缺失、证据冲突或无合格候选的条目不能混入授权；逐条返回结果，部分失败不回滚成功项。`POST /api/deferred/archive`、`/restore`、`/reconcile` 提供批量软归档、恢复与只读归并（qB 已存在、同番号已有成功/进行中授权、记录不可解析分别标记并保留审计链）。
- 作品级授权 worker 只查本地库，按 `code_key` 聚合同番号启用来源关系并按 infohash 去重，跨任务 singleflight 且有预算地探测；每轮最多处理 50 个到期授权、最多提交 2 个，失败指数退避加 jitter。发送前再次校验授权未过期、番号未变、选中 hash 仍属于授权来源范围、证据版本有效、qB 目标未变、tracker 证据新鲜、没有未确认发送记录；`may_have_submitted` 不盲目重试。继续保持 qB 白名单：只读查询 + 用户授权下的一次 add，不暂停、不限速、不删除、不改 qB 任务。
- 软归档策略：`review_required` 默认 30 天未处理自动软归档，可配置、可恢复；已归档/终态记录至少保留 90 天。本轮只实现软归档，不对生产数据执行物理 DELETE。

### Rust R1a 只读 tracker 解析 shadow
- 新增 `rust/suk-scrape` 只读 crate（bencode/tracker scrape 解析，`unsafe_code = "forbid"`），与 Python `backend/app/peers.py::parse_scrape` 使用共享 fixture 做契约对照；对输入大小（上限 1 MiB）、嵌套深度（32）、整数范围、重复 key、非 20 字节 infohash 等异常输入 fail closed。
- 新增 `backend/app/rust_scrape.py` 同字节 shadow 桥接：只复用 Python 已获取的 tracker 响应做双解析，默认关闭（`rust.scrape_shadow=false`）；Rust 二进制缺失、超时、崩溃或结果不一致时 Python 路径照常工作；只记录一致率、解析失败率、耗时与 hash 脱敏短标识计数，不写数据库、不影响候选排序、不参与 qB 发送。

## 修复

- 修复 `POST /api/translate/run` 只调用旧全局 `enqueue_all()`、未触发逐来源 `source_translations` 全库回填的问题；设置页「立即翻译全部」现与逐来源全启用范围回填一致。
- 修复 `POST /api/torrents/{infohash}/translate` 翻译 `torrents.title`、没有来源上下文的问题。
- 修复 `TorrentCard` 在 `recOtherHash` 分支优先使用 `work_title/rec.title`、绕过 `title_zh` 导致推荐版本卡片显示原文的问题；推荐版本现携带与其来源证据一致的中文标题。
- 修复翻译触发器中标题更新后 `stale` 被误映射为 `pending` 的问题；`_source_translation_status` 保留 `stale` 状态。
- 修复 `waiting` 同时容纳「已授权等待」与「旧记录需复核」造成统计混在一起的问题：生命周期拆分后 `waiting` 只统计真正已授权等待，旧记录进入 `review_required`。
- 修复路线图版本漂移：`docs/RUST-ROADMAP.md` 的 R0 基线版本由误写的 v2026-12-22a 更正为 v2026-12-21b。

## 性能与维护

- 同一 37k 合成基准（`/tmp/suk-bench-v17l/fixture-37000.db`，33,715 torrents/source_items，3 来源，TestClient HTTP，20 次采样、3 次预热，基线 `1876959`）：`/api/feed?limit=50` p95 526.77ms → 537.26ms（+2.0%）；`/api/translate` p95 21.19ms → 21.39ms（+0.9%，15 秒缓存）；`/api/deferred?status=waiting` p95 3.73ms → 3.51ms（-5.9%）；`/api/watchlist?limit=50` p95 4.85ms → 3.55ms（-26.8%）；`/api/sources/health` p95 92.61ms → 107.30ms（+15.9%）。health 回归来自诊断接口始终附带翻译覆盖统计，已改为每来源单次 GROUP BY 预取并保留结果；仍高于 10% 预算，如实记录。
- 回扫按来源公平分配配额（每轮最多 200 条），使用可索引的 `tr_status/tr_next_at` 状态做有界批量查询；429 不消耗条目重试次数，非限流失败指数退避加 jitter，5 次后记 `giveup`。供应商关闭时零外发。
- Rust 发布二进制 499,112 字节；本机 Python/Rust 单次解析基准（Python 进程内 p50 0.0053ms / p95 0.0075ms，Rust 子进程 p50 0.5113ms / p95 1.0845ms，Rust 子进程 maxrss 31,456KB）显示子进程启动成本远高于解析本身，因此 shadow 默认关闭且不进入生产默认路径。Dockerfile 不复制 Rust 二进制，镜像体积增量 0 字节；未取得生产 shadow 对照数据。
- 本地验证：后端 667 passed；前端 22 个文件 145 passed，`tsc --noEmit` 与 `pnpm build` 通过；Rust `cargo fmt --check`、`cargo clippy --all-targets --all-features -- -D warnings` 通过，`cargo test --locked` 通过（suk-core 8 + suk-scrape 5）；`scripts/migration_matrix.py` 通过（errors []）。
- CI 继续包含 backend、frontend、Rust 三个 job；`release.yml` 以完整 CI 为前置，任一失败阻止镜像与 Release。

## 配置或迁移

### 数据库（幂等迁移）
- `source_items` 新增列 `tr_status`、`tr_src_hash`、`tr_attempts`、`tr_next_at`、`tr_updated_at`，新增索引 `idx_si_translation(source_id, tr_status, tr_next_at, first_at, infohash)`，新增插入触发器 `source_items_tr_ai` 与标题更新触发器 `source_items_tr_au`；旧行保留原文，由后台 worker 逐步回填。
- `deferred_downloads` 新增 `lifecycle_state`、`scope` 与作品级授权快照列（`auth_code_key/auth_rule_version/auth_sources_json/auth_size_min/auth_size_max/auth_min_seeders/auth_expires_at/auth_operator/archived_at/archive_reason/terminal_reason/last_reconcile_at/last_reconcile_reason/selected_hash/selected_source_id/selected_rev/preview_token`）。
- 迁移把旧 `waiting` 中非授权记录置 `review_required`，不发送、不授权、不删除；`status` 字段与新增生命周期字段双写兼容，旧客户端不会把未知状态当作授权等待。
- 预检将记录迁移前后各状态数量并验证总数守恒；无外部翻译调用。

### 配置
- 新增 `rust.scrape_shadow`（默认 false，只影响同字节双解析对照，不影响生产结果）。
- 全局「种子库中文标题」策略默认中文优先；来源级可显式保留原文。已有来源的迁移只更新配置字段，不调用外部翻译服务。
- 沿用现有翻译供应商配置、限流与脱敏规则；未新增第三方服务，未调整采集源抓取间隔、并发或同站闸门。

## 验证与镜像

- 代码提交：97bfb16d3fbce9ed86ab374fbb518d438d94780c
- CI：https://github.com/DaDaDa12138/suk-tor/actions/runs/50837694048 （success）
- Release workflow：https://github.com/DaDaDa12138/suk-tor/actions/runs/50838069750 （success）
- GitHub Release：https://github.com/DaDaDa12138/suk-tor/releases/tag/v2026-12-21c （2026-12-21T15:50:13Z）
- 镜像 digest：`sha256:e0dfacc4ed78308ef1aa5943534430653ad56d71cc21fb7abc6428f55e3620aa`（index）；linux/amd64 manifest `sha256:2c3921e58e3aa8cd0dc670f638e80ac6173ebbc3ee090c389b630492f74b5740`

### 部署前隔离预检
- 在生产 SQLite 备份副本上以 `--network none`、`SUK_WORKERS=0` 启动候选镜像；日志确认 background workers disabled。
- `PRAGMA integrity_check` 通过；torrents 49518、smart_operations 126、code_ratings 16214、source_rounds 550、detail_pending 3、sources 11、source_items 62803、source_translations 0。
- 迁移后 deferred 状态：review_required 94、sent 63、expired 10，生命周期全部为 exact_hash；11 个启用来源均为 zh / explicit / config version 1；source_translations 全量 pending 62803。预检过程没有 qB add，没有替用户确认授权。

### 生产部署与只读验证
- `scripts/upgrade.sh 2026-12-21c` 成功；`.suk-image=2026-12-21c`，`.suk-previous=2026-12-21b`，容器 healthy，运行镜像 ID `sha256:ed9d53e9701d45ead52773eadeff33244132c33a1ec85cea1183a8cde3221c86`。
- 部署快照：`/api/health` ok=true，db total 49518 / with_cover 42291；未认证访问 feed/sources/deferred/downloads 均为 401；认证账号 nick。
- 只读 API：feed total 24883；sources 11 enabled / 11 healthy / 10 normal / 1 attention（source 9 `detail_structure_unknown` 2）；deferred total 167（review_required 94、authorized_waiting 0、sent 63、expired 10、due 0）；downloads readonly 17；smart operations 126；translate total 38195、coverage 1.5%。
- 后台自然运行后：translate total 38378、coverage 14.3%、queue 897、worker runs 564 / done 4842 / failed 0；随后 11 个来源因共享 JavDB 闸门显示 rate_limited，coverage scanned 727 / attempted 97 / persisted 95 / deferred 183、plan actionable 180。没有执行任何生产发送、确认、重试或评分写入。
- 截图：生产 25 张（桌面 1440x900 8 张、手机 393x659 8 张、宽度 1024x768 / 834x1194 / 320x700 9 张）；合成预览 20 张（均带「合成数据 · SYNTHETIC PREVIEW」标记）；合计 45 张，敏感字段以 CSS blur 遮蔽。

## 已知限制
- Rust R1a 仅完成只读解析器、共享 fixture 与默认关闭的 shadow 桥接；未取得生产 shadow 运行证据，不声称 R1 已完成。Rust 不发送 qB、不写数据库、不接管候补状态机。
- 翻译覆盖取决于现有翻译供应商是否配置与可用；未配置或限流时标题保留原文并如实显示 pending/failed/giveup，不会显示为已完成。
- 生产已有的 `review_required` 记录不会被自动转成 `work_code` 授权；必须由用户在预览后确认。部署后只读核验，不替用户点击确认、不触发真实 qB add。
- health p95 在合成 37k 基准上上升 15.9%，超过 10% 预算；已做批量统计优化并保留实测数据，后续可继续减少诊断接口的翻译覆盖查询成本。
- 基准为合成 37k 库而非生产真实负载；Rust 单次解析基准包含子进程启动成本，不代表长期常驻进程性能。
