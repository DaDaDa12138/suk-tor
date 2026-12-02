#!/usr/bin/env bash
# 远端生产升级：显式拉 tag → retag latest → 重建容器 → 等健康检查；失败自动回滚。
# 用法：scripts/upgrade.sh TAG
#       HOST=root@1.2.3.4 SSH_PORT=22 scripts/upgrade.sh 2026-11-24a
set -euo pipefail
cd "$(dirname "$0")/.."

IMAGE=${IMAGE:-nick404/suk}
TAG=${1:-}
HOST=${HOST:?请设置 HOST=user@server}
SSH_PORT=${SSH_PORT:-22}
HEALTH_TIMEOUT=${HEALTH_TIMEOUT:-90}

[[ -n "$TAG" ]] || { echo "用法：$0 TAG（例如 2026-11-24a）" >&2; exit 2; }
[[ "$TAG" =~ ^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$ ]] || { echo "非法 tag：$TAG" >&2; exit 2; }

echo "==> 升级 $HOST → $IMAGE:$TAG"
ssh -p "$SSH_PORT" -o BatchMode=yes "$HOST" \
  "IMAGE='$IMAGE' TAG='$TAG' HEALTH_TIMEOUT='$HEALTH_TIMEOUT' bash -s" <<'REMOTE'
set -euo pipefail
cd /opt/suk

prev="$(cat .suk-image 2>/dev/null || true)"
echo "$prev" > .suk-previous

rollback() {
  if [[ -z "$prev" ]]; then
    echo "!! 没有可回滚的上一版 tag" >&2
    return 1
  fi
  echo "==> 回滚到 $prev" >&2
  docker pull "$IMAGE:$prev" >/dev/null
  docker tag "$IMAGE:$prev" "$IMAGE:latest"
  docker compose up -d --force-recreate
  for _ in $(seq 1 30); do
    [[ "$(docker inspect -f '{{.State.Health.Status}}' suk 2>/dev/null || echo starting)" == healthy ]] && return 0
    sleep 2
  done
  return 1
}

echo "==> pull $IMAGE:$TAG"
docker pull "$IMAGE:$TAG"

# 关键：先按 tag 拉，再本地 retag latest。直接 pull latest 会拿到旧 manifest。
docker tag "$IMAGE:$TAG" "$IMAGE:latest"
target_id="$(docker image inspect "$IMAGE:$TAG" --format '{{.Id}}')"
docker compose up -d --force-recreate

deadline=$((SECONDS + HEALTH_TIMEOUT))
status=starting
while (( SECONDS < deadline )); do
  status="$(docker inspect -f '{{.State.Health.Status}}' suk 2>/dev/null || echo missing)"
  [[ "$status" == healthy ]] && break
  sleep 3
done

running_id="$(docker inspect -f '{{.Image}}' suk 2>/dev/null || true)"
if [[ "$status" == healthy && "$running_id" != "$target_id" ]]; then
  echo "!! 容器仍在跑旧镜像（$running_id），期望 $target_id" >&2
  status=stale-image
fi

if [[ "$status" != healthy ]]; then
  echo "!! 健康检查未通过（$status），最后 80 行日志：" >&2
  docker logs --tail 80 suk >&2 || true
  rollback || true
  exit 1
fi

echo "$TAG" > .suk-image
docker inspect -f '{{.Config.Image}} {{.Image}}' suk
echo "==> 升级完成：$TAG"
REMOTE
