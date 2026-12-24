# v2026-12-23k — JavBus 来源时间/体积证据修复与搜索补丁

发布日期：2026-12-24

## 摘要

修复 v2026-12-23j 之后自然轮次暴露的两处来源证据问题：JavBus 的 `shareDate` 被 `posted_at` 的刷新时间覆盖，以及旧十进制体积迁移后的 17 条误冲突。另修复带连字符番号的精确搜索与紧凑搜索。

## 变更

- `backend/app/repo.py`：`upsert_items` 的 non-JavDB 分支只在 `torrent_posted_at > 0` 时采用它，否则使用 `source_published_at` 或 `published_at`。JavBus 的 `torrent_posted_at=0` 不再被当作真实时间，`source_items.posted_at` 恢复为 shareDate。
- `backend/app/db.py`：新增一次性 `migration.javbus_evidence_v1`。仅对 `sources.kind='javbus'` 的既有 `source_items`：
  - 用单一 `time_raw` 恢复 `posted_at` / `time_kind` / `time_precision` / `time_source` 并清除误报的 `time_conflict`；
  - 对 `size_conflict=1` 且 `size_bytes` 等于同一 `size_raw` 二进制解析值的行清除误冲突；
  - 含 `|` 的冲突原始值、无法解析的值、其他来源与真实 0 均不处理。
- `backend/app/repo_list.py`：FTS 与短查询分支都追加原始 `code_key` 精确匹配；身份解析得到的单 key 也参与 `IN`，因此 `START-679`、`START679`、`ABF409` 等写法都能命中已存库的连字符 key。只做查询匹配，不改写 `code_key`、不合并记录。
- `backend/tests/test_source_coverage.py`：新增证据修复测试（时间与体积）、紧凑/原始番号搜索测试；后端全量 756 passed。
- 本轮未改变采集范围、频率、预算、授权、同站闸门、qB 写入边界或发送规则；未新增 Rust/前端运行时行为。

## 生产证据

- 自然轮次 2839（2026-12-24 09:30:59 +08）产生 47 条 JavBus 关系：`javbus_size_mismatch=0`、`javbus_time_ok=49`，但旧证据行出现 17 条 size_conflict 与 32 条 time_conflict。
- 只读副本预检确认：`migration.javbus_evidence_v1` 修复 time=47、size=17；source 14 的 47 条关系在修复后 `size_conflict=0`、`time_conflict=0`，体积 `conflict=0 / out_of_range=1 / in_range=46`，时间 `conflict=0 / trusted=47`。
- 来源 14 的覆盖与 feed 计数在修复后一致：只读副本预检时为 7 个作品组；部署后另一来源更新使一条记录的 `code_key` 变为 `START679`，来源 14 现为 8 个原始组、7 个逻辑组（START 别名组 9+1）。`include_downloaded=false` 时默认 7 组、`include_downloaded=true` 时 8 组，`preferred` 与 `all` 一致，`excluded=0`；coverage 与 feed 在两种开关下逐项一致。

## 升级与回滚

```bash
# 通过 Release image 发布 tag=2026-12-23k，从 Release/CI 取得 digest
HOST=root@your-server scripts/upgrade.sh 2026-12-23k sha256:<CI_DIGEST>
HOST=root@your-server scripts/rollback.sh
```

- 生产从 j 升级到 k；k 健康后 previous 为 j（不同 digest、已验证）。
- 发布继续使用不可变 digest、`.suk-release.json`、同 tag 不同 digest 拒绝与回滚安全闸。
