# Suk

[![CI](https://github.com/DaDaDa12138/suk-tor/actions/workflows/ci.yml/badge.svg)](https://github.com/DaDaDa12138/suk-tor/actions/workflows/ci.yml)

Sukebei / JavDB 种子索引 + qBittorrent 一键下载。后端 FastAPI + SQLite，前端 React 19 + Vite。

## 功能

- **多源索引**：Sukebei RSS、JavDB（有码 / 无码 / 榜单 / 标签 / FC2）、Knaben、The Pirate Bay、任意标准 RSS。
- **卡片墙**：封面、做种、体积、发布时间、番号、评分；搜索、分类、标签、片商、体积、做种、评分筛选；无限滚动与筛选记忆。
- **一键下载**：服务端代理 qBittorrent Web API，支持分类、保存路径、标签、限速、只下视频；台账记录已下载番号，qB 清任务后仍保留状态。
- **封面**：竖版优先选图、广告图跨番号去重、WebP 压缩、加载失败占位、横图铺满。
- **自动下载规则**：关键词 / 番号 / 标签 / 片商 / 评分 / 体积 / 做种条件，命中后通知并记录；规则不自动加种，下载由用户点击触发。
- **版本选择与死种候补**：JavDB 同番号多版本按 1–20 GiB 过滤并实时探测做种，优先发送当前最成熟的活种；手动下载遇死种会登记「待补种」，后台定期复检、活跃后自动补发，也可在下载页立即「安排复检」或取消。
- **下载工作台**：下载页固定区分「实时任务」与「候补队列」；实时任务支持按名称/番号/infohash 搜索、按 qB 真实状态筛选与排序，批量暂停/继续只作用于当前筛选结果。候补队列可查看等待、已送入 qB、已取消、已过期历史，支持分页、搜索、排序、逐条状态与时间、做种数未知/0 区分、安全复检与重新登记；实时任务与候补队列独立加载、独立报错并保留上次成功数据与时间，页面不可见时停止轮询。
- **自动过滤**：只下视频、过滤小体积广告视频，支持在下载页一键重新排队过滤全部任务。
- **源站上架时间**：卡片与详情显示源站发布或首次收录时间，默认按源站上架排序。
- **通知**：Webhook、Telegram、Bark。
- **代理池**：内置 mihomo，Clash 订阅展开为 8 个本地 HTTP 槽位，失败自动冷却、换节点。
- **标题翻译**：日文 / 英文标题自动翻成中文，DeepL / DLX / MyMemory / Google 多通道回退。
- **采集源状态**：种子库工具栏一键打开，按源显示启用状态、最近尝试/成功、最近结果、新增数量、下次计划与退避/限流剩余；错误脱敏并给出处理建议，支持受全局抓取锁与刷新间隔约束的单源立即检查，页面可见时低频自动刷新。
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

当前正式版本：**v2026-12-17b**（下载页升级为实时任务 / 候补队列工作台，补齐分页搜索、真实状态、安全复检与重新登记、串行发送与取消边界；修复候补空状态筛选与终态提示语义）。

```bash
TAG=2026-12-17b PUSH=1 scripts/release.sh 2026-12-17b   # 构建并推送镜像
HOST=root@your-server scripts/upgrade.sh 2026-12-17b     # 远端拉取、重建、健康检查、失败回滚
HOST=root@your-server scripts/rollback.sh                # 回到上一个版本
scripts/verify.sh nick404/suk:2026-12-17b               # 本地冒烟
```

镜像 tag 与源码 tag 使用同一个版本号（`2026-12-17b` / `v2026-12-17b`）。也可以在 GitHub Actions 里手动触发 `Release image`（需要仓库 secrets `DOCKERHUB_USERNAME` / `DOCKERHUB_TOKEN`），或继续用 `scripts/release.sh` 本地发布。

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
- [v2026-12-17b 发布说明](docs/RELEASE-NOTES-v2026-12-17b.md)：下载任务 / 候补工作台、状态语义、并发边界与迁移说明。
- [v2026-12-17a 发布说明](docs/RELEASE-NOTES-v2026-12-17a.md)：采集源状态面板、安全单源重试与迁移说明。
- API 文档：启动后访问 `/api/docs`。
