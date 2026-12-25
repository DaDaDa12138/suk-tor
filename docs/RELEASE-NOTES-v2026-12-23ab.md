# v2026-12-23ab — 作品资料工作台窄屏搜索框高度修复

发布日期：2026-12-25（Asia/Shanghai）

## 摘要

`v2026-12-23aa` 上线的「来源作品资料工作台」在 ≤640px 手机宽度下，工具栏改为纵向排列后 `.wk-search { flex: 1 1 220px }` 的 `flex-basis` 变成**高度** 220px：搜索框与状态 tab 之间出现约 176px 空白，列表被推到首屏以下。现于 ≤640px 覆盖 `.wk-search { flex: none; }`，工具栏恢复紧凑（320px 实测工具栏高度 274 → 98px，搜索框 220 → 44px）。桌面与平板布局、数据、接口不变。

本轮没有发起真实抓取、下载、发送、生产搜索或人物资料请求；没有新增授权范围或发送资格。

## 前端修复

- `frontend/src/styles.css`：`@media (max-width: 640px)` 内新增 `.wk-search { flex: none; }`。
- 组件、API、schema、Rust 契约均无改动；`v2026-12-23aa` 的后端修复、字段级合并、工作台与契约全部沿用。

## 验证

- 前端 28 files / 210 passed、`tsc --noEmit`、`pnpm run build` 通过。
- 本地 320×800 实测（vite dev + 生产只读代理）：`.wk-search` 高 44px、工具栏高 98px（修复前 220px / 274px），搜索框与 tab 之间无空白。
- 部署后重拍 393×659 与 320×800 的工作台截图（列表 / 详情 / 证据 / 返回 / 空态 / 分页 / 来源选择器 / fixture）。

## 升级与回滚

```bash
HOST=<HOST> SSH_PORT=<SSH_PORT> scripts/upgrade.sh 2026-12-23ab sha256:<CI_DIGEST>
HOST=<HOST> SSH_PORT=<SSH_PORT> scripts/rollback.sh   # 回到 v2026-12-23aa
```

`v2026-12-23ab` 健康部署后，`v2026-12-23aa` 成为 previous。
