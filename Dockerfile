# 三段构建：前端用 node 打包成静态文件，mihomo 只取二进制，运行镜像留 Python + dist。
# 国内拉不到 Docker Hub 时用镜像源覆盖：
#   docker build --build-arg MIHOMO_IMAGE=docker.1ms.run/metacubex/mihomo:latest …
ARG MIHOMO_IMAGE=metacubex/mihomo:latest
FROM ${MIHOMO_IMAGE} AS mihomo

FROM node:22-alpine AS web
WORKDIR /src/frontend
# 先只拷依赖清单，源码变动时不用重装依赖
COPY frontend/package.json frontend/pnpm-lock.yaml* frontend/pnpm-workspace.yaml* ./
RUN corepack enable && pnpm install --frozen-lockfile || pnpm install
COPY frontend/ ./
RUN pnpm build

FROM python:3.13-slim AS app
ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    TZ=Asia/Shanghai \
    SUK_DATA_DIR=/data \
    SUK_HOST=0.0.0.0 \
    SUK_PORT=8787 \
    MALLOC_ARENA_MAX=2 \
    MALLOC_TRIM_THRESHOLD_=131072
WORKDIR /app

# onnxruntime（ddddocr 的依赖）要 libgomp1，opencv-headless 要 libglib2.0-0。
# procps 是给运维用的：没有它 docker exec suk ps aux 永远输出空，看起来像进程全死了。
# deb.debian.org 在国内经常卡在 update 上十几分钟，所以默认换清华源，可用 --build-arg 覆盖。
ARG APT_MIRROR=mirrors.tuna.tsinghua.edu.cn
RUN if [ -f /etc/apt/sources.list.d/debian.sources ]; then \
      sed -i "s|deb.debian.org|${APT_MIRROR}|g" /etc/apt/sources.list.d/debian.sources; \
    else \
      sed -i "s|deb.debian.org|${APT_MIRROR}|g" /etc/apt/sources.list; \
    fi \
    && apt-get update -o Acquire::Retries=3 \
    && apt-get install -y --no-install-recommends libgomp1 procps \
    && rm -rf /var/lib/apt/lists/*

# 代理池内核：mihomo 是 Go 静态二进制（with_gvisor），拷进来就能跑，
# 不需要宿主装任何东西，也不需要 NET_ADMIN（我们只用 HTTP 监听器，不用 TUN）。
# --from 不接受变量展开，所以先用 ARG 起一个「只取二进制」的阶段
COPY --from=mihomo /mihomo /usr/local/bin/mihomo

COPY backend/requirements.txt /app/backend/requirements.txt
# 不要在这里加 || true：它会吞掉 pip 的失败，产出一个「能起容器但缺依赖」的镜像。
# 国内网络慢时用 --build-arg PIP_INDEX=https://pypi.tuna.tsinghua.edu.cn/simple 换源。
ARG PIP_INDEX=https://pypi.org/simple
RUN pip install --no-cache-dir --index-url "$PIP_INDEX" -r /app/backend/requirements.txt \
    && pip install --no-cache-dir --no-deps --index-url "$PIP_INDEX" ddddocr==1.6.1 \
    && python -c "import fastapi, uvicorn, httpx, selectolax, onnxruntime; print('deps ok')" \
    && python -m pip uninstall -y pip setuptools wheel

COPY backend/ /app/backend/
COPY --from=web /src/frontend/dist /app/frontend/dist
COPY scripts/ /app/scripts/

# 运行时以 root 起步（entrypoint 里修 /data 属主后立刻 setpriv 降权），
# 否则宿主机 bind mount 进来的目录是 root 的话容器根本起不来。
RUN useradd -r -u 10001 -m suk && mkdir -p /data && chown -R suk:suk /data /app \
    && chmod +x /usr/local/bin/mihomo
COPY deploy/docker-entrypoint.sh /usr/local/bin/entrypoint.sh
RUN chmod +x /usr/local/bin/entrypoint.sh
ENTRYPOINT ["/usr/local/bin/entrypoint.sh"]

VOLUME ["/data"]
EXPOSE 8787

HEALTHCHECK --interval=30s --timeout=5s --start-period=20s --retries=3 \
    CMD python -c "import urllib.request,sys; \
sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8787/api/health', timeout=4).status==200 else 1)"

CMD ["python", "-m", "uvicorn", "app.main:app", "--app-dir", "/app/backend", \
     "--host", "0.0.0.0", "--port", "8787"]
