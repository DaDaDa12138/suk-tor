# v2026-12-23b 发布说明

状态：已发布
代码提交：c6efc8a9927f6eec78d7e95f7977421242a58bc2 · 源码 tag：v2026-12-23b（同提交）
上一版本：v2026-12-23a

## 新增

- 无新增功能；本版本为 v2026-12-23a 的窄屏修复补丁。

## 修复

- 修复 320px 宽度下设置「采集与筛选 → 已下载番号台账」行横向溢出的问题：真实生产数据中，番号、状态、次数、时间和「解除」按钮在 .rule-head 中不换行，最长一行会把页面撑到 357px（视口 320px）。窄屏（≤420px）允许该行换行，并将「解除」按钮保持右对齐；320×700 下文档 scrollWidth 等于 clientWidth。
- 不改变台账数据、操作接口或按钮行为；不改变 1440/1024/834/393 宽度的布局。

## 性能与维护

- 仅追加一条 CSS 媒体查询，无后端、数据库、调度、抓取、发送或候补逻辑变化；无新增请求或后台任务。
- 回归验证：后端 705 passed；前端 24 个文件 153 passed；tsc --noEmit、pnpm build 通过；Rust fmt/clippy/test 通过（19 个测试）。
- 已知限制：修复基于生产数据复现的 320px 台账行溢出；未重新做性能基准。v2026-12-23a 的其余限制继续适用（未验证真实自建 API，无资源适配器）。

## 配置或迁移

- 无配置变更、无数据库迁移、无数据回填。沿用 v2026-12-23a 的 audit_events 表与候选设置键。

## 验证与镜像

- 代码提交：c6efc8a9927f6eec78d7e95f7977421242a58bc2（tag v2026-12-23b 同提交）
- CI：https://github.com/DaDaDa12138/suk-tor/actions/runs/51172903604（backend / frontend / rust 全部通过）
- Release workflow：https://github.com/DaDaDa12138/suk-tor/actions/runs/51173534325（成功）
- GitHub Release：https://github.com/DaDaDa12138/suk-tor/releases/tag/v2026-12-23b（2026-12-22T21:26:25Z）
- 镜像 digest：index sha256:6e8c9670a63101184fd113e11e46646ecfa7a5bca52192b6de7b2a97843ccb20；linux/amd64 manifest sha256:cb13fe8c28a7388cc17c1ff0b0dfe3ff2f546e0ad69e5d10d668e912a2fd52b9
- 生产预检：使用生产 SQLite 备份副本，候选镜像 `--network none`、`SUK_WORKERS=0` 启动，日志确认后台任务禁用；health ok=true，torrents 52349，with_cover 44953，PRAGMA integrity_check=ok；smart_operations 161、code_ratings 16341、source_rounds 550、detail_pending 9、sources 11、source_items 67213、source_translations 42621、deferred_downloads 167、audit_events 0。
- 生产部署与只读验证：已创建恢复点 `suk-pre-2026-12-23b.db`（336M，integrity ok）并升级到 2026-12-23b；`.suk-previous=2026-12-23a`，容器 healthy，镜像 ID sha256:039e2e3d2e62e77349029caff731ea48a85969a437626a56abfdc260b053ea41；`/api/health` ok=true，db total 52350、with_cover 44954；未登录访问 /api/feed、/api/sources/health、/api/external-api/candidate、/api/settings、/api/deferred、/api/downloads 均 401；临时只读会话确认用户 nick、外部 API 未配置、来源 11 个启用（healthy 9 / attention 2，failed 2、ok 1、ok_empty 8）、候补 167（review_required 94、sent 63、expired 10）、下载只读 17、种子库 total 25309。未触发任何发送、重试、抓取或设置写入。
- 截图：33 张，其中 v2026-12-23b 生产截图 12 张（1440×900、1024×768、834×1194、393×659、320×700），v2026-12-22d 平板前后对比 2 张（before-834-sources / before-834-maintenance），本地合成数据 19 张（标注「合成数据」，含外部 API 候选已配置/未配置、契约缺失、维护设置与 320/393/834/1024 布局）。320×700 生产台账页修复前 scrollWidth 357、修复后 320，全部截图宽度检查 scrollWidth==clientWidth。
