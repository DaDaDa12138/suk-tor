#!/usr/bin/env bash
# 本地镜像冒烟：临时数据目录起容器，验证健康检查、安全头、首页与列表接口。
# 用法：scripts/verify.sh [IMAGE]     默认 nick404/suk:latest
set -euo pipefail
cd "$(dirname "$0")/.."

IMAGE=${1:-${IMAGE:-nick404/suk:latest}}
PORT=${PORT:-18799}
NAME=suk-verify
DATA=$(mktemp -d "${TMPDIR:-/tmp}/suk-verify.XXXXXX")

cleanup() { docker rm -f "$NAME" >/dev/null 2>&1 || true; rm -rf "$DATA"; }
trap cleanup EXIT

docker rm -f "$NAME" >/dev/null 2>&1 || true
echo "==> 启动 $IMAGE"
docker run -d --name "$NAME" -p "127.0.0.1:$PORT:8787" \
  -e SUK_WORKERS=0 -e SUK_DATA_DIR=/data -v "$DATA:/data" "$IMAGE" >/dev/null

for _ in $(seq 1 40); do
  if curl -fsS "http://127.0.0.1:$PORT/api/health" >/tmp/suk-health.json 2>/dev/null; then break; fi
  sleep 1
done
[[ -s /tmp/suk-health.json ]] || { echo "!! /api/health 未就绪" >&2; docker logs --tail 60 "$NAME" >&2; exit 1; }

python3 - <<'PY'
import json
body = json.load(open("/tmp/suk-health.json"))
assert body.get("ok") is not False, body
print("health:", json.dumps({k: body.get(k) for k in ("ok", "db", "workers")}, ensure_ascii=False)[:200])
PY

echo "==> 检查安全头"
headers=$(curl -fsS -D - -o /dev/null "http://127.0.0.1:$PORT/api/health")
for h in x-content-type-options referrer-policy x-frame-options; do
  grep -qi "^$h:" <<<"$headers" || { echo "!! 缺少 $h" >&2; exit 1; }
done
grep -qi '^x-response-time:' <<<"$headers" || { echo "!! 缺少 X-Response-Time" >&2; exit 1; }

echo "==> 首页"
curl -fsS "http://127.0.0.1:$PORT/" | grep -qi '<div id="root"' || { echo "!! 首页 HTML 异常" >&2; exit 1; }
echo "==> 列表（未登录返回 401 也算通过路由）"
code=$(curl -s -o /dev/null -w '%{http_code}' "http://127.0.0.1:$PORT/api/feed?limit=1")
[[ "$code" == 200 || "$code" == 401 ]] || { echo "!! /api/feed -> $code" >&2; exit 1; }

echo "==> 镜像冒烟通过（$IMAGE）"
