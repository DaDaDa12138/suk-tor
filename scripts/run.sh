#!/usr/bin/env bash
# 生产模式：构建前端，由 FastAPI 单进程托管 API + 静态页面（默认 8787）
set -euo pipefail
cd "$(dirname "$0")/.."

if [ ! -d .venv ]; then
  echo "缺少 .venv，请先执行：python3 -m venv .venv && .venv/bin/pip install -r backend/requirements.txt" >&2
  exit 1
fi

if [ ! -d frontend/dist ] || [ "${REBUILD:-0}" = "1" ]; then
  (cd frontend && pnpm install && pnpm build)
fi

exec .venv/bin/python -m uvicorn app.main:app --app-dir backend --host 0.0.0.0 --port "${PORT:-8787}"
