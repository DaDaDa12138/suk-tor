# Suk — Sukebei 视频种子索引 + qBittorrent 一键下载

把 `sukebei.nyaa.si` 的 *Real Life - Videos*（`c=2_2`，Trusted only / `f=2`）RSS 变成一个本地 Web 应用：
**卡片墙浏览 → 自动抓封面 → 点一下就把磁力链接送进 qBittorrent 开始下载**。

- 后端：FastAPI + SQLite(WAL) + 后台 RSS 轮询 / 封面单 worker
- 前端：React 19 + Vite 7 + TypeScript，暗色卡片墙
- qBittorrent：服务端代理调用 Web API v2（浏览器不直连，绕开 CORS 与 CSRF）

> **文档性质与当前口径（2026-12-27）**：本文是早期设计记录与问题复盘（2026-11～12 中旬），保留当时的实测与取舍；当前实现与线上核对限制以 [ARCHITECTURE.md](ARCHITECTURE.md) 和 [THREE-SOURCE-INTEGRATION-REVIEW.md](THREE-SOURCE-INTEGRATION-REVIEW.md) 为准。文中涉及时区/时间字段、`sort=added`/站点位次、游标分页、来源列表的段落已就地补充当前口径；未连接真实 JavBus API，JavDB/Sukebei 也未在本轮重新访问，不能把历史实测当作当前线上状态。

---

## 1. 功能

| 页面 | 能力 |
| --- | --- |
| 种子库 | 封面卡片墙（**瀑布流：每张封面按原图比例显示，不裁切也不留糊边**，`auto-fill` 自适应列数，可手动切 4/5/6 列；首屏有骨架屏）、卡片常显**视频大小**/做种/下载/发布时间、画质角标（4K/1080p/720p/VR，从标题识别）、**番号角标（右下角，可直接搜番号 / 看到 `×N` 时点开对比同番号的所有版本）**、标题/番号/infohash 搜索（`SIRO5715` 与 `SIRO-5715` 等价）、按时间/做种/下载/大小排序、**体积筛选（≥1/3/5/10 GB）**、只看有封面、屏蔽封面（公共场合）、**无限滚动**（滚到底自动接下一页；视口外的卡片块会卸载，300 条也只渲染几十张 DOM）、**默认按番号隐藏已下载**（服务端跳过 + 列表过滤；勾「显示已下载」可全部找回）、**隐藏已浏览**（点开过详情的不再出现）、**分类 chip 条**（全部 + 站点 9 个分类，带条数；点没有数据的分类会**当场自动建源抓一轮**，右侧还有「抓取过滤」档位 + 「抓一轮」按钮；**切换 Trusted only / No remakes / No filter 只做本地视图筛选**，不重新抓取、不会把别的档位的条目顶掉）、工具栏显示本页合计体积、**每 60 秒静默自动刷新**、切到别的页面再切回来，滚动位置和已加载的卡片都还在 |
| 详情弹窗 | 实时抓取详情页：**上一条/下一条（按钮 + ← → 键）**、大小、做种/下载/完成数、发布者、发布时间、文件清单、**图集（描述里的全部图片，点开灯箱放大、左右键翻页）**、简介原文、磁力复制、打开原页面 |
| 一键下载 | 「下载」按钮 → 后端把磁力链接 POST 给 qBittorrent（category / savepath / tags 全部来自设置）。已添加的种子有**三重标识**：卡片绿色描边 + 顶部绿条、封面左上实心绿标、按钮变绿；点下后那张卡还会闪一下绿光。标识分三态且**下完、删掉都不会掉**：在队列里是「✓ 已添加」，下完是「✓ 已下载」，从 qBittorrent 里删掉之后仍然显示「✓ 已下载过」（按钮变「再次下载」）。同一个番号的其它版本下过，会显示半透明虚线标「✓ 同番号下过」；在 qBittorrent 里手动加的任务，只要本站库里有这条种子，也会自动补记并亮标 |
| 下载任务 | 3 秒轮询 qBittorrent：进度、速度、ETA、做种数、状态；暂停/继续/移除/连同文件删除。列表接口带 5 秒远端快照缓存 + `ETag`（冷请求 ~0.9s，命中缓存 ~7ms，内容没变是 `304` 0 字节） |
| 筛选记忆 | 搜索词/排序/做种/体积/封面/页码写进 URL 与 localStorage，刷新与前进后退都还原；「复制链接」给出可分享的完整筛选链接；`?tab=downloads` 也能直接落地到下载页 |
| 自动下载 | 规则列表（开关/试跑/配额/命中记录）。匹配词支持番号与关键词、排除词、体积区间、最少做种、每轮上限、分类/路径/标签/暂停覆盖；`试跑` 先用最近 500 条看命中，`扫描历史` 显式补下最近 N 条 |
| 通知 | 新片命中 / 下载完成推一条；Webhook（POST JSON）、Telegram Bot、Bark 三个通道任选，设置页可「发测试通知」逐通道看结果 |
| 可观测性 | `/api/metrics` 输出 Prometheus 文本（种子/封面/轮询/下载/熔断），失败自动退避、图片站连续失败熔断 30 分钟 |
| 登录鉴权 | 首次启动默认 `admin` / `adminadmin`，登录后必须先完成首次安全设置（更换默认用户名和密码，否则业务接口返回 403）；会话走 HttpOnly cookie（30 天，签名里带 `session_epoch`，改密后旧会话立即失效）；连续错 5 次锁 60 秒；设置页「账号安全」可再次改用户名/密码。脚本固定口令只接受 `X-Suk-Token` / `Authorization: Bearer` 请求头；子路径部署用 `SUK_ROOT_PATH` |
| 数据维护 | 按保留天数清理老种子（下过的一律保留），连带删封面与图集 + FTS optimize + VACUUM；设置页顶部常驻**磁盘占用**（合计 + 数据库/封面/图集/日志四项明细，每 20 秒自刷新）；「重抓封面」把失败/无图的条目重新排队 |
| 标题翻译 | 抓到的日文/英文标题自动翻成中文：卡片上中文当主标题、原文缩进一行小字，工具栏「标题：中文 / 原文」一键切换（`?lang=src` 会写进 URL 和分享链接），详情页可单条「翻译标题」。默认走 **DeepL 的免密钥通道**（服务端直连，不填 API key），也可以指向自建的 DLX / DeepLX-Serverless；按批翻译、限流自动退避；上游 429 / 5xx / 连不上时自动切到 MyMemory → Google（都不需要 key），某个通道失败后冷却 10 分钟；译过的按源标题 sha1 缓存，标题变了会自动重翻；搜索同时命中中文与原文 |
| 自带代理池 | 设置页贴一条 Clash 订阅，镜像里自带的 mihomo 内核把它展开成 8 个本地 HTTP 槽位（`127.0.0.1:17901-17908`），抓 JavDB 时按槽位分流：某条出口被 403/429 就记账、冷却、换节点；订阅里有 600 个节点、十几种协议，不需要宿主机装任何东西，换台机器部署照样能用 |
| 观众评分 | JavDB 的「評分」按番号抓下来，显示成封面上的 `★ 4.7 60`（不占标题区、不挡按钮）；**按评分排序**（没评分的沉底，不当 0 分）；详情弹窗有「评分」一行，没抓到可以「现在取分」；抓 JavDB 列表时顺手存（零额外请求），只有 nyaa 的片子才走搜索补抓——那条路限流严格，串行 + 每日预算 + 指数退避，设置面板可调节奏 |
| 全文搜索 | SQLite FTS5 trigram 索引做子串匹配（日文/中文/番号都行），2 个字符以下自动退回 LIKE；60k 行实测选择性查询快 20 倍 |
| 只下视频 | 加种后按扩展名把 jpg / url / nfo 等附件设为「不下载」，字幕（srt/ass）保留；同时按体积识别**伪装成 mp4 的广告**（见 7.10）；magnet 元数据没到时自动等下一轮，任务页能手动补一刀，也能一键「重新套用过滤」 |
| 限速与队列 | 单任务限速（全局 / 1 / 5 / 10 / 20 MB/s）+ 全局下载限速与最大同时下载数；填 0 会把 qBittorrent 还原成改之前的值，不会悄悄改掉你的 WebUI 设置 |
| 多站点源 | 除 Sukebei 外还支持 **Knaben 聚合**（1337x / TPB / TokyoTosho 等，XXX 分类 10000+ 条）、**The Pirate Bay**（apibay JSON，cat=500 成人）、**任意标准 RSS**（条目里带磁力或 infoHash）；设置页有 3 个 JavDB 推荐源一键添加，源卡片可按类型改关键词，非 Sukebei 源不显示分类条；选中 JavDB 源时分类条换成「有碼/無碼 + 标签（巨乳/字幕/高清…）+ 片商」的本地分面 chip，可按标签组合筛选 |
| 多订阅源 | 设置页可加多条 RSS（不同分类 / 关键词），各自开关、名称、**站点分类 / 过滤档位（下拉，会回写进 RSS 地址）**、qBittorrent 分类；加源时有**分类 / 过滤 / 关键词**三件套，选完自动生成 RSS 地址（也可以直接粘地址）；首页分类条点空分类会自动建源抓一轮，右侧「抓取过滤」+「抓一轮」可换档重抓；工具栏另有一个按源筛选的下拉（只有一条源时不显示） |
| 抓取数量 | 设置里可填「种子库目标条数」（0 = 只抓 RSS 最新 75 条，最大 5000）。填了正数，每轮轮询会按需翻列表页把历史补齐到目标值，补够就停、单次最多 12 页、每页间隔 3 秒 |
| 移动端 | ≤900px 固定两列（768 平板不再挤三列）、≤380px 一列；「列数」在手机上可选 1 列（大封面）/2 列；底部四个 tab、筛选收进「筛选 · N」抽屉、详情左右滑动翻上/下一条，顶栏从 166px 压到 62px |
| 前端性能 | 列表接口带 `ETag` + gzip（30 KB → 8.7 KB，切筛选再切回是 `304` 0 字节）；React / 设置页 / 自动下载 / 详情弹窗分包懒加载，首屏只下 index + react + css；切到后台标签页时轮询暂停 |
| 备份 | `./scripts/backup.sh` 用 SQLite backup API 取一致快照，连 `secret.key` 打成一个 tar.gz（2026-11-24a 起**默认不含封面/图集**，要含就 `--media`），按「个数 + 总量」双闸保留；`--verify` 会解出库并数一遍种子 |
| 开发环境 | `docker compose -f docker-compose.dev.yml up`：后端 `--reload`、前端 Vite HMR（改代码 3 秒内热更新，不整页刷新），端口与生产容器分开（8788 / 5181） |
| 设置 | qBittorrent 地址、用户名、登录密码、密钥（5.2+，填了优先于密码）、保存路径、分类、标签、添加后暂停；RSS 地址、轮询间隔、封面间隔、封面并发数、默认模糊、每页数量；账号安全（改用户名/密码、退出登录）；两个「测试」按钮会真的打一次接口并回显版本号与认证方式；「已下载番号」台账可搜索、手动加入、解除、导出 CSV |

---

## 2. 实测验证结论（不是文档抄来的，是在本机跑出来的）

| 项目 | 结果 |
| --- | --- |
| RSS 源 | `GET https://sukebei.nyaa.si/?page=rss&c=2_2&f=2` → **200 / 86 KB / 75 条**，字段含 `nyaa:seeders` `nyaa:infoHash` `nyaa:categoryId` `nyaa:trusted` |
| 缓存 | 响应**没有** `ETag` / `Last-Modified`，且 `cache-control: no-store` → 只能定时轮询，不能做条件请求 |
| `/download/*.torrent` | `robots.txt` 里 `Disallow: /download`，且站点声明 `Crawl-delay: 5` → 本项目**不下载 .torrent**，改用 magnet（信息哈希来自 RSS，tracker 用站点公布的 `sukebei.tracker.wf:8888`） |
| 封面 | 描述里的图是"看图页"不是直链：`/m/xxx.jpg` 返回 `text/html`，需读 `og:image` 拿到 `/m/ib/xxx.jpg`，302 后才是真 JPEG（实测 177 KB → 转 WebP 32 KB）。`_s.jpg` 缩略变体同样是 HTML，直接跳过 |
| 图床页（imagetwist 等） | **没有 `og:image`**，页面里 `<img>` 依次是关闭按钮 `i.t.net.ar/images/cerrar.png`、`/imgs/colored_logo.svg`、真图 `s10b.imagetwist.com/i/…jpg`、缩略图 `/th/…jpg`。取「第一个 http 图片」必然拿到关闭按钮 → 见 7.17 的打分取图 |
| qBittorrent | `v5.1.0` / **Web API 2.11.4**；`auth/login` 成功返回 `Ok.` + `SID` cookie；**跨域 `OPTIONS /api/v2/auth/login` → 501 且无 `Access-Control-Allow-Origin`** → 浏览器直连必然失败，必须服务端代理 |
| API 2.11 变更 | `torrents/add` 的 `paused` 参数改名为 `stopped`（2.11.0 起）。本项目读 `app/webapiVersion` 自动选参 |
| 失败也是 200 | `torrents/add` 失败时返回 **HTTP 200 + body `Fails.`**，只看状态码会误判成功 → 已按 body 判断 |
| 端到端 | 真机跑通：加种（stopped）→ 状态 `stoppedDL`、`category=suk`、`save_path=/opt/projects/Tor/data/downloads` → 开始 → `metaDL` → 暂停 → 删除，全部 ok；下载记录表在任务消失后自动对账为 `removed`，不会留下幽灵任务 |
| 封面抓取 | 75/75 全部抓取成功，落盘 `data/covers/<infohash>.webp`，`/api/health` 显示 `pending_cover: 0` |
| 远端实例 | `https://qb.example.com`（Caddy 反代）→ **v5.3.0 / Web API 2.16.2**：登录返回 **204 + Set-Cookie**（无 body）、`torrents/add` 返回 **JSON**（`added_torrent_ids/success_count`）、重复添加返回 **409 Conflict**、`torrents/info?category=` 可用 |

---

## 3. 架构

```
┌──────────────────────────── 浏览器 ────────────────────────────┐
│  React SPA (种子库 / 下载任务 / 设置)                          │
└───────────────┬────────────────────────────────────────────────┘
                │ 同源 /api/*  /covers/*
┌───────────────▼────────────────────────────────────────────────┐
│ FastAPI (8787)                                                  │
│  ├─ api/feed.py      列表·详情·手动刷新                          │
│  ├─ api/downloads.py 加种·列表·暂停·继续·删除（代理 qBittorrent） │
│  ├─ api/settings.py  读写配置·测试连接                           │
│  ├─ feed.py          每 N 秒拉 RSS → upsert → 新条目入封面队列    │
│  ├─ covers.py        单 worker：详情页 → og:image → 转 WebP      │
│  └─ qbit.py          Web API v2 客户端（登录/重试/参数兼容）      │
│        SQLite(WAL): torrents / settings / download_log / feed_state │
└───────────────┬────────────────────────────────────────────────┘
                │ HTTP + SID cookie
        ┌───────▼────────┐
        │  qBittorrent   │  /api/v2
        └────────────────┘
```

**为什么不用 Next.js**：没有 SSR/SEO 需求，全部是内网自用面板；单进程 FastAPI 托管静态文件更简单，后台任务也不需要额外进程。
**为什么不用 SQLAlchemy**：4 张表、全部是简单查询，stdlib `sqlite3` + 一层薄 repo 已经够，少数依赖更少的启动时间。

---

## 4. 快速开始

### 4.1 依赖

- Python ≥ 3.11（本机 3.13.5）
- Node ≥ 20 + pnpm（本机 Node 22 / pnpm 11）

### 4.2 安装

```bash
cd /opt/projects/suk
python3 -m venv .venv
.venv/bin/pip install -r backend/requirements.txt      # 开发再加 requirements-dev.txt
cd frontend && pnpm install && pnpm build && cd ..
```

### 4.3 运行

```bash
# 生产：单端口托管前后端
scripts/run.sh                     # http://<host>:8787

# 开发：后端热重载 + Vite HMR（5180，已配好 /api 与 /covers 代理）
scripts/dev.sh
```

首次启动会自动：建库 → 拉一次 RSS（75 条）→ 依次抓封面（同一域名 2 秒一张，避免打崩图站）。

### 4.4 配置 qBittorrent

1. qBittorrent → 选项 → Web UI：启用 Web UI，设置**用户名 + 密码**，记下端口（默认 8080）。
2. 本项目设置页填 `WebUI 地址`，例如 `http://127.0.0.1:8080`（**不要带 `/api/v2` 后缀**，程序会自动拼）。
3. 填用户名/密码 → 点「测试连接」：成功会回显 `v5.1.0 / API 2.11.4 / 剩余空间 / 延迟`。
4. 若 qBittorrent 跑在另一台机器或容器里：填对方可达地址（如 `http://192.168.1.10:8080`），并确认其 Web UI 监听 `0.0.0.0`；`保存路径` 要写 **qBittorrent 所在机器**的绝对路径。

> 密码用 Fernet 加密后存进 SQLite（密钥 `data/secret.key`，权限 0600），接口永远不返回明文，只回 `password_set: true`。

**也可以用 API 密钥代替用户名密码**（qBittorrent 5.2+）：Web UI → 选项 → Web UI → API 密钥 → 生成，把 `qbt_...` 填进设置页的「密钥」一格即可。两者区别：

| | 用户名 + 密码 | API 密钥 |
| --- | --- | --- |
| 握手 | 每次启动先 `POST /auth/login` 换 SID cookie，401 时自动重登一次 | 无登录步骤，每个请求带 `Authorization: Bearer <key>` |
| 失效方式 | 改密码 / IP 被 ban（401） | 在 WebUI 里轮换或删除密钥（401/403） |
| 适合 | 老版本（<5.2）、临时用 | 长期部署、自动化；密钥可单独撤销，不用暴露主密码 |
| 本项目行为 | 默认，密码加密落盘 | 填了密钥就优先用密钥，探测结果里会显示「认证 API 密钥」 |

### 4.5 反向代理 / 子路径 / 登录

```nginx
# /etc/nginx/conf.d/suk.conf
location /suk/ {
    proxy_pass http://127.0.0.1:8787;     # 注意：结尾不要带 /，原样转发前缀
    proxy_set_header Host $host;
    proxy_set_header X-Real-IP $remote_addr;
}
```

启动时加 `SUK_ROOT_PATH=/suk`（systemd 单元里加一行 `Environment=SUK_ROOT_PATH=/suk`），页面里的 `<base href="/suk/">` 与静态资源、API 请求都会自动挂到子路径下。已用前缀代理实测：48 张卡片、0 个 4xx。

登录：首次启动默认账号 `admin` / `adminadmin`，登录后会强制进入首次安全设置页，必须设置新的用户名和密码才能访问业务接口。之后所有 `/api/*` 都要带会话 cookie。

脚本/监控可以用可选的固定口令（设置页里没这一项，用接口写 `auth.token`）：

```bash
curl -X PUT http://127.0.0.1:8787/api/settings \
     -H "Cookie: suk_session=<从浏览器复制>" \
     -H "content-type: application/json" \
     -d '{"auth.token":"YOUR_TOKEN"}'
curl -H "X-Suk-Token: YOUR_TOKEN" http://127.0.0.1:8787/api/feed
curl -H "Authorization: Bearer YOUR_TOKEN" http://127.0.0.1:8787/api/feed
```

浏览器端靠 HttpOnly cookie（30 天），没登录时看到的是登录页而不是报错页；`/api/health` 与 `/api/auth*` 永远免鉴权，方便 HEALTHCHECK 与探活。

### 4.6 Docker（当前生产部署方式）

> 线上实例 `https://suk.example.com` 部署在远程主机（Docker Hub 镜像 `nick404/suk:latest` + 1Panel OpenResty 反代），完整步骤见 [docs/DEPLOY-REMOTE.md](docs/DEPLOY-REMOTE.md)。

```bash
cd /opt/projects/suk
docker compose build          # 首次或改代码后重建（有缓存时 30 秒左右）
docker compose up -d          # 后台启动，数据落在 ./data
docker compose ps             # 看 STATUS 是否 (healthy)
docker compose logs -f suk    # 跟日志（应用自己的日志在 ./data/logs/suk.log）
```

实测结果（本机 `docker 26.1.5` / `compose 2.26.1`）：

| 检查项 | 结果 |
| --- | --- |
| 镜像构建 | 两段构建 27 秒（命中缓存），运行镜像 **184 MB**（去掉 uvloop/websockets/PyYAML、卸掉 pip 之后从 209 MB 瘦下来） |
| 多架构 | `docker buildx build --platform linux/arm64` 构建通过，QEMU 下 `platform.machine()` 输出 `aarch64`；要同时出两个架构用 `--platform linux/amd64,linux/arm64 --push` |
| 进程身份 | PID 1 是 `docker-init`，uvicorn 以 **uid 10001** 运行（`docker top suk` 可查） |
| 健康检查 | `Up (healthy)`，30 秒一次打 `/api/health` |
| 数据持久化 | `./data -> /data` 绑定挂载，重启容器后仍是 300 条种子 / 300 张封面 |
| 静态资源 | `/covers/*.webp`、`/assets/*.js`、SPA 首页全部 200 |
| 外部依赖 | 容器内直连 `https://qb.example.com` 探测 qBittorrent 正常（v5.3.0 / API 2.16.2 / 636ms） |
| 资源占用 | 空载 CPU 0.24%、内存 47 MB |

- 镜像两段构建：`node:22-alpine` 打包前端 → `python:3.13-slim` 只留运行时，最终镜像不含 Node 与源码依赖。
- 容器以 root 起步，entrypoint 把 `/data` 属主修成 `10001` 后 **setpriv 降权**，所以宿主机上 `sudo mkdir data` 建的目录也不会启动失败。
- ⚠️ 从裸机迁到容器时，`./data` 的属主会被改成 `10001:10001`（原来可能是 root）。之后再用 `scripts/run.sh` 裸跑也没问题（root 照样能读写），但反过来**用非 root 用户裸跑**会因为读不了 `secret.key`（0600）而报解密失败 —— 要么 `sudo chown -R $(id -u) data`，要么就继续用容器。
- compose 里已配 `restart: unless-stopped`、`init: true`（tini 当 1 号进程，uvicorn 能收到 SIGTERM 优雅退出）、`stop_grace_period: 20s`、日志轮转（`10m × 3`，长期跑不会把宿主机磁盘写满）。
- qBittorrent 在**宿主机**上跑时，容器里的地址写 `http://host.docker.internal:8080`（compose 里已加 `extra_hosts: host-gateway`）；qBittorrent 也在 compose 里时直接写服务名，如 `http://qbittorrent:8080`。
- `保存路径` 填的是 **qBittorrent 视角**的路径（容器内 qBittorrent 就是它自己的 `/downloads`）。
- 只想要镜像不跑 compose：`docker build -t suk:latest . && docker run -d --name suk -p 8787:8787 -v $PWD/data:/data --restart unless-stopped suk:latest`。
- **空卷首次启动会自己补齐数据**：实测 `docker run -v /tmp/suk-fresh:/data` 冷启动 → RSS 75 条 + 回溯 4 页 225 条 = 300 条，随后封面按 2 秒/张陆续抓完（约 20 分钟）。想让它安静点，先把 `feed.max_items` 调小再启动。
- **升级**：`git pull`（或改完代码）→ `docker compose build && docker compose up -d`；compose 会复用同一个容器名与数据卷，`down` 不会删 `./data`。
- 日志分两路：uvicorn 的访问日志在 `docker compose logs`（已限制 10MB×3），应用自己的结构化日志在 `./data/logs/suk.log`（2MB×3）。

### 4.7 systemd

```bash
# 单元里以 suk 用户运行（只读系统目录 + 仅 data 可写）
sudo useradd -r -s /usr/sbin/nologin suk
sudo chown -R suk:suk /opt/projects/suk/data
sudo cp deploy/suk.service /etc/systemd/system/
sudo systemctl daemon-reload && sudo systemctl enable --now suk
journalctl -u suk -f
```

已用 `systemd-analyze verify` 与一次真实 `systemctl start` 验证（8793 端口临时实例）。单元里开了 `ProtectSystem=strict` + `ReadWritePaths=data`，只有数据目录可写；`ExecStartPre` 会在 `frontend/dist` 缺失时直接失败，避免跑起来才发现页面 503。

---

### 4.8 备份与恢复

```bash
./scripts/backup.sh                    # 备份到 data/backups/suk-YYYYmmdd-HHMMSS.tar.gz（默认 slim：只有库 + secret.key）
./scripts/backup.sh --keep 14          # 保留 14 份
./scripts/backup.sh --media            # 连封面和图集一起打（体积大一个量级）
./scripts/backup.sh --verify data/backups/suk-20261108-001712.tar.gz
# {"ok": true, "torrents": 301, "covers": 301, "members": 2, "bytes": 21956413}
```

2026-11-24a 起默认 **slim**：线上那三个 700 MB 的包里，封面占 96%，而这些图重下就行、
真正不可再生的只有库和 `secret.key`。线上实测同一个库 slim 21 MB、带封面 700 MB。
`--verify` 的 `covers` 数的是**库里有多少行**，`members` 才是包里的文件数，两者不相等是正常的。

备份内容：`suk.db`（用 SQLite backup API 取的一致快照，WAL 下也不会拿到半截事务）、`secret.key`（没有它，库里的 qBittorrent 密码解不开）、`covers/`、`gallery/`。设置和规则都在库里，所以一个文件就是全部状态。

恢复：`docker compose stop` → 把 tar 解到 `./data`（`tar xzf suk-….tar.gz -C data`）→ `docker compose start`。`./data` 的属主是容器里的 10001，解包后 `sudo chown -R 10001:10001 data` 一次。

### 4.9 开发环境（HMR）

```bash
docker compose -f docker-compose.dev.yml up --build
# 前端 http://localhost:5181（Vite HMR），后端 http://localhost:8788（uvicorn --reload）
```

两个容器：`api` 挂 `./backend`，改 Python 立刻重启；`web` 挂 `./frontend`（node_modules 用命名卷，不污染宿主机），`VITE_PROXY_TARGET=http://api:8787` 把 `/api`、`/covers`、`/gallery` 代理过去。生产用的 `docker-compose.yml` 不受影响，端口也不冲突。

⚠️ dev 文件第一行是 `name: suk-dev`，**别删**：compose 默认用目录名当 project name，两个文件同项目时，`docker compose -f docker-compose.dev.yml down` 会把生产容器一起删掉（实测踩过一次）。加了 `name` 之后 `down` 只清 `suk-dev-*`，生产容器照常 healthy。

### 4.10 本地只做开发：`SUK_WORKERS=0`

真正的生产力实例在远端（`https://suk.example.com`）。本地那台如果也跑 RSS 轮询、封面、翻译、tracker 查询，
就会和远端重复请求同一批站点——同一个 JavDB 账号挂两个出口 IP，正是上一轮被封的原因之一。

所以本地 `docker-compose.yml` 里写了：

```yaml
    environment:
      SUK_WORKERS: "0"     # 只提供页面与 API，不主动出去抓
```

`SUK_WORKERS=0` 会跳过全部后台循环（feed / 封面 / 图集 / 翻译 / tracker / JavDB 登录 / 只下视频 / 维护 / 完成通知），
启动日志只有一行：

```text
WARNING suk: background workers disabled (SUK_WORKERS=0): 只提供页面与 API，不主动抓取
```

`/api/health` 的 `workers` 字段能直接看出当前实例的角色。页面浏览、搜索、详情、设置、qBittorrent 代理都照常；
需要临时抓一轮时，手动点「抓取最新」或 `POST /api/refresh` 仍然可用（那是显式动作，不受开关限制）。

远端生产保持 `SUK_WORKERS: "1"`（默认值，写出来只是为了明确）。

## 5. 目录结构

```
suk/
├── backend/
│   ├── app/
│   │   ├── config.py          路径/常量（PORT 8787、UA、超时、限速）
│   │   ├── db.py              连接 / 迁移 / 事务（457 行）
│   │   ├── schema.py          建表语句（SCHEMA + FTS_SCHEMA）
│   │   ├── defaults.py        设置默认值表（DEFAULTS，99 个键）
│   │   ├── settings_store.py  Fernet 加密读写配置 + int_setting()
│   │   ├── security.py        URL 归一化、封面 SSRF 白名单校验
│   │   ├── repo.py            torrents / download_log / feed_state 数据访问
│   │   ├── repo_payload.py    番号重复度查询（payload_key / 版本 / 兄弟封面译文）
│   │   ├── repo_rating.py     观众评分（code_ratings 读写、待抓队列、覆盖度统计）
│   │   ├── repo_list.py       种子列表查询（list_torrents：折叠、筛选、排序、游标分页）
│   │   ├── sites_javdb.py     JavDB 抓取与解析（列表页 / 详情页 / 评分 / 代理选路）
│   │   ├── sites_util.py      订阅源共用小工具（btih 转 hex、数字清洗）
│   │   ├── proxycore.py       代理内核：生成 mihomo 配置、起停、退避重拉
│   │   ├── mihomo.py          内核控制面客户端（节点 / 槽位 / 换节点 / 热加载）
│   │   ├── proxy_pool.py      代理池选路与记账（白名单、冷却、换节点、外部代理）
│   │   ├── net.py             共享 httpx 客户端 + 按 host 串行限速
│   │   ├── feed.py            RSS 解析、磁力拼接、轮询循环
│   │   ├── detail.py          详情页解析（简介/文件表/磁力/发布者）
│   │   ├── covers.py          封面两跳抓取 + WebP 转码 + 队列 worker
│   │   ├── gallery.py         详情图集（按需入队、两跳解析、WebP 落盘）
│   │   ├── qbit.py            qBittorrent Web API v2 客户端
│   │   ├── videofilter.py     只下视频 + 小体积广告 mp4 识别
│   │   ├── rules.py           自动下载规则（匹配/配额/投递）
│   │   ├── notify.py          Webhook / Telegram / Bark + 完成监听
│   │   ├── maintenance.py     保留期清理 + 磁盘占用统计
│   │   ├── backup.py          SQLite 一致快照 + 打包/校验/保留策略
│   │   ├── translator.py      标题翻译（oneshot / DLX 兼容端点 + 备用通道）
│   │   ├── translate_worker.py 翻译队列 worker（批量、429 回队、译名缓存）
│   │   ├── observability.py   请求耗时统计与慢请求日志
│   │   ├── metrics.py         Prometheus 文本输出
│   │   ├── api/               feed / downloads / settings / rules / sources / auth / maintenance 路由
│   │   └── main.py            lifespan、中间件、静态托管、SPA 回退
│   ├── Dockerfile / docker-compose.yml / .dockerignore      # 生产
│   ├── Dockerfile.dev / docker-compose.dev.yml             # 开发（reload + HMR）
├── sidecar/
│   ├── oneshot_proxy.py          # DeepL oneshot 本机代理（单一出口 + LRU 缓存）
│   └── Dockerfile
├── deploy/
│   ├── docker-entrypoint.sh       # 修 /data 属主后 setpriv 降权
│   └── suk.service                # systemd 单元（ProtectSystem=strict）
├── tests/                 pytest（解析、qBittorrent 协议、SSRF、磁力）
│   └── requirements*.txt
├── frontend/
│   └── src/
│       ├── components/        TorrentCard / FeedPage / DetailModal / DownloadsPage / SettingsPage
│       ├── settings/          设置页拆出来的 13 个面板 + 分节目录 + 共享类型
│       ├── api.ts types.ts format.ts ui.tsx feedQuery.ts urlState.ts
│       └── styles.css
├── data/                      运行时生成：suk.db、covers/、gallery/、secret.key、logs/
└── scripts/                   dev.sh / run.sh / ci.sh / dedupe_payload.py / backup.py / fix_published_tz.py
```

---

## 6. API

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| GET | `/api/feed` | 列表。参数 `page` `limit` `q` `sort`(`date|added|rating|seeders|leechers|size`) `min_seeders` `min_size` `max_size` `cover_only` `code`；每条带 `code` `code_key` `variants`（同番号版本数） `rating`/`rating_votes`（JavDB 观众评分） |
| GET | `/api/codes/{code_key}` | 同番号的全部版本，按体积从大到小；每条带 `payload_key` `payload_count` `sibling_infohashes`（同一份文件的兄弟行） |
| GET | `/api/duplicates/codes` | 有多个版本的番号总览：`summary` 给 `codes/rows/payloads/same_file_rows`，`items` 按行数倒序，参数 `limit` `q` |
| GET | `/api/net/status` | 代理池状态：内核（版本/pid/uptime/重拉次数）、订阅节点数、槽位表（节点/出口 IP/失败/冷却）、开关与参数、内核日志尾部 |
| POST | `/api/net/subscription` | 保存订阅链接；body `{url, enabled?}`，会立刻重建配置并按需重启内核 |
| POST | `/api/net/test` | 测出口：每个槽位请求一次 `api.ipify.org`，返回各自出口 IP 与耗时（顺带写回槽位表） |
| POST | `/api/net/rotate` | 让槽位切到新节点（出口 IP 会变）；body 可带 `{slots: [...]}` 只换指定槽位 |
| POST | `/api/net/reset` | 清空所有槽位的失败计数与冷却 |
| POST | `/api/net/restart` | 重启内核（改端口 / 换订阅后手动来一下） |
| GET | `/api/net/nodes` | 节点测活明细与统计（总数/活/太慢/黑名单）；`?only=blocked&limit=200` 只看黑名单 |
| POST | `/api/net/sweep` | 按内核体检结果给节点分流：太慢/不通的进黑名单；body `{limit?, max_delay?, force?}`，`force` 会让内核立刻重测一遍 |
| POST | `/api/net/nodes/block` | 手动拉黑；body `{nodes: [...]}`，空列表返回 400「缺少节点名」 |
| POST | `/api/net/nodes/unblock` | 解封；body `{nodes: [...]}`，空或不带 `nodes` 表示全部解封 |
| GET | `/api/ratings` | 评分覆盖度：`summary`（codes/rated/missing/login/error/pending/avg_score、补抓参数与今日预算）+ `pending`（接下来要抓的）+ `top`（最高分） |
| POST | `/api/ratings/backfill` | 立刻补一批；body `{limit}`，受每日预算与全局退避约束，被限流回 `blocked: true` + 理由 |
| POST | `/api/ratings/{code_key}` | 现取一个番号（详情弹窗「现在取分」）；`?url=` 可给已知详情页；被限流 429，搜不到 404 |
| DELETE | `/api/ratings/{code_key}` | 忘掉一条记录，让它重新排队（配好 JavDB 账号后，把 `login` 状态的条目这样重置） |
| GET | `/api/backup` | 备份列表（文件名、大小、时间、是否含封面）与配置（保留份数 `db.backup_keep`、间隔小时 `db.backup_hours`、总量上限 `db.backup_max_mb`、上次备份时间与结果） |
| POST | `/api/backup` | 立刻打一个备份包；body 可带 `{keep}` 覆盖保留份数、`{media:true}` 连封面一起打（默认只备份数据库，见 7.67 ⑦） |
| POST | `/api/backup/verify` | 校验归档：body `{name}`，只接受备份目录里的文件名，返回解包后的 torrents/covers 条数 |
| GET | `/api/torrents/{infohash}` | 单条（含详情缓存） |
| POST | `/api/torrents/{infohash}/refresh` | 强制重抓详情页 |
| POST | `/api/torrents/{infohash}/gallery` | 把描述里的图入队（`?refresh=true` 重抓）；抓完调 `GET /api/torrents/{infohash}` 拿 `images` / `gallery_status` |
| GET | `/gallery/{infohash}/{n}.webp` | 图集静态文件（和 `/covers` 一样由后端直接托管） |
| POST | `/api/refresh` | 立即拉一次 RSS（库存低于 `feed.max_items` 时顺带回溯列表页，返回里 `backfill` 字段给出页数/新增/总数） |
| GET | `/api/metrics` | Prometheus 文本指标（`text/plain`，受口令保护，口令走 `X-Suk-Token` 或 `Authorization: Bearer` 请求头） |
| GET | `/api/maintenance` | 行数、库/封面/图集/日志体积与文件数、`data_bytes`（本项目占盘合计）、上次清理结果 |
| POST | `/api/maintenance/run` | 清理（`retain_days` / `dry_run` / `vacuum`） |
| POST | `/api/downloads/{hash}/limit` | 单任务限速（bps，0 = 跟随全局） |
| POST | `/api/downloads/{hash}/filter` | 手动套用「只下视频」+ 广告视频过滤 |
| POST | `/api/downloads/filter-all` | 改了阈值后把现有任务全部重新排队过滤 |
| POST | `/api/downloads` | `{infohash}` → 把 magnet 交给 qBittorrent；可选覆盖 `savepath/category/tags/start_paused`；重复添加回 `already: true` |
| GET | `/api/downloads` | 合并 qBittorrent 实时状态与本地下载记录 |
| POST | `/api/downloads/{infohash}/stop` \| `/start` | 暂停 / 继续 |
| DELETE | `/api/downloads/{infohash}?delete_files=false` | 移除任务（可选删文件） |
| GET/PUT | `/api/settings` | 读配置 / 批量写（白名单键） |
| POST | `/api/settings/test-qbit` | 真实登录 + 取版本 + 剩余空间 |
| POST | `/api/settings/test-notify` | 给已配置的通知通道发测试消息 |
| GET | `/api/downloaded-codes` | 已下载番号台账（`q`/`page`/`limit`，返回 `blocked` 计数） |
| POST | `/api/downloaded-codes` | 手动加入番号（`{code}`，识别失败 400） |
| DELETE | `/api/downloaded-codes/{code_key}` | 解除拦截（`blocked=0`，行保留） |
| POST | `/api/downloaded-codes/unblock-all` | 全部解除 |
| GET | `/api/downloaded-codes/export` | 导出 CSV（UTF-8 BOM） |
| GET | `/api/downloaded-codes/skips` | 最近被跳过的抓取记录 |
| POST | `/api/covers/retry` | 把 `missing` / `none` 的封面打回 `pending` 重新排队，返回 `{ok, requeued}` |
| POST | `/api/settings/test-feed` | 真实拉一次 RSS 并回报条数 |
| GET | `/api/translate` | 翻译状态（通道/目标语言/已译/待译/跳过/失败/队列/最近几条） |
| POST | `/api/translate/run` | 把所有待翻译的条目排进队列，返回 `{ok, queued}` |
| POST | `/api/translate/test` | 用固定样例真实翻一条，返回 `{ok, source, result, ms}` |
| POST | `/api/torrents/{infohash}/translate` | 详情页单条翻译（不进队列，直接翻） |
| GET | `/api/sources` | 订阅源列表（含上次抓取条数/错误、kind、params） |
| GET | `/api/sources/presets` | 推荐站点源目录（Knaben / TPB / TokyoTosho 预设） |
| POST | `/api/sources/presets/{key}` | 按推荐源建一条源（幂等：同名已存在原样返回，`created:false`） |
| POST | `/api/feed/read-upto` | 「已读至此」：批量标记已浏览（`viewed_at`）+ 删本地封面，返回释放字节数 |
| POST/PUT/DELETE | `/api/sources` `/api/sources/{id}` | 增改删订阅源（地址去重） |
| POST | `/api/sources/{id}/test` | 抓一次并解析，不落库 |
| GET | `/api/categories` | 站点分类树 + 过滤选项 + 每个分类在本地的条数 |
| GET | `/api/categories/rss?c=2_0&f=0&q=` | 按分类/过滤/关键词生成 RSS 地址（非法值 400） |
| POST | `/api/categories/fetch` | 首页点空分类 / 抓一轮时调用：同一分类已有源就复用（换过滤档只改地址，不新建），立刻抓一轮并返回条数 |
| GET | `/api/rules` | 规则列表 + 最近 30 条命中 |
| POST/PUT/DELETE | `/api/rules` `/api/rules/{id}` | 增改删规则 |
| POST | `/api/rules/preview` | 用最近 500 条试跑规则，不加种 |
| POST | `/api/rules/scan` | 按规则扫最近 N 条并补下（默认 30） |
| GET | `/api/rules/hits` | 命中记录（`added`/`dry`/`dup`/`limit`/`error`） |
| GET | `/api/health` | 库统计 + feed/封面 worker 心跳 + 服务器时间（`server_time_local`，固定上海时区） |
| GET | `/api/auth` | 登录状态：`{required, authenticated, username, user, has_password}` |
| POST | `/api/auth/login` | `{username, password}` → 204/200 + `Set-Cookie: suk_session`（HttpOnly）；错 5 次 429 |
| POST | `/api/auth/logout` | 清掉会话 cookie |
| POST | `/api/auth/password` | `{current_password, username?, new_password}`，改完旧会话全部失效（`relogin: true`） |

写接口只接受白名单键；`interval_sec` 60–86400、`cover.delay_sec` 0.5–30、`ui.page_size` 12–200，URL 走 `normalize_base_url()` 校验。

---

## 6.5 观测与自愈

```bash
curl -s localhost:8787/api/metrics | grep -E "suk_(torrents|feed|cover|downloads|http|db_slow)"
# suk_torrents{state="all"} 301
# suk_feed_age_seconds 6
# suk_covers_done_total 301
# suk_downloads_total 22
# suk_http_requests_total{status="2xx"} 128
# suk_http_slow_requests_total 0
# suk_http_request_seconds_max 0.412
# suk_db_slow_queries_total 0
```

每个响应都带 `X-Response-Time: 6ms`；超过 1 秒的请求会写一条 `slow request GET /api/feed -> 200 in 1420 ms` 到 `data/logs/suk.log`，列表查询超过 100ms 记一次 `suk_db_slow_queries_total` 并记下查询参数。

三层自愈，都是被真实事故逼出来的：

| 现象 | 机制 | 位置 |
| --- | --- | --- |
| 后台循环静默死掉，页面数据停在几小时前 | `_supervise()` 守护 + 5s 心跳 + 5→60s 重启退避，前端超过 2.5 个轮询周期就弹黄条 | `backend/app/main.py` |
| 站点挂了还每 10 分钟硬打一次 | 连续失败指数退避，封顶 1 小时（`suk_feed_next_delay_seconds` 能看到当前值） | `backend/app/feed.py::next_delay` |
| 某个图床抽风，整队封面卡在同一个域名上超时 | 同 host 连续失败 5 次熔断 30 分钟，成功一次即清零 | `backend/app/covers.py` |

## 7. 设计细节与已知取舍

0. **跨版本兼容（实测踩坑）**：qBittorrent 5.3 的登录成功响应是 `204` 且**没有响应体**，`torrents/add` 改成返回 JSON，重复添加抛 `409`。客户端因此不认"必须是 200 + Ok."，而是：2xx 且非 `Fails.` 即成功、JSON 里看 `success_count`/`failure_count`、`409` 视为"已存在"并回 `already: true`。地址带子路径（如 `https://host/qbt`）也能用，不会被 httpx 的绝对路径覆盖。
1. **封面 SSRF 防护**：描述里的图片链接完全不可信。默认拦截 `file://`、回环、私网、link-local、`*.local/.internal`、云元数据地址。
   ⚠️ 本机 DNS 被代理改成 fake-IP（`198.18.x.x`），严格 DNS 解析会把所有图站都判成私网 → 所以 `cover.strict_ssrf` 默认 `False`（只查字面量），需要更严可改成 `True`。
2. **限速**：站点要求 `Crawl-delay: 5`。RSS 默认 600 秒一轮；封面按 host 串行 + 默认 2 秒间隔，且每张图最多 2 次失败后标记 `missing`，不会无限重试。
3. **封面是 WebP**：统一转 600×900 内、质量 82，75 张共约 5 MB，比原图省 80% 流量。
4. **下载去重**：`download_log` 记录每次添加；qBittorrent 里已存在但本地无记录（例如手动加的）也会通过 `torrents/info` 合并显示。任务被删除后自动对账成 `removed`。
5. **不做种子上传/推送 .torrent**：只用 magnet（信息哈希 + tracker），避免触碰站点 `Disallow: /download`。
6. **单用户**：没有登录体系，默认只监听内网。要暴露公网请自行加反代 + Basic Auth（程序本身不提供账号系统）。
7. **RSS 上限与回溯**：站点 RSS 一次最多给 75 条，只有列表页能翻历史。设置里的 `feed.max_items`（默认 300）就是"种子库目标条数"：大于 0 时，每轮轮询先走 RSS，再看当前库存，不够就用 `?c=…&f=…&p=N` 往回翻，直到补到目标值或翻到末页（单次最多 12 页、每页间隔 3 秒、按 `Crawl-delay` 克制）。
   - 列表页没有 RSS 里的 `nyaa:infoHash`，infohash 只能从行内 magnet 的 `xt=urn:btih:` 取；32 位 base32 形式要先解成 40 位 hex，否则会和 RSS 的同一条被当成两个种子。
   - 回溯来的老条目**不会**触发自动下载规则（规则只看"本轮 RSS 新增"），但会排队抓封面。
   - 目标值调小不会删数据；要缩减库存用「数据维护」的保留天数清理。
   - 任务在 qBittorrent 里被删掉后，「只下视频」那一步会撞 404；现在会直接标记为已处理，不会每次重启都重试同一个死哈希。
8. **时区固定为上海（UTC+8），但来源时区影响时间证据的语义与窗口**，不跟宿主机/浏览器漂移：
   - 后端 `config.py` 里 `TZ = timezone(timedelta(hours=8))`、`os.environ["TZ"]="Asia/Shanghai"` + `tzset()`，日志时间戳与所有本地格式化都用它；`config.now_local()` 是唯一入口，`/api/health` 的 `server_time_local` 会带 `+08:00`。
   - 前端 `format.ts` 里 `TZ = "Asia/Shanghai"`，`dateTime()` / `clock()` 全部走 `Intl.DateTimeFormat(..., { timeZone: TZ })`，所以浏览器在纽约也不会显示成纽约时间；卡片 `title` 与详情弹窗都是「2026-11-07 17:38:49（上海时间）」。
   - 库里时间戳仍存 epoch 秒；但**时区不再只影响渲染**：`time_evidence.py` 统一来源时区，JavDB/JavBus 的日精度按 `Asia/Shanghai` 日历日比较，RSS/Sukebei 按 `UTC`；`min_year` 年份边界、`time_date/time_tz`、`group_time_date/group_time_tz` 都使用同一映射。发布时间证据另有 `torrent_posted_at` / `source_published_at` / `time_kind` / `time_precision` / `time_source` / `time_conflict` / `time_raw`；`published_at` 只是旧兼容列，不能单独作为统一发布时间。没有可信绝对时间时写 NULL，不拿 `now` 或首次发现冒充；`first_seen` / `source_items.first_at` 只表示首次发现。
   - ⚠️ 解析坑：sukebei 的 `pubDate` 写作 `Sat, 07 Nov 2026 09:38:49 -0000`，RFC 2822 里 `-0000` 表示"时区未知"，`parsedate_to_datetime()` 返回 **naive** datetime，直接 `.timestamp()` 会按宿主机时区解释 → 上海机器上整批时间早 8 小时（"刚发的种子显示 9 小时前"）。现已显式 `dt.replace(tzinfo=timezone.utc)`；显式 UTC 午夜保留 `second` 精度，纯日期才是 `day` 精度，并有测试兜底。
9. **通知不引第三方 SDK**：只做 Webhook / Telegram / Bark 三个最通用的出口，签名与模板都不做，谁都能接（n8n、自建 bot、手机推送）。
   - Webhook body：`{"title": "...", "body": "...", "kind": "new|done|test", "ts": 1794054260}`，HTTP 2xx 即算成功。
   - Telegram 填 `bot_token|chat_id`（token 本身带冒号，所以分隔符用竖线）；Bark 填 `https://api.day.app/<key>`。
   - 去重靠 `notify_log(kind, ref)`：同一条新片 / 同一个种子只推一次，轮询不会重复轰炸；发送失败只记日志 + 写 `notify_log.ok=0`，**绝不影响下载主流程**。
   - 「下载完成」由一个独立后台循环（60 秒）查 `torrents/info` 判定 `progress >= 1`，把 `download_log.status` 从 `added` 改成 `completed`；`completed` 仍算"已下载"，不会让卡片掉回"未添加"、也不会被规则重复加种。

---

10. **广告 mp4 的识别（不能只看体积）**：站点上大量包内塞一个 2 MB 左右的推广片，文件名是 `18+游戏大全(996gg.cc)-…mp4`，扩展名是视频，按扩展名过滤完全放它过去。
   - 一刀切"小于 N MB 就跳过"会砍掉 FC2 的正片：`FC2-PPV-5004007` 是 5.4 GB 主片 + 293.9 MB 的 `_2.mp4`，`_3.mp4` 之类分卷同样几百 MB。
   - 实测 64 个多视频种子、130 个视频文件：广告的体积全部 ≤ 最大视频的 **0.04%**，真实分卷最低 **5.3%**，中间整段是空的。所以判定用两个条件同时成立：**小于阈值（默认 200 MB）且小于最大视频的 2%**（`videofilter.AD_RATIO`）。
   - 兜底：只有一个视频文件时不动；体积字段缺失不动；最大那个永远不满足比例条件，不会出现"整包全跳"的空目录。
   - 阈值在设置页可调（0 = 只按比例），`/api/metrics` 的 `suk_ad_video_max_bytes` 能看到当前生效值。

11. **详情图集是「按需 + 两跳 + 转码」**：
   - 描述里的图同样是**看图页**：`/upload/xxx_1_s.jpg` 返回 `text/html`，真图在 `og:image`（`/upload/ib/…jpg`）。所以图集复用封面那套两跳解析，不能把 `.jpg` 当直链。
   - **只在打开详情时才抓**（`POST /api/torrents/{hash}/gallery` 入队），不是每轮 RSS 都抓 —— 没人看的种子不占磁盘。抓完写 `torrents.gallery_json`，前端直接读相对路径。
   - 每张转 WebP（长边 1280、质量 80），单张源图上限 8 MB；每种子最多 `gallery.max_images` 张（默认 10，设置页可调 1..30）。实测 3 张共 184 KB，5 张共 278 KB。
   - 图集失败是**单张隔离**的：某张超时/不是图片就跳过，不影响其它张；一张都没成功时目录会删干净并标记 `empty`，不留空目录。
   - 清理时会连 `data/gallery/<infohash>/` 一起删（和封面同样的"只允许删当前目录内"校验，防止库里的老绝对路径删到别处）。

12. **无限滚动 + 分块虚拟化**：300 条种子如果一次渲染完，低端手机会卡在图片解码上。做法是每 48 条一个 `.feed-block`，用 `IntersectionObserver`（前后各留 1200px 余量）决定这一块挂不挂载；卸载前用 `ResizeObserver` 量出真实高度写进占位 `style.height`，所以滚动条不会跳。实测滚到第 4 页时 7 块里 5 块已卸载，DOM 里只剩 61 张卡而总数 301，`scrollHeight` 从 14262 变 14263（1px 误差）。
    - 请求用自增 `seq` 丢弃过期响应：快速改筛选时，慢的旧请求回来不会覆盖新结果。
    - 切 tab 时 `FeedPage` 不卸载（`.pane-hidden` 只是 `display:none`），滚动位置存在 `scrollMem` 里，切回来 `requestAnimationFrame` 里还原。
13. **缓存与传输**：`/api/feed` 的 ETag 是响应体的 md5 弱校验，命中 `If-None-Match` 直接 `304`（0 字节）；`GZipMiddleware(minimum_size=1024)` 让 30 KB 的列表变 8.7 KB、290 KB 的 JS 变 89 KB。前端 `api.ts` 里维护一个小 Map 存 `etag → 响应对象`，304 时直接拿缓存，不重新渲染列表。**注意**：给 304 响应加 `Vary` 会和 GZip 中间件重复，浏览器收到 `vary: Accept-Encoding, Accept-Encoding`，所以这里不加。
14. **备份为什么不用 `cp suk.db`**：库开着 WAL，直接拷主文件可能拿到"没有最新提交"的版本，甚至缺 `-wal` 里的页。`sqlite3.Connection.backup()` 是官方给的一致性快照接口，边写边备份也安全。备份里必须带 `secret.key`，否则恢复后 qBittorrent 密码解不开（Fernet 密钥不在库里）。
15. **封面并发与限速语义**：`HostThrottle.slot(host, delay)` 同时做两件事——`Semaphore(2)` 限制同一 host 同时在飞的请求数、用一把锁保证相邻两次「起跑」至少隔 `delay` 秒。所以**平均速率仍然是 1 请求/delay 秒**，对站点不更激进，但单张图的两跳可以并行，冷启动时间从 7.29s/张降到 2.44s/张（实测 9 张：65.6s → 21.9s）。`cover.workers` 控制 worker 协程数（1..6，默认 3）。

16. **分类是"源"的属性，筛选是"库"的属性**：站点 RSS 的 `c=` 既接受叶子分类（`2_2`）也接受父分类（`2_0`），父分类返回的每条 `nyaa:categoryId` 仍是真实叶子，所以入库后能精确按 `2_1`/`2_2` 过滤。想多收内容就在设置里加一条 `c=2_0&f=0` 的源，或者直接在首页分类条上点那个分类——空分类会**自动建源并抓一轮**（状态栏 toast 会告诉你抓到几条、新增几条）。同一分类换过滤档时，`POST /api/categories/fetch` 只改那条源的地址（`sources.category` / `sources.filter` 两列跟着回写），不会再建一条把内容顶掉；设置页的源卡片上能直接看到当前是哪个分类、哪一档，改下拉就重写 RSS 地址。父分类（`2_0`/`1_0`）在库里不存条目，按前缀匹配整棵子树，所以点 Real Life 等于同时看 2_1 + 2_2。`f=` 三档：`0` 不过滤、`1` 去重制（no remakes）、`2` 只看可信发布者（默认）。

### 7.17 封面取图：图床页没有 og:image 怎么办

不是所有图床都给 `og:image`。实测 imagetwist 的看图页（`/gwrjynonhyr9/xxx.jpg`，200 / 34.7 KB）：

| 页面里的 `<img>` | 是什么 |
| --- | --- |
| `https://i.t.net.ar/images/cerrar.png` | 右上角"关闭"按钮（西语 cerrar） |
| `/imgs/colored_logo.svg` | 站点 logo |
| `https://s10b.imagetwist.com/i/80168/…jpg` | **真图** |
| `https://s10b.imagetwist.com/th/80168/…jpg` | 缩略图（`/th/`） |

旧实现取"页面里第一个 http 图片"，拿到的正是关闭按钮，`Pillow` 打不开 → 记一次失败，两次后标 `missing`。所以「封面全是失败」并不是种子没图。

顺带一个冷启动问题：封面队列原来是 FIFO，第一次部署时先入队的是最早抓到的种子，首页（最新 48 条）反而最后才出图，看起来像"封面全挂了"。现在 `covers.enqueue()` 收 `published_at`，队列换成 `asyncio.PriorityQueue`（键 `(-published_at, seq)`），新种子永远排在前面；实测同一份 654 条数据，改之前首页 0 张封面，改之后 36 张 + 12 张 `none`（描述里确实没图）。

现在的取图顺序：`og:image` → `twitter:image` → `link[rel=image_src]` → 打分挑图（`backend/app/covers.py`）：

- 命中 `logo/icon/avatar/spacer/cerrar/close/banner/loading/button/arrow/spinner//imgs///static/` 直接跳过；
- 同域 +2 分，`/th/` `thumb` `_s.` 这类缩略图 -3 分；
- `width×height ≥ 25 万` +5 分，`≥ 4 万` +3 分，最长边 ≤160 -4 分；
- `id="image"` 或 class 含 `main` +3 分（多数图床的容器 id 就叫 `image`）；
- 相对地址 / `//host/x.jpg` 统一按当前页 URL 解析。

同时区分三种"没图"：描述里确实没图 → `none`（不再重试，卡片显示「此种子没有配图」）；取图失败两次 → `missing`（显示「封面抓取失败」）；还在队列 → `pending`（显示「封面抓取中…」）。设置页「重抓封面」会把 `missing`/`none` 一起打回 `pending`，接口是 `POST /api/covers/retry`。

实测：修完后同一批 680 条里 `ok` 从 **460 → 635**，`none` 46（描述真没图），`missing` 1。

### 7.18 下载列表为什么要缓存"原始任务"而不是响应

`GET /api/downloads` 要打远端 qBittorrent，单程 0.4~0.5 秒；前端每 3 秒轮一次，等于一直在等网络。现在两层：

- **5 秒的远端快照缓存**：缓存的是 `torrents/info` 的原始行，不是最终响应。原因是本地 `download_log` 会随轮询被清理（任务在 qBittorrent 里删掉后 `mark_removed`），如果把"本地 hash 集合"算进缓存 key，下一次请求 key 就变了、缓存白存——第一版正是这么写的，实测第二个请求仍然 0.245s。
- **`ETag`（响应体 md5）**：内容没变直接 `304`，浏览器拿本地缓存，前端 3 秒轮询在后台标签页里几乎不产生流量。
- 任何写操作（加种 / 暂停 / 继续 / 删除 / 限速 / 套用过滤）都会 `invalidate_cache()`，所以点完按钮下一次轮询一定是新数据。

实测（远端 `qb.example.com`）：冷请求 **0.89s** → 缓存命中 **6~10ms** → `304` **4ms / 0 字节**；浏览器 11 秒内 4 次轮询 = `200` + `304` ×3。

### 7.19 Trusted only / No remakes / No filter 是"视图"不是"分类"

站点的 `f` 参数只是筛选条件，同一个种子只会存在一份。如果按"每个档位各抓一份"来做，`No filter` 抓完会把 `Trusted only` 的条目覆盖掉（同一 infohash），切换看起来就像"没生效"。

所以三个档位改成**已入库数据上的本地筛选**：

| 档位 | 等价条件 |
| --- | --- |
| Trusted only | `trusted = 1` |
| No remakes | `COALESCE(remake, 0) = 0`（`nyaa:remake` 来自 RSS） |
| No filter | 不加条件 |

好处是切换零网络开销（实测 1.5 秒内出结果，走 `ETag` 时是 304）、三个档位互不干扰；代价是档位只能筛"已经抓进来的"条目——想看某个分类的全部，仍然要点分类条上的「抓一轮」。状态写进 URL 的 `flt`（`?flt=2`），分享链接和刷新都保持。

### 7.20 登录与会话：为什么不是"访问口令"了

最早的版本只有一个可选的共享口令（`X-Suk-Token`），够用但不像"产品"：没有用户名、不能改、泄露了只能换。现在换成了真正的账号体系：

- 首次启动 `auth.ensure_defaults()` 写入 `admin` / `adminadmin`（PBKDF2-SHA256，20 万轮，随机盐，存 `pbkdf2_sha256$rounds$salt$hash`），并持久化 `auth.setup_required=true`，强制首次登录更换默认凭据（详见 7.97）。
- 会话是一段自签名的 `base64url(payload).hmac_sha256`，payload 里带用户名、过期时间（30 天）和 `session_epoch`；签名密钥从 `data/secret.key` 派生（`sha256(secret + b"suk.session.v1")`），所以**重启不会掉登录**、换机器（拷 data 目录）也能续上。
- 改用户名或密码会把 `auth.session_epoch` 加 1 —— 所有旧 cookie 立刻失效，这正是"改完密码要重新登录"的实现方式，不需要维护会话表。
- 登录限速按 IP（优先取 `X-Forwarded-For`，反代后才是真实客户端）：10 分钟内错 5 次锁 60 秒，返回 429 + `Retry-After`。
- 固定口令（`auth.token`）仍然保留，给脚本/监控用：`curl -H "X-Suk-Token: ..."` 或 `Authorization: Bearer`。它和账号是两条独立通道，互不影响；URL 查询参数里的口令不再接受。
- Cookie 是 `HttpOnly` + `SameSite=Lax`，`Secure` 由反代终止 TLS 时不强加（本地 HTTP 调试也能用）。

**升级注意**：老实例如果已经改过密码，升级后不会被强制改密；仍在用 `admin/adminadmin` 的老实例首次登录后必须完成首次安全设置。如果之前设过 `auth.token`，它依然有效，但只能通过请求头提交。

### 7.21 「已添加」为什么下完就消失了（已修）

用户反馈：种子在 qBittorrent 里下完之后，首页卡片的「已添加」标识就没了，分不清哪些下过。

查远端库的 `download_log` 一眼看出问题：`added` 6 条、`removed` 10 条、`completed` **0 条**。也就是说，用户清理任务（或 qBittorrent 按做种率自动删种）时，我们的对账逻辑 `list_downloads()` 会把 qBittorrent 里已经不存在的 hash 标成 `removed`，而首页的 `downloaded` 只认 `added` / `completed` —— 状态一变成 `removed`，标识自然就掉了。10 条 `removed` 里有 4 条 `finished_at` 有值，说明是**下完之后才删的**。

修法是把「下过」的定义改成"在 qBittorrent 里出现过"：

| 状态 | 含义 | 卡片显示 |
| --- | --- | --- |
| `added` / `exists` | 在 qBittorrent 里 | ✓ 已添加 |
| `completed` | 下完了、还在列表里 | ✓ 已下载 |
| `removed` 且有 `finished_at` | 下完过、任务已删 | ✓ 已下载过（按钮「再次下载」） |
| `removed` 无 `finished_at` | 加过、没下完就删了 | ✓ 已添加过（按钮「再次下载」） |

具体改动：

- `repo.DONE_STATUSES = ("added", "exists", "completed", "removed")`，四处 `downloaded` 判定（列表、版本聚合、详情、`downloaded_hashes()`）统一用它。副作用是规则引擎不会再把"用户删掉的任务"当新种子重新加一遍——这也正是想要的行为。
- 列表/详情多返回两个字段：`download_status`（最近一条记录的状态）与 `download_finished_at`（是否完成过），前端据此选文案。
- `list_downloads()` 里顺手补一次完成标记：看到 `progress >= 0.999` 就先 `notify.mark_completed()`，不必等 60 秒一轮的 watcher——否则用户刚下完就删任务，`finished_at` 永远拿不到，只能显示「已添加过」。

老数据不用迁移：状态本来就是 `removed` 的那 10 条，部署后立刻恢复标识。

后来用户又反馈「切换分类时有些下过的种子还是不亮」——查到两个漏网场景，一并补上：

**① 同番号的不同版本。** 一个番号常有 4K / 1080p / 720p 三四个种子，infohash 不同。按 hash 精确匹配的话，下过 4K 再看 720p 就像没下过。现在列表/详情会多算一个 `code_downloaded`：同一 `code_key` 下任何一个版本在 `download_log` 里出现过就为真。前端用**虚线半透明标**「✓ 同番号下过」区分（实心标才是自己这条下过），按钮仍是「下载」——要不要下另一个清晰度由你决定。远端实测有 31 个番号、57 个这样的版本，之前全都"看起来没下过"。

**② 在 qBittorrent 里手动加的任务。** 以前只有经本站点下去的才会有 `download_log` 记录。现在 `list_downloads()` 每次对账时，遇到 qBittorrent 里有、本站库里也有（`repo.get(hash)` 命中）、但没记过的任务，会调 `repo.adopt_download()` 补一条记录（`progress ≥ 0.999` 记 `completed`，否则 `added`）。也就是说打开一次「下载任务」页，这些历史任务就全部补标了。只认库里的 hash，不会把别人的任务算进来。

### 7.22 点「下载」为什么会整页跳一下（已修）

现象：在种子库里点某张卡的「下载」，页面像刷新了一样、滚动位置被拽回顶部。

原因不在按钮本身，而在下载成功后的那行 `setRefreshToken(v => v + 1)`：`FeedPage` 的 `refreshToken` effect 会调 `loadFirst()` —— 那是"整列表重置"的路径（`setLoading(true)` → 列表暂时清空/回到第一页 48 条），页面高度从几千像素骤降到一屏多，浏览器为了不让你停在空白处，会把 `scrollY` 钳到新的最大可滚动位置，看起来就是"跳回上面"。

修法是把"下载成功"从"重拉列表"改成"就地打补丁"：

- `App.tsx` 不再 bump `refreshToken`，改为 `setPatch({ infohash, status: "added", code_key, at })`；
- `FeedPage` 新增 `patch` 属性，effect 里只 `map` 一遍 `items`：把这一条改成 `downloaded: true` / `download_status: "added"`，同 `code_key` 的其它版本标 `code_downloaded`；列表长度、分页、滚动位置都不动；
- 详情弹窗里的按钮也加了本地 `sent` 状态，点完立刻变「✓ 已发送到 qBittorrent」，不用等列表刷新。

实测（Playwright，滚到第 4 屏 48 张卡、`scrollY=8613` 时点下载）：点击前后 `scrollY` 都是 **8613**、卡片数 48 不变、`/api/feed` 请求数 3→3（一次都没多发）、目标卡立即出现「✓ 已添加」、0 console 错误。

### 7.23 多站点源：哪些能接、怎么接、为什么只接这些

> 当前口径（2026-12-27）：本节是 2026-11 的源接入取舍记录；后续已新增 JavBus API 正式源（外部 API 候选、显式授权、独立调度/游标/健康工作台），见 `ARCHITECTURE.md` 第 16–25、37 节与 `EXTERNAL-API-CANDIDATE.md`。JavBus 真实 API 本轮未连接，线上状态未核实。

Sukebei 是 JAV / 同人里最全的公开索引，但它只有一类站点。补充源的原则是：**必须有公开、无需登录的列表接口，且条目能拿到 infohash**——拿不到哈希就没法生成磁力，接进来也没用。

实测过一轮（2026-11，直接 curl 站点接口）：

| 站点 | 接口 | 结果 | 接入方式 |
| --- | --- | --- | --- |
| Knaben | `POST https://api.knaben.org/v1` | ✅ 200，JSON，`XXX / Video` 10000+ 条，带 hash / magnet / 体积 / 做种 | `kind=knaben` |
| The Pirate Bay | `GET https://apibay.org/q.php?q=&cat=500` | ✅ 200，JSON，成人分类 100 条/页，带 info_hash | `kind=apibay` |
| Tokyo Toshokan | `GET https://www.tokyotosho.info/rss.php?filter=1&cats=4` | ✅ 200，RSS，里番/同人，description 里带磁力（base32） | `kind=rss` |
| 1337x | `https://1337x.to/cat/XXX/1/` | ❌ 403 Cloudflare | 由 Knaben 间接覆盖 |
| TorrentGalaxy | `rss.php?c=28` | ❌ 连接失败（站点已挂/被墙） | 不接 |
| bitsearch / SolidTorrents | `/api/search` | ❌ 500 / 301 | 不接 |

适配器在 `backend/app/sites.py`，统一输出和 `feed.parse_rss()` 一样的 item 结构，后面入库、番号抽取、规则匹配完全不用改。

两个实现细节：

1. **base32 的 btih**：Tokyo Toshokan 这类站给的磁力是 32 位 base32（如 `MFRGGZDF...`），必须 `base64.b32decode(...).hex()` 转成 40 位 hex，否则同一条种子会被当成两条。
2. **外站没有封面**：非 Sukebei 源的详情页要么是 Cloudflare 403，要么干脆是 `.torrent` 直链，抓不出图。所以这些源入库时直接把 `cover_status` 标成 `none`（前端显示「此种子没有配图」），不再让封面队列对每条发两轮请求——95 条能省大约半小时。

首页的分类条只属于 Sukebei：当源里混有非 Sukebei 时整条隐藏，切回 Sukebei 源才出现——否则会出现「5001000」这种看不懂的 chip。

### 7.24 首页按源隔离：源 chip 条

接了多个站点之后，最怕的是「一锅乱炖」——Sukebei 的番号片和 Knaben 的欧美片混在一屏，既不好比价也不好挑。所以首页在工具栏下面加了一条 **源 chip 条**（只有一条源时不显示）：

- 「全部」+ 每个源一个 chip，chip 右侧是**这个源在库里的条数**（不是上次抓取条数，是真实入库量，由 `repo.source_counts()` 一次性聚合）；
- 点某个 chip → 请求带 `source_id`，列表只剩这个源；地址栏同步 `?src=<id>`，刷新/分享都还原；
- 切到非 Sukebei 源时**自动清掉分类**：分类（`2_1` / `2_2`）只属于 Nyaa 那套编号，带着去筛 Knaben 只会得到空列表；分类条本身也会整条隐藏（`showCats`）。

顺带解决了外站源没封面的观感问题：`cover_status=none` 的卡片现在用 infohash 前 6 位算色相，铺一块**稳定渐变砖**（同一张卡每次颜色一样），中间一个小胶片符号 + 「无封面」。原来是一屏灰色斜纹块，看着像加载失败。

### 7.25 新源怎么拿到封面：番号 → DMM 官方封面

外站（Knaben / TPB）没有可抓的详情页，但封面其实有两条路：

1. **番号 → DMM**：`SSIS-858` 这样的番号，官方封面地址是可推导的
   `https://pics.dmm.co.jp/digital/video/ssis00858/ssis00858pl.jpg`（字母小写 + 数字补到 5 位）。
   一次请求、不用抓详情页，而且比截图更准。DMM 没有这个番号时会返回一张 **19378 字节的灰图**，
   所以按体积 `< 25KB` 判假。FC2、日期式番号（`112025-01`）DMM 没有目录，直接跳过。
2. **描述里的截图站**：TPB 那批条目的 `description` 里有 `trafficimage` 之类的链接，页面带 `og:image`，
   走原来的两跳逻辑；`/th/` 缩略图会升级成 `/i/` 原图，`static_flyer` / `logo` 这类宣传图按关键词剔除。

两条都不沾的（FC2、无描述），前端用 infohash 生成的渐变砖兜底，不再是一屏灰块。

实测（Knaben `痴女` 关键词，100 条）：**91 条拿到封面**，其中 DMM 官方封面占多数，其余是图床截图。

另外补了一条自愈逻辑：封面入队只发生在「入库」那一刻，如果那之后进程重启、或者入队是在
另一个进程里跑的（比如 `docker exec` 手动抓一轮），条目会永远停在 pending。现在封面 worker
每 60 秒扫一次库里仍 pending 的条目补进队列（`covers.rescan_once()`），`_queued` 负责去重。

### 7.26 哪些源真的每天在更新

「新增的源日期很旧」不是抓取故障，是源本身的更新节奏不同。下表是实测（2026-11-11，按库里的 `published_at` 统计）：

| 源 | 条目 | 最近 24 小时 | 最近 7 天 | 说明 |
| --- | --- | --- | --- | --- |
| Sukebei · Real Life（`c=2_0&f=0`） | 1698 | **521** | 1698 | 每天几百条，JAV/写真主力 |
| Sukebei · Real Life - Videos（`c=2_2&f=2`） | 379 | 13 | 351 | 只要可信发布者，量小但干净 |
| ~~Knaben · XXX Video（`query=*`）~~ | 274 | 274 | 274 | 每天更新，但没封面，已按需求移除 |
| ~~Knaben · JAV 痴女（`query=痴女`）~~ | 100 | **0** | 0 | 上游 42 天没有新 JAV 上传，已移除 |
| **JavDB · 有码新片**（番号站） | 24 | 24 | 24 | 番号站抓取：封面 + 磁力一次拿全 |
| TokyoTosho（`cats=4`） | — | 最新 1.5 小时 | — | 同人/里番，不是真人 JAV |
| TPB（`cat=500`） | — | 最新 3.1 天 | 中位 103 天 | 老种为主，不建议当日常源 |

结论：**要每天更新的 JAV，就用 Sukebei 的 Real Life 系**（站点每小时都有新种，RSS 只给最新 75 条，靠 `feed.max_items` 回溯补历史）。Knaben 的 JAV 只适合补老片，日常更新指望不上——这是上游索引器的内容问题，不是抓取问题。

为此首页工具栏新增「更新时间」下拉（全部时间 / 最近 24 小时 / 3 天 / 7 天 / 30 天），对应 `GET /api/feed?days=N`，可以直接核对每天新增了多少条。

### 7.27 JavDB：既有封面又有种子的番号站

RSS 源的天花板很明显——站点给你什么你就只能收什么，索引器停更就跟着停更。番号站不一样，
它本身就是「片库 + 磁力」的聚合页，封面、番号、日期、磁力、体积都在同一套页面里。

`kind="javdb"` 的做法：

1. **列表页** `/censored?page=N`（也支持 `uncensored` / `fc2` / `western`）：每条 `<a class="box">` 里已经有
   番号（`div.video-title strong`）、官方封面（`div.cover img`，jdbstatic CDN）、日期（`div.meta`）、
   以及「含磁鏈 / 今日新種 / 今日首種」标签。没有「含磁鏈」的直接跳过。
2. **详情页** `/v/<id>`：磁力表里第一条就是 infohash，同一行 `data-size` 是体积（单位 MB）。
3. **去重**：番号已经在库里（`repo.has_code`）就不请求详情页——日常刷新通常只有个位数新片，
   一两个列表请求 + 几次详情请求就完事。

两个实现细节：站点按 UA 切中英文界面（中文日期 `2026-10-06`、英文 `10/06/2026`；「含磁鏈」会变成「DL」），
所以固定用浏览器 UA 并两种标签都认；封面地址直接塞进 `desc_text`，复用现成的封面管线（两跳 + 转 WebP）。

实测（2026-11-11，`censored` 两页）：抓到 29 条，其中 24 条是新番号（5 条 Sukebei 已有），
**24/24 有封面**，来源是 DMM 官方图或 jdbstatic 原图；体积直接从磁力表读，`24 条 · 109 GB`。

### 7.28 番号站之外，还试过哪些站（2026-11 实测）

「再找一个既有封面又有磁力的番号站」这件事，能试的我都试了，结论比较干脆：

| 站点 | 结果 | 卡在哪 |
| --- | --- | --- |
| **javdb.com** | ✅ 已接入 | 列表给封面+番号，详情给磁力+体积 |
| javbus.com | ⚠️ 列表能读，详情不行 | 详情页 302 到 `/doc/driver-verify`（人机验证），带 `age=verified` 也不行 |
| busfan.cyou / javbus.pw | ❌ | 镜像分别是年龄验证页和 JS 空壳 |
| avmoo.com | ❌ | 返回 6.9 KB 的 JS 壳，内容全靠脚本渲染 |
| javlibrary / sextb / onejav / btdig | ❌ | Cloudflare 403（`Just a moment...`） |
| javgg.net | ❌ | 有封面、有播放器，**没有磁力**（`magnet:` 出现 0 次） |
| javfree.me / javmix.tv / javtiful | ❌ | 同上，纯在线播放站 |
| 7mmtv / hhd800（论坛） | ❌ | 首页无磁力，论坛帖需要登录 |

所以「番号站 + 磁力 + 封面」这个组合，匿名可用的只有 JavDB。它的 `/uncensored` 和 `/fc2` 需要登录
（匿名打开是「登入」页、`/fc2` 直接回 86 字节），因此在源卡片里留了一个 **登录 Cookie** 输入框：
填上自己浏览器的 Cookie 就能抓无码/FC2，不填就只抓有码。

另外加了 **只收今日新种** 开关（认「今日新種 / 今日首種 / Today」标签）。实测这个标签一天只有个位数，
日常更新其实靠的是「按发售日倒序 + 番号去重」——JavDB 每天新上架 30~60 部，刷新时自动只补新的。

### 7.29 JavDB 抓够 200 条：深度翻页 + 详情并发

番号站按发售日倒序，第一页大部分是「已有」的番号，真正没入库的要往深处翻。实测每一页的
「新番号」数量（本地库 3700+ 条时）：

| 页码 | 1 | 2 | 3 | 5 | 8 | 10 | 12 | 13 | 15 | 18 | 25 |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| 本页新番号 | 3 | 25 | 30 | 16 | 1 | 1 | 34 | 18 | 27 | 35 | 29 |
| 累计 | 3 | 28 | 58 | 95 | 119 | 131 | 180 | 198 | 239 | 321 | 542 |

所以 `pages` 参数就是「翻多深」，上限放到 20 页（800 个番号）。把源设成 `pages=18` 跑一轮：
本地 241 条、远端 217 条，**都超过 200**；耗时分别是 68s+107s（两次累积）和 220s（一次到位）。

加速的关键是详情页并发：列表阶段只收集候选（`code / 封面 / 日期 / 详情地址`），再对候选
`asyncio.gather` 并发抓详情，`HostThrottle` 的 `concurrency=4` 保证同时在飞不超过 4 条、
相邻起跑间隔 ≥1 秒——平均速率还是 1 请求/秒，但对单站的墙钟时间缩短到 1/4。

日常刷新不会重复付这个成本：`has_code` 会跳过已入库的番号，翻 18 页只有 18 次列表请求（约 20 秒），
详情页只打给真正的新番号。另外 `refresh_source` 里给 `kind == "javdb"` 单独批了 900 秒预算
（默认 60 秒会直接掐断这种逐条进详情的抓取）。

抓深了之后日期跨度也拉开了：最新是 **-14.6 天**（JavDB 会挂预约发售的番号，日期在今天之后），
中位 20 天，最老能到 20 年前的旧片；封面覆盖率 241/241（DMM 官方图 + jdbstatic）。

### 7.30 「▲0」不是死链：用 tracker scrape 补真实做种数

JavDB 详情页只给磁力、体积和日期，**不给做种/下载人数**，所以适配器入库时把 `seeders` 写成了 0，
卡片上一片「▲0 / ▼0」，看起来像死链。实测不是：

- 抽 3 个番号丢进 qBittorrent（`T38-075` 7.3 GB、`FTHTD-242` 6.6 GB、`SGKI-108` 9.8 GB），
  90 秒后两个在跑：`num_seeds 15 / num_leechs 38`、`8 / 16`，速度 2.1 MB/s 和 5.1 MB/s；
  第三个 0 做种停在 `stalledDL`（那一刻确实没人做种，但 tracker 报 `complete 3`）。
- 结论：磁力是真的，缺的只是「做种数」这个字段。

补法是直接走 BitTorrent 的 **scrape 协议**（`/scrape?info_hash=<20 字节 %XX>`，返回 bencode）：

| 环节 | 做法 |
| --- | --- |
| tracker | `tracker.opentrackr.org:1337`、`tracker.qu.ax:6969`（实测可用；open.stealth 证书错、explodie 直接断连） |
| 编码 | `binascii.unhexlify(hash)` 后 `quote(..., safe="")`，一个请求带 50 个 hash |
| 解码 | `peers._decode()` 手写 bencode，取 `files[hash].{complete,incomplete,downloaded}` |
| 取数 | 多 tracker 取 `seeders` 最大的一行写回 `torrents.seeders/leechers/completed` |
| 范围 | 只补「`seeders = 0` 且来源不是 sukebei」的条目，每 30 分钟一轮，不碰已有数据 |

实测（本地 241 条 JavDB 条目）：**203 条有做种**，平均 8.6、最高 91（`SNOS-334` 91 做种 / 236 下载），
38 条仍为 0——这些是 20 年老片或冷门预约片，两个公开 tracker 没索引到，不代表一定下不动
（qBittorrent 还能靠 DHT 找 peer）。远端补完是 208/241。

前端也改了：`seeders === 0` 的徽章降级成灰色（`.chip-seed.dead`），tooltip 写明「tracker 没报做种数，
不代表一定下不动」，不再是刺眼的 0。

### 7.31 JavDB 抓取方式重做：不再看「含磁鏈」标签，支持任意列表路径

原来只在列表页带「含磁鏈」标签时才去抓详情页。实测这条规则是错的：随便挑 4 个**没有**该标签的条目
（`DLDSS-403`、`HBAD-268`、`JUL-179`、`MIDE-390`）进详情页，磁力行分别是 9 / 22 / 25 / 18 条，
`magnet:?xt=urn:btih:` 全都在。也就是说那个标签只是「今天新加过磁力」的提示，不是「有没有磁力」。

改成默认不看标签（`magnet_only` 默认 false，想要旧行为可以自己打开）：

| 指标 | 只看标签（旧） | 不看标签（新） |
| --- | --- | --- |
| 两页（80 个番号）产出 | 18~30 条 | **79 条** |
| 本地 JavDB 条目 | 241 | **391** |
| 远端 JavDB 条目 | 241 | **393** |
| 抓取耗时 | 约 40s | 约 110s（详情页并发 4） |

同时改了磁力选择：一个番号常挂 3~20 条磁力（SD / HD / 4K / 中文字幕），原来取第一条，
现在取 `data-size` 最大的那条——实测最大 29.6 GB（`JUC-696`），基本是 4K 版。

**分类改成「任意列表路径」**：`params.path` 直接吃站点的任何列表页，`scope` 只是它的快捷方式。

| 想抓什么 | 填什么 |
| --- | --- |
| 有码新片 | `scope=censored`（等价 `/censored`） |
| 欧美 | `scope=western` |
| 无码 / FC2 | `scope=uncensored` / `fc2`，**需要登录 Cookie** |
| 某个片商 | `path=/makers/<id>` |
| 某个系列 | `path=/series/<id>` |
| 某个演员 | `path=/actors/<id>` |
| 标签组合 | `path=/tags?c10=1`（`/tags` 匿名会跳登录，只有 `/censored` 等主分类带参数可用） |

封面沿用两级策略：先按番号推 DMM 官方封面（`pics.dmm.co.jp/digital/video/<cid>/<cid>pl.jpg`），
没有再退回列表页的 jdbstatic 原图（实测单张 147 KB，已经是全尺寸，没有更大的变体）。
本轮 391 条全部有封面（391/391）。

### 7.32 JavDB 账号登录：自动过图形验证码，Cookie 自动续期

JavDB 的无码、FC2、标签页（`/tags?c10=1`）这些分类匿名看不到——`/tags` 会直接回一段
`window.openAuthModal('signin')` 的 86 字节脚本，`/uncensored` 回登录页。要在设置页填账号密码，
服务端自己完成登录：

| 步骤 | 做法 |
| --- | --- |
| 1. 开会话 | `GET /login`，取 cookie 和 `<meta name="csrf-token">` |
| 2. 过验证码 | `GET /rucaptcha/` 拿 5 位字母 GIF → ddddocr 识别 |
| 3. 提交 | `POST /auth/signin`（multipart：email / password / _rucaptcha / remember） |
| 4. 收 cookie | 成功响应带 `Set-Cookie: _jdb_session=…`，加密存进 settings |
| 5. 下发 | 写进所有 JavDB 源的 `params.cookie`；源没写时也会回落到全局 Cookie |
| 6. 续期 | 后台每 6 小时验证一次，Cookie 超过 12 小时或失效就重登 |

**验证码识别率**：ddddocr 对这种扭曲字母约 30%，所以登录默认重试 12 次（每次 1~2 秒）。
实测这个账号 3~4 次过码、耗时 4.6 秒。失败会明确区分「验证码识别失败」（继续换图）
和「錯誤的用戶名或密碼」（立即停）。

**接口**：

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| GET | `/api/bootstrap` | 首屏合并：`{auth, health, settings}`，免鉴权（未登录时 settings 为空） |
| GET | `/api/bootstrap/meta` | 种子库元数据：`{sources, presets, categories}` |
| GET | `/api/notify` | 通知状态：通道填没填、watcher 上次检查、最近 20 条发送记录 |
| POST | `/api/notify/test` | 发一条测试通知（不看总开关，方便「先测通再打开」） |
| POST | `/api/net/prune` | 把已经不在订阅里的节点从 `proxy_node` 删掉（订阅骤减时不动手） |
| POST | `/api/downloads/reconcile` | 拿 qBittorrent 当前任务对账，双向纠正 `download_log` / `downloaded_codes` |
| GET | `/api/javdb` | 状态：用户名、Cookie 是否已存、更新时间、上次结果 |
| POST | `/api/javdb/login` | `{username,password}` → 登录并保存，返回试了几次验证码 |
| POST | `/api/javdb/check` | 用当前 Cookie 打开 `/uncensored`，返回条目数 |
| POST | `/api/javdb/cookie` | 手动粘贴 Cookie 的兜底入口 |
| DELETE | `/api/javdb` | 清除账号与 Cookie |
| GET | `/api/javdb/facets` | 本地分面：有碼/無碼、标签、片商（各带条数） |
| POST | `/api/javdb/backfill` | 给老条目补「類別 / 片商」标签，`?limit=` 每批 1~60 条 |

**代价**：ddddocr 需要 onnxruntime + 模型，镜像从 185 MB 涨到 **416 MB**。为了少 70 MB，
ddddocr 用 `--no-deps` 装、代码里塞了个空的 `cv2` 模块——`classification()` 那条路径根本不用 OpenCV。

**实测**（本地 8787）：登录 3 次过码 → `/api/javdb/check` 返回 40 个条目、59 KB（登录态）；
新建 `JavDB · 无码` 源 `scope=uncensored` → 19 条（10 条新）；`/tags?c10=1` → 13 条（都是已入库的有码片）。
远端同法登录（4 次过码），`JavDB · 无码` 抓到 40 条（29 条新）。

### 7.33 JavDB 的磁力为什么慢：不是缺 tracker

JavDB 详情页给的磁力是**裸的** `magnet:?xt=urn:btih:<hash>`，一条 `&tr=` 都没有——所以「是不是没带 tracker」
这个怀疑很合理。但本项目的下载路径不吃这条裸链接：`POST /api/downloads` 会拿 infohash 重新拼磁力，
内置 10 个公共 tracker（原来 4 个）再交给 qBittorrent。

**实测一：这些 tracker 到底认不认这些种子**（40 条 JavDB 种子，HTTP scrape）

| tracker | 返回条目 | 其中有做种 |
| --- | --- | --- |
| tracker.opentrackr.org:1337 | 20/20 | 19 |
| tracker.qu.ax:6969 | 20/20 | 9 |
| sukeibei.tracker.wf:8888 | 8 | 6 |
| torrent.eu.org / acgnx / acg.rip / okmp3 | 连接失败 | — |

opentrackr 基本全认，而且它一直在我们的列表里。

**实测二：同一颗种子，4 个 vs 16 个 tracker**（`JUL-179`，60 秒窗口，关闭队列）

| 配置 | 连到的做种 | 下载中 | 速度 |
| --- | --- | --- | --- |
| 4 个 tracker | 2 | 47 | 2.7 MB/s |
| 16 个 tracker | 1 | 19 | 1.3 MB/s |

更多 tracker **没有更快**。差别来自随机性和真实做种数。

**那真正慢在哪**

1. **做种数本来就少**：JavDB 源 391 条里平均 8.6 个做种，还有 38 条是 0（tracker 压根没记录）。JAV 属于小众内容，这是硬约束。
2. **队列**：第一次测的时候两颗种子状态都是 `queuedDL`——qBittorrent 开着队列、`max_active_downloads=3`，前面有任务时新加的就只是排队，看起来像「卡住不动」。设置页的「最大同时下载数」就是调这个（0 = 不动你的设置）。
3. **没有公网入口**：qBittorrent 监听 6881 但 UPnP 是关的，如果路由器没做端口映射，你只能主动连别人，别人连不到你，peer 池会小一截。

**这一版做了什么**：内置 tracker 从 4 个加到 10 个；设置页新增「额外 tracker（每行一个）」，
可以填私有/小众 tracker，保存时会校验协议头并限制 40 条；磁力里最多带 10 + 40 条 `&tr=`。

### 7.34 JavDB 会不会给做种数？不会

抓下详情页数一遍：`做種` / `做种` / `seeder` / `seeders` / `peers` / `热度` 六个词在整页 HTML 里出现 **0 次**。
磁力块上只有 `data-rank`、`data-size`、`data-files`、`data-date`，加上「高清 / 字幕 / 含磁鏈」这类标签——
做种数是它没有的数据，不是我们没解析。

那卡片上那个「▲N」是哪来的：`backend/app/peers.py` 拿 info_hash 去问公开 tracker 的
`/scrape` 接口（opentrackr + qu.ax 两个，实测一个就覆盖 19/20），返回的 `complete` 就是做种数。
写入后卡片显示真实数字，0 的显示灰色「▲0」并在 tooltip 里说明「tracker 没报，不代表死链」。

这一版补了两件事：

1. **不再只有「seeders = 0」才刷新**。原来查过一次的条目哪怕数字过期了也不会再查。现在按
   `peers_at` 判断，超过 6 小时就重新进队列（新条目优先），每 30 分钟跑一轮，一次 200~400 个 hash。
2. **用 qBittorrent 自己的 swarm 数据回写**。你已经加进 qBittorrent 的种子，`torrents/info` 里带着
   tracker 回报的 `num_complete` / `num_incomplete`，比 scrape 更实时；`sync_qbit()` 每轮把它们写回库里。

实测（本地生产库，426 条 JavDB 条目）：**333 条有做种数**、平均 10.8、最高 394。

### 7.35 JavDB 的标签（類別 / 片商）怎么接进首页筛选

JavDB 有个 `/tags` 页面，看起来像「标签总览」，但匿名访问只回 **86 字节**的
`window.openAuthModal ? window.openAuthModal('signin') : ...`；带上登录 Cookie 也只回 33 KB 的空壳
（只有导航链接 `/tags/uncensored?c10=1` 之类），**没有标签清单**。所以没有「按标签站内翻页」这条路，
标签只能从每个番号的详情页里解析，然后在本地做分面。

详情页上标签出现在两处：

| 位置 | 选择器 | 内容 |
| --- | --- | --- |
| 磁力块 | `div.magnet-name span.tag` | 高清、字幕、含磁鏈…（这条链本身的属性） |
| 面板「類別」 | `div.panel-block a[href^="/tags?c"]` | 巨乳、單體作品、已婚婦女…（片子题材） |
| 面板「片商」 | `div.panel-block a[href^="/makers/"]` | S1 NO.1 STYLE、MOODYZ… |

导航栏里也有 `a[href^="/tags?c"]`（`/tags?c10=1` 就是「類別」入口），要按 href 精确排除，
否则每个番号都会多出一个叫「類別」的标签。

**踩到的坑**：带登录 Cookie 抓详情页，站点会判定会话失效、直接回 32,915 字节的登录页
（3 个 `panel-block`，没有磁力块）；不带 Cookie 才是 71,219 字节的正文（11 个 `panel-block`、9 个标签链接）。
所以详情页一律匿名抓，`_detail()` 与 `backfill_meta()` 都写了「带 Cookie 解析为空 → 换匿名重试」。

存库与查询：

- `torrents.tags` 存成 `|高清|巨乳|`（竖线包裹），`WHERE tags LIKE '%|巨乳|%'` 就是**整词匹配**，
  不会被「巨乳」带出「爆乳」；
- `torrents.maker` 存片商名；`torrents.category_id` 直接写成来源的 scope（`censored` / `uncensored` /
  `western` / `fc2` / `anime`），所以「有碼 / 無碼」是分类而不是标签；
- `GET /api/feed?tag=巨乳&category=censored` 组合筛选；`GET /api/javdb/facets` 回本地分面
  （`categories` / `tags` / `makers` 各带 count）；
- 按评分筛：`GET /api/feed?min_rating=4`（只要 4 分以上）、`?min_rating=4&max_rating=4.5`（区间）、
  `?unrated=1`（只看还没抓到分的）；详情弹窗里点标签会回填 `?tag=`，见 7.76；
- 按站点口径筛：`GET /api/feed?scope=censored`（有碼 / `uncensored` 無碼 / `western` 歐美 /
  `fc2` / `anime` 動漫 / `ranking` 榜單）。这一列和 nyaa 的 `?category=2_2` 完全分开，见 7.78；
- `POST /api/javdb/backfill?limit=60` 给老条目补标签：取 `tags IS NULL` 的 JavDB 行，匿名抓详情页，
  每批 60 条、相邻请求间隔 1 秒、并发 4。本地 426 条跑了 10 批；远端 577 条跑了 15 批。
  `refresh_source()` 抓到新条目后也会顺手补 12 条。

前端：选中的源是 JavDB 时，原来的 Sukebei 分类条整条换成 facet 条——前面是「有碼 / 無碼」，
后面是虚线样式的 `#标签` chip（点一下按标签筛，再点取消），`tag` 会写进 URL 和 localStorage，
「复制链接」也带着它。切回 Sukebei 源时 `tag` 自动清空，不会拿着番号站标签去筛 RSS。

实测（2026-11-11）：

| | 本地 8787 | 远端 suk.example.com |
| --- | --- | --- |
| JavDB 条目 | 426 | 577 |
| 有碼 / 無碼 | 401 / 24 | 547 / 30 |
| 标签种类 | 60+ | 60+ |
| 前几标签 | 高清 364、單體作品 282、ED2K 230、LTX破解 221、巨乳 149、中出 144、字幕 97 | 高清 510、單體作品 409、ED2K 370、LTX破解 361、字幕 197、巨乳 190 |
| 点 `#巨乳` | 149 条 | 190 条 |

### 7.36 JavDB 为什么「看起来不更新」：两个藏在暗处的坑

用户报「JavDB 源没有正确抓取更新」时，界面表现很含糊：源卡片 `last_count 0`、`last_error` 是空的，
日志每轮只有一行 `feed JavDB · 有码新片: 0 items, 0 new`。查下来是两个独立的 bug 叠在一起。

**坑 1：源里存着一份过期的 Cookie，而且优先级高于全局**

早期为了「让抓取带上登录态」，登录成功后会把 Cookie 复制进每个 JavDB 源的 `params.cookie`。
问题在于之后全局 Cookie 续期（每 6 小时巡检）时，源里那份**旧的**仍然优先：

```python
cookie = str(params.get("cookie") or cookie or "")   # 旧写法：源上那份赢
```

站点判定会话失效 → 列表页回登录页 → 解析出 **0 个 `.box`** → `items 0`，而 `last_error` 依旧是空，
因为「抓到 0 条」不算异常。实测源 7 的 `params` 里就躺着 900 字节的 `_jdb_session=TXGsVfXPgFrGO…`。

修法三件套：

1. 优先级反转成 **全局优先**：`cookie = str(cookie or params.get("cookie") or "")`，
   源上手填的只做兜底（有些人只有一个源需要特殊 Cookie）；
2. `apply_to_sources()` 语义反转——不再是「写入 Cookie」，而是**清掉**源里含 `_jdb_session` 的旧副本；
   容器启动时 lifespan 调一次，老库升级也能自动清干净；
3. 列表页解析出 0 个 `.box` 时**抛错**而不是静默返回空：

   ```text
   JavDB 列表页一条都没解析到：登录态可能已失效，或列表路径/分类不可用（检查设置页的账号与列表路径）
   ```

   这句会落进 `sources.last_error`，源卡片上直接能看到；同时 `refresh_source()` 捕获它 →
   `javdb_auth.ensure(force=True)` 重登一次 → 用新 Cookie 重抓，不必等 6 小时后的巡检。

顺带把 `ensure()` 的「新鲜度」判断也改了：原来只看 `now - cookie_at < 12h` 就复用，站点提前踢人
（改密码、IP 变化）时不重登；现在**半小时内才直接复用**，超过就先拿 `/uncensored` 验一次，
失效立刻重登。

**坑 2：`db.retain_days=15` 把番号站条目按「发售日」删了**

清理任务的候选条件是 `WHERE published_at < cutoff`。RSS 源的 `published_at` 就是发布时间，
没问题；但番号站的 `published_at` 是**发售日**——深度翻页抓回来的老片发售日动辄几个月甚至几年前
（本地 426 条中位 20 天、最老 8419 天）。结果是：刚入库就被当成「15 天前的垃圾」删掉，
用户看到的就是条目变少、而且怎么刷新都不涨。

修法：番号站不参与按发售日清理。

```sql
AND NOT EXISTS (
      SELECT 1 FROM sources s
      WHERE s.id = t.source_id AND COALESCE(s.kind, 'nyaa') != 'nyaa'
)
```

nyaa / 通用 RSS 源的行为完全不变（测试里两条路径都覆盖了）。

**修完的实测**：

| | 修前 | 修后 |
| --- | --- | --- |
| 有码源条目 | 402 → 263（被清理） | 338 |
| 无码源条目 | 24 → 8 | 27 |
| 单轮抓取 | `0 items, 0 new`，无报错 | `有码 10 items, 9 new`；`无码 40 items, 19 new` |
| 源里残留 Cookie | 每个 JavDB 源约 900 字节 | 已清空（只剩 scope/pages） |

> 说明：JavDB 首页每页 40 条里大部分已经入过库，所以「有码」一轮只有 10 条左右是新番号；
> 想看更多就把源卡片里的「页数」调大（代码上限 20 页）。「无码」必须登录才看得到，
> Cookie 失效时现在会明确报错、并自动重登一次。

### 7.37 番号站的「发售日」和剧照：为什么时间全是「刚刚」

JavDB 列表页的日期只有**天**（`2026-11-26` 或 `10/06/2026`），入库时按当天 0 点换算成时间戳。
预购条目的发售日在未来，于是前端拿到的是「未来时间」，而 `relative()` 里第一行是：

```ts
const diff = Math.max(0, Date.now() / 1000 - timestamp);  // 未来时间被 clamp 成 0
if (diff < 60) return "刚刚";
```

所有未来条目都被压成「刚刚」，看起来像「一直在刷最新」。现在的分支顺序是先判断未来：

| 差值 | 显示 |
| --- | --- |
| > 1 天 | `13 天后发售`（> 90 天直接显示日期） |
| 1 小时 ~ 1 天 | `6 小时后发售` |
| 过去 | `刚刚 / N 分钟前 / N 小时前 / N 天前 / 日期` |

这些未来日期的条目**不是垃圾**：它们是预约发售的新片，详情页已经有磁力，可以正常加进 qBittorrent
（实测 `T38-075`、`FTHTD-242` 都是先有种子、后到发售日）。所以不做过滤，只改显示。

**剧照**：JavDB 详情页顶部有一排「剧照」，结构是

```html
<div class="tile-images preview-images">
  <a class="tile-item" href="https://c0.jdbstatic.com/samples/aa/AAA_l_0.jpg">
    <img src="https://c0.jdbstatic.com/samples/aa/AAA_s_0.jpg">
  </a>
  …
</div>
```

`a.tile-item` 的 `href` 就是 CDN 上的**原图直链**（`_l_`），`img` 是同一张的缩略图（`_s_`）。
和 Sukebei 那种「描述里给看图页、还要两跳」完全不同，直接下就行。做法：

- 详情页解析时把 `a.tile-item` 的 href 收集成 `samples`（上限 20 张），存进 `torrents.samples`（JSON）；
- 图集 worker 优先用 `samples`，没有才退回 `image_urls(desc_text)`；
- 详情弹窗在本地图集还没转存好之前，先直接显示这些 CDN 原图（`referrerPolicy="no-referrer"`），
  下面一行「剧照来自 JavDB，正在转存到本地…」，转存完成后自动换成 `/gallery/<hash>/N.webp`。

回填：`POST /api/javdb/backfill?limit=60` 现在把 `tags` 或 `samples` 任一为空的条目都算「待补」，
补完写 `meta_at`，避免详情页 404 的条目每轮重试（本地 362 条有剧照，剩 0 条待补）。

### 7.38 同番号已经下过：标出来，还要拦一下

「已下载」原来只认 infohash 相同。同一部片常有好几个版本（HD / 4K / 中字 / 不同压制组），
番号一样、infohash 不同，用户很容易重复下一份几十 GB 的包。现在做了三层：

1. **卡片角标**：`code_downloaded` 为真时，角标是实心琥珀色的 `⚠ 同番号已下过`（不是以前那种
   半透明虚线），卡片边框也换成琥珀色，扫一眼就能跳过；
2. **按钮文案**：从「下载」变成「仍要下载」，详情页里再加一条黄底提醒
   `⚠ 同番号 XXX 的其它版本已经下载过，确认需要再下一份？`；
3. **发送前确认**：`App.download()` 里用 `window.confirm` 拦一次，取消就完全不发请求
   （Playwright 实测：弹窗出现、点取消后 `POST /api/downloads` 计数为 0）。

`code_downloaded` 由 SQL 子查询算出来：同一 `code_key` 的任意版本只要有一条 `download_log`
状态属于 `added / exists / completed / removed`，就算「同番号下过」。所以下完删掉任务、甚至换了
一个版本，标记都不会掉。

### 7.39 账号被 JavDB ban 了：我们哪一步做过头了

2026-11-12 晚，JavDB 返回 `User has been baned`，登录接口回 `{"errors":{"base":"帳號已被禁用"}}`。
排查下来不是「账号密码错」，而是抓取节奏确实太激进：

| 之前 | 数值 | 问题 |
| --- | --- | --- |
| 详情页并发 | 4 | 4 个请求同时在飞，1 秒起跑间隔，峰值 ~4 req/s |
| 单轮翻页 | 最多 20 页 | 一页 40 个番号，一轮可能进 200+ 详情页 |
| 刷新频率 | 跟着 RSS 的 10 分钟轮询 | 一小时最多 6 轮，每小时上千请求 |
| 回填 | 60 条/批、并发 4 | 一次补 628 条，几分钟内几百个请求 |
| 登录 | 验证码最多试 12 次 | 识别失败时连续提交，本身就是风控信号 |
| 同一账号 | 本地 + 远端两个实例同时用 | 两个 IP 同时抓，最容易被判定滥用 |

时间线对得上：12:29 还能登录，12:42–13:12 两个实例各跑了一轮回填（本地 362 条、远端 628 条），
18:02 起列表页开始回登录页，之后登录就一直是「帳號已被禁用」。

**现在的做法**（`backend/app/sites.py` / `javdb_auth.py` / `feed.py`）：

- 详情页改成**串行**：并发 1、每跳 2.5 秒；列表页 2 秒；
- 单轮最多 **60 个详情页**（`params.max_details`，可调），翻到 20 页也不会把番号一次抓完；
- 番号站**独立刷新节奏** `feed.javdb_interval_sec`，默认 10800 秒（3 小时），不再跟着 10 分钟的 RSS 轮询；
- 回填每批最多 30 条、逐条抓；
- 验证码必须认满 **5 位**才提交（OCR 只认到 4 位时换一张），最多试 5 次、每次间隔 4 秒；
- 登录返回「禁用 / ban」时写 `javdb.banned_at`，**24 小时内不再自动登录**（越试越糟），
  `ensure()` 直接返回 `action: "banned"`，`refresh_source` 也不再去撞站点；
- 设置页 JavDB 面板会显示黄色横幅「这个账号已被 JavDB 判定为 User has been baned」，
  换账号登录即恢复；「清除」会把账号、Cookie、封禁标记一起清掉。

**还能怎么用**：有码 / 欧美分类是公开页，**匿名就能抓**（不需要账号），只有无码 / FC2 / 标签页要登录。
所以账号被封期间，有码源照常更新；无码源会报「帳號已被禁用」，等换账号后自动恢复。

### 7.40 标题翻译：为什么是「免密钥直连」，以及 429 之后怎么办

社区里叫得出名字的 DeepL 免费方案基本都试过（2026-11 实测）：

| 方案 | 结果 |
| --- | --- |
| **DLX**（原 DeepLX，`ghcr.io/owo-network/deeplx`） | 本地与远端两个出口 IP 都是 `429 your IP has been blocked by DeepL temporarily`，隔 30 秒重试仍 429；上游 issue #248 里也全是 429。它走的网页 JSON-RPC 通道目前被 DeepL 拦 |
| **DeepLX-Serverless**（`ghcr.io/guobao2333/deeplx-serverless`） | 可用，但一次只收一条字符串（传数组直接 400） |
| **直连 oneshot 端点**（Serverless 的上游） | 可用且**支持数组批量**，顺序与输入一一对应 → 本项目直接用它，省掉一个 sidecar |
| PyDeepLX / deep-translator / translators | 前两个停更（PyDeepLX 仓库已 archive），第三个没有批量、依赖重 |

所以 `translate.provider=oneshot` 是默认：服务端 `POST https://oneshot-free.www.deepl.com/v1/translate`，
body `{"text": [...], "target_lang": "zh-Hans"}`，头里带 `Authorization: None`。**不填任何 key**。
想换成自建端点时，把 `translate.provider` 改成 `deeplx`、`translate.endpoint` 指向 `http://host:6119` 即可
（请求体是 `{text, target_lang}`，解析 `{code, data}`）。

几个踩过的坑：

- **目标语言必须写 `zh-Hans` / `zh-Hant`**。`ZH`、`zh-CN` 不会报错，而是**静默翻成英文** —— 以为配置生效了，其实整库都是英文标题。
- 单条上限 1500 字符；一批标题加起来太长也会被上游拒。所以除了「每批 10 条」，还按**总字符 3000**再分组（`_split_by_chars`）。
- 纯汉字标题（`FC2-PPV-5004007 【個人撮影】素人 4K`）会被上游判成中文原样返回，这类标 `skip`，不反复重试。
- 429 是**限流**，不是这些条目的错：worker 把整批**原样放回队列**，不消耗重试次数，并按 10 → 20 → 40 → 60 分钟指数退避暂停；
  其他错误才算这条失败，同一条累计 5 次标 `giveup`。设置页能看到「已暂停（连续失败，10 分钟后自动重试）」。


**上游挂了会怎样**

不会整站停摆，但也不是「无限兜底」：

| 顺序 | 通道 | 限制 |
| --- | --- | --- |
| 1 | DeepL oneshot（默认） | 免密钥，实测最稳；429 时记冷却 10 分钟 |
| 2 | MyMemory | 免密钥，**单条 500 字符、每 IP 每天约 5000 词**，适合顶一阵子 |
| 3 | Google gtx | 免密钥，机房 IP 经常直接 429（本项目实测就是这样），只当最后一根稻草 |

三个都失败时整批才算失败（不会烧掉重试次数），并按 10 → 20 → 40 → 60 分钟暂停；
设置页能看到「MyMemory 冷却 598s」这样的实时状态。已经翻译过的条目存在库里，
**上游全挂也不影响已有译文**，只是新种子会先显示日文原文、「标题翻译中…」。

要真正抗长时间故障，还是自建一个端点：`docker run -d -p 6119:6119 ghcr.io/guobao2333/deeplx-serverless`，
然后在设置页把通道改成「自建 DLX 兼容端点」、端点填 `http://host:6119`（它自己会处理上游）。

存储与搜索：

- `torrents` 加 `title_zh / title_zh_status / title_zh_at / title_zh_attempts / title_src_hash`。
- 源标题每次刷新都会被覆盖，所以用 `title_src_hash = sha1(title)`：hash 变了说明标题改了，**清空旧译名重新排队**；没变就保留译文。
- FTS 从 `fts5(title)` 升级成 `fts5(title, title_zh)`（`fts.v2` 标记触发一次 DROP + rebuild），中文标题能被 trigram 索引直接命中；
  2 个字以下的查询仍然走 `LIKE`（顺手把 `title_zh` 加进了 LIKE 分支）。

实测（本地库 4776 条，默认每批 10 条 / 批间隔 2 秒）：启动后 2 分钟译完 177 条、跳过 63 条、失败 0；
首页最新 48 条里 41 条已显示中文标题；整库跑完约 1 小时，期间 feed / 封面 / 下载都不受影响。

### 7.41 在远端自建一个 oneshot 代理：一个出口、一层缓存

结论先说：**可以自建，但它不产生译文** —— 它仍然把请求转给 `oneshot-free.www.deepl.com`，
只是把「谁去请求、请求几次、失败了怎么退避」收进一个本机容器。DeepL 真挂了，它一样翻不了。

代码在 [sidecar/oneshot_proxy.py](sidecar/oneshot_proxy.py)，协议做成和 DLX 一致：

```text
POST /translate {"text": "…" | ["…", "…"], "target_lang": "zh-Hans"}
→ {"code": 200, "data": ["…"], "method": "oneshot-proxy"}
GET  /health → {ok, upstream, cached, requests, upstream_calls, cache_hits, errors}
```

它做了三件 Suk 里做起来别扭的事：

| 能力 | 说明 |
| --- | --- |
| 单一出口 | 多个实例（本地 + 远端、或远端 prod + dev）可以共用一个容器，不必各自打上游 |
| LRU 缓存 | 默认 5000 条，同一条标题第二次直接命中（实测 946ms → 4ms） |
| 并发与重试 | `ONESHOT_CONCURRENCY=2`、`ONESHOT_RETRIES=2`，429/5xx 在代理层退避，Suk 只看到一次慢请求 |

远端部署（`/opt/suk/docker-compose.yml` 里加一个 service，Suk 通过服务名访问）：

```yaml
  oneshot:
    image: nick404/suk-oneshot:latest
    container_name: suk-oneshot
    restart: unless-stopped
    init: true
    environment:
      ONESHOT_CONCURRENCY: "2"
      ONESHOT_CACHE: "5000"
    expose:
      - "6119"
```

然后在设置页把「通道」改成「自建 DLX 兼容端点」、端点填 `http://oneshot:6119`，
「上游失败时自动切换备用通道」可以关掉 —— 现在只需要维护这一条链路。

实测（远端）：容器起来后 `GET /health` 正常；`POST /api/translate/test` 第一次 946ms
（`upstream_calls` +1），第二次 4ms（`cache_hits` +1）；挑一条真实种子清空译名后走
`POST /api/torrents/{hash}/translate`，代理日志出现 `POST https://oneshot-free.www.deepl.com/v1/translate 200`，
译名正常写回。

### 7.42 海报不再裁切：从「2:3 + 模糊底」改成按原图比例的瀑布流

**海报为什么以前会被裁**：卡片容器固定 `aspect-ratio: 3 / 4`，图片 `object-fit: cover`。
Sukebei 的封面多是 600×900（2:3），JavDB 是 493×900（约 0.55:1），塞进 3:4 的框里必然上下或左右被切。

第一版改成「`2 / 3` 容器 + `contain` + 同图模糊垫底」，看单张海报很漂亮，但把全库比例统计出来之后
这个方案站不住：

| 封面宽高比 | 张数 | 说明 |
| --- | --- | --- |
| > 0.95（横图/拼图） | 3943 | JavDB 的剧照式封面、Sukebei 的截图拼图 |
| 0.72 – 0.95 | 179 | 接近 4:3 |
| 0.60 – 0.72 | 54 | 接近 2:3 竖版海报 |
| ≤ 0.60（长竖图） | 561 | 标准 DVD 封面 |

中位数 **1.49**——大多数封面是 600×404 的横图。2:3 框里 `contain` 会把 55% 的高度留给模糊底，
一屏 6 列全是「上下两条糊边」，比裁切更难受。

最终方案：**容器比例 = 图片原始比例**，再用瀑布流吃掉高度差。

1. 抓封面时把尺寸写进库（`cover_w` / `cover_h`），历史封面用 `scripts/backfill_cover_size.py` 回填
   （远端 4892 张、本地 4599 张，幂等）；
2. 卡片 `style={{ aspectRatio: `${cover_w} / ${cover_h}` }}`，图片 `object-fit: cover` —— 比例一致，
   既不裁也不留白；
3. `.grid { grid-auto-rows: 6px }`，卡片自己用 `ResizeObserver` 把实测高度换算成
   `grid-row-end: span N`（行高 6px + 间距 14px = 每跨 20px），高度不一致也不会互相压住。

```css
.grid { grid-auto-rows: 6px; }        /* 行高拆细，卡片按实测高度跨行 */
.card { align-self: start; }          /* 不被拉伸，否则量高度会越量越大 */
```

实测（远端 1440 宽、6 列）：首卡 218×147（原图 600×404）、`span 17`、卡片总高 310；
竖版 600×900 的卡自动变成 218×327、`span 26`，两列之间按最短空位往上补，不再有整行空白。

### 7.43 「已下载 / 已浏览」为什么放在服务端

两个开关都不是前端 `filter()` 掉卡片——那样分页、总数、无限滚动全对不上。

```python
# backend/app/repo.py（默认 include_downloaded=False）
where.append("""NOT EXISTS (SELECT 1 FROM downloaded_codes dc
                  WHERE dc.blocked = 1 AND dc.code_key = t.code_key)""")
# 没有番号的老条目退回按 infohash 判定
where.append("""(t.code_key IS NOT NULL
                 OR NOT EXISTS (SELECT 1 FROM download_log d
                                 WHERE d.infohash = t.infohash AND d.status IN (...)))""")
if hide_viewed:
    where.append("t.viewed_at IS NULL")
```

- 「已下载」现在看的是**番号台账** `downloaded_codes`，不是 `download_log`；同一个番号的 HD / 4K / 中字版本会一起消失；
- 台账里 `blocked=0` 表示「下过但解除拦截」，列表会重新显示它——所以「解除」不是删除历史；
- 没有番号的条目（部分欧美 / 合集）退回 infohash 判定；
- 工具栏的勾选框是反的：**默认就隐藏**，勾上「显示已下载」= `?showdl=1`（`include_downloaded=1`）；
- 「已浏览」由详情弹窗打开时 `POST /api/torrents/{infohash}/viewed` 打点（只记第一次），`?hideviewed=1`。

实测（2026-11-15）：本地 4984 → 4885（藏 99 条 / 台账 57 个番号）；
远端 6423 → 5787（藏 636 条 / 台账 238 个番号）。

### 7.44 顺手做的三件小事：骨架屏、列数、详情上下条

- **骨架屏**：首屏 `loading && items.length === 0` 时渲染 12 张 `.card.skeleton`（斜向 shimmer），
  不再是空白 + 半透明；图片加载完 `.cover-main.loaded` 淡入，避免「一张张蹦出来」。
- **列数**：工具栏「列数：自动 / 4 / 5 / 6」，只在 ≥1100px 生效（`.grid.density-N`），进 URL（`?cols=5`）。
- **详情上下条**：点开卡片时把当前列表传给弹窗，`1 / 48` + ‹ › 按钮 + 键盘 ← →；
  翻页不会关闭弹窗，也不会重置滚动位置。
- **筛选一变就清列表**：早期版本换筛选时旧卡片会继续留在屏幕上（只是变半透明），
  这时点开的卡片带的是**上一套筛选的列表**，翻「下一条」就会翻出不该出现的条目。
  现在 `filterSig`（搜索词/排序/做种/体积/时间/封面/隐藏已下载/隐藏已浏览/源/分类/标签）一变就
  `setItems([])`，屏幕立刻换成 12 张骨架屏，列表与筛选永远同源。
- **翻到底自动续页**：在弹窗里翻到已加载的最后一条时，`onNext` 会先 `loadMore()` 再等两帧
  （`requestAnimationFrame` 两次，否则读到的还是旧 `itemsRef`）取新列表继续，
  不会停在「48 / 48」逼用户先关弹窗滚页面。

### 7.45 手机上为什么从三列改成两列（以及一列大图）

- **问题**：`auto-fill minmax(184px,1fr)` 在 768 宽的平板上会算出 3 列，卡片只有 230px；
  更宽的手机（430–640）也会挤到 3 列。封面本身就是 600×404 的宽图，列一多高度只剩 100 出头。
- **改法**：`≤900px` 直接 `repeat(2, minmax(0,1fr))`，`≤380px` 一列；`列数` 在手机上只给
  「自动 / 1 列（大封面）/ 2 列」，4/5/6 只在 ≥1100px 出现。选择会写进 URL（`?cols=1`）。
- **顺手修的真 bug**：瀑布流的行跨度公式原来写死「行高 6px + 间距 14px = 20px」，
  但手机断点的 gap 是 10px，算出来的 span 少一行 → 下一张封面直接盖住「详情/下载」那一行。
  现在 `fit()` 实时读 `getComputedStyle(grid).rowGap` 再算 `ceil((height+gap)/(6+gap))`。
- **手势**：详情弹窗里左右滑动（水平位移 >60px、且明显大于垂直位移、700ms 内）翻上/下一条，
  和键盘 ← → 走同一套 `onPrev/onNext`；灯箱打开时不拦截，避免抢图片翻页。
- **开发实例不再喊「同步已停摆」**：`SUK_WORKERS=0` 时顶栏显示「开发模式 · 不抓取」，
  不再常驻一条黄色横幅占掉手机上三分之一屏。

### 7.46 详情弹窗的「上一条 / 下一条」为什么原来会跳

- **现象**：在详情里点「下一条」，按钮会跟着内容上下移动，得重新找位置再点。
- **原因**：弹窗高度是内容撑开的（`max-height` 只封顶），而顶部标题会随番号换行成 1–3 行，
  于是整个 `.detail` 的起点在变；短条目弹窗 599px、长条目 920px，按钮自然跟着跑。
- **改法**：详情弹窗换成「固定外框」——`.modal-fixed` 固定 `height: min(88vh, 940px)`
  （手机上 `calc(100dvh - 20px)`），标题 `-webkit-line-clamp: 2` + `min-height` 恒定两行、
  副标题单行省略，内容区 `.modal-body` 自己滚，`上一条/下一条` 那行 `position: sticky; top: 0`
  贴在标题下沿。翻页时再 `scrollTo({top: 0})`，从新条目顶部开始看。
- **实测**：1440×1000 连翻 5 条，`nav.y` 恒为 **142**、弹窗恒为 `(40, 880)`；
  内容区滚 319px 后导航仍吸在 142；手机 390×844 连翻 3 条 `nav.y` 恒为 **112**、弹窗 `(10, 824)`。
- 只对详情弹窗启用（`<Modal fixed>`），版本对比、规则编辑那些按内容自适应高度的弹窗不受影响。

### 7.47 「已下载」改成按番号记账：一张台账、三处写、一处读

以前「下过没有」是拿 `download_log`（按 infohash）反推番号，种子被清理、换版本、任务被删都会漂。
现在单独一张台账，只记番号：

```sql
CREATE TABLE downloaded_codes (
  code_key TEXT PRIMARY KEY,     -- SIRO5715 / FC2PPV5004007
  code TEXT, infohash TEXT, title TEXT,
  status TEXT, blocked INTEGER DEFAULT 1,
  times INTEGER DEFAULT 1, first_at INTEGER, last_at INTEGER, finished_at INTEGER, note TEXT
);
CREATE TABLE ingest_skips (      -- 每轮抓取跳过了谁，可审计
  code_key TEXT, code TEXT, title TEXT, infohash TEXT,
  source_id INTEGER, source_name TEXT, seen_at INTEGER,
  UNIQUE(code_key, infohash)
);
```

写入点只有三处（失败不记）：

| 时机 | 调用 |
| --- | --- |
| 首页 / 详情点下载、规则自动下载、收养手动任务、下载完成、任务被删 | `repo.record_code_for(...)` → `record_code(...)`（`times+1`、`blocked=1`） |
| 抓取时命中台账 | `repo.record_skip(...)`（只审计，不写种子） |
| 手动加入 / 解除 | `POST /api/downloaded-codes`、`DELETE /api/downloaded-codes/{code_key}`（`blocked=0`，行还在） |

抓取阶段就跳过，连详情页都不请求——JavDB 一轮 18 页有 100+ 个详情请求，省下的是分钟级时间：

```python
blocked = repo.code_blocked_set()          # 一轮只查一次
items = await sites.fetch(kind, source, skip_codes=blocked)
```

- 非 JavDB 源在 `upsert_items` 前过滤，日志变成 `feed Real Life: 72 items, 15 new, 3 skipped`；
- 迁移时按 `download_log JOIN torrents` 回填一次（本地 57 行、远端 238 行），之后完全由上面三处维护；
- CSV 导出（`/api/downloaded-codes/export`）就是用户要的「专门文档」，只读，不参与判定；
- 设置页「已下载番号」可以搜索、手动拉黑、单个解除、全部解除、导出，并显示最近 10 条跳过记录。

实测：本地 `POST /api/refresh` 6 分 13 秒，Real Life 源 `60 items, 60 new, 15 skipped`；
远端重启后 `Real Life - Videos: 70 items, 0 new, 5 skipped`、`Real Life: 72 items, 15 new, 3 skipped`。
测试 238 条（新增台账累加/解除/迁移回填/无番号不走台账/JavDB 列表阶段跳过）。

## 8. 测试

```bash
.venv/bin/python -m pytest backend/tests -q
# 353 passed + 16 前端单测 —— 路由层（ASGITransport，分页/排序/筛选/番号搜索/404/设置白名单与钳制）、
#              RSS 解析/单位换算/磁力编码/pubDate 无时区按 UTC、登录 204/401/Fails.、
#              2.11 参数切换、add 的 JSON 与 409 语义、子路径部署、URL 归一化、封面 SSRF 拦截、
#              worker 心跳与崩溃自愈、番号抽取（日期式带厂牌、画质词不误判）、
#              发送前判重（同 hash / 同一份文件已在下载）、
#              规则匹配与配额、通知去重/通道失败不抛/完成判定/完成后仍算已下载/移除后仍算下载过/同番号版本也算下过/收养手动任务、
#              已下载番号台账（累加/解除保留行/迁移回填/无番号不入账/JavDB 列表阶段跳过）、
#              站点视图的时间口径（发售日取 site_codes.release_at / 位次只写 site_codes 不污染 nyaa 行）、
#              同一份文件的识别（体积桶/无番号退回 infohash/upsert 写 payload_key/版本按 payload 分组/封面从兄弟行硬链接/译文只在标题字面相同时复用）、
#              重复番号总览接口、
#              图集链接抽取/两跳/坏图隔离/空描述/关闭开关、磁盘统计覆盖库+封面、
#              列表页解析（含 base32 infohash）/回溯到目标条数/目标为 0 不发请求、
#              同 host 双并发但起跑仍间隔、worker 数钳制、图集两跳间隔上限、
#              备份往返（tar 内含库/密钥/封面）、保留策略、坏备份拒绝、
#              多站点适配器（Knaben JSON / apibay JSON / 通用 RSS 的 base32 磁力与体积解析）、
#              代理池选路/冷却/拉黑（白名单、LRU 槽位、撞 403 换节点、全黑回退、ext 外部代理）、
#              内核配置生成（槽位端口/订阅转义/体检目标与间隔/密钥只生成一次）、
#              节点测活（读内核体检成绩分活/慢/死、没测过的不算死、全灭护栏不写库、手动拉黑与解封、force 触发重测）、
#              非 Sukebei 源不排封面队列、源类型校验与推荐源目录、
#              JavDB 全局 Cookie 优先于源上旧副本 / 列表页 0 条必须报错 / 番号站不参与按发售日清理、
#              JavDB 剧照抽取（a.tile-item 原图）/ 有剧照但无描述也能建图集、
#              JavDB 详情页串行抓取（并发 1）/ 单轮详情数上限 / 番号站独立刷新间隔 /
#              分类 RSS 地址构造/反解/重建、分类条数统计、按分类筛选、父分类前缀匹配、
#              首页空分类一键建源（幂等）、换过滤档复用同一条源、
#              请求计时头与状态码分桶、慢请求日志、慢查询计数、
#              账号登录/默认账号/关闭鉴权/错 5 次锁定/改密后旧会话失效/伪造签名 401/固定口令仍可用、
#              qBittorrent API key（跳过登录、Bearer 头、密钥失效提示）、封面多图取最大、
#              翻译：上游协议解析 / 429 映射 / 批量按字符预算分组 / 429 不消耗重试次数并回队 / 主通道挂了切备用通道并进冷却 /
#              三通道全挂报错带明细 / MyMemory 额度用尽识别 / 译名缓存按源标题失效 /
#              中文标题可被搜索（LIKE 与 FTS trigram 两条路）/ lang=zh 过滤 / FTS 表含 title_zh
```

---

## 8.5 界面截图

| | |
| --- | --- |
| ![种子库](docs/screenshots/feed.png) | ![详情](docs/screenshots/detail.png) |
| 种子库：卡片常显体积/做种/时间 + 遮罩 | 详情：文件清单、简介、磁力复制 |
| ![窄屏](docs/screenshots/feed-tablet.png) | ![下载任务](docs/screenshots/downloads.png) |
| 窄屏（768px）：两列，封面占半屏宽，信息不截断 | 下载任务：3 秒轮询实时状态 |
| ![一键下载](docs/screenshots/one-click.png) | ![设置](docs/screenshots/settings.png) |
| 一键下载：点完立即回执并标记「已添加」 | 设置：真实探测 qBittorrent 版本与剩余空间 |
| ![自动下载](docs/screenshots/rules.png) | ![同番号版本](docs/screenshots/versions.png) |
| 自动下载：规则开关、配额与逐条命中记录 | 同番号版本：点 `×N` 角标按体积挑版本（示例数据） |
| ![任务限速](docs/screenshots/downloads-limit.png) | ![qBittorrent 设置](docs/screenshots/settings-qbit.png) |
| 任务行内的限速与「只下视频」；限速生效后速度被压在 1 MB/s | 只下视频开关、广告视频阈值、最大同时下载数、全局限速 |
| ![登录页](docs/screenshots/login.png) | ![账号安全](docs/screenshots/account.png) |
| 登录页：用户名 + 密码，默认 admin / adminadmin | 账号安全：改用户名/密码，改完旧会话立即失效 |
| ![数据维护](docs/screenshots/maintenance.png) | ![订阅源](docs/screenshots/sources.png) |
| 数据维护：保留期清理 + 占用统计 + 预览/立即清理 | 多订阅源：每条独立开关、默认分类与「上次抓取」回执 |
| ![JAV 源](docs/screenshots/jav-source.png) | ![多站点](docs/screenshots/sources-multisite.png) |
| ![最近24小时](docs/screenshots/fresh-24h.png) | ![JavDB 源](docs/screenshots/javdb.png) |
| 最近 24 小时：一天 800 条新种 | JavDB 番号站：24 条全部带官方封面与磁力 |
| ![封面上的评分角标](docs/screenshots/rating-cards.png) | ![详情里的评分](docs/screenshots/rating-detail.png) |
| 按「评分最高」排序：封面右下角 `★ 5.0 23`（金色 = 4.4 分以上） | 详情弹窗的「评分」一行：5.0 分、23 人评价；没抓到时是「现在取分」按钮 |
| ![手机上的评分角标](docs/screenshots/rating-cards-mobile.png) | ![评分设置面板](docs/screenshots/rating-panel.png) |
| 手机上 `★ 5.0 23` 压在番号角标上方，两行都不糊 | 评分面板：覆盖度、补抓节奏、每日预算、待抓番号与最高分 |
| ![重复番号](docs/screenshots/duplicates-panel.png) | ![版本分组](docs/screenshots/payload-versions.png) |
| 重复番号：527 个番号有多个版本 | 版本弹窗：同尺寸的并成一组 |
| ![JavDB 视图（站点收成下拉）](docs/screenshots/feed-javdb-compact.png) | ![设置页目录](docs/screenshots/settings-nav.png) |
| ![手机上的 JavDB 视图](docs/screenshots/feed-javdb-compact-mobile.png) | ![版本分组](docs/screenshots/payload-versions.png) |
| JavDB 源卡片：站点位次、发售日与磁力 | 重复番号：527 个番号有多个版本，392 行其实是同一份文件 |
| ![版本分组](docs/screenshots/payload-versions.png) | |
| 版本弹窗：同尺寸的并成一组，`同尺寸 ×3` 一点就展开 | |
| ![代理池面板](docs/screenshots/proxy-pool.png) | ![代理槽位](docs/screenshots/proxy-slots.png) |
| 代理池：订阅、内核状态、槽位表与四个动作按钮 | 测出口后每个槽位各自的出口 IP 与耗时 |
| ![节点测活](docs/screenshots/proxy-sweep.png) | |
| 节点测活：不通或超过 3000 ms 的节点直接进拉黑名单，可单个「解封」 | |
| ![JavDB 200 条](docs/screenshots/javdb-200.png) | |
| ![真实做种数](docs/screenshots/javdb-seeds.png) | |
| ![JavDB 分面](docs/screenshots/javdb-facets.png) | ![JavDB 标签筛选](docs/screenshots/javdb-tag.png) |
| 首页切到 JavDB 源：有碼/無碼 + 标签 chip 条 | 点 `#巨乳`：149 条，URL 带 `tag=` |
| ![JavDB 账号](docs/screenshots/javdb-account.png) | ![JavDB 源更新](docs/screenshots/javdb-updates.png) |
| 设置页的 JavDB 账号面板：填账号密码，服务端自己过验证码 | 修好 Cookie/保留策略后：有码源 338 条，分面只显示当前源统计 |
| ![发售日](docs/screenshots/javdb-dates.png) | ![JavDB 剧照](docs/screenshots/detail-samples.png) |
| 预购条目显示「13 天后发售」，不再一律「刚刚」 | 详情页先直接显示 JavDB 剧照，同时在后台转存到本地 |
| ![同番号提醒](docs/screenshots/card-sibling.png) | ![JavDB 封禁](docs/screenshots/javdb-banned.png) |
| 同番号下过：琥珀色角标 + 「仍要下载」+ 发送前确认 | 账号被 ban 后设置页直接提示，24 小时内不再自动登录 |
| ![JavDB 站点最新](docs/screenshots/javdb-site-rank.png) | ![JavDB 分类](docs/screenshots/javdb-category.png) |
| ![列表按番号折叠](docs/screenshots/feed-dedupe.png)

### 7.53 JavDB「最新」里为什么混着 2010 年的老片

**不是抓错，也不是排序坏了**：JavDB 的 `/censored` 第一页按「最近更新」排，不是按发售日。
一部 2010 年的片只要有人补种、补中字、出无码破解，就会被重新顶到第一页最前面。
我们为了对齐官网顺序（7.49/7.51）把站点位次原样搬了过来，于是老片也跟着排到了前面。

实测（2026-11-18，远端「JavDB · 有码新片」）：

| 口径 | 数字 |
| --- | --- |
| 源内总数 | 1738 |
| 站点第一页 60 条里发售超过 2 年 | **26 条**（2010/2011/2014/2015/2018…） |
| 前 200 条按发售年份 | 2026 年 144、2025 年 5、2024 年 6、2023 年 6、2022 年 7、2021 及更早 26 |
| 只看 2025 年及以后 | 682（**61% 是 2024 年及以前的老片**） |

**两种避免方式**（都已上线，镜像 `2026-11-19b`）：

1. **看的时候过滤**：工具栏「全部年份」→ `2025 年后`，对应 `GET /api/feed?min_year=2025`，
   按 `published_at` 过滤，和站点顺序、番号折叠都不冲突；
2. **抓的时候不收**：设置 → 番号站只收这年后的片（`feed.javdb_min_year`，默认 0 = 不限）。
   设了年份后 `_fetch_javdb` 在**列表阶段**就丢掉老片——连详情页都不请求，
   单轮能省下几十次请求；单个源想例外就在源参数里写 `"min_year": 2022`，优先级高于全局。

```python
# backend/app/sites_javdb.py::_fetch_javdb
year = _year_of(date_text)          # 2026-10-06 / 10/07/2026 都认
if min_year and year and year < min_year:
    continue                        # 位次已经记过，不影响站点顺序
```

注意两点：老片被过滤**不影响位次回写**（站点顺序照旧），也不会动已经入库的历史条目——
想清掉存量得单独删，或者用工具栏的年份筛选先把它们藏起来。

![按发售年份过滤 JavDB](docs/screenshots/javdb-year-filter.png)

### 7.54 JavDB 分类里冒出 nyaa 的种子：按「源」判重，而不是按番号

**症状**：在「JavDB · 有码新片」里能看到 `+++ [FHD] SMKD-015 …` 这种标题——`+++` 是 nyaa 上传者的前缀，
点开做种数、体积也都是 nyaa 那条的数据。

**不是个例**：远端实测（2026-11-18）`site_codes` 里 JavDB 有码源记了 676 个番号，
其中 **187 个番号根本没有 JavDB 自己的种子行**；当时源里显示的 1738 条中，**82 个番号是靠 nyaa 的行撑着的**。

**根因是两件事叠在一起**：

1. `sites._fetch_javdb` 用 `has_code(code)` 做全局判重——只要这个番号在库里（哪怕来自 nyaa），
   就跳过详情页。于是 JavDB 明明有这条片，我们从来没抓过它的磁力，`torrents` 里只有 nyaa 那一行。
2. `repo.list_torrents` 的站点视图当时写的是 `t.source_id = ? OR sc.code_key IS NOT NULL`——
   番号出现在 JavDB 列表里就算「属于 JavDB 源」，于是把 nyaa 那一行原样显示在 JavDB 分类下，
   标题、上传者前缀、做种数全是 nyaa 的。

**改法**：

1. `repo.has_code_in_source(code, source_id)`：只认「本源已有」，nyaa 有不算；`_fetch_javdb` 的
   `has_code` 回调换成它（`feed.refresh_source` 按源的 id 传）。这样 JavDB 列出来的番号，
   只要本源还没抓过，就会正常进详情页，把真正的 JavDB 种子写进库。
2. 站点视图改成 `t.source_id = ?`：JavDB 分类只显示 JavDB 抓到的种子；
   `site_codes` 仍然负责位次、分类和排序，只是不再负责「借别人的行来撑门面」。

**实测（2026-11-18，远端）**：

| 项目 | 改前 | 改后 |
| --- | --- | --- |
| JavDB 有码源列表条数 | 1738 | 1616（先掉，再随抓取回升） |
| 源内 `title LIKE '+++%'` 的行 | 有 | **0** |
| 本源有种子行的番号 | 1656 | 1616 → 逐轮补 |
| 刷新一轮（6 页） | — | 33 条候选 / 21 条新入库 / 145 秒 |

`SMKD-015` 现在源里看到的是 JavDB 详情页抓来的那条（`SMKD-015 完全昏眠-4名- …`），
nyaa 的 4 条仍在 nyaa 源里，互不串味。

**取舍**：改后 JavDB 源会先少掉一百多条「只有 nyaa 行」的旧番号——它们在 nyaa 分类与「全部」里都还在，
只是不再冒充 JavDB 的条目；等这些番号重新出现在站点前几页时，本源会自动补上。

![JavDB 源只显示本源种子](docs/screenshots/javdb-source-pure.png)

 | |
| 排序切「站点最新」：与 JavDB 首页同序，卡片显示「更新 12 分钟前」 | JavDB 源下的详情：分类显示「有碼」，不再是 nyaa 的 Real Life - Videos |
| ![JavDB 393 条](docs/screenshots/javdb-expanded.png) | |
| 去掉标签门槛后：JavDB 393 条，首屏 48 张全带封面 | 源卡片：范围 + 登录 Cookie（解锁无码/FC2） |
| Knaben「痴女」源：91/100 有封面，多数是 DMM 官方封面 | 推荐站点源：Knaben / TPB / TokyoTosho 一键添加 |
| ![广告视频过滤](docs/screenshots/settings-adfilter.png) | ![通知](docs/screenshots/notify.png) |
| 广告视频过滤：勾选 + 阈值，和「只下视频」同一处开关 | 通知：Webhook / Telegram / Bark 三通道 + 一键测试 |
| ![详情图集](docs/screenshots/detail-gallery.png) | ![图集灯箱](docs/screenshots/lightbox.png) |
| ![磁盘占用](docs/screenshots/disk-usage.png) | ![同步停摆提示](docs/screenshots/stale-banner.png) |
| ![已添加标识](docs/screenshots/card-added.png) | ![三种下载状态](docs/screenshots/badge-states.png) |
| ![同番号也亮标](docs/screenshots/badge-sibling.png) | ![抓取数量设置](docs/screenshots/settings-sources.png) |
| 后台同步停摆时顶部的黄色横幅与「立即同步」 | |
| ![分类条](docs/screenshots/category-chips.png) | ![空分类](docs/screenshots/category-empty.png) |
| 分类条：全部 + 9 个站点分类，带条数；右侧「抓取过滤」+「抓一轮」 | 没数据的分类：点一下就直接去抓，也可以再点按钮重试 |
| ![源卡片](docs/screenshots/source-card.png) | ![视图过滤](docs/screenshots/filter-trusted.png) |
| 源卡片：站点分类 / 过滤档位下拉，改完自动重写 RSS 地址 | 切到 Trusted only：本地视图筛选，323 条，不重新抓取 |
| ![封面重抓](docs/screenshots/settings-maintenance.png) | ![API 密钥](docs/screenshots/settings-qbit-key.png) |
| 数据维护：重抓封面 / 预览 / 立即清理 | qBittorrent：填了 API 密钥就跳过登录，探测结果会显示认证方式 |
| 订阅源卡片：站点分类 / 过滤档位是下拉，改完自动重写 RSS 地址 | |
| ![分类向导](docs/screenshots/source-wizard.png) | |
| 加订阅源：分类 / 过滤 / 关键词自动拼 RSS 地址 | |
| ![手机端](docs/screenshots/mobile.png) | ![手机一列](docs/screenshots/mobile-1col.png) |
| 手机端（390×844）：默认两列、底部四个 tab、顶栏压到 62px | 「列数：1」：封面按原比例铺满 358px，详情/下载都在首屏 |
| ![手机筛选](docs/screenshots/mobile-filters.png) | ![手机详情](docs/screenshots/detail-mobile.png) |
| 筛选抽屉：两列控件 + 列数/标题切换，展开后不挤压卡片 | 手机详情：满屏弹窗，`3 / 48` 与左右按钮位置固定 |
| ![子路径部署](docs/screenshots/subpath.png) | |
| 反代到 `/suk/` 子路径：`<base href>` 自动注入，48 张卡片 0 个 4xx | |
| ![远程部署](docs/screenshots/remote-deploy.png) | |
| ![标题翻译](docs/screenshots/translate-feed.png) | ![翻译设置](docs/screenshots/translate-panel.png) |
| ![隐藏已下载](docs/screenshots/feed-hidden.png) | ![四列布局](docs/screenshots/feed-density.png) |
| ![已下载番号台账](docs/screenshots/downloaded-codes.png) | 已下载番号：搜索 / 手动拉黑 / 解除 / 导出 CSV / 最近跳过记录 |
| 隐藏已下载（含同番号）后的列表 | 手动切到 4 列：瀑布流按原图比例排列 |
| ![详情上下条](docs/screenshots/detail-next-filter.png) | ![详情固定导航](docs/screenshots/detail-nav-fixed.png) |
| 体积 ≥5GB 筛选下的详情：`4 / 48`，上下条只在这一套筛选结果里走，翻到底会自动续页 | 固定外框：内容滚到一半，「上一条/下一条」仍吸在标题下沿 |
| ![等高网格](docs/screenshots/feed-uniform.png) | ![已读至此](docs/screenshots/read-upto.png) |
| 封面统一 2:3 裁切、卡片等高：6 列齐平，一屏扫完 | 已读至此：点一下把上面的连封面一起清掉 |
| ![JavDB 站点分类](docs/screenshots/javdb-site-views.png) | |
| 站点切换条：最新 / 榜单 / 标签页共 8 个入口，未建的推荐源以「＋ 今日新种」出现 | |
| ![发售日与种子发布时间](docs/screenshots/timestamp-detail.png) | ![nyaa 视图的上传时间](docs/screenshots/timestamp-nyaa.png) |
| 详情：`发售 2026-11-10`（站点日期）+ `种子发布 2026-11-09 22:44`（nyaa 上传）分开写 | nyaa 视图恢复成上传时间 `1 天前`，不再被 JavDB 的「更新 刚刚」污染 |
| ![版面整理](docs/screenshots/feed-polish.png) | ![手机版面](docs/screenshots/feed-polish-mobile.png) |
| 游标翻页 + 版面整理：工具栏统一胶囊、卡片四段式、空封面压到 16:10 | 手机 390：两列、筛选收进「筛选」按钮 |
| ![详情页双语标题](docs/screenshots/translate-detail.png) | |
| 线上实例 `https://suk.example.com`：Docker Hub 镜像 + OpenResty 反代 + Let's Encrypt | |

---

### 7.55 滚动时同一条又冒出来：OFFSET 翻页 + 下载立刻消失

> 当前口径（2026-12-27）：游标已升级为 v4，格式 `["v4", sha1(排序/筛选/模式签名), k1,k2,rowid,anchor]`；签名包含 `time_v=4`、排序/来源/折叠模式、时间与下载/历史筛选、`work_prop`/`work_prop_mode`、关注修订、qB 快照等。`days` 锚点冻结在游标内；`source_order` 与单个 JavDB 来源显式 `added` 另绑定持久 `sources.rank_sample_version`（每次完整采样同事务递增，同秒换位也失效）；签名不匹配或旧游标返回 400 `cursor_invalid`，前端从第一页重载。前端对 `cursor_invalid` 会丢弃旧游标自动重载首屏：成功换新游标、失败保留旧列表并阻断旧续页直到同查询首屏成功、同一查询连续失效停止自动重试；普通同查询刷新失败保留原有效游标；A→B→A 查询往返阻断与晚到旧响应丢弃按当前前端测试记录。历史冻结联合浏览器验收已覆盖同秒换位版本 2→3、真实 400 `cursor_invalid`、同查询首屏恢复与提示（真实本地 API + 合成数据；联合脚本禁用自动触底，改用「加载更多」按钮）。冻结之后前端诊断补修最终 **285 passed** + 构建通过；后端补修（JavDB 无效列表盒、单源来源身份隔离、单源分页查询重复扫描）本次定向回归 **176 passed**（本地；不并入历史冻结 1000/284/41；移除两个持久化 UDF 表达式索引，保留普通 `source_id` 索引与批次范围/计数裁剪；旧式不注册新 UDF 的 SQLite 连接已在本地合成迁移副本写入 `source_items`/`site_codes`，非上一版正式镜像、非生产）；历史冻结 284/41 不含本次补修。下面的 SQL 与排序键是早期实现示意，现行实现见 `repo_list.list_torrents`。

**症状**：种子库往下滚，刚看过的卡片又出现一遍；点过下载的那几张（带绿色「已添加」）
过一会儿又在下面重复一遍。同时，刚点完下载，卡片立刻从列表里消失，页面高度骤降、滚动位置乱跳。

**原因**：两件事叠在一起。

1. 列表用 `LIMIT ? OFFSET ?` 翻页。后台每小时抓一次，抓到新种子就插到最前面——
   偏移量整体往下错一位，第 2 页的末尾就成了第 3 页的开头。实测分页途中插 5 条新种子，
   第 3 页与第 2 页重叠 **5 条**（删 3 条则只漏不重，所以平时看着像"随机重复"）。
2. 「已下载」是按番号实时过滤的：点下载 → 台账里多一行 → 下一次请求列表就少一条。
   集合变小同样会让后面的页错位，而且用户还没看完就把卡片抽走，体验很差。

**改法**：

- **游标翻页**（`backend/app/repo.py::list_torrents(..., cursor=...)`）。把排序用的列显式选出来，
  翻页时按「上一页最后一条」做字典序比较，不再用偏移量：

  ```sql
  SELECT t.*, {k1} AS _k1, {k2} AS _k2, t.rowid AS _rid FROM torrents t ...
  -- 下一页：WHERE (x._k1 < ?) OR (x._k1 = ? AND x._k2 < ?) OR (x._k1 = ? AND x._k2 = ? AND x._rid < ?)
  ```

  排序键跟着 `sort` 变（`date` → `published_at, rowid`；`seeders` → `seeders, published_at, rowid`；
  站点视图 → `COALESCE(rank_at…), COALESCE(rank…), rowid`），方向也照抄（升/降混排时逐级展开）。
  接口回 `next_cursor`，前端 `loadMore` 只认这个串，`next_cursor` 为空就是到底了。
- **已下载延迟隐藏**：请求带上 `hide_before`（打开这一页的时间戳），服务端只隐藏
  `last_at < hide_before` 的番号——这次浏览里刚点的下载继续显示（带绿色徽标），
  **下次刷新页面**才消失。默认不带参数时仍然全隐藏，API 行为不变。
- 每 60 秒的静默刷新（`mergeTop`）只把第一页并到顶部、按 infohash 去重，不动游标链。

**顺带的版面整理**（用户反馈「显示很杂乱」）：

- 工具栏里的复选框原来吃的是设置页 `.check` 样式（带 12px 下外边距），把整行撑歪；
  现在统一成 34px 高的胶囊，统计文字浮到最右，不再独占一行；
- 卡片压成四段：封面 → 标题（固定两行）→ 体积/做种 → 时间 + 按钮，中间加一条细分隔线；
- 原文标题默认收起，鼠标悬停卡片才显示，标题区不再两行中文 + 一行日文堆在一起；
- 没封面时占位块从 3:4 压到 16:10，整屏密度均匀；`Trusted` 徽标只在有封面时显示。

**实测**：

| 场景 | 改前 | 改后 |
| --- | --- | --- |
| API 分页途中插 5 条新种子 | 第 3 页重复 5 条 | 重复 **0** |
| 浏览器滚动 7 页（中途插 3 条） | 会重复 | 336 条、唯一 336、重复 **0** |
| 刚下载的番号（本次浏览） | 立刻消失 | 继续显示，刷新后隐藏 |

截图：`docs/screenshots/feed-polish.png`（桌面 1440）、`docs/screenshots/feed-polish-mobile.png`（手机 390）。

## 9. 常见问题

- **测试连接 403 / 401**：qBittorrent 开了「Host header validation」时，地址必须与它监听的一致（`127.0.0.1` 与 `localhost` 视为不同来源的 Host）。用 IP 直连最稳。
- **加种成功但列表没有**：`savepath` 在 qBittorrent 机器上不存在时会被拒绝；先用「测试连接」看剩余空间是否正常返回。
- **封面一直是占位图**：看 `/api/health` 的 `pending_cover`；若一直不减，检查该图站是否 403/需要 Referer（程序已带 UA 与来源页 Referer）。
- **RSS 403**：站点在 Cloudflare 后面，偶发风控。程序单源轮询、10 分钟一次，一般不会触发；被拦时 `feed_state.last_error` 会记录原因。
- **时间显示不对（比如刚发布却显示 9 小时前）**：先看 `GET /api/health` 的 `timezone` 是否为 `Asia/Shanghai`、`server_time_local` 是否带 `+08:00`；再看接口/DTO 的 `time_kind`、`time_precision`、`time_source`、`time_raw`、`time_conflict`、`time_date/time_tz` 与 `time_is_proxy`，不要只看旧 `published_at`。来源时区：JavDB/JavBus 的日精度按 `Asia/Shanghai`，RSS/Sukebei 按 `UTC`；JavBus `shareDate` 只是 `source_published_at`，不是种子级 `torrent_posted_at`。老库若 `published_at` 仍被 `-0000` 旧逻辑写偏，才用 `.venv/bin/python scripts/fix_published_tz.py`（幂等，带 `--dry-run`）修旧列；它不替代新的时间证据字段，新抓数据也不应再靠它修。
- **页面一直是旧数据**：三层都要看。① 后端 `GET /api/health` → `worker.feed.alive` 必须是 `true`、`tick_age` 小于 120 秒；② `feed.last_ok` 与当前时间差超过 2.5×间隔时，页面顶部会出现黄色横幅并给出「立即同步」；③ 前端每 60 秒静默重拉列表，切回标签页/窗口获得焦点时也会立刻拉一次。后台循环本身由 `_supervise()` 守护，异常退出会 5 秒后自动重启并写 `data/logs/suk.log`。

### 7.59 卡片上的时间是哪个时间：nyaa 的上传时刻 vs JavDB 的发售日

> 当前口径（2026-12-27）：以下表格保留早期问题背景；现行实现已拆分为 `published_at`（旧兼容）、`torrent_posted_at`、`source_published_at`、`release_date/site_release_at`、`first_seen` 与时间证据列。JavDB 详情行内带时区/日期的绝对时间可作为 `source_published`（支持 `day/minute/second`），JavBus `shareDate` 是来源分享时间（Asia/Shanghai，仅 `source_published_at`）；冲突或未知不显示为可信发布时间，详见 `ARCHITECTURE.md` 与 `THREE-SOURCE-INTEGRATION-REVIEW.md`。

「这张卡的时间对不对」得先分清楚它在显示哪一个时间，来源不同，语义完全不同：

| 来源 | 站点给什么 | 现行落库口径 | 卡片/详情显示 |
| --- | --- | --- | --- |
| nyaa / Sukebei | RFC822 上传时刻（`Fri, 20 Nov 2026 13:30:30 -0000`） | 可信 `source_published`：`torrent_posted_at/source_published_at` 写上传秒；`-0000` 按 UTC | `4 天前`，tooltip 给发布时间/精度/来源 |
| JavDB 列表 | 只有日期（`2026-11-19`） | 发售日写 `site_codes.release_at`（Asia/Shanghai 日精度），不是发布时间 | 站点视图显示位次采样时间 `更新 …` 与发售日 |
| JavDB 详情 | 行内可能带绝对时间；无时区的钟点时间不采信 | 带偏移/`Z` 或纯日期才进入 `source_published`（day/minute/second）；否则保留条目但时间未知/回退首次发现代理 | 按 `time_kind/time_precision/time_source/time_is_proxy` 展示，不把发售日当发布时间 |
| JavBus API | `shareDate` + 独立作品 `date` | `shareDate` 写 `source_published_at`（Asia/Shanghai，day/minute/second），不写 `torrent_posted_at`；`date` 写来源作用域发售日 | 分享时间与发售日分开；全局视图显式种子发布时间优先 |

先验证「nyaa 的时间到底对不对」，用 `email.utils` 那套解析（**别用
`parsedate_to_datetime(...).timestamp()`**——`-0000` 会返回 naive datetime，
`.timestamp()` 按本机时区解释，凭空差出 8 小时，我第一次就是这么误判成
「DB 全部 +28800 秒」的）：

```python
int(email.utils.mktime_tz(email.utils.parsedate_tz(pub_date)))
```

用它跟库里逐条比：源 1（`?c=2_2&f=2`）60/60、源 2（`?c=2_0&f=0`）60/60，
**差 0 秒**。`sites._rfc822_to_ts()` 与 `feed.parse_rss()` 走的
`dt.replace(tzinfo=timezone.utc).timestamp()` 对 `-0000` 恰好是对的
（naive 值本来就是 UTC 墙钟）。

JavDB 那边「第一页全是未来日期」也不是 bug：`/tags?c10=1` 第一页实测是
`DAL-013 2026-12-17`、`SDAM-185 / START-667 / SDNM-568 2026-12-16`，
第二页才是 `2026-12-02`——**站点自己按发售日倒序排，预约发售的排在前面**。
照抄站点日期，才叫「符合源站发布时间」。

真正错的是下面两处，都是**同一个番号在 nyaa 与 JavDB 各有一份数据**时串味：

1. **发行日用了 nyaa 的上传时刻**：番号常常先在 nyaa 入库（`torrents` 里只有
   一行、`source_id` 是 nyaa），JavDB 源视图显示的其实是这一行。实测
   `SDAM-185` 卡片 tooltip 写「发行 2026-11-17 04:34」，而站点写 `2026-12-16`。
2. **nyaa 的卡片冒出「更新 刚刚」**：`repo.touch_site_ranks()` 记位次时顺手
   `UPDATE torrents SET site_rank / site_rank_at`，把 JavDB 的位次和抓取时间
   写到了 nyaa 那些行上，`sort=added` 的排序也跟着被污染。

改法（位次/发售日按「源」隔离，不再写回种子行）：

- `site_codes` 加一列 `release_at`（幂等迁移 `migration.site_release_at` 从
  已有 JavDB 行按 `code_key` 回填）。列表页解析时 `collect()` 的 `ranks` 从
  `(code, rank)` 变成 `(code, rank, release_at)`，`_date_ts_or_none()` 解析不出
  就返回 `None`（不再拿「现在」冒充发售日）。
- `touch_site_ranks()` **只写 `site_codes`**，删掉对 `torrents` 的 UPDATE；
  `list_torrents()` 在站点视图里用 `_sc_rank / _sc_rank_at / site_release_at`
  覆盖行上的值——同一个种子在 nyaa 视图仍是自己的上传时间，在 JavDB 视图才是
  「站点第 N 位 · 更新 <抓取时间> · 发行 <发售日>」。
- 迁移 `migration.clean_nyaa_site_rank` 把非番号站行上残留的
  `site_rank / site_rank_at` 清空（远端 0 行残留后，nyaa 视图恢复成
  `1 天前` / `2 天前` 这种上传时间）。
- 前端：`format.dateOnly()` 只显示到日（发售日本来就只有日期，别补
  `00:00:00`）；卡片 tooltip 在两者差超过一天时同时写
  「发行 <发售日> · 种子发布 <上传时刻>」，详情弹窗对应「发售」+「种子发布」两行。

实测（远端 2026-11-20 22:16 抓取后）：

| 位置 | 改前 | 改后 |
| --- | --- | --- |
| JavDB 卡片 tooltip | `更新 刚刚 · 发行 2026-11-17 04:34` | `站点第 3 位 · 更新 2026-11-20 22:16:02 · 收录 2026-11-20 19:24:18 · 发行 2026-11-19 · 种子发布 2026-11-20 19:23:24` |
| 详情弹窗 | `发布 2026-11-17 04:34` | `发售 2026-11-10` + `种子发布 2026-11-09 22:44:44` |
| nyaa 视图卡片 | `更新 刚刚`（串了 JavDB 的位次） | `1 天前` / `2 天前`（上传时间） |
| `sort=added`（nyaa 视图） | 被 JavDB 位次顶到前面 | 按自己的收录时间排 |

![详情弹窗里的发售与种子发布](docs/screenshots/timestamp-detail.png)
![nyaa 视图恢复成上传时间](docs/screenshots/timestamp-nyaa.png)

顺带记一个运维细节：`site_codes` 里 2224 行有 1771 行补上了 `release_at`，
剩下的是「当前列表页已经翻不到」的旧番号——卡片会退回显示收录时间，
等它们重新出现在站点前几页时自动补上。

### 7.58 封面排版改成等高网格：2:3 裁切，一行一行对齐

之前是瀑布流：封面按图片原始比例显示（`cover_w / cover_h` 内联写进 style），
卡片高度从 380px 到 620px 不等，同一行里高低错落，扫读时眼睛要一直重新找对齐线。
实测一屏 6 列能同时出现 5 种封面高度。

改法（三处，都很小）：

1. **封面固定 2:3 裁切**：删掉卡片上的内联 `aspectRatio`，容器统一 `aspect-ratio: 2/3`，
   图片 `object-fit: cover; object-position: center top`——海报绝大多数本来就是 2:3，
   不裁不糊；横版截图（外站缩略图合集）从上往下裁，保留标题那一带。
2. **卡片等高**：`.grid` 去掉 `grid-auto-rows: 6px`，`.card` 从 `align-self: start` 改
   `stretch + height: 100%`，同时把卡片里「会变高的东西」全部定死——标题两行
   （`min-height: 36px`）、副标题一行（`.title-src{min-height:1.45em}`，没译文也占位）、
   统计一行、时间一行、按钮一行。
3. **删掉瀑布流的 span 计算**：`TorrentCard` 里那段 `ResizeObserver` + `grid-row-end`
   已经没用了，留着只会让高度被二次改写。

为什么保留「瀑布流」以外的排版不变：卡片宽度还是 `minmax(220px, 1fr)`，
列数还是「自动 / 1~6 列」，只是行内高度统一，视觉密度不变。

实测（本地 3606 条，1440×1000）：

| 指标 | 改前 | 改后 |
| --- | --- | --- |
| 卡片尺寸 | 220×380 ~ 220×620 不定 | **220×479 全部一致** |
| 封面高度 | 跟着原图比例 | **327（220×2/3）** |
| 行起始 y | 每张不同 | **230 / 722 / 1214…**（差 492 = 479 + 14 gap） |
| 手机 390 | 174×可变 | **174×427 全部一致**，封面 258 |

![等高网格](docs/screenshots/feed-uniform.png)

代价：横版缩略图会被裁掉上下多余部分（上面那张第二行能看出来）。
换来的是整页对齐、一屏能扫完 6 列，翻页时视线不用重新定位。

### 7.57 「已读至此」：一张卡划一条线，上面的连封面一起清掉

种子库是「从上往下」看的：最上面永远是最新抓到的。看到一半想记住进度，
每次都要滚到同一处很烦，所以每张卡的「详情」旁边加了一颗「已读至此」：

- 点它 = 这一张**和它上面的全部**都算看过了；
- 列表里这些卡立刻消失，`torrents.viewed_at` 批量写掉；
- 本地封面（`data/covers/<infohash>.webp`）一起删掉，磁盘立刻回收；
- 顺手把「隐藏已浏览」勾上，下次打开这一页就不用再滚过同一批。

```http
POST /api/feed/read-upto
{"hashes": ["<infohash>", "..."], "purge_covers": true}

{"ok": true, "viewed": 5, "purged": 5, "freed_bytes": 325632}
```

几个实现上的选择：

1. **传 infohash 列表，不传「第几条」**。列表可能被折叠过（同番号只留一条）、
   被筛过（只看有封面 / ≥5GB），前端第 5 张在服务端根本不是第 5 行。
   一次最多 2000 个，一屏几百条完全够。
2. **只写 `viewed_at IS NULL` 的行**。SQLite 的 `rowcount` 会把「值没变」的行也算进去，
   不加这个条件，重复点同一张会一直报「已读 5 条」，看起来像没生效。
3. **删封面只认 infohash 重新拼路径**。数据库里 `cover_path` 存的是文件名，
   更早的版本存过绝对路径（搬库时会误删原库），所以这里不信库里的字符串，
   统一用 `data/covers/<infohash>.webp`，顺便挡掉 `../` 这类脏数据。
4. **删完把 `cover_status` 设成 `none`**，否则前端还会去请求一个 404 的图；
   想找回来在「设置 → 数据维护 → 重抓封面」点一下就会重新排队（`reset_covers` 认 `none`）。

实测（本地，只看有封面的 3616 条）：点第 5 张的「已读至此」→ 列表 3616 → **3588**
（5 条是新标的，另外 28 条是之前点开过详情、一直在「隐藏已浏览」里等着被隐藏的），
封面删掉 5 张 / 338 KB；刷新页面仍是 3588，0 个 console error。

![已读至此](docs/screenshots/read-upto.png)

### 7.56 JavDB 的榜单和标签页：六条链接各自能抓到什么

JavDB 除了「最新」，还有榜单和标签页。这些页面跟 `/censored` 用的是同一套结构
（`div.movie-list a.box` → `div.video-title strong` / `div.meta` / `div.tags span`），
所以不用写新解析器，只是列表路径不同。实测（带登录 Cookie，2026-11-19）：

| 链接 | 每页 | 分页 | 要登录 | 首三条 | 详情页磁力 |
| --- | --- | --- | --- | --- | --- |
| `/rankings/playback?p=daily&t=high_score` | **60** | **无** | 否 | `ABF-399` `HMN-915` `DLDSS-583` | 5 / 4 条 |
| `/rankings/movies?t=censored` | **60** | **无** | 否 | `HMN-915` `DLDSS-583` `ABF-399` | 4 条 |
| `/tags?c10=1` | 40 | 有，pager 到 8 | **是** | `SDAM-185` `START-667` `SDNM-568` | 1 条 |
| `/tags?c10=1&page=2` | 40 | 同上 | 是 | `SDDE-772` `SDMF-055` `START-661` | 1 条 |
| `/tags/uncensored?c10=1` | 40 | 有，到 7 | 是 | `111826_01` `111826_100` | 1 条 |
| `/tags/western?c10=1` | 40 | 有 | 是 | `Blackedraw.2026.11.17` | 2 条 |
| `/tags/fc2?c10=1` | 40 | 有 | 是 | `FC2-5009781` `FC2-5010247` | 1 条 |

几个必须知道的差异：

1. **榜单没有分页**。`/rankings/...&page=2` 返回的 60 条跟第一页完全一样（同序同番号），
   所以推荐源里 `pages` 必须写 `1`——写 3 就是把同一批请求打三遍。
2. **标签页要登录**。匿名打开四个 `/tags*` 都是 32,905 字节的登录页、`boxes 0`；
   榜单匿名可抓。`c10=1` 是「有磁力可播」的筛选，所以标签页里的条目一定有磁力。
3. **标签页第一页多是「预约发售」**（2026-12-16 这种将来日期），第二页起才是当天的。
   不是抓错，站点就是这么排的。
4. **番号格式各不相同**：无码 `111826_01` → `111826-01`、FC2 `FC2-5009781` → `FC25009781`
   都能归一；欧美 `Blackedraw.2026.11.17` 没有番号，`parse_code` 返回空，
   只能按 infohash 去重（同一部片的不同版本不会折叠成一张卡）。

接入方式（后端不用改抓取逻辑，`params.path` 本来就支持任意列表路径）：

```jsonc
// 榜单：60 条封顶、不分页
{"scope": "ranking", "path": "/rankings/playback?p=daily&t=high_score", "pages": 1, "max_details": 60}
// 标签页：40 条一页，翻两页
{"scope": "censored", "path": "/tags?c10=1", "pages": 2, "max_details": 40}
```

- `scope` 决定分类标签：`censored/uncensored/western/fc2` 走原来的有碼/無碼/歐美/FC2，
  榜单混着各分类，新加了一个 `ranking` → 「榜單」；
- `PRESETS` 里补了 6 条推荐源（榜单 2 + 标签 4），`POST /api/sources/presets/{key}` 一键建源，
  同名已存在就原样返回（幂等）；
- 前端：源条里所有 JavDB 源收成一个 `JavDB` 入口，下面多一条「站点」切换条
  （有码新片 / 无码 / 每日高分 / 分类榜 / 有码标签 / 无码标签 / 欧美标签 / FC2 标签），
  还没建的推荐源以虚线「＋ 今日新种」出现，点一下就建好并切过去。

**数据模型跟着改了**：一个种子会同时出现在「最新」「榜单」「标签页」里，
`torrents.source_id` 只记「第一个见到它的源」，所以新增多对多映射

```sql
CREATE TABLE source_items (
    source_id INTEGER NOT NULL,
    infohash  TEXT NOT NULL,
    first_at  INTEGER,
    PRIMARY KEY (source_id, infohash)
);
```

首页按源筛选改成 `EXISTS(SELECT 1 FROM source_items si WHERE si.infohash=t.infohash AND si.source_id=?)`，
源条上的条数也走这张表。没有它的话，标签页里跟「有码新片」重合的 34 条根本不会显示
（它们属于先入库的那个源）。

分类口径同步修正：分面统计里的「同番号只留一条」原来是在全库挑做种最多的，
会挑到 nyaa 的那条、把本源的番号整条挤掉——46 条的源，分类 chip 只写 17。
现在限制在「本源抓到的行」里挑，chip 46 = 列表 46。

实测（本地，10 个源）：

| 源 | 条数 | 分类 |
| --- | --- | --- |
| JavDB · 每日高分 | 56 | 榜單 |
| JavDB · 分类榜 | 58 | 榜單 |
| JavDB · 有码标签 | 46 | 有碼 |
| JavDB · 无码标签 | 40 | 無碼 |
| JavDB · 欧美标签 | 40 | 歐美 |
| JavDB · FC2 标签 | 40 | FC2 |

两个只有实际抓下来才会暴露的坑：

5. **FC2 的两种番号写法要落到同一个 key**。站点 FC2 页写 `FC2-5009781`，
   nyaa 上同一部片写 `FC2-PPV-5009781`。原先 `parse_code` 只认带 PPV 的，
   前者抽不出番号 → `code_key` 为空 → 站点写进 `site_codes` 的位次/分类挂不上去，
   详情里分类退回 nyaa 的「Real Life - Videos」，同一部片在首页还会算成两条。
   现在两种写法都归一成 `FC2<数字>`（`normalize_query` 同步），老库由
   `migration.fc2_key_v1` 把三张表的旧 key 一起改写。
6. **分类 chip 的条数要和列表同口径**。分面统计一开始没排除「已下载」，远端
   FC2 源 chip 写 40、点进去只有 34（差的 6 条在台账里 blocked）。现在两处都带
   `NOT EXISTS(downloaded_codes ... blocked=1)`。

远端实测（2026-11-19，`?sort=added`，默认隐藏已下载）：

| 源 | 条数 | 分类 | 首条 |
| --- | --- | --- | --- |
| JavDB · 每日高分 | 42 | 榜單 | `DLDSS-583` |
| JavDB · 分类榜 | 38 | 榜單 | `DLDSS-583` |
| JavDB · 有码标签 | 40 | 有碼 | `SDAM-185` |
| JavDB · 无码标签 | 40 | 無碼 | `111826_01` |
| JavDB · 欧美标签 | 40 | 歐美 | `Blackedraw.2026.11.17` |
| JavDB · FC2 标签 | 34 | FC2 | `FC2-5009781` |

![JavDB 站点分类切换](docs/screenshots/javdb-site-views.png)

### 7.48 JavDB 的「最新」不是发行日期：为什么要按收录时间排

现象：JavDB 源的卡片看起来总不是站点首页最新那批，反而排着一些「发行日期很近」的条目。

实测站点：`https://javdb.com/censored` 第一页 40 条里，发行日期从 **2013-08-08** 到 **2026-11-18** 混在一起
（`RCT-520` 2013、`MIAA-354` 2020、`START-658` 2026）。这个列表是「最近被加了磁力/中字的条目」，
不是「最近发售的条目」。我们原来把列表里的发行日期写进 `published_at`，首页默认又按 `published_at` 排序，
于是刚收录的老片被排到几页之后，页面上看到的是少数「预约发售、日期在未来」的条目。

改法三条：

1. **收录时间 `first_seen`**：`torrents` 表本来就有这一列（入库时写 `now`，更新不动它）。
   新增排序 `sort=added`：`ORDER BY COALESCE(first_seen, published_at) DESC, rowid ASC`。
   `rowid ASC` 是为了保留站点列表顺序——同一次抓取里先入库的正是列表里更靠前的那条。
2. **切到番号站自动用「最近收录」**：点源 chip 或直接打开 `?src=5`，只要当前排序是「最新发布」就切成 `sort=added`，
   并在 URL 里写下来；之后手动改回「最新发布」不会被反复覆盖（每个源只自动切一次）。
   卡片时间也从「发行 x 年前」变成「收录 x 分钟前」，tooltip 里同时给收录与发行两个时间。
3. **「最近 N 天」跟着改**：`days` 过滤对 `nyaa` 源仍用 `published_at`，对番号站用 `first_seen`，
   否则刚收录的老片会被「最近 24 小时」直接筛掉。SQL 用 `CASE WHEN kind='nyaa' THEN published_at ELSE first_seen END`。

顺带把 JavDB 的刷新节奏默认从 **3 小时** 收紧到 **1 小时**（`feed.javdb_interval_sec`，下限 1800 秒）。
实测一次 6 页刷新（候选 240 条、几乎全部已入库）耗时 **67 秒**，一小时一次不会给站点造成压力；
新增条目会随下一轮自动出现在首页最前面。

实测（远端 `suk.example.com`）：`GET /api/feed?source_id=5&sort=added&limit=6` 返回
`MIAA-354 / IPZZ-353 / MIAA-181 / BBI-160 / DLDSS-029 / ABP-361`，与站点第一页顺序完全一致；
卡片显示「收录 42 分钟前」。

> 只按 `first_seen` 排还不够：站点会把老条目重新顶到第一页，7.49 又补了「位次 + 站点视图」。

### 7.49 「站点最新」要对齐官网顺序：记位次，而不是只记第一次见到的时间

7.48 上线后还有一半不对：`SQTE-735` 我们 **8 小时前**就收录了，站点现在把它放在第一页第一条，
按 `first_seen` 排它仍然沉在后面。原因是 JavDB 的列表是「最近被更新（加磁力 / 补中字）」，
老条目会**被重新顶上来**；而我们对已经入过库的番号在列表阶段直接 `continue`，位次根本没记。

改法（镜像 `2026-11-17g`）：

1. `torrents` 加两列 `site_rank` / `site_rank_at`：位次（0 = 第一页第一条）与这一轮抓取的快照时间。
2. `sites._fetch_javdb` 给每个 box 编号，**被 `has_code` / `skip_codes` 跳过的条目也回写位次**，
   通过 `rank_cb(pairs, at)` 一次性批量 `UPDATE`；新条目把 `site_rank` 带进 `upsert_items`。
   位次和条目共用同一个快照时间——否则新插入的行会因为 upsert 晚几十秒而排到整批前面（踩过）。
3. 排序 `sort=added` 改成 `COALESCE(site_rank_at, first_seen, published_at) DESC, COALESCE(site_rank, 1e6) ASC`。
4. **站点视图 `site_codes`**：按 `(code_key, source_id)` 记「这个番号在这个源的列表里第几位」，
   用来排序和显示位次。（最初这里还兼着「把别的源先收录的同番号也拉进来」，
   结果 JavDB 分类里冒出 nyaa 的种子，7.54 已经改成只显示本源种子。）
5. 卡片时间在 JavDB 源显示「更新 x 分钟前」（`site_rank_at`），tooltip 里给「站点第 N 位 · 更新 · 收录 · 发行」。

实测（2026-11-16 21:00，远端）：站点 `/censored` 第一页 40 条与
`GET /api/feed?source_id=5&sort=added&limit=40&include_downloaded=1` **40/40 完全同序**；
默认（隐藏已下载）覆盖 35/40，缺的 5 条都在台账里。源内条目 1359 → **1349**（同番号只留一条）。

### 7.50 JavDB 源里的「分类」为什么变成 Real Life - Videos

7.49 的站点视图把「番号先被 nyaa 收录」的条目也纳进了 JavDB 源，但详情里的分类读的还是
`torrents.category_id`——那是 nyaa 入库时写的 `2_2 / Real Life - Videos`，于是 JavDB 源下点开
`FTBD-080` 会显示「分类：Real Life - Videos」，明显串味。

改法：

1. `site_codes` 加 `category_id` / `category_name`：抓 JavDB 列表时按来源的 `params.scope`
   写入「有碼 / 無碼」；`repo.touch_site_ranks()` 没拿到分类时会自己查一次来源的 scope 兜底。
2. 启动时 `repo.sync_site_categories()` 补齐老行（`site_codes` 里没分类的、以及源名下混进
   `2_2` 的种子），所以升级后不用手动刷。
3. `list_torrents` 在站点视图里用 `COALESCE(sc.category_id, t.category_id)`，分类筛选也走同一口径；
   `facet_counts(source_id)` 改成按站点视图统计——原来那句 `JOIN sources ON s.id = t.source_id`
   会把别人的条目按 nyaa 过滤掉，chip 上写 754、点进去却有 805 条。
4. 卡片与详情里的「分类」跟着一起正过来；「全部」视图仍是种子自己来源的分类，不动。

实测（2026-11-16 21:40）：本地有码源 807 条全部 `有碼`（升级前 5 条是 `2_2`）；
远端有码源 1413 条全部 `有碼`（升级前 14 条混着 `2_2 / Real Life - Videos`），无码源 66 条 `無碼`；
分面 chip 与列表条数一致；`?q=FTBD-080` 在「全部」里仍显示 nyaa 的 `Real Life - Videos`。

### 7.51 「站点最新」前几条对不上：新条目只记了入库时间

7.49 上线后顺序基本对齐了，但过一轮刷新就会出现「前 3~4 条不是官网前 3~4 条」：
`MEYD-589` 明明是站点第 1 位，却排在 `GTJ-179`（第 3 位）后面。

原因在两种时间混排：

| 条目类型 | 位次写在哪 | 快照时间 |
| --- | --- | --- |
| 已知番号（`has_code` 命中） | `site_codes` | 本轮刷新时间 |
| 本轮新条目 | `torrents.site_rank` | 入库时间（= 本轮，但 `upsert` 晚几十秒） |

排序用的是 `COALESCE(sc.site_rank_at, t.site_rank_at, ...) DESC, 位次 ASC`，
于是「这一轮被跳过的那批」时间更新，整体压在新条目上面——首页第一屏变成了
「上次刷新见过的先出现」，而不是站点顺序。

改法：`_fetch_javdb` 的 `collect()` 对**每个 box** 都 `ranks.append((code, rank))`，
不再只给 `has_code` / `skip_codes` 命中的条目记位次；新条目既进位次表（同一快照时间），
也照常走详情页拿磁力。

实测（2026-11-17 12:30，远端）：

- `?source_id=5&sort=added&limit=40&include_downloaded=1` 与 `javdb.com/censored` 第一页
  **40/40 完全同序**（`CEAD-772, CJOD-590, REBD-1081, MOOC-031, GANA-3491, …`），位次 `0..9` 连续；
- `site_codes` 单次快照 241 行，位次 `0..239` 无空洞（此前是 239 行 + 1 个洞）；
- 前端第一屏跟着对齐（截图见下），被隐藏的 `CEAD-772` 是台账里 `status=removed, blocked=1` 的已下载条目，
  勾「显示已下载」就回来——顺序本身没错。

![JavDB 站点最新顺序](docs/screenshots/javdb-newest-order.png)

> **当前口径（2026-12-27）**：7.48/7.49/7.51 是历史演进记录，现行实现已调整：
> - 单个 JavDB 来源未显式排序时前端默认 `source_order`；`source_order` 只在当前 JavDB 来源视图有效，最新完整样本行（`site_rank_current=1`）优先按位次，历史留榜行排后，其他视图回退 `date`。`source_order` 与单个 JavDB 来源显式 `added` 的游标签名绑定持久 `sources.rank_sample_version`（每次完整采样同事务递增，同秒换位也失效），新完整采样后旧游标返回 400 `cursor_invalid`。
> - `sort=added` 不再用站点 rank：非 JavDB 单源用本源 `source_items.first_at`，混合/全局用 `torrents.first_seen`（同值按 infohash 稳定）；单个 JavDB 源显式 `added` 保留旧 `sort_added`/`site_rank` 兼容分支。
> - 列表页明确空页是合法结束，未知/骨架占位才失败；首屏空页提交 0 条快照并升 `rank_sample_version`、清旧 current 但保留历史 rank/rank_at，骨架/未知结构保留原快照与版本。同轮多页重复番号保留首次位次；off-list 补抓不刷新历史 `site_rank_at`，也不排到当前样本之前。新库与旧库迁移 `site_rank_current` 默认均为 0；启动不变量只把缺少真实 rank/有效采样时间的 current 行清 0，上一迭代可信行保留；API 仅在 rank 非空且 `site_rank_at>0` 时承认位次证据，仅发售日/无证据返回 `site_rank_current=false`、`site_rank_state="none"`；来源视图暴露 `site_rank_current`（bool）与 `site_rank_state`（`current`/`historical`/`none`）。
> - 前端按当前契约只在来源视图按 `site_rank_state` 显示「当前采样/历史位次」；旧响应缺状态字段但有 rank 时显示「采样状态未记录」，不推断为当前；混合视图不显示位次；卡片使用已提交 `resultSourceView`，切来源未返回前旧卡保持旧视图口径。历史冻结联合验收已覆盖：后端 1000 passed、前端 284 passed + 构建、迁移 7/7、浏览器 41 项（真实本地 API + 合成数据；自动触底脚本禁用，改用「加载更多」按钮）。冻结之后前端诊断补修最终 **285 passed** + 构建通过；后端补修（JavDB 无效列表盒、单源来源身份隔离、单源分页查询重复扫描）本次定向回归 **176 passed**（本地；不并入历史冻结 1000/284/41；移除两个持久化 UDF 表达式索引，保留普通 `source_id` 索引与批次范围/计数裁剪；旧式不注册新 UDF 的 SQLite 连接已在本地合成迁移副本写入 `source_items`/`site_codes`，非上一版正式镜像、非生产），历史冻结 1000/284/41 不含本次补修。JavBus 写读规范番号、旧横线键兼容、同源证据回填不借全局番号见 `ARCHITECTURE.md` 第 37 节与 `THREE-SOURCE-INTEGRATION-REVIEW.md`。

### 7.52 翻几页又回到上一页：同一个番号的多个版本各占一张卡

**症状**：种子库翻到第 3、4 页时，看到的还是刚才那一批片——标题几乎一样，只是体积/清晰度不同。
用户的原话是「翻了几页后，之前那一页会重复出现」。

**原因**：一个番号在库里往往有 4~6 条种子（4K、中字、720p，nyaa 和 JavDB 各收一遍），
而列表是按「种子」逐条翻的。同一部片的几个版本在排序里相差 30~45 个位置，
正好落进相邻两页，看上去就是「上一页又回来了」。实测全部视图前 288 条里只有 273 个不同番号：

```
FC2PPV5007618 [84,134]  QRDA217 [96,127,139]  NGHJ083 [97,128,140]
NGHJ082 [98,141]        NAMH081 [99,142]      MXGS1455 [100,143]
```

**改法**（`backend/app/repo.py::list_torrents`）：

```sql
-- 折叠在外层做，分区键是番号；没有番号的按 infohash 各算一条
ROW_NUMBER() OVER (
    PARTITION BY COALESCE(t.code_key, 'h:' || t.infohash)
    ORDER BY t.seeders DESC, t.size_bytes DESC, t.rowid ASC) AS _rn
...
WHERE x._rn = 1
```

- 做种最多的那条胜出，卡片上的「×N」和详情的「版本」还在，想看全部就勾工具栏的**所有版本**（`?allver=1`）；
- **折叠必须在过滤之后**：先 `WHERE` 再取 `_rn = 1`，否则「≥5GB」这类条件会把整部片一起筛掉
  （做种最多的那条恰好是大体积、但被别的条件挡掉时尤其明显）；
- 总数同步改口径（`COUNT(*)` 里按 `COALESCE(code_key, 'h:'||infohash)` 分组），比再跑一遍窗口函数快十几倍；
- 排序都补了 `rowid` 兜底（`published_at DESC, rowid DESC` 等），同秒入库的条目翻页时不会来回跳；
- 新增索引 `idx_torrents_code_rank ON torrents(code_key, seeders DESC, size_bytes DESC)`。

**顺带修掉的串味**：同一个 infohash 可能被 nyaa 和 JavDB 同时收录，JavDB 的详情会把
`category_name` 改成「有碼/無碼」，于是一个 nyaa 源里冒出 3 条「無碼」。现在 `upsert_items`
只在「同一个源」或「原分类为空」时才写分类，`sync_site_categories()` 启动时再把历史脏数据纠回来。

**实测**（镜像 `2026-11-19a`）：

| 视图 | 改前 | 改后 | 连续翻页重复 |
| --- | --- | --- | --- |
| 本地全部 | 5274 | **4196** | 8 页 384 条，重复 0 |
| 远端全部 | 9337 | **6955** | 6 页 288 条，重复 0 |
| 本地 JavDB 有码 | 823 | 823 | 折叠本来就在站点视图里 |

各源分类抽查（远端，每源前 200 条）：

| 源 | 分类分布 | 结论 |
| --- | --- | --- |
| Real Life - Videos | `Real Life - Videos ×200` | 修复前有 3 条「無碼」 |
| Real Life | `Real Life - Videos ×200` | 正常 |
| JavDB · 有码新片 | `有碼 ×200` | 正常（只显示本源种子，分类走 `site_codes`） |
| JavDB · 无码 | `無碼 ×122` | 正常 |

抓取及时性：四个源 `last_run` 都在 34 分钟内、`last_error` 全空；`Real Life - Videos`
最新一条是 13:32（nyaa RSS 本身就是这个时间，站点没有再发新种），不是抓取落后。

![列表按番号折叠](docs/screenshots/feed-dedupe.png)


### 7.60 同一个文件被发了三遍：体积桶、payload_key、封面硬链接

「一个番号一个种子」是理想情况。真实数据里，同一个番号既可能有 4K / 1080p / 中字几个
**真不同**的版本，也可能被两个站把**同一个文件**各发一遍——后者番号一样、体积只差几十 MB，
封面、简介、译文全都重复抓一遍，版本弹窗里还列成一堆看起来不同的选项。

本地库实测：5521 行种子里 `527 个番号有 2–8 行`（共 1693 行），其中 **392 行**与同番号的
别的行体积差不到 1%，就是同一份文件。

**怎么判断「同一份文件」**（`backend/app/numbering.py`）：

```python
PAYLOAD_MIN_BUCKET = 64 * 1024 * 1024   # 小体积按 64MB 分桶，不然 700MB 会跟 760MB 混
PAYLOAD_TOLERANCE  = 0.01               # 大体积按 1% 分桶

def payload_bucket(size):
    width = max(PAYLOAD_MIN_BUCKET, int(size * PAYLOAD_TOLERANCE))
    return size // width

def payload_key(code_key, infohash, size):
    return f"{code_key or 'h:' + infohash}:{payload_bucket(size)}"
```

番号 + 桶号都相同才算同一份。用「桶」而不是「差值比较」是因为它能在 SQL 里直接 JOIN、
能建索引，也不用两两比较（`O(n²)` 会随库变大爆炸）。12GB 的 4K 版本和 5GB 的 1080p
落在不同的桶，不会被误合并。

落地：

- `torrents` 加列 `payload_key` + 索引 `idx_torrents_payload`；迁移 `migration.payload_key_v1`
  一次性回填（本地 5521 行 → distinct 5129，即 345 组 737 行有兄弟）。
- 抓取入库时写 `payload_key`（`repo.upsert_items`），老行由迁移补齐。
- **版本弹窗按 payload 分组**：一组只显示一行（做种最多、其次体积最大的那条），
  其余收进 `同尺寸 ×N`（其它来源），点开才展开。实测 `PRED-906` 8 条种子 → 5 份文件，
  展开 7 行、收起 5 行、再点回 7 行。
- **封面不重复抓**：`covers.process()` 第一步先问「同 payload 的兄弟行有没有现成封面」，
  有就直接用（`covers._copy_from_sibling`）。优先 `os.link`（硬链接，磁盘上只有一份数据块，
  但 `/covers/<infohash>.webp` 的 URL 全部照旧、前端一行不用改），跨文件系统才退回真复制。
- **译文只在标题字面完全相同时才复用**（`payload_sibling_translation` 要求 `title_src_hash` 相同）。
  这里别抱期望：392 个同尺寸兄弟里标题逐字相同只有 **13** 条，真正能省下翻译的只有 **5** 条——
  标题不同就不能抄，抄过去等于把别人的描述安到这一条上。
- 历史数据：`scripts/dedupe_payload.py`（默认只看，`--apply` 才动文件）把同组封面合成硬链接。
  本地实测 345 组、392 个兄弟、建成 **343** 个硬链接、回收 **17.6 MB**（封面平均 54KB，
  省的主要是重复抓取和重复文件，不是几百 MB 的盘）。

接口与界面：

- `GET /api/duplicates/codes?limit=&q=` → `{summary:{codes,rows,payloads,same_file_rows}, items:[…]}`；
  `same_file_rows = rows - payloads`，就是「同尺寸重复」的行数。
- 设置页新增「重复番号」面板：一句话总览 + 前 8 个番号（几条种子 / 几份文件 / 总体积 / 最多做种）。

**顺手修的一个交互 bug**：封面图是 `position:absolute; z-index:1`，而右下角的番号角标
`.cover-code`、左上角的清晰度角标 `.cover-res` 都没有 `z-index`——被图片盖住了，
鼠标点上去命中的是 `<img>`，`×N` 角标根本点不开。两个角标都补 `z-index:2` 后恢复正常。

**这一批的工程底座**（同一批做完，与去重无关但都属于「项目架构」）：

- 仓库从「没有版本控制」变成 git：首个提交 `5ce42d5`、tag `v2026.11.20d`（对应线上那版镜像），
  以后每批一个 tag，回滚有据可依。
- `scripts/ci.sh`：一条命令跑 pytest + `tsc --noEmit`（`--fast`）或再加 `npm run build`，
  免得「改了后端忘了前端类型」。
- 备份从「手工跑脚本」变成定时：`backup_loop` 每 30 分钟看一次，距上次超过 `db.backup_hours`
  就调 `backup.run()` 并保留 `db.backup_keep` 份；`GET/POST /api/backup`、
  `POST /api/backup/verify` 可以在页面上看列表、立刻备份、校验归档（`verify` 只接受备份目录里的文件名）。
- 删掉 `t_fts` 这张空表（代码早就不用了，只剩 `torrents_fts` 在提供服务）。

截图：`docs/screenshots/payload-versions.png`（版本分组）、`docs/screenshots/duplicates-panel.png`（重复番号面板）。

### 7.61 点了「下载」之后才发现它已经在下载了：发送前的两道判重

同一个番号有 5 条种子（见 7.60），用户在列表里换个来源再点一次「下载」，qBittorrent
不会报错——它只是老老实实把同一份数据再下一遍。历史上 `download_log` 里就有 8 个
infohash 被记了 2–5 次（共 26 行，全是 `removed`），盘和带宽都白花过一遍。

修法是在**发给 qBittorrent 之前**先问两句（`backend/app/api/downloads.py::_find_duplicate`）：

1. **这颗种子是不是已经在任务列表里**——`client.info()` 拉一次现有任务，按 `hash` 比对
   （不区分大小写）。命中就返回「已在 qBittorrent 任务列表里」。
2. **同一份文件是不是已经在下载**——用 7.60 的 `payload_key` 找兄弟行
   （`repo.payload_siblings`），兄弟的 infohash 在任务列表里就返回
   「同一份文件已在下载列表（<番号>，体积几乎一样）」。

命中时**不调用 `add`**，但仍然记一笔账：`repo.log_download(..., status="exists")` +
`repo.record_code_for(..., status="exists")`——用户确实要过这个番号，只是这次没重复下。
接口返回 `{ok:true, already:true, reason, duplicate_of}`，前端 `App.tsx` 直接把这个 `reason`
当 toast 文案（原来是笼统的「已在 qBittorrent 中：<番号>」，现在能说清是撞了哪一条）。

`client.info()` 抛 `QbitError` 时**不拦**（qBittorrent 暂时连不上就照常提交，让下游去报错），
否则一次网络抖动会让用户明明能下却下不了。

测试：`backend/tests/test_downloads_dedupe.py` 三条（同 hash 拦截、同 payload 兄弟拦截且
`duplicate_of` 指向兄弟、无命中时正常 `add` 一次），`FakeQbit` 只实现 `info/ensure_category/add`，
用 `monkeypatch.setattr(downloads, "shared_client", lambda: fake)` 换掉真客户端。

### 7.62 首屏被筛选条顶下去：站点收成下拉、设置页加目录

用 Playwright 量出来的两个具体毛病（1440×1000 / 390×844）：

| 视图 | 改前首卡 y | 改后 | 手机（390×844）改前 → 改后 |
| --- | --- | --- | --- |
| 全部源 | 230 | 230 | 196 → 196 |
| JavDB 某站点 | **324** | **290** | **290（占屏高 34%）→ 256（30%）** |

原因是 JavDB 视图有三条横向 chip 条：**源 / 站点 / 分类**。其中「站点」那 8 个
（最新、每日高分、分类榜、有码标签、无码标签、欧美标签、FC2 标签…）纯粹是「源」的细分，
单占一行不划算。

- 把「站点」收成「源」条尾部的 `<select>`（`frontend/src/components/FeedPage.tsx` 的
  `.site-select`）：选项还是那 8 个站点 + 各自条数，未订阅的放在 `还没订阅` 分组里，
  选中即 `pickSource(id)`；选未订阅项（值形如 `new:javdb_daily`）则触发 `addJdPreset`，
  与默认预设卡片走同一条路。手机上用 `order:-1` 把它提到「源」标签后面，
  否则横向滚动条里要划两屏才够得到。
- 设置页 11 个面板、`scrollHeight 12076px`、没有任何页内导航——想改「通知」得滚一万像素。
  加了 `SettingsNav`（`frontend/src/settings/nav.tsx`）：挂载后扫一遍 `section.panel`，
  取每个面板的 `h2/h3` 当目录项，粘在顶栏下面（`top:56px`），点击
  `scrollIntoView({behavior:"smooth"})`；滚动时把「最后一个 `top <= 200` 的面板」标为当前项
  （阈值取 200 而不是 120：目录本身 46px 高，判定线太靠上会导致刚跳过去高亮还停在上一个）。
  面板加 `scroll-margin-top:112px`，跳过去标题不会被目录压住。实测点「重复番号」落位
  `panelTop 112`、`navTop 56`、高亮正确。

截图：`docs/screenshots/feed-javdb-compact.png`（桌面）、`feed-javdb-compact-mobile.png`（手机）、
`settings-nav.png`（设置页目录）。

### 7.63 把 2000 行的文件拆开：设置页 / 筛选参数 / 重复查询

这一轮没有加功能，只是把「改一个地方要翻三个文件」的结构理顺。四个动作，每个都用
`tsc` + 305 条后端测试卡住行为：

**① 设置页 2259 行 → 170 行**（`frontend/src/components/SettingsPage.tsx`）
原来 11 个面板全是同一文件里的函数组件，想改「通知」要在一屏 2000 行里找。现在：

| 面板 | 文件 | 行数 |
| --- | --- | --- |
| 磁盘占用 | `settings/panels/DiskPanel.tsx` | 73 |
| qBittorrent | `settings/panels/QbitPanel.tsx` | 239 |
| 数据维护 | `settings/panels/MaintenancePanel.tsx` | 135 |
| 订阅源 | `settings/panels/SourcesPanel.tsx` | 737 |
| 已下载番号 | `settings/panels/DownloadedCodesPanel.tsx` | 186 |
| 重复番号 | `settings/panels/DuplicatesPanel.tsx` | 77 |
| JavDB 账号 | `settings/panels/JavdbPanel.tsx` | 126 |
| 标题翻译 | `settings/panels/TranslatePanel.tsx` | 205 |
| 账号安全 | `settings/panels/SecurityPanel.tsx` | 116 |
| 界面 | `settings/panels/UiPanel.tsx` | 43 |
| 通知 | `settings/panels/NotifyPanel.tsx` | 108 |
| 分节目录 | `settings/nav.tsx` | 46 |
| 共享类型/纯函数 | `settings/types.ts` | 124 |

`SettingsPage.tsx` 只留表单状态、`save()` 与拼装顺序。props 全部显式传（`form`/`set`/`toast`），
没有引入 context。`probe`/`testing` 跟着 qBittorrent 面板走，`notifyProbe` 跟着通知面板走——
状态搬到真正用它的人身上，父组件不再替它们保管。

搬运时做了两道校验：字符串字面量的多重集对比（除了被类型替换掉的 `"ok"|"err"|"info"` 与
搬走的 `"../format"` import，一条文案都没少）、非空代码行多重集对比（缺的只有 import、
类型声明、函数签名行——**零条正文/JSX 行丢失**）。拆分后设置页在浏览器里仍是 11 个
`section.panel`、`scrollHeight 12076`、目录跳转正常、0 console error。

**② 筛选参数只翻译一次**（`frontend/src/feedQuery.ts`）
以前「加一个筛选」要改三处：`FeedState` 的类型与默认值、`FeedPage` 里手写的
`api.feed({...})` 参数、URL 读写的字段列表。漏一处就是「勾了没生效」或「刷新后筛选没了」。
现在 `FeedPage` 用一个 `useMemo` 把 16 个 `useState` 收成一个 `FeedState` 对象：

- 接口参数：`feedQueryFrom(filters, {page, limit, cursor, hideBefore})`
- URL / localStorage：`writeFeedState(filters)`
- 浏览器后退：`feedStateToInputs(readFeedState())` 摊回各受控组件

实测（Playwright 抓请求）：勾「只看有封面」→ `cover=yes`；点「無碼」→ `category=uncensored`；
「站点」下拉换到欧美 → `source_id=11`；点标签 → `tag=高清`；URL 同步成
`?viewed=0&sort=added&src=11&tag=高清&showdl=1`；刷新后筛选还在；0 console error。

**③ `repo.py` 里的重复查询搬到 `repo_payload.py`**
`duplicate_codes` / `duplicate_summary` / `versions` / `payload_key_of` /
`payload_sibling_cover` / `payload_sibling_translation` / `payload_siblings` 七条查询都围绕
`payload_key` 一个概念，与「写种子、抓封面」是两件事。搬走后 `repo.py` 从 1330 行降到
1100 行上下，`repo_payload.py` 130 行。`repo.py` 顶部再导出一次同名函数，
所以 `api/feed.py`、`covers.py`、`translate_worker.py` 和测试里的 `repo.versions(...)`
一行都不用改（305 条测试全部照原样通过）。

**④ 后来补上的（2026-11-24a 的 B 批）**：剩下的两处大文件也拆了。

| 文件 | 拆之前 | 拆之后 | 搬到哪 |
| --- | --- | --- | --- |
| `repo.py` | 1467 行 | 1156 行 | `repo_list.py`（353 行）：`list_torrents` 一个函数 330 行 |
| `sites.py` | 877 行 | 394 行 | `sites_javdb.py`（506 行）+ `sites_util.py`（30 行） |

`list_torrents` 慢查询的计时留在 `repo.py` 的包装层——计数器是模块级变量，`metrics.py`
和 `test_observability` 都直接读 `repo.SLOW_QUERIES`，跟着函数搬走会变成另一个变量，
指标就永远是 0 了。这种「看起来只是搬家、其实有个跨模块引用」的地方，靠测试兜。

`sites.py` 拆的时候撞了一次循环导入：`_hex_from_btih` 两边都要用，而 `sites_javdb`
反过来 `from .sites import` 就成环。解法是把 `_int` 和 `_hex_from_btih` 提到
`sites_util.py`，两边都从那里拿（`sites.py` 里保留 `_int` / `_hex_from_btih` 的同名别名，
测试里的 `sites._int(...)` 照旧能用）。

**⑤ 仍然欠着的**：`FeedPage.tsx`（1088 行 / 41 个 `useState`）的筛选状态还没收进
`useFeedFilters`，工具栏与分面条也还没独立成组件；`styles.css` 2478 行起的「版面整理」
覆盖层该合并进上面的规则里。这两块是纯前端可维护性改造，改动面大、收益是「以后好改」
而不是「现在更快」，而且每一步都可能有视觉回归（覆盖层里有 150 多条规则靠「后写的赢」
压住前面的）。留到需要动它们的时候再做——有 git 和 `scripts/ci.sh` 兜着，下次动手不怕。

### 7.64 JavDB 观众评分：封面上的那颗星

参考项目 [sqzw-x/amane](https://github.com/sqzw-x/amane) 的 `src/amane/crawlers/sites/javdb.py`
里有一行 XPath：

```
//span[@class='score-stars']/following-sibling::text()[1]
```

它想拿的就是详情页上「評分: ★★★★ 4.53分, 由620人評價」这一行。这个需求能接进本项目，
而且是**两种成本完全不同的路径**——真正值钱的地方不在解析，而在「什么时候你已经把那个页面
下载下来了」。

**① 数据长在哪**

详情页里评分是独立一块，中英两种界面文案不同、结构相同：

```html
<div class="panel-block"><strong>評分:</strong>
  <span class="value"><span class="score-stars"><i class="icon-star"></i>×4
  <i class="icon-star gray"></i></span>&nbsp;4.53分, 由620人評價</span></div>

<!-- 英文界面同一节点 -->
<span class="value"><span class="score-stars">…</span>&nbsp;4.4, by 143 users</span>
```

所以 `backend/app/sites.py::_parse_rating()` 取 `span.score-stars` 的**父节点**整段文字，
分数取第一个浮点、人次取 `由 N 人` 或 `by N users`。这里踩过一个坑：星星自己也带文字
（`×4`），直接取父节点文本会拼成 `×44.53分` → 解析出 **44.53 分**。修法是先把星星自己的
文本当前缀切掉，再匹配浮点。

**② 必须匿名，而且有一部分匿名也看不到**

库里那份 `javdb.cookie_enc` 早就过期了：带上它请求 `/v/xxxx` 会被 302 到
`https://javdb.com/login`（页面 33 KB、磁力块 0 个、没有 `score-stars`）。不带 Cookie
反而正常拿到 71–82 KB 的详情页。所以评分抓取**一律匿名**。

但这次铺量时发现了新规律：**无码 / FC2 条目的详情页匿名也会跳登录页**（实测
`/v/bKv3g0`、`/v/GZ6nQJ`、`/v/3nOE5z` 都是 32747 字节的「登入 | JavDB」）。这类记成
`login` 状态、不再重试——配好 JavDB 账号后，在面板里删掉记录就能重抓。

判断「这是不是登录页」有个坑：登录页里**也有** `div.panel-block`（空壳，里面既没有
`strong` 也没有 `value`）。按「一个 panel-block 都没有」判会漏掉一大片 FC2 条目，
最后表现成 27 条 `番号不符：页面是 空` 的假失败。正确判据是
`any(b.css_first("strong") for b in tree.css("div.panel-block"))`——真详情页每一块都是
`<strong>番號:</strong><span class="value">…`。

状态机因此是四档：

| status | 含义 | 会不会再排队 |
| --- | --- | --- |
| `ok` | 拿到分数 | 只在超过 `rating.ttl_days` 后重抓 |
| `missing` | 站点没给这个番号打分（或 0 人评价） | 不会 |
| `error` | 网络错误 / 解析失败 | 会，最多 `MAX_ATTEMPTS = 3` 次 |
| `login` | 详情页要登录才看得到 | 不会 |

**③ 两条写入路径，成本差 10 倍**

| 路径 | 触发者 | 每个番号的请求数 |
| --- | --- | --- |
| 顺手存 | `sites._detail()`（抓 JavDB 列表时本来就要下详情页）、`sites.backfill_meta()` | **0**（同一棵树上的另一个节点） |
| 补抓 | `backend/app/ratings.py::backfill()` → `/search?q=CODE&f=all` 换出 `/v/…` 再进详情页 | 1（已知链接）或 2（要搜索） |

搜索端点会限流：早期实测连打 5 次就 403；这一轮铺量里是**大约 130 次请求后开始 403**，
同一时刻详情页仍然 200。所以补抓这条路被刻意做得很笨：

- **先挑「已经有详情页链接」的番号**：1 次请求、完全不碰 `/search`（库里 964 个对 1893 个，先吃完便宜的）
- 串行，请求间隔 `rating.delay_ms`（默认 4000ms，另加 0.2–1.2s 抖动——固定节奏比随机节奏更容易被认出来）
- 撞到 403/429 就退避：`rating.backoff_until = now + min(6h, 300 × 2^(n-1))`（实测第一次 175 秒、第二次 600 秒）。
  但**只有详情页被限流才整轮停**：`/search` 403 时，只要手上还有免搜索的番号，就跳过这一条继续抓
  （`Blocked(search=True)` 这个标记就是为它加的）
- 每日预算 `rating.daily_budget`（默认 600 次请求），用完当天不再动
- 启动后先睡 45 秒，让列表页 / 封面这些正事跑完再补分

**④ 表与排序**

`code_ratings` 以 `code_key` 为主键——评分是**番号**的属性，同一部片的 4K / 1080p / 中字
几个版本共享一个分数，不必每行存一份：

```sql
CREATE TABLE code_ratings (
  code_key TEXT PRIMARY KEY, score REAL, votes INTEGER NOT NULL DEFAULT 0,
  status   TEXT NOT NULL,  url TEXT, at INTEGER, attempts INTEGER NOT NULL DEFAULT 0,
  error    TEXT
);
```

`repo.list_torrents()` 里加一个 `LEFT JOIN code_ratings cr ON cr.code_key = t.code_key`，
选出的行就带 `rating` / `rating_votes`。排序 `sort=rating` 用
`COALESCE(cr.score, -1) DESC, COALESCE(cr.votes, 0) DESC`——**没有评分的排最后而不是当 0 分**，
同分看人数（4.5 / 3000 人 比 4.5 / 3 人 更可信）。

> 顺带修了个 JOIN 带来的坑：加了 `cr` 之后 `where` 里裸写的 `code_key` 变成
> `ambiguous column name: code_key`（`cr` 和 `t` 都有），搜索/筛番号的三处必须写成 `t.code_key`。
> 是 280 条测试里 3 条搜索用例先炸出来的。

**⑤ 前端三处**

- **封面角标**：`frontend/src/components/TorrentCard.tsx` 的 `.cover-score`，压在番号角标上方
  （`right:8px; bottom:30px; z-index:2`），显示 `★ 4.7 60`；`≥4.4` 金色、`<3.8` 降到 0.66 透明度。
  不占标题区，也不挡「详情」按钮。
- **详情弹窗**：`DetailModal.tsx` 在「完成」右边多一格「评分」。没有分数时那里是
  「现在取分」按钮（`POST /api/ratings/{code_key}`），取到立刻显示，不必刷新列表。
- **设置面板**：`frontend/src/settings/panels/RatingPanel.tsx`——覆盖度、平均分、今日预算、
  后台开关、补抓节奏（每轮 / 间隔 / 请求间隔 / 每日预算 / 有效期）、接下来要抓的番号（可单抓）、
  目前的最高分。这个面板的设置**点一下立刻生效**，不走页面底部的保存条：调预算的人通常就是想
  马上看到数字变化。

**⑥ 实测（本地库，2026-11-21）**

| 指标 | 数值 |
| --- | --- |
| 有番号的种子行 / distinct 番号 | 4023 行 / 2857 个 |
| 已有 JavDB 详情链接（1 次请求就能抓） | 964 个 |
| 只有 nyaa 的种子（要先搜索，2 次请求） | 1893 个 |
| 抽样 8 个番号的解析结果 | 4.53 / 4.39 / 4.33 / 4.14 / 4.39 / 4.30 / 4.02 / 4.49 |
| 铺量 40 分钟后的覆盖 | 已评分 207 / 需登录 63 / 站点无分 2 / 失败 3（平均 4.22，最低 2.85） |

前几名（按评分排序）：`WM-002` 5.0（23 人）、`WM-004` 5.0（8 人）、`WM-003` 5.0（6 人）、
`VRNC-110` 4.8、`MMKS-035` 4.7；高码番号里 `RCTD-770` 4.67（60 人）、
`RCTD-772` 4.64（407 人）、`DLDSS-584` 4.57（1085 人）。

远端实例（8820 行、5673 个番号）实测三种排序的冷请求：`sort=rating` 1.06s、
`sort=added` 1.17s、`sort=date` 0.99s——评分排序没有额外代价，贵的是 count 与跨洋隧道。

**「需登录」那 63 条不是 bug**：它们是 FC2 / 无码，JavDB 对这些详情页要求登录。剩下 2600 多个
要靠搜索端点，会一直撞 403，所以覆盖度是「按天慢慢涨」而不是「一次全填满」——这也是默认每天
600 次请求预算的来源。想快就分几天跑 `scripts/backfill_ratings.py --limit 200`。

截图：`docs/screenshots/rating-cards.png`（按评分排序的封面角标）、
`rating-cards-mobile.png`（手机上 390 宽）、`rating-detail.png`（详情里的评分行）、
`rating-panel.png`（设置面板）。
铺量用 `scripts/backfill_ratings.py`（`--limit` / `--all` / `--delay` / `--dry-run`）。

**⑦ 配置项**

| 键 | 默认 | 说明 |
| --- | --- | --- |
| `rating.enabled` | `true` | 后台自动补抓（关掉后只是不再排队，已有分数照常显示） |
| `rating.interval_sec` | `600` | 每轮间隔，最小 60 |
| `rating.batch` | `15` | 每轮抓几个（1..200） |
| `rating.delay_ms` | `4000` | 每次请求间隔（1000..60000），下限 2 秒 + 抖动 |
| `rating.daily_budget` | `600` | 每日请求上限，0 = 不补抓 |
| `rating.ttl_days` | `30` | 分数有效期，过期重新排队 |

**⑦ 已知取舍**

- 无码 / FC2 条目匿名看不到评分（`login` 状态），要等 JavDB 账号可用时才能补；配好账号后
  删掉记录重抓即可。
- 搜索结果靠「标题以番号开头」过滤，然后逐条进详情页核对「番號」字段；合集 / 总集篇会被跳过，
  代价是偶尔多花 1 次请求。
- 评分只在 JavDB 有；nyaa 的 `Real Life` 这类素人片没有番号，永远不会有分，排序时沉底。

### 7.65 项目自带代理池：贴一条订阅，镜像里的 mihomo 把出口 IP 换起来

JavDB 的搜索端点对单个 IP 很不客气：实测连打 **5** 次就 403，20 分钟后同一个 IP 仍然 403
（详情页同一时刻 9/9 正常）。想让 2600 多个「只有 nyaa 的番号」补上评分，就必须换出口 IP。

一开始的方案是借宿主机上那个 `wb-mihomo`（15 个 `in-slot-*` 监听器 + 606 个节点），但它把
本项目绑死在「那台机器、那个容器」上。换成自带：

> 设置页贴一条 Clash 订阅，镜像里的 mihomo 把它展开成 8 个本地 HTTP 端口，抓取按端口分流。

**① 为什么必须有真内核**

订阅实测：**1.96 MB / 3235 条代理条目**（mihomo 认下 2864 个），协议分布 `vless 1036 / ss 684 / trojan 355 / vmess 347 /
http 188 / socks5 76 / hysteria2 68 / anytls 42 / ssr 41 / wireguard 29 / hysteria 5 / tuic 2`。
用 Python 自己解析 YAML 再实现 vless / hysteria2 是不可能的，也不该做——这类活交给 mihomo：
它是一个 **61 MB 的 Go 静态二进制**（`Mihomo Meta v1.19.34 linux amd64 with go1.26.11`），
拷进 debian-slim 直接跑，不需要 root、不需要 TUN。

所以 `Dockerfile` 只多两行：

```dockerfile
COPY --from=metacubex/mihomo:latest /mihomo /usr/local/bin/mihomo
RUN useradd -r -u 10001 -m suk && … && chmod +x /usr/local/bin/mihomo
```

**② 三个模块各管一段**

| 文件 | 职责 | 关键点 |
| --- | --- | --- |
| `backend/app/proxycore.py` | 生成配置、起停子进程、退避重拉、日志尾部 | 配置是拼字符串，不是 YAML 库 |
| `backend/app/mihomo.py` | 控制面客户端（`/proxies`、`/configs`、`/providers`） | 全部 4 秒超时、异常吞掉返回 `None` |
| `backend/app/proxy_pool.py` | 选槽位、记账、冷却、换节点 | 全冷却时返回 `None` → 直连 |

生成的配置里最容易踩的一行是 `listeners`，它把「内核里的代理组」变成「本机的一个 HTTP 端口」：

```yaml
external-controller: 127.0.0.1:19090
secret: "<随机 32 位>"
dns:
  enable: false              # 别去改宿主的解析
proxy-providers:
  sub:
    type: http
    url: "https://…?format=clash"
    interval: 21600
    path: ./providers/sub.yaml
    proxy: DIRECT            # 拉订阅本身不走代理
    health-check: { enable: true, lazy: true, url: "https://www.gstatic.com/generate_204", interval: 600 }
proxy-groups:
  - { name: "suk-01", type: select, use: ["sub"] }
listeners:
  - { name: "in-suk-01", type: http, port: 17901, listen: 127.0.0.1, proxy: "suk-01" }
rules:
  - MATCH,DIRECT
```

订阅地址/过滤正则都用 `json.dumps()` 包成 YAML 标量（YAML 是 JSON 的超集）——用户输入不能直接
拼进配置文件，`?token=a:b#c` 里的冒号和井号会把 YAML 拆坏。

**③ 选路规则只有三条**

1. **域名白名单**：默认 `javdb.com,jdbstatic.com`。nyaa / 字幕站这些不走代理（它们没打你）。
2. **冷却**：失败一次冷却 `min(6h, 基数 × 2^(失败数-1))` 秒，默认基数 1800 秒。
3. **最闲优先**：失败少的、最久没用的先上；全在冷却就返回 `None` —— 走直连，而不是让抓取失败。

被封（403/429）时 `proxy_pool.on_block()` 做两件事：记账 + **换节点**（`PUT /proxies/suk-01 {"name": …}`）。
换完同一个端口就是新出口 IP，调用方重试一次即可。换节点本身也有限速（`net.rotate_per_min`，默认 20 次/分钟），
否则一次限流风暴能把 600 个节点全试废。

**④ httpx 没有 per-request 代理**

`httpx==0.28` 的 `AsyncClient.request()` 签名里没有 `proxy`，只能在构造客户端时给。所以
`net.py` 改成「一个出口一个连接池」：

```python
_clients: dict[str, httpx.AsyncClient] = {}

async def client(proxy: str | None = None) -> httpx.AsyncClient:
    key = proxy or ""
    …  # 有就复用，没有就 httpx.AsyncClient(proxy=proxy, trust_env=False)
```

限速仍然是**按出口分开记**的（key 用 `proxy or host`）：直连 1 请求/4 秒，而 8 个槽位是 8 条独立
的 4 秒——这才是并发的来源。代理自己连不上（`httpx.TransportError`）时记一次失败并**直连重试一次**：
代理是加速器，不能变成单点故障。

**⑤ 补评分时的分工**

| 番号类型 | 走哪条路 | 成本 |
| --- | --- | --- |
| 已经有 JavDB 详情链接（964 个） | 直接进详情页，**优先直连** | 1 次请求 |
| 只有 nyaa（1893 个） | `/search` 换链接 → 详情页，**走槽位轮换** | 2 次请求 + 换 IP |
| 无码 / FC2 | 匿名看不到，记 `login` | 0 次重试 |

`ratings.backfill()` 会给每条出口分一组番号（lanes），`asyncio.gather` 并发跑；撞 403 只影响那一条，
换节点后继续。关掉代理开关时 lanes 只有一条，行为和 2026-11-22a 完全一致。

**⑥ 设置项**

| 键 | 默认 | 说明 |
| --- | --- | --- |
| `net.proxy_enabled` | `false` | 总开关；关掉就是全直连 |
| `net.sub_url` | 空 | Clash 订阅地址（明文，属于凭证） |
| `net.slots` | `8` | 槽位数量（1..8），对应端口 `17901..` |
| `net.slot_port_base` | `17901` | 起始端口 |
| `net.proxy_hosts` | `javdb.com,jdbstatic.com` | 走代理的域名，`*` = 全部 |
| `net.proxy_parallel` | `4` | 同时用几条出口补抓（1..8） |
| `net.proxy_cooldown_sec` | `1800` | 冷却基数 |
| `net.rotate_on_block` | `true` | 被封就自动换节点 |
| `net.rotate_per_min` | `20` | 换节点频率上限 |
| `net.extra_proxies` | 空 | 手填外部代理（一行一条，`http://` / `socks5://`） |
| `net.sub_hours` | `6` | 订阅刷新间隔 |
| `net.node_filter` | 空 | mihomo 的 filter 正则（如 `HK|TW|JP`） |

**⑦ 实测（本地 + 远端）**

| 项目 | 结果 |
| --- | --- |
| 内核 | 镜像里 `mihomo -v` → `v1.19.34 linux amd64 with go1.26.11`；容器内 `pid 11`、`restarts 0` |
| 订阅展开 | 面板显示 `订阅节点 2864 个`、`槽位 8 个`、端口 `17901-17908` |
| 出口 IP | 「测出口」8/8 通过，**7 个互不相同的 IP**（两个节点共用同一个出口） |
| 补评分（本地） | 4 条出口并发，**40 个番号 58 秒**（约 41 个/分钟，直连时代约 7 个/分钟） |
| 补评分（远端） | 同样的 40 个番号 **26 秒**跑完（跨洋反而更快，因为出口在美国） |
| 换出口立刻生效 | 「全部换节点」后 8 个端口的出口 IP 全部换掉，无需重启内核 |
| 限流处理 | 某个节点被 403/429 → 该槽位记账、换节点，其它槽位继续跑（`blocked 0`） |
| 失败兜底 | 个别出口 `ConnectError` 时自动直连重试一次，那一条不会失败 |

**⑧ 已知取舍**

- 订阅链接是明文凭证：接口要登录才返回，但它会显示在面板输入框里（不然没法编辑）；
- 内核崩了不影响抓取，只是慢：`core.restarts` / `core.last_exit` 会在面板上显示；
- 不用 TUN、不加 `NET_ADMIN`，容器权限和以前一模一样；
- 节点质量由订阅决定，面板只负责「哪个出口还能用」，不评判速度；
- 每条出口的连接池给了 `max_connections=32` / `pool=30s`：默认的 8 个连接在 4 条并发时会被占满，
  表现出来就是间歇性的 `PoolTimeout`，调大以后不再出现。

### 7.66 节点测活：内核自己体检，死的和慢的进黑名单

订阅里的 2800 多个节点不是每个都能用。更麻烦的是「能连上」和「能抓 JavDB」是两件事：
一个节点可能握手成功、但访问 javdb 时被它自己的上游挡了。所以测活的目标就是
**要抓的那个站**——默认 `https://javdb.com/robots.txt`（同域名、几 KB，比首页 82 KB 省得多）。

**① 不要自己发请求去测**

第一版是逐个节点打 `GET /proxies/<name>/delay?url=…`，在远端实测 **2807 个全部失败，2.4 秒就结束**。
原因是：订阅节点挂在 `proxy-providers` 下，**不在 `/proxies` 列表里**，这个端点对它们一律
`404 {"message":"Resource not found"}`。`/group/suk-01/delay` 也不行——只返回 75 条（5.1 秒），
是「当前有位次的那一小撮」。

真正可用的成绩来自内核自己：mihomo 会按配置里的 `health-check` 定时把每个节点测一遍，结果挂在
`GET /providers/proxies/sub` 的每个节点上：

```json
{"name": "香港HK1-A1-HTTPS-D1",
 "history": [{"time": "2026-11-21T21:14:54+08:00", "delay": 313}],
 "extra": {"https://javdb.com/robots.txt": {"alive": true, "history": [{"time": "…", "delay": 502}]}}}
```

`extra` 是按测活目标分组的，所以 `node_history(url)` 只认 `extra[url]`；没有这个目标的记录时
才退回 `history`。**没有 history 的节点不进结果**——内核还没测到它，不能当成「死」。

于是 `sweep()` 变成纯读库动作：一次 `GET /providers/proxies/sub` 拿到全订阅延迟（远端 2864 条，
一次请求），然后按三档判：

| 情况 | 处理 |
| --- | --- |
| `0 < delay ≤ net.max_delay_ms`（默认 3000） | 通过，清掉 `blocked`/`fails` |
| `delay > net.max_delay_ms` | 立即拉黑，原因写「延迟 8123ms 超过 3000ms」 |
| `delay == 0` | `fails += 1`，到 `net.block_after_fails`（默认 1）就拉黑，原因写「测活无响应」 |

**② 「一个都不通」不等于「全是死节点」**

如果测活目标自己不可达（站点挂了、DNS 挂了、公司网络封了），上面那套会把整份订阅一发清空。
所以有一道护栏：**本轮 `history` 里节点 ≥ 8 个、而通的一个都没有 → 判定目标不可用，一个都不写库**，
返回 `reason: "内核测了 2864 个节点一个都不通，检查测活目标 …"`。宁可少拉黑，不能误杀。

**③ 什么时候测**

- 内核侧：`proxy-providers.sub.health-check` 的 `url` 就是 `net.sweep_url`，`interval` 取
  `net.sweep_hours`（默认 2 小时），`lazy: true` 表示只有被点到的节点才测——但首次加载会把全量跑一遍；
- 应用侧：`proxycore.core_loop` 每轮检查 `sweep_due()`（`net.sweep_auto` 且距 `net.last_sweep`
  超过 `sweep_hours`），到了就 `await proxy_pool.sweep()`，日志写一行「节点测活：判了 N 个…」；
- 手动侧：面板「测活节点」→ `POST /api/net/sweep`，秒级返回；带了 `force: true` 时另外
  `create_task` 让内核立刻重测一遍（同步接口，节点多时要几分钟，不能把 HTTP 请求挂住）。

**④ 拉黑之后怎么生效**

`mihomo._order()` 在候选集上先读 `proxy_node.blocked`，**过滤掉黑名单**，再按
`(冷却中, 失败次数, 最近成功时间, 延迟)` 四元组排序。所以拉黑不用改内核配置、不用重启：
下一次「换节点」「测出口」「撞 403 换出口」都不会再选中它们。

万一订阅里 2800 个全被拉黑，`_order` 会退回未过滤的列表并写一行
`订阅里 N 个节点全在拉黑名单里，本轮不过滤`——总比完全没出口强。

**⑤ 实测**

| 项目 | 结果 |
| --- | --- |
| 本地（家宽，`SUK_WORKERS=1` + 真订阅 2807 个） | `{tested:312, ok:65, slow:2, dead:245, blocked:250}`，0.3 秒 |
| 远端（美国机房，2864 个） | 内核体检 6 分钟后已测 636 个：`活 140 / 太慢 2 / 黑名单 496` |
| 换节点是否避开黑名单 | 「全部换节点」8 个槽位选中的节点全部不在黑名单里 |
| 面板 | 「订阅节点 2864 个 · 已测 636（活 140 / 太慢 2 / 黑名单 496）」+ 黑名单表可单个「解封」 |
| 补评分（修完下面三个坑之后） | 一批 16 个：**成功 15 / 无分 1 / 失败 0**，4 分钟 `rated 2388 → 2412` |
| console | 0 error |

![节点测活与黑名单](docs/screenshots/proxy-sweep.png)

**⑥ 已知取舍**

- 测活质量取决于内核什么时候测过：刚贴订阅的头几分钟 `history` 是空的，`sweep()` 会返回
  「内核还没有体检记录（订阅刚拉下来时会空一会儿）」，等一会儿再点；
- 一个节点一次失败就进黑名单（`block_after_fails=1`）比较激进：好节点偶尔抖一下也会被误判。
  想宽松就把它调成 2~3，代价是要多测两轮才收敛；
- 黑名单只增不减需要人工「解封」——订阅每天更新，节点名可能重复出现，所以解封是手动的；
- `net.max_delay_ms` 是**全局**界线，不按地区分开：欧洲节点天然比亚洲慢，3000 ms 对它们偏严。

**⑦ 三个只在「真去抓站」时才暴露的坑**

测活本身好写，难的是让「换节点」真的换来一个能用的 IP。三个坑都是远端实测出来的：

1. **`delay_ms = 0` 被当成「最快」**。排序 key 里 `delay_ms` 直接参与升序比较，而 0 是最小值——
   于是所有「没测过 / 已经死了」的节点排在最前面，`rotate` 每次都换来一个死节点，然后 403、再换、
   再 403。改成 `delay if delay > 0 else 99999`：已知活的（延迟越小越好）优先，没测过的次之，
   已知死的垫底。
2. **8 个槽位全在冷却时 `pick()` 返回 None**。原设计是「都凉了就直连」，但直连用的正是那台
   已经被 javdb 记过的机器出口，结果只能是继续 403。改成退回「最早解冻」的那个槽位——换个节点
   就是一份新额度，比直连强。
3. **搜索被限流时不该直接放弃**。`fetch_one` 一开始写的是「`exc.search` 就不重试」（当时的想法是
   「同一个 IP 刚被打过，换节点也没用」），但 `on_block` 换的是 mihomo 组里的**节点**，端口不变、
   出口 IP 变——恰恰是有用的。改成：先 `on_block` 换节点；换不到（每分钟换节点的额度用完）就
   `pick` 换一个还活着的槽位再试。

修完之后同一批任务从「几乎全挂」变成 15/16。配合 `net.proxy_cooldown_sec` 调小到 300 秒
（默认 1800 太长，8 个 slot 撑不到一轮），补评分才能持续跑下去。

**⑧ 还有两条：一条被挡不该让整批停摆，而「成功也换出口」实测更差**

4. **退避粒度太粗**。原先是「一条搜索被挡 → 写全局退避 300 秒」，一批里偶尔踩到一个
   就整批停摆。改成**跳过这一条接着抓下一条**，连续 4 条都搜不动才认账写退避；退避基数
   也从 300 秒降到 120 秒。
5. **「每成功一个就主动换出口」是负优化**（22n）。想法很合理——javdb 一个 IP 只给一两次
   搜索机会，等 403 再换等于白扔请求——但实测连续两批全挂：主动换出来的节点大多没验证过，
   反而把好节点换掉了。回退（22o）之后回到「只在 403/429 时才换」，单批成功率重新回到
   13~15/24。这类改动只能靠实测，不能靠推理。

### 7.67 首屏 1 秒变 46 毫秒：把「折叠」从查询期搬到写入期

**① 慢在哪**

「同番号只留一张卡」这个折叠，原来是查询期用窗口函数算的：

```sql
SELECT * FROM (
  SELECT t.*, ROW_NUMBER() OVER (
      PARTITION BY COALESCE(t.code_key, 'h:' || t.infohash)
      ORDER BY t.seeders DESC, t.size_bytes DESC, t.rowid) AS _rn
    FROM torrents t WHERE ...) x
WHERE x._rn = 1 ORDER BY x.published_at DESC LIMIT 48
```

`ROW_NUMBER()` 要先把**整个过滤集**按番号分区并排序，再丢掉 99.6%，只为了那 48 行。
1.4 万行时这一步 42 毫秒，而 SQLite 每页还要再算一遍 `COUNT(*)`——首屏 1.01 秒里有
0.9 秒花在这里。`sort=added` 更糟，排序键是 `COALESCE(site_rank_at, first_seen, published_at)`
表达式，索引一律吃不到，1.88 秒。

**② 三列物化，三个索引**

折叠结果只跟「哪些行、各自多少做种」有关，跟用户怎么翻页无关——那就写进表里：

| 列 | 含义 | 谁维护 |
| --- | --- | --- |
| `is_primary` | 这一行是不是所在番号的代表卡 | `upsert_items` 后按 key 局部重算；feed 每轮 `rebuild_primary()` 全量校准 |
| `primary_key` | 分组键，`code_key`，没有番号时 `h:<infohash>` | 同上 |
| `sort_added` | 「最新入库」的真实值 `COALESCE(site_rank_at, first_seen, published_at)` | 同上 |

配合三个索引，查询退化成一次索引等值扫描：

```sql
CREATE INDEX idx_torrents_primary      ON torrents(is_primary, published_at DESC);
CREATE INDEX idx_torrents_primary_seen ON torrents(is_primary, first_seen DESC);
CREATE INDEX idx_torrents_added        ON torrents(sort_added DESC);
```

**③ 快慢双路径（关键取舍）**

一开始想「既然物化了，就永远用它」，结果测试立刻炸了两条：`?min_size=10GB` 返回空列表。

原因是折叠的**时机**变了。原来折叠发生在过滤**之后**：筛出 ≥10GB 的 3 条，其中正好有一条属于
`FC25004007`，它就是这组的代表。物化是**全表**选代表——那组选中的是做种最多的小体积版本，
被 `min_size` 筛掉之后，`is_primary=1` 的那条不在结果里，整组消失。

所以现在按「查询有没有行级条件」分两条路：

```python
row_level = bool(query or category or min_seeders or min_size or max_size or code
                 or tag or maker or lang or days or min_year or filter_id
                 or source_id or code_source_id
                 or (cover and cover != "any") or hide_viewed)
fast = not all_versions and not row_level
pick = " AND x.is_primary = 1" if fast else " AND x._rn = 1"
```

首页（无筛选）走快路径 46 毫秒；一旦带上体积/做种/标签/关键词/已读这类条件就回退窗口函数，
行为和优化前一模一样。取舍很清楚：**最常见的请求快 20 倍，少见的请求保持原样**。

**④ 触发器兜住「别处直接 UPDATE」**

`sort_added` 和 `primary_key` 是派生列，只要来源列变了就得跟着变。产品代码里只有
`upsert_items` 一处在写，但脚本、SQL 手改、测试都会绕过它——绕过一次排序就悄悄错位，
而且不会报错，只会「怎么翻页顺序不对」。

```sql
CREATE TRIGGER trg_torrents_sort_added
AFTER UPDATE OF site_rank_at, first_seen, published_at ON torrents
BEGIN UPDATE torrents SET sort_added = COALESCE(NEW.site_rank_at, NEW.first_seen, NEW.published_at)
 WHERE infohash = NEW.infohash; END;
```

只在被监视的列出现时才跑，内部那条 `UPDATE` 不碰它们，不会递归。加上触发器之后
`test_added_sort_follows_site_rank` 那种「直接 UPDATE site_rank_at」的用例自动就对了。

**⑤ 一个真 bug：删行之后代表卡会消失**

`maintenance.run()` 的保留期清理会 `DELETE FROM torrents`。如果删掉的正好是某组的代表行，
同组剩下的兄弟 `is_primary` 还是 0——这个番号就**整条从列表里消失了**，而且没有任何报错。
本地 5521 行里就有一条 `orphan`（`is_primary=0` 且组内没有代表）。

修法是在删除之后重算：

```python
if targets:
    db.rebuild_primary()
```

`rebuild_primary()` 全表 1.4 万行约 150 毫秒，只在真有删除时跑，可以接受。同时把
`orphan` 计数加进一致性检查——它应该永远是 0。

**⑥ facets 缓存 30 秒**

`/api/javdb/facets` 每次要 join `site_codes` 统计 29 个分类的数量，0.70 秒。这东西在同一屏里
被请求两次（首屏 + 切换源），且 30 秒内不会变。按 `(source_id, 台账指纹)` 缓存：

```python
def _codes_stamp() -> tuple[int, int, int]:
    """番号台账一旦变化（新增、解除、时间戳更新）就换 key，缓存自然失效。"""
    SELECT COUNT(*), COALESCE(SUM(blocked), 0), COALESCE(MAX(last_at), 0) FROM downloaded_codes
```

首次 85 毫秒、命中 6 毫秒。

**⑦ 备份瘦身：2.1G 变 21M**

原来每次备份把 `covers/`（623M、1.3 万张图）整个打进包，三个包就是 2.1G，占了磁盘 3/4。
但封面是**可再生的**——真出事时列表能立刻用，图慢慢重抓就行。改成默认只备份数据库：

```python
backup.run(..., media=False)   # 只打 suk.db + meta.json
```

需要带图时在面板勾「备份含封面」，或 `POST /api/backup {"media": true}`。保留策略也从
「只按个数」改成「个数 + 总量上限」双闸（`db.backup_keep` / `db.backup_max_mb`），
避免有人一天点十次把盘塞满。

**⑧ 实测**

远端 13 936 行（折叠后 10 469 个番号，`orphan` 0）：

| 接口 | 优化前 | 优化后 |
| --- | --- | --- |
| `GET /api/feed?limit=48` | 1.01 s | **46 ms** |
| `GET /api/feed?limit=48&page=2` | 1.18 s | **42 ms** |
| `sort=added` | 1.88 s | **83 ms** |
| `sort=rating` | 1.29 s | **102 ms** |
| `all_versions=1` | 0.89 s | 0.59 s |
| `min_size=2G`（慢路径） | — | 149 ms |
| `GET /api/javdb/facets` 首次 | 0.70 s | **85 ms** |
| 同上，缓存命中 | 0.70 s | **6 ms** |
| `data/backups` | 2.1 G | **21 M** |
| `data` 总量 | 2.9 G | **813 M** |

本地 5 521 行：默认 7.9 ms、`sort=added` 13.7 ms、`all_versions` 94.6 ms、`min_size=2G` 32.4 ms
（本地库小，窗口函数本来也不慢，收益主要体现在远端）。

`all_versions=1` 没做折叠，仍是全表扫——列表页不需要它变快，真需要再单独加路径。

### 7.68 首屏 9 个请求变 3 个：把「跟筛选无关」的元数据打包

7.67 把每个请求本身压到了几十毫秒，接着看首屏到底发了几个。用 Playwright 记 `page.on("request")`
里所有 `/api/` 请求，打开种子库首页是 9 个：

```
/api/health
/api/auth
/api/settings
/api/sources
/api/sources/presets
/api/categories
/api/feed?page=1&limit=48&sort=date...
/api/javdb/facets?source_id=13
/api/feed?...sort=added          ← 同一个页面第二次拿列表
```

**其中 6 个跟筛选条件无关**：换分类、换源、翻页、改排序，这 6 个的返回值一个字节都不变。
它们只是「页面骨架」——要不要登录、库里有多少条、有哪些源可选、分类条怎么排、设置里
`ui.blur` / `ui.page_size` 是多少。跨洋访问时每个往返都要几十毫秒，串起来就是首屏那几百毫秒。

**做法**：两个合并端点。

| 端点 | 返回 | 替代了 |
| --- | --- | --- |
| `GET /api/bootstrap` | `{auth, health, settings}` | `/api/auth` + `/api/health` + `/api/settings` |
| `GET /api/bootstrap/meta` | `{sources, presets, categories}` | `/api/sources` + `/api/sources/presets` + `/api/categories` |

`health` 是这里面最贵的一个（`repo.stats()` 里有 5 次全表 count，还有 9 个后台 loop 的
状态），放进 bootstrap 之后每次首屏只算一遍。

**为什么 `meta` 单独一个端点**：切 tab 回来、点「同步」之后只需要刷源列表和分类条，
不必再算一遍 `health`。前端 `FeedPage` 里原来三个 `useEffect`（sources / presets /
categories，依赖分别是 `[refreshToken]`、`[]`、`[refreshToken, reloadKey]`）现在合成
一个，依赖取并集。

**两个坑**：

1. **`/api/bootstrap` 必须免鉴权**。它带着 `auth` 状态，如果被 `auth.py` 的中间件拦下来，
   前端连「要不要登录」都问不出来，只能看到一个空白的「正在连接…」。加进
   `PUBLIC_PATHS` 之后，未登录时它照样返回 `auth.required=true` 和 `auth.authenticated=false`，
   只是 `settings` 给空对象（里面有订阅链接、路径这些）。`/api/bootstrap/meta` 则仍然要登录。
2. **`health` 的载荷构造得搬出去**。它原来写在 `main.py` 的路由函数里，而
   `api/bootstrap.py` 反过来 `from ..main import health` 就成环（main 要 include 这个 router）。
   抽到 `backend/app/health.py::snapshot(probe_qbit=False)`，`main.py` 的 `/api/health`
   变成一行 `return await health_mod.snapshot(probe_qbit=probe_qbit)`。

**实测**（Playwright 记请求，`networkidle` 之后统计）：

| 视图 | 优化前 | 优化后 | 首卡位置 | console error |
| --- | --- | --- | --- | --- |
| 本地容器 · 全部 | 9 | **3** | 246 | 0 |
| 远端 · 全部 | 9 | **3** | 230 | 0 |
| 远端 · `?src=13&sort=added` | 10 | **4** | 290 | 0 |

JavDB 视图多一个 `/api/javdb/facets`（分面随源变，不能预取），所以是 4 个。

**没有做的**：把 `feed` 也塞进 bootstrap。列表依赖十几个筛选参数和游标分页，
打包进去只会让「换一个分类」也重算整包元数据；而且 feed 是唯一需要等后端 SQL 的，
它和元数据并行发出去比串在一个响应里更快。

### 7.69 两个「装了但没通电」的功能：通知的总开关和节点表的垃圾

C 批里有两件事不是「慢」，是「根本没生效」。

**通知：面板上没有总开关。** `notify._enabled()` 第一行是
`if not bool(settings_store.get("notify.enabled")): return False`，而 `notify.enabled`
的默认值是 `False`，面板上只有「新片命中时通知」「下载完成时通知」两个子开关——
总开关既没渲染也没法改。于是哪怕把 webhook 填好、两个子开关都勾上，`send()` 依然在
第一行就返回 `{"skipped": "disabled"}`，`notify_log` 永远是 0 条。线上库确实是 0 条。

修法三处：

- `frontend/src/settings/types.ts` 里的 `Form.notifyOn` 本来就有（映射 `notify.enabled`），
  只是 `NotifyPanel` 没渲染它 → 补一个「启用通知」勾选，注明「关着时下面两个勾选都不会发出去」。
- 新增 `GET /api/notify`：返回 `{enabled, on_new, on_done, channels{webhook,telegram,bark}, ready, status, recent[]}`。
  `channels` 只看「这一项填没填」，`ready` 是「至少填了一个」——比 `notify.enabled` 更能说明
  「为什么没收到通知」。
- 新增 `POST /api/notify/test`。原来的 `/api/settings/test-notify` 也能发，但那个路由要求
  **先保存设置**；新路由和 `GET` 放在一起，面板点一下就能同时看到「发没发出去」和「记录里有没有」。
  测试发送故意**不看总开关**——「先测通、再打开」这个顺序才走得通。

面板底部现在会显示：当前填了哪几个通道、后台 watcher 上次检查时间、最近 5 条发送记录
（`notify_log` 表，`kind/ref/channel/ok/detail/created_at`）。

**节点表：`proxy_node` 只增不减。** 订阅每刷新一次都可能换掉一批节点，旧行留在表里有两个后果：
`mihomo._order()` 一直把它们当候选（测活队列被塞满不存在的东西），黑名单里的死节点也永远躺在
面板上。线上这张表 4 896 行，其中 1 153 行在黑名单里。

新增 `proxy_pool.prune_nodes()`：

```python
fresh = set(await mihomo.nodes())          # 订阅现在有哪些节点
stale = old - fresh                        # 表里有、订阅里没有
if len(fresh) < max(20, len(old) // 2):    # 护栏：订阅突然变少，多半是拉挂了
    return {"ok": False, "reason": "订阅只回来 N 个节点（原来 M 个），先不删"}
DELETE FROM proxy_node WHERE node = ?      # 只删真正消失的
```

护栏这条是必须的：订阅偶尔会 502 一次、返回一个只有几个节点的空壳，这时候按「不在订阅里」
无脑删，会把攒了几天的心跳、失败次数、黑名单全丢光，下一轮测活又要从零开始。

触发方式两个：`POST /api/net/prune` 手动，或 `proxycore.core_loop` 里按 `net.prune_hours`
（默认 24 小时，0 = 关闭）自动跑一次。面板「拉黑名单」区多了「清理失效节点」按钮和间隔输入框。

**坑**：`_int_setting()` 内部是 `int(settings_store.get(key, default) or default)`——传 0 会被
`or` 吃掉变成默认值。凡是「0 表示关闭」的整型设置都不能走它，`_prune_hours()` 里改成直接
`int(settings_store.get("net.prune_hours", 24) or 0)` 再 `max(0, min(720, hours))`。

### 7.70 下载日志对账：单向的 mark_removed 会把账记反

`download_log` 的状态只有三个方向：`added` → `completed` → `removed`。往下走的地方有三处
（轮询里 qBittorrent 看不到就 `mark_removed`、手动删任务、`video-filter` 过滤后），**往回走的地方一处都没有**。

于是这三种情况会把账永久记反：

- qBittorrent 那一瞬间连不上，或者在「最近添加」的两分钟保护期外抖了一下——轮询看到 `found` 里没有它，直接 `mark_removed`；
- 用户在 qBittorrent 里删了任务又手工加回来——`adopt_download` 只补「库里完全没记录」的，已经 `removed` 的不动；
- 更早的版本按 `hash` 比对时没统一小写，旧记录里存的是大写。

线上 480 条记录里 461 条是 `removed`，其中有多少是记反的，之前没人知道。

新增 `repo.reconcile_downloads(present: set[str])`，拿 qBittorrent 当前全部任务的 hash 集合，两个方向一起过：

```python
for row in download_log where status in (added, completed, removed):
    if status == "removed" and infohash in present:   to_restore.append(infohash)
    elif status in ("added", "completed") and infohash not in present: to_remove.append(infohash)
```

恢复时的状态不是无脑写 `added`：查 `downloaded_codes.finished_at` 有没有记过，记过就是 `completed`。

**台账要跟着改。** `downloaded_codes` 决定「下过的番号挡不挡重新下载」，只在 `download_log`
里改会让两边说法不一致——首页标着「没下过」、设置页却还在挡。所以两个方向都同时更新台账的
`status`，恢复时 `status='removed'` 的那批才动（别把正常记录也覆盖了）。

匹配口径用 `infohash=? OR code_key IN (SELECT code_key FROM torrents WHERE infohash=?)`：
台账里 `infohash` 字段本身就有值，只靠 join `torrents` 的话，种子行被保留期清掉之后就再也匹配不上
（这个坑是测试先踩出来的——测试库里没有对应的 `torrents` 行，join 直接返回空）。

入口 `POST /api/downloads/reconcile`：调一次 `client.info()` 拿 `present`，对完账顺手清掉列表缓存
（`_cache.update({"rows": None, "key": None, "at": 0})`），页面下一次轮询就是新状态。
设置页「已下载番号」面板多了「对账下载日志」按钮，toast 里报四个数：

```
对完账：qBittorrent 里 12 个任务，恢复 3 条，补记移除 9 条（台账跟着改了 3 个番号）
```

离线时 `client.info()` 抛 `QbitError`，直接返回 `{"ok": false, "error": ...}`，一个字都不改——
对账的前提是「拿到真的任务列表」，拿不到就不该猜。

### 7.71 D 批：三个「平时不疼、出事时要命」的底座

**镜像里没有 `ps`。** 排查「后台补评分脚本还在不在跑」时踩过：`docker exec suk ps aux` 永远输出空，
看起来像进程全死了，其实是 debian-slim 没装 `procps`。当时的绕法是扫 `/proc`：

```sh
for p in /proc/[0-9]*; do c=$(tr "\0" " " < $p/cmdline); case "$c" in *backfill_ratings*) echo "$p $c";; esac; done
```

能查，但每次都要现写。Dockerfile 的 `apt-get install` 补一个 `procps`，`ps aux` 直接可用——
多 1.2 MB，换来不用记这段 shell。

**前端零测试。** 后端 351 条、前端 16 条。`FeedPage` 有 41 个 `useState`、`feedQuery.ts`
管着 16 个字段到接口参数的翻译，全靠手点和 tsc。补 vitest：

```bash
cd frontend && pnpm test        # vitest run
```

先锁住最值得锁的两块纯逻辑，16 条：

- `src/feedQuery.test.ts`（6 条）：`feedQueryFrom()` 把界面状态摊成接口参数（`cover` 翻译成
  `yes`/`any`、空游标不下发、`hide_before` 只在下拉刷新时有值）、`feedStateToInputs()` 的
  `lang` 归一化（只认 `src`，其它一律回落 `zh`）和 `catFilter` 空值补 `0`（否则受控组件变 uncontrolled）。
- `src/format.test.ts`（10 条）：`bytes` 的进位与取整规则（字节数不带小数、0 给破折号）、
  `speed`/`eta`/`percent`、`quality` 只认分辨率关键词不猜字幕、`stateLabel` 认不出就原样透出。

写测试时改了一次预期——原本照着「应该怎样」写断言，`bytes(0)` 以为该是 `"0 B"`、`quality("[中字]")`
以为该是 `"中字"`，跑出来才发现实现是 `"—"` 和 `null`。**测试是锁行为的，不是改行为的**：照实际改断言。

`scripts/ci.sh` 里 pytest 之后加一步 `vitest run --silent`，`--fast` 也跑（146ms，不值得省）。

**`backup.py` 没跟上 24a 的新默认。** 24a 把 `backup.run()` 的 `media` 默认改成 `False`
（slim），但 `scripts/backup.py` 的 CLI 没暴露这个开关，`--media` 打不出来。补上：

```bash
python scripts/backup.py            # {"bytes": 7912680,  "media": false}   7.9 MB
python scripts/backup.py --media    # {"bytes": 249079887,"media": true}    249 MB
```

同一个库，差 31 倍。README 里那三处「连封面、图集打成一个 tar.gz」也一并改了——
文档说带封面、代码默认不带，这种不一致比没文档更误导。

**顺带确认的一个运维事实**：`docker exec -d` 起的后台循环活在**容器里**，`docker compose up -d
--force-recreate` 一换镜像就全没了。24f 部署完 `ps aux` 只剩 4 个进程、`backfill_ratings` 循环
不在了，得重新起一遍。**每次部署镜像后都要检查后台脚本还在不在**——这也是装 `procps` 的直接收益。

**另一个「不是 bug」的结论**：`scripts/backup.sh` 和 `scripts/backup.py` 看着重复，其实
`.sh` 只有 8 行，是 `docker compose exec -T suk python /app/scripts/backup.py` 的包装——
在宿主机跑要进容器，这一层是必要的。**没删。**

### 7.72 把 223 行「版面整理」覆盖层拆回原定义处

`frontend/src/styles.css` 末尾原本挂着一段「2026-11-19d 版面整理」：223 行、63 条规则，
把工具栏、筛选条、卡片、封面空态、徽标、评分面板、代理表格的尺寸重新调了一遍。
它当初是作为「一次性调整」加的，后来越来越多的新面板（评分、代理池、通知）也往里塞，
于是改一个 `.card-body` 的内边距要往上翻 2400 行找原定义、再往下翻到末尾看有没有被覆盖——
两处都对才算数，而真正生效的只有后面那处。

**为什么不能直接剪贴。** 覆盖层在文件末尾，所以它的值天然赢过前面所有同名声明。
把 `.card-body { gap: 7px }` 搬回中间的原定义块，如果后面还有别的规则也写 `gap`，赢家就换了人。
安全的做法只有一条：**合并进原文里最后一个匹配块**，把「最后出现」这个语义原样搬过去。

合并脚本（`/tmp` 里的一次性工具，没进仓库）按这条规则走：

1. 用括号深度解析出树，`@media` 是容器节点，规则的「父级」记为它的 prelude；
2. 对覆盖层每条规则，按 `(父 prelude, 选择器串)` 去原文索引里取**最后一个**块；
3. 声明按属性名合并（覆盖层的值覆盖原文的），其他属性保留；
4. 原文里根本没有这个选择器的（`.site-select`、`.settings-nav`、`.rating-*`、`.net-*`、
   `.notify-log` 这些后加的），按父级分组追加到文件末尾的「事后调整」。

结果：14 块合并回原定义处，51 条追加，文件从 2701 行变成 2782 行。

**两个真踩到的坑。**

第一个是坐标错位。最初的实现把「找到的块」先攒进列表，最后按 start 从大到小统一替换。
问题在于每条规则的 start 是在**当时那份（已经被改过的）文本**上量的，
攒到一起之后坐标系早就不一样了：替换出来括号都不平衡——`{` 477 个、`}` 463 个，正好差 14，
就是合并的块数。改成「所有位置都来自同一次解析，最后统一从后往前替换」才对。
顺带发现 `css_tree.py` 里的 `Node.start` 指向 `{` 之后而不是 prelude 开头，
拿它去替换会把 `prelude {` 留下、再生成一份，括号又多了 14 个。

第二个更阴。追加那 51 条时，`@media (max-width: 900px)` 里的三条规则被拍平成了顶层规则——
`.toolbar .check { height: 32px }` 从「只在窄屏生效」变成「所有宽度生效」，这是真的会改版面。
修法是把追加按父级分组，媒体查询里的仍然包在同一个 `@media` 块里。

**怎么验证没改版面。** 截图对比只能看出「大致没变」，看不出 `font-size: 11.5px` 变 `14px` 这种。
所以改成比计算样式：同一个页面（同一份 DOM），先注入旧 CSS 读一遍所有元素的 46 个属性，
再换成新 CSS 读一遍，逐元素比对。

必须先做一次**自比对**——旧 CSS 注入两次，如果还有差异，那是测量方法的问题不是 CSS 的问题。
自比对 0 差异之后，正式比对的结果才有意义：

| 视图 | 元素数 | 差异 | 差异内容 |
| --- | --- | --- | --- |
| 首页 | 1059 | 1 | `IMG.cover-main` 的 `opacity 0.47 → 0.74`，封面淡入动画的中间态，不是样式差异 |
| 设置页 | 1773 | 0 | 无 |

设置页截图目视也一致（只有右上角同步时间和种子数在变）。

**顺手删掉的死代码。** `.src-bar.src-sub` 那两条规则：2026-11-21d 把「站点」那一排 chip
改成下拉框之后，`.src-sub` 在 `.tsx` 里已经 0 处引用，样式永远匹配不到。8 行，删。

**没做的事。** `FeedPage.tsx`（1088 行、41 个 `useState`）的 hook 抽取没动。它和 CSS 不同，
没法用「计算样式比对」证明等价——抽错了只会在某个交互路径上出问题，而那要靠交互测试覆盖，
不是一次改完就能验的。留到有前端交互测试之后再说。

### 7.73 番号会认错，认错了就永远合不到一组

评分表里有 7 条 `status='error'`，点开看错误信息全是「番号不符：页面是 X」。追下去发现不是同一个问题。

**第一种：标题把番号写了两遍。**

`SSNI-392 SSNI-392 婚約者の目の前で輪姦された新任女教師` 被解析成 `392SSNI-392`，key `392SSNI392`。
`numbering._DIGIT_PREFIX` 的中间那段是 `[\s_-]*`——允许空格，于是把前一个番号的尾巴 `392`
当成了「三位数字厂牌前缀」。真实的三位数字厂牌（`300MIUM`、`259LUXU`）都是紧凑写法，
所以改成 `[-_]?`：`300MIUM-1456` 照旧匹配，`392 SSNI-392` 落回字母分支得到 `SSNI-392`。

这个错误的代价比「7 条评分抓不到」大得多：`code_key` 是去重的分组键。`392SSNI392` 和
`SSNI392` 是两个组，这部片在首页显示两张卡、`versions()` 里互相看不见、`downloaded_codes`
的台账也记成两条。本地库扫出 **4 行**受影响的（`147NHDTC147`、`018RIKURI018`、`382SSNI382`、`613MIDE613`），
`scripts/fix_digit_prefix_codes.py` 重新解析 + `rebuild_primary()` 修掉。

**第二种：页面的番号栏带了女优名。**

javdb 有些页面的「番號」写成 `scute-1585-yuna`。`_same_code` 原来是
`normalize_query(expected) == normalize_query(found)`，去符号之后是 `SCUTE1585` vs `SCUTE1585YUNA`，
判「不符」，于是页面明明是对的也被记成 error。

放行条件是「页面番号以期望番号开头，且多出来的部分**含字母**」。多出来全是数字的要拒绝——
`SIRO57` 不能匹配 `SIRO5715`，那是另一部片。

**第二种的另一半：页面把厂牌前缀省了。**

`300MIUM-1456` 的页面番号栏写的是 `MIUM-1456`——三位数字厂牌在详情页上不存在。
再补一条规则：页面番号是期望番号的**后缀**，且被省掉的那段正好是纯数字前缀。
（`SSNI392` 不能匹配 `NI-392`，被省掉的 `SS` 不是数字。）

**第三种：标题本身写错。**

`STD-02EXSP` 的页面是 `STD-026`。这不是解析器的问题，是数据源的笔误。但原来的行为是
`attempts` 到 3 就写 `error`，然后**永不重试**——一条记录的死亡没有回头路。

新增 `rating.error_ttl_days`（默认 30）：失败的番号在 `attempts` 用完之后，隔这么多天再排一次队
（0 = 永不重试）。`_needs_sql` 里 error 分支变成两条路径并联：

```sql
OR (cr.status = 'error'
    AND (cr.attempts < ? OR (? > 0 AND COALESCE(cr.at, 0) < ?)))
```

重试再失败会刷新 `at`，所以是「每 30 天试一次」而不是死循环。

**顺带一个没改的观察。** 另外 57 条 `status='login'` 是「无码 / FC2 的详情页匿名叫 302 到 /login」，
`attempts` 停在 1 就不动了。这类能靠已登录的 cookie 救回来，但项目里那个账号已经被封过一次
（`javdb account banned`），用账号去换 57 个评分不划算，维持现状。

### 7.74 同一件事写两遍，两个地方各说一套

审查时按「同一个东西在几个地方出现」扫了一遍，抓到三类。

**一、`_int_setting` 有两份一模一样的实现。** `backend/app/proxy_pool.py:313` 与
`backend/app/proxycore.py:73` 除了参数名（`lo/hi` vs `low/high`）完全一致。收进
`backend/app/settings_store.py::int_setting()`，两处改成
`from .settings_store import int_setting as _int_setting`。

搬的时候把那个坑写进 docstring 了：函数体是 `int(get(key, default) or default)`，
**存进去的 0 会落回 `default`**。这是历史行为（早期开关全是 0/1，0 等同「没配」），
所以需要「0 有独立含义」的地方不能用它——`proxy_pool._prune_hours()` 就是自己写的
`int(get(key, default) or 0)`（0 = 不清理）。

**二、前后端各有一份默认值。** `backend/app/defaults.py::DEFAULTS` 是权威（`init_db()`
写进 settings 表），`frontend/src/settings/types.ts::EMPTY` 是「后端没返回时」的兜底。
两边手工维护，写了个脚本把 `fromSettings()` 里 24 个映射键逐个比对，抓到两处漂移：

| 键 | 后端 | 前端 fallback |
| --- | --- | --- |
| `feed.max_items` | **300** | 0（会被当成「不限」） |
| `feed.javdb_interval_sec` | **3600** | 10800（JavDB 每 3 小时才抓一次） |

因为 `public_settings()` 每次都返回全量键，fallback 平时走不到，所以线上看不出来；
但只要哪天某个键没返回，行为就静默变了。两处对齐到后端值。

**三、五个运行时状态键不在 `DEFAULTS` 里。** `db.last_maintenance`、
`qbit.applied_max_active`、`qbit.applied_global_limit`、`qbit.orig_max_active`、
`qbit.orig_global_limit` —— 它们是程序自己写的状态（「上次维护是什么时候」「qBittorrent
的原始限速备份」），不是用户配置，但不在表里意味着 `settings_store.get_all()` 的键集合
是不完整的，查库时看到这些值会以为来路不明。补进 `DEFAULTS`，注释标成运行时状态。

**四、`db.py` 824 行拆成三个文件。** 那个文件里 262 行是建表 DDL、109 行是默认值表，
剩下 453 行才是「连接 + 迁移 + 事务」。DDL 和默认值是纯数据，搬走零风险：

- `backend/app/schema.py` —— `SCHEMA` + `FTS_SCHEMA`
- `backend/app/defaults.py` —— `DEFAULTS`
- `backend/app/db.py` —— 824 → **457 行**，用 `from .defaults import DEFAULTS` /
  `from .schema import FTS_SCHEMA, SCHEMA` 再导出，`db.DEFAULTS` 等外部引用零改动

**没拆的两个，以及为什么。** `backend/app/repo.py` 还剩 1227 行、`covers.py` /
`gallery.py` / `translate_worker.py` 各有一套「deque + worker_loop + DONE/FAILED 计数 +
status()」。

- `repo.py` 已经被拆过三次（`repo_list.py` / `repo_payload.py` / `repo_rating.py`），
  剩下的是核心 CRUD，函数之间互相调用（`upsert_items` → `_refresh_primary` / `_tag_blob`），
  按职责切会立刻成环。1227 行但单函数都短，读起来不费劲。
- 三个队列的差异在关键路径上：`covers` 用 `set` + DB 查询、`gallery` 用 `asyncio.Queue`、
  `translate_worker` 用 `PriorityQueue` 且多一个 `SKIPPED` 计数。抽公共骨架会加一层间接，
  省不下多少行，还得重跑三条并发路径的测试。

**先不动的：`FeedPage.tsx` 1085 行 / 41 个 useState。** 它没法用「计算样式比对」证明等价
（那是 CSS 合并时的办法），hook 抽错了只在某个交互路径出问题。没有前端交互测试之前动它
是在赌——D 批的 vitest 才是前提。

### 7.75 换了节点却没重试：一次「兜底」把流量送回被封的出口

2026-11-24 的巡检。先给结论：远端容器 Up 10 小时 healthy、`/api/health` 200、
24 小时 **0 条 ERROR、0 Traceback、0 次后台任务崩溃**，feed 抓取失败 0 次、
评分退避 0 次。九个源 `last_error` 全空，`orphan 0`、`multi_primary 0`。
真正要看的不是 ERROR，是 WARNING 里那 6 行。

**现象。** 24 小时里 6 次 `代理 http://127.0.0.1:1790X 不可用（ConnectError），本次改走直连`，
全部集中在槽位 `suk-07`，而且都是同一秒内连着换 3 个节点、每次都立刻报 ConnectError。

**为什么这行值得修。** 直连用的是本机出口，而那台机器早就被 JavDB 记过号了
（2026-11-23b 就是为这件事改的 `ratings.py`：搜索绝不退直连）。可 `net.get` 自己
那条路没改——它换完节点就直接退直连，**没有用新节点再试一次**：

```python
except (httpx.TransportError, OSError) as exc:
    if slot:
        try:
            await proxy_pool.on_block(slot, code=0)   # 换节点
        except Exception:
            proxy_pool.report(slot, ok=False)
    if not direct_fallback:
        raise
    _log.warning("代理 %s 不可用（%s），本次改走直连", proxy, exc.__class__.__name__)
    return await attempt(None)                        # ← 新节点一次都没试
```

`on_block` 换的是 mihomo 组里的节点，端口不变、出口 IP 变了——这正是「值得再试一次」
的场合。不试的话，「这个节点坏了、下一个是好的」会被直接降级成直连，等于用被封的 IP
去撞站点。

**改法。** 换到新节点后先用同一个端口重试一次，只有换不到节点（`on_block` 返回 `None`）
或者新节点也失败，才走兜底：

```python
node = await proxy_pool.on_block(slot, code=0)
if node:
    await drop(proxy)          # 丢掉旧连接池：里面的 keepalive 还连着上一个出口
    try:
        return await attempt(proxy)
    except (httpx.TransportError, OSError) as again:
        proxy_pool.report(slot, ok=False)
        exc = again
```

新增 `backend/app/net.py::drop(proxy)`：换节点后必须把那个出口的 `AsyncClient` 关掉重建。
httpx 的连接池里躺着到旧节点的 keepalive 连接，复用它们只会再错一次。

**实测（8 个槽位逐个用 javdb 的 robots.txt 试一遍）**：

| 槽位 | 结果 | 槽位 | 结果 |
| --- | --- | --- | --- |
| suk-01 | 200 / 1061ms | suk-05 | 200 / 929ms |
| suk-02 | 200 / 931ms | suk-06 | ConnectError / 5021ms |
| suk-03 | ConnectError / 5016ms | suk-07 | **200 / 208ms** |
| suk-04 | ConnectError / 2549ms | suk-08 | ConnectError / 3134ms |

一半槽位当场连不上——这不是槽位坏了，是它们绑的节点那一刻是死的。`suk-07` 实测
208ms 最快，日志里那 6 次失败是「换节点的瞬间」的竞态，不是持久故障。

**顺带停掉一个多余的后台循环。** 评分已经抓完了：`codes 6562 / rated 5431 / pending 0`，
剩下的 1131 个是 `missing`（页面有但没人评分，1083）、`login`（无码页匿名 302，57）、
`error`（真抓不到，5）。主程序本来就有 `ratings.loop`（`backend/app/main.py:124`，
每 `rating.interval_sec` 秒跑一次 `backfill()`），它自己会处理新增番号；外面那个
`while true; do backfill_ratings.py --limit 300; sleep 300; done` 现在每轮都是
「停下来：没有待抓的番号」，纯空转，而且和主循环抢同一份搜索额度。已 kill。

**测试。** 新增 `backend/tests/test_net.py` 两条：换节点成功时两次请求都走代理
（`calls == ["http://127.0.0.1:17901", "http://127.0.0.1:17901"]`），换不到节点时
第二次是直连（`calls == ["http://127.0.0.1:17901", None]`）。全套 **353 passed**。


### 7.76 库里有 325 种标签、5431 条评分，界面上一个都看不见

这一节回答三个「为什么明明有数据却用不上」的问题。

**① 标签：抓到了、接口返回了、前端没渲染。**

先查了一遍覆盖率：

| 分类 | 行数 | 有 tags | 说明 |
| --- | --- | --- | --- |
| `censored`（JavDB 有码） | 2396 | **2396（100%）** | 详情页抓全了 |
| `uncensored` | 100 | 12 | 大部分详情页匿名 302 到登录页 |
| `2_2`（Real Life · Videos） | 12181 | 282 | nyaa 源，没有详情页可抓 |
| `western` / `ranking` / `fc2` | 105 | 90 | 抓到一部分 |

全库 325 种不同标签、251 家片商。Top 20 是「高清 2483 / 單體作品 1881 /
LTX破解 1798 / ED2K 1709 / 字幕 1062 / 中出 892 / 巨乳 892 …」。

再查接口：`backend/app/api/feed.py` 的条目序列化里 **`tags` 和 `maker` 一直都在**
（第 39-40 行）。也就是说数据、接口都没问题。

问题在 `frontend/src/components/DetailModal.tsx`（512 行）：**`tags` 和 `maker` 一次都没出现**。
标签唯一露面是 `FeedPage.tsx` 的筛选 chip，而且只取前 18 个。

改法：

- `frontend/src/types.ts` 的 `Torrent` 补 `tags?: string[]` / `maker?: string | null`
  （类型落后于接口，是这次才发现的）
- `DetailModal.tsx` 的 `<dl class="stats">` 加「片商」一行，下面加整块标签区域，
  每个标签是一个按钮，点一下由 `onTagClick` 交给 `App.tsx`
- `App.tsx` 拿到标签后关掉弹窗、把 `{tag, n}` 塞进 `tagJump` 传给 `FeedPage`；
  `FeedPage` 用一条 `useEffect` 监听它（`n` 每次自增，重复点同一个标签也生效）
- 筛选 chip 从 18 个放到 30 个，多出来的收进「更多标签 +N」

**为什么用 `n` 自增而不是直接传字符串**：用户点了「高清」之后又点「全部」清掉筛选，
如果只比对字符串，下一次重渲染这条 effect 又会把「高清」塞回去。

**② 评分：能排序，不能筛。**

`backend/app/repo_list.py` 早就有 `sort == "rating"`
（`COALESCE(cr.score, -1) DESC, COALESCE(cr.votes, 0) DESC`），但全链路
（`repo_list.py` / `api/feed.py` / `FeedPage.tsx` / `types.ts`）grep 不到任何
`min_rating`——「按评分排」有，「只看 4 分以上」没有。

加三个参数：`min_rating` / `max_rating` / `unrated`。注意 `cr` 这个 JOIN
本来就在（排序用的就是它），所以不新增表：

```python
if min_rating > 0:
    where.append("COALESCE(cr.score, -1) >= ?")
    params.append(float(min_rating))
if unrated:
    where.append("cr.score IS NULL")
```

它们必须进 `row_level` 表达式，否则会走「物化 is_primary」的快路径、把整组筛空的
情况漏掉（7.67 ③ 踩过这个坑）。

前端是一个下拉（放在「源」条尾部、跟站点下拉同一行，不多占首屏高度）：全部 / ★4.5 以上 /
★4 以上 / ★3.5 以上 / 未评分。`minRating` 存进 `FeedState`，URL 参数 `minr`；
`-1` 是约定值，表示「只看还没评分的」（翻译成 `unrated=1`）。

**这里走过一次弯路**：一开始做的是四个 chip，放在 JavDB 分类条里——结果只有 JavDB 源
视图能看到它。评分是按番号 `JOIN code_ratings` 来的，**跟种子来自哪个源毫无关系**，
nyaa 的分类视图也该能筛。挪成「源」条尾部的下拉之后三种视图都有了（实测 `?src=12` /
`?category=censored` / 首页都能筛）。

**③ 手机上的「已读至此」为什么老被点成「下载」。**

`frontend/src/styles.css` 的 640px 段原来是这么排的：

```
第一行： 详情 | 下载          ← 下载是 primary，粉红高亮
第二行： 已读至此（整行）      ← min-height: 28px, font-size: 10.5px
间距： 6px
```

「已读至此」是**又矮又小的那颗，紧贴着高亮的「下载」**。手指点小目标容易偏到相邻的
大目标上，而两者的后果完全不对等：已读点错只是少看一张卡，下载点错会真的把种子
发给 qBittorrent——`onDownload` 直接调 `api.download`，没有任何确认。

改成两行、按后果分：

```
第一行： 详情 | 已读至此      ← 两颗都是可逆的，各占一半，高 34px
第二行： 下载（整行）          ← 不可逆的操作独自一行，高 38px
间距： 8px
```

再加一道确认：`TorrentCard.tsx` 里 `confirming` 状态，**只在窄屏**（`matchMedia("(max-width: 640px)")`）
生效——第一次点按钮变「确认下载？」（橙色 + 呼吸动画），3 秒自动复位，第二次点才真发。
已经下过的条目（`dl` 有值）不再问，因为它本身就是「再发一次」。

**实测（`localhost:5180`，本地库 4840 行）**：

| 检查 | 结果 |
| --- | --- |
| 详情弹窗标签 | 7 个（高清 / 熟女 / 已婚婦女 / 巨乳 / 大屁股 / 單體作品 / 中出）+ 片商 DAHLIA |
| 点「高清」 | URL `?…&tag=高清`，chip 高亮，列表 48 卡 |
| 筛选 chip 数量 | 30 个 + 「更多标签 +30」 |
| `★4 以上` | `src=12` 视图 48 → **35** 卡，卡片分数 4.59 / 4.51 / 4.42 |
| 不筛 / `★4 以上` / `未评分` | 后端 `total` 3987 / **479** / **3426**，48 条里带分的 20 / **48** / **0** |
| 三种视图 | `?src=12` / `?category=censored` / 首页 都能看到评分下拉 |
| 刷新后 | 下拉仍是刚才选的那档（URL `minr=4` / `minr=-1`） |
| 移动端 390×844 排布 | 详情 (27,701,72×34) · 已读 (107,701,72×34) · 下载 (27,743,**152×38**) |
| 移动端第一次点下载 | 文案变「确认下载？」，**请求 0 次** |
| 第二次点 | `POST /api/downloads` **1 次** |

**测试。** `backend/tests/test_api.py` 两条：`test_feed_min_rating_filters_unrated_rows`
（`SIRO5715` 打 4.6 分 → `min_rating=4` 只剩它、`min_rating=4.9` 筛空、不加条件其它条目还在）
与 `test_feed_unrated_only_skips_rows_with_score`（`unrated=1` 时它消失、无评分的还在）。
全套 **355 passed**。

### 7.77 自动下载规则：从「只看体积和做种」到「按标签、片商、评分」

7.76 把标签和评分搬到了界面上，但**自动下载**这条链路一直没用上它们。
`backend/app/rules.py` 的 `matches()` 当时只看五件事：体积上下限、最少做种、排除词、匹配词。
库里 325 种标签、251 家片商、5431 条评分，一个都没进过判定。

**加了五个条件**（`rules` 表五列 + 表单五个输入 + 规则卡片五个 chip）：

| 字段 | 含义 | 匹配方式 |
| --- | --- | --- |
| `want_tags` | 要的番号标签 | 逗号/空格分隔，**任一命中**即通过 |
| `exclude_tags` | 不要的番号标签 | 任一命中即否决 |
| `want_maker` | 片商 | 子串包含（写 `S1` 能命中 `S1 NO.1 STYLE`） |
| `min_score` | 最低 JavDB 评分 | `>=`，**还没抓到分的不算命中** |
| `min_votes` | 最少评分人数 | `>=`，防止 3 个人打 5 分就下单 |

标签是**整词**匹配：`torrents.tags` 存成 `|高清|巨乳|`，写「破解」不会顺手挡掉「無碼破解」，
写「巨乳」也不会被「爆乳」带出来。`_tag_set()` 同时认竖线、逗号、空格三种写法，
因为手填的规则和库里的历史数据格式不一定一致。

**这里有个必须踩过才知道的坑**：规则在 `feed.refresh_source()` 里对新条目求值时，
**标签和评分通常还是空的**——标签要等 `sites.backfill_meta()` 事后补，评分要等
`ratings` 后台抓。直接拿 `repo.get(infohash)` 那一行去 `matches()`，`want_tags` 和
`min_score` 永远不命中，规则看着配了却一条都不下。

所以 `apply_new()` 先批量补一次：

```python
metas = _meta_of(hashes)          # 一条 SQL 补齐 tags / maker / score / votes
for infohash in hashes:
    item = dict(repo.get(infohash))
    item.update(metas.get(infohash) or {})
    rule = match_rule(item, rules)
```

`_meta_of()` 按 400 个一批 `WHERE infohash IN (…)` + `LEFT JOIN code_ratings`，
不逐个查。`preview()`（「看看会下哪些」）走同一条路，所以预览结果和真跑一致。

**实测（本地库 4840 行）**：规则 `want_tags=高清,中出` / `exclude_tags=破解` /
`want_maker=S1` / `min_score=4.0` / `min_votes=30` → 最近 500 条里命中 **5** 条，
样本 `SNOS462`（`|ED2K|高清|巨乳|…|LTX破解|`，`S1 NO.1 STYLE`，4.4 分）、
`SNOS471`（4.2）、`SNOS442`（4.35）。注意 `LTX破解` 没有被 `exclude_tags=破解` 挡掉——
整词匹配的预期行为。

测试：`backend/tests/test_rules.py` 新增 9 条（任一命中、三种分隔符、整词排除、
片商子串、评分与人数下限、`_meta_of` 补字段、五列落库）。全套 **364 passed**。

### 7.78 一个字段装两套分类：把番号站的口径拆出来

`torrents.category_id` 原本同时被两套互不相干的东西写着：

| 谁写的 | 值的形态 | 例子 |
| --- | --- | --- |
| sukebei（nyaa） | `大类_子类` 编号 | `2_2` = Real Life - Videos、`1_1` = Art |
| JavDB 番号站 | 站点自己的口径名 | `censored`、`uncensored`、`western`、`fc2`、`anime`、`ranking` |

于是「只看有碼」和「只看 Real Life」会互相踩：`?category=censored` 会漏掉
nyaa 里那些被标成 `2_2` 的同番号种子，反过来 `?category=2_2` 也筛不干净。
更要紧的是 `repo.apply_source_scope()` 每轮抓取都会把 `category_id` 覆写成站点口径，
nyaa 视图里那批条目的原始分类就被悄悄改掉了。

改法：`torrents` 加一列 `source_scope`，两套语义各走各的。

```sql
ALTER TABLE torrents ADD COLUMN source_scope TEXT;
UPDATE torrents SET source_scope = category_id
 WHERE category_id IN ('ranking','censored','uncensored','western','fc2','anime');
CREATE INDEX IF NOT EXISTS idx_torrents_scope ON torrents(source_scope);
```

- `repo.apply_source_scope()` 改写 `source_scope`，**不再碰 `category_id`**——旧值原样留着，
  出问题把筛选切回 `category` 就能回滚。
- `repo.upsert_items()` 入库时，`category_id` 落在六个合法口径里才同时写 `source_scope`，
  nyaa 的 `2_2` 一律写 `NULL`。
- `repo_list.list_torrents(scope=…)` 走 `source_scope = ?`；`row_level` 加上它，
  走慢路径窗口折叠（快路径会把整组筛空，7.67 ③ 踩过）。
- 前端 `feedQueryFrom(state, { scopeIsCat: isJavdb })`：JavDB 视图把 «分类» 发成 `scope`，
  其它视图仍发 `category`。`isJavdb` 为此从组件中部提前到 `fetchPage` 之前——
  发请求时就要用它决定参数名。

**踩的坑**：`upsert_items()` 的 `UPDATE` 里我把 `source_scope` 的新参数塞在了
`source_id` 之后，而 SQL 里它出现在 `title_src_hash=?` 之后。参数错位一位，
写进去的是标题哈希（40 位 hex）——本地 130 行脏数据。修法是把参数挪到
`thash, thash, thash, thash,` 之后，脏值一次性清掉：

```sql
UPDATE torrents SET source_scope = NULL
 WHERE source_scope IS NOT NULL
   AND source_scope NOT IN ('ranking','censored','uncensored','western','fc2','anime');
```

**实测**：`?scope=censored` → 968 条（`source_scope` 全 `censored`）、
`?scope=fc2` → 67 条、`?category=2_2` → 3017 条且 `source_scope` 全 `NULL`、
`?source_id=12`（JavDB 源）→ 114 条（`censored` 与 `ranking` 混排，符合该源的采集口径）。
测试 `test_upsert_keeps_site_scope_apart_from_nyaa_category` 同时断言
「`censored` 写进 `source_scope`」与「`2_2` 只留在 `category_id`」，全套 **365 passed**。

### 7.79 一次「完成」不该算一次下载：台账批处理与发布流水线

下载页每 3 秒轮询一次 qBittorrent。原实现里，凡是 `progress >= 0.999` 且本地台账已有的任务，
每轮都调一次 `notify.mark_completed()`：先无条件 `record_code_for()`，而 `record_code` 的 UPSERT
会 `times = times + 1`、`last_at = now`。结果是——**同一个任务在 qBittorrent 里挂一天，台账就被写了两万多次**，
`times` 毫无意义，`last_at` 一直变；首页 facets 的缓存键里正好有 `MAX(last_at)`（`api/categories.py`），
30 秒的缓存实际每 5 秒就失效一次。

改法是把「完成」当成状态迁移，不是一次新下载：

- `repo.complete_downloads(hashes)`：一条 `UPDATE download_log ... WHERE status IN ('added','exists')`
  加一条 `UPDATE downloaded_codes SET status='completed', finished_at=COALESCE(...)`，
  **不碰 `times` / `last_at`**，返回真正迁移的行数，天然幂等。
- `repo.known_hashes()`：400 一批查存在性，替掉下载页逐条 `repo.get()`。
- `repo.mark_removed_many()`：删除/消失同样一次写完。
- `notify.mark_completed_many()` 与 `api/downloads.py:_sync_ledger()` 把一轮对账压成 1–2 条写语句；
  qBittorrent 列表本身仍有 5 秒缓存，前端 3 秒轮询只读缓存。
- 下载页对账、维护统计/清理/VACUUM、备份、feed 重建一律 `asyncio.to_thread`；`/api/feed` 与
  `/api/codes/{key}` 的整段同步查询也挪进线程，避免 10–46ms 的 DB 读卡住事件循环。

顺带修掉的几处小账：

- `settings_store.get_all()` 每次全表 SELECT + 逐行 `json.loads`，`health.snapshot()` 一次要读 16 遍
  （实测 10.4ms 里约 8ms 花在这）。现在有进程内快照，`set_many()` 主动失效；`_fernet()` 按
  `(mtime, size)` 缓存密钥，`auth._sign_key()` 同理。
- `/covers`、`/gallery`、`/assets` 之前只有 ETag/Last-Modified，每张封面都要一次 304 往返。
  现在 `/assets` 是 `immutable` 一年，封面/图集 24 小时 + `stale-while-revalidate`；首页 HTML 仍然 `no-store`。
- 会话 Cookie 在反代后加了 `Secure`（`auth.cookie_secure=auto`，看 `X-Forwarded-Proto`），
  并且只信任 loopback/私网对端发来的 `X-Forwarded-For`（`auth.trust_proxy=auto`）。
- SQLite 页缓存从默认 2MB 提到 32MB（`SUK_SQLITE_CACHE_MB` 可调）：本机 `min_size=2G`
  慢路径 39.9ms → 33.6ms（约 -16%），`all_versions` 之外的列表不受影响。

发布脚本（生产只在远端跑，本地只构建/验证）：

| 脚本 | 用途 |
| --- | --- |
| `scripts/release.sh TAG` | 构建并推送 `nick404/suk:TAG` + `latest`，打印远端 digest |
| `scripts/upgrade.sh TAG` | SSH 到生产：显式 `pull TAG` → 本地 retag `latest` → `compose up` → 等健康检查，失败自动回滚 |
| `scripts/rollback.sh` | 回到 `.suk-previous` 记录的上一版 |
| `scripts/verify.sh [IMAGE]` | 本地临时数据目录起容器，验健康检查、安全头、首页与列表路由 |
| `scripts/bench_feed.py` | 直接量 `list_torrents + serialize` 的 p50/p95，容器内可跑 |

`docker-compose.yml` 的镜像改成 `${SUK_IMAGE:-nick404/suk:latest}`，本地与远端可以用同一个文件、
不同的环境变量。`upgrade.sh` 坚持「先按日期 tag 拉、再 retag latest」，因为直接 `pull latest`
拿到旧 manifest 的事故已经发生过一次（见 `docs/DEPLOY-REMOTE.md` 第 7 节）。

仍未做：`FeedPage.tsx` 的 hook 拆分（43 个 `useState`）需要先有组件级交互测试，
而仓库目前只有纯函数测试；这一项继续留在待办里，不用「拆了但没测」换行数。

### 7.80 列表稳定性、下载徽标与封面：三个「看不见的错位」

这一轮修的三个问题都不是性能，而是「状态变了、视图没跟上」。

**滚动时旧内容回到顶部。** 静默刷新（`AUTO_REFRESH_MS = 60s`）原来是
`[...result.items, ...prev.filter(不在 result 里)]`：服务端第一页的组成一旦变化
（`hide_viewed` 因为「已读至此」开启而过滤掉前几条），`prev` 里已经在屏幕上的条目
就会被搬到列表最前。现在 `mergeTopItems()` 只把**新** infohash 插到最前，已有条目的
相对顺序不动；用户已经离开顶部（`scrollY > 200`）时连插入都延后，只挂一条
「有 N 条新内容」的 sticky 横幅，点了才回顶并入。

**「已读至此」把列表抽空。** 旧实现标记后立刻 `setItems(filter)` + `setTotal(-n)`，
还顺手打开「隐藏已浏览」。列表从 48 条变成 30 条，滚动位置、游标、`loaded` 全部对不上，
下一次触底拿到的第 N 页其实接在旧数据后面。现在只把 `viewed` 置真，不删条目、不改总数；
隐藏与否交给筛选条件自己决定。

**筛选变了但滚动没回顶。** 回顶 effect 的依赖漏了 `hideViewed` / `showDownloaded`，
换筛选后列表从第一页重来、视口却停在上一屏底部。现在回顶和清列表在同一个分支里，
依赖统一走 `filterSig`。

**虚拟块的 key。** `key={index}` 意味着「序号 3」永远是同一块；前面插入一条后，
块内容整体换掉而组件不重建，高度缓存还停在旧值，往回滚就会跳。现在 key 取块首
infohash，高度按 id 记在 `Map` 里。

**下载徽标为什么总是「已添加过」。** qBittorrent 下完会按 seed 规则自动删任务，
而进度只在任务列表里能读到：任务一消失，`download_log.status` 往往是 `removed`，
`finished_at` 也没观测到。于是：
- `download_log.progress` 落库（`set_download_progress`，只增不减），下载页每轮把
  `progress` 写进去，任务被删后它是唯一的完成证据；
- `downloaded_codes.last_at` 不再在 `mark_removed_many` 里刷新——它同时是
  「隐藏已下载」的时间边界，刷新会让本应隐藏的番号在会话中途冒出来；
- 前端默认 `showDl = true`（存储键升到 `suk.feed.filters.v2`），否则后端整条过滤，
  徽标根本没机会出现。徽标状态：`completed`/`progress >= 0.999` → 已下载；
  `removed` + 完成证据 → 已下载过；剩余 → 已添加过；`0 < progress < 1` → 百分比。

**封面为什么是广告和封底。** 旧 `_best_image()` 按像素面积取最大，只排除 <8000 面积。
600×404 的 DMM 包装图面积 242k，一定压过 300×400 的正封（120k）；300×250 的
candy.ai / dating 广告也轻松过门槛，同一张图被 484 个番号复用。现在：
- `_score()` 竖版优先（`h/w >= 1.2` tier 3，方图 tier 2，横图 tier 1）；
- `cover_hash` 落库，`repo.banner_hash()` 发现同一张图被 ≥5 个番号复用就跳过；
- 前端对 `cover_w / cover_h > 1.2` 的图用 `object-fit: contain`，不再裁掉大半。

存量用 `scripts/repair_covers.py` 重抓（只打回 pending 再走正常流程）：

```bash
PYTHONPATH=backend python3 scripts/repair_covers.py --dry-run
PYTHONPATH=backend python3 scripts/repair_covers.py --only banners --limit 500
```

**抓取全面性。** sukebei RSS 一页最多 75 条，原来只抓第一页。新增
`feed.nyaa_pages`（默认 2，范围 1–3），按 `?p=N` 翻页并按 infohash 去重；
`peers` 补种优先给 `seeders = 0` 的行，单轮上限从 400 提到 800。
补记（2026-11-25f）：`readFeedState()` 里布尔项原来写 `Boolean(stored.showDl)`，
localStorage 里没有这个键时得到 `false`，`FEED_DEFAULTS.showDl = true` 根本没生效——
徽标不显示的第一层原因在这里，已统一改成 `stored.x ?? FEED_DEFAULTS.x`。

补记（2026-11-25j）：封面 URL 现在带 `?v=<cover_hash>`。修图脚本会把同一个
`<infohash>.webp` 删掉重下，文件名不变而内容变了，24h 的 `max-age` 会让浏览器
继续拿旧图——加版本参数才能真正刷新。另外 `img.onError` 会退回渐变占位块，
不再显示破图标；`--only javdb` 用已登录 Cookie 搜 JavDB 补「DMM 没有、描述也没图」
的番号（FC2/素人系列命中率低，普通番号约三成）。

### 7.81 去掉「已读至此」，下载一次点击就发

「已读至此」原本是给「扫一屏、标一屏」用的，但它紧挨下载按钮，手机上误触率
高于使用率；而且它一次会标几百条 + 删本地封面，误触后不可逆。现在整颗按钮
从前端移除（`/api/feed/read-upto` 接口保留，前端不再调用）。

下载按钮的两道确认也一起去掉：手机端「确认下载？」二次点击、以及同番号已下过
时的 `window.confirm`。实测这三层叠加正好是「点三次才进 qB」。现在一次点击
直接 `POST /api/downloads`，重复下载的提示只留在卡片徽标上（「⚠ 同番号已下过」），
不再打断操作。

单列模式还有一处比例问题：横版封面塞进 2:3 容器后 `contain` 会在上下各留
一条黑边，列数越少黑边越大。现在 `.grid.density-1 .cover.wide` 直接用图片
自身的宽高比做容器比例（行内 `--cover-ratio`），横图铺满、不再留黑边；
多列仍保持 2:3 的统一卡片高度。

### 7.82 细节层：让状态自己说话（2026-12-01c）

这一轮不加功能，只把「用户要自己猜」的地方补上。

**筛选摘要。** 手机上的「筛选 · 1」曾经常亮：`activeFilterCount` 把默认开启的
`showDownloaded` 也算进去了。现在筛选摘要只有一个来源 `feedFilters.activeFilters()`，
只列非默认项，`showDl` / `viewed` 这类反向开关按「关掉才算筛选」处理。摘要条上的
每个 chip 可单独点掉，末尾「清空筛选」一次回默认；空态里也放了同一个入口。

**列表三态。** 首屏失败、加载更多失败、空结果以前共用一条 `error`，加载更多一失败
会把已经加载出来的卡片顶掉。现在 `moreError` 独立，底部只显示「加载失败 · 重试」；
首屏错误带重试按钮；骨架屏改成真实 `.cover` 结构，不再用 `gridRowEnd: span 26`
撑高度。

**卡片信息。** 后端早就下发了 `upcoming` 和 `download_progress`，卡片现在分别显示
「未发售」徽标和封面底部进度条；下载中不再只有一个静止的「已添加」。

**下载页。** 加 `all/active/done/paused` 分段筛选（带计数）、全部暂停/继续、
删除文件与移除任务前确认；进度条按 paused/done/bad 换色，行本身也带状态色。
以前 3 秒轮询里一个失败任务就能让整页看起来像坏了。

**设置页。** 表单与载入快照逐字段比较得出 `dirty`，保存条吸底并变粉；
未保存时切 tab / 关页面都会被拦一次。以前改完设置点别的 tab，改动直接丢。

**全局。** 顶栏品牌区从 `div` 改成按钮（键盘可达），加 skip link、按 tab 改
`document.title`、页脚只在配置了 qB 地址时显示；登录页错误加 `role=alert`、
密码可显示/隐藏、失败后清空输入。

**响应式与可访问性。** `:root` 补 `--ok/--warn/--danger/--focus/...` 六个令牌；
全局 `:focus-visible` 粉圈；`prefers-reduced-motion` 下关闭动画与位移；
900px 的固定两列改成 760px 以下才固定两列，900px 平板回到 auto-fill 三列
（实测 3×274px，一屏能看到完整一行卡片）。移动端「评分」下拉不再被
`.site-select{order:-1}` 顶到「源」标签后面。

验证：`pytest` 389 passed、`vitest` 33 tests、`tsc --noEmit` 干净、
`npm run build` 成功；Playwright 在 1400/900/390 三档截图无 pageerror，
chip 增删与设置页 dirty 拦截均按预期。

### 7.83 视觉基线：先统一语言，再谈细节（2026-12-02a）

上一轮补的是「状态」，这一轮补的是「秩序」。`styles.css` 里有 15 种字号、64 种
padding 组合、84 种背景色、19 种阴影、4 段重复的 640px 媒体查询——每个页面都
能看，但放在一起不像一套东西。

**先立 token。** `:root` 现在有间距（4/8/12/16/20/24/32）、字号（11/12/14/15/18/22）、
圆角（8/12/16）、控件高度（30/34/38）、中性 5 阶、语义色（accent/ok/warn/danger）
和两级阴影。页面不再各自发明 13px/17px/9.5px；正文统一 14px，辅助 11–12px。

**顶栏。** 固定 56px 三区布局，900px 不再换行；「遮罩 / 退出」收进 `⋯` 菜单
（点外关闭、Esc 关闭、`aria-expanded`）。品牌副标题在手机上隐藏，导航改由底部
tab 承担。

**页宽与页头。** 列表 1560、下载 1200、规则 1040、设置 1100；新增 `PageHeader`
（标题 / 说明 / 动作），下载、规则、设置三页共用，右侧不再留 500px 空白。

**列表。** 工具栏只留搜索 + 排序 + 做种 + 体积 + 时间 + 「筛选」；年份、列数、
显示已下载、所有版本、隐藏已浏览、标题语言、抓取、复制链接都进弹出层。桌面是
锚定面板，手机是底部 sheet（遮罩 + 吸底「完成」），手机上只保留排序，其余全在
sheet 里，避免横向滚动条里藏半个控件。筛选 chip 仍可单条撤销。

**卡片。** 标题 13.5px 两行、元信息 11px、底部操作收成一行（时间在左，详情/下载
在右）；「已添加」从绿色发光 + 顶部条改成一条绿边；hover 抬升只在有鼠标的设备
生效。

**详情。** 左栏 300px 粘性封面 + 「发送 / 复制」并排，打开原页面与翻译降为文字
链接；3×3 描边统计盒改为两列 key-value 行；infohash 收进带标签和复制按钮的一行；
图集从 120px 竖图改为 140px 方图。

**下载 / 规则 / 设置 / 登录。** 下载行 48px 缩略图、4px 进度条、状态筛选与计数；
规则页用页头 + 卡片；设置页改 180px 竖向粘性目录（≤900px 变横向滚动 + 右侧渐隐），
保存条吸底但页面留 150px，不再盖住最后一个字段；登录卡片统一 token，且删掉了
「默认 adminadmin」这段已经过期的提示。

验证：`pytest` 389 passed、`vitest` 33 tests、`tsc --noEmit` 干净、
`npm run build` 成功；Playwright 在 1400/900/390 三档遍历列表、筛选 sheet、详情、
下载、规则、设置，无 pageerror、无横向溢出；`/` 聚焦搜索、chip 增删、设置页
dirty 拦截均按预期。

### 7.84 横版封面不再留边：宁可裁，不要带（2026-12-02b）

生产库 18,034 张可用封面里有 14,524 张是横图（80%）：600×404 6,537、
600×402 1,571、600×338 1,265……来源多是 DVD 封底和第三方站的整页截图，
不是 2:3 海报。

卡片是 2:3 的竖格，横图 `object-fit: contain` 必然在上下留两条边。上一版用
同一张图放大模糊去填，但 `.cover-main.wide` 的 `background:#0b0b0f` 是不透明的，
把模糊层整个盖住，线上看到的仍是纯黑边；即使去掉底色，模糊填色在深色封面上
依旧像两条带子，边缘还有明显接缝。

这一版改成 `object-fit: cover` + `object-position: center 32%`：横图铺满卡片，
按中心裁掉左右，信息流里不再出现任何横向留白。代价是 DVD 封底两侧的文字会被
裁掉，但缩略图的第一眼是「一张完整的封面」，不是「一张被黑边夹住的图」；详情
弹窗仍显示完整原图。单列模式继续按图片自身比例铺满，不受影响。

顺带修了 `.reveal`（显示/隐藏封面）被 `.cover-main` 盖住、鼠标点不到的问题：
`.reveal` 补 `z-index:4`，`.cover-badges` 补 `z-index:3`。

验证：`vitest` 33 tests、`tsc --noEmit` 干净、`npm run build` 成功；本地用
600×404 的 GAS-549 封底与 300×400 竖图对比截图，横图无留白、竖图不变；
Playwright 点击第一张卡片的「显示」后 `masked` 从 7 降到 6。

### 7.85 卡片上补一行「发布时间」（2026-12-02c）

种子库卡片以前只在底部显示一个相对时间（「3 小时前」），而且 `.card-time`
在 ≤760px 被 `display:none` 直接隐藏——手机上完全看不到发布时间，桌面也只能
看到「多久前」，看不到具体是哪天。

现在标题下面固定一行：`26-12-01 21:16 发布`（上海时区，两位年，等宽数字）。
nyaa 的 `published_at` 是上传时刻，标「发布」；番号站优先取 `site_release_at`
（站点发售日），标「发行」。`title` 里保留完整时间 `2026-12-01 21:16:00`。

桌面底部的相对时间保留，用来快速判断新鲜度；手机底部仍然隐藏，但标题下的
绝对时间不受影响。新增 `format.compactDateTime()` 与两个单测。

### 7.86 JavDB 视图里的 nyaa 链接：归属对了，展示没跟上（2026-12-02d）

现象：在种子库把源切到「JavDB · 有码新片」，卡片仍然链到
`sukebei.nyaa.si/view/...`，看起来像抓串了源。

数据层其实没有串：同一个 infohash 可能先在 nyaa 入库，之后 JavDB 列表里也
出现同一条磁力，`source_items` 会同时记下 `(nyaa, hash)` 与 `(javdb, hash)`。
问题在展示层——`torrents.view_url` 只存「第一次见到它的源」，JavDB 视图直接
把它序列化出去，于是标题和链接都是 nyaa 的。

修复：

- `source_items` 增加 `title`、`url`，入库时按源记下「本源看到的那一份」；
- `repo_list` 的站点视图按 `(source_id, infohash)` 取回本源标题/链接；
- `serialize()` 在站点视图里用它们覆盖 `title` / `view_url`，并把
  `source_kind` 覆盖成本源类型（卡片因此显示「发行」而不是 nyaa 的「发布」）；
- 老映射没有 url 时回落到 `https://javdb.com/search?q=<番号>`，至少不会把
  人带回 nyaa；
- 迁移时从 `code_ratings.url` 回填一批历史详情页（生产 6,652 条 JavDB 映射里
  补回 6,415 条，剩 237 条走搜索页兜底）。

验证：新增 `test_site_view_presents_site_title_and_url_not_nyaa`（本源标题/链接、
无源视图仍用首见链接、缺 url 时回落搜索页）；pytest 390 passed。

### 7.87 源码仓库与发布同步（2026-12 起）

源码：<https://github.com/DaDaDa12138/suk-tor>（`main`）。

每次发布按同一顺序走，保证「源码 tag / 镜像 tag / GitHub Release」三者对齐：

1. 本地跑 `pytest`、`vitest`、`tsc --noEmit`、`npm run build`；
2. `git add -A && git commit`，`git push origin main`；
3. `git tag -a v<版本> -m "<版本>: <一句话>" && git push origin v<版本>`；
4. `gh release create v<版本> --title "<版本>" --notes "<变更摘要>"`；
5. `TAG=<版本> PUSH=1 scripts/release.sh <版本>`，再 `scripts/upgrade.sh <版本>`。

镜像 tag 与源码 tag 使用同一个版本号（如 `2026-12-02e` / `v2026-12-02e`），
回滚时源码与镜像都能定位到同一份代码。

### 7.86 站点视图查询、内存与前端状态：把「结构问题」拆开（2026-12-03a）

**站点视图 90ms → 33ms。** 慢在窗口函数 `ROW_NUMBER() OVER (PARTITION BY code_key ORDER BY ...)` 先把整行 `t.*`（含 payload、简介等大字段）物化一遍，再折叠。改成窄窗口：子查询只取 `rowid/infohash/code_key/source_id` 与排序键，折叠出前 48 个 `rowid` 后再 `JOIN torrents` 取大字段。窗口里每行从几 KB 降到几十字节，p95 从 111ms 降到 49ms。默认视图与 `all_versions` 不走窄路径，数字不变。

**源归属用 JOIN 而不是 EXISTS。** `WHERE EXISTS(SELECT 1 FROM source_items ...)` 每行一次探测；改成 `JOIN source_items si ON si.infohash=t.infohash AND si.source_id=?`，一次索引查找同时完成过滤与取数。

**内存：先确认来源，再动手。** 生产 python 312MB / HWM 345MB，但 maps 里没有 onnx/numpy/opencv，`ddddocr` 在镜像里 import 失败（缺 cv2），所以 OCR 不是常驻来源。heap 77MB，另有 48/45/45MB 匿名映射——glibc arena 在封面解码这类重活后不归还。对策是 `MALLOC_ARENA_MAX=2`、`MALLOC_TRIM_THRESHOLD_=131072`，并在封面 worker 每 50 张、`rebuild_primary()` 后、每日维护时调 `malloc_trim(0)`。重启后 10 分钟稳定 145MB 左右，`/api/metrics` 新增 RSS/HWM 两个 gauge，`/api/health` 的 `process` 段可直接看。

**FeedPage 1143 → 581 行。** 43 个 `useState` 里，筛选条件归 `useFeedFilters`（防抖、URL/localStorage 回写、popstate 还原），列表分页归 `useFeedPagination`（游标、序号作废旧请求、静默合并只插新、筛选签名变化清空回顶）。`FeedToolbar` 拿走整块工具栏与筛选面板。回调通过 ref 保持稳定，避免父组件内联箭头函数让首屏 effect 反复触发。

**测试从「能跑」到「能改」。** vitest 加 jsdom + Testing Library，新增 `useFeedFilters` 4 个、`useFeedPagination` 4 个、`FeedPage` 2 个（首屏参数、筛选面板勾选后重新请求），共 45 个。GitHub Actions 两个 workflow：`ci.yml` 跑 pytest/vitest/tsc/build，`release.yml` 在 `v*` tag 上构建并推送镜像。

### 7.88 全盘审查：五个真实运行 bug 与两条写放大路径（2026-12-03b）

生产日志里只有三类高频告警，但顺着它们查下去，实际有五个独立的运行 bug：

1. `maintenance.py` 用了 `mem.trim` 却没导入 `mem`，每 6 小时抛一次
   `name 'mem' is not defined`；维护本身在异常前已执行，所以数据没坏，但
   健康页永远看不到 trim 的效果。
2. `sites_javdb.py` 的异常分支调用 `logger`，模块却从没定义 logger。只有在
   「位次回写失败」或「评分保存失败」时才触发，平时不显形。
3. `gallery.worker_loop` 的异常处理给 `FAILED`/`LAST_ERROR` 赋值却没写
   `global`，图集失败时会变成 `UnboundLocalError`，真正的失败原因被吞掉。
4. `videofilter` 把 qBittorrent 的 404（任务已被自动清理，正常竞态）写进
   `LAST_ERROR` 后从不清理，健康页因此长期显示一条早已不存在的错误。
5. 曾怀疑 `Dockerfile` 用 `--no-deps` 装 ddddocr 导致生产 OCR 不可用；实测
   `javdb_auth._model()` 塞的空 `cv2` 模块足以跑 `classification()`（`ocr_ready`
   为 false 只表示模型还没懒加载），因此不加 OpenCV，保持镜像体积不变。

两条写放大：

- `set_peers` 每轮把 800 条种子的 seeders 逐条 UPDATE，却不重算
  `is_primary`；同番号代表行因此可能不是做种最多的那条（生产实测 2 行漂移）。
  新增 `set_peers_many`：一批 `executemany`，再用 `primary_key` 索引重算
  受影响番号；`sync_qbit` 也改走批量。
- `feed` 每轮结束后全表重算 `is_primary`：22k 行时先写 0 再写回，约 500ms
  写事务，恰好卡住同时进来的首页只读查询（日志里 500–700ms 的慢查询）。
  改成临时表选赢家、只更新状态变化的行，并且不再每轮跑；启动时校准一次，
  写入路径继续增量维护。

审查还补了两处前端行为：筛选面板现在支持 Escape 关闭（此前只能点遮罩，
键盘用户会被透明遮罩挡住卡片）；只有一页结果时 `loadFirst` 直接置 `done`，
不再等触底后多请求一次 page=2。

验证：pytest 399 passed；vitest 45；`tsc --noEmit` 干净；build 成功；
本地 Playwright 1400/390 无
pageerror、无横向溢出，滚动 96 条无重复，切换排序后回到第一页 48 条。

### 7.89 慢查询的最后一层：补历史在数「列表」，而不是数「条目」（2026-12-03d）

7.88 去掉了每轮全表 `rebuild_primary`，但生产仍每 10 分钟出现一次
`slow query list_torrents 489–544 ms (q='' sort=date page=1 limit=1)`，
时间点紧跟在 feed 日志之后。

`SUK_SQL_TRACE=1` 把一次默认查询拆开：count 84ms、rows 0.8ms——`limit=1`
只省了取行，省不掉 count。继续追调用方，`feed.backfill()` 里的 `total()`
才是元凶：

```python
_rows, count = repo.list_torrents(page=1, limit=1, source_id=...)
```

补历史只需要知道「这个源已经抓了多少条」，却走了一遍带版本折叠、下载过滤、
`source_items` JOIN 的列表查询。抓取刚写完，页缓存是冷的，30–90ms 就放大到
500ms，慢查询告警是 feed 自己打出来的，不是用户请求被写锁挡住。

修复：

- 新增 `repo.source_item_count(source_id)`：`SELECT COUNT(*) FROM source_items
  WHERE source_id=?`，走 `(source_id, infohash)` 主键，0.1ms 量级；
- `feed.backfill()` 改用它，补历史进度按「源条目数」算，不再碰列表查询；
- `repo_list` 的默认 count 增加 `fast` 分支：没有行级条件时
  `COUNT(*) ... AND is_primary=1`，利用「每个番号恰好一行主行」，不再
  `GROUP BY` 扫全表；`hide_downloaded` 补进 `row_level`，避免行级过滤被误判；
- `upsert_items` 把标题更新从每轮字段 UPDATE 里拆出来：只有标题真的变了才写
  `title`，避免 `torrents_fts_au` 每轮重建 trigram；`source_items` 的 UPSERT
  也跳过 title/url 没变化的行。

本地 22k 副本：`upsert_items` 144 行从 18–25ms 降到稳定 10ms；
`list_torrents(limit=1)` 的 count 从 84ms 降到 30ms（默认过滤仍要按番号挡
已下载），补历史那条查询降到 0.1ms。pytest 400 passed。


### 7.90 「最新发布」到底是谁的时间：源站上架 vs 番号发售日（2026-12-04）

用户反馈默认列表不是按源站发帖时间排。查下来是三套时间被混用了：

- nyaa 的 `published_at` 来自 RSS `pubDate`，是真实上传时刻；
- JavDB 列表页只有番号的发售日，`published_at` 实际是发售日；`site_rank_at`
  是这一轮抓取的时间；`first_seen` 是第一次入库的时间；
- 旧 `sort=date` 用 `published_at`，所以一部十年前的老片只要今天被 JavDB
  顶上来，就会按「十年前」排到列表深处；反过来，发售日新的片会排在真正
  刚发的种子前面。

修复：新增 `torrents.source_posted_at` 与 `source_items.posted_at`。

- nyaa：`source_posted_at = published_at`；
- 番号站：`source_posted_at = first_seen`（首次看到它的时刻），
  `source_items.posted_at = 本源第一次看到它的 `first_at``；
- 迁移 `migration.source_posted_at` 一次性回填；新行由 `repo._posted_at()`
  写入，`source_items` 的 `ON CONFLICT` 不刷新 `posted_at`，保持「第一次」；
- 默认 `sort=date` 改为 `source_posted_at DESC`，同批再按站点位次、rowid；
  站点视图用 `source_items.posted_at`；
- 去掉前端「切到番号站就自动改成最近收录」的两处逻辑：它会把用户明确选择的
  「最新发布」改掉，也是默认排序看起来不对的另一半原因；
- 序列化增加 `posted_at`；卡片显示「发布/收录」，番号站额外显示「发行」；
  详情页增加「源站上架」行。

索引：`idx_torrents_posted`、`idx_torrents_primary_posted`、
`idx_si_source_posted`。22k 生产副本迁移 337.7ms；默认查询 rows 47ms→1.5ms，
count 23–33ms，总 26–36ms；JavDB 源视图按 posted 排序正常。

新增 `backend/tests/test_z_posted_sort.py`：JavDB 发售日十年前、今天首次看到，
nyaa 100 秒前发布，默认顺序 JavDB 在前。pytest 401 passed。

### 7.91 JavDB 下载失败率高：不是「新种」的问题，是「没得选」和「没有 tracker」（2026-12-07）

用户反馈从 JavDB 发到 qB 的种子失败率很高。查下来不是单一原因：

- JavDB 详情页给的是裸磁力 `magnet:?xt=...&dn=...`，没有 `tr=`；`feed.build_magnet`
  只服务 nyaa/RSS 路径，JavDB 直接把站点磁力存进库。qB 加种后只能靠 DHT，
  新种在 DHT 里还没扩散，表现就是「一直 0 个 peer」；
- 旧 `rules.apply_new` 按**每个新 infohash** 逐条发送，同番号的 4K/中字/720p
  各发一遍；哪条先入库就发哪条，完全不看当前做种数；
- JavDB 的 `seeders` 入库时是 0，`peers` 的 scrape 也只覆盖一部分条目，
  规则命中时没有「发送前确认」。

修复分三层：

1. **入库前硬过滤**：JavDB 超过 20 GiB 的版本在 `feed._drop_oversize` 直接丢掉，
   不写 `torrents`，也不进规则匹配；15 GiB 以下优先。
2. **同番号聚合选优**：新增 `backend/app/selector.py`。对同 `code_key` 的候选
   （1–20 GiB；没有番号的 JavDB 行按 `h:<infohash>` 单独成组）做一次实时 scrape，只保留 `seeders >= 1` 的候选，按
   `(seeders, completed, 是否 ≤15 GiB, size, published_at)` 排序；`rules.apply_new`
   对 JavDB 按番号分组，只把排名第一的活种交给 qB。没有活种时记 `dead`，
   不发。
3. **补 tracker**：`rules._magnet_for` 与 `api/downloads.py` 对 JavDB 裸磁力
   调用 `feed.build_magnet`，补上公共 tracker；不改 infohash，不影响已有任务。
   手动下载同样先实时 scrape，没有活种返回 409，不再把死种交给 qB；
   超过 20 GiB 返回 400。

另外，选择只看**这一轮 scrape 到的结果**，不再拿库里的旧 `seeders` 兜底：
上次还活着、现在已经死的种子不会被重新发出去。

验证：新增 `backend/tests/test_selector.py`（体积边界、活种排序、同番号只发一条、
全死不发）与 `test_feed.py::test_javdb_oversize_versions_are_dropped_before_upsert`；
pytest 410 passed。生产副本抽样：KTB124 19 GiB 仍有 29 个做种；ABW153 当前所有候选 scrape 均为 0，
按新逻辑不会发送。

### 7.92 队列只有一条时，先解决「堵住」而不是继续选种（2026-12-07）

生产 qB 的 `max_active_downloads=1`、`max_active_torrents=3` 不变，39 个任务里
37 个在 `queuedDL`，唯一 active 的那个 0 进度、0 peer。此时继续优化选种没有
意义：后面的活种根本轮不到。

新增 `backend/app/stallguard.py`：

- 只看 `qbit.category`（生产 `suk`）里的 `downloading/metaDL/stalledDL`；
- 进度连续 30 分钟没有增长、`num_complete + num_incomplete == 0`、`dlspeed == 0`
  才 `torrents/stop`，不删除任务；
- 停止后写 `download_log.status='stalled'`，前端卡片标「⚠ 已停滞」，用户可手动恢复；
- `qbit.stall_minutes` 默认 30，0 = 关闭；设置页可改；
- 每轮最多停 3 个，避免一次抖动把队列清空。

另外新增 `GET /api/codes/{code_key}/live`：对同番号 1–20 GiB 候选实时 scrape，
返回 seeders/leechers/completed；版本弹窗点「检测活跃度」后按实测做种排序并标
「推荐」，缓存 5 分钟。这样手动发送前至少能看见当前谁真的活着。

验证：`backend/tests/test_stallguard.py` 3 个、`test_api.py::test_code_live_sorts_by_live_seeders`、
`test_ledger.py::test_stalled_task_can_still_complete_after_manual_restart`；
pytest 415 passed；vitest 45；tsc 干净；build 通过。

### 7.93 死种不丢弃：候补表 + 定期复检 + 活跃后补发（2026-12-08）

上一版对 JavDB 裸磁力做发送前实时 scrape，没活种直接 409。问题是「现在没活种」
不等于「永远没有」：老种可能过几天重新有人做种，用户却已经看不到这条请求了。

新增 `backend/app/deferred.py` 与表 `deferred_downloads`：

- 手动发送时实时 scrape 不到做种，先把 infohash、番号、标题、体积、payload_key
  落表，返回 409 并说明「已登记候补」；不再直接丢掉。
- 后台 `deferred.loop` 每 60 秒扫一次到期记录，用 `selector.live_stats` 重新
  scrape；只有 `seeders >= qbit.deferred_min_seeders`（默认 2）才补发。
- 补发前再做一次同番号已下载、qB 已有任务/同 payload 去重；补发时补公共
  tracker，记 `download_log` 与 `downloaded_codes`，然后标记 `sent`。
- 仍无活种则按 2 倍退避重排，最长 6 小时；超过 `qbit.deferred_days`（默认 7 天）
  或体积不在 1–20 GiB 的记录标记 `expired`。
- 每轮最多补发 2 条，避免一次性把 qB 队列灌满。
- 设置页 qB 面板可开关、调做种阈值、复检间隔与保留天数。
- 下载页新增「待补种」面板：显示当前做种、复检次数、下次时间，可立即复检或取消。

接口：`GET /api/deferred`、`DELETE /api/deferred/{infohash}`、
`POST /api/deferred/{infohash}/retry`；`/api/health` 增加 `deferred` 统计。

验证：`backend/tests/test_deferred.py` 3 个（到期、活跃补发、死种退避）、
`test_downloads_javdb.py` 断言 409 后已登记；pytest 418 passed；vitest 45；
tsc 干净；build 通过。

### 7.94 死种候补的可见性：列表按钮直接显示「已登记」（2026-12-08）

候补表有了，但列表页原来仍显示「下载」，用户会以为没登记、反复点。现在：

- `repo_list` 的外层查询给每行带一个 `deferred_waiting`（`deferred_downloads.status='waiting'`），
  `serialize()` 输出 `deferred`；
- `TorrentCard.downloadBadge()` 看到 `deferred` 就返回「⏳ 已登记 / 已登记」并禁用按钮，
  hint 说明后台会定期复检；
- 手动发送返回 409 时，`App` 不只 toast，还给当前卡片打 `deferred` 补丁，
  不重拉列表、不跳滚动位置；
- 同番号其它版本不会被误标成「已登记」，只有用户实际点过的那一条。

### 7.95 撤销自动 qB 操作：只保留「用户点击下载」（2026-12-10，后由 7.96 收窄）

需求很明确：除了用户在页面点「下载」把种子推给 qBittorrent，后端不要再
自己改 qB 的状态；前端下载任务页仍然可以只读轮询、显示进度。

移除的自动写入点：

- `stallguard`：不再有「连续 N 分钟无进度就 stop」的后台循环；`stallguard.py`
  与对应设置项、测试一并删除。历史 `download_log.status='stalled'` 仍能显示。
- `deferred`：保留死种候补表，但删除 `tick/loop/_send_one`，不再自动补发。
  下载页的「待补种」改为手动「重试发送」，点击后走 `POST /api/downloads`，
  仍然先实时 scrape，确认有做种才加种。
- `videofilter`：不再启动 `video-filter` 循环，也不再提供 `/filter-all` 与
  `/{infohash}/filter` 手动过滤接口；qB 面板里的「只下视频 / 过滤广告视频」
  设置一并移除，避免 UI 承诺一个不会执行的行为。
- `rules`：`AUTO_DELIVER=False`。规则仍会匹配、写 `rule_hits`，但 `_deliver`
  直接返回 `dry`，不会创建 qB 客户端，也不会加种。
- `main`：启动时不再调用 `qbit.apply_global_limits()`；后台循环从 14 个减到 11 个。

保留的显式用户操作：手动发送、暂停/继续/删除、单任务限速、设置页保存。
这些都必须由用户点击触发；没有任何定时器会在后台写 qB。

前端：

- 列表卡片上的「已登记」不再是禁用按钮，改为「重试」；点击会重新检测并发送。
- 下载页「待补种」文案明确写「不会自动发送」，按钮为「重试发送」。
- 发送成功后清掉卡片的 `deferred` 标记，避免成功后仍显示「已登记」。

验证：pytest 416 passed；vitest 46；`tsc --noEmit` 干净；build 通过。

### 7.96 恢复自动过滤与自动补发（2026-12-10）

7.95 的「全部自动操作都撤销」执行得过宽。按实际需要收窄为：

- **自动停止不恢复**：`stallguard` 仍然删除，qB 队列不会被后台 stop。
- **自动过滤恢复**：`videofilter.filter_loop` 重新挂到 `main`，每 30 秒处理
  新任务；`/api/downloads/filter-all`、`/{infohash}/filter` 恢复；qB 面板
  恢复「只下视频 / 过滤小体积广告 / 阈值」。
- **自动补发恢复**：`deferred.py` 恢复 `tick/loop/_send_one`，`main` 重新挂
  `deferred.loop`；候补到期后用 `selector.live_stats` 复检，做种数达到
  `qbit.deferred_min_seeders` 才自动加种；2 倍退避、最长 6 小时、最多同时
  补发 2 条。下载页仍保留手动「重试发送」。
- **规则仍不自动投递**：`AUTO_DELIVER=False`，避免规则扫描把历史库里的
  种子重新灌进 qB。
- **启动仍不推送 qB 偏好**：`qbit.apply_global_limits()` 不在 lifespan 调用；
  只有设置页显式保存限速/并发时才写 qB。
- 设置恢复 `qbit.deferred_enabled/min_seeders/interval/days`，以及
  `only_video/drop_small_videos/small_video_mb/max_active/global_dl_limit`。

验证：`test_deferred.py` 3 个（到期、活跃补发、无活种退避）通过；
pytest 417；vitest 46；tsc 干净。

### 7.97 首次登录强制安全设置与活跃度缓存治理（2026-12-16）

- **首次安全设置**：`auth.ensure_defaults()` 在 settings 里持久化 `auth.setup_required`：
  新建默认密码或密码哈希缺失时强制为 true；旧库没有该标记时，仍在用默认密码则强制、
  已经改过密码则不强制（升级不锁死存量用户）。默认密码不再写入日志，日志只提示账号名。
  标记随 settings 落库，重启、备份恢复后状态一致。
- **接口闸门**：未完成设置时 `auth.guard` 对业务接口返回 403
  `{"detail":"请先完成首次安全设置","setup_required":true}`；只放行公开路径和
  `POST /api/auth/setup`。setup 只认登录 cookie、不接受固定口令；新用户名不能是 admin，
  新密码至少 6 位且不能等于默认密码或用户名；成功后原子写入用户名、密码哈希、
  `auth.setup_required=false`，递增 `auth.session_epoch` 并签发新 cookie，旧 cookie 立即失效。
  `/api/bootstrap` 在设置完成前不返回设置。
- **前端**：登录后 `/api/auth` 返回 `setup_required=true` 时停在「首次安全设置」页
  （新用户名、新密码、确认密码、显示/隐藏、校验、提交中、成功态），完成后才加载业务页面。
- **固定口令**：只接受 `X-Suk-Token` 或 `Authorization: Bearer`，移除 URL `?token=`，
  避免口令进入访问日志/Referer；`/api/metrics` 文档同步。
- **活跃度缓存**：`GET /api/codes/{code_key}/live` 保持 300 秒 TTL，增加 64 条上限与
  LRU 淘汰、过期清理；同一番号并发请求合并为一次探测（single-flight），全局探测并发限制为 4；
  `refresh=1` 也合并进行中的请求。
- 验证：pytest 433 passed；vitest 50 passed；`tsc --noEmit` 与 `pnpm build` 通过。
