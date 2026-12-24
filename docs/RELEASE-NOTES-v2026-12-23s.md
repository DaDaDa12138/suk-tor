# v2026-12-23s — 桌面筛选浮层锚定修复

发布日期：2026-12-24（Asia/Shanghai）

## 摘要

r 的「统一筛选工作区」在 ≤1024px 用全屏 dialog，但桌面（>1024px）的筛选浮层是 `.toolbar` 的**兄弟节点**：`position: absolute; top: calc(100% + 8px)` 因此相对初始包含块（视口高）定位，落在文档 y≈908px；打开时面板 focus 触发页面滚动约 500px，浮层在视口右下角被裁。本版本只改 DOM 位置与桌面浮层高度约束，不改任何筛选语义或接口。

## 修复

- `frontend/src/components/FeedToolbar.tsx`：把 `filtersOpen` 的 `.filter-backdrop` + `.filter-sheet` 移进 `.toolbar` 容器（`position: relative`），浮层按 CSS 原意锚在工具栏下方（`top: calc(100% + 8px); right: 0`），打开时不再滚动页面。
- `frontend/src/styles.css`：桌面 `.filter-sheet` 增加 `max-height: calc(100dvh - 240px); overflow-y: auto; overscroll-behavior: contain;`——窗口较矮或工具栏换行时面板自身滚动，底部「清除 / 应用筛选」不会被挤出视口；≤1024px 的全屏 dialog 规则与 ≤760px 的底部 sheet 规则不变。
- `frontend/src/components/FeedPage.test.tsx`：新增断言 `.toolbar #filter-sheet` 存在，锁定浮层锚点（回归 r 的桌面定位缺陷）。

## 验证

- 前端 26 files / 187 passed，`pnpm exec tsc --noEmit` 通过；后端未改动（上一轮 802 passed）。
- 生产只读核对（部署后）：1440×900 与 1280×800 打开「筛选」后 `scrollY=0`，`#filter-sheet` 顶边 ≈206px、底边 ≈793px（均在视口内）；≤1024px 仍为全屏 dialog。
- 无 schema 迁移、无配置变更、无 API 变更；qB 只读边界不变。

## 升级与回滚

- 升级：`HOST=root@108.62.161.95 SSH_PORT=8842 scripts/upgrade.sh 2026-12-23s sha256:<CI_DIGEST>`。
- 回滚：`scripts/rollback.sh` 回到 previous（r，digest `sha256:fba2996cad31ec461b8d8fc57491f529bd77656d0ada6f2be48a803dce846544`）。
