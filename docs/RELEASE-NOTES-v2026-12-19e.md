# Suk v2026-12-19e 发布说明

- 版本：v2026-12-19e
- 日期：2026-12-20
- 类型：关注工作台与发现/版本作用域增强

## 新增

- **关注作品**：种子库卡片、版本弹窗可关注/取消关注番号；底部导航新增「关注」与未读角标。关注页按「有更新 / 全部关注 / 已阅」筛选，展示新版本、已有 hash 新来源等事件，支持搜索、排序、查看版本、展开事件、标为已阅、撤销已阅与取消关注。关注只观察与记录，不自动下载、不自动发送。
- **关注过滤**：种子库与新发现可叠加「只看关注」过滤，发现分类计数与当前筛选命中分开显示。
- **版本弹窗三层作用域**：明确区分「当前筛选命中 / 本窗口全部事件 / 全部已知版本」；发现窗口下「本窗口」仅放宽查看，列表与一键发送继续使用当前筛选命中范围；浏览层只读。
- **发现窗口文案**：近 24 小时 / 近 7 天，分类计数显示窗口内数量/当前筛选命中数量；移动端收起说明与汇总行，保留分类与筛选入口。
- **评分证据**：JavDB 评分人数解析支持简体/繁体中文与英文标注、千分位与 0 票；没有明确人数标注时不把裸数字当票数。

## 修复

- 修复版本弹窗因展示语言参数误入严格中文过滤、在无译文库中显示 0 个版本的问题；展示语言与查询作用域分离。
- 修复关注卡片标题使用代表种子标题而不是作品标题的问题。
- 修复关注卡片封面路径只接受带 covers/ 前缀、裸文件名封面 404 的问题。
- 修复评分解析只识别单一语言标注、把裸数字误当票数的问题，并补充多语言与 0 票测试。
- 修复新发现筛选条件与当前命中计数混用导致的误解：窗口计数与命中计数分别展示。

## 性能与维护

- 本地合成基准（22,000 / 44,000 条 fixture，10 次采样，19d 基线同机对照）：
  - 22k default p95 333.5 ms（基线 306.4 ms，+8.8%）；preferred p95 356.9 ms（基线 347.9 ms，+2.6%）。
  - 44k default 重跑 p95 507.1 ms（基线 499.0 ms，+1.6%）；preferred p95 589.7 ms（基线 588.4 ms，+0.2%）。
  - 新发现 discover=all 较慢：22k p50 1392.7 / p95 1633.0 ms，44k p50 2055.2 / p95 2147.6 ms；作为已知取舍记录，不改变抓取或发送频率。
- 未改变智能发送、候补、采集调度与 qB 边界；未新增后台循环。
- 文档同步 README、ARCHITECTURE 与发布说明。

## 配置或迁移

- 新增幂等表 `work_watchlist(user, code_key, followed_at, read_through, read_keys, updated_at)` 与索引 `idx_watch_code`；不改旧表结构，不做历史回填。
- 关注记录按用户隔离，沿用现有登录态；未登录本地模式使用 local 用户。
- 升级前创建 SQLite 恢复点；无需手动迁移步骤。

## 验证与镜像

- 后端：`pytest` 626 passed；前端：`vitest` 20 文件 / 129 passed；`tsc --noEmit` 通过；`pnpm build` 通过。
- 本地合成截图 30 张（标签「合成数据 / SYNTHETIC PREVIEW」）；qBittorrent 模拟 add 调用 0 次。
- CI：代码提交 e6bb512 的 CI [50598366398](https://github.com/DaDaDa12138/suk-tor/actions/runs/50598366398) 通过（后端测试与前端构建）。
- Release workflow：[50598736875](https://github.com/DaDaDa12138/suk-tor/actions/runs/50598736875) 成功，生成唯一标签 v2026-12-19e 并推送镜像；GitHub Release：https://github.com/DaDaDa12138/suk-tor/releases/tag/v2026-12-19e （2026-12-20T07:54:19Z 发布）。
- 镜像 digest：索引 sha256:1db9ddc8e3616814546adc2e2a808792eaaf3d514a2f62f5fae076d79367d7da；linux/amd64 manifest sha256:6752325fa52a7a96fdbec65ce8110f74116110cdb9bf368aebe7e9c087911004。
- 生产预检：在生产 SQLite 备份副本上以 --network none、SUK_WORKERS=0 启动候选镜像；integrity_check ok，torrents 45041，smart_operations 110，code_ratings 15830，work_watchlist 表存在；/api/health ok=true（total 45041 / with_cover 38028 / pending_cover 0）。
- 生产部署：scripts/upgrade.sh 2026-12-19e 成功，.suk-image=2026-12-19e、.suk-previous=2026-12-19d；升级前 restore point 为 /opt/suk/restore-points/suk-pre-2026-12-19e.db（268M，integrity ok）。容器健康，/api/health ok=true（db total 45041 / with_cover 38028 / pending_cover 0）；未授权 /api/feed、/api/sources/health、/api/watchlist/unread 均 401。
- 生产只读验证：/api/feed total 24209；discover=all&days=7 total 4455；/api/sources/health 11 个来源全部启用，9 正常 / 2 需关注；/api/watchlist total 0（nick 未关注任何作品，未做生产写入）；/api/watchlist/unread works 0；/api/downloads/smart/operations total 110；/api/deferred waiting 94 / review 94 / sent 63 / expired 10 / due 0，worker_alive true；/api/downloads 只读 18 条。未执行线上关注、发送、重试或探测。
- 生产截图 29 张（桌面 1440×900、平板 1024×768 与 834×1194、手机 393×659、320/430 宽），敏感字段使用不透明遮罩，关注页为空状态（未做生产写入）。
- 清理：删除旧镜像 2026-12-19c 与 restore point suk-pre-2026-12-19d.db；保留镜像 2026-12-19e/latest、2026-12-19d、2026-12-17c 与 restore point suk-pre-2026-12-19e.db；未 prune、未删除数据。df 前后均为 57G/98G（61%），restore-points 527M→268M。
- 已知限制：关注事件基于本地已收录版本/来源关系，不回溯未收录历史；discover=all 查询较慢（44k 合成 p95 约 2.1s）；翻译未配置时保持原文；生产关注页因只读验证为空状态；未做生产规模性能基准。
