# v2026-12-23o — 版本工作台搜索命中与列表一致

发布日期：2026-12-24（Asia/Shanghai）

## 摘要

`v2026-12-23n` 的补丁发布：功能、迁移、字段契约与 UI 与 n 相同，修复一个版本工作台与列表筛选口径不一致的问题。

当某个 `code_key` 保留了来源写法（例如 `SDAM-188`，带分隔符），而用户在搜索框里输入 `SDAM188` 或 `SDAM-188` 时：

- 列表（`/api/feed`）用归一化后的番号 + 已验证别名能命中这一组，卡片正常显示；
- 版本工作台（`/api/codes/{code}` 的 `q` 过滤）只比较 `code_key.lower().startswith(norm)`，`sdam-188` 不以 `sdam188` 开头，于是「当前筛选命中 0」，与列表矛盾。

## 修复

- `backend/app/selector.py`：新增 `_code_matches_query()`，把库里的 `code_key` 去掉分隔符后再和 `normalize_query()` 的结果比较；FTS 与短查询两条分支都使用它。`query="SDAM188"`、`"SDAM-188"`、`"sdam-188"` 均可命中 `code_key="SDAM-188"` 的版本。
- `backend/tests/test_workmeta.py`：新增 `test_scope_versions_query_matches_code_key_that_keeps_source_separators`，覆盖三种写法与不匹配的查询。
- 没有 schema 迁移、配置变更、授权范围变化或上游请求。

## 验证

- 后端：`PYTHONPATH=. .venv/bin/pytest backend/tests -q` → **777 passed**。
- 前端：`pnpm --dir frontend test -- --run` → 24 files / 168 passed；`tsc --noEmit`、`build` 通过。
- Rust：`cargo fmt --all -- --check`、`cargo clippy --workspace --all-targets --all-features -- -D warnings`、`cargo test --workspace` 通过（24 tests）。
- 迁移矩阵：`python3 scripts/migration_matrix.py` → `ok: true`。
- 生产只读复核：`/api/feed?source_id=14&q=SDAM188` 与 `q=SDAM-188` 均 `total=1`；`/api/codes/SDAM-188?source_id=14&include_downloaded=true&q=SDAM-188` 的 `items` 由 0 变为 9，版本工作台与列表一致。

## 升级与回滚

- 继续使用不可变 digest：`HOST=... SSH_PORT=... scripts/upgrade.sh 2026-12-23o sha256:<CI_DIGEST>`。
- previous 为 `v2026-12-23n`；本版本仅代码与测试改动，无数据迁移，回滚到 n 不会丢数据。
- `v2026-12-23n` 的 tag、镜像与 release 保留不动；o 是新的独立 tag。
