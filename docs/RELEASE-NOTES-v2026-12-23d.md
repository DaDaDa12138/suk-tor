# v2026-12-23d 发布说明

状态：已发布
代码提交：bd4cb3a（修复）· 源码 tag：v2026-12-23d → 9996861（含发布说明文档）
上一版本：v2026-12-23c

## 新增

- 无新增功能；本版本为 v2026-12-23c 的窄屏修复补丁。

## 修复

- 修复设置「采集与筛选 → 外部 API 候选连接」编辑表单在窄屏下的横向溢出：393px 视口下，长契约选项「JavBus API 列表检查 v1（仅固定 /api/movies）」把 `.external-api-panel` 的自动 grid 列撑到 340px，文档 scrollWidth 398 > clientWidth 393。为面板与编辑区显式设置 `minmax(0, 1fr)` / `min-width: 0`，并让编辑区下拉框宽度受容器约束。
- 320px 与 393px 视口下 scrollWidth == clientWidth；桌面布局、候选数据、检查请求与来源隔离均不变。
- 不修改后端 API、数据库、调度、采集或发送逻辑；无新增请求。

## 性能与维护

- 仅调整外部 API 候选面板的 CSS 收缩规则，无后端、数据库、调度、抓取、发送或候补逻辑变化；无新增请求或后台任务。
- 回归验证：后端 717 passed；前端 24 个文件 154 passed；`tsc --noEmit`、`pnpm build` 通过；Rust fmt/clippy/test 通过（19 个测试）。
- 已知限制：修复基于生产 393px 复现；未做性能基准。320px 原生下拉框的选中项文字会视觉截断，展开后完整显示，不影响横向布局。v2026-12-23c 的真实 API 验证与其余限制继续适用。

## 配置或迁移

- 无配置变更、无数据库迁移、无数据回填。沿用 v2026-12-23c 的候选设置与令牌存储。

## 验证与镜像

- 代码提交：bd4cb3a `fix(settings): 修复候选编辑表单窄屏横向溢出`；tag `v2026-12-23d` 指向文档提交 9996861。
- CI：https://github.com/DaDaDa12138/suk-tor/actions/runs/51251520969 （backend 717 passed / frontend 154 passed / Rust fmt、clippy、test 通过，镜像构建成功）
- Release workflow：https://github.com/DaDaDa12138/suk-tor/actions/runs/51252095305
- GitHub Release：https://github.com/DaDaDa12138/suk-tor/releases/tag/v2026-12-23d
- 镜像 digest：`sha256:d04eb0ba34332e34e15abce9dd832b5c18bbbf2d3e3c18d73f05ebb17358361a`（`nick404/suk:2026-12-23d`、`latest`）
- 生产预检：部署前备份 `/opt/suk/data/backups/suk-2026-12-23d-precheck-1798002764.db`（355,348,480 字节，integrity ok）；sources 11、torrents 52,972、source_items 67,972。
- 生产部署与只读验证：`HOST=root@108.62.161.95 SSH_PORT=8842 scripts/upgrade.sh 2026-12-23d`；`.suk-image=2026-12-23d`、`.suk-previous=2026-12-23c`；容器 healthy，`/api/health` 返回 `ok=true`；部署后 sources 11、torrents 52,979、source_items 67,979、audit_events 2、integrity ok。候选连接检查仍为「连接可用」，HTTP 200，1194ms，未访问详情或磁力接口。2026-12-23 14:08 复验：镜像仍为 2026-12-23d、容器 healthy、`/api/health` HTTP 200、integrity ok；正常采集后 sources 11、torrents 53,524、source_items 68,538。
- 截图：`audit-2026-12-23d/screenshots/d/prod/` 下 5 张（桌面查看/编辑、393px 查看/编辑、320px 编辑），均隐藏底部导航、保存栏与浮层后截取。
