# v2026-12-23t — 下载记录统一、筛选工作台与列表性能

发布日期：2026-12-25（Asia/Shanghai）

## 摘要

本版把「下载记录」从两组互相打架的筛选（`history` / `dls`）统一为一套语义：所有列表、计数、版本弹窗、历史 API、筛选 chip 与卡片小字都共用同一份已验证身份映射下的历史事实（`backend/app/history.py`）。筛选面板改成「草稿 → 应用」的工作台：打开时从已生效条件复制，改动只留在草稿里，点「应用筛选」才一次原子提交并回到第一屏。默认 48 条的列表查询在快照库上 p95 从 1805ms 降到 1022ms（−43.4%），仍按同一排序/分组语义。另补来源关系证据详情、JavBus 兜底写入事务一致性与 Rust 历史状态契约。无 schema 迁移。

## P0-1 下载记录：唯一历史事实

- 新增 `backend/app/history.py`：`attach(rows)` 为每行挂 `current_hash_seen`、`current_hash_confirmed`、`current_hash_completed`、`current_hash_state`、`work_history_exists`、`known_other_hash_count`、`ledger_only`、`unknown_hash_history`、`ambiguous`（并保留 `same_code_history` 兼容字段）。`scope(conn)` 生成同一口径的集合供 SQL 谓词使用。
- 列表/计数 SQL（`repo_list.list_torrents`）与 `selector.scope_versions` 的 `hide_exact_downloaded` / `hide_code_history` / `history=...` 改为读 `history.scope()` 的结果，不再用原始 `t.code_key` 逐行比较；verified 别名组（如 `SDAM-188` / `SDAM188`）共享同一份历史事实。
- `history` 过滤取值统一为 `in_qb | current | other | no_history | unknown | not_current`；旧 URL 显式迁移：`history=same_code_new` → `other`，`dls=exact` → `not_current`，`dls=history` → `no_history`，`showdl=0` → `no_history`；新旧值冲突时保留新值并在页面提示「不能同时满足」。
- 前端只保留一个「下载记录」下拉（7 项），删除「下载历史」第二组控件与 `dl` 状态；`feedFilters` 的 chip 改为「下载记录：…」。
- `GET /api/downloads/history` 每条记录带 `group`（`current` / `other` / `ledger`），响应带 `groups` 计数；`DownloadHistoryModal` 按「当前版本 / 其他已核实版本 / 仅台账」三段展示，来源列标注历史发送来源。
- 卡片主状态仍只描述当前 hash；小字提示改为「有其它版本记录（N）」「仅历史台账·版本未核实」「身份待核实」，均可点开只读历史弹窗。
- 边界：仅台账且 hash 为空时 `work_history_exists=true`、`ledger_only=true`、`known_other_hash_count=0`，不再出现「无历史」；`history=unknown` 覆盖歧义身份、仅台账与空 hash 三种「待核实」情况（`scope()` 对全库 key 做一次 `resolve_many` 找出全部歧义 key，只有带 history 过滤时才付出这份成本）。

## P0-2 筛选工作台（草稿 / 应用 / 取消）

- `FeedToolbar` 重写为 `committed` 快照 + `draft` 草稿：打开时从已生效条件初始化；改草稿不发请求、不改 URL；「应用筛选」一次原子 patch 并 `scrollTo(0,0)`；「取消」、✕、Esc 丢弃草稿；已应用条件的 chip 移除仍即时生效；「重置」只重置草稿（需再点应用）；底部固定「已修改 N 项」。
- 分组：浏览（视图/排序/做种数/体积/时间/年份）、下载记录、来源与作品属性（来源、评分）、显示偏好（密度/列数/标题/只看封面/所有版本/隐藏已浏览）。「抓取最新」与「复制筛选链接」移到工具栏图标按钮；标题语言移入显示偏好。
- 布局：>1024 桌面 popover 锚在工具栏下；561–1024 居中宽面板双列；≤560 全屏单列，`100dvh` + safe-area，body 独立滚动，底部按钮 ≥44px；打开期间 committed 变化时提示「条件已更新」并可重新同步。
- 平板首屏压缩：覆盖摘要改短行「当前作品 N · 版本 M」，其余统计折叠进 `.scs-extra`（≤900px 隐藏）；≤1024 收紧 discover/quick-views/工具栏/来源条的留白；平板竖屏（761–900px）默认两列。

## P0-3 列表性能

- 分组分页改为两步（`_grouped_page`）：先 `GROUP BY` + `COUNT(*) OVER ()` 取当页组键与总数，再只对当页组键做 `ROW_NUMBER()` 选代表行；不再对全部 4 万行做两套窗口。`_ROW_TAIL_SQL` 抽出 9 个相关子查询供两条路径复用。
- `identity._resolve_with` 支持 `index=(keys_set, by_norm)`，`resolve_many` 一次建索引；`numbering.normalize_query` 加 `lru_cache(65536)`。两者让每页的 attach 成本从约 0.25s 降到几毫秒级。
- 快照库基准（20 次温请求，同一 DB 副本）：default48 p50 1678→879ms、p95 1805→1022ms（−43.4%）；`sort=published` p95 −45.3%、`sort=first_seen` −37.3%、搜索 −33.5%、`source_id=14` −44.2%、`history=no_history` −39.6%；`all_versions` −7.7%。「温请求 <800ms」未达成（p50 879ms），列为本轮已知余量。
- 对比测试覆盖 22 组查询（分页、游标、排序、搜索、来源、history 各值、pref=all 等）的 total 与 hash 集合一致。

## P1-1 来源关系证据

- `attach_source_relations` 返回 `source_relations_total` 与 `source_relations_truncated`；卡片来源选择器显示「查看全部关系（共 N 个）」。
- 新增 `GET /api/torrents/{infohash}/relations?source_id=&limit=&offset=`（只读，分页）与 `SourceRelationsModal`：列出当前 hash 的各来源关系（来源 / 关系 / 大小·证据 / 发送前预检），说明「可发送」是静态预检、不是实时做种或发送授权；无可发送候选时列出已启用其它来源并提供「查看其他来源版本（只读）」（进入新的精确来源范围，不复用确认令牌）。

## P1-2 JavBus 兜底写入事务一致性

- `fallback.javbus_fallback` 的 `upsert_items` 与 `upsert_javbus_works` 合并进同一个 `db.atomic()`；事务内重新读取来源 `kind/enabled`，抓取期间被停用/撤销的来源不写入任何行（`authorization_revoked`），写入失败统一 `unavailable / persist_failed`，不留下半套数据。

## Rust 最小契约

- `rust/suk-core/src/history.rs`：`HistoryState`、`HistoryVerdict`、`SourceEvidence`、`SendReadiness`、`ConfirmationNeed` 五个枚举与 `HistoryFacts`、`history_verdict()`、`send_readiness()`、`confirmation_need()`、`OVERSIZE_THRESHOLD_BYTES`。
- `contracts/history-fixtures.json` 为中性 fixture（18 例），`backend/app/history.py` 提供同口径 Python 镜像，`backend/tests/test_history_contract.py` 与 `rust/suk-core/tests/history_contract.rs` 各自校验，防止两端漂移。

## 验证

- 后端 `PYTHONPATH=. .venv/bin/pytest backend/tests -q`：**818 passed**（含新增 `test_history_facts.py`、`test_history_contract.py`、`test_grouped_page.py`、兜底事务两条）。
- 前端 `pnpm test -- --run`：**27 files / 195 passed**；`pnpm exec tsc --noEmit` 通过；`pnpm run build` 通过。
- Rust `cargo test -p suk-core`：history_contract 4、identity_contract 1、javbus_contract 2 全部通过。
- 无 schema 迁移（`scripts/migration_matrix.py` 无错误）、无配置变更、qB 只读边界不变。

## 升级与回滚

- 升级：`HOST=root@108.62.161.95 SSH_PORT=8842 scripts/upgrade.sh 2026-12-23t sha256:<CI_DIGEST>`。
- 回滚：`scripts/rollback.sh` 回到 previous（s，digest `sha256:5d6d26e966526496b8a2107422b77422f7af46bf57dcc725381b24068acfd00d`）。
