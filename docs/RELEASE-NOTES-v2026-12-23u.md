# v2026-12-23u — 超大确认框改为内容高度、大小与单位文案统一

发布日期：2026-12-25（Asia/Shanghai）

## 摘要

t 的「超过默认 10 GiB，需要再次确认」弹窗复用了详情弹窗的 `fixed` 外框，短内容被拉满 88vh、按钮贴底、中间大片留白；大小同时显示 `bytes()` 与 `(54.50 GiB)` 两个值；提示写「10GB」而标题写「10 GiB」；未核验时写「未记录」。本版把确认框改为内容高度（`max-height: calc(100dvh - 24px)`，超出时内容区自身滚动），只保留一个大小值，统一为 `GiB`，未核验显示「核验时间未知」。仅前端展示层改动，无接口、数据或授权语义变化。

## 修复

- `OversizeConfirm` 不再传 `fixed`：Modal 按内容高度渲染；`styles.css` 为 `.modal:has(.oversize-confirm)` 设 `max-height: calc(100dvh - 24px)` 与 `display:flex; flex-direction:column`，`.modal-body` 超出时 `overflow-y:auto; overscroll-behavior:contain`。取消 / 确认发送仍在信息下方。
- 「实际大小」只显示 `bytes(size)`（如 `54.5 GiB`），删除重复的 `（54.50 GiB）`。
- 说明改「超过默认 10 GiB 只是额外确认…」，与标题单位一致。
- 无做种核验时间时显示「核验时间未知」。
- `OversizeConfirm.test.tsx` 断言同步（`12.0 GiB`、新文案）。

## 未变

- 服务端二次核验、一次性确认 token、过期/范围变化/目标变化/取消的不同反馈（r 起的语义）不变；不新增 qB 写入路径、不扩大来源授权。
- 无 schema 迁移、无后端改动。

## 验证

- 前端 `pnpm exec tsc --noEmit` 通过；`pnpm test -- --run` **27 files / 195 passed**；`pnpm run build` 通过。
- 后端 `PYTHONPATH=. .venv/bin/pytest backend/tests -q`：818 passed（沿 t，无后端改动）。
- 生产只读 + 六视口截图待本轮部署后补记。

## 升级与回滚

- 升级：`HOST=root@108.62.161.95 SSH_PORT=8842 scripts/upgrade.sh 2026-12-23u sha256:<CI_DIGEST>`。
- 回滚：`scripts/rollback.sh` 回到 previous（t，digest `sha256:7d437fce40dab57ec14474bbd44a117d2137f72de8d961b099e0faac9f3df1dd`）。
