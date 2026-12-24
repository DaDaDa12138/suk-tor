# v2026-12-23h — 来源覆盖同口径、身份别名与不可变发布回滚

发布日期：2026-12-24

## 摘要

本版本让「来源工作台 / 来源筛选 / 版本弹窗」对同一来源使用同一套口径与同一个 SQLite 快照，补上既有番号别名的只读证据解释，并把 JavBus 游标与入库放进同一事务；发布侧改用不可变 digest 与可验证的 previous，修复同 tag 重部署覆盖上一版本的问题。

## 主要变更

### 1. 来源覆盖同口径

- `GET /api/sources/{id}/coverage` 与 `repo_list.source_coverage` 在单个 `db.atomic()` 读事务内统计：来源关系、distinct hash、原始作品组、已确认逻辑组、全部/优选/未入选/当前命中，以及含已下载与默认视图。
- 过滤参数沿用 feed 的 query/filter contract；显式 `false`/`0` 会回显，不再被 `clean` 丢弃；`days` 在没有显式锚点时只固定一次 `window_anchor`。
- 新增互斥漏斗：用户筛选排除、隐藏已下载、优选口径排除、当前视图再排除；体积（冲突/未知/区间外/区间内）、时间（可信/未知/冲突）与活跃度（未知/已知）保持独立维度，不相加。
- 来源筛选后直接显示「当前可见作品 / 来源记录 / 独立版本」；展开「为何数量不同」可看到原始组、逻辑组、默认/筛选/已下载/优选/当前视图差异及身份别名计数。
- 非法 `preferred`、`sort`、`cover`、`min_size > max_size`、`min_rating > max_rating` 等返回 4xx，不再静默忽略。

### 2. 作品身份别名（只读）

- 新增 `backend/app/identity.py`：根据既有 `code_key` 的归一化、`code` 与标题证据判定 `verified` / `ambiguous` / `unresolved`；任一冲突或证据不足都不合并。
- `START-679` / `START679` 这类已确认别名在列表搜索、`/api/codes/{code}`、`/api/codes/{code}/live`、版本弹窗与关注中共享同一解释；原始行、`code_key`、授权与发送范围保持不变。
- ambiguous 只提示「可能重复，待核验」，不任意挑一个、不批量 UPDATE、不删除记录。

### 3. JavBus 刷新与检查点

- 游标改为与 `upsert_items` 同一 SQLite 事务提交；提交失败抛 `persist_failed` 并回滚本轮 items，避免「已入库但进度丢失」。
- 游标指纹增加启用状态、外部 API、参数摘要与授权/凭据修订；修订变化即失效重扫。
- 有界修复旧十进制体积证据：仅对 `sources.kind='javbus'` 且 `size_conflict=1` 的 `source_items`，当旧 `size_bytes` 等于同一 `size_raw` 的十进制解析时，改为 1024 进制并清冲突；若该源是 torrent 主来源，同步修正 `torrents.size_bytes`。其他来源、实测真 0 与缺失值不动。

### 4. 不可变发布与回滚

- 生产镜像改为 `nick404/suk@sha256:...`；`.suk-release.json` 保存 current/previous 的 tag、digest、image_id，并同步 `.suk-image*` / `.suk-previous*` 兼容文件。
- 同 tag 同 digest 仅重启且不推进 previous；同 tag 不同 digest 在停止服务前拒绝；新 tag 新 digest 健康后才把 current 设为 previous。
- 失败升级只回滚到与失败目标 digest 不同、≥最低安全版本、通过停服务/回滚闸/健康检查的目标；无可靠目标时停服务并保留原状态。
- `scripts/release.sh` 只产出 `candidate-...` 候选；正式 tag 与镜像由 GitHub Actions `Release image` 在完整 CI 通过后发布，workflow 拒绝移动已存在的 tag，Release 记录实际 digest。
- `v2026-12-23g` 的 `.suk-previous` 与 `.suk-image` 相同，旧文件不视为可信 previous；首次升级到 h 时从 `.suk-image`、运行容器与本地 tag 的 RepoDigests 推导 current，previous 置空，h 健康部署后 g 才成为「不同的已验证上一版本」。

### 5. Rust 契约（只读）

- `suk-core::identity` 镜像身份别名三态与证据不变量；`contracts/identity-fixtures/alias-cases.json` 为 Python/Rust 共用中性 fixture。
- 仍为纯解析/只读，不联网、不写库、不参与排序或发送；R1a 默认关闭，Python 保持生产主路径。

## 数据库迁移

- 新增 `torrents.seeders_known`（v2026-12-23g 已有）与旧 JavBus 十进制体积证据的有界修复；无新增表。
- 迁移在启动时幂等执行；修复只匹配 `sources.kind='javbus'`、`size_conflict=1` 且 `size_raw` 十进制解析与旧值一致的行。
- 不批量改写 `code_key`，不自动合并别名，不改变授权/发送范围。

## 验证

- 后端：`753 passed`（含覆盖快照/显式 false/无效参数、身份别名、游标原子性/恢复/修订失效、发布回滚失败路径）。
- 前端：`159 passed`（24 文件），`tsc --noEmit` 与 `pnpm build` 通过。
- Rust：`cargo fmt --all -- --check`、`cargo clippy --workspace --all-targets --all-features -- -D warnings`、`cargo test --workspace` 通过（24 个测试）。
- 生产验证与五视口截图见交付包 `05-生产验证.md` 与 `screenshots/`。

## 升级与回滚

```bash
# 1. 先通过 CI 发布镜像（tag=2026-12-23h），从 Release 或 CI 输出取得 digest
# 2. 按 digest 升级；必须提供 EXPECTED_DIGEST
HOST=root@your-server scripts/upgrade.sh 2026-12-23h sha256:<CI_DIGEST>
# 3. 回滚到上一个已验证且不同的安全版本
HOST=root@your-server scripts/rollback.sh
```

- 首次从 g 升级到 h 时，`.suk-release.json` 会从旧 `.suk-image` 与运行容器推导 current；previous 为空，部署 h 健康后才写入 g。
- 不要手工把 `.suk-previous` 改成未经核验的 tag，也不要用 `latest` 或本地候选镜像升级生产。
- 回滚前会停止 `suk` 并运行回滚安全闸；若目标不满足最低安全版本/schema/授权门槛，会停服务而不是降级。

## 已知限制

- 别名判定只基于本地既有番号/标题/`code` 证据；未做全库归一化，不证明所有潜在重复都已发现。
- `START679` 这类旧 JavDB 记录的 `code_key` 仍保留原样；已确认别名只在受控浏览路径展示为同一逻辑组。
- 生产 source 14 的 32 条旧十进制体积冲突需在 h 启动迁移后核验；若出现其他来源/缺失值不匹配，迁移不会越界修复。
- 发布回滚的故障演练使用隔离目录与 mocked docker；生产回滚未在真实生产制造故障。
