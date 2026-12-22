# v2026-12-22a 发布说明

状态：已发布（已被 v2026-12-22b 补丁取代）
代码提交：c151673d057f90f0a1a939e88afaadd62a7b8f46 · 源码 tag：v2026-12-22a（同提交）

## 新增

- 「采集源状态」工作台新增「来源覆盖及质量摘要」，直接显示在既有主从布局中（平板/桌面展开、手机折叠）：独立来源与同站组、共享冷却、上次真实尝试结果、已知记录与来源关系（7 天窗口）、未知证据、标题翻译完成/等待/异常/供应商限流。各项按自身单位标注，不把来源数、记录数、关系数、证据计数相加或互算百分比。
- 已知记录与 7 天变化只读本地 `torrents.first_seen` / `source_items.first_at`，明确标注「无事件日志，不代表站点全部变化」；数据不可读时显示暂无统计。
- 来源健康接口新增 35 秒短缓存与 `cache {ttl_sec, age_sec, hit}`；前端显示缓存年龄。刷新失败保留上次成功数据与时间戳的既有行为不变。
- 候选来源准入审计：24 项线索全部未通过本轮前置准入，**当前可批准的新订阅来源为 0，新增量与重复率 UNKNOWN**；未新增来源类型、未接入任何候选站，逐项结论见交付报告 01。

## 修复

- RSS/Torznab 做种值：区分明确 0、未提供、冲突与观测来源；明确 0 不再被后续字段覆盖，多个不同做种值记为冲突并置未知，不再把未知标为可用、死亡或发送资格。解析证据新增 `feed_seeders_*` 白名单计数。
- 时间证据：时区明确的午夜保留秒精度，不再仅因时/分/秒为 0 降级为日期；源声明发布时间、文章日期与未知分开统计，仅有文章日期时也会记录发布时间缺失。
- 解析完整性：截断、丢弃条目或存在缺磁力条目时 `kind=partial`；`metadata_only` 不再满足 `ParseResult.ok`，单独成为来源状态并计入需关注，界面明确「仅元数据不可发送」。
- 入库结果：`metadata_only` 记为失败轮次（`ok_metadata`），RSS 部分解析记 `partial_error`，不把合法 XML 直接当作完整成功。
- 共享闸门与真实结果分离：来源状态取最近一次非闸门拦截的真实尝试；同站冷却只影响排期与可用性，不再把同站其它来源改写成「被限流」。闸门拦截轮次带 `gate_blocked=1`。
- 合并每源最近轮次查询为一次批量查询，避免快照为每个来源各查一次。

## 性能与维护

- 来源健康 `snapshot_cached` 冷请求仍执行完整快照，热请求命中 35 秒缓存；`mark_run/record_round` 提交后清缓存。同负载 25 次采样、冷缓存强制清空对照：
  - 37k 级库：基线冷 p95 110.77ms → 候选冷 p95 114.31ms（+3.2%），候选热 p95 4.78ms；响应体 9,966 → 13,257 字节（新增质量摘要）。
  - 50k 库：基线冷 p95 123.05ms → 候选冷 p95 126.59ms（+2.9%），候选热 p95 3.57ms。
  - 历史 92.61ms 目标对应另一轮负载；本轮冷请求未达到 101.9ms 的旧目标，但 30 秒页面轮询命中 35 秒缓存时热 p95 为个位数毫秒。两种口径均如实记录。
- 本地验证：后端 677 passed；前端 22 个文件 146 passed，`tsc --noEmit`、`pnpm build` 通过；Rust `cargo fmt --check`、`clippy -D warnings`、`cargo test --locked` 通过（`suk-core` 8 + `suk-scrape` 6 测试，另含 fixture 对照）。
- Rust R1a：新增 `zero.bin`、`mixed_invalid.bin` 中性 fixture；Python `peers._decode` 拒绝尾随字节，与 Rust fail-closed 对齐。隔离基准单次子进程 p95 0.737ms；批量/常驻暂无净收益证据，保持默认关闭、不进入生产路径、Dockerfile 不复制二进制。

## 配置或迁移

- 无数据库结构变更、无数据回填、无新配置项；来源统计白名单新增 `gate_blocked` 与 `feed_*` 解析证据键，旧轮次缺少这些键时按未知/未记录展示。
- 既有同站闸门、刷新间隔与抓取预算不变；本轮未触发任何生产发送、批量确认、手动重试、评分或新增外部抓取。

## 验证与镜像

- 代码提交：c151673d057f90f0a1a939e88afaadd62a7b8f46
- CI：[50951149851](https://github.com/DaDaDa12138/suk-tor/actions/runs/50951149851) 成功（backend / frontend / rust）
- Release workflow：[50951967258](https://github.com/DaDaDa12138/suk-tor/actions/runs/50951967258) 成功
- GitHub Release：[v2026-12-22a](https://github.com/DaDaDa12138/suk-tor/releases/tag/v2026-12-22a)
- 镜像 digest：index `sha256:8877856012a9b722b2c5e56306d579b114ccb83816b96dcf213dcc86221489c5`；linux/amd64 manifest `sha256:070eba006ddf43503e819111daffcf36d94bdcb82e5aa9f5e9aca355b4e9c3d0`
- 生产预检（SQLite 备份副本、禁网、`SUK_WORKERS=0`）：通过；完整性 ok；torrents 50535、sources 11、source_rounds 550、source_items 64219、source_translations 31589、deferred 167（review_required 94 / sent 63 / expired 10）；无同站闸门
- 生产部署与只读验证：已部署 2026-12-22a（恢复点 `suk-pre-2026-12-22a.db`）；/api/health ok=true、torrents 50552、with_cover 42913；未登录 API 均 401。部署后发现全局 worker 退避被误用于所有来源状态（11 个启用来源全部显示 rate_limited），已在 v2026-12-22b 修正并重新部署
- 截图：13 张本地合成数据截图（1440x900 / 1024x768 / 834x1194 / 393x659 / 320x700）；生产截图以 v2026-12-22b 为准
