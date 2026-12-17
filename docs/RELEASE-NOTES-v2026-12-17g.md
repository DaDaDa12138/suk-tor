# Release Notes · v2026-12-17g

## 新增

- 无新增用户功能；本版为 v2026-12-17f 候补授权契约的补丁发布。

## 修复

- **旧授权缺少来源/证据版本**：升级迁移把 `status='waiting' AND policy_state='authorized'` 但缺少 `auth_source_id` 或 `evidence_rev` 的记录一次性降级为 `legacy_review`，保留记录并写明「旧授权缺少来源或证据版本，需重新选择来源版本并登记」，不会自动发送。
- **复核统计与公开状态不一致**：`deferred.stats()` 现在只把授权字段完整（授权类型、哈希、策略版本、来源与证据版本）的等待记录计为已授权，其余全部计入 `review`；与 `public_item` 的 `legacy_review` 展示保持一致。
- **回归测试**：新增 v17g 测试，覆盖迁移降级与 `stats/due` 只认完整授权；完整后端测试 488 passed。

## 性能与维护

- 仅增加启动迁移中的一次有界 UPDATE 与 stats 的两个 COUNT 查询，不增加源站或 qB 请求，不改变列表/详情接口性能。
- 前端无改动，保持 16 files / 91 passed。

## 配置或迁移

- 无新增列、表或环境变量；复用 v2026-12-17f 的 `auth_source_id/evidence_rev`。
- 迁移只降级缺少来源/证据版本的等待记录，不删除历史；`sent/cancelled/expired` 不受影响。用户需要重新选择来源版本后登记候补。
- 回滚：最低安全版本仍为 `2026-12-17c`；回滚到 v2026-12-17f 及以后无需阻断，回滚到更早版本按 v2026-12-17f 的闸门规则先阻断等待中的已授权候补。升级前创建 SQLite 恢复点；不执行 prune、不删除数据卷。

## 验证与镜像

- 后端：`../.venv/bin/python -m pytest -q` → 488 passed。
- 前端：`pnpm test -- --run` → 16 files / 91 passed；`npx tsc --noEmit` 通过；`pnpm build` 通过。
- CI：待发布后补。
- 发布：待发布后补。
- 镜像：`nick404/suk:2026-12-17g` 与 `nick404/suk:latest`；镜像索引 Digest 待发布后补。
- 生产：待升级验证后补。
