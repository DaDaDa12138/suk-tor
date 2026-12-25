# v2026-12-23w — 列表筛选与分页真正可用：excluded 超时修复、查询状态分离与分组游标总数

发布日期：2026-12-25（Asia/Shanghai）

## 摘要

v2026-12-23t 之后有两处让「筛选和翻页」实际不可用的问题：

1. **全局「未入选」筛选（`preferred=excluded`）超时**：旧 SQL 用相关子查询 `NOT EXISTS (SELECT 1 FROM torrents t2 WHERE … sibling_pref …)` 判断「同番号组内是否有优选版本」，SQLite 对每一行都全表扫 `t2`（EXPLAIN：`CORRELATED SCALAR SUBQUERY → SCAN t2`），6 万行快照上超过 60 秒被请求超时打断。本版改为「先一次性算出优选组键集合，再 `NOT IN`」的派生集合反连接；count / 行 / 全版本 / 来源视图四种路径同一改法，结果与组级补集定义逐项一致。快照库实测：count 702ms、首页 48 条 1311ms、全版本 1647ms（此前 >60s 超时）。
2. **前端查询状态混在一起**：切筛选时清空列表只剩骨架、失败后不知道屏幕上是哪次筛选的结果、下一页失败会把整页内容顶掉、翻页不显示已加载 / 总数。本版把「首载 / 切筛选 / 同 scope 刷新 / 下一页」四种 loading 分开；切筛选保留旧内容并明确标成「上一次筛选结果」，失败给「重试」与「恢复上一有效筛选」；下一页失败只记下一页错误；超时（30 秒客户端时限）、用户取消、网络、服务端、被拒绝分别显示；底部始终显示「已加载 N / 共 M 条」；来源覆盖摘要在新筛选加载期间保留上一份数字并标「按新筛选更新中…」，失败单独给重试。

另修 `_grouped_page` 游标页不再重复算总数：游标页复用第一页 `COUNT(*) OVER ()` 的 `_total`，只有空尾页才回退显式 group count（空尾页仍保留真实总数）。无 schema 迁移、无新持久化缓存、无 qB 写入路径变化。

## 修复与改动

### 后端（`backend/app/repo_list.py`）

- `preferred == "excluded"` 分支：`NOT EXISTS (correlated … SCAN t2)` → `NOT IN (SELECT COALESCE(t2.code_key,'h:'||t2.infohash) FROM torrents t2 [JOIN source_items si2 …] WHERE {sibling_pref} GROUP BY 1)`。来源视图（`source_id` / `code_source_id`）同样在子查询里 JOIN `source_items si2` 并按 `si2.source_id` 过滤，保持「来源自己的证据」口径；全局视图不加 JOIN。
- `_grouped_page`：`total = int(g_rows[0]["_total"]) if g_rows else None`（原为 `if g_rows and not cursor_vals`），游标页直接复用窗口计数；`if total is None` 才走显式 `COUNT(*) … GROUP BY group_expr`，空尾页保留 count。
- 新增 `backend/tests/test_excluded_scope.py`（8 例）：全局组级补集、folded 与 count_only 一致、来源视图只用自身证据、重复来源关系不重复计数、游标页复用 `_total`、空尾页保留总数、与 `history=no_history` 组合、NULL 体积不进入优选。

### 前端

- `frontend/src/api.ts`：`req()` 支持 `timeoutMs` 与外部 `AbortSignal`，两者都走内部 `AbortController`；超时抛 `ApiError("请求超时（超过 N 秒）", 0, "timeout")`，外部取消抛 `ApiError("已取消本次请求", 0, "cancelled")`；`api.feed(query, { signal, timeoutMs })` 透传。ETag 缓存与其它接口行为不变。
- `frontend/src/hooks/useFeedPagination.ts`（`FEED_TIMEOUT_MS = 30_000`）：
  - 状态新增 `loadKind`（`initial` / `scope` / `refresh`）、`errorKind` / `moreErrorKind`（`timeout` / `cancelled` / `network` / `server` / `client` / `unknown`）、`resultSig`、`stale`、`cancel()`；`classifyFeedError()` 统一分类。
  - 切筛选不再 `setItems([])`：保留旧内容，`stale = items.length > 0 && resultSig !== filterSig`，新结果回来整体替换；同 scope 刷新（`reloadKey` / `refreshToken`）连 `stale` 都不置。
  - 每次首屏带 `seq` + `AbortController`：新请求先中止上一个在途请求，晚到的响应按 `seq` 丢弃；`cancel()` 中止在途并给「已取消」状态。
  - 下一页失败只写 `moreError`，`items / total / loaded` 不动；`cursor_invalid` 仍丢弃游标并从第一页重载。
- `frontend/src/components/FeedPage.tsx`：
  - 新横幅：`正在加载新筛选结果… 当前显示的是上一次筛选结果` + 取消；`正在刷新当前结果…` + 取消；`新筛选未加载成功：…` / `刷新未完成：…` + 重试 + `恢复上一有效筛选`（按 `resultSig` 找回最后一次成功的 `FeedState` 快照，有界 24 份）。
  - 首屏错误区分超时 / 取消 / 其它（`（网络错误）` / `（服务端错误）` / `（请求被拒绝）` 等后缀）；超时多一行说明「服务端在 30 秒内没有返回，本次请求已中止」。
  - 底部：`已加载 N / 共 M 条`；`下一页加载失败：…` + `重试下一页`（不顶掉已加载卡片）；`已经到底了 · 已加载 N / 共 M 条`。
  - 来源覆盖条：新筛选加载期间**保留上一份数字**并显示 `· 按新筛选更新中…`；更新失败显示 `更新失败：…` + 重试，不再整块清空闪失。
- `frontend/src/hooks/useFeedFilters.ts`：`applyFilterPatch()` 补上 `lang` 分支（恢复筛选快照时标题语言不丢）。
- `frontend/src/styles.css`：`.feed-banner`（含 `.quiet` / `.alert`）、`.feed-error-actions`、`.feed-count`、`.scs-updating`、`.scs-error`；≤560px 按钮 44px、错误操作纵向铺满。
- 测试：`useFeedPagination.test.tsx` 新增超时分类、取消中止、下一页失败隔离、同 scope 刷新保留内容、stale 保留旧内容；`FeedPage.test.tsx` 新增「切换筛选保留旧卡片 → 失败 → 恢复上一有效筛选」「首屏超时单独提示」。

### 公开文档脱敏

- `docs/RELEASE-NOTES-v2026-12-23{d,s,t,u,v}.md`、`docs/RELEASE-NOTES-v2026-12-17k.md` 里的真实生产地址 / SSH 端口 / 用户改为 `HOST=<HOST> SSH_PORT=<SSH_PORT>` 占位符；GitHub 上 `v2026-12-23d`、`v2026-12-23u`、`v2026-12-23v` 三个 Release 正文同步替换（不移动 tag、不重传镜像、不改写历史提交）。

## 验证

- 后端 `PYTHONPATH=. .venv/bin/pytest backend/tests -q`：**826 passed**。
- 前端 `pnpm exec tsc --noEmit`、`pnpm test -- --run`：**27 files / 201 passed**；`pnpm run build` 通过。
- 容器快照（61,365 行 torrents）实测：excluded `count_only` 13,008 组 702ms、首页 48 条 1,311ms、all_versions 13,297 组 1,647ms、来源视图 61ms；preferred 首页 857ms、默认首页 537ms（同机同快照，t 版代码）。改前 excluded 的 EXPLAIN 为 `SCAN t` + `CORRELATED SCALAR SUBQUERY → SCAN t2`，执行 >60 秒未返回。
- 生产只读 smoke 与六视口截图见本轮交付报告（只读查询，无发送、无抓取）。

## 升级与回滚

- 升级：`HOST=<HOST> SSH_PORT=<SSH_PORT> scripts/upgrade.sh 2026-12-23w sha256:<CI_DIGEST>`。
- 回滚：`scripts/rollback.sh` 回到 previous（v，digest `sha256:98e46255f112fabfa63520a8ef637e5b33dc49af7817c5c02d4a19a07316935d`）。
