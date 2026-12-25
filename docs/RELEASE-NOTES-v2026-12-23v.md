# v2026-12-23v — 下载记录新筛选值进入 scope 指纹与来源覆盖统计

发布日期：2026-12-25（Asia/Shanghai）

## 摘要

t 把「下载记录」筛选统一为 7 个值（`in_qb` / `current` / `other` / `no_history` / `unknown` / `not_current`，兼容 `same_code_new`），但两处旧白名单仍只认 r 时代的 3 个值：

- `smart.normalize_scope()`（一键发送的 scope 指纹）会把 `current`/`other`/`unknown`/`not_current` 当成空值丢弃 → 用户按「其他版本历史」筛选后点发送，服务端选版窗口仍按「不限历史」计算，选版范围与列表不一致。
- `GET /api/sources/{id}/coverage` 同样丢弃新值 → 来源覆盖条在历史筛选下仍显示未筛选的「当前作品」数（实测：`?src=14` + 其他版本历史，列表 16 条而覆盖条仍写 26）。

本版把两处白名单统一为 `smart.HISTORY_FILTERS`（7 值），只影响筛选语义的传递，不改数据、不改发送授权、不新增写入路径。无 schema 迁移。

## 修复

- `backend/app/smart.py`：新增 `HISTORY_FILTERS = ("no_history", "same_code_new", "in_qb", "current", "other", "unknown", "not_current")`，`normalize_scope()` 的 `history` 白名单改用它（仍保留 `same_code_new` 作为 `other` 的兼容别名）。
- `backend/app/api/sources.py`：`get_source_coverage` 的 `history` 白名单改用 `smart.HISTORY_FILTERS`。
- `backend/tests/test_history_facts.py`：新增 `test_scope_and_coverage_accept_unified_history_values` —— 7 个值均保留在 `normalize_scope` 输出里；同一来源下 `history=other/current/no_history/unknown/not_current` 的 `views.total` 与 `filters.history` 一致（不再被静默丢成空值）。

## 未变

- 列表/计数 SQL、selector、历史 API、卡片徽章、版本弹窗的过滤与分组语义不变（t 已落码）。
- 发送前核验、确认 token、qB 边界不变；不新增 qB 写入路径。

## 验证

- 后端 `PYTHONPATH=. .venv/bin/pytest backend/tests -q`：**819 passed**。
- 前端无改动（t/u 的 195 passed、tsc、build 继续有效）。
- 生产只读：`/api/sources/14/coverage?history=other&include_downloaded=true` 的 `views.selected` 与 `/api/feed?src=14&history=other` 的 total 一致；scope token 指纹随 history 变化。

## 升级与回滚

- 升级：`HOST=root@108.62.161.95 SSH_PORT=8842 scripts/upgrade.sh 2026-12-23v sha256:<CI_DIGEST>`。
- 回滚：`scripts/rollback.sh` 回到 previous（u，digest `sha256:17ebf87baecad3f496b04de99449720578769c926daae9d2239a1a2eddae27de`）。
