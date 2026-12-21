# v2026-12-21d 发布说明

状态：已发布并部署
代码提交：bb292907572eb72332b04d94cb65fc1edae408ac · 源码 tag：v2026-12-21d（同提交）

## 新增

- 本轮为 v2026-12-21c 的补丁发布，不新增功能、不新增配置项、不改数据库结构。

## 修复

- 修复按番号批量确认部分失败时，后端把错误码写进 `code` 字段、覆盖原番号的问题：失败项改用 `code_error` 承载错误码，`code`/`code_key` 保留番号；界面现在显示「ABC-001：候选或来源证据已变化，请重新预览后再确认」，不再只显示 `preview_changed`。
- 修复按番号预览的候选列表中，已选中的候选也被标为「未入选」的问题：与 `chosen` 相同 infohash/来源的候选现显示「预计选择」，其余候选仍显示未入选原因。
- 相应更新后端单测断言：确认失败项必须同时保留 `code`/`code_key` 与 `code_error`。

## 性能与维护

- 本地验证：后端 667 passed；前端 22 个文件 145 passed，`tsc --noEmit` 与 `pnpm build` 通过。
- 仅涉及 `backend/app/deferred.py`、`backend/tests/test_round_x.py`、`frontend/src/components/DeferredWorkbench.tsx` 三个文件；无新增依赖、无 Rust 改动。
- 合成预览场景重新验证：批量预览显示「预计选择」；确认时篡改来源证据后返回成功 1 / 失败 1，失败项带番号与中文原因；合成 qB add 仍为 0。

## 配置或迁移

- 无数据库迁移、无配置变更；沿用 v2026-12-21c 的迁移结果与运行参数。

## 验证与镜像

- 代码提交：bb292907572eb72332b04d94cb65fc1edae408ac
- CI：https://github.com/DaDaDa12138/suk-tor/actions/runs/50856330723 （success，backend / frontend / rust）
- Release workflow：https://github.com/DaDaDa12138/suk-tor/actions/runs/50856824105 （success）
- GitHub Release：https://github.com/DaDaDa12138/suk-tor/releases/tag/v2026-12-21d （2026-12-21T17:24:04Z）
- 镜像 digest：`sha256:6aa2f292c8e14be502f1dc053418bd258ff4650ebe73759c69b665952fa59ef6`（index）；linux/amd64 manifest `sha256:0271cfa33ed28abfa2ee1550953a8e60cb9ac0cb77493c3e47eeb9b1fa2277e3`

### 部署前隔离预检
- 在生产 SQLite 备份副本上以 `--network none`、`SUK_WORKERS=0` 启动候选镜像；日志确认 `background workers disabled (SUK_WORKERS=0)`。
- `PRAGMA integrity_check` 通过；torrents 49605、smart_operations 126、code_ratings 16216、source_rounds 550、detail_pending 186、sources 11、source_items 63080、source_translations 12242、deferred_downloads 167。
- 预检 deferred 状态：review_required 94、sent 63、expired 10；生命周期一致，scope 全部 exact_hash；11 个启用来源。`/api/health` ok=true，db total 49605 / with_cover 42376 / pending_cover 0。预检没有 qB add，没有替用户确认授权。

### 生产部署与只读验证
- 升级前恢复点：`/opt/suk/restore-points/suk-pre-2026-12-21d.db`（308M）。
- `scripts/upgrade.sh 2026-12-21d` 成功；`.suk-image=2026-12-21d`，`.suk-previous=2026-12-21c`，容器 healthy，运行镜像 ID `sha256:6e349e2cac3d47903dda40520f84d03f6812f81e3cc59a2feea75b61b607dce5`。
- 部署后 `/api/health` ok=true，db total 49770 / with_cover 42541 / pending_cover 0；未认证访问 feed / sources / deferred / downloads 均为 401；认证账号 nick。
- 只读 API：feed total 24926（sort date）；sources 11 enabled / 11 healthy / 11 attention，全部为共享 JavDB 闸门的 rate_limited（backoff 剩余约 1122 秒，无手动重试）；coverage scanned 727 / attempted 99 / persisted 96 / deferred 128，当前 pending 128（3 个来源、4 条已尝试），plan actionable 125；deferred total 167（review_required 94、authorized_waiting 0、sent 63、expired 10、due 0、scope exact_hash 167）；downloads readonly 17；smart operations 126。没有执行任何生产发送、确认、重试或评分写入。
- 截图：生产 25 张（桌面 1440x900 8 张、手机 393x659 8 张、宽度 1024x768 / 834x1194 / 320x700 各 3 张）；合成预览 20 张（界面数据自带【合成数据】与封面 SYNTHETIC PREVIEW，并叠加「合成数据 · SYNTHETIC PREVIEW」角标）；合计 45 张。生产截图敏感字段以 CSS blur(8px) 遮蔽（含设置页端点输入）。

## 已知限制
- v2026-12-21c 的生产只读核验快照（deferred 94 条需确认、0 条已授权等待）在补丁部署后保持；补丁不改变候补数据、不自动确认任何记录。
- 合成预览的批量确认失败场景通过人工改动预览数据库中的来源证据触发，仅用于验证拒绝逻辑，不代表生产数据。
