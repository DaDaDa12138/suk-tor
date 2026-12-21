# v2026-12-21a 发布说明

- 版本：v2026-12-21a
- 日期：2026-12-21（Asia/Shanghai）
- 代码提交：`629fbc5`（`feat(collect): 采集失败证据与来源诊断工作台`）+ `afb429e`（`fix(ui): 移动端诊断深链直接打开来源详情`）
- 文档提交：本次 `docs(release)` 提交（记录部署与验证；SHA 见 GitHub 提交历史）
- 标签：v2026-12-21a -> `afb429eec9685837a61ab9b37b2b53fe66613251`
- 生产状态：已部署 `2026-12-21a`（上一版本 `2026-12-20a`），容器健康；只读验证通过

## 新增

- **结构化采集原因与阶段**：新增 `backend/app/collect_reasons.py`，统一 `rate_limited/auth_fail/detail_permission_denied/timeout/network_error/list_layout/identity_mismatch/parse_error/detail_structure_unknown/detail_partial/persist_failed/unknown_result` 12 类原因与 `list/detail/metadata-rating/persist` 4 个阶段；轮次 `stats` 白名单写入 `outcome/stop_reason/stop_stage/reasons`，不新增数据库列。
- **只读轮次 API**：新增 `GET /api/sources/health/rounds?source_id=&limit=&offset=` 与 `GET /api/sources/health/rounds/{round_id}?source_id=`，只返回时间、ok、outcome、原因/阶段与白名单数字计数；未知来源或轮次与来源不匹配返回 404。`/api/sources/health` 增加最新轮次 id、证据质量 `recorded/missing/not_applicable`、同站闸门与下次允许时间。
- **采集源诊断工作台**：种子库「采集源状态」重做为平板优先的主从布局（1024×768 约 30/70、834×1194 两栏、≤699 列表→详情→返回）。支持异常优先排序、搜索与筛选（全部/需关注/有待复检/正常/已禁用）、单源当前结果/阶段/原因/建议下一步、最近轮次列表与「更早一轮/更新一轮/返回最新」、历史轮次证据缺失提示、实时待复检积压单独标注、原始技术统计折叠；保留「查看新增/编辑来源/立即检查」入口，立即检查仍受既有退避与同站闸门约束。
- **设置页诊断深链**：设置 → 来源管理每个来源新增「查看诊断」，通过 `/?source_health=<id>` 直接打开同一来源的采集源状态；工作台内「编辑来源」跳回设置来源管理，关闭时清理 URL 参数。
- **只读且低负载刷新**：轮询仅在页面可见时进行（运行中 2 秒、其它 30 秒），刷新不重置用户选中的历史轮次；请求失败保留上次成功数据与时间戳；历史轮次被清理时明确提示并回到最新轮次。

## 修复

- **列表 429/401/403 未计数也未停止**：JavDB 列表请求在发起前计数，限流、拒绝访问与权限异常都记入 `http_requests/lists_failed` 与结构化原因，并写入同站闸门；不再出现列表失败但轮次显示成功或继续请求后续来源。
- **详情权限页误判与继续请求**：权限提示只在登录表单带动作/提交按钮、明确权限/登录短语或短文本/标题区域出现时判定；详情页出现限流、登录或权限提示后立即停止本轮剩余详情，不再用同一轮继续请求。
- **同站限制可被其它入口绕过**：`refresh_source`、`refresh_all`、`retry_block_reason`、评分回填与元数据回填共用 `collect.site_gates` 闸门；冷却期间后台跳过该站、手动重试返回剩余时间，不会从设置页或评分/元数据路径重新发起请求。
- **轮次计数不守恒**：JavDB 详情轮次满足「计划 = 已尝试 + 缓存命中 + 未尝试」与「已尝试 = 已确认（成功 + 合法空）+ 失败」；全部失败且未确认任何版本时按 blocked 记账并提示主要原因，部分失败保留已成功版本并记 partial，不再把只尝试 1/40 的权限失败显示成成功或部分成功。
- **旧轮次缺少证据**：旧轮次没有结构化原因时标记 `evidence_quality=missing`，界面显示「该轮未记录结构化原因」，不推断、不补造原因；新轮次写入证据后自动变为 recorded。
- **错误脱敏**：健康面板与轮次 API 只暴露白名单计数与脱敏后的错误摘要，不返回 URL、Cookie、请求头、代理订阅或异常堆栈；错误建议区分限流、权限、网络与解析问题。

## 性能与维护

- **本地 45k 合成结构读路径对照**（同一 SQLite、TestClient HTTP、25 次样本、预热 3 次，仅代表本机合成基准）：
  - `/api/sources/health` p50 89.77→90.49ms，p95 93.19→101.69ms（+9.1%，在约 10% 回归预算内）；
  - `/api/feed?limit=50` p50 433.00→431.95ms，p95 441.04→440.62ms（-0.1%）；
  - 新增 `/api/sources/health/rounds` p50 2.63ms，p95 2.74ms，最大 4.08ms。
- 本轮不改变种子库、发送、探测或候补查询路径；不新增后台任务；不改变采集频率与预算。健康面板新增轮次读取按来源按页查询（默认 10 条，最多 50 条），有界且只读。
- 测试：后端 `pytest` 643 通过（含新增 `backend/tests/test_round_w.py` 7 项：列表 429/401/403 与同站跳过、评分/元数据回填受阻、详情权限 1/40 守恒与停止、部分失败、轮次 API 白名单与 404、旧轮次缺失证据）；前端 Vitest 22 个文件 142 项通过（含重写的 SourceHealthPanel 7 项）；`tsc --noEmit` 与 `pnpm build` 通过。

## 配置或迁移

- **无数据库结构变更、无数据回填**：不新增表或列；`source_rounds.stats` 继续使用 JSON 文本，新字段由白名单写入，旧记录原样保留并在界面标记缺失证据。
- **运行期设置**：同站冷却闸门保存在 settings 的 `collect.site_gates`（按来源类型 kind 记录原因、阶段、时间与到期时间），重启后保留；成功且无停止原因时自动清除，不需要人工迁移。
- **部署**：沿用 `scripts/upgrade.sh 2026-12-21a`；升级前创建 SQLite 恢复点并在隔离副本上预检（`SUK_WORKERS=0`、`--network none`）。本轮不修改账号、权限、来源配置或 qB 设置。

## 验证与镜像

- CI：代码提交 `afb429e` 的 CI 运行 [50720853540](https://github.com/DaDaDa12138/suk-tor/actions/runs/50720853540) 成功；此前 `629fbc5` 的 [50720352479](https://github.com/DaDaDa12138/suk-tor/actions/runs/50720352479) 成功。
- Release workflow：[50721229999](https://github.com/DaDaDa12138/suk-tor/actions/runs/50721229999) 成功，创建 `v2026-12-21a` 标签与 GitHub Release。
- GitHub Release：[v2026-12-21a](https://github.com/DaDaDa12138/suk-tor/releases/tag/v2026-12-21a)，发布于 2026-12-21T03:27:50Z。
- 镜像 digest：`sha256:cdd581667d0aea1e842efc3a147950899b067f378d2694ede203f1c0107a6ddf`（index）；`linux/amd64` manifest `sha256:b3baa76f61110ac09061c57a03bbb67a68568728c95771a494642179e3f28681`。
- 预检（生产 SQLite 副本、无网络、无后台任务）：`--network none`、`SUK_WORKERS=0` 启动日志确认后台任务关闭；`/api/health` ok=true，db total 46793、with_cover 39682、pending_cover 0；`PRAGMA integrity_check` ok；torrents 46793、smart_operations 110、code_ratings 16070、sources 11、source_rounds 550、detail_pending 197、gate_keys 为空。
- 生产部署与只读验证：升级前恢复点 `/opt/suk/restore-points/suk-pre-2026-12-21a.db`（280M，完整性检查 ok）；`scripts/upgrade.sh 2026-12-21a` 成功，容器健康，`.suk-image=2026-12-21a`、`.suk-previous=2026-12-20a`。`/api/health` ok=true（db total 46794、with_cover 39683）；未登录访问 `/api/feed`、`/api/sources/health`、`/api/sources/health/rounds?source_id=1`、`/api/deferred` 均为 401。临时管理员会话只读验证：feed total 24581；来源 11 个全部启用。部署后首次采样 8 正常/3 需关注（失败轮次为旧记录缺结构化原因）；后台自然运行后于 12:01 触发同站退避，界面正确显示「被限流或退避」、全局退避剩余时间与最近一轮错误摘要；12:42 最终采样 9 正常/2 需关注，失败来源已记录结构化原因「详情页番号不匹配」并展示阶段、原因与下一步建议；来源 1 最近 50 轮分页正常；发送记录 total 110；候补等待 94/需复核 94/已送入 63/已过期 10/到期待复检 0；下载任务只读 17。验证期间未触发立即检查、发送、探测、候补或评分回填。
- 生产截图：11 张（桌面 1440×900、平板 1024×768/834×1194、手机 393×659），敏感字段用 CSS 模糊遮罩，采集源健康面板不遮罩；截图与时间见交付目录 `screenshots.zip` 内的 `manifest.md`。
- 本地合成预览截图（全部标注「合成数据」）：10 张，覆盖桌面/平板/手机诊断工作台、权限失败与旧轮次缺失证据、更早轮次历史、320px 深链；预览夹具为合成数据，未向真实 qBittorrent 发送任何任务（mock add 调用 0 次）。
- 已知限制：只读生产验证不触发立即检查、发送、探测、候补或评分回填；历史轮次只展示已记录的最近 10 轮/页；旧轮次缺少结构化原因时只能展示原始计数与「未记录」，无法还原当时真实原因；性能数字来自本机合成数据，不代表生产峰值。
