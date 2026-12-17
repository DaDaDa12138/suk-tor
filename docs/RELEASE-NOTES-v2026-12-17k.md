# Suk v2026-12-17k 发布说明

发布标签：`v2026-12-17k`（镜像 `nick404/suk:2026-12-17k` / `latest`）。本版本是 `v2026-12-17j` 的热修复版：`v2026-12-17j` 在旧库上启动时先执行了引用新列 `selected_infohash` 的索引语句，再执行逐列迁移，导致 `sqlite3.OperationalError: no such column: selected_infohash`，生产升级未通过健康检查；`v2026-12-17k` 把该索引移出初始 schema，只在 `_migrate` 补列完成后创建，并补了旧库迁移回归测试。`v2026-12-17j` 已发布标签不覆盖，标记为有缺陷、由本版本替代。

## 新增

- **智能发送操作账本与恢复**：`smart_operations` 记录准备、探测、提交前、提交中、结束/未确认阶段，保存实际选中版本、来源证据、范围、候选摘要、目标配置指纹与检查/结束时间。发送前必须先落盘选中版本与目标指纹，写不进去就不提交；提交后本地台账失败只标 `uncertain`，不会降级成 failed。
- **只读发送历史**：`GET /api/downloads/smart/operations`（分页、状态筛选、番号搜索）、`GET /api/downloads/smart/operations/{request_id}`（仅本人）与 `POST /api/downloads/smart/operations/{request_id}/verify`。下载页新增「发送记录」独立入口，展示作品/实际选中版本、清晰度/体积/做种、来源、探测时间、最近检查与原因；可展开候选计数/未知/截断与证据。只有确认记录的选中 hash 才提供「查看 qB 任务」；未确认记录只提供只读「核对 qB」；未提交记录可回种子库重新选择；旧记录没有选中 hash 时明确说明，不借用列表代表 hash。不提供批量重发或远端控制。
- **未确认保护**：同番号或同 hash 存在 `in_progress` / `uncertain` 操作时，智能下载、手动发送和候补自动发送都会先被阻止并指向发送历史，避免重复提交。
- **JavDB 待复检分类与对账**：`detail_need_decision` 把待复检行分为首次、信号变化、到期、尝试未完成、未知、已覆盖待清理、冷却中；只有需要复检的行进入调度，已成功且未到期的覆盖行在有界对账中删除。统计新增 `pending_first/changed/due/incomplete/unknown/redundant/cooldown/actionable/reconciled`、等待时长分桶、`plan_fresh/plan_pending/plan_due`、`detail_committed/outqueued/missing`。小预算按自然轮次轮转三类池，成功/失败/冷却均不丢待办。
- **采集源状态紧凑版**：首屏区分「采集可用性」与「详情待复检积压（实时）」，显示真实待复检、可排期、冷却、最早等待与分类；未知显示「尚无记录」而非 0；支持「全部 / 有待复检 / 需关注」筛选，按源对齐名称、状态、上次成功、下次计划、积压/可排期/最早等待，最近 5 轮与计划分类折叠展示，技术统计折叠。保留安全单源检查闸门、失败保留数据与 30 秒可见时刷新。
- **下载工作台紧凑化**：下载页明确三个入口「qB 实时任务（只读）」「Suk 待发送」「发送记录」，计数来自各自真实数据；移动端搜索/排序/筛选默认折叠，首屏可见第一条任务或真实空状态，底部导航保留安全区；暂停任务使用中性状态色。
- **版本弹窗与卡片**：「已核验 N / 候选 M」使用真实已核验数量而不是候选池大小；本次服务端选中版本显示清晰度/体积/实测做种/来源/证据与发送状态；未选出候选时不再渲染空的选择行。

## 修复

- **旧库升级启动失败（v2026-12-17k）**：从 schema 移除 `idx_smart_operations_unresolved` 的提前创建，改由 `_migrate` 在补齐 `smart_operations` 新列之后创建；新增回归测试模拟旧 10 列 `smart_operations` 表并调用 `init_db`，确认列补齐、索引创建、旧行保留。已用生产恢复点副本（217 MB，6 条旧操作记录）验证迁移成功。
- 智能下载范围令牌补上 `sort` 与 `hide_before`（`SCOPE_VERSION=2`），令牌绑定实际排序与时间锚点；旧令牌按版本不匹配拒绝。
- 探测缓存加 TTL 清理与 256 条上限；按事件循环隔离的弱引用锁，避免无界增长；`parse_scrape` 缺少 `complete`、负数或非法计数的条目视为未知，不再把缺失当成 0 做种。
- `javdb_commit_success` 不再吞异常，版本/来源关系/详情状态在同一 `db.atomic()` 中提交或回滚；缓存命中的成功也会补建 `detail_state`，并清理对应 `detail_pending`。
- 采集源状态不再把「本轮已尝试」误当「真实待复检」；已覆盖行、冷却行、尝试未完成行分开统计，避免积压虚高或永久卡住。
- 修复旧发送记录在发送历史中显示空选择字段的问题；qB 返回「已存在」时先按精确 hash 回查，确认存在才算已存在，否则保持未确认。

## 性能与维护

- 读路径 SQL 次数保持有界：列表查询 2 条 SQL（计数 + 行），发送历史分页 4 条，健康快照约 23 条（多源聚合）。
- 轻量基准（本机合成环境，非生产）：22,055 行旧合成库副本 129.6 MB，SQLite 3.46.1，直接调用函数不含 HTTP/鉴权，5 次预热 + 25 次采样，48 条/页：
  - 默认：p50 675.09 ms / p95 5975.83 ms / 中位 2 条 SQL
  - 优选：p50 397.75 ms / p95 416.16 ms / 2 条 SQL
  - 来源优选：p50 263.26 ms / p95 274.83 ms / 2 条 SQL
  - 近 30 天：p50 451.95 ms / p95 5650.69 ms / 2 条 SQL
  - 全部版本：p50 517.93 ms / p95 3772.66 ms / 2 条 SQL
  - 健康快照：p50 17.57 ms / p95 18.07 ms / 23 条 SQL
  - 发送记录第 1/2 页（20 条）：p50 2.18/2.11 ms，p95 2.23/2.17 ms，各 4 条 SQL
  - 说明：默认/时间范围/版本查询的 p95 有明显长尾（磁盘页缓存与扫描路径相关），本轮只做轻量测量，未做昂贵重构；来源优选前把副本中 `source_items.size_bytes` 从 `torrents` 回填（仅基准副本，不影响仓库/生产）。
- 操作记录保留：已结束且超过 30 天的记录按上限清理（保留最近 500 条），`in_progress` / `uncertain` 永不清理；清理在新建操作时尽力执行。
- 新增 `test_round_j.py` 后端测试与 `SendHistory.test.tsx` 前端测试；后端 **520 通过**（含迁移回归），前端 **108 通过**，tsc 与生产构建通过。

## 配置或迁移

- 自动迁移 `smart_operations`：新增 `stage`、`selected_json`、`selected_infohash`、`selected_source_id`、`evidence_rev`、`target_json`、`config_fp`、`scope_json`、`summary_json`、`policy_version`、`check_at`、`resolved_at`、`last_error` 列与未确认索引；旧行保留，默认值/空值兼容。索引在补列后创建，避免旧库启动失败。
- 无新配置项、无新环境变量；旧 `detail_pending` / `detail_state` / `source_rounds` 结构不变，只调整统计与调度语义。`source_health` 新增 `coverage.plan` 字段，前端兼容缺失。
- 回滚：数据库只增列，旧版本镜像可继续读取旧列；升级前按流程创建 SQLite 恢复点。未确认操作不因回滚/清理被删除。
- 空状态说明：生产首次上线时发送记录可为 0 条（旧轮次没有操作账本），界面显示真实空状态，不伪造历史。

## 验证与镜像

- 后端：`pytest -q backend/tests` → **520 passed**；前端：`tsc --noEmit` 通过、`vitest run` → **108 passed**；`pnpm build` 通过。
- 生产恢复点副本迁移验证：`SUK_DATA_DIR=/tmp/suk-prod-17k db.init_db()` 0.18 s 成功，`smart_operations` 23 列、未确认索引存在、旧 6 条记录保留。
- CI：[50062784215](https://github.com/DaDaDa12138/suk-tor/actions/runs/50062784215)（frontend/backend 均成功）
- Release workflow：[50063086835](https://github.com/DaDaDa12138/suk-tor/actions/runs/50063086835)（成功，tag 指向 `87599f7`）
- GitHub Release：[v2026-12-17k](https://github.com/DaDaDa12138/suk-tor/releases/tag/v2026-12-17k)（2026-12-17T13:24:32Z 发布）
- 镜像 digest：`sha256:b02b9cddb814fa01aafdd0cc71fffb36363497c779cce0f8854e90bcfc0fb894`（linux/amd64 manifest `sha256:b8b6ea0b0d3cc248f39f877d879b4d096877bfa0f4eec1b090240bba8803d635`）
- 生产部署与只读验证（2026-12-17，108.62.161.95）：`.suk-image=2026-12-17k`、`.suk-previous=2026-12-17i`，容器 `healthy`，运行镜像 ID `sha256:0701ccf3b36d6ba6618565bd1c36c265da475d7ea627d70c3addf81b9b3c5b15`；`/api/health` 返回 `ok=true`（数据库 37,176 条、有封面 30,442 条）。未登录访问 `/api/sources/health`、`/api/downloads/smart/operations`、`/api/feed` 均返回 401。使用临时只读管理员会话验证：`/api/feed?limit=1`、`/api/sources/health`、`/api/downloads/smart/operations?limit=20`、`/api/deferred`、`/api/downloads` 全部 200。
- 生产数据快照：采集源 11 个全部启用且健康（`ok=2`、`ok_empty=9`），无失败/限流/禁用；轮次汇总扫描 799、尝试 41、持久化 42；实时待复检 820 条（8 个来源，其中可排期 0、已覆盖待清理 820、冷却 0）。发送记录 6 条；候补等待 94（需复核 94）、已送入 62、已过期 10、到期待复检 0，后台轮询存活；只读下载任务 39 个。
- 生产截图（Playwright，标题/番号/封面/任务名已遮罩；采集源页无敏感数据）：桌面端 7 张（种子库、采集源状态、采集源状态展开轮次、qB 实时任务、发送记录、Suk 待发送、版本弹窗）；移动端 9 张（种子库、采集源状态、展开轮次、最近轮次 1/2、qB 实时任务、发送记录、Suk 待发送、版本弹窗），共 16 张，归档于 `audit-2026-12-17k` 交付目录。
