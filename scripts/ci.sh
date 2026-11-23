#!/usr/bin/env bash
# 提交前自检：后端测试 + 前端单测 + 前端类型检查 + 前端构建。
# 用法：./scripts/ci.sh [--fast]
#   --fast 只跑后端测试、前端单测和 tsc，不打包（日常改后端够用）
set -euo pipefail

cd "$(dirname "$0")/.."
ROOT=$(pwd)
FAST=0
[ "${1:-}" = "--fast" ] && FAST=1

step() { printf '\n\033[1;36m▶ %s\033[0m\n' "$1"; }

step "后端测试（pytest）"
if [ -x .venv/bin/python ]; then
  PY=.venv/bin/python
elif [ -x backend/.venv/bin/python ]; then
  PY=backend/.venv/bin/python
else
  PY=$(command -v python3)
fi
"$PY" -m pytest -q

step "前端单测（vitest）"
( cd frontend && ./node_modules/.bin/vitest run --silent )

step "前端类型检查（tsc --noEmit）"
( cd frontend && ./node_modules/.bin/tsc --noEmit )

if [ "$FAST" = "0" ]; then
  step "前端构建（vite build）"
  ( cd frontend && npm run build >/tmp/suk-build.log 2>&1 || { tail -30 /tmp/suk-build.log; exit 1; } )
  grep -o 'assets/index-[A-Za-z0-9_-]*\.js' frontend/dist/index.html | head -1 || true
fi

printf '\n\033[1;32m✔ 全部通过（%s）\033[0m\n' "$ROOT"
