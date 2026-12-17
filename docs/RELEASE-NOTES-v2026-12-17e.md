# Release Notes · v2026-12-17e

## 新增

- 采集源状态面板现在能真正看到 v2026-12-17d 新增的本轮统计：真实请求、详情请求、详情缓存命中、信号变化、锚点总数/无效/重复/截断/提交、限流或认证提前停止、旁路元数据请求、未变化版本数与详情状态提交数。

## 修复

- **新采集统计被白名单丢弃**：`sources.mark_run` 之前只允许旧版统计键，导致 `last_stats` 不保存 `http_requests/detail_requests/detail_cache_hits/signal_changed/anchors_*/stopped_early/backfill_*/versions_unchanged/detail_state_committed`。现已扩展白名单，仍只持久化数值计数，URL、磁力与任意文本继续被丢弃。
- **长抓取期间误报后台停摆**：单轮 JavDB 采集可能超过 120 秒，期间 `LAST_TICK` 未更新，旧判定把 `workers.feed.alive` 置为 false，前端显示「后台轮询已停摆」。现在只要存在正在运行且 900 秒内启动的源，就保持 `alive=true`；真正卡死的源超过宽限期仍会报停摆。

## 性能与维护

- 仅调整统计白名单与心跳判定，不增加数据库查询或抓取请求。
- 新增回归测试：`test_mark_run_persists_new_fetch_counters_and_drops_unknown`、`test_feed_status_alive_while_long_source_running`。

## 配置或迁移

- 无数据库结构迁移、无新增环境变量、无 qB 侧变更。
- 升级后无需手工清理：下一次成功采集会写入完整统计；旧版已保存的 `last_stats` 保持原样，界面缺失字段显示为空。
- 回滚策略与 v2026-12-17d 相同（最低安全版本 v2026-12-17c，升级前建议创建 SQLite 恢复点）。

## 验证与镜像

- 后端：`../.venv/bin/python -m pytest -q` → 463 passed。
- 前端：`pnpm test -- --run` → 15 files / 86 passed；`npx tsc --noEmit` 通过；`pnpm build` 通过。
- CI：[49971683668](https://github.com/DaDaDa12138/suk-tor/actions/runs/49971683668)
- 发布：[49971864087](https://github.com/DaDaDa12138/suk-tor/actions/runs/49971864087)
- 镜像：`nick404/suk:2026-12-17e` 与 `nick404/suk:latest`；镜像索引 Digest `sha256:630c2f0068233267daa79c4db46d9679458af10a03335bd778312aa1f491764c`。
- 生产：已升级至 v2026-12-17e 并通过健康检查（总条目 35,102、封面 28,446、待补封面 0、后台 worker 存活）；真实采集轮次中 `JavDB · 有码新片` 已持久化新统计（真实请求 78、详情请求 60、锚点 362、新增版本 205、更新版本 122、无变化 35），长抓取期间 worker 心跳保持存活（旧 120 秒阈值之后仍为 true）。
