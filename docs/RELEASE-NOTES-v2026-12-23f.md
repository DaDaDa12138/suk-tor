# v2026-12-23f 发布说明

状态：已发布
代码提交：d4cf107（修复）· 源码 tag：v2026-12-23f → 62fdf529950f3fefd23ee81a0d331b86375cdd94（含发布说明文档）
上一版本：v2026-12-23e

## 新增

- 无新增功能；本版本为授权确认后的界面文案修复。

## 修复

- 修复 JavBus API 候选连接在「授权已确认 + 当前凭据连接检查通过」后，下一步仍提示「数据授权仍待确认」的不一致。现在会提示授权已确认，候选不自动参与采集，需要在正式采集源中显式启用。
- 新增回归测试锁定已授权与未授权两种状态下的下一步文案，避免后续把授权确认状态改回模糊表述。

## 性能与维护

- 仅修改后端下一步文案与对应测试；不新增请求、不改变调度、限流、退避、采集上限或凭据处理。
- 回归验证：后端 721 passed；前端 24 个文件 156 passed；`tsc --noEmit`、`pnpm build` 通过；Rust fmt/clippy/test 通过（21 个测试）。

## 配置或迁移

- 无数据库迁移、无配置项变更。
- 生产 JavBus 数据授权已于 2026-12-23 由用户在对话中明确确认；授权范围与依据写入候选连接和正式源记录。
- 生产正式源 `JavBus API 正式源`（id 14）已创建并启用，每轮最多 3 页 / 30 条详情 / 20 条磁力，按 `feed.javbus_interval_sec` 调度；首次采集成功入库 32 条 source_items。

## 验证与镜像

- 代码提交：d4cf107（修复）；发布提交 62fdf529950f3fefd23ee81a0d331b86375cdd94（含发布说明文档）
- 源码 tag：v2026-12-23f
- CI：https://github.com/DaDaDa12138/suk-tor/actions/runs/51340867622
- Release workflow：https://github.com/DaDaDa12138/suk-tor/actions/runs/51341234658
- GitHub Release：https://github.com/DaDaDa12138/suk-tor/releases/tag/v2026-12-23f
- 镜像 digest：sha256:45b772d8fb3c00067a44fd7f8e3ccb74089b87d849127d471507e6abe75cf7d3（nick404/suk:2026-12-23f、latest）
- 生产验证：已部署 2026-12-23f（.suk-image=2026-12-23f，.suk-previous=2026-12-23e，容器镜像 ID sha256:cf4ed3e8e1e6835760c57e1e63850aa69b9907cbea37e87f190dcf3e7ef0d8d1）；/api/health ok=true。正式源 id 14 已启用，首次采集 2026-12-23 21:20:20 成功，最近抓取 32 条、新增 5 条，下一轮计划 2026-12-24 03:20:20；/api/feed?source_id=14 返回 total=4（ABF-409、ABF-410、GLOBL-001、START-679），种子库来源筛选可见；source_items 实际 32 条。
- 发布后文档同步：README 当前正式版本由 v2026-12-23e 修正为 v2026-12-23f；补充生产授权与正式源启用验证。
