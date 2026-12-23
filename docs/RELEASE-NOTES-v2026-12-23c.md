# v2026-12-23c 发布说明

状态：已发布
代码提交：e42c32e09b8b1ae5b9152c387379df516a406557 · 源码 tag：v2026-12-23c（发布说明提交 4e11161）
上一版本：v2026-12-23b
后续补丁：v2026-12-23d（修复候选编辑表单窄屏横向溢出）

## 新增

- 外部 API 候选连接新增 `javbus_api_v1` 契约：管理员手动检查只请求精确源站的固定 `GET /api/movies?page=1&magnet=all`，使用 `j-auth-token` 请求头验证连接与令牌；不访问详情、磁力、种子或封面接口。
- 响应校验要求 JSON 对象、`movies` 数组与 `pagination` 对象；成功只记录「第 N 页、M 条」聚合结果，不保存影片 id、标题、图片、标签或 URL。
- 302 登录跳转与 401/403 统一判为鉴权被拒绝；429、5xx、404、超时、不可达、地址拒绝、响应过大与结构不符均映射为固定类型和中文建议。
- 设置页契约下拉新增 JavBus 选项，按钮显示「检查连接」；来源健康工作台只读候选条不变。Rust `HealthContract` 同步增加 `JavbusApiV1`，`allows_manual_check` 允许两种固定非内容契约。
- 候选仍与采集源隔离：不注册 `sites.KINDS`、不写 `sources`/`torrents`/`source_items`、不参与调度、`production_enabled` 恒为 false；接口鉴权通过不会把 `authorization_status` 改成「授权已确认」。

## 修复

- 修复外部 API 候选只能检查 `metadata_health_v1`、无法对真实 JavBus API 做连接与令牌检查的问题；真实实例验证通过，但本版本仍不新增采集适配器，也不抓取任何资源。

## 性能与维护

- 沿用 10 秒状态缓存、进程内 single-flight 与 10 秒冷却；无后台轮询、无自动检查、无新增队列或后台任务。检查请求上限 256 KiB、超时 8 秒、不跟随跳转。
- 回归验证：后端 717 passed；前端 24 个文件 154 passed；`tsc --noEmit`、`pnpm build` 通过；Rust fmt/clippy/test 通过（19 个测试）。
- 真实实例验证：2026-12-23 对用户提供的 JavBus API 实例执行一次固定列表检查，HTTP 200、30 条；未访问详情、磁力或封面接口；令牌与源站不写入仓库、文档、日志或审计。
- 已知限制：仍无采集适配器、无资源写入、无自动调度；数据授权待确认；未做性能基准。

## 配置或迁移

- 无数据库迁移、无数据回填、无新配置键；沿用 `external_api.candidate` 与 `external_api.token_enc`。管理员可在设置「采集与筛选 → 外部 API 候选连接」登记源站、选择 `javbus_api_v1` 并保存令牌。

## 验证与镜像

- 代码提交：e42c32e09b8b1ae5b9152c387379df516a406557（tag v2026-12-23c 指向发布说明提交 4e11161884c94ca7142139b51b38d78684d85d76）
- CI：https://github.com/DaDaDa12138/suk-tor/actions/runs/51230563944（backend / frontend / rust 全部通过）
- Release workflow：https://github.com/DaDaDa12138/suk-tor/actions/runs/51231613246（成功）
- GitHub Release：https://github.com/DaDaDa12138/suk-tor/releases/tag/v2026-12-23c（2026-12-23T02:51:20Z）
- 镜像 digest：sha256:3e855fa99599bf7c5f9bb50430caa5a48cf31f38366913d4c68e0a4249c78ae5（nick404/suk:2026-12-23c 与 latest）
- 生产预检：`/opt/suk/data/backups/suk-2026-12-23c-precheck-1797995126.db`（352296960 bytes，PRAGMA integrity_check=ok）；部署前 sources 11、torrents 52454、source_items 67346。
- 生产部署与只读验证：升级到 2026-12-23c，`.suk-image=2026-12-23c`、`.suk-previous=2026-12-23b`；容器 healthy，镜像 ID `sha256:a42f879f16d75e8668ba7de843c0d1dd103abff9c69e50121995387f14c7e120`；`/api/health` ok=true；sources 11、torrents 52506、source_items 67398（正常采集 +52）、candidate_source_rows=0、candidate_settings=2、integrity_check=ok。候选连接已配置为 JavBus API（candidate_only，production_enabled=false），真实列表检查 HTTP 200、30 条、1194ms，未访问详情/磁力/封面接口；未新增采集源、未写种子库。
- 截图：生产截图 4 张（桌面/移动候选只读与编辑）；移动端 393px 编辑表单发现 5px 横向溢出，已在 v2026-12-23d 修复并重拍。
