# Suk v2026-12-19d 发布说明

- 版本：v2026-12-19d
- 日期：2026-12-20
- 类型：功能与数据一致性增强

## 新增

- **新发现工作台**：种子库顶部「新发现」按服务端锚点查询近 24 小时 / 7 天事件，分为全部、新收录作品、已有作品新增版本、已有 hash 新来源、同番号有下载历史的新版本。窗口原始计数与当前筛选命中计数分开显示；分类按事件定义，不冒充发布时间；同一 hash 多来源全局只算一次。
- **卡片与版本弹窗发现作用域**：从新发现进入版本弹窗时默认显示「本窗口版本」，可显式切到「全部已知版本」仅放宽查看；列表与一键发送使用同一发现作用域。卡片显示窗口版本数、新增版本/新来源数、最近事件时间。
- **版本并排对比**：可勾选 2–3 个版本对比体积、实测/收录做种、时间可信度、来源与下载历史，仅使用已加载数据，不触发网络探测，与发送选择互不影响。
- **逐来源翻译隔离**：翻译目标、状态与失败计数按来源自己的标题修订维护；来源禁用或关闭中文偏好后不再请求翻译；迟到的旧修订响应丢弃；设置页可配置来源标题翻译偏好，采集源状态显示 ok/pending/stale/failed/giveup/skip 计数。
- **JavDB 详情与评分证据**：区分合法空磁力与详情结构未知/权限页不可读；评分人数支持千分位并保留未知；评分结构变化保留旧有效评分并单独计数。

## 修复

- 修复旧 hash 通过新来源关系进入发现窗口时，卡片推荐仍按旧发布时间过滤、可能给出空候选的问题；发现排序下 days 过滤改用事件时间。
- 修复版本弹窗底部操作栏在移动端和平板遮挡版本列表的问题：操作栏移入 Modal 独立 footer，不再 sticky 覆盖滚动内容。
- 修复旧来源翻译在标题更新后仍被当作有效译文、失败计数无法按修订重置的问题。
- 修复 Toast 定时器在测试卸载后触发 `window is not defined` 的偶发失败。
- 修复 JavDB 显式空磁力容器被误判为解析失败、评分票数缺失被写成 0 的问题。

## 安全边界

- 未新增对外抓取入口；发现查询只读本地 SQLite。
- 版本对比与推荐展示只使用本地数据，不发起实时探测。
- JavDB 结构未知、权限页不可读继续按失败退避处理，不刷新成功时间、不写评分。
- 生产发布仅部署与只读验证，未在线上执行发送、重试或探测操作。

## 迁移

- 无新表、无破坏性结构变更；沿用 v2026-12-19c 的幂等 `source_translations` 表。
- 旧 scope token（SCOPE_VERSION 2）与旧游标（v3）因版本升级自然失效，前端刷新后重新签发/查询。

## 性能实测

本地合成基准（22,000 条 fixture，15 次采样，`scripts/bench_feed.py`，结果 `/tmp/suk-v19d-bench.json`）：

| 场景 | HTTP p95 ms | SQL p95 ms | 计数 p95 ms | 推荐 p95 ms |
| --- | ---: | ---: | ---: | ---: |
| default | 294.29 | 189.45 | 32.44 | 87.68 |
| 30d | 293.87 | 188.75 | 30.56 | 83.35 |
| all_versions | 164.13 | 140.83 | 59.46 | 98.09 |
| preferred | 323.58 | 209.85 | 66.54 | 85.01 |
| source | 286.07 | 255.18 | 48.52 | 6.70 |
| rating | 148.50 | 52.92 | 22.72 | 70.23 |

序列化响应约 102–106 KB。以上为本地合成数据，不等同生产规模；未做与上一版本的同机对照基准。

## 验证与已知限制

- 后端：`pytest` 619 passed；前端：`vitest` 20 文件 / 129 passed；`tsc --noEmit` 通过；`pnpm build` 通过。
- 本地合成截图 27 张（标签「合成数据 / SYNTHETIC PREVIEW」），qBittorrent 模拟 add 调用 0 次；覆盖桌面、平板横竖屏与 320/393/430/768 宽度，均无横向溢出。
- CI：代码提交 149105d 的 CI [50523816567](https://github.com/DaDaDa12138/suk-tor/actions/runs/50523816567) 通过（后端测试与前端构建）。
- Release workflow：[50524077184](https://github.com/DaDaDa12138/suk-tor/actions/runs/50524077184) 成功，生成唯一标签 v2026-12-19d 并推送镜像；GitHub Release：https://github.com/DaDaDa12138/suk-tor/releases/tag/v2026-12-19d （2026-12-19T18:32:55Z 发布）。
- 镜像 digest：索引 sha256:d0936a830b785aa7ccf98882de1bbb1ee8b9760996f87865818dd060227eb83a；linux/amd64 manifest sha256:64179cb58b76c778ca709b09196a27fdc2c1b97a18fcbf1cfcaaf9175c92e419。
- 生产预检：在生产 SQLite 备份副本上以 --network none、SUK_WORKERS=0 启动候选镜像；integrity_check ok，torrents 43937，smart_operations 110，code_ratings 15642，/api/health ok=true。
- 生产部署：scripts/upgrade.sh 2026-12-19d 成功，.suk-image=2026-12-19d、.suk-previous=2026-12-19c；升级前 restore point 为 /opt/suk/restore-points/suk-pre-2026-12-19d.db（260M，integrity ok）。容器健康，/api/health ok=true（db total 43947 / with_cover 36999 / pending_cover 0），未授权 /api/feed 与 /api/sources/health 均 401。
- 生产只读验证：/api/feed total 23904；discover=all&days=7 total 4392（窗口 14020 hash，分类 new_work 9622 / new_version 3571 / new_relation 827 / downloaded_new 1490）；/api/sources/health 11 个来源全部启用，9 正常 / 2 需关注，result_counts new_versions 3 / new_relation 3 / no_new 1；/api/downloads/smart/operations total 110；/api/deferred waiting 94 / review 94 / sent 63 / expired 10；/api/downloads 只读 65 条。未执行线上发送、重试或探测。
- 生产截图 26 张（桌面 1440×900、平板 1024×768 与 834×1194、手机 393×659、320/430 宽），敏感字段使用不透明遮罩；本地合成截图 27 张，均标注合成数据。
- 已知限制：新发现按服务端锚点与本地事件时间计算，锚点变化后同一窗口边界可能轻微移动；翻译服务未配置时保持原文；并排对比上限 3 个版本，仅展示已加载数据。
