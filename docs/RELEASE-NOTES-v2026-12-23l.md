# v2026-12-23l — 真实读快照、来源证据审计与别名作用域隔离

发布日期：2026-12-24

## 摘要

v2026-12-23l 把来源覆盖与列表读取放进显式只读 SQLite 快照，补齐来源自己的番号投影与证据修订审计，并把「浏览别名」与「已授权发送」的番号作用域分开。前端在来源筛选、覆盖解释、来源工作台和版本弹窗中展示同一口径；发布继续使用不可变 digest、同 tag 不同 digest 拒绝与失败回滚。

## 变更

### 读取快照与接口口径

- `backend/app/db.py` 新增 `read_snapshot()`：进入后先 `PRAGMA query_only=ON`，显式 `BEGIN` 并执行一次读，保证块内所有 SELECT 看到同一 SQLite 快照；异常回滚，退出关闭连接。同一 asyncio task 内嵌套复用；子 task 获得独立连接；`atomic()` 在快照内直接拒绝，避免把只读块变成写事务；`session()` 在快照内加入只读连接，写操作由 `query_only` 失败。
- `snapshot_info(conn)` 返回快照打开时的 `as_of` 与 `data_version`，避免查询结束后才取时间导致「统计时间」与快照不一致。
- `repo_list.source_coverage` 的全部聚合、身份解析、视图计数与 `list_torrents` 调用都在同一快照内完成。返回 `as_of`、`data_version`、`views_consistent`、`source_groups`、`projection_changed_relations`；`funnel` 的差值不再用 `max(0, …)` 掩盖不满足单调关系的场景，无法计算时返回 `null`。
- `source_groups` 按 `source_items.source_code_key` 统计来源自己的原始番号组；`groups` 仍是全局 `torrents.code_key` 投影组；`logical_groups` 是已验证别名折叠后的全来源逻辑组。三个单位不互相冒充。
- `GET /api/sources/{id}/coverage` 回显有效 `window_anchor`、显式 `false`/`0`、`preferred` 与 `selected`，并返回 `query_signature`；`watch` 只回显用户/修订，不返回 qB hash 或 token。
- `GET /api/feed` 在同一个 `read_snapshot()` 中完成列表、来源证据叠加与身份解析，返回 `as_of`、`data_version`、`query_signature`。ETag 排除 `as_of`，避免快照打开时间造成缓存抖动。feed 与 coverage 仍是两个 HTTP 请求：各自返回自己的 `query_signature`；`data_version` 是连接本地诊断值，不能跨请求比较。筛选/锚点一致时也只能标注「独立采样」；需要同快照必须在同一请求/连接内读取。

### 来源证据与迁移审计

- `source_items` 新增 `source_code_key`：来源自己看到的番号 key。`repo.upsert_items` 写入并在 `ON CONFLICT` 时只在非空且变化时更新；`apply_source_evidence` 与 `/api/feed` 暴露 `source_code_key` 与 `projection_changed`。其他来源改写全局 `torrents.code_key` 时，来源原始组不再漂移。
- `db._migrate_javbus_evidence_v1` 的修复条件要求 `posted_at`、`time_conflict`、`time_kind`、`time_precision`、`time_source` 全部一致才视为无需修复；修复保留原始 `time_raw`，记录前后值与原因，并写入 `audit_events`（action `javbus.evidence.repair`，revision `javbus_evidence_v1`，scope `sources.kind='javbus'`，最多 40 条样本）。
- `db._migrate_javbus_size_evidence` 只更新与 `source_items.source_id` 完全相同的 `torrents` 行；不再用 `kind='javbus'` 子查询误伤其他合法同 kind 来源。修复样本包含 `source_id`、`infohash`、`before`、`after`、`size_raw` 与 revision。
- 旧版本只留下 `migration.javbus_evidence_v1` 标记而没有审计事件时，l 首次启动会补写一条 `audit_recovered_from_marker` 审计，只记录标记中的计数并明确说明旧样本不可恢复；重复启动不重复写入。
- JavBus `shareDate` 按日精度跨轮次保持稳定：同一日重复 upsert 不产生冲突；来源日期变化时保留首次观测、置 `time_conflict=1`，`time_raw` 用 `|` 保留两值。`reconcile_time` 的真实冲突、未知与代理时间规则不放宽。

### 身份与授权作用域

- `selector.version_rows(..., exact_key=...)` 与 `resolve_candidate` 使用精确 key，不再默认把 `normalize_query(raw)` 与 raw 两个 key 一起带入发送路径。
- `deferred` 的浏览/预览仍可使用已验证别名；确认时保存所选版本自己的 exact `code_key` 到 `auth_code_key`。候补复检与发送前复核使用 exact key，不把 browse `alias_keys` 拼入授权范围。
- 旧 `work_code` 记录若保存的是 normalized `auth_code_key`，通过 `selected_hash` 对应的 `torrents.code_key` 恢复该 hash 自己的 exact key；证明不了时 fail closed，不向兄弟别名组扩展。旧记录不会被删除或自动改写成新授权。

### 前端

- `FeedPage` 覆盖条改为「当前原始分组 / 来源逻辑作品（全来源）/ 独立版本 / 来源关系」，展开解释全局投影、来源原始组、当前筛选与已下载/优选排除；覆盖请求有 loading、错误重试与旧响应取消，切换来源/筛选时不会用旧响应覆盖新状态。
- `SourceHealthPanel` 的来源工作台增加「来源原始组 / 全局投影组 / 逻辑组（全来源）/ 当前筛选命中」、投影改写关系数、`as_of` 与 `views_consistent`；显示最近真实尝试/成功、本轮实际新增/更新、下次最早允许/计划/当前阻塞、本轮证据质量与最近 3 轮对比。缺失值显示「本轮未记录 / 尚未记录 / 未知」，不显示 0。
- `VersionsModal` 区分「当前筛选命中（含已确认别名，只读）」与「当前原始组」，说明只读别名不会扩大发送范围；版本行显示来源 key 与投影改写。
- 样式与测试更新；平板/手机沿用紧凑布局。

## 验证

- 后端：`pytest backend/tests -q` → 769 passed。
- 前端：`pnpm --dir frontend test -- --run` → 24 files / 164 passed；`tsc --noEmit` 与 `build` 通过。
- Rust：`cargo fmt --all -- --check`、`cargo clippy --workspace --all-targets --all-features -- -D warnings`、`cargo test --workspace` 通过（24 tests）。本版本没有新增 Rust 运行时路径，R1a 仍默认关闭。
- 快照测试：两连接并发 writer 在快照内不可见、退出后可见；只读块写失败并恢复；嵌套复用；子 asyncio task 独立；快照内 `atomic()` 拒绝。
- 证据测试：JavBus 同一 share day 两轮稳定、日期变化保留冲突与双 raw、旧标记审计只补一次、精确 source_id 不误改另一 JavBus 来源、`source_code_key` 不随其他来源投影变化。
- 作用域测试：verified alias 可浏览两个原始组，exact key 各只含自身；`resolve_candidate` 不借兄弟证据；确认保存 chosen exact key；旧 normalized 授权只绑定 selected hash 的 exact key。

## 性能（隔离副本，15 runs）

生产 k 备份副本（source 14，47 条关系）上使用当前代码：

| 场景 | SQL 数 | p50 | p95 | 快照持有 | Python peak |
| --- | ---: | ---: | ---: | ---: | ---: |
| coverage | 20 | 223.62 ms | 251.26 ms | 234.53 ms | 2.49 MiB |
| feed（快照内列表+证据+身份） | 14 | 201.48 ms | 219.25 ms | 202.15 ms | 2.56 MiB |
| source_health | 39 | 315.63 ms | 326.38 ms | — | 0.60 MiB |

同副本写入 1000 行耗时 0.123 s（约 8161.5 rows/s）。生产 k 容器内只读基线（同环境、15 runs）为 coverage p50 513.57 ms / p95 569.23 ms、feed p50 476.31 ms / p95 590.28 ms；本地副本与生产容器缓存/负载不同，不能直接当作优化幅度。部署后的同环境读数见交付报告。

## 升级与回滚

```bash
# 通过 Release image 发布 tag=2026-12-23l，从 Release/CI 取得 digest
HOST=root@your-server scripts/upgrade.sh 2026-12-23l sha256:<CI_DIGEST>
HOST=root@your-server scripts/rollback.sh
```

- 发布继续使用不可变 digest、`.suk-release.json`、同 tag 不同 digest 拒绝与回滚安全闸。
- 首次启动会新增 `source_items.source_code_key` 列并回填；旧 k 数据在只读副本上验证 integrity 与二次幂等。若旧版本回滚，新增列不影响旧代码读取；回滚仍需停服务并运行安全闸。
- 旧候补授权通过 selected hash 的 exact key 兼容；不能证明的旧记录 fail closed，需用户重新预览确认，不会自动扩权。

## 已知限制

- 本轮未触发上游采集；自然轮次与 k 部署后的调度计划保持不变。l 部署后生产最新自然轮次仍是 2026-12-24 09:30:59 的 2839，下一轮计划 15:30:59 尚未发生。
- 覆盖与 feed 是两个 HTTP 请求；`data_version` 不能跨请求对账。即使筛选与锚点一致，也只能视为独立采样；不能仅凭同一页面声称同快照。
- 逻辑组计数是全来源口径；当前筛选下的逻辑组未单独计算，界面明确标注。
- `funnel` 在非单调筛选（显式已下载、qB history、关注、新发现等）下可能返回 `null`；这是不适用，不是 0。
- 性能数字来自隔离副本、生产 k 基线及 l 部署后的同环境 API 读数；生产 l 的 p50/p95 读取时间已写入交付报告，数据量与后台负载不同，不能直接归因。
