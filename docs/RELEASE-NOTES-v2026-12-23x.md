# v2026-12-23x — 窄屏来源选择器挂到 body：320px 下「查看来源证据详情」按钮可点

发布日期：2026-12-25（Asia/Shanghai）

## 摘要

w 的 320px 截图里发现一处真实不可用：卡片里的来源选择器在 ≤640px 是「底部浮层」（`position: fixed`），但它挂在卡片内部 —— 卡片的 `:hover` 位移（`transform: translateY(-2px)`）与 `.feed-block` 的 `contain: layout` 都会成为 fixed 的包含块，卡片的 `overflow: hidden` 再把浮层下半截裁掉。w 给选择器加了「静态证据」说明与「查看来源证据详情」按钮后内容变高，320px 下该按钮落到裁剪区外，`elementFromPoint` 命中的是卡片里的发送按钮，点不到也看不到。

本版把 ≤640px 的来源选择器用 `createPortal` 挂到 `document.body`，`fixed` 才真正相对视口；宽屏（>640px）仍是卡片内 popover，DOM 与样式不变。无接口、无数据、无 schema 迁移。

## 修复与改动

### 前端（`frontend/src/components/TorrentCard.tsx`）

- 新增 `PickerPortal`：`matchMedia("(max-width: 640px)")` + `change` 监听，窄屏 `createPortal(children, document.body)`，否则原样渲染子节点。
- `srcOpen` 的 `.src-picker` 包进 `<PickerPortal>`；role/aria、选项按钮、`onPickSource`、`onOpenRelations`、外部点击关闭逻辑都不变。
- 宽屏不受影响：popover 仍锚在 `.card-sources`，桌面 / 平板（≥641px）布局与 w 一致。

### 测试（`frontend/src/components/TorrentCard.test.tsx`）

- 新增「窄屏（≤640px）来源选择器挂到 body」：mock `matchMedia().matches = true`，展开后 `.src-picker` 的父节点是 `document.body`。
- 新增「宽屏来源选择器留在卡片内（不走 portal）」：`matches = false` 时 `.src-picker` 仍在卡片 DOM 内。
- 全量：前端 27 files / 203 passed，`tsc --noEmit` 通过。

## 验证

- 本地 Vite dev（代理生产只读）320×800：来源选择器 `x=8 y=256 w=304 h=480`（相对视口）、`parent=BODY`，点「查看来源证据详情」成功打开来源关系只读弹窗。
- 生产只读：部署后重拍 320×800 的 `relations` 截图，确认按钮可点并打开弹窗。
- 后端未改动（826 passed 沿 w）。

## 升级与回滚

```bash
HOST=<HOST> SSH_PORT=<SSH_PORT> scripts/upgrade.sh 2026-12-23x sha256:<CI_DIGEST>
HOST=<HOST> SSH_PORT=<SSH_PORT> scripts/rollback.sh   # 回到上一个已验证版本（w）
```

previous 为 v2026-12-23w（digest `sha256:b4c0993bf008b105b3ef9d100e862309798bc8f9763016080e5b0781c69a629f`）。镜像只由 GitHub Actions `Release image` 在完整 CI 通过后构建并推送，生产按 digest 部署。
