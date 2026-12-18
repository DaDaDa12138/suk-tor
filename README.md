# Suk

[![CI](https://github.com/DaDaDa12138/suk-tor/actions/workflows/ci.yml/badge.svg)](https://github.com/DaDaDa12138/suk-tor/actions/workflows/ci.yml)

Sukebei / JavDB 种子索引 + qBittorrent 一键下载。后端 FastAPI + SQLite，前端 React 19 + Vite。

## 功能

- **多源索引**：Sukebei RSS、JavDB（有码 / 无码 / 榜单 / 标签 / FC2）、Knaben、The Pirate Bay、任意标准 RSS。
- **卡片墙**：封面、做种、体积、发布时间、番号、评分；搜索、分类、标签、片商、体积、做种、评分筛选；无限滚动与筛选记忆。
- **一键下载**：服务端代理 qBittorrent Web API，只读查询并仅提交种子（可选保存路径与已有分类，不创建或修改远端分类）；标签、暂停、限速、过滤等 qB 偏好请直接在 qBittorrent 中管理。台账记录已下载番号，qB 清任务后仍保留状态。
- **封面**：竖版优先选图、广告图跨番号去重、WebP 压缩、加载失败占位、横图铺满。
- **订阅规则（发现规则）**：关键词 / 番号 / 标签 / 片商 / 评分 / 体积 / 做种条件，命中后只通知并记录，不自动加种、不写 qB。种子库默认「一键智能下载」由服务端按当前筛选范围选一条并核验后提交；版本列表里的精确选择、探测与「等待此版本可用并发送」是高级入口，仍只针对用户明确选中的具体 infohash。
- **版本选择与候补**：JavDB 同番号多版本按 1–10 GiB 聚合，每个 infohash 独立展示；版本弹窗实时探测做种并区分推荐、可发送、做种不足、未探测与未入选。手动发送只提交种子，不暂停、不限速；立即发送失败只返回机器可读原因（做种不足 / 探测未知 / 重复检查不可用），不会自动登记或授权未来发送；只有用户明确点击「等待此版本可用并发送」才登记候补并记录授权依据、来源与证据版本。智能发送使用持久化操作账本：POST 前记录请求，提交前先落盘选中版本、来源证据与目标快照，阶段与执行所有权用 CAS 推进；刷新或响应丢失后按 request_id 只读恢复，区分尚未提交 / 未确认 / 已确认，已确认不被迟到失败降级。旧版自动补发候补会标为「需复核」，需明确重新登记后才参与发送。
- **优选浏览**：种子库工具栏提供「优选 1–10 GiB / 全部种子 / 未入选」服务端视图，新用户默认优选，已保存的显式筛选保持不变。优选只按番号、体积范围、启用来源关系与来源证据冲突做静态入选，不把实时做种或探测当硬门槛；卡片推荐只从当前搜索、分类、体积、做种、时间、标签等有效候选集里选，推荐版本与代表 hash 的体积/做种分开显示。「查看该番号全部版本」展示每个 hash 自己的属性与来源证据；未知或冲突的来源证据不会借用其它来源，无番号条目不可发送。「未入选」是「优选」在相同过滤集合内的精确补集（NULL/0 大小不会丢行）；评分排序游标保留小数与票数，最近 N 天翻页固定同一时间锚点，`source_order` 只对有效 JavDB 来源生效，其它视图统一回退到日期排序。
- **下载工作台**：下载页固定区分「qB 实时任务（只读）」「Suk 待发送」「发送记录」；发送记录展示服务端实际选中的版本、来源、探测时间/做种与检查结果，支持按 request_id 定位（非第一页也能取回）；未确认记录只能只读核对 qB，不自动重发、不批量重试，旧记录没有选中 hash 时不能借用代表 hash。实时任务支持按名称/番号/infohash 搜索、按 qB 真实状态筛选与排序，状态与进度只读同步，下载、暂停、限速、删除请到 qBittorrent 操作。候补队列可查看等待复检、已送入 qB、已取消、已过期历史，支持分页、搜索、排序、逐条状态与时间、做种数未知/0 区分、安全复检与重新登记；实时任务与候补队列独立加载、独立报错并保留上次成功数据与时间，页面不可见时停止轮询。
- **qB 边界**：自动下载规则只通知与记录，不自动加种；后台只在用户明确授权且满足大小、来源与做种条件时提交候补种子。最终提交前复核当前权威 qB 目标快照（URL、保存路径、分类与凭证修订），目标变化即拒绝提交；凭证轮换与目标身份变化在只读核对中分开报告。旧版 qB 标签、暂停、限速、只下视频、小视频过滤与最大同时下载设置不再由 Suk 管理。
- **时间口径**：分别展示种子发布、源站首次发现、作品发售与时间未知；只有源站明确给出的绝对时间才计入「种子发布」，没有时间不拿首次发现冒充；旧库未验证的旧时间降级为「时间未知（历史记录）」。种子库默认按本作品最新种子 / 最近发现排序，分组返回组内最新时间及其来源；可切换种子发布 / 首次发现；「源站顺序」只在当前 JavDB 来源视图提供，不泄漏其它来源的站点排名。游标签名绑定排序/筛选/模式，条件变化时自动回到第一页。
- **通知**：Webhook、Telegram、Bark。
- **代理池**：内置 mihomo，Clash 订阅展开为 8 个本地 HTTP 槽位，失败自动冷却、换节点。
- **标题翻译**：日文 / 英文标题自动翻成中文，DeepL / DLX / MyMemory / Google 多通道回退。
- **采集源状态**：种子库工具栏一键打开，第一屏区分「采集可用性」与「详情待复检积压」（首次、信号变化、到期、尝试未完成、未知、已覆盖待清理、冷却中、可排期与最早等待；未知显示「尚无记录」而非 0），可按有待复检/需关注筛选；按源显示启用状态、最近尝试/成功、最近结果、新增数量、下次计划与退避/限流剩余；错误脱敏并给出处理建议，支持受全局抓取锁与刷新间隔约束的单源立即检查，页面可见时低频自动刷新。详情折叠区展示本轮真实请求、详情请求/缓存命中、信号变化、磁力行解析/重复/截断、限流提前停止、持久化数量与详情状态提交数，区分「本轮采集」与「成功持久化」；待复检积压区分物理行、真实待复检与已覆盖待清理，超过 5000 行扫描上限时明确标注分类不完整（scanned / total / truncated），不把已扫描前缀当作全量。
- **可观测与维护**：`/api/metrics`、`/api/health`、`/api/sources/health`、备份、保留策略、FTS5 全文搜索、VACUUM。
- **单用户登录**：首次启动用默认账号登录后，必须先设置新的用户名和密码才能进入应用；会话走 HttpOnly Cookie，连续失败锁定，改密后旧会话失效。脚本固定口令只接受 `X-Suk-Token` / `Authorization: Bearer` 请求头。

## 快速开始

```bash
git clone https://github.com/DaDaDa12138/suk-tor.git
cd suk-tor
docker compose up -d
```

打开 `http://localhost:8787`，首次启动用默认账号 `admin` / `adminadmin` 登录；登录后会强制进入「首次安全设置」页，必须设置新的用户名和密码才能进入种子库、下载任务和设置。

升级说明：旧安装如果已经改过默认密码，不会被强制改密；仍在使用默认密码的老安装首次登录后需要完成安全设置。固定口令不再接受 URL 里的 `?token=`，请改用 `X-Suk-Token` 或 `Authorization: Bearer` 请求头。

数据都在 `./data`：SQLite、封面、图集、`secret.key`。备份这个目录即可。

不用 Docker 也可以：

```bash
python3 -m venv .venv && .venv/bin/pip install -r backend/requirements.txt
cd frontend && npm ci && npm run build && cd ..
PYTHONPATH=backend .venv/bin/uvicorn app.main:app --port 8787
```

## 环境变量

| 变量 | 默认 | 说明 |
| --- | --- | --- |
| `SUK_DATA_DIR` | `./data` | 数据目录 |
| `SUK_WORKERS` | `1` | `0` 关闭 RSS / 封面 / 翻译等后台循环 |
| `SUK_PORT` | `8787` | 监听端口 |
| `SUK_HOST` | `0.0.0.0` | 监听地址 |
| `SUK_ROOT_PATH` | 空 | 子路径部署，如 `/suk` |
| `SUK_SQLITE_CACHE_MB` | `32` | SQLite 页缓存 |

其余配置在「设置」页：qBittorrent、RSS 源、抓取间隔、封面并发、代理订阅、翻译通道、通知、备份与保留策略。

## 开发

```bash
# 后端
.venv/bin/uvicorn app.main:app --app-dir backend --reload --port 8787

# 前端（Vite，代理到 8787）
cd frontend && npm run dev

# 测试
.venv/bin/python -m pytest -q
cd frontend && npm run test && npx tsc --noEmit && npm run build

# 一把梭
scripts/ci.sh
```

## 部署与发布

生产部署、HTTPS 反代、备份与故障处理见 [docs/DEPLOY-REMOTE.md](docs/DEPLOY-REMOTE.md)。

当前正式版本：**v2026-12-18a**（v2026-12-17m 热修复：清晰度证据冲突的版本不再进入「符合条件」，未入选原因优先显示冲突；其余版本级证据、候选漏斗、提交闸门、发送记录与采集源统计保持不变）。

```bash
TAG=2026-12-18a PUSH=1 scripts/release.sh 2026-12-18a   # 构建并推送镜像
HOST=root@your-server scripts/upgrade.sh 2026-12-18a     # 远端拉取、重建、健康检查、失败回滚
HOST=root@your-server scripts/rollback.sh                # 回到上一个版本
scripts/verify.sh nick404/suk:2026-12-18a               # 本地冒烟
```

镜像 tag 与源码 tag 使用同一个版本号（`2026-12-18a` / `v2026-12-18a`）。也可以在 GitHub Actions 里手动触发 `Release image`（需要仓库 secrets `DOCKERHUB_USERNAME` / `DOCKERHUB_TOKEN`），或继续用 `scripts/release.sh` 本地发布。

## 目录

```
backend/app/          FastAPI：feed、covers、qbit、proxy、rules、translate、api/
backend/tests/        pytest
frontend/src/         React：FeedPage、DetailModal、DownloadsPage、RulesPage、SettingsPage
scripts/              发布、升级、回滚、冒烟、封面修复、基准
docs/                 部署文档与设计记录
data/                 运行数据（不入库）
```

## 文档

- [架构与运行审查](docs/ARCHITECTURE.md)：当前分层、数据流、循环与已修复的运行问题。
- [设计细节与实测记录](docs/DESIGN.md)：抓取、封面、代理、性能、数据库演进。
- [远程部署](docs/DEPLOY-REMOTE.md)：Docker Hub、OpenResty、证书、升级与回滚。
- [v2026-12-18a 发布说明](docs/RELEASE-NOTES-v2026-12-18a.md)：v2026-12-17m 热修复，清晰度冲突不再算作符合条件，原因文案优先显示冲突。
- [v2026-12-17m 发布说明](docs/RELEASE-NOTES-v2026-12-17m.md)：版本级证据与冲突、候选一致性与漏斗、qB 配置快照闸门、版本对比工作台与移动端候补首屏。
- [v2026-12-17l 发布说明](docs/RELEASE-NOTES-v2026-12-17l.md)：种子库窄投影与游标/筛选修复、智能发送恢复与单调状态、迁移矩阵与回滚闸、移动端紧凑化。
- [v2026-12-17k 发布说明](docs/RELEASE-NOTES-v2026-12-17k.md)：修复 v2026-12-17j 旧库升级索引顺序问题；含智能发送操作账本、发送历史、JavDB 待复检分类与紧凑工作台。
- [v2026-12-17j 发布说明](docs/RELEASE-NOTES-v2026-12-17j.md)（有缺陷，已由 v2026-12-17k 替代，勿部署）：旧库启动时索引先于补列创建。
- [v2026-12-17i 发布说明](docs/RELEASE-NOTES-v2026-12-17i.md)：种子库智能下载、范围令牌、幂等并发边界与移动端卡片重排。
- [v2026-12-17h 发布说明](docs/RELEASE-NOTES-v2026-12-17h.md)：版本与来源弹窗重做、优选卡片、采集源状态面板与安全单源检查。
- [v2026-12-17g 发布说明](docs/RELEASE-NOTES-v2026-12-17g.md)：旧授权候补降级与复核统计修正。
- [v2026-12-17f 发布说明](docs/RELEASE-NOTES-v2026-12-17f.md)：优选种子库、来源证据隔离、有界详情复检计划与统一候补授权契约。
- [v2026-12-17e 发布说明](docs/RELEASE-NOTES-v2026-12-17e.md)：采集统计白名单与长轮询心跳修复。
- [v2026-12-17d 发布说明](docs/RELEASE-NOTES-v2026-12-17d.md)：显式候补授权、来源证据与版本推荐、JavDB 真实增量、时间/游标语义与回滚安全闸门。
- [v2026-12-17c 发布说明](docs/RELEASE-NOTES-v2026-12-17c.md)：qBittorrent 只读 + 提交边界、多版本与时间口径、候补复核与下载页工作台调整。
- [v2026-12-17b 发布说明](docs/RELEASE-NOTES-v2026-12-17b.md)：下载任务 / 候补工作台、状态语义、并发边界与迁移说明。
- [v2026-12-17a 发布说明](docs/RELEASE-NOTES-v2026-12-17a.md)：采集源状态面板、安全单源重试与迁移说明。
- API 文档：启动后访问 `/api/docs`。
