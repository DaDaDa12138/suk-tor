# v2026-12-23a 发布说明

状态：已发布（v2026-12-23b 已替代本版本）
代码提交：b45a59f33c9321249397a51e503bdb9cbccc093d · 源码 tag：v2026-12-23a（同提交）

## 新增

- 设置「采集与筛选」新增「外部 API 候选连接」管理（非接入向导）：显示名称、服务类型/版本、API 源站、角色（候选 / 授权元数据）、授权范围状态（待确认 / 已确认 / 已撤销）、访问令牌是否设置、健康契约、生产启用状态（恒为否）、证据版本与最近检查；配置/编辑/清除均需管理员权限并写入审计。
- 候选连接与采集源完全隔离：不加入 `sites.KINDS`、不参与调度、不生成来源、不写种子库、不计入启用来源或可用来源统计；未配置时不发起任何外部请求。
- 非内容健康检查契约 `metadata_health_v1`：只允许管理员手动检查固定 `/healthz`；要求 HTTPS/443、精确源站（不含路径/查询/片段/userinfo）、不跟随重定向、响应上限 64 KiB、超时 8 秒；只发送访问令牌，不访问任何资源接口。返回结果分为连接可用、鉴权被拒绝、被限流、服务不可用、连接超时、无法连接、响应不符合健康契约、目标地址或协议被拒绝，并给出下一步建议。没有契约或令牌时明确显示「未验证」。
- 候选状态在来源健康工作台显示紧凑条「外部 API：候选／未验证／授权待确认」与「查看设置」，不计入来源汇总；设置页来源管理内可直接查看/配置候选，并提供「检查健康状态」按钮。未提供受保护健康检查时按钮禁用并显示原因。
- Rust `suk-core` 新增外部 API 候选状态、角色、授权状态、健康契约与检查结果的严格类型；解析器拒绝未知字段与无效枚举，错误不回显不可信值，并与 Python 共用 `contracts/external-api-fixtures/health-cases.json` 中性夹具。
- 新增 `audit_events` 表与索引，记录候选保存、清除令牌、清除候选与健康检查；只写固定摘要（动作/结果/短消息），不写源站地址、令牌、Cookie、原始响应或异常栈。

## 修复

- 修复平板（761–900px）设置页五个分组纵向排列占用约 228px 首屏的问题：导航改为紧凑换行分段，834×1194 下导航高度降至 44px。
- 修复「数据与维护」只读总览仍显示全局「已保存」固定栏、并重复出现「数据与维护」标题的问题：只读总览不再渲染保存栏，卡片内重复标题移除；有编辑项的「维护设置」仍保留保存栏与未保存提示。
- 「数据与维护」拆为「只读总览 / 维护设置」两个子页签；切换页签不会丢弃其它分组的未保存修改，切回后保存栏与脏状态恢复。834×1194 首屏内容起点较基线提前约 134px（导航与冗余留白合计约 184px）。

## 性能与维护

- 未新增后台任务、轮询或抓取；健康检查为管理员显式触发，带进程内 single-flight 与 10 秒冷却；候选状态读取使用 10 秒短缓存，页面轮询只读缓存，不发起外部请求。
- 无自动全库扫描、清理或备份写入；保留既有来源健康 35 秒缓存、维护总览 30 秒缓存与只读边界。
- 本地验证：后端 705 passed；前端 24 个文件 153 passed；tsc --noEmit、pnpm build 通过；Rust fmt/clippy/test 通过（suk-core 契约测试、suk-scrape fixture 测试）。
- 已知限制：未验证任何真实自建 JavBus API 实例、域名、凭据或上游数据授权；未实现资源采集/元数据导入适配器，候选连接不会扩大种子库。生产如未配置候选，页面如实显示未配置。当前未做性能基准，不声称延迟改善。

## 配置或迁移

- 新增设置键 `external_api.candidate`（脱敏元数据）与 `external_api.token_enc`（令牌加密存储）；`/api/settings` 只暴露 `external_api.token_set`，不返回令牌或候选原始配置。
- 新增 `audit_events` 表及 `idx_audit_events_at` 索引，由 `db.init_db` 幂等创建；无数据回填、无既有表结构修改。
- 候选连接与采集源参数隔离；不改变 qBittorrent 发送/下载边界、来源调度、候补与授权逻辑。

## 验证与镜像

- 代码提交：b45a59f33c9321249397a51e503bdb9cbccc093d（main）
- CI：51159284665 成功（backend / frontend / rust）；Release workflow：51160107002 成功
- GitHub Release：https://github.com/DaDaDa12138/suk-tor/releases/tag/v2026-12-23a（2026-12-22T20:22:17Z）
- 镜像 digest：index sha256:7fc1e4b3dcc8729da7c3afacd166b923493be78996fb22d042e8d921778ab167；linux/amd64 manifest sha256:ecb45d698f40999f607917b1fb4af13acba8b8e98435e7761a9669ef36a75e1e
- 生产预检（独立 SQLite 备份副本，--network none，SUK_WORKERS=0）：启动日志确认后台 worker 已禁用；PRAGMA integrity_check ok；torrents 52345、smart_operations 161、code_ratings 16341、source_rounds 550、detail_pending 15、sources 11、source_items 67207、source_translations 42615、deferred_downloads 167、audit_events 0；/api/health ok=true、db total 52345、with_cover 44949。预检容器与目录随后删除。
- 生产部署：2026-12-23 04:27 +08 升级到 2026-12-23a；.suk-image=2026-12-23a、.suk-previous=2026-12-22d；容器 healthy；镜像 ID sha256:5eb17685d48f89198361bfc091cd3c022ce73fe444fc01109bf96229745d45f6；/api/health ok=true、db total 52346、with_cover 44950。
- 只读验证：未登录访问 /api/feed、/api/sources/health、/api/external-api/candidate、/api/settings、/api/deferred、/api/downloads 均 401；管理员会话确认 user=nick；/api/external-api/candidate 返回 configured=false、production_enabled=false、summary_line「外部 API：未配置」、can_check=false；/api/settings 不包含 external_api.candidate / token_enc，external_api.token_set=false。来源 11 个全部启用、正常 10、需关注 1（partial 1）；deferred 167（review_required 94、sent 63、expired 10、authorized_waiting 0）；downloads 只读 17；feed total 25303。未写入任何生产业务数据。
- 生产截图：v2026-12-23a 首次采集 12 张（1440×900、1024×768、834×1194、393×659、320×700；含部署前 834×1194 两张）；发现 320px 台账行在真实数据下横向溢出，已在 v2026-12-23b 修复并重新采集。最终交付截图见 audit-2026-12-23b。
