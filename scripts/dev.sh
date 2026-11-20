#!/usr/bin/env bash
# 开发模式：后端 8787（热重载）+ 前端 5180（Vite HMR）
set -euo pipefail
cd "$(dirname "$0")/.."

if [ ! -d .venv ]; then
  python3 -m venv .venv
  .venv/bin/pip install -r backend/requirements-dev.txt
fi
if [ ! -d frontend/node_modules ]; then
  (cd frontend && pnpm install)
fi

.venv/bin/python -m uvicorn app.main:app --app-dir backend --host 0.0.0.0 --port 8787 --reload &
BACKEND_PID=$!
trap 'kill $BACKEND_PID 2>/dev/null || true' EXIT

cd frontend && pnpm dev --host 0.0.0.0 --port 5180
