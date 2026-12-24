# v2026-12-23r — 下载状态双层语义、超大版本二次确认、统一筛选工作区、卡片来源选择与 JavBus 按需兜底

发布日期：2026-12-24（Asia/Shanghai）

## 摘要

本轮把「发送前核验」与「发送后历史」拆成两层，并把 >10 GiB 的版本从「一律拒绝」改为「显式二次确认后才发送」。同时把 ≤1024px 的筛选面板改成完整的全屏工作区，卡片可以直接选来源，JavBus 正式源只在用户明确发送且所选来源没有合格候选时才按需兜底。无 schema 迁移、无配置变更、不改变 qB 只读边界（仍只做用户明确授权的 `add`）。

## P0-1 下载状态双层语义

- 后端：`/api/feed`、`/api/codes/{code}` 每条版本新增 `download_state`（`never | active | completed | removed | added | unknown`，按同一 infohash 的 `download_log` 最新状态与进度推导）与 `exact_downloaded`（当前这个 hash 是否已发送过，不再用「同番号下过」冒充）；新增 `same_code_history`：`{exists, count, current_hash_in_history, last_at, ambiguous}`，`count` 只统计同番号其它 hash；番号身份 `ambiguous` 时不合并别名组，只按原始 key 计算。
- 新增两个显式过滤：`hide_exact_downloaded=1`（只隐藏精确 hash 已发送）与 `hide_code_history=1`（隐藏有同番号历史）；`/api/feed/scope` 的范围签名包含它们，列表与一键发送的筛选语义保持一致。
- 新增只读端点 `GET /api/downloads/history?code_key=&infohash=&limit=`：只读本地 `download_log` 与 `downloaded_codes` 台账，不读取、不修改 qBittorrent（测试里把 qB 客户端换成会抛错的桩来锁定这一点）；返回 `readonly: true`、`ambiguous`、`current` 与 `ledger_only` 标记。
- 前端：封面角标主状态改为「✓ 当前版本已添加 / ✓ 当前版本已完成 / ↻ 当前版本曾添加后移除 / ⬇ 当前版本进行中 N% / ⚠ 当前版本已停滞 / ? 当前版本状态未确认」，不再用「✓ 已下载过」冒充当前版本；同番号其它版本历史改为标题下方的软提示按钮（`⚠ 该番号有 N 个其它版本历史`，歧义时「⚠ 可能存在同番号历史」），点击打开只读「下载历史（只读）」弹窗；筛选面板新增「下载历史」选择（显示全部 / 隐藏精确已发送 / 隐藏有同番号历史）。

## P0-2 >10 GiB 二次确认

- 默认优选仍为 1 GiB ≤ size < 10 GiB。`selector.evaluate` 对 ≥10 GiB 给出 `oversize_confirmation_required` 并标记 `oversize_confirmable`（只有大小证据本身可靠时才是可确认）；<1 GiB、大小未知、大小/时间/清晰度冲突、来源或身份冲突仍 fail closed。
- 自动智能（work 模式）在只有超大候选时不自动挑选，返回 `status=oversize_available` 与候选摘要（`reason=oversize`）；exact 模式（用户明确选中某一版本）首次返回 `status=confirmation_required, reason=oversize, selected{infohash,source_id,size_bytes,source_name,evidence_rev}, confirmation_token, expires_at, target{savepath,category}`，本次不提交。
- 手动 `POST /api/downloads` 同样走两次确认：首次返回 `confirmation_required`（不提交），带 `confirmation_token` 再来才进入原有提交前核验（`before_submit → submitting → add`）。请求模型不接受 `allow_oversize` 之类的绕过字段（422）。
- token 为 HMAC 签名、默认 300 秒过期，绑定 user / infohash / source_id / size_bytes / evidence_rev / scope token 摘要 / qB 目标指纹；确认时逐项重核：token 有效且未过期、目标指纹未变、候选仍在当前超大候选中、大小与证据版本未变、来源/证据/做种仍满足阈值（未知≠可用）、qB 可读与历史/重复保护；任一不符返回结构化 `confirmation_invalid` / `evidence_changed` / `target_changed` / `scope_changed`，不发送、不自动重试。确认后的候选在 probe/finalize 全链路保留「已确认」标记，不会因再次评估被 >10 GiB 规则打回。
- 前端确认框显示实际大小、来源、版本/hash 摘要、做种核验时间、qB 保存路径与分类，并写明「超过默认 10GB 只是额外确认，不代表大小证据缺失」；按钮「取消 / 确认发送」，失败显示结构化原因；确认后用**新的 request_id** 与同一 scope token + token 重新提交（旧 request_id 已在服务端账本里幂等，不会二次发送）。
- 同步更新旧测试：25 GiB 的期望从 `size_out_of_range` 改为 `oversize_confirmation_required`，下载接口 10/21 GiB 从 400 改为 200 `confirmation_required`（512 MiB / 0 仍 400）。

## P0-3 统一筛选工作区（≤1024px）

- 断点从 760px 提升到 1024px：≤1024px 时 `#filter-sheet` 是唯一的全屏 `role=dialog`（100dvh、flex 列），头部固定，`.filter-body` 独立滚动（`overscroll-behavior: contain`），底部「清除 / 应用筛选 / 关闭」固定并带 safe-area；平板两列网格（≤560px 一列），所有控件 `min-width: 0`、可见 label。
- 筛选 chip 摘要行改为单行横向滚动（每个 chip 仍有可访问的移除按钮），不再把工具栏撑成多行。
- 桌面（>1024px）保持顶部搜索/视图/排序/来源摘要 + 筛选浮层不变。

## P1-1 卡片来源选择

- 后端 `/api/feed`、`/api/codes/{code}` 每行新增有界的 `source_relations`（最多 8 条，一条 grouped 查询，无 N+1）：`{source_id, display_name, kind, enabled, via, has_magnet, size_bytes, evidence_status, can_send, selected, reason, needs_confirmation}`；`can_send` 复用同一 selector 评估（可发送或可超大确认），`via=owner|relation`，停用来源给出「来源已停用」等原因。
- 前端卡片显示主来源 pill 与 `+N`，展开为来源选择器（桌面内联 popover，≤640px 底部 sheet）：列出名称、类型、主/关联来源、有无磁链、大小、证据状态与「可发送 / 超过 10 GiB，需确认 / 不可发送 + 原因」，不可发送项禁用。选择只影响当前卡片：`source_id` 进入 `feedScope` 的 scope 指纹、`smartDownload` 请求与确认 token 的绑定范围，不改全局 feed 来源筛选。

## P1-2 JavBus 按需兜底

- 仅在用户明确发送（work/exact）且所选来源没有合格候选时触发：`fallback.javbus_fallback(source_id, code_key)` 只接受启用的 `javbus` 正式源，按精确番号调用既有 JavBus adapter（search → 详情 → 磁力），严格校验番号/详情 id/磁链/hash/大小文本/授权/版本关系；无磁链、番号不一致、授权被撤销等返回类型化原因，不发送。
- 兜底结果幂等写入所选来源的 `source_items` / `source_work_versions`（不覆盖其它来源），随后回到同一个 selector、来源选择、>10 GiB 确认与 qB 最终核验流程；做种未知或探测失败仍是 `unknown`，不发送。
- 响应新增观测字段 `fallback_attempted / fallback_result / fallback_count / fallback_reason / fallback_latency_ms`（成功结果也保留）；失败文案：`原来源没有合格候选，JavBus 兜底暂时不可用；未发送`、`找到页面信息，但没有可核验的磁链/Hash；未发送`、`候选存在，但当前做种无法核验；未发送`。
- 修复 `list_torrents` 的 `code` 过滤按 identity 别名扩展（归一化番号如 `FBL001` 也能命中 JavBus 的 `FBL-001`），ambiguous 时 fail closed。

## 验证

- 后端：`PYTHONPATH=. .venv/bin/pytest backend/tests -q` → **802 passed**。新增 `test_download_state.py`（10）、`test_oversize_confirm.py`（8）、`test_javbus_fallback.py`（5）。
- 前端：26 files / **187 passed**；`pnpm exec tsc --noEmit` 通过。新增 `OversizeConfirm.test.tsx`、`DownloadHistoryModal.test.tsx`，补充 `TorrentCard.test.tsx`（来源 pill / 选择器 / 历史软提示）、`FeedPage.test.tsx`（确认流程与按卡来源）、`downloadBadge.test.ts`（双层语义）、`urlState.test.ts`、`feedFilters.test.ts`。
- 无 schema 迁移；`python3 scripts/migration_matrix.py` 结果见交付报告。

## 升级与回滚

- `HOST=... SSH_PORT=... scripts/upgrade.sh 2026-12-23r sha256:<CI_DIGEST>`。
- previous 为 `v2026-12-23q`；无数据迁移，回滚不丢数据；q 的 tag、镜像与 release 保留不动。
- qBittorrent 仍只读 + 用户明确授权的 `add`：不暂停、不限速、不删除、不改分类或路径。
