# v2026-12-20a 发布说明

- 版本：v2026-12-20a
- 日期：2026-12-20（Asia/Shanghai）
- 代码提交：7459f3eb2012146289bfbe72f4ef845c4248722d（`feat(feed): 新增快速视图并修复关注范围与发现查询性能`）
- 文档提交：本次 `docs(release)` 提交（记录部署与验证；SHA 见 GitHub 提交历史）
- 标签：v2026-12-20a -> 7459f3eb2012146289bfbe72f4ef845c4248722d
- 生产状态：已部署 2026-12-20a（上一版 2026-12-19e），容器 healthy

## 新增

- **快速视图方案**：种子库工具栏新增「快速视图」横向方案条，内置「全部优选」「近24h新版本」「只看关注」三个只读模板；内置方案不会被改写，用户修改会保存为自己的副本。
- **保存/应用/编辑方案**：「保存当前筛选」可命名并预览当前条件，支持应用、重命名、更新、删除，最多保存 20 个方案、固定 3 个到顶部；方案按登录账号隔离保存在本机浏览器，只保存可重现的查询语义。
- **方案状态与失效提示**：应用方案原子替换全部有效筛选、进入普通库或新发现视图、重置第一页并取新的服务端时间锚点；额外手动修改后显示「已调整」；方案引用的来源被删除或禁用时显式提示并打开编辑，不会静默回退到全库；清空方案回到默认浏览，不改全局设置。
- **只看关注真实空态**：无关注时「只看关注」返回真实 0 条，并提供「去关注作品」入口；保存/应用方案、关注、标阅、查看计数不触发抓取、探测、发送或候补。
- **评分尝试位置与可信出处分离**：`code_ratings` 新增 `attempt_url`/`attempt_detail_id` 记录最近尝试，失败/身份冲突不再把已验证评分连接到失败尝试的 URL 或详情身份。

## 修复

- **只看关注只传参数未过滤 SQL**：`repo_list.list_torrents` 现在对所有列表、计数、facet 与 `count_only` 路径统一加 `EXISTS (SELECT 1 FROM work_watchlist ...)` 成员过滤；未关注任何作品时结果与计数为 0，不再回退全库。关注用户只由服务端认证身份派生。
- **关注范围失效**：关注集合修订 `watch_revision` 进入游标签名，`smart.SCOPE_VERSION` 升到 4；取消关注、重新关注、标阅后旧 cursor/scope token 失效，最终提交前复核成员关系，范围外直接拒绝且 0 add。
- **标阅吞掉较早或同秒事件**：`mark_read` 只标记明确提交的事件 key，不再推进 `read_through`；两个不同时间或同秒事件中只标较新者，较早/同秒事件保持未读。
- **撤销覆盖另一个标签页**：标阅返回绑定用户、作品、`watch_id`、`followed_at`、revision 的短期撤销凭证；`restore_read` 校验凭证与当前 revision 后 CAS 写回，过期、重放、并发标阅或取消后重新关注都会拒绝，不信任客户端时间。
- **关注事件证据**：新增关系事件检查来源启用状态，来源级体积不足时不借用全局 `t.size_bytes`；已停用来源历史保留展示但明确不是发送候选；已下载台账与当前 qB 状态、历史发送状态分开。
- **来源内搜索串用全局标题**：来源视图搜索只匹配该来源自己的标题/有效译文、infohash 与 code_key，不再命中其它来源共享同一 hash 的标题。
- **译文写入复核**：`set_source_translation`/`mark_source_translation_failed` 在事务内复核来源存在、启用与中文偏好；无 `expected_src_hash` 时也执行，偏好关闭后迟到写入被拒绝。
- **版本弹窗作用域**：`SCOPE_VERSION=4` 与关注修订绑定，旧范围不再复用。

## 性能对照

本地合成 44k 结构，同机、同 SQLite、TestClient HTTP，20 次样本（预热 3 次），19e（0c1bfa5）对照本版；以下为合成基准，不代表生产性能。

| 场景 | 19e p50 / p95 (ms) | v20a p50 / p95 (ms) | 说明 |
| --- | --- | --- | --- |
| discover=all, 7d | 2041.4 / 2106.8 | 931.4 / 963.3 | p95 约 -54%，一次条件计数 + 窗口关系聚合 |
| feed 默认 | 492.9 / 2235.5 | 476.1 / 489.8 | p50 -3.4%；19e p95 含离群值 |
| 优选 | 567.5 / 603.0 | 552.0 / 579.2 | -2.8% / -3.9% |
| discover=new_version, 7d | 819.1 / 4586.0 | 599.2 / 692.1 | 19e p95 含离群值 |
| discover=all, 1d | 977.3 / 1077.6 | 583.9 / 604.8 | p95 -44% |
| 关注列表（200 个关注） | 299.6 / 306.7 | 11.0 / 14.8 | 19e 未真正 SQL 过滤，非等价基线；本版才正确过滤 |
| 关注未读摘要（200 个关注） | 148.9 / 150.8 | 8.4 / 14.9 | 同上，仅结构性能参考 |

- 关注列表改为批量取关注行、批量生成事件、分块批量取代表种子，避免逐作品 N+1；较重路由放到线程执行。
- 发现计数由五次扫描合并为一次；facet 使用只计数路径；发现排序的窗口关系由逐行相关子查询改为一次聚合。
- 新增 `idx_si_source_first(source_id, first_at, infohash)` 支持来源窗口/发现关系查询。

## 安全边界

- 快速视图仅本地只读查询语义：不保存 session、cookie、源站私有 URL、磁力、qB 地址/路径、hash 下载目标、scope token、页码/cursor、已阅状态或提交授权；损坏/未知 schema 安全失效为空。
- 保存、应用、编辑方案、关注、标阅、撤销、查看计数、版本比较均不发起外部网络请求，不自动添加规则、关注、下载、探测或候补；FakeQbit 计数保持 0 add。
- 一键发送仍从当前有效过滤重新签发 token，不从保存方案恢复旧授权；取消关注后旧 token fail closed，最终提交前复核范围与证据。
- 未改变 qB 只读与单次显式 add 的边界；94 条旧 review 候补保持隔离。

## 迁移

- 新增 `work_watchlist.revision`、`work_watchlist.watch_id` 与 `code_ratings.attempt_url`、`code_ratings.attempt_detail_id` 列，幂等 ALTER TABLE；旧关注记录保留原 `read_through`/`read_keys`，不批量推断未读。
- 新增幂等索引 `idx_si_source_first`；无其它表结构变更、无数据回填、无清库。
- `smart.SCOPE_VERSION=4`，升级后旧范围 token 失效，需要重新点击发送；升级前仍需 SQLite 恢复点与隔离副本预检。

## 验证与已知限制

- 测试：后端全量 pytest 635 passed；前端 Vitest 20 文件 142 passed；`tsc --noEmit` 与 `pnpm build` 通过。
- 前端构建文件：`index-DXzk5-_a.js`、`index-BftX_e2l.css`（以 CI/镜像内构建为准）。
- CI：[50628026824](https://github.com/DaDaDa12138/suk-tor/actions/runs/50628026824) 成功；Release workflow：[50628386711](https://github.com/DaDaDa12138/suk-tor/actions/runs/50628386711) 成功；GitHub Release：[v2026-12-20a](https://github.com/DaDaDa12138/suk-tor/releases/tag/v2026-12-20a)（2026-12-20T13:01:19Z）。
- 镜像：`nick404/suk:2026-12-20a` / `latest`；index digest `sha256:de713dc08fe859b4f7c582fb34b919dee93414350e5b93a925d0b05b75dc7634`；linux/amd64 manifest `sha256:0aec7d3c6098dafb59e9839a285cf0de8be0987df4fc91c53718a6fb49182a31`；attestation manifest `sha256:7d9d9245af186241da8d4e475a1d3238eab9ea363eb5ee659942adbae6737100`；生产运行镜像 ID `sha256:aff4c953493aaa8e2096f9ad318a30467d90a9795487159883dd22f3d31282ef`。
- 生产镜像内前端构建：`index-DXzk5-_a.js`、`index-BftX_e2l.css`、`DetailModal-ByzHtUvY.js`、`RulesPage-Q6fRHCrO.js`、`SettingsPage-CRa5aDPs.js`、`react-CrowJ5J7.js`。
- 候选镜像预检（生产 SQLite 备份副本，`--network none`、`SUK_WORKERS=0`）：启动日志确认 `background workers disabled (SUK_WORKERS=0): 只提供页面与 API，不主动抓取`；`/api/health` ok=true，db total 45152、with_cover 38126、pending_cover 0；`PRAGMA integrity_check` ok；torrents 45152、smart_operations 110、code_ratings 15863、work_watchlist 0；新列 `work_watchlist.revision/watch_id` 与 `code_ratings.attempt_url/attempt_detail_id` 已存在。预检容器与副本随后删除。
- 生产部署与只读验证：先在运行中实例用 SQLite backup 创建恢复点 `/opt/suk/restore-points/suk-pre-2026-12-20a.db`（280,776,704 字节），`scripts/upgrade.sh 2026-12-20a` 升级成功；`.suk-image=2026-12-20a`、`.suk-previous=2026-12-19e`，容器 healthy。健康检查 ok=true，db total 45158、with_cover 38127、feed item_count 75；未认证访问 `/api/feed`、`/api/sources/health`、`/api/watchlist`、`/api/watchlist/unread` 均 401。使用临时会话只读校验（随后删除，未写入任何业务数据）：feed total 24281；discover=all 近 1 天 total 692（窗口 2810 hashes，new_work 1564 / new_version 927 / new_relation 319 / downloaded_new 126；筛选后 2607 hashes / 692 组），近 7 天 total 4416（窗口 14751 hashes；筛选后 13003 hashes / 4416 组）；来源 11 个、启用 11、正常 9、需关注 2（均为 JavDB 详情页批次失败：`JavDB · 无码` 60/60、`JavDB · 无码标签` 40/40）；关注为空（works 0 / events 0）；smart operations total 110；候补 waiting 94 / review 94 / sent 63 / expired 10 / due 0，worker_alive true；下载只读任务 17 个。未触发发送、探测、重试、评分或关注写入。
- 截图：生产只读实拍 31 张（1440x900、1024x768、834x1194、393x659、430x700、320x700）+ 合成预览 24 张（已剔除重复的 `desktop-detail-footer.png`）；清单与 PNG sha256 随审计交付包 `screenshots.zip` 提供。生产敏感字段使用 `#161616` 实心不透明遮罩，来源健康面板无敏感内容保持未遮罩。
- 已知限制：合成基准仅覆盖 44k 与关注 0/20/200 场景，未跑 1000 关注规模；生产性能未做压力测试。快速视图保存在本机浏览器，不跨设备同步；生产未写入任何个人方案/关注/已阅数据，相关生产截图只展示内置方案与真实空态。自动发现查询仍受 SQLite 单机读路径限制。
