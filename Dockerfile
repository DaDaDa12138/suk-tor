# 两段构建：前端用 node 打包成静态文件，运行镜像只留 Python + dist。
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
    SUK_PORT=8787
WORKDIR /app

# onnxruntime（ddddocr 的依赖）要 libgomp1，opencv-headless 要 libglib2.0-0
RUN apt-get update \
    && apt-get install -y --no-install-recommends libgomp1 \
    && rm -rf /var/lib/apt/lists/*

COPY backend/requirements.txt /app/backend/requirements.txt
RUN pip install --no-cache-dir -r /app/backend/requirements.txt \
    && pip install --no-cache-dir --no-deps ddddocr==1.6.1 \
    && python -m pip uninstall -y pip setuptools wheel >/dev/null 2>&1 || true

COPY backend/ /app/backend/
COPY --from=web /src/frontend/dist /app/frontend/dist
COPY scripts/ /app/scripts/

# 运行时以 root 起步（entrypoint 里修 /data 属主后立刻 setpriv 降权），
# 否则宿主机 bind mount 进来的目录是 root 的话容器根本起不来。
RUN useradd -r -u 10001 -m suk && mkdir -p /data && chown -R suk:suk /data /app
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
