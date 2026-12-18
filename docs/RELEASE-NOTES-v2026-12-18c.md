# Suk v2026-12-18c 发布说明

发布标签：`v2026-12-18c`（镜像 `nick404/suk:2026-12-18c` / `latest`）。本版修复智能发送在**同体积候选跨批补测**、**最大候选确认口径**与**提交结果不可判定**上的缺口：候选读取改为按体积排序的有界读取，探测按体积分层续批，持久化提交去向，只有可证未调用 `torrents/add` 时才允许重新发起；同时压缩移动端卡片与版本弹窗。

## 新增

- **同体积跨批补测**：探测按体积分层进行，每批最多 24 个独立 hash、总预算 48。若当前已实测出达标候选，只继续探测体积不小于当前最佳体积的未测候选；否则继续探测未测候选。30 个同体积候选中前 24 个做种低、第 25 个达标时，会续批并选中第 25 个，不再停在「有限比较」。
- **最大确认与有限比较口径**：`maximum_confirmed=true` 仅在候选范围未截断、且没有未测的更大或同体积候选时成立；存在未测更大/同体积候选或范围被截断时 `limited_comparison=true`。24 个体积最大的候选全部实测、另有 100 个更小候选未测时，结论是「已确认最大候选」，不是「有限比较」。
- **持久化提交去向**：`smart_operations.submit_disposition` 记录 `not_attempted`（可证尚未调用 add）、`confirmed_not_sent`（提交前失败/已结算未发送）、`may_have_submitted`（提交阶段超时或不确定）、`confirmed_present`（已发送或 qB 已存在）；接口与发送记录返回该字段。
- **安全重试入口**：卡片按去向决定按钮：未提交/未尝试显示「重新核验 / 重试发送」；可能已提交只显示「查看发送记录」，不提供重试；已发送/已存在显示「查看任务」。旧记录缺少去向时保持空值，不推断为未提交。
- **移动端紧凑卡片**：360/375/393/430 宽度两列、320 单列无横向溢出；393/430 首屏可完整看到两张封面与两个卡片按钮（底部导航之上）。封面使用 1:1 `object-fit: contain` 画框，标签移到封面外。结果行两行内展示，详情可展开。
- **版本弹窗标签单行**：`符合 n / 全部 n / 未入选 n` 在 360/393/430 单行显示，320 可横向滚动且页面不溢出。
- **测试**：新增 `backend/tests/test_round_o.py`（8 项），覆盖 30 同体积跨批、24 大 + 100 小、60 同体积、全低于阈值、阈值/体积边界、多来源同 hash、5000 行候选读取与 EXPLAIN、提交去向矩阵、旧账本空值兼容；前端补充 `smart.test.ts` 与 `FeedPage.test.tsx`。

## 修复

- **60 个同体积候选只测 48 个就停**：v2026-12-18b 在已测候选全部低于阈值时不会继续补测同体积候选；本版分层续批最多到总预算 48，并准确返回 `probed=48 / unprobed=12 / unverified_equal=12 / limited_comparison=true`。
- **未知提交状态无法区分「未调用 add」与「可能已提交」**：v2026-12-18b 的 `unknown` 一律显示重试，存在重复提交风险；本版只对 `not_attempted` / `confirmed_not_sent` 放开重试，`may_have_submitted` 只读核对。
- **候选读取 100000 行**：智能发送候选读取从 100000 行改为按可信体积降序取前 `CANDIDATE_READ_MAX=2000` 行（候选专用 SQL，返回总数与截断标记），避免大库上为找最大候选扫描全量再排序；5000/10000 行回归测试首行即最大候选。
- **提交前候选范围复核**：`_finalize_smart` 提交前重新读取候选并比较快照（infohash/来源/体积/证据版本）与截断标记；核验期间候选范围变化返回 `evidence_changed`，不调用 `add`。
- **卡片结果行重复状态头**：卡片曾显示「已发送 已发送 · 8.0 GiB…」，现紧凑行不再重复状态词，完整状态只在徽标与详情中。
- **移动端「查看发送记录」被截断**：≤760px 卡片主按钮字号 12px、内边距 8px，393 宽度完整显示；「查看任务」「再次下载」「重试发送」同样保持可读。
- **样式收敛**：移除旧的重复断点与封面缩放规则，统一由 v2026-12-18c 网格与移动端紧凑规则管理。

## 性能与维护

- 37,000 行基准（对比基线 v2026-12-18b，同机同数据）：种子库优选 HTTP p95 475.81→501.67ms（+5.4%）；全部种子 p1 444.28→455.98ms（+2.6%）；全部种子 p2 395.40→402.21ms（+1.7%）；候选专用读取 p95 11.57→8.78ms（-24%）。5000/10000 行候选读取 p95 36.01/67.82ms，均只返回 2000 行、首行为最大候选。
- 说明：v2026-12-18b 发布说明记录的「全部种子 242.26ms」在本机同一份 v18b 代码复测为 444.28ms（环境与数据集不同），因此本版以同机复测的 v18b 为基线；不引用不可复现的历史数字。
- 没有新增后台循环、定时器或并发探测；探测仍串行、单批 24、总预算 48，qB 仍只调用一次 `torrents/add`。
- 本地验证：后端 **573 通过**（45.84s）；前端 19 个文件 **119 通过**；`tsc --noEmit` 与 `pnpm build` 通过。

## 配置或迁移

- 数据库迁移：`smart_operations` 新增列 `submit_disposition TEXT NOT NULL DEFAULT ''`（启动时自动 ALTER，旧记录为空值，不推断历史提交去向）。
- 智能发送策略版本 `OP_POLICY_VERSION=4`；候选读取上限 `CANDIDATE_READ_MAX=2000`；无新环境变量、无新配置键。
- 旧库与 v2026-12-18b 数据可直接沿用；候补授权、来源证据、qB 配置快照与回滚闸门不变。
- 回滚继续走 `scripts/rollback.sh` 与升级前恢复点；本版不改变最低安全版本。

## 验证与镜像

- 代码提交：`6d30bed`（`feat(smart): 分层补测同体积候选、持久化提交去向并压缩移动端卡片`）；CI：https://github.com/DaDaDa12138/suk-tor/actions/runs/50281288291（成功）；Release workflow：https://github.com/DaDaDa12138/suk-tor/actions/runs/50281680835（成功）；GitHub Release：https://github.com/DaDaDa12138/suk-tor/releases/tag/v2026-12-18c（2026-12-18T11:03:17Z）；镜像 digest（index）：`sha256:c2d42668704189569acf73a1f9cf4546ae33a09609acde989a80f53059d9f183`，linux/amd64 manifest：`sha256:11e0b58c76a4a4bb2a37cffb3b1ec6b2c05b51684795a46ca3775133b3a73eb1`。
- 候选镜像预检：升级前在生产独立 SQLite 备份副本（`/opt/suk/preflight-18c/suk.db`）上以 `--network none`、`SUK_WORKERS=0` 启动 `nick404/suk:2026-12-18c`；`/api/health` ok=true、db total 40159、with_cover 33328、pending_cover 0；`PRAGMA integrity_check` ok；`smart_operations` 28 列含 `submit_disposition`，40 条旧记录全部保留且去向为空值。预检容器与副本已清理。
- 生产部署与只读验证：`scripts/upgrade.sh 2026-12-18c` 成功；`.suk-image=2026-12-18c`、`.suk-previous=2026-12-18b`，容器 healthy，镜像 ID `sha256:9bcd96b58590e87de38ecca635fb84d2c4a2bf67f4f793052e36acb9a387b312`。`/api/health` ok=true（db total 40159、with_cover 33328）；未登录访问 `/api/feed`、`/api/sources/health`、`/api/downloads/smart/operations`、`/api/deferred`、`/api/downloads` 均 401。登录后只读接口：feed total 23406；采集源 11 个全部启用且健康、attention 0，coverage 扫描 800 / 尝试 63 / 持久化 63 / 待复检 14；发送记录 total 40（旧记录去向为空）；候补等待 94 / 需复核 94 / 已送入 63 / 已过期 10；下载任务 29 条只读。未执行发送、探测、重试或任何生产写操作；临时会话已清理。
- 截图：生产 16 张（桌面 1440×900 6 张、移动 393×659 8 张、430/320 宽度各 1 张），对标题、番号、封面、hash、证据等敏感字段使用不透明实心遮罩覆盖（`background:#161616` 覆盖层，非模糊），采集源状态无敏感数据故不遮罩；另含本地合成数据截图 31 张（页面均带「合成数据」标识）。全部收进交付物 `screenshots.zip` 与 `manifest.md`，不保留展开目录。
