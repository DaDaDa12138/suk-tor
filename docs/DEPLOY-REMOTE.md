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

## 0. 不可变 digest 发布与回滚（v2026-12-23h / i / j / k / l / m / n / o / p / q）

- 正式镜像只由 GitHub Actions `Release image` 在完整 CI（backend / frontend / rust）通过后构建；workflow 拒绝移动已存在的 git tag 或镜像 tag，Release 记录 `nick404/suk@sha256:...`。本地 `scripts/release.sh` 只构建/推送 `candidate-<tag>-<epoch>` 候选，不覆盖正式 tag 或 `latest`。
- `scripts/upgrade.sh TAG EXPECTED_DIGEST` 必须提供 CI 发布 digest。远端 `release_remote.py` 校验 registry digest 与运行镜像 ID，使用 `SUK_IMAGE=image@digest docker compose up -d --force-recreate --no-build` 部署，不使用可变 tag。
- 状态文件 `/opt/suk/.suk-release.json`（schema 1）保存 `current`/`previous` 的 `{tag,digest,image_id}`，并同步 `.suk-image`、`.suk-image-digest`、`.suk-previous`、`.suk-previous-digest`。同 tag 同 digest 视为重启，不推进 previous；同 tag 不同 digest 拒绝；新 tag 新 digest 在健康检查通过后才把 current 设为 previous。
- 回滚（`scripts/rollback.sh [TAG] [EXPECTED_DIGEST]`）只选择与当前 digest 不同的有效目标（previous 或显式 tag），要求 tag ≥ `MIN_SAFE_TAG`、先停服务并运行回滚安全闸（确认 `worker 已停止`）、按 digest 拉取并核对镜像 ID、健康检查通过后才提交状态。无可靠目标时停止服务并保留原状态，不猜测、不降到 `latest`。
- v2026-12-23g 的 `.suk-previous` 与 `.suk-image` 相同，旧文件不视为可信 previous。首次升级到 v2026-12-23h 时，从 `.suk-image`、运行容器与本地 tag 的 RepoDigests 推导 current，previous 置空；i 健康部署后 g 成为「不同的已验证上一版本」；j 健康部署后 i 成为 previous；k 健康部署后 j 成为 previous；l 健康部署后 k 成为 previous；m 健康部署后 l 成为 previous；n 健康部署后 m 成为 previous；o 健康部署后 n 成为 previous；p 健康部署后 o 成为 previous；q 健康部署后 p 成为 previous；r 健康部署后 q 成为 previous；s 健康部署后 r 成为 previous；t 健康部署后 s 成为 previous；u 健康部署后 t 成为 previous；v 健康部署后 u 成为 previous；w 健康部署后 v 成为 previous；x 健康部署后 w 成为 previous；y 健康部署后 x 成为 previous。h 已发布但未部署。在 i/j 之前不得把 f 或 g 当作已验证回滚目标，也不要手工改 `.suk-previous` 冒充证据。
- 迁移前仍使用旧库备份副本（`--network none`、`SUK_WORKERS=0`）做预检；回滚闸、worker 停止、CAS、旧候补治理与 fail-closed 策略保持不变。

## 1. 构建与推送

```bash
cd /opt/projects/suk
docker build -t nick404/suk:latest -t nick404/suk:$(date +%F) .
docker push nick404/suk:latest
docker push nick404/suk:$(date +%F)
```

镜像内是**前端已构建好的 dist + FastAPI**，跑起来不需要 Node。构建产物 185 MB，运行用户 `uid 10001`（entrypoint 会先把 `/data` chown 给它）。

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
> `scripts/upgrade.sh` 也会比对运行中容器的 Image ID 与目标 tag 的 ID，不一致按失败回滚。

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

- **`docker compose pull` 可能拿到旧 manifest**：远端拉 `latest` 时曾一直返回上一个 digest（Docker Hub 侧缓存/镜像源所致），
  表现为「pull 成功但前端 bundle 没变」。可靠的写法是**推一个日期 tag 并显式拉它**：

  ```bash
  docker push nick404/suk:2026-11-12i
  ssh ... 'docker pull nick404/suk:2026-11-12i && docker tag nick404/suk:2026-11-12i nick404/suk:latest && cd /opt/suk && docker compose up -d --force-recreate'
  ```

  验证方式：`curl -s https://suk.example.com/ | grep -o 'assets/index-[^"]*\.js'` 与本地容器对比，
  bundle 名一致才算真的更新了。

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

## 10. 更新镜像时的一个坑：`latest` 可能是旧的

远端这台机器的 Docker 配了镜像加速器，`docker pull nick404/suk:latest` 有时会拿回**上一次的 manifest**
（本地 `docker images --digests` 显示的 digest 与远端不一致，容器里跑的还是旧前端）。

稳妥的更新顺序：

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

### 12.3 备份策略（2026-11-24a 起默认不带封面）

远端磁盘上最占地方的一项从来不是数据库（74 MB），而是 `data/backups`：

```
-rw-r--r-- 733374152  suk-20261120-235821.tar.gz
-rw-r--r-- 729341285  suk-20261122-000803.tar.gz
-rw-r--r-- 762108963  suk-20261123-002022.tar.gz     ← 2.1 G，三个包
```

每个包都把 `covers/`（623 M、1.3 万张 webp）整个塞进去。封面是可再生的——真出事时列表
立刻能用，图慢慢重抓就行——所以 2026-11-24a 起默认只备份数据库：

```bash
# 默认：只打 suk.db + meta.json，21 MB，0.8 秒
curl -s -X POST -H "Cookie: suk_session=$CK" -H 'Content-Type: application/json' \
     -d '{}' http://127.0.0.1:18787/api/backup

# 需要带图时（面板「备份含封面」开关，或显式传 media）
curl -s -X POST ... -d '{"media":true}' http://127.0.0.1:18787/api/backup
```

落点不变，仍是 `/opt/suk/data/backups/`，文件名 `suk-YYYYMMDD-HHMMSS.tar.gz`。
`GET /api/backup` 每行带 `media` 字段（按 >200 MB 判定），顶层有 `media`/`max_mb`/`media_count`。

三项设置：

| 键 | 默认 | 说明 |
| --- | --- | --- |
| `db.backup_keep` | 7 | 保留几份（0 = 不自动备份） |
| `db.backup_hours` | 24 | 每隔几小时打一次（0 = 不自动备份） |
| `db.backup_max_mb` | 2000 | 备份目录总量上限，超了先删最老的；0 = 不限 |

保留策略是**双闸**：份数超了就删，总量超了也删，取先触发的那个。这样即使有人手动连点
几次「立刻备份」并勾上含封面，也不会把盘塞满。

远端实测（2026-11-23）：

```
清理前：2.1 G（3 个包）      data 总量 2.9 G
POST /api/backup（默认）  →  {"bytes":21091090,"media":false}   21 MB
POST /api/backup/verify   →  {"torrents":13936,"covers":12960,"members":2}
删掉两个旧的大包
清理后：21 M                 data 总量 813 M      df 27G/98G
```

**注意两点**：

1. `verify` 返回的 `covers` 是**数据库里记了多少张封面**（`cover_status='ok'` 的行数），
   不是包里真有几个文件。slim 包的 `members` 只有 2（`suk.db` + `meta.json`），
   `covers` 有 12 960 —— 这两个数字不矛盾，前者数行、后者数文件。
2. 换镜像 tag 时如果顺手把 `/opt/suk/data` 清掉，备份就一起没了。备份目录和 `suk.db`
   在同一个卷上，真要异地容灾得另外 `scp` 出来。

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

**以后的做法**：每次 push 完把 digest 记下来，部署时对比本地与远端的 image ID；
不一致就按 digest 拉。`/tmp/remote_deploy.sh` 只做「同名 tag 首次上线」，重建同名 tag 时不够用。

## 13. 发布脚本（2026-11 起）

本地只负责构建、测试和版本验证；生产容器只在远端运行。四个脚本把这条线固定下来：

```bash
# 1) 本地：跑测试、构建镜像、推日期 tag
scripts/ci.sh
scripts/release.sh 2026-11-25a          # PUSH=0 只构建不推；PLATFORM=linux/arm64 交叉构建

# 2) 本地：升级远端（HOST 必填，SSH_PORT 默认 22）
HOST=root@your-server scripts/upgrade.sh 2026-11-25a

# 3) 出问题时回滚到 .suk-previous
scripts/rollback.sh

# 4) 上线前/发布前的本地冒烟（临时数据目录，不碰 ./data）
scripts/verify.sh nick404/suk:2026-11-25a
```

`upgrade.sh` 的顺序是**先 `docker pull $IMAGE:$TAG`，再 `docker tag $IMAGE:$TAG $IMAGE:latest`，
最后 `docker compose up -d --force-recreate`**，然后每 3 秒查一次 health，90 秒不健康就打印最后 80 行日志
并自动回滚到 `.suk-previous` 里的 tag。这样绕开了第 10 节记录的「`pull latest` 拿到旧 manifest」的坑，
也不用修改远端的 compose 文件。

发布记录：远端 `/opt/suk/.suk-image` 是当前成功版本，`/opt/suk/.suk-previous` 是上一版。
两个文件都只在容器健康之后才写，失败回滚不会污染它们。

本地 `docker-compose.yml` 的 image 现在是 `${SUK_IMAGE:-nick404/suk:latest}`，本地想固定版本时：

```bash
SUK_IMAGE=nick404/suk:2026-11-25a docker compose up -d --force-recreate
```

注意本地 compose 带 `SUK_WORKERS=0`：本地容器不会跑 RSS/封面/翻译循环，别拿它当生产预演；
生产行为只在远端验证。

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
