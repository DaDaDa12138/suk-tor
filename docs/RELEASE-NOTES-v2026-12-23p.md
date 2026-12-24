# v2026-12-23p — 版本弹窗拿到磁力记录与 HD/字幕三态

发布日期：2026-12-24（Asia/Shanghai）

## 摘要

`v2026-12-23o` 的补丁发布：功能、迁移、字段契约与 UI 与 o 相同，修复版本工作台的行没有把 `magnet_id`、`is_hd`、`has_subtitle` 交给前端的问题。

`source_items` 已保存这三个字段（`is_hd`/`has_subtitle` 为 1/0/NULL 三态），`/api/codes/{code}` 的行也经 `apply_source_evidence()` 拿到了值，但 `api/feed.py::serialize()` 没有输出它们——版本弹窗因此对所有版本都显示「HD 未知 · 字幕未知」，磁力记录也不显示，等于三态功能没有生效。

## 修复

- `backend/app/api/feed.py::serialize`：输出 `magnet_id`、`is_hd`、`has_subtitle`（NULL 保留为 `null`，不用 `false` 代替未知）。feed 与 `/api/codes/{code}` 共用这个序列化，两个入口一致。
- `backend/tests/test_workmeta.py`：新增 `test_codes_versions_expose_magnet_id_and_tristate_flags`，断言 `/api/codes/FLAG-001` 的版本行返回 `magnet_id="m-1"`、`is_hd=1`、`has_subtitle=0`。
- 没有 schema 迁移、配置变更、授权范围变化或上游请求。

## 验证

- 后端：`PYTHONPATH=. .venv/bin/pytest backend/tests -q` → **778 passed**。
- 前端：`pnpm --dir frontend test -- --run` → 24 files / 168 passed；`tsc --noEmit`、`build` 通过。
- Rust：`cargo fmt --all -- --check`、`cargo clippy --workspace --all-targets --all-features -- -D warnings`、`cargo test --workspace` 通过（24 tests）。
- 迁移矩阵：`python3 scripts/migration_matrix.py` → `ok: true`。
- 生产只读复核：`/api/codes/SDAM-188?source_id=14&include_downloaded=true` 的版本行 `is_hd`/`has_subtitle` 不再全是 `null`，与 `source_items` 一致。

## 升级与回滚

- 继续使用不可变 digest：`HOST=... SSH_PORT=... scripts/upgrade.sh 2026-12-23p sha256:<CI_DIGEST>`。
- previous 为 `v2026-12-23o`；本版本仅代码与测试改动，无数据迁移，回滚到 o 不会丢数据。
- `v2026-12-23o` 的 tag、镜像与 release 保留不动；p 是新的独立 tag。
