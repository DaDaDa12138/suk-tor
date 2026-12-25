# v2026-12-23y — 来源关系表在窄屏可横向滚动

发布日期：2026-12-25（Asia/Shanghai）

## 摘要

x 修好 320px 下「查看来源证据详情」按钮后，弹窗里的来源关系表本身是 598px 宽的 4 列表格，直接放在 `.source-relations` 里（`overflow: visible`）—— 320 / 393 视口下被弹窗裁掉右侧两列（「大小 / 证据」「发送前预检」），且没有滚动条可看。本版把表格包进 `.dh-table-wrap`（与下载历史弹窗同一容器，`overflow-x: auto`，≤640px 表格 `min-width: 480px`），窄屏可横向滚动看全 4 列；桌面不变。

## 修复与改动

### 前端（`frontend/src/components/SourceRelationsModal.tsx`）

- `<table className="download-history-table source-relations-table">` 外包 `<div className="dh-table-wrap">`；分页器、空态、错误态位置不变。
- 复用既有 `.dh-table-wrap { overflow-x: auto }` 与 `@media (max-width: 640px) { .dh-table-wrap .download-history-table { min-width: 480px } }`，无新增 CSS。

### 测试（`frontend/src/components/SourceRelationsModal.test.tsx`）

- 新增「关系表包在横向滚动容器里（窄屏 4 列不裁切）」：断言 `.source-relations-table` 的父节点带 `dh-table-wrap`。
- 全量：前端 27 files / 204 passed，`tsc --noEmit` 通过。

## 验证

- 本地 Vite dev 320×800：`.dh-table-wrap` 宽 262、`scrollWidth` 480（`overflow-x: auto`），表格 598px 可横向滚动；滚到最右可见「大小 / 证据」与「发送前预检」两列。
- 生产只读：部署后重拍 320 / 393 / 834 / 1024 / 1280 / 1440 的 `relations` 截图。
- 后端未改动（826 passed 沿 w）。

## 升级与回滚

```bash
HOST=<HOST> SSH_PORT=<SSH_PORT> scripts/upgrade.sh 2026-12-23y sha256:<CI_DIGEST>
HOST=<HOST> SSH_PORT=<SSH_PORT> scripts/rollback.sh   # 回到上一个已验证版本（x）
```

previous 为 v2026-12-23x（digest `sha256:8e7688724f48c833d33b06bda87908074bbfd3211fcb19e125285fc9e8d9a25f`）。
