# v2026-12-23z — 来源关系表窄屏加滑动提示

发布日期：2026-12-25（Asia/Shanghai）

## 摘要

y 让来源关系表在窄屏可以横向滚动，但屏幕上没有任何提示：320px 下用户只看到被右边缘截断的两列，看不出还能往右滑。本版在关系表上方加一行只在 ≤640px 显示的提示「表格较宽，左右滑动查看全部列 →」；桌面（>640px）不显示，表格、列、分页与数据完全不变。这是纯提示补丁，无接口、数据、schema 或构建变更。

## 修复与改动

### 前端（`frontend/src/components/SourceRelationsModal.tsx`）

- 关系表前新增 `<p className="muted small dh-scroll-hint">表格较宽，左右滑动查看全部列 →</p>`，与表格同属 `items.length` 分支；空态、错误态、分页器不变。

### 样式（`frontend/src/styles.css`）

- `.dh-scroll-hint { display: none; }`；`@media (max-width: 640px) { .dh-scroll-hint { display: block; margin: 0; } }`。
- 与 y 的 `.dh-table-wrap`（`overflow-x: auto`，≤640px 表格 `min-width: 480px`）配套。

### 测试（`frontend/src/components/SourceRelationsModal.test.tsx`）

- 在既有「关系表包在横向滚动容器里」用例上追加断言：提示文案存在。
- 全量：前端 27 files / 204 passed，`tsc --noEmit` 通过；后端未改动（826 passed 沿 w）。

## 验证

- 本地 320×800：`.dh-scroll-hint` 计算样式 `display: block`；≥641px 为 `display: none`。
- 生产只读：部署后重拍 6 视口 `relations` 截图（含 1024 / 834 / 320）与全量 54 张截图，确认 320 可见提示且不挤压弹窗主体。

## 升级与回滚

```bash
HOST=<HOST> SSH_PORT=<SSH_PORT> scripts/upgrade.sh 2026-12-23z sha256:<CI_DIGEST>
HOST=<HOST> SSH_PORT=<SSH_PORT> scripts/rollback.sh   # 回到上一个已验证版本（y）
```

previous 为 v2026-12-23y（digest `sha256:c455040075c727f34e38951f1d487abef8ab564dd4303c08c2e202233ff9513d`）。
