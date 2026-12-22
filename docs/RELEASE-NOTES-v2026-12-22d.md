# v2026-12-22d 发布说明

状态：已发布
代码提交：9fc97a226c3689a2bc104898b1d589c7a4b187a7 · 源码 tag：v2026-12-22d（同提交）

## 新增

- 来源健康「来源覆盖及质量摘要」默认折叠为两行摘要，首屏直接显示异常来源与当前结果；展开后才显示完整证据口径。
- 顶部「正常 / 需关注 / 有待复检 / 仅元数据 / 部分失败 / 已禁用」改为可点击筛选，和下方筛选页签共用同一状态；新增「仅元数据」筛选。
- 维护总览翻译卡补充「成功 / 无需翻译」、供应商与状态、暂停原因与时间、统计截至；待确认候补卡补充「已取消」。

## 修复

- 修复来源诊断在桌面和平板上默认展开质量摘要、挤占首屏的问题；异常来源列表与选中来源的当前结果回到首屏可见范围。
- 修复顶部统计芯片只能看不能点、与下方筛选口径不一致的问题；需关注与仅元数据可直接定位。
- 修复移动端来源详情先显示列表汇总、需要再滚动才能看到当前结果的问题；进入详情时隐藏列表汇总与筛选区，返回时恢复列表筛选与滚动位置。
- 修复维护总览只显示翻译完成数、缺少成功/无需翻译与供应商状态的问题；暂停原因只给通用说明，不返回原始异常文本或凭据。
- 修复候补总览缺少已取消计数的问题。

## 性能与维护

- 没有新增查询或后台任务；沿用来源健康 35 秒缓存与维护总览 30 秒缓存，不改变抓取预算、同站闸门、重试限制、发送与候补逻辑。
- 本地验证：后端 687 passed；前端 23 个文件 150 passed；tsc --noEmit、pnpm build 通过。
- 已知限制：完整性校验仍只在外部/测试写入记录时显示结果，应用不会自动启动扫描（50k 行夹具 PRAGMA quick_check(1) 约 13.1 秒）；翻译供应商暂停原因只显示通用说明。

## 配置或迁移

- 无数据库结构变更、无数据回填、无新配置项。

## 验证与镜像

- 代码提交：`9fc97a226c3689a2bc104898b1d589c7a4b187a7`
- CI：https://github.com/DaDaDa12138/suk-tor/actions/runs/51050449228 （backend / frontend / rust 全通过）
- Release workflow：https://github.com/DaDaDa12138/suk-tor/actions/runs/51051115411 （镜像构建与推送成功）
- GitHub Release：https://github.com/DaDaDa12138/suk-tor/releases/tag/v2026-12-22d （2026-12-22T11:58:28Z）
- 镜像 digest：`sha256:86631ad61ca6daa99940ff2bba6709ce6447bc989660c5ceabb9221b190db6a8`（index）；linux/amd64 manifest `sha256:dad6ca443abc50a878ff02f5591803e72d38f54abcc99b9de67bdae6b8fa3497`
- 生产预检：在生产 SQLite 备份副本上以 `--network none`、`SUK_WORKERS=0` 启动候选镜像，日志确认后台 worker 禁用；`PRAGMA integrity_check` 为 ok；torrents 51597、smart_operations 158、code_ratings 16321、source_rounds 550、detail_pending 9、sources 11、source_items 65930、source_translations 41336、deferred_downloads 167；`/api/health` ok=true，db total 51597、with_cover 44269、pending_cover 0。
- 生产部署与只读验证：2026-12-22 20:11 +08:00 升级到 2026-12-22d，`.suk-image=2026-12-22d`、`.suk-previous=2026-12-22c`，容器 healthy；`/api/health` ok=true（db total 51607、with_cover 44278、pending_cover 0）；未登录访问 `/api/feed`、`/api/sources/health`、`/api/deferred`、`/api/downloads` 均为 401；临时管理员会话只读验证：`/api/auth` authenticated=true；来源 11 个全部启用，正常 7、需关注 3（部分失败 1、失败 2、正在抓取 1），限流 0；`/api/deferred` total 167（review_required 94、sent 63、expired 10、cancelled 0、authorized_waiting 0）；`/api/downloads` readonly=true、33 条；`/api/maintenance/overview` 翻译 41354/41354（100.0%）、ok 34963、not_needed 6391、provider_state 可用、deferred cancelled 0；没有执行发送、重试、预检或设置写入。
- 截图：生产 27 张（桌面 1440×900、平板 1024×768 / 834×1194、手机 393×659、320×700；敏感字段 CSS 模糊，来源诊断与维护总览未遮罩）；合成 12 张（均标注「合成数据 · SYNTHETIC PREVIEW」）；清单见交付目录 `screenshots-manifest.md`。
