# v2026-12-23n — 作品属性筛选无来源时的参数绑定修复

发布日期：2026-12-24（Asia/Shanghai）

## 摘要

`v2026-12-23m` 的补丁发布：功能、迁移、字段契约与 UI 与 m 相同，修复一个在真实生产发现的 500 缺陷。

`GET /api/feed?work_prop=<role:property_id>` 在**没有** `source_id` 时，查询构造仍然把 `work_prop` 分支的参数压进绑定列表，随后用 `0 = 1` 丢弃该分支；COUNT 查询出现「1 个占位符、4 个参数」，返回 `sqlite3.ProgrammingError` / HTTP 500。带 `source_id` 的筛选、`work_prop` 非法 token 的 400 与其它路径不受影响。

## 修复

- `backend/app/repo_list.py::list_torrents`：`work_prop` 分支参数改用局部 `branch_params`，只有在 `bad` 为假（来源存在且所有 token 合法）时才并入查询参数；`bad` 为真时保持 fail-closed 的 `0 = 1`，不再遗留未使用的绑定。
- `backend/tests/test_workmeta.py`：新增无 `source_id` + 合法 token 的 API 用例，断言 200、`total=0`、`items=[]`（不是 500，也不会跨来源匹配）。
- 没有 schema 迁移、配置变更、授权范围变化或上游请求。

## 验证

- 后端：`PYTHONPATH=. .venv/bin/pytest backend/tests -q` → **776 passed**。
- 前端：`pnpm --dir frontend test -- --run` → 24 files / 168 passed；`tsc --noEmit`、`build` 通过。
- Rust：`cargo fmt --all -- --check`、`cargo clippy --workspace --all-targets --all-features -- -D warnings`、`cargo test --workspace` 通过（24 tests）。
- 迁移矩阵：`python3 scripts/migration_matrix.py` → `ok: true`（v2026-12-17c/f/i/k 全部通过）。
- 生产只读复核：`GET /api/feed?work_prop=star:abc`（无 source）由 500 变为 200 / `total=0`；带 source 的 `genre:g1`、非法 token 400 与 m 一致。

## 升级与回滚

- 继续使用不可变 digest：`HOST=... SSH_PORT=... scripts/upgrade.sh 2026-12-23n sha256:<CI_DIGEST>`。
- previous 为 `v2026-12-23m`；本版本仅代码与测试改动，无数据迁移，回滚到 m 不会丢数据。
- `v2026-12-23m` 的 tag、镜像与 release 保留不动；n 是新的独立 tag。
