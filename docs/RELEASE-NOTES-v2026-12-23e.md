# v2026-12-23e 发布说明

状态：已发布
代码提交：a256869（功能，含发布说明）· 源码 tag：v2026-12-23e → a256869d6aab826b74913affc2fbf078bfe43539
上一版本：v2026-12-23d

## 新增

- **JavBus API 正式源生命周期**：候选连接填写授权范围与依据并显式确认后，可通过当前凭据版本的连接检查创建默认停用的 `javbus` 正式源；启用前需单独检查连接，停用、撤销、凭据轮换、源站/契约变化或授权范围缩小都会使旧检查失效或降级。撤销只作用于目标正式源。
- **受控采集适配器**：固定 `/api/movies`、`/api/movies/{id}`、`/api/magnets/{id}` 路径，`j-auth-token` 鉴权，每轮最多 3 页 / 30 条详情 / 20 条磁力，响应上限 256 KiB、超时 12 秒、不跟随跳转。只有真实磁力（40 位 infohash）、正体积与 `shareDate` 齐全的条目才入库，做种记为 0，不编造评分。
- **设置页与来源健康**：设置页集中管理候选与正式源（授权确认、创建、检查、启停、撤销、重新确认授权）；来源健康工作台显示正式源授权/凭据版本/最近连接/上限/下一步与外部覆盖计数（列表、影片、详情成功/失败、磁力、拒绝、入库）；来源管理对正式源隐藏通用编辑/删除并引导到外部 API 管理。
- **Rust 契约**：新增正式源状态机与授权元数据，测试锁定「连接通过 ≠ 已启用 ≠ 可合法使用资源」、撤销后不可用、旧凭据与未知状态拒绝。

## 修复

- 修复候选检查结果缺少 `credential_revision` 时，成功检查后仍无法创建正式源的问题；最近检查现在持久化凭据版本。
- 修复候选授权范围/依据缩小或角色退回后，旧正式源仍可沿用过检结果重新启用的问题；授权变化会撤销旧授权确认，需显式重新确认并重新检查。
- 修复 JavBus 正式源撤销误影响全部正式源的问题；撤销按目标来源生效。
- 修复 JavBus 适配器在达到详情/条目上限后仍继续翻页或抓取磁力的问题；现在在页与磁力循环入口检查上限。
- 修复 JavBus 条目缺少可解析 `shareDate` 时仍可能以未知时间入库的问题；现在仅接受真实发布时间。

## 性能与维护

- 新增 `feed.javbus_interval_sec`（默认 21600 秒，范围 1800–86400）；javbus 采集预算 900 秒，沿用同站冷却、全局抓取锁与单源重试限制，不引入额外轮询或并发抓取。
- 来源健康缓存指纹纳入 `external_*` 字段；正式源状态与外部覆盖只在既有快照中聚合，不增加每源请求。
- 回归验证：后端 720 passed；前端 24 个文件 156 passed；`tsc --noEmit`、`pnpm build` 通过；Rust fmt/clippy/test 通过（21 个测试）。

## 配置或迁移

- `sources` 表新增 `external_api`、`external_origin`、`external_contract`、`external_auth_status`、`external_auth_scope`、`external_auth_evidence`、`external_auth_verified_at`、`external_credential_revision`、`external_evidence_version`、`external_service_instance`、`external_upstream_identity`、`external_connection_result`、`external_connection_at`、`external_connection_http`、`external_connection_message`、`external_connection_credential_revision`、`external_enabled_at`，由启动迁移幂等补齐，无数据回填。
- 新增设置 `feed.javbus_interval_sec`，默认 21600，范围 1800–86400。
- 发布时生产数据授权未确认：不创建/启用正式源，不抓取或持久化真实内容；生产仅保留候选连接与连接检查。发布后用户于 2026-12-23 明确授权，正式源 id 14 已创建并启用，详见 v2026-12-23f 发布说明。

## 验证与镜像

- 代码提交：a256869d6aab826b74913affc2fbf078bfe43539
- 源码 tag：v2026-12-23e
- CI：https://github.com/DaDaDa12138/suk-tor/actions/runs/51331442467
- Release workflow：https://github.com/DaDaDa12138/suk-tor/actions/runs/51332120137
- GitHub Release：https://github.com/DaDaDa12138/suk-tor/releases/tag/v2026-12-23e
- 镜像 digest：sha256:849c1898db531c34d86694a8138065890e80b49bfb5546e84889b0e3499fab5f（nick404/suk:2026-12-23e、latest）
- 本地验证：显式标注的合成授权与临时数据目录完成候选检查 → 创建默认停用正式源 → 启用 → 采集；真实 API 列表检查通过，端到端测试入库 15 条，未访问未授权内容。
- 生产验证：已部署 2026-12-23e（.suk-image=2026-12-23e，.suk-previous=2026-12-23d，容器镜像 ID sha256:ba9299517c5fc9e0ddb510a94c4948ba9552b6138037da489376fbc5c3ece2fb）；/api/health ok=true，sources 11，sources 表 17 个 external_* 列已迁移。候选连接检查 HTTP 200、1192ms、30 条列表；发布时生产无正式源、授权待确认。发布后用户于 2026-12-23 明确授权，正式源已创建并启用（id 14，max_pages=3、max_details=30），详见 v2026-12-23f 发布说明。
