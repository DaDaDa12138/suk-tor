# 远程主机部署（Docker Hub + OpenResty 反代）

本文记录 `suk.example.com` 这套实例的实际部署方式，照抄即可复现。

> 说明：本文中的 `suk.example.com`、`203.0.113.10`、SSH 端口 `22` 等均为示例占位符，请替换成自己的域名、IP 和端口。

| 项 | 值 |
| --- | --- |
| 主机 | `203.0.113.10`，SSH 端口 `22`，Debian 13 / x86_64 / Docker 26.1.5 |
| 镜像 | 生产按不可变 digest 部署（`nick404/suk@sha256:...`）；`latest` 仅作兼容，不作为生产来源 |
| 容器 | `suk`，只监听 `127.0.0.1:18787`，不直接暴露公网 |
| 数据 | 宿主机 `/opt/suk/data`（bind mount 到容器 `/data`） |
| 反代 | 1Panel 的 OpenResty 容器（`1Panel-openresty`），配置在 `/opt/1panel/www/conf.d/suk.example.com.conf` |
| 证书 | Let's Encrypt（certbot webroot），续期钩子自动同步到站点目录并 reload |

## 0. 不可变 digest 发布与回滚

- 本轮候选：[v2026-12-30a 发布说明](RELEASE-NOTES-v2026-12-30a.md)，基线为 [v2026-12-29a](RELEASE-NOTES-v2026-12-29a.md)。补齐刷新响应的 `outcome`，修正单源编号匹配、日期标题边界及启动时的来源键校正。无新增数据库结构迁移，也不会猜测回填历史错键。回退至 29a 有来源键改写风险，须落实 §13 的维护措施。镜像 digest、CI 结果、previous 与部署状态按实际结果记录。
- 正式镜像只由 GitHub Actions `Release image` 在完整 CI（backend / frontend / rust）通过后构建；workflow 拒绝移动已存在的 git tag 或镜像 tag，Release 记录 `nick404/suk@sha256:...`。本地 `scripts/release.sh` 只构建/推送 `candidate-<tag>-<epoch>` 候选，不覆盖正式 tag 或 `latest`。
- `scripts/upgrade.sh TAG EXPECTED_DIGEST` 必须提供 CI 发布 digest。远端 `release_remote.py` 校验 registry digest 与运行镜像 ID，使用 `SUK_IMAGE=image@digest docker compose up -d --no-deps --force-recreate --no-build suk` 部署（只重建 `suk` 服务、不启动依赖，避免带动同项目 `oneshot`），不使用可变 tag。
- 状态文件 `/opt/suk/.suk-release.json`（schema 1）保存 `current`/`previous` 的 `{tag,digest,image_id}`，并同步 `.suk-image`、`.suk-image-digest`、`.suk-previous`、`.suk-previous-digest`。同 tag 同 digest 视为重启，不推进 previous；同 tag 不同 digest 拒绝；新 tag 新 digest 在健康检查通过后才把 current 设为 previous。
- 回滚（`scripts/rollback.sh [TAG] [EXPECTED_DIGEST]`）只选择与当前 digest 不同的有效目标（previous 或显式 tag），要求 tag ≥ `MIN_SAFE_TAG`、先停服务并运行回滚安全闸（确认 `worker 已停止`）、按 digest 拉取并核对镜像 ID、健康检查通过后才提交状态。无可靠目标时停止服务并保留原状态，不猜测、不降到 `latest`。
- v2026-12-23g 的 `.suk-previous` 与 `.suk-image` 相同，旧文件不视为可信 previous。首次升级到 v2026-12-23h 时，从 `.suk-image`、运行容器与本地 tag 的 RepoDigests 推导 current，previous 置空；i 健康部署后 g 成为「不同的已验证上一版本」；j 健康部署后 i 成为 previous；k 健康部署后 j 成为 previous；l 健康部署后 k 成为 previous；m 健康部署后 l 成为 previous；n 健康部署后 m 成为 previous；o 健康部署后 n 成为 previous；p 健康部署后 o 成为 previous；q 健康部署后 p 成为 previous；r 健康部署后 q 成为 previous；s 健康部署后 r 成为 previous；t 健康部署后 s 成为 previous；u 健康部署后 t 成为 previous；v 健康部署后 u 成为 previous；w 健康部署后 v 成为 previous；x 健康部署后 w 成为 previous；y 健康部署后 x 成为 previous。h 已发布但未部署。在 i/j 之前不得把 f 或 g 当作已验证回滚目标，也不要手工改 `.suk-previous` 冒充证据。
- 迁移前仍使用旧库备份副本（`--network none`、`SUK_WORKERS=0`）做预检；回滚闸、worker 停止、CAS、旧候补治理与 fail-closed 策略保持不变。

## 1. 构建与推送

正式镜像只由 GitHub Actions `Release image` 在完整 CI（backend / frontend / rust）通过后构建并发布，发布记录带不可变 digest；不要从本地直接 push `latest` 或正式日期 tag。本地只构建/推送候选镜像：

```bash
cd /opt/projects/suk
scripts/release.sh <TAG>                 # 只产生 candidate-<TAG>-<epoch>，不覆盖正式 tag/latest
PUSH=0 scripts/release.sh <TAG>          # 只本地构建，不推送
```

镜像内是**前端已构建好的 dist + FastAPI**，跑起来不需要 Node。构建产物 185 MB，运行用户 `uid 10001`（entrypoint 会先把 `/data` chown 给它）。发布与远端升级流程见 §0、§13。

## 2. 远端拉起容器

`/opt/suk/docker-compose.yml`：

```yaml
name: suk

services:
  suk:
    image: ${SUK_IMAGE:-nick404/suk:latest}
    container_name: suk
    restart: unless-stopped
    init: true
    stop_grace_period: 20s
    ports:
      - "127.0.0.1:18787:8787"   # 只给本机反代用，公网走 443
    environment:
      SUK_DATA_DIR: /data
      TZ: Asia/Shanghai
    volumes:
      - ./data:/data
    extra_hosts:
      - "host.docker.internal:host-gateway"
    logging:
      driver: json-file
      options:
        max-size: "10m"
        max-file: "3"
```

```bash
mkdir -p /opt/suk/data
cd /opt/suk && docker compose up -d
curl -s localhost:18787/api/health
```

> **2026-11-25 修**：远端 compose 曾把 image 写死成 `nick404/suk:2026-11-24n`，
> 升级脚本 retag `latest` 后 `compose up` 仍然重建同一个旧 tag，容器健康检查也照样通过，
> 结果「升级成功」但跑的是旧镜像。现在 image 必须是 `${SUK_IMAGE:-nick404/suk:latest}`；
> `scripts/upgrade.sh` 以 `SUK_IMAGE=image@digest docker compose up -d --no-deps --force-recreate --no-build suk` 拉起容器，并比对运行中容器的 Image ID 与目标 digest 解析出的 image_id，不一致按失败处理。

## 3. 反向代理（1Panel OpenResty）

1Panel 的站点配置目录是 `/opt/1panel/www/conf.d`，证书目录是 `/opt/1panel/www/sites/<域名>/ssl`（容器内分别挂到 `/usr/local/openresty/nginx/conf/conf.d` 与 `/www`）。

```bash
mkdir -p /opt/1panel/www/sites/suk.example.com/{index,log,ssl}
```

先放一份**只监听 80** 的临时配置，把 ACME 校验目录指到站点目录，reload 之后签发证书：

```nginx
server {
    listen 80;
    listen [::]:80;
    server_name suk.example.com;

    location ^~ /.well-known/acme-challenge {
        allow all;
        root /www/sites/suk.example.com/index;
    }

    location / {
        return 301 https://$host$request_uri;
    }
}
```

```bash
docker exec 1Panel-openresty openresty -t && docker exec 1Panel-openresty openresty -s reload

certbot certonly --webroot -w /opt/1panel/www/sites/suk.example.com/index \
  -d suk.example.com --non-interactive --agree-tos --register-unsafely-without-email

cp /etc/letsencrypt/live/suk.example.com/fullchain.pem /opt/1panel/www/sites/suk.example.com/ssl/
cp /etc/letsencrypt/live/suk.example.com/privkey.pem  /opt/1panel/www/sites/suk.example.com/ssl/
chmod 600 /opt/1panel/www/sites/suk.example.com/ssl/privkey.pem
```

然后换成正式的 443 配置（80 只留 ACME + 跳转）：

```nginx
server {
    listen 443 ssl;
    listen [::]:443 ssl;
    http2 on;
    server_name suk.example.com;

    access_log /www/sites/suk.example.com/log/access.log main;
    error_log /www/sites/suk.example.com/log/error.log;

    ssl_certificate     /www/sites/suk.example.com/ssl/fullchain.pem;
    ssl_certificate_key /www/sites/suk.example.com/ssl/privkey.pem;
    ssl_protocols TLSv1.3 TLSv1.2;
    ssl_session_cache shared:SSL:10m;
    add_header Strict-Transport-Security "max-age=31536000";

    client_max_body_size 20m;

    location / {
        proxy_set_header Host $host;
        proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Proto $scheme;
        proxy_set_header Connection "";
        proxy_http_version 1.1;
        proxy_read_timeout 300s;
        proxy_pass http://127.0.0.1:18787;
    }
}
```

续期钩子（certbot 自动续期后把证书同步进站点目录并 reload）：

```bash
mkdir -p /etc/letsencrypt/renewal-hooks/deploy
cat > /etc/letsencrypt/renewal-hooks/deploy/suk-tor.sh <<'EOF'
#!/bin/sh
cp /etc/letsencrypt/live/suk.example.com/fullchain.pem /opt/1panel/www/sites/suk.example.com/ssl/fullchain.pem
cp /etc/letsencrypt/live/suk.example.com/privkey.pem  /opt/1panel/www/sites/suk.example.com/ssl/privkey.pem
chmod 600 /opt/1panel/www/sites/suk.example.com/ssl/privkey.pem
docker exec 1Panel-openresty openresty -s reload
EOF
chmod +x /etc/letsencrypt/renewal-hooks/deploy/suk-tor.sh
```

## 4. 实测结果

| 检查 | 结果 |
| --- | --- |
| `http://suk.example.com/` | `301` → `https://suk.example.com/` |
| `https://suk.example.com/` | `200`，`server: openresty`，`x-response-time: 1ms`，HSTS 头在位 |
| `/api/health` | `ok: true`，`timezone: Asia/Shanghai`，`db.total: 300` |
| 浏览器 | 48 张卡片全部带封面，分类条 `全部 300 / Real Life 300 / Videos 300`，0 console error |
| `docker compose restart` | 10 秒内 healthy，数据仍在（300 条） |
| `certbot renew --dry-run` | 全部模拟续期成功 |

## 5. 已知问题

- **qBittorrent 登录被拒**：远端实例填了 `https://qb.example.com` + `admin`，登录返回 `401 Unauthorized`（同一凭据在本地实例早些时候是通的），说明密码被改过或该账号被限。到设置页改一下密码即可，与本项目无关。
- 远端容器只监听 `127.0.0.1:18787`，任何外部访问都必须经过 OpenResty；如果要在别的机器上直连，把端口改成 `0.0.0.0:18787` 并在防火墙放行。
- 1Panel 面板重启会重载 `conf.d`，本文件是标准 server 块，不会被清理；但如果在面板里给同域名再建一个站点，会生成同名 conf 覆盖它。

## 6. 登录

首次启动会自动创建默认账号：

| 项 | 值 |
| --- | --- |
| 用户名 | `admin` |
| 密码 | `adminadmin` |

打开 https://suk.example.com 会先看到登录页。首次启动用默认账号登录后，会强制进入「首次安全设置」页，必须设置新的用户名和密码才能进入应用；旧安装如果已经改过密码，升级后不会被强制改密。

固定口令（`auth.token`）只接受 `X-Suk-Token` 或 `Authorization: Bearer` 请求头，不再接受 URL 里的 `?token=`。

忘记密码时可以在容器里直接重置（同时关闭首次设置强制、让旧会话失效）：

```bash
docker exec -it suk python -c "
import sys; sys.path.insert(0, '/app/backend')
from app import auth, settings_store
settings_store.set_many({
    'auth.password_hash': auth.hash_password('newpassword'),
    'auth.setup_required': False,
    'auth.session_epoch': int(settings_store.get('auth.session_epoch', 0) or 0) + 1,
})
print('ok')
"
```

## 7. 运维备注（2026-11 实测）

- **本机 IP 被 fail2ban 封掉时**：`ssh 203.0.113.10` 会直接 `kex_exchange_identification: Connection closed by remote host`
  （TCP 能连上，但握手前就被断开）。此时走跳板机（`~/.ssh/config` 里配好 `jump`）：

  ```bash
  ssh -J jump root@203.0.113.10 'cd /opt/suk && docker compose up -d --force-recreate'
  ```

  或者等封禁过期、在面板里解封后再直连。

- **`docker compose pull` 可能拿到旧 manifest（历史记录）**：远端拉 `latest` 时曾一直返回上一个 digest（Docker Hub 侧缓存/镜像源所致），
  表现为「pull 成功但前端 bundle 没变」。现行发布/升级统一使用 §13 的不可变 digest 流程，不再手工推/拉 tag 或改 `latest`。

---

## 8. 远端自建的 oneshot 代理（标题翻译出口）

远端比本地多一个容器 `suk-oneshot`（镜像 `nick404/suk-oneshot:latest`，代码在 `sidecar/`）。
它把 DeepL 的 oneshot 请求收成一个本机服务，Suk 通过 compose 网络里的服务名访问：

```text
Suk 容器  ──POST http://oneshot:6119/translate──▶  suk-oneshot  ──▶  oneshot-free.www.deepl.com
```

`/opt/suk/docker-compose.yml` 里的片段：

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

Suk 侧的设置（设置页「标题翻译」面板，或直接 PUT）：

```bash
curl -b /tmp/rc -X PUT http://127.0.0.1:18787/api/settings \
  -H 'content-type: application/json' \
  -d '{"translate.provider":"deeplx","translate.endpoint":"http://oneshot:6119","translate.fallback":""}'
```

`translate.fallback` 置空表示只用这一条链路（不需要 MyMemory / Google 兜底）。

排障：

```bash
docker exec suk python -c 'import httpx;print(httpx.get("http://oneshot:6119/health",timeout=10).json())'
docker logs --tail 20 suk-oneshot
```

`/health` 里的 `upstream_calls` 与 `cache_hits` 能直接看出请求有没有真的打到 DeepL。
更新代理时：`docker build -t nick404/suk-oneshot:latest sidecar && docker push …`，
远端 `docker compose pull oneshot && docker compose up -d`，Suk 不用重启。

---

## 9. 角色分工：远端生产、本地只开发

远端是唯一的生产实例，`SUK_WORKERS: "1"`（compose 里显式写着），后台循环全开。

本地开发机（`/opt/projects/suk`）设 `SUK_WORKERS: "0"`：只跑 FastAPI + 静态页面，
不轮询 RSS、不抓封面、不翻译、不查 tracker、不自动登录 JavDB。启动日志会出现
`background workers disabled (SUK_WORKERS=0)`，`/api/health` 的 `workers` 为 `false`。

这样做的原因：两边同时抓同一批站点等于把请求量翻倍，同一个 JavDB 账号从两个 IP 登录
也容易触发风控（2026-11-12 就是这样被封的）。本地要临时验证抓取时，手动
`POST /api/refresh` 或点页面上的「抓取最新」，只发一轮，不影响远端节奏。

## 10. 更新镜像时的一个坑：`latest` 可能是旧的（历史记录）

> 以下为 2026-11 历史绕法，仅保留排障背景；现行生产发布/升级统一走 §13 的 `scripts/upgrade.sh TAG EXPECTED_DIGEST` 不可变 digest 流程，不要再手工 `docker tag ... latest` 或依赖 `latest`。

远端这台机器的 Docker 配了镜像加速器，`docker pull nick404/suk:latest` 有时会拿回**上一次的 manifest**
（本地 `docker images --digests` 显示的 digest 与远端不一致，容器里跑的还是旧前端）。

当时的更新顺序（历史记录）：

```bash
docker pull nick404/suk:2026-11-16c     # 用具体 tag，绕开 latest 缓存
docker tag  nick404/suk:2026-11-16c nick404/suk:latest
cd /opt/suk && docker compose up -d --force-recreate
docker inspect suk --format '{{.Image}}' # 与本地 docker inspect 的 Id 对齐才算成功
```

判断「前端到底有没有更新」不要看 `docker compose build` 的最后一行，
要看 `curl -s https://suk.example.com/ | grep -o 'assets/index-[^"]*'` 的哈希。

## 11. JavDB 账号的更换与续期

站点登录靠「账号密码 + 图形验证码（ddddocr 识别）」，Cookie 存在 `settings` 表里（`javdb.cookie_enc`，Fernet 加密），
密码同样加密保存，**接口不会回显明文**。

换账号的两条路：

```bash
# 1) 页面上换（推荐）：设置 → JavDB 账号 → 账号 / 密码 → 重新登录
# 2) 命令行换（容器内，等价于页面操作）
docker exec -i -w /app/backend suk python -c "
import asyncio, sys; sys.path.insert(0, '/app/backend')
from app import db, javdb_auth
async def main():
    db.init_db()
    print(await javdb_auth.login('USER', 'PASS'))
    javdb_auth.save_login('USER', 'PASS')
asyncio.run(main())"
```

- 成功后 `GET /api/javdb` 会返回 `cookie_set: true`、`banned: false`、`last.attempts`（试了几次验证码）；
- `POST /api/javdb/check` 打 `/uncensored`，返回 `boxes: 40` 左右才算登录态有效（匿名是 30 KB 登录页）；
- 后台每 6 小时 `check` 一次，失效就用保存的账号密码重登；被站点封号时 `banned: true` 会停止重试，换号后自动恢复；
- 设置页的 JavDB 面板要等 `/api/javdb` 回来才显示「已保存」，远端跨洋时大约 5~8 秒，**别看到「未保存」就以为丢了**。

2026-11-16 实测：旧账号 `fearshameful7` 已被封（`banned: true`），换 `kamidaking00` 后 2 次过码、5 秒拿到 Cookie，
`/api/javdb/check` 返回 `boxes 40 / 59 KB`；「JavDB · 无码」源从 30 条涨到 44 条（把 pages 调到 3），封面 44/44 全部抓到。

## 12. 自带代理池：订阅、槽位与换出口

镜像里已经带了 mihomo（`COPY --from=metacubex/mihomo:latest /mihomo /usr/local/bin/mihomo`），
所以远端**不需要**再装任何代理软件，也不需要 `NET_ADMIN` / TUN：我们只用它的 HTTP 监听器。

```bash
# 1) 贴订阅（页面：设置 → 代理池，或直接打接口）
curl -s -X POST https://suk.example.com/api/net/subscription \
  -H 'content-type: application/json' -H "cookie: suk_session=…" \
  -d '{"url":"https://…/sub/xxx?format=clash","enabled":true}'

# 2) 看内核与节点
curl -s https://suk.example.com/api/net/status | jq '{core:.core.running, nodes:.provider.nodes, slots:(.slots|length)}'

# 3) 测出口：每个槽位各自的 IP
curl -s -X POST https://suk.example.com/api/net/test -H 'content-type: application/json' -d '{}'
```

容器内的落点：

| 东西 | 路径 |
| --- | --- |
| 生成的配置 | `/data/mihomo/config.yaml`（改设置页会重写，别手改） |
| 订阅缓存 | `/data/mihomo/providers/sub.yaml` |
| 内核日志 | `/data/logs/mihomo.log`（面板里只显示尾部 20 行） |
| 监听端口 | `127.0.0.1:17901-17908`（**只绑回环**，不对外） |
| 控制面 | `127.0.0.1:19090`，`secret` 存在 settings 里，接口不回显明文 |

几个远端特有的注意点：

- **容器内访问 `127.0.0.1:1790x` 是通的**（内核和 app 在同一个容器里），宿主机连不上，这是故意的；
- 内核崩了 `docker ps` 里容器还是 healthy —— 它由 `_supervise("proxy-core")` 每 10 秒检查并按
  5s/10s/30s 退避重拉，看 `GET /api/net/status` 的 `core.restarts` 与 `core.last_exit`；
- 想换订阅只改设置页，**不用重启容器**：面板上的「重启内核」只重启子进程；
- 订阅链接本身就是凭证（`…/sub/<token>?format=clash`），面板会明文显示——它只在登录后可见，
  但别把它贴进 issue 或截图；
- 关掉「启用代理池」开关后，抓取立刻退回直连，和 2026-11-22a 的行为完全一致（可以用它做回滚开关）。

2026-11-22 在远端实测：`/api/net/test` → `tested 8 / passed 8 / unique_ips 7`，
槽位出口依次 `202.85.53.25 / 38.28.193.1 / 103.86.116.118 / 103.86.116.118 / 96.5.129.121 /
198.51.100.11 / 198.51.100.12 / 203.0.113.10`（最后一个绕回宿主自己的出口，属正常）；
容器内跑 `python /app/scripts/backfill_ratings.py --limit 40 --delay 1500` **40 秒**跑完，
比直连时代（约 7 个/分钟）快 6 倍。远端把 `rating.daily_budget` 提到 1200，配合 8 个出口，
一天可以铺 1000 条以上。

两个只在远端出现的小坑：

- 偶尔会看到 `代理 http://127.0.0.1:179xx 不可用（ConnectError），本次改走直连`——那是内核
  刚重启、监听器还没起来的几百毫秒，`net.get` 会自动直连重试一次，那一条不会失败；
- 槽位连续失败 5 次会吃到 6 小时冷却（`min(6h, 1800 × 2^(n-1))`）。点一下「测出口」成功就会清零。

### 12.1 节点测活与黑名单（2026-11-22h 起）

订阅里 2800 多个节点有一半连不上，远端实测能用的只有一百多个。测活的成绩**不额外发请求**，
而是直接读内核自己的健康检查结果：

```bash
# 内核把结果挂在 provider 的每个节点上（history / extra[url].history）
docker exec -e PYTHONPATH=/app/backend suk python -c "
import asyncio; from app import mihomo
async def main():
    h = await mihomo.node_history('https://javdb.com/robots.txt')
    print(len(h), sum(1 for v in h.values() if v > 0))
asyncio.run(main())"

# 让应用按这份成绩判黑（秒级返回）
docker exec suk sh -c 'curl -s -X POST -H "content-type: application/json" \
  -d "{\"limit\":300}" http://127.0.0.1:8787/api/net/sweep'
```

远端 2026-11-22 实测：内核体检 6 分钟后已测 636 个，`POST /api/net/sweep` 一次判 300 个
→ `{tested:300, ok:59, dead:241, blocked:496}`，面板显示
「订阅节点 2864 个 · 已测 636（活 140 / 太慢 2 / 黑名单 496）」。

注意事项：

- **体检目标**：`net.sweep_url` 默认 `https://javdb.com/robots.txt`。改它以后要
  `POST /api/net/restart` 让内核重新生成配置，否则内核还在用旧目标测；
- **别指望立刻有成绩**：刚贴订阅 / 刚重启内核时 `history` 是空的，`sweep()` 会返回
  「内核还没有体检记录」。2800 个节点一轮大约几分钟，等一会再点「测活节点」；
- **一键误杀护栏**：如果本轮 `history` 里 ≥8 个节点而一个都不通，`sweep()` 判定「测活目标
  不可达」，**一个都不写库**并在 `reason` 里报出来。看到这个提示先查站点/网络，别急着解封；
- **拉黑立刻生效**：`mihomo._order()` 直接过滤 `proxy_node.blocked=1`，不用重启内核。
  验证办法：「全部换节点」后对比 `GET /api/net/nodes?only=blocked` 里的名字；
- **解封**：面板每行有「解封」，底部「全部解封」清空整张表；SQL 也行——
  `UPDATE proxy_node SET blocked=0, fails=0, blocked_reason=NULL, blocked_at=0`；
- 黑名单在 `proxy_node` 表里，跟着 `/data/suk.db` 一起备份，容器重建不会丢。

### 12.2 运维排查的两个坑（2026-11-23 起）

- **镜像里没有 `ps`**（debian-slim 没装 procps），所以 `docker exec suk ps aux` 输出是空的，
  容易误判「后台脚本没在跑」。用 `/proc` 扫：

  ```bash
  docker exec suk sh -c 'for p in /proc/[0-9]*; do c=$(tr "\0" " " < $p/cmdline 2>/dev/null);
    case "$c" in *backfill_ratings*) echo "$p: $c";; esac; done'
  ```

- **后台补抓要包一层循环**。`docker exec -d suk python …/backfill_ratings.py` 会跑一轮就退出
  （被限流时退出更快），要让它连着跑得自己套 `while`：

  ```bash
  docker exec -d suk sh -c 'cd /app && export PYTHONPATH=/app/backend;
    while true; do python /app/scripts/backfill_ratings.py --limit 300 --delay 1300 --batch 8 \
      >> /data/logs/backfill.log 2>&1; sleep 300; done'
  ```

  注意别同时起两份——两个循环会抢同一份「每 IP 两次」的搜索额度，反而更慢。

### 12.3 备份策略（数据库归档 + 可选媒体；不是完整数据目录备份）

备份 API/脚本生成 `/opt/suk/data/backups/suk-YYYYMMDD-HHMMSS.tar.gz`。按当前 `backend/app/backup.py` 与 `maintenance.py` 实现：

| 备份内容 | 默认（`media=false`） | `media=true` / `--media` |
| --- | --- | --- |
| SQLite 一致性快照 `suk.db` | 包含（SQLite backup API，WAL 下不拿半截事务） | 包含 |
| `secret.key`（存在时） | 包含 | 包含 |
| `meta.json` | **不包含** | **不包含** |
| `covers/`、`gallery/` | 不包含 | 存在目录时包含 |
| 完整 `/opt/suk/data` 目录 | **不包含** | **仍不包含**（不含 `logs/`、`backups/` 及其他文件） |

因此默认包是「数据库归档备份（`suk.db` + 存在时的 `secret.key`）」，不是只含数据库、也不是完整数据目录；`--media` 只额外打包可再生的封面与图集，适合整机迁移时减少重抓，但仍不是完整 data 目录复制。需要完整目录级备份时应在宿主机另行归档 `/opt/suk/data`（不属于本 API/脚本行为）。

```bash
# 容器内脚本（宿主机执行，落点 /data/backups 即宿主机 ./data/backups）
./scripts/backup.sh                     # 默认：suk.db + secret.key
./scripts/backup.sh --media             # 额外包含 covers/ 与 gallery/
./scripts/backup.sh --keep 14           # 保留份数覆盖（默认 7）
python scripts/backup.py --verify data/backups/suk-YYYYMMDD-HHMMSS.tar.gz

# HTTP API（默认 media 取设置 db.backup_media，默认 0/false）
curl -s -X POST -H "Cookie: suk_session=$CK" -H 'Content-Type: application/json' \
     -d '{}' http://127.0.0.1:18787/api/backup
curl -s -X POST ... -d '{"media":true}' http://127.0.0.1:18787/api/backup
```

`GET /api/backup` 顶层返回 `dir/items/count/bytes/keep/hours/last_backup/media/max_mb/media_count`；每行带 `name/bytes/at/media`，其中 `media` 是按文件大小 `> 200 MB` 的**启发式标记**，不是可靠内容清单（大库的 slim 包也可能超过阈值，小媒体包也可能低于阈值）。

三项设置（默认值见 `backend/app/defaults.py`）：

| 键 | 默认 | 说明 |
| --- | --- | --- |
| `db.backup_keep` | 7 | 保留几份（0 = 不自动备份） |
| `db.backup_hours` | 24 | 每隔几小时打一次（0 = 不自动备份）；`backup_loop` 每 30 分钟检查一次 |
| `db.backup_max_mb` | 2000 | 备份目录总量上限，超了先删最老的；0 = 不限（当前包始终保留） |
| `db.backup_media` | 0 | 自动/手动备份默认是否包含 `covers/` 与 `gallery/`；请求显式 `media` 可覆盖 |

保留策略是**双闸**：先按份数删最老，再按总量上限删最老（当前新包不删），取先触发的那个。

**注意两点**：

1. `POST /api/backup/verify`（及 `backup.verify`）解出 `suk.db` 校验并返回 `members`、`torrents`、`covers`、`bytes`；其中 `covers` 是**数据库里 `cover_status='ok'` 的行数**，不是归档里的封面文件数。默认 slim 包通常 `members=2`（`suk.db` + `secret.key`），若 `secret.key` 不存在则更少；`media` 包会多出 `covers/`、`gallery/` 成员。这两个数字口径不同，不要互相校验。
2. 备份目录和 `suk.db` 在同一个 `/opt/suk/data` 卷上，换镜像或清理数据目录时不会自动保留异地副本；真要容灾需另行复制备份包到远端之外。

### 12.4 同名 tag 重建后远端还是旧镜像（2026-11-24l 踩的）

远端 `docker info` 里配了两个镜像加速器：

```
Registry Mirrors:
  https://docker.1panel.live/
  https://docker.1ms.run/
```

**问题**：`docker compose pull` 走加速器，而加速器对**同名 tag 的 manifest 有缓存**。
用同一个 tag（`2026-11-24l`）重新 build + push 之后，`docker compose pull -q` 报
`Pulled`、`up -d --force-recreate` 也成功，但 `docker inspect suk --format '{{.Image}}'`
出来的还是上一次的 image ID —— 前端改动完全没生效，health 却是 200，很容易误判「部署成功」。

**怎么发现**：本地 `docker images nick404/suk:2026-11-24l` 是 `3df3d1287b06`（56 秒前），
远端 tag 却是 `4e3303445a75`（7 分钟前），两个 ID 不一致。

**绕法**：按 digest 拉，跳过 tag 缓存。

```bash
# 本地 push 的输出里有 digest
docker push nick404/suk:2026-11-24l
#  → 2026-11-24l: digest: sha256:92eed27d37f7… size: 3462

# 远端按 digest 拉，再本地打 tag
ssh root@HOST "docker pull nick404/suk@sha256:92eed27d37f7… && \
  docker tag nick404/suk@sha256:92eed27d37f7… nick404/suk:2026-11-24l && \
  cd /opt/suk && docker compose up -d --force-recreate"
```

**以后的做法（历史说明）**：每次 push 完把 digest 记下来，部署时对比本地与远端的 image ID；
不一致就按 digest 拉。`/tmp/remote_deploy.sh` 只做「同名 tag 首次上线」，重建同名 tag 时不够用。

> 现行生产发布/升级统一走 §13 的 `scripts/upgrade.sh TAG EXPECTED_DIGEST` 不可变 digest 流程；不再手工 `docker tag`、手工 `docker compose up` 或使用 `/tmp/remote_deploy.sh` 做生产发布。

## 13. 发布脚本（不可变 digest 流程）

本地只负责构建、测试和候选验证；生产容器只在远端运行，且始终按不可变 digest 部署。旧的「按 tag 拉取并改 `latest`」流程已废弃，不再作为生产操作方式。

### 升级前置条件与候补保护

以下要求需由运维执行。`upgrade.sh` 不会自动备份、阻断写入口或禁用后台任务。v2026-12-30a 优先核验基线 v2026-12-29a 是否为可用回退目标；依据部署时的状态、固定摘要和实测兼容性确认。在默认最低安全版本下，回退闸门允许符合条件的 v2026-12-29a 启动，但不会自动阻断已授权候补。历史上从 v2026-12-28a 回退到 v2026-12-27b 时，旧版还缺少 `task_revision` 检查。须在任何自动回退可能发生前关闭后台任务。

**30a 回退至 29a 的额外检查：**即使设置 `SUK_WORKERS=0`，29a 启动仍可能把可信紧凑来源键 `EX877885123` 校正成日期尾 `877885-123`，改变精确候选和证据版本。合成库上回退闸门允许启动，但启动实际发生了此类改写；恢复点还原后启动 29a 也会重现。升级前用隔离副本核对受影响的来源完整键、精确候补选择和授权，保留一份未启动过的独立恢复点。无法确认自动回退对当前数据可接受时，停止升级。若已回退，保持后台关闭、业务写入口隔离；在核对来源键、候补授权和在途操作前，不执行手动发送、确认候补或恢复后台。需要还原时先停服并核对备份时间点及其后的写入和外部提交；先离线校验还原结果与可用启动版本。

1. **冻结和核对版本。** 确认 `main` 目标提交的 CI 和手动 `Release image` 均成功，Git 标签、Release 和工作流对应同一提交，版本镜像与 `latest` 的顶层摘要均等于 Release 记录。CI 包含后端测试和迁移矩阵、前端测试/类型检查/构建、Rust 格式检查/Clippy/测试。`scripts/ci.sh` 只覆盖其中一部分；默认迁移矩阵未含本轮基线 `v2026-12-29a`，需单独用合成库验证基线升级、重复初始化及回退兼容性。按隔离演练耗时设置 `HEALTH_TIMEOUT`，默认 90 秒。
2. **进入维护窗口。** 隔离业务写入口，等待在途提交结束，确认没有其他写入者。核对当前运行镜像 ID、状态文件和回退镜像，停 `suk` 并确认已停。按 §12.3 保留最新一致恢复点，保存数据库、配套密钥、原 Compose 与发布配置；恢复点目录（含备份程序创建的子目录）用 `0700`、文件用 `0600`，采用独立保留策略避开自动清理。验证归档可恢复、密钥配套，以及 SQLite 完整性和外键。停服后不能使用依赖运行中容器的 `backup.sh`，可用已核验的旧版固定摘要以 `--network none`、独立入口仅运行备份程序。迁移演练只用副本，禁止把测试服务接到生产数据目录。
3. **让升级和自动回退都关闭后台任务。** 在远端为 `suk` 设置临时 Compose 覆盖 `SUK_WORKERS: "0"`，保持镜像变量和挂载不变。须确认发布脚本所在目录的默认 `docker compose` 会加载该覆盖，分别用目标和回退摘要校验生效配置，仅查看必要字段。仅在本地导出变量无效。若无法保证两条路径均生效，停止升级。关闭后台任务仍会执行启动迁移，也允许 API 请求，写入口应继续隔离。
4. **分两次启动。** 先按固定摘要升级，检查健康、实际镜像 ID、`current`/`previous` 和后台任务确已关闭。若发生回退，保持维护和暂停状态，核对数据库兼容性、候补授权与在途操作，未确认前不得恢复旧版后台任务。镜像回退不还原数据库；需要恢复时先停服并核对切换后的写入和外部提交，避免重复发送。
5. **确认新版本可投入运行后**，仅撤销本次临时覆盖，再用相同 tag 和 digest 运行升级脚本。这次为同版本重启，不推进 `previous`，启动失败会停服。重新核对健康、镜像和后台任务状态后开放入口。此后如需手动回退，先重新落实维护、备份及关闭后台任务的措施。

### 发布命令示例

```bash
# 1) 本地：前后端自检；正式镜像发布后再按 digest 做隔离冒烟
scripts/ci.sh

# 2) 本地候选构建（可选；只产生 candidate-<TAG>-<epoch>，不发布正式 tag/latest）
scripts/release.sh <TAG>                 # PUSH=0 只构建不推；PLATFORM=linux/arm64 交叉构建

# 3) 正式镜像由 GitHub Actions "Release image" 在完整 CI 后发布；
#    发布记录/Release 中记录 nick404/suk@sha256:<CI_DIGEST>
scripts/verify.sh nick404/suk@sha256:<CI_DIGEST>

# 4) 维护措施生效后升级远端（HOST 必填，SSH_PORT 默认 22；EXPECTED_DIGEST 必填）
HOST=<HOST> SSH_PORT=<SSH_PORT> \
  scripts/upgrade.sh <TAG> sha256:<CI_DIGEST>

# 5) 仅在需要手动回退且已重新落实维护措施时，二选一。先核对自动回退后的实际状态。
HOST=<HOST> SSH_PORT=<SSH_PORT> scripts/rollback.sh
HOST=<HOST> SSH_PORT=<SSH_PORT> scripts/rollback.sh <TAG> sha256:<CI_DIGEST>
```

`<TAG>` 必须是 `YYYY-MM-DDx` 形式（日期 + 一个或多个小写字母后缀）；`<CI_DIGEST>` 必须是完整 `sha256:<64位十六进制>`。`scripts/release.sh` 只构建/推送候选 tag，不会覆盖正式 tag 或 `latest`；正式 tag 只能由 CI Release workflow 发布，已存在的 git tag / 镜像 tag 不可移动。

### 升级流程（`scripts/upgrade.sh` → `scripts/release_remote.py`）

1. 本地校验参数：`TAG`、`EXPECTED_DIGEST`（必填）、`MIN_SAFE_TAG`、`SUK_DIR` 格式；把 `release_remote.py` 上传到远端后执行。
2. 远端先解析发布 tag 的 registry digest（`docker buildx imagetools inspect`），必须与 `EXPECTED_DIGEST` 一致；若当前记录的是同 tag 但 digest 不同，会在拉取前拒绝，避免移动已发布 tag 或污染本地 tag。
3. 拉取 `IMAGE:TAG` 后核对 RepoDigest 与 `EXPECTED_DIGEST`，并检查目标镜像 `image_id`；随后以 `SUK_IMAGE=image@digest docker compose up -d --no-deps --force-recreate --no-build suk` 拉起容器（显式只重建 `suk`、不启动依赖，避免带动同项目 `oneshot`），**不 retag/使用 `latest`**。
4. 健康检查等待容器 `healthy`，并核对运行中容器的 `Image` ID 等于目标 `image_id`；不是只看 health=200。
5. 成功后的状态语义：
   - 同 tag 同 digest：视为重启，不推进 `previous`；
   - 同 tag 不同 digest：拒绝，不移动已发布 tag；
   - 新 tag 同 digest：更新 `current`，保留 `previous`；
   - 新 tag 新 digest：健康后才把旧 `current` 记为 `previous`。
6. 失败处理：
   - 同 tag 同 digest 的重启失败：停止服务并保留已记录状态，不伪装成回滚；
   - 其它升级失败/不健康：停止服务，从候选 `[当前 current, 已记录 previous]` 中选一个**digest 不同且通过最低安全版本校验**的目标，按 digest 拉取、核对 image_id、以 `--network none` 运行回滚安全闸（确认 worker 已停止）、按 digest 拉起并健康检查；没有可靠目标或回滚失败时停止服务，不猜测、不降到 `latest`。
7. 状态文件：远端 `/opt/suk/.suk-release.json`（schema 1）保存 `current`/`previous` 的 `{tag, digest, image_id}`，并同步 `.suk-image`、`.suk-image-digest`、`.suk-previous`、`.suk-previous-digest`；状态在健康检查通过后原子写入，写状态失败会停止服务。状态文件损坏或记录与运行容器不一致时拒绝继续，需人工核对。

### 回滚（`scripts/rollback.sh`）

- 默认目标读取状态文件中的 `previous`；也可显式传 `TAG EXPECTED_DIGEST`（此时 `EXPECTED_DIGEST` 必填，必须是完整 `sha256:<64位十六进制>`；缺失/非法会在解析目标或停服前拒绝）。目标必须与当前 digest 不同、≥最低安全版本，并先停服务、按 digest 拉取、核对 image_id、运行回滚安全闸、健康检查通过后才提交状态；成功后 `current` 变为目标，`previous` 清空（需再次升级建立新的 previous）。默认 previous 直接使用 `.suk-release.json` 中保存的 `{tag,digest,image_id}`，不通过 registry tag 重新解析。
- 无可靠目标、目标与当前相同或校验失败时停止服务并保留原状态，不猜测、不降到 `latest`。

### 停机确认与显式 digest 安全边界（固定摘要）

- `Docker.inspect_state()` 只读取 `docker inspect <name> --format '{{json .State}}'`（不读取进程环境）：退出码 0 且合法 JSON 返回 State；非 0 且 stderr 匹配 `no such (object|container)`（大小写不敏感）视为容器不存在/已停；其它非 0（如 Docker daemon 不可连接）、非法 JSON 或非对象 State 均抛错，状态未知按 fail closed 处理。
- `Docker.ensure_stopped()`：容器不存在视为已停；否则仅当 `State.Running is False` 且 `State.Status ∈ {created, exited, dead}` 才视为已停；否则拒绝继续。`compose_stop()` 先 `docker compose stop suk`，失败回退 `docker stop suk`，随后必须 `ensure_stopped()`；无法证明停止则报错退出，不进入回滚安全闸、不启动目标、不更新状态。升级失败/重启失败/状态写入失败/无安全回滚目标/显式或默认回滚的所有停止点都走该路径。
- 显式 tag 回滚要求固定 `EXPECTED_DIGEST`；默认 previous 使用已保存 digest（不重新解析 registry tag）；`compose_up` 固定为 `docker compose up -d --no-deps --force-recreate --no-build suk`。
- 升级或回退前核对数据卷的实际挂载和写入者。若只有 `suk` 写入该卷，停服仅针对 `suk`，保留独立运行的 `suk-oneshot`。

### 本地固定镜像

本地 `docker-compose.yml` 的 image 仍是 `${SUK_IMAGE:-nick404/suk:latest}`；本地验证固定版本建议用 digest：

```bash
SUK_IMAGE=nick404/suk@sha256:<CI_DIGEST> \
  docker compose up -d --no-deps --force-recreate --no-build suk
```

注意本地 compose 带 `SUK_WORKERS=0`：本地容器不会跑 RSS/封面/翻译循环，别拿它当生产预演；生产行为只在远端验证。§7、§10、§12.4 中出现的按 tag/latest 手工拉取或重打 tag 的命令仅作历史排障记录，现行操作以本节为准。

## 14. 封面/列表修复后的存量处理（2026-11-25b 起）

`2026-11-25b` 起封面改为竖版优先 + 同图去重（≥5 个番号复用视为广告），
列表合并、「已读至此」、筛选回顶、虚拟块 key 也一并修了。新抓的封面自动走新逻辑，
**存量图需要重抓一次**——尤其是被 484/464 个番号复用的广告图：

```bash
# 先看有多少候选，不改库
docker exec suk env PYTHONPATH=/app/backend python3 /app/scripts/repair_covers.py --dry-run

# 只修广告图（推荐先跑这个；横版 DMM 包装图会被跳过）
docker exec suk env PYTHONPATH=/app/backend python3 /app/scripts/repair_covers.py --only banners --limit 500

# 全量广告图（约 2–3k 条，3 并发，按网络情况几到十几分钟）
docker exec suk env PYTHONPATH=/app/backend nohup python3 /app/scripts/repair_covers.py --only banners \
  > /tmp/repair-covers.log 2>&1 &
```

脚本会先删掉旧 `.webp` 并把 `cover_status` 打回 `pending`，再走 `covers.process()`；
`--only landscape` 会跳过 `cover_url LIKE '%dmm.co.jp%'` 的行，因为 DMM 的 `pl.jpg`
本身就是横版包装图，重抓仍是同一张。

重抓期间封面 worker 与脚本可能同时处理同一条，`process()` 会覆写同一文件，无害；
但建议先 `docker compose stop` 只停 worker 不现实，直接跑即可，失败条目下一轮会再试。

### 14.1 番号补封面（2026-11-25j 起）

```bash
docker exec -d suk sh -c "python /app/scripts/repair_covers.py --only javdb --limit 2000 > /data/javdb-cover.log 2>&1"
```

只处理 `cover_status in ('none','missing')` 且带番号的行。JavDB 搜索页必须带
`javdb.cookie_enc` 里那份 Cookie，否则 403；脚本内部串行、每条间隔 2s。

- z（2026-12-23z）健康部署后，y 成为 previous；回滚目标为 y。
- aa（2026-12-23aa）健康部署后，z 成为 previous；回滚目标为 z。
- ab（2026-12-23ab）健康部署后，aa 成为 previous；回滚目标为 aa。
