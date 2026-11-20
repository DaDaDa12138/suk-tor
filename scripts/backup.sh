#!/usr/bin/env bash
# 在宿主机执行：容器里跑备份，文件落在 ./data/backups（bind mount 回宿主机）
set -euo pipefail
cd "$(dirname "$0")/.."
docker compose exec -T suk python /app/scripts/backup.py --out /data/backups "$@"
