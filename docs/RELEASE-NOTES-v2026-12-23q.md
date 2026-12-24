# v2026-12-23q — 列表批量身份解析不再按「行 × 全部 key」重复归一化

发布日期：2026-12-24（Asia/Shanghai）

## 摘要

`v2026-12-23p` 的性能补丁：功能、字段、UI 与 p 相同，修复 feed 列表页在大 `limit` 下的耗时热点。

`identity.resolve_many()` 对每一行都调用一次 `_resolve_with()`，而 `_resolve_with()` 会遍历库里全部 `code_key` 并逐个 `normalize_query()`（正则 + fullmatch）。生产库约 1.7 万个 `code_key`，16 行就要归一化 54 万次——profile 显示 feed `limit=48` 的 2.0s 里约 1.4s 花在这里。

## 修复

- `backend/app/identity.py`：`resolve_many()` 现在先把库里的 `code_key` 归一化一次（`norm_map`），再传给每一行的 `_resolve_with()`；`resolve_alias()` 的单键路径不变。语义不变：verified / ambiguous / unresolved 的判定与返回的 `keys` 与逐键解析逐项一致。
- `backend/tests/test_alias_scope.py`：新增 `test_resolve_many_matches_single_resolution_and_precomputes_norms`，断言批量结果与 `resolve_alias()` 一致，并断言归一化次数不超过「库内 key 数 + 8×请求数」（不是 行数 × 库内 key 数）。
- 没有 schema 迁移、配置变更、授权范围变化或上游请求。

## 验证

- 后端：`PYTHONPATH=. .venv/bin/pytest backend/tests -q` → **779 passed**。
- 前端：24 files / 168 passed；`tsc --noEmit`、`build` 通过。
- Rust：fmt / clippy / test 通过（24 tests）。
- 迁移矩阵：`python3 scripts/migration_matrix.py` → `ok: true`。
- 隔离副本（生产备份迁移后，source 14）：`resolve_many(9 keys)` 207ms → 41ms；`list_torrents(limit=48)` 28ms。
- 生产只读复核：`/api/feed?source_id=14&include_downloaded=true&preferred=all&limit=48` 的服务端 `x-response-time` 从 ~2.9s 降到 ~0.9s（同机同负载下对比，见交付报告）。

## 升级与回滚

- `HOST=... SSH_PORT=... scripts/upgrade.sh 2026-12-23q sha256:<CI_DIGEST>`。
- previous 为 `v2026-12-23p`；仅代码与测试改动，无数据迁移，回滚不丢数据。
- p 的 tag、镜像与 release 保留不动。
