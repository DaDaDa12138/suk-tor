#!/usr/bin/env bash
# 构建并推送带日期 tag 的镜像。生产只认 tag，不认 latest 的隐式更新。
# 用法：scripts/release.sh [TAG]        默认 TAG=$(date +%F)
#       PUSH=0 scripts/release.sh      只构建不推
#       PLATFORM=linux/arm64 ...       交叉构建
set -euo pipefail
cd "$(dirname "$0")/.."

IMAGE=${IMAGE:-nick404/suk}
TAG=${1:-${TAG:-$(date +%F)}}
PLATFORM=${PLATFORM:-linux/amd64}
PUSH=${PUSH:-1}

die() { echo "release: $*" >&2; exit 1; }

[[ "$TAG" =~ ^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$ ]] || die "非法 tag：$TAG"
command -v docker >/dev/null || die "找不到 docker"

if [[ -n "$(git status --porcelain 2>/dev/null || true)" ]]; then
  echo "release: 工作区有未提交改动，构建产物会包含它们（继续）" >&2
fi

echo "==> build $IMAGE:$TAG ($PLATFORM)"
docker build --platform "$PLATFORM" -t "$IMAGE:$TAG" -t "$IMAGE:latest" .

if [[ "$PUSH" != "1" ]]; then
  echo "==> 已跳过推送（PUSH=0）；本地 tag：$IMAGE:$TAG"
  exit 0
fi

echo "==> push $IMAGE:$TAG"
docker push "$IMAGE:$TAG"
echo "==> push $IMAGE:latest"
docker push "$IMAGE:latest"

if docker buildx version >/dev/null 2>&1; then
  digest=$(docker buildx imagetools inspect "$IMAGE:$TAG" --format '{{json .Manifest.Digest}}' 2>/dev/null || true)
  [[ -n "$digest" ]] && echo "==> 远端 digest：$digest"
fi
echo "==> 完成。远端升级：scripts/upgrade.sh $TAG"
