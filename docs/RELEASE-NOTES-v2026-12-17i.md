# Release Notes · v2026-12-17i

## 新增

- **种子库「智能下载」**：每张卡片提供主操作「智能下载」，由服务端按当前列表筛选范围、来源证据与实测做种自动选择版本；成功后内联显示所选清晰度、体积、实测做种与来源，并提供「查看 qB 状态」「查看所选版本」。无番号卡片在单版本视图显示「下载此版本」。
- **服务端范围令牌**：新增 `GET /api/feed/scope` 与 `POST /api/downloads/smart`；范围令牌绑定用户、模式、目标与规范化筛选条件，带版本号与过期时间。伪造、过期或范围变化返回 `scope_changed`，不会按旧范围提交。
- **有界候选探测与排序**：最多比较 24 个不同 infohash（按清晰度分层取候选），同 hash 多来源只探测一次、不叠加做种；只选择实测可用且做种数达到 `qbit.min_seeders` 的版本。排序依次看清晰度、实测做种、证据置信度、完成数、次要信号、接近 4 GiB、可信时间，最后以 hash 与来源稳定排序。缺失或超时记为「未知」，不当成 0 做种；结果明确标注「已核验 N / 候选 M」及有限比较说明。
- **幂等与并发边界**：`request_id` 持久化在 `smart_operations`，同一请求重放返回原结果；同一 id 并发提交只允许一个执行，其余返回 `busy`。探测在锁外进行，最终提交在 `deferred.mutation_lock` 内重新校验令牌、范围、来源证据、阈值与 qB 状态。
- **重复与超时处理**：qB 已有相同 hash 返回 `already_present`；工作模式同番号已有其他版本或本地历史返回 `duplicate_review`，需人工在版本弹窗确认。qB 添加超时后只按精确 hash 回查，确认存在才算成功，否则返回 `uncertain`，不自动重试、不写候补。
- **版本弹窗智能结论**：弹窗会预选智能下载选中的版本与来源（不自动发送），并新增「展开版本决定」，展示已核验/候选数量、策略说明、结果与选择原因；手动发送仍走显式来源与 hash。
- **移动端卡片重排**：小屏改为横向紧凑卡片（封面 112px），首屏可看到标题、核心信息与主操作；主/次按钮触控高度不小于 44px，来源条横向滚动，不溢出、不被底部导航遮挡。
- **下载页定位**：从卡片「查看任务」或「查看 qB 状态」进入下载页时，自动切到只读 qB 实时任务并按所选 hash 过滤；「查看版本」定位到对应番号的版本弹窗。

## 修复

- **JavDB 详情提交计数**：移除 `sites_javdb` 中提前写入的 `details_committed=0`，避免覆盖实际提交数；`feed.py` 在事务提交后以 `detail_state_committed` 回填 `details_committed`。
- **采集源覆盖率口径**：覆盖面板不再把「最近轮次计数」显示为成功率或全站覆盖率，改为仅展示扫描/尝试/持久化/轮次内待复检计数，并注明口径不同、不计算百分比。
- **时间筛选一致性**：`selector.scope_versions` 的 `days` 过滤与排序口径与 `repo_list` 对齐（来源视图仅用 `source_published`，全局视图优先 `torrent_posted_at`，无则回退 `source_published_at`）。
- **来源选项 N+1**：`selector.source_options` 按来源分批调用 `repo.apply_source_evidence`，不再逐条查询。
- **qB 写请求不重试**：登录失效时仅 GET 请求重新登录后重试一次；`POST /api/v2/torrents/add` 遇 401/403 直接失败，保证智能下载最多一次添加请求。
- **下载页重新登记 404 提示**：候补对应种子记录不存在时显示可执行的中文建议，不直接暴露 `torrent not found`。

## 性能与维护

- 智能下载候选探测有界：最多 24 个不同 hash、单次探测超时 8 秒，探测缓存只接受 300 秒内的新结果；缓存过期或缺失按未知处理，不伪装为新鲜数据。
- `smart_operations` 记录请求指纹、状态与结果，重启后可识别未完成请求并返回 `uncertain`，不会重复提交。
- 后端新增 16 个智能下载/并发/超时/范围令牌回归测试，完整测试 509 passed；前端 18 files / 105 passed，`tsc --noEmit` 与生产构建通过。
- 生产只读核对：部署前后 `detail_pending` 779 → 800 条，全部 `last_attempt_at IS NULL`；最近轮次显示详情预算只用于新作品/信号变化/到期条目，旧积压未再被选中。该现象按现有预算策略记录，未在本轮擅自提高抓取频率或预算。

## 配置或迁移

- 新增表 `smart_operations` 与索引 `idx_smart_operations_code(user, mode, code_key, updated_at)`；启动时自动建表，无数据回填。
- 无新增环境变量；沿用 `qbit.min_seeders` 作为自动选择阈值，生产默认 2。
- 智能下载只在明确点击时执行一次提交；不会创建候补、不会授权未来发送。手动发送、候补与规则路径保持原有授权契约。
- 回滚最低安全版本仍为 `2026-12-17c`；升级前创建 SQLite 恢复点。不执行 prune、不删除数据卷。

## 验证与镜像

- 后端：`../.venv/bin/python -m pytest -q` → 509 passed。
- 前端：`npx vitest run` → 18 files / 105 passed；`npx tsc --noEmit` 通过；`pnpm build` 通过。
- CI：[50025262275](https://github.com/DaDaDa12138/suk-tor/actions/runs/50025262275) 成功（backend + frontend 测试、类型检查与构建）。
- 发布：[50025573046](https://github.com/DaDaDa12138/suk-tor/actions/runs/50025573046) 成功；GitHub Release [v2026-12-17i](https://github.com/DaDaDa12138/suk-tor/releases/tag/v2026-12-17i) 于 2026-12-17T09:55:47Z 创建，标签指向功能提交 `705ef8d`。
- 镜像：`nick404/suk:2026-12-17i` 与 `nick404/suk:latest`；镜像索引 Digest `sha256:3d01bd526ee968deaeac2cb1161a132c482b54f4bb470c5e29f79a4ae64f0281`。
- 生产：已升级到 `2026-12-17i`（`.suk-previous=2026-12-17h`）；容器镜像 ID `sha256:e0e53a83340737bec0a77aa909ac9e62da320b43222897dcc4b6420057cc0974`，健康检查 `healthy`；`/api/health` 返回 `ok=true`，未登录访问 `/api/feed`、`/api/sources/health`、`/api/deferred`、`/api/downloads`、`/api/feed/scope` 均为 401；采集源 11 个、启用 11、正常 11；`smart_operations` 表已创建；候补等待 94、需复核 94、已送入 62、已过期 10；只读 qB 任务 45 条；升级前恢复点 `/opt/suk/restore-points/suk-pre-2026-12-17i.db`。
