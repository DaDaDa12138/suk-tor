# Suk v2026-12-18a 发布说明

发布标签：`v2026-12-18a`（镜像 `nick404/suk:2026-12-18a` / `latest`）。本版是 v2026-12-17m 的热修复：清晰度证据冲突的版本不再进入「符合条件」，未入选原因优先显示冲突而不是「尚未实测做种」。其余 v2026-12-17m 功能保持不变。

## 新增

- 本版无新增接口、页面或数据字段；保留 v2026-12-17m 的版本级证据、候选漏斗、版本对比工作台、发送记录总数与采集源证据统计。

## 修复

- **清晰度冲突仍被算作符合条件**：`backend/app/selector.py` 的 `evaluate()` 在 `quality_conflict` 分支只把 `sendable` 置否，`eligible` 仍为真，导致版本弹窗/列表把证据冲突的版本计入「符合条件」。现在 `hard_ok = False`，冲突版本只出现在「全部/未入选」，不参与发送与候选推荐。
- **冲突原因被「尚未实测」覆盖**：`backend/app/selector.py` 的 `_reason_text()` 先判断 `not_probed`，清晰度冲突行在未探测时显示「尚未实测做种（不视为死种）」。现在 `quality_conflict` 优先返回「清晰度证据冲突，按未知处理，不参与发送」；同时补充 `time_conflict` 的优先文案「时间证据冲突，未确认发布时间」。
- **回归测试**：`backend/tests/test_round_f.py` 更新为断言冲突行 `eligible=False`、`sendable=False`，并覆盖「冲突且未探测」仍优先显示冲突原因。

## 性能与维护

- 仅调整评估分支与原因文案优先级，无新增查询、网络请求或定时任务；采集预算、退避与并发策略不变。
- 本地验证：后端 **550 通过**；前端 19 个文件 **115 通过**；`tsc --noEmit` 与 `pnpm build` 通过。

## 配置或迁移

- 无数据库迁移、无新环境变量、无配置变更。旧库与 v2026-12-17m 数据可直接沿用。
- v2026-12-17m 已部署实例建议升级到本版；回滚仍使用 `scripts/rollback.sh` 内置闸门。

## 验证与镜像

- CI：[50214290556](https://github.com/DaDaDa12138/suk-tor/actions/runs/50214290556) 成功（backend + frontend）；Release workflow：[50214695610](https://github.com/DaDaDa12138/suk-tor/actions/runs/50214695610) 成功；GitHub Release：[v2026-12-18a](https://github.com/DaDaDa12138/suk-tor/releases/tag/v2026-12-18a)（2026-12-18T03:08:24Z，tag 指向 `549fb56`）；镜像 digest：`sha256:a3e9fd8efa85f240e7700e7ff24e35ea1085a66cfe16e0ad00b42bb9d5a01d08`（index），linux/amd64 manifest `sha256:63f4d743b5cd57e1c3d1bb3698c49768dd0d8ba45f421da1c41c924ad0d6da00`。
- 候选镜像预检：在生产 SQLite 备份副本（`--network none`、`SUK_WORKERS=0`、容器 `suk-preflight-18a`）启动，`/api/health` ok=true，`PRAGMA integrity_check` ok，`smart_operations` 27 列 / 26 条记录保留，`torrents` 38,479；预检容器与副本随后删除。
- 生产部署与只读验证：已升级到 `2026-12-18a`（上一版 `2026-12-17m`），容器 healthy，运行镜像 ID `sha256:a7927674d340234e45143a5a4e968fe0c595b22e396f72a7b50d85a23782f480`；`/api/health` ok=true（`db.total` 38,485、`with_cover` 31,694）；未登录访问 `/api/feed`、`/api/sources/health`、`/api/deferred`、`/api/downloads`、`/api/downloads/smart/operations` 均 401。只读认证检查：11 个采集源全部启用且健康、关注 0；后台 worker alive；操作账本 26 条；候补 waiting 94 / review 94 / sent 62 / expired 10；qB 实时任务只读 44 条；`/api/feed?limit=1` 正常。升级前恢复点 `/opt/suk/restore-points/suk-pre-2026-12-18a.db`（225M，integrity ok，torrents 38,479、ops 26）。清理后保留镜像 `2026-12-18a`/`latest`、`2026-12-17m`、`2026-12-17c`，仅保留上述恢复点；未执行 prune，未删除数据；磁盘 `/` 由 40G/54G（43%）变为 39G/55G（42%）。
- 截图：真实生产 14 张（桌面 1440×900：种子库、采集源状态、采集源状态展开、版本弹窗、qB 实时任务、发送记录、候补；移动 393×659：种子库、采集源状态、版本弹窗、qB 实时任务、发送记录、候补、候补列表滚动）；标题/番号/封面等敏感字段用 CSS 实心色块遮挡（透明文字 + 实心背景），采集源状态不含敏感数据未遮罩。合成测试数据截图见交付目录 `audit-2026-12-18a`。
