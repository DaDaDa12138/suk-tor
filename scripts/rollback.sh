#!/usr/bin/env bash
# 回滚到上一次成功升级的 tag（.suk-previous 由 upgrade.sh 写入）。
# 用法：scripts/rollback.sh
set -euo pipefail
HOST=${HOST:?请设置 HOST=user@server}
SSH_PORT=${SSH_PORT:-22}
IMAGE=${IMAGE:-nick404/suk}

ssh -p "$SSH_PORT" -o BatchMode=yes "$HOST" "IMAGE='$IMAGE' bash -s" <<'REMOTE'
set -euo pipefail
cd /opt/suk
prev="$(cat .suk-previous 2>/dev/null || true)"
[[ -n "$prev" ]] || { echo "没有 .suk-previous，无法回滚" >&2; exit 2; }
echo "==> 回滚到 $prev"
docker pull "$IMAGE:$prev"
docker tag "$IMAGE:$prev" "$IMAGE:latest"
docker compose up -d --force-recreate
for _ in $(seq 1 30); do
  [[ "$(docker inspect -f '{{.State.Health.Status}}' suk 2>/dev/null || echo starting)" == healthy ]] && break
  sleep 3
done
[[ "$(docker inspect -f '{{.State.Health.Status}}' suk)" == healthy ]] || { echo "回滚后仍不健康" >&2; exit 1; }
echo "$prev" > .suk-image
echo "==> 已回滚到 $prev"
REMOTE
