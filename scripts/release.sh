#!/usr/bin/env bash
# 构建隔离的本地候选镜像（不覆盖正式 tag、不推送 latest；正式版本必须由 CI 在通过测试后发布）。
# 用法：scripts/release.sh [TAG]        默认 TAG=$(date +%F)
#       PUSH=0 scripts/release.sh      只构建不推
#       PUSH=1 scripts/release.sh      只推送唯一候选 tag（不推送正式 tag，不推 latest）
#       PLATFORM=linux/arm64 ...       交叉构建
set -euo pipefail
cd "$(dirname "$0")/.."

IMAGE=${IMAGE:-nick404/suk}
TAG=${1:-${TAG:-$(date +%F)}}
PLATFORM=${PLATFORM:-linux/amd64}
PUSH=${PUSH:-1}
CANDIDATE_TAG=${CANDIDATE_TAG:-candidate-${TAG}-$(date +%s)}

die() { echo "release: $*" >&2; exit 1; }

[[ "$TAG" =~ ^[0-9]{4}-[0-9]{2}-[0-9]{2}[a-z]+$ ]] || die "非法正式 tag：$TAG（应为 YYYY-MM-DDx）"
[[ "$CANDIDATE_TAG" =~ ^candidate-[A-Za-z0-9._-]+$ ]] || die "非法候选 tag：$CANDIDATE_TAG"
command -v docker >/dev/null || die "找不到 docker"

if [[ -n "$(git status --porcelain 2>/dev/null || true)" ]]; then
  echo "release: 工作区有未提交改动，构建产物会包含它们（继续）" >&2
fi

if docker buildx version >/dev/null 2>&1; then
  if docker buildx imagetools inspect "$IMAGE:$TAG" >/dev/null 2>&1; then
    die "远端已存在 $IMAGE:$TAG；已发布 tag 不可覆盖，请使用新 patch tag"
  fi
fi

echo "==> build candidate $IMAGE:$CANDIDATE_TAG ($PLATFORM; formal tag $TAG)"
docker build --platform "$PLATFORM" -t "$IMAGE:$CANDIDATE_TAG" .

if [[ "$PUSH" != "1" ]]; then
  echo "==> 已跳过推送（PUSH=0）；本地候选：$IMAGE:$CANDIDATE_TAG"
  exit 0
fi

if docker buildx version >/dev/null 2>&1; then
  if docker buildx imagetools inspect "$IMAGE:$CANDIDATE_TAG" >/dev/null 2>&1; then
    die "候选 tag 已存在：$CANDIDATE_TAG；请使用新的 CANDIDATE_TAG"
  fi
fi
echo "==> push candidate $IMAGE:$CANDIDATE_TAG（不推正式 tag，不推 latest；正式版本走 CI Release）"
docker push "$IMAGE:$CANDIDATE_TAG"

if docker buildx version >/dev/null 2>&1; then
  digest=$(docker buildx imagetools inspect "$IMAGE:$CANDIDATE_TAG" --format '{{json .Manifest.Digest}}' 2>/dev/null || true)
  [[ -n "$digest" ]] && echo "==> 候选远端 digest：$digest"
fi
echo "==> 完成。正式发布请用 CI Release workflow；本地候选不会被生产采用。"
