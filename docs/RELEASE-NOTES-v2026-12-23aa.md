# v2026-12-23aa — JavBus 作品资料闭环：缺磁力索引不再阻挡资料、字段级合并、来源作品资料工作台

发布日期：2026-12-25（Asia/Shanghai）

## 摘要

本版解决 JavBus API 集成的两个已确认缺陷，并把「作品资料」做成可浏览、可追溯的本地工作台：

- **A：合法作品资料不再被版本内部索引阻挡**。此前详情匹配后先检查 `gid`/`uc`，缺任一就抛 `detail_structure_unknown`，`_work_meta()` 永不执行，上游允许为 null 的字段导致有效详情无法形成独立资料。现在先构建并保存作品资料，缺索引只跳过磁力阶段并单独记 `javbus_versions_blocked`（不抛错、不造版本、不扩大请求）。
- **B：部分详情不再擦掉可信历史资料**。`upsert_javbus_works` 改为字段级合并：只有 `valid`/`empty`/`excluded` 的新观测可以替换旧值；`missing`/`invalid`/`unknown`/`conflict` 只写 `attempt_status`/`attempt_at`。显式空数组（如 `similarMovies: []`）仍权威清空关系；被截断的列表（>40 关联、>20 演员、>20 标签）与旧值取并集，不整组删关系/属性。`metadata_revision` 只在合并后的 `canonical_hash` 变化时 +1。
- **P0 来源作品资料工作台**：来源健康工作台和种子库卡片来源选择器都能打开只读作品资料视图，支持本地搜索、按元数据状态筛选、有界分页、字段证据（为何不完整 / 最近一次尝试）、本地版本证据、空态/失败/取消/重试；1024 双栏、834 单列钻取、手机列表→详情→返回，44px 触控、safe-area、320 无溢出。

本轮没有发起真实抓取、下载、发送、生产搜索或人物资料请求；没有新增授权范围、频率预算或发送资格。

## 后端修复与改动

### A：作品资料与版本条件解耦（`backend/app/sites_javbus.py`）

- `fetch()`：详情身份匹配后先 `_work_meta(movie, detail)`、作品去重入 `works`、`javbus_details_ok` 计数，再检查 `gid`/`uc`；缺索引时 `_bump(javbus_versions_blocked)` 并 `continue`，不抛 `detail_structure_unknown`、不请求磁力、不造版本行。
- `fetch_work()`：同样先构建 `work`；缺 `gid`/`uc` 或磁力响应结构不符时返回 `{"ok": false, "reason": "detail_structure_unknown", "items": [], "work": work}`，作品资料仍可被调用方保存（`no_magnet` 保持原有返回）。
- `_STAT_KEYS` 新增 `javbus_versions_blocked`；`_movie_list` 保留 `tags_known`/`tags_truncated`（区分「没给 tags」与「tags 是空数组」）。
- 字段观测状态区分：`genres`/`stars`/`similar_movies`/`list_tags` 的 `[]` 记 `empty`（权威空），`None` 记 `missing`；列表被截断时 `truncated=True`；`similarMovies` 只有无效条目时记 `invalid` 并写原因「关联作品无有效 ID」。
- 不新增请求、不猜索引、不替换作品身份；身份不匹配/授权撤销/阻塞原因仍按原逻辑拒绝。

### B：字段级合并（`backend/app/workmeta.py` + `backend/app/repo.py`）

- `FIELD_STATUSES` 新增 `empty`；新增 `AUTHORITATIVE_STATUSES = ("valid","empty","excluded")`、`field_merge(new, old, truncated)`、`merged_metadata_status(...)`、`property_identity(...)`（稳定 ID 或 legacy name_key，不编造 ID）。
- `merge_work(old, new, now)`：逐字段裁决（新权威→新值；旧权威→保留旧值并保留其 `observed_at`/`revision`；否则存新值）；每字段都写 `attempt_status`（本次观测）/`attempt_at`；标量字段按同一裁决取值；属性按 role 组替换/保留/并集；`tags`/`similar` 按 `keep_list`（权威清空 / 截断并集 / 替换）；`metadata_status` 由合并后的 `date`+`video_length` 与新旧状态共同决定。
- `upsert_javbus_works`：先 `_load_work_for_merge` 读旧行与子表（properties/tags/similar/fields），`merge_work` 合并后再算 `canonical_hash` 决定 `metadata_revision`（等值不增）；`source_works` 新增 `attempt_status`/`attempt_at`；`source_work_fields` 新增 `truncated`/`attempt_status`/`attempt_at`；`observed_at` 保留所存值的时间。
- 子表按合并结果重建（与既有策略一致），`source_work_versions` 仍只在 `source_items` 存在该 hash 时链接；`similarMovies: []` 仍会删除关系（既有政策保持）。

### 迁移与兜底

- `backend/app/schema.py`：`source_works` 加 `attempt_status TEXT, attempt_at INTEGER`；`source_work_fields` 加 `truncated INTEGER NOT NULL DEFAULT 0, attempt_status TEXT, attempt_at INTEGER`。
- `backend/app/db.py`：新增 `_migrate_javbus_workmeta_v2(conn)`（`PRAGMA table_info` + `ALTER TABLE ADD COLUMN` 幂等补列），在 `_migrate_javbus_workmeta_v1` 之后调用。
- `backend/app/fallback.py`：`fetch_work` 未 ok 但带 `work`（`detail_structure_unknown` / `no_magnet`）时仍落 metadata-only 作品资料（不造版本、不发送），事务内复核来源授权，响应标 `fallback_metadata_only=1`。
- `backend/app/feed.py`：`javbus_versions_blocked > 0` 且本轮无新增版本时轮次结果记 `ok_metadata`，不误标 `partial`；`partial_error` 仅由详情/磁力失败触发。
- `backend/app/sources.py` 统计白名单、`backend/app/source_health.py` 外部覆盖块、前端 `STAT_LABEL` 增加 `javbus_versions_blocked`。

## P0 来源作品资料工作台

### 后端 API（`backend/app/repo_list.py`、`backend/app/api/sources.py`）

- `GET /api/sources/{source_id}/works` 新增 `status`（`detail`/`partial`/`list_only`/`backfill_partial`，非法 400 `invalid work status`）与 `summary`（`total`/`by_status`/`with_versions`/`metadata_only`/`filtered_total`，口径为来源 + 当前 q/role/property_id/metadata_only 过滤范围）、`status_options`、`status_labels`；字段证据新增 `observed_at`/`attempt_status`/`attempt_at`/`truncated`。
- 新增 `GET /api/sources/{source_id}/works/{work_key}`：单个作品的资料、字段证据、属性/标签/关联与本地版本行（只读快照），404 `work not found`；响应附 `capabilities`/`field_labels`/`status_labels`。
- 全部只读：不访问上游、不创建版本、不授予发送资格；同 ID 不同来源严格隔离。

### 前端（`frontend/src/components/SourceWorkbenchModal.tsx` 等）

- 新增 `SourceWorkbenchModal`：左侧/列表按状态 tab 过滤、本地搜索（防抖）、有界分页（已加载 / 总数）、每项展示标题、work_id、发售日、元数据状态、版本数与属性；右侧/详情展示字段证据表（状态、来源、原因、原始值、`observed_at`、最近尝试 `attempt_status`/`attempt_at`、截断标记）、属性/标签/关联与本地版本；含「资料为何不完整」空态、加载失败重试、取消过时请求、切换来源清空旧结果。
- 入口：`SourceHealthPanel` 的「打开作品资料工作台」与每项「查看作品资料」；`TorrentCard` 来源选择器里的「查看该来源作品资料」；`FeedPage` 持有并渲染弹窗。
- 响应式：≥1024px 双栏；<1024px 单列钻取（列表→详情→返回）；≤640px 全屏、状态 tab 横向滚动、字段证据表可横向滚动、44px 触控、safe-area、320 无横向溢出。
- `frontend/src/api.ts` 新增 `sourceWork(sourceId, workKey, {signal})`；`frontend/src/types.ts` 扩展 `SourceWork`/`SourceWorksResponse`（`summary`/`status_options`/`status_labels`/字段证据 attempt 字段）与 `SourceWorkDetailResponse`。

## Rust 契约（`suk-core::workmeta`）

- 新增 `rust/suk-core/src/workmeta.rs`：`FieldStatus`（8 值）、`MergeWinner`、`FieldMerge`、`decide(new, old, truncated)`、`MetadataStatus`、`merged_metadata_status(...)`、`PropertyIdentity`/`property_identity(...)`，与 Python `field_merge`/`merged_metadata_status`/`property_identity` 同输入同输出。
- 共享 fixture `contracts/javbus-fixtures/workmeta-cases.json`（`javbus_workmeta_v1`：65 个字段合并用例、120 个元数据状态用例、5 个属性身份用例）；`backend/tests/test_workmeta_contract.py` 与 `rust/suk-core/tests/workmeta_contract.rs` 断言同一 fixture，语义分歧 CI 即失败。
- Rust 仍不参与网络、写库、授权或发送；`canonical_hash` 与持久化路径仍只在 Python。

## 发布工具：多字母 tag 后缀

- `2026-12-23aa` 的两位字母后缀此前会被发布链路拒绝（`.github/workflows/release.yml` 的 tag 校验只允许单字母后缀，`Release image` 报 `invalid release tag: 2026-12-23aa`）。本版把校验放宽为 `[a-z]+`，并同步 `scripts/upgrade.sh`、`scripts/rollback.sh`、`scripts/release.sh`、`scripts/release_remote.py`、`scripts/rollback_gate.py`（含嵌入 upgrade/rollback 的 base64 闸门副本）。
- 版本先后比较改为「日期 → 后缀长度 → 后缀」的键（`2026-12-23z` < `2026-12-23aa`），避免多字母后缀在同一天里被字符串比较误判为更旧（`rollback_gate` 的 `min_safe`/`AUTH_CONTRACT_MIN`/`OP_PROTECT_MIN` 判断与 `release_remote.valid_release` 同步）。
- 测试：`backend/tests/test_rollback_gate.py` 增加多字母后缀接受与先后顺序用例；`backend/tests/test_release_remote.py::test_canonical_tag_and_valid_release` 增加 `2026-12-23aa`、`2026-12-23AA` 与 `tag_order` 断言。

## 文档与契约

- `docs/JAVBUS-FIELD-MATRIX.md` 与 `backend/app/javbus_field_inventory.json`：新增 8 个字段状态、`empty` 与 `missing` 区分、`AUTHORITATIVE_STATUSES`、`merge_policy`（权威覆盖 / 尝试单列 / 截断并集 / 修订号 / 版本解耦）。
- `docs/RUST-ROADMAP.md` 追加 v2026-12-23aa 作用域说明；`docs/ARCHITECTURE.md` 追加第 35 节；`docs/DEPLOY-REMOTE.md` 版本链更新。

## 验证

- 新增 `backend/tests/test_workmeta_merge.py`（10 例：A 场景 fetch/fetch_work 缺索引、完整→部分→完整合并、显式空清空、截断并集、重复观测不增修订、源级隔离、works 列表/详情 API）与 `backend/tests/test_workmeta_contract.py`（5 例）。
- 后端全量：**842 passed**；Rust `suk-core`：`cargo test --locked`、`cargo clippy -D warnings`、`cargo fmt --check` 通过；前端全量：**28 files / 210 passed**，`tsc --noEmit`、`pnpm run build` 通过。
- 本地只做轻量验证；全量测试/构建由 GitHub Actions 执行。

## 升级与回滚

```bash
HOST=<HOST> SSH_PORT=<SSH_PORT> scripts/upgrade.sh 2026-12-23aa sha256:<CI_DIGEST>
HOST=<HOST> SSH_PORT=<SSH_PORT> scripts/rollback.sh   # 回到上一个已验证版本（z）
```

previous 为 v2026-12-23z（digest `sha256:2440cb2a8227ce26b00e0f6f54f2b650917f7cfcb881cd09eac0d264752a41cc`）。
