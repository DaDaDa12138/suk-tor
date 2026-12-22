# v2026-12-22b 发布说明

状态：已发布
代码提交：5770c020efd2d50470ede5b0f40b9f92388c57b5 · 源码 tag：v2026-12-22b（同提交）

## 新增

- 无新增功能；本版本为 v2026-12-22a 的补丁发布。

## 修复

- 来源健康状态只按每个来源最近一次非闸门拦截的真实尝试判定；后台采集循环的全局退避（`worker.backoff_remaining`）不再把全部来源改写成「被限流」。来源自己的最近错误若为限流，仍在冷却窗口内显示「被限流」并保留剩余退避。
- 来源条目 `backoff_remaining` 改为来源自身的限流剩余等待；全局后台退避只在 worker 区域显示，同站共享闸门继续只影响排期与可用性。
- 回归测试覆盖：全局 worker 退避存在时，最近成功的来源保持正常状态；自身最近错误为 429 的来源仍标记被限流；worker 退避字段保留。

## 性能与维护

- 仅修改状态判定与测试，不增加数据库查询或网络请求；来源健康短缓存（35 秒 TTL）与现有轮询行为不变。
- 本地验证：后端 678 passed；前端 22 个文件 146 passed（上一轮基线，未改动前端）；`tsc --noEmit`、`pnpm build` 通过。

## 配置或迁移

- 无数据库结构变更、无数据回填、无新配置项；不改变抓取预算、同站闸门、重试限制与发送逻辑。

## 验证与镜像

- 代码提交：5770c020efd2d50470ede5b0f40b9f92388c57b5
- CI：[50960493658](https://github.com/DaDaDa12138/suk-tor/actions/runs/50960493658) 成功（backend / frontend / rust）
- Release workflow：[50960955382](https://github.com/DaDaDa12138/suk-tor/actions/runs/50960955382) 成功
- GitHub Release：[v2026-12-22b](https://github.com/DaDaDa12138/suk-tor/releases/tag/v2026-12-22b)（2026-12-22T03:14:51Z）
- 镜像 digest：index `sha256:2484cdfb5eafe2f3761cbbeb5d4a483333fd17525a8ab80cc96440b6f1c5cd7d`；linux/amd64 manifest `sha256:2bf19b525c6169c8a83990c205fde392949eb578845f040fc68cb10068687d8b`
- 生产预检（SQLite 备份副本、禁网、`SUK_WORKERS=0`）：通过；日志确认后台 worker 已禁用；完整性 ok；health `ok=true`、torrents 50646、with_cover 43383、pending_cover 0；torrents 50646、smart_operations 126、code_ratings 16272、source_rounds 550、detail_pending 36、sources 11、source_items 64649、source_translations 34774、deferred_downloads 167
- 生产部署与只读验证：恢复点 `/opt/suk/restore-points/suk-pre-2026-12-22b.db`（321M）；部署 2026-12-22b 后 `.suk-image=2026-12-22b`、`.suk-previous=2026-12-22a`，容器 healthy，镜像 ID `sha256:33bd7780e846614f98a276095f10c3f1f88b1970e0f6d834daa2f5df918fe48c`；未登录 `/api/feed`、`/api/sources/health`、`/api/deferred`、`/api/downloads` 均 401；只读认证快照显示 11 个启用来源中 10 正常、1 部分失败（JavDB · 今日新种，详情页失败 1/40），被限流 0；worker 全局退避 0；deferred 167（review_required 94 / sent 63 / expired 10，due 0）；downloads 只读 17；feed 25046；未执行生产发送、批量确认、手动重试或评分写入
- 截图：6 张生产只读截图（桌面 1440x900：种子库、采集源状态、采集源状态滚动；手机 393x659：种子库、采集源状态、采集源状态列表）；种子库用不透明遮罩覆盖卡片内容，采集源状态无敏感字段未遮罩。另有 13 张本地合成数据截图（v2026-12-22b 代码，含 1024x768、834x1194、320x700），全部在交付包 `screenshots.zip` 中
