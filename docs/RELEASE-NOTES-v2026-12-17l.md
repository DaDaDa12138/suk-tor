# Suk v2026-12-17l 发布说明

发布标签：`v2026-12-17l`（镜像 `nick404/suk:2026-12-17l` / `latest`）。本版本集中处理种子库读路径性能与三个可复现缺陷、智能发送在响应丢失/刷新后的恢复与单调状态、旧库迁移矩阵与回滚闸，以及移动端种子库/工作台紧凑化。上一版 `v2026-12-17k` 的发送历史与 JavDB 待复检分类保持兼容，未重做首次设置、请求头令牌或采集缓存上限。

## 新增

- **智能发送恢复（P0-B）**：前端在发出 `POST /api/downloads/smart` 之前先把最小引用（`request_id`、用户、模式、番号、infohash、创建时间）写入本机存储，不保存范围令牌、magnet、标题或任何凭据。响应丢失、页面刷新或重新登录后，用 `GET /api/downloads/smart/operations?request_ids=...`（最多 40 个）只查询自己的请求；服务端没有记录且已超过 5 秒时显示「请求未到达服务器（或记录已过期），未提交种子；可重新发起」，不会把仍在处理中的请求误判为未提交。
- **单调状态与归属保护**：`smart_operations` 新增 `owner_token`、`heartbeat_at`、`target_fp`、`auth_fp`；准备、提交前、提交中、结束四段都带 owner + stage CAS，结束只允许当前 owner 且状态仍为 `in_progress`。心跳超时的 `in_progress` 由原子操作结算为 `uncertain`，`sent` / `already_present` 终止态不会降级。`_finalize_smart` 在提交前再次核对阈值、目标配置、实测做种新鲜度、范围成员、候选证据、未确认冲突、qB 可读性与同番号历史；任何一步不满足都在 qB 写入前终止。
- **权威目标快照**：`_target_identity` 把目标地址/保存路径/分类哈希为 `target_fp`，把凭据哈希为 `auth_fp`，合并为 `config_fp`；提交前与最终闸门均重新计算 `config_fp`，目标变化即中止。只读核对 `verify` 使用发送时的目标身份：地址/路径/分类变化报 `target_changed`，仅凭据轮换报 `credential_changed`；只有精确 hash 在 qB 中存在才能结算未确认记录，查不到不会证明「未发送」。
- **发送历史定位**：`GET /api/downloads/smart/operations` 支持 `request_ids`；发送历史页可按 `request_id` 定位并高亮/滚动到对应记录，未确认记录只提供只读核对，不提供重发。
- **卡片状态动作**：处理中的智能请求按钮变为「查看处理进度」，跳到发送历史的同一请求；未确认（`uncertain`/`unknown`）统一跳发送历史；只有已确认且保存了选中 hash 的记录才提供「查看 qB 任务」。没有选中 hash 的旧记录不会再借用列表代表 hash。
- **迁移矩阵与回滚闸**：新增 `scripts/migration_matrix.py`，从不可变历史标签（空库/重复迁移、`v2026-12-17c`、`v2026-12-17f`、`v2026-12-17i`、`v2026-12-17k`、部分列 `smart_operations`、先列后索引场景）逐一初始化数据库并校验；CI checkout 使用 `fetch-depth: 0` 并执行该脚本。`rollback_gate.py` 禁止回滚到已知有缺陷的 `v2026-12-17j`；目标早于 `v2026-12-17l` 且存在未确认（`in_progress`/`uncertain`）智能发送记录时拒绝回滚，要求先核对或人工复核，不删除未确认记录。

## 修复

- **评分分页游标丢失小数**：评分排序游标原先按整数解析，浮点评分被截断导致分页重复/跳行；现在评分游标保留有限浮点数，日期类游标严格校验整数与类型，游标结构升级为 v3（含固定时间窗口锚点）。
- **无 JavDB 来源时 `source_order` 排序报 500**：`normalize_sort` 在没有 `code_source_id` 时把 `source_order` 回退为 `date`，响应仍返回 `sort_applied` / `sort_fallback`，不再引用未 JOIN 的站点关系。
- **「已排除」与「优选」不是补集**：体积谓词遇到 NULL 体积会产生 NULL，`NOT NULL` 仍为 NULL 导致无体积行在「已排除」中消失；改为 `COALESCE(preferred_expr, 0) = 0`，两边严格互补。
- **最近 N 天窗口漂移**：前端为每个筛选签名固定一个 `window_anchor`，列表分页、范围令牌和智能发送校验共用同一切点；后端从游标取锚点，锚点变化时拒绝旧游标，避免翻页过程中窗口滑动造成重复/漏行。
- **首屏加载失败误报空列表**：种子库首次加载失败时显示「加载失败：…」与「重试」，不再显示「没有匹配的种子」；已有数据时的加载更多错误保持原样。
- **采集源待复检口径**：JavDB 待复检统计新增 `pending_total_rows`、`pending_scanned`、`pending_truncated`、`pending_complete`、`pending_physical_oldest_at`、`pending_redundant_oldest_at`；超过 5000 行时明确标记扫描前缀不完整，最早等待只按已扫描前缀给出，不再把截断前的数据当全量。调度查询在 SQL 里排除冷却行与未知前缀阻塞行后再 `LIMIT 2000`，避免无谓占满预算。
- **移动端工作台**：Suk 待发送移除与下载页状态栏重复的元信息，错误时只保留「当前显示上次成功数据」；移动端首屏可见第一条记录；发送历史搜索框/筛选框自适应宽度；「发送记录」标签在计数未取回时不再永久显示省略号。

## 性能与维护

- **窄投影查询覆盖所有慢路径**：窗口子查询只带 rowid、排序键、站点/评分列与折叠窗口，折完再 JOIN 回 `torrents` 取展示字段，避免把 `payload` / `description` 等大字段搬进临时 B 树；默认、来源、`all_versions` 等视图共用。
- **基准（合成库副本，SQLite，48 条/页，5 次预热 + 30 次采样，直接函数调用与 HTTP 形态分别计时）**：

| 视图（37k 行副本） | 基线 SQL p50/p95 | 候选 SQL p50/p95 | 基线 HTTP p50/p95 | 候选 HTTP p50/p95 |
| --- | --- | --- | --- | --- |
| 默认 | 656.51 / 685.30 ms | 267.79 / 280.72 ms | 758.43 / 828.57 ms | 383.27 / 416.13 ms |
| 近 30 天 | 639.69 / 772.65 ms | 271.26 / 301.29 ms | 734.72 / 820.73 ms | 389.49 / 404.96 ms |
| 全部版本 | 417.40 / 449.59 ms | 200.27 / 228.35 ms | 432.19 / 511.14 ms | 233.33 / 263.56 ms |
| 优选 | 602.70 / 695.76 ms | 347.78 / 370.71 ms | 675.60 / 782.33 ms | 461.41 / 493.16 ms |
| 来源优选 | 395.63 / 532.42 ms | 409.27 / 477.02 ms | 426.34 / 451.94 ms | 450.56 / 491.84 ms |
| 评分 | 82.68 / 89.74 ms | 84.27 / 89.83 ms | 161.99 / 179.35 ms | 183.54 / 192.75 ms |

  默认、近 30 天、全部版本的 p95 降幅均超过 40%；来源优选与评分基本持平（p50 略慢），这两条路径本轮未做额外优化。22k 行副本结果见交付目录审计报告。
- **测试**：新增 `test_round_l.py`（评分浮点分页、`source_order` 回退、优选/已排除补集、范围过滤、时间锚点）、`test_round_m.py`（提交前可见性、`request_ids` 定位、结束落盘失败转 `uncertain` 且只读核对可结算、状态 CAS 单调、目标变更与凭据轮换区分、手动添加最终目标闸门）、`test_rollback_gate.py` 与 `test_source_health.py` 扩展。后端 **536 通过**，前端 19 个文件 **109 通过**，`tsc --noEmit` 与 `pnpm build` 通过。

## 配置或迁移

- 自动迁移 `smart_operations`：新增 `owner_token`（默认空串）、`heartbeat_at`、`target_fp`、`auth_fp`；旧行保留，空值按旧记录语义处理。无需手工 SQL，无新环境变量。
- 旧库升级前按流程创建 SQLite 恢复点；候选镜像会在独立的生产库副本（`SUK_WORKERS=0`、隔离网络、不连 qB/采集源）上做预检后再升级生产。
- 回滚：`scripts/rollback.sh` 内置新版闸门；`v2026-12-17j` 禁止作为回滚目标；存在未确认智能发送记录时禁止回滚到 `v2026-12-17l` 之前，且不得通过清库或删除未确认记录绕过。回滚前先创建恢复点。

## 验证与镜像

- 后端：`pytest -q backend/tests` → **536 passed**；前端：`tsc --noEmit` 通过、`vitest run` → **109 passed**；`pnpm build` 通过。
- 迁移矩阵：`python scripts/migration_matrix.py` 全部用例 `ok=true`（空库+重复迁移、v17c/f/i/k、部分列 `smart_operations`、先列后索引）。
- 候选镜像预检（升级前在生产库独立副本上执行）：副本 `/tmp/suk-preflight-17l/suk.db`（221M，SQLite backup + `secret.key` 复制），容器 `suk-preflight-17l` 使用 `--network none`、`SUK_WORKERS=0`、`SUK_DATA_DIR=/data`；启动日志为 `background workers disabled (SUK_WORKERS=0)`。`/api/health` 返回 `ok=true`（`db.total=37804`、`db.with_cover=31042`）；`smart_operations` 为 27 列（含 `owner_token`、`heartbeat_at`、`target_fp`、`auth_fp`），26 条旧记录保留（`no_eligible` 13、`no_live` 1、`sent` 10、`unknown` 2）；`PRAGMA integrity_check` 为 `ok`。预检后已删除临时容器与目录。
- CI：[50101547500](https://github.com/DaDaDa12138/suk-tor/actions/runs/50101547500)（成功）；Release workflow：[50101930415](https://github.com/DaDaDa12138/suk-tor/actions/runs/50101930415)（成功）；GitHub Release：[v2026-12-17l](https://github.com/DaDaDa12138/suk-tor/releases/tag/v2026-12-17l)；镜像 digest：index `sha256:810df177aff00530fb378bc1aba4c249d2ccbe00b0d8e60126d0e562852d678c`，linux/amd64 manifest `sha256:6edbe3370a01f94fb6b35d81960b3502245289f86162f5c0cc75534106c3f0fa`。
- 生产部署与只读验证：升级前在生产创建恢复点 `/opt/suk/restore-points/suk-pre-2026-12-17l.db`（221M，`integrity_check=ok`，`torrents=37804`、`smart_operations=26`）；执行 `scripts/upgrade.sh 2026-12-17l` 成功。升级后 `.suk-image=2026-12-17l`、`.suk-previous=2026-12-17k`，容器运行且健康，镜像 ID `sha256:3a43c81e6b79796fe42a465058a41fb9aa9d2ad0b56bad1b40c16fe56c4eb145`。`/api/health` 返回 `ok=true`（`db.total=37805`、`db.with_cover=31043`、feed `item_count=66`）。使用临时管理员会话只读核验：`/api/feed`、`/api/sources/health`、`/api/downloads/smart/operations`、`/api/deferred`、`/api/downloads` 均 200；未认证访问上述接口均 401。采集源 11 个、启用 11、健康 11、需关注 0（`ok=1`、`ok_empty=10`），worker 存活（`tick_age≈4.2s`），当前待复检 0；智能发送记录 26 条（`sent` 9、`no_eligible` 8、`unknown` 2、`no_live` 1）；候补 `waiting` 94、`review` 94、`sent` 62、`expired` 10、`due` 0；qB 实时任务 44 条、只读。未在生产执行发送、重试、探测或删除数据。
- 生产截图（临时管理员会话，敏感字段模糊）与本地合成截图归档于 `audit-2026-12-17l`。
- 生产截图与本地合成截图归档于 `audit-2026-12-17l`。

## 已知限制

- 性能基准使用本机合成库副本，非生产数据；来源优选与评分排序的 p50 未改善，默认/时间/版本视图的收益来自窄投影，不能外推到所有查询形状。
- 迁移矩阵覆盖仓库内历史标签，不覆盖未打标签的私有分支；真实生产升级仍以恢复点副本预检为准。
- 智能发送恢复只能查到服务端账本里存在的请求；服务端完全没有收到（未到达账本）的请求显示为「未到达服务器/记录已过期，可重新发起」，不会自动重发。
- 只读核对只能证明「qB 中存在」，不能证明「qB 中不存在」；查不到时保持原状态并提示人工确认。
- 采集源待复检统计在超过 5000 行前缀时标记不完整，最早等待时间仅代表已扫描前缀；本轮未提高采集强度或清理任何积压数据。
