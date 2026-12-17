#!/usr/bin/env bash
# 远端生产升级：显式拉 tag → retag latest → 重建容器 → 等健康检查。
# 失败时只允许自动回滚到最低安全版本（默认 v2026-12-17c），且回滚前必须把待自动发送
# 的授权候补改成 blocked；低于最低安全版本则禁止回滚，直接停止服务等待人工复核。
# 用法：scripts/upgrade.sh TAG
#       HOST=root@1.2.3.4 SSH_PORT=22 scripts/upgrade.sh 2026-11-24a
set -euo pipefail
cd "$(dirname "$0")/.."

IMAGE=${IMAGE:-nick404/suk}
TAG=${1:-}
HOST=${HOST:?请设置 HOST=user@server}
SSH_PORT=${SSH_PORT:-22}
HEALTH_TIMEOUT=${HEALTH_TIMEOUT:-90}
MIN_SAFE_TAG=${MIN_SAFE_TAG:-2026-12-17c}
SUK_DIR=${SUK_DIR:-/opt/suk}
GATE_B64='IyEvdXNyL2Jpbi9lbnYgcHl0aG9uMwoiIiLlm57mu5rlronlhajpl7jvvJrlnKjmioogU3VrLVRvciDpmY3nuqfliLDml6fplZzlg4/kuYvliY3mo4Dmn6Uv5pS25bC+44CCCgrnlKjms5XvvIjlnKjlrr/kuLvmnLrnlKjnm67moIfplZzlg4/ph4znmoQgcHl0aG9uIOaJp+ihjO+8jOWPquaJk+W8gCBTUUxpdGXvvIzkuI3lkK/liqjlupTnlKjvvInvvJoKICBweXRob24gcm9sbGJhY2tfZ2F0ZS5weSAtLWRiIC9kYXRhL3N1ay5kYiAtLXRhcmdldCAyMDI2LTEyLTE3YyAtLW1pbi1zYWZlIDIwMjYtMTItMTdjCgrpgIDlh7rnoIHvvJoKICAwICDlhYHorrjlm57mu5rvvIjoi6UgdGFyZ2V0IDw9IOacgOS9juWuieWFqOeJiOacrO+8jOW3suWFiOmYu+aWreaJgOacieW+heiHquWKqOWPkemAgeaOiOadg++8iQogIDMgIOemgeatouWbnua7mu+8iOebruagh+eJiOacrOS9juS6juacgOS9juWuieWFqOeJiOacrO+8jOaIluaVsOaNruW6k+eKtuaAgeaXoOazleehruiupO+8iQogIDIgIOWPguaVsC/nlKjms5XplJnor68KCuS4uuS7gOS5iOmcgOimgeWug++8mgogIHYyMDI2LTEyLTE3YiDlj4rmm7Tml6nniYjmnKzku43luKYgcUJpdHRvcnJlbnQg5o6n5Yi26IO95Yqb77yM5LiU5rKh5pyJIHBvbGljeV9zdGF0Ze+8mwogIHYyMDI2LTEyLTE3YyDomb3lt7LmlLbmlZvkuLrlj6ror7sr5o+Q5Lqk77yM5L2G5LuN5Lya6Ieq5Yqo5Y+R6YCBIHBvbGljeV9zdGF0ZT0nYXV0aG9yaXplZCcg55qE5YCZ6KGl44CCCiAg6Ieq5Yqo5Zue5rua6buY6K6k5Y+q6IO96YCA5Yiw5pyA5L2O5a6J5YWo54mI5pys77yM5bm25LiU5b+F6aG75Zyo5pen54mI5pys5ZCv5Yqo5YmN5oqK5b6F6Ieq5Yqo5Y+R6YCB6KGM5pS55Li6CiAgcG9saWN5X3N0YXRlPSdibG9ja2VkJ++8jOmBv+WFjeaXpyB3b3JrZXIg5LiA5ZCv5Yqo5bCx5Y+R5Ye655So5oi35rKh5pyJ5piO56Gu5o6I5p2D55qE5paw5Lu75Yqh44CCCiIiIgpmcm9tIF9fZnV0dXJlX18gaW1wb3J0IGFubm90YXRpb25zCgppbXBvcnQgYXJncGFyc2UKaW1wb3J0IGpzb24KaW1wb3J0IHJlCmltcG9ydCBzcWxpdGUzCmltcG9ydCBzeXMKClRBR19SRSA9IHJlLmNvbXBpbGUociJeW0EtWmEtejAtOV1bQS1aYS16MC05Ll8tXXswLDYzfSQiKQoKCmRlZiBfZW1pdChwYXlsb2FkOiBkaWN0KSAtPiBOb25lOgogICAgcHJpbnQoanNvbi5kdW1wcyhwYXlsb2FkLCBlbnN1cmVfYXNjaWk9RmFsc2UpKQoKCmRlZiBfdGFibGVfZXhpc3RzKGNvbm46IHNxbGl0ZTMuQ29ubmVjdGlvbiwgbmFtZTogc3RyKSAtPiBib29sOgogICAgcm93ID0gY29ubi5leGVjdXRlKAogICAgICAgICJTRUxFQ1QgMSBGUk9NIHNxbGl0ZV9tYXN0ZXIgV0hFUkUgdHlwZT0ndGFibGUnIEFORCBuYW1lPT8iLCAobmFtZSwpCiAgICApLmZldGNob25lKCkKICAgIHJldHVybiByb3cgaXMgbm90IE5vbmUKCgpkZWYgX2NvbHVtbnMoY29ubjogc3FsaXRlMy5Db25uZWN0aW9uLCB0YWJsZTogc3RyKSAtPiBzZXRbc3RyXToKICAgIHJldHVybiB7c3RyKHJbMV0pIGZvciByIGluIGNvbm4uZXhlY3V0ZShmIlBSQUdNQSB0YWJsZV9pbmZvKHt0YWJsZX0pIikuZmV0Y2hhbGwoKX0KCgpkZWYgZ2F0ZShkYl9wYXRoOiBzdHIsIHRhcmdldDogc3RyLCBtaW5fc2FmZTogc3RyKSAtPiBpbnQ6CiAgICBpZiBub3QgVEFHX1JFLm1hdGNoKHRhcmdldCBvciAiIikgb3Igbm90IFRBR19SRS5tYXRjaChtaW5fc2FmZSBvciAiIik6CiAgICAgICAgX2VtaXQoeyJvayI6IEZhbHNlLCAiYWN0aW9uIjogImludmFsaWRfdGFnIiwgInRhcmdldCI6IHRhcmdldCwgIm1pbl9zYWZlIjogbWluX3NhZmV9KQogICAgICAgIHJldHVybiAyCiAgICBpZiB0YXJnZXQgPCBtaW5fc2FmZToKICAgICAgICBfZW1pdCh7CiAgICAgICAgICAgICJvayI6IEZhbHNlLAogICAgICAgICAgICAiYWN0aW9uIjogImZvcmJpZF9yb2xsYmFjayIsCiAgICAgICAgICAgICJ0YXJnZXQiOiB0YXJnZXQsCiAgICAgICAgICAgICJtaW5fc2FmZSI6IG1pbl9zYWZlLAogICAgICAgICAgICAicmVhc29uIjogKAogICAgICAgICAgICAgICAgZiLlm57mu5rnm67moIcge3RhcmdldH0g5L2O5LqO5pyA5L2O5a6J5YWo54mI5pysIHttaW5fc2FmZX3vvJrml6fniYjmnKzku43luKYgcUIg5o6n5Yi25oiW5pyq5Y+X5L+d5oqk55qE6Ieq5Yqo5Y+R6YCB77yMIgogICAgICAgICAgICAgICAgIuemgeatouiHquWKqOWbnua7mu+8m+ivt+WBnOatouacjeWKoeW5tuS6uuW3peWkjeaguOOAgiIKICAgICAgICAgICAgKSwKICAgICAgICB9KQogICAgICAgIHJldHVybiAzCgogICAgdHJ5OgogICAgICAgIGNvbm4gPSBzcWxpdGUzLmNvbm5lY3QoZGJfcGF0aCwgdGltZW91dD0xMC4wKQogICAgZXhjZXB0IHNxbGl0ZTMuRXJyb3IgYXMgZXhjOgogICAgICAgIF9lbWl0KHsib2siOiBGYWxzZSwgImFjdGlvbiI6ICJkYl91bmF2YWlsYWJsZSIsICJ0YXJnZXQiOiB0YXJnZXQsICJlcnJvciI6IHN0cihleGMpfSkKICAgICAgICByZXR1cm4gMwogICAgdHJ5OgogICAgICAgIGlmIG5vdCBfdGFibGVfZXhpc3RzKGNvbm4sICJkZWZlcnJlZF9kb3dubG9hZHMiKToKICAgICAgICAgICAgX2VtaXQoewogICAgICAgICAgICAgICAgIm9rIjogRmFsc2UsCiAgICAgICAgICAgICAgICAiYWN0aW9uIjogInNjaGVtYV91bmtub3duIiwKICAgICAgICAgICAgICAgICJ0YXJnZXQiOiB0YXJnZXQsCiAgICAgICAgICAgICAgICAicmVhc29uIjogIuaVsOaNruW6k+e8uuWwkSBkZWZlcnJlZF9kb3dubG9hZHMg6KGo77yM5peg5rOV56Gu6K6k5pen54mI5pys5ZCv5Yqo5ZCO5LiN5Lya6Ieq5Yqo5Y+R6YCB77yb5YGc5q2i5bm25Lq65bel5aSN5qC444CCIiwKICAgICAgICAgICAgfSkKICAgICAgICAgICAgcmV0dXJuIDMKICAgICAgICBjb2xzID0gX2NvbHVtbnMoY29ubiwgImRlZmVycmVkX2Rvd25sb2FkcyIpCiAgICAgICAgcmVxdWlyZWQgPSB7InN0YXR1cyIsICJwb2xpY3lfc3RhdGUiLCAicG9saWN5X3JlYXNvbiIsICJjbGFpbV9hdCIsICJjbGFpbV9vd25lciIsICJwcmlvcml0eSJ9CiAgICAgICAgaWYgbm90IHJlcXVpcmVkLmlzc3Vic2V0KGNvbHMpOgogICAgICAgICAgICBfZW1pdCh7CiAgICAgICAgICAgICAgICAib2siOiBGYWxzZSwKICAgICAgICAgICAgICAgICJhY3Rpb24iOiAic2NoZW1hX3Vua25vd24iLAogICAgICAgICAgICAgICAgInRhcmdldCI6IHRhcmdldCwKICAgICAgICAgICAgICAgICJyZWFzb24iOiAiZGVmZXJyZWRfZG93bmxvYWRzIOe8uuWwkeWuieWFqOWbnua7muaJgOmcgOWIl++8iHBvbGljeV9zdGF0ZSDnrYnvvInvvIzml6Dms5Xnoa7orqTnirbmgIHvvJvlgZzmraLlubbkurrlt6XlpI3moLjjgIIiLAogICAgICAgICAgICAgICAgIm1pc3NpbmciOiBzb3J0ZWQocmVxdWlyZWQgLSBjb2xzKSwKICAgICAgICAgICAgfSkKICAgICAgICAgICAgcmV0dXJuIDMKCiAgICAgICAgYmxvY2tlZCA9IDAKICAgICAgICBpZiB0YXJnZXQgPD0gbWluX3NhZmU6CiAgICAgICAgICAgICMg5pen54mI5pys5Y+q6K6kICdhdXRob3JpemVkJyDkvJroh6rliqjlj5HpgIHvvJvlhYjmiormiYDmnIkgd2FpdGluZyDmjojmnYPooYzmlLnmiJAgYmxvY2tlZOOAggogICAgICAgICAgICAjIHNlbnQvY2FuY2VsbGVkL2V4cGlyZWQg57uI5oCB5LiN5pS577yb5bey5a2Y5Zyo55qEIGJsb2NrZWQvbGVnYWN5X3JldmlldyDkuI3liqjjgIIKICAgICAgICAgICAgY3VyID0gY29ubi5leGVjdXRlKAogICAgICAgICAgICAgICAgIlVQREFURSBkZWZlcnJlZF9kb3dubG9hZHMgIgogICAgICAgICAgICAgICAgIlNFVCBwb2xpY3lfc3RhdGU9J2Jsb2NrZWQnLCAiCiAgICAgICAgICAgICAgICAiICAgIHBvbGljeV9yZWFzb249J+Wbnua7muWJjemYu+aWre+8mumcgOS6uuW3peWkjeaguOWQjumHjeaWsOaOiOadgycsICIKICAgICAgICAgICAgICAgICIgICAgcHJpb3JpdHk9MCwgY2xhaW1fYXQ9MCwgY2xhaW1fb3duZXI9TlVMTCAiCiAgICAgICAgICAgICAgICAiV0hFUkUgc3RhdHVzPSd3YWl0aW5nJyBBTkQgcG9saWN5X3N0YXRlPSdhdXRob3JpemVkJyIKICAgICAgICAgICAgKQogICAgICAgICAgICBibG9ja2VkID0gaW50KGN1ci5yb3djb3VudCBvciAwKQogICAgICAgICAgICBjb25uLmNvbW1pdCgpCiAgICAgICAgICAgIHJlbWFpbmluZyA9IGNvbm4uZXhlY3V0ZSgKICAgICAgICAgICAgICAgICJTRUxFQ1QgQ09VTlQoKikgRlJPTSBkZWZlcnJlZF9kb3dubG9hZHMgV0hFUkUgc3RhdHVzPSd3YWl0aW5nJyBBTkQgcG9saWN5X3N0YXRlPSdhdXRob3JpemVkJyIKICAgICAgICAgICAgKS5mZXRjaG9uZSgpWzBdCiAgICAgICAgICAgIGlmIHJlbWFpbmluZzoKICAgICAgICAgICAgICAgIF9lbWl0KHsKICAgICAgICAgICAgICAgICAgICAib2siOiBGYWxzZSwKICAgICAgICAgICAgICAgICAgICAiYWN0aW9uIjogImJsb2NrX2luY29tcGxldGUiLAogICAgICAgICAgICAgICAgICAgICJ0YXJnZXQiOiB0YXJnZXQsCiAgICAgICAgICAgICAgICAgICAgImJsb2NrZWQiOiBibG9ja2VkLAogICAgICAgICAgICAgICAgICAgICJyZW1haW5pbmdfYXV0aG9yaXplZCI6IHJlbWFpbmluZywKICAgICAgICAgICAgICAgIH0pCiAgICAgICAgICAgICAgICByZXR1cm4gMwogICAgICAgICAgICBfZW1pdCh7CiAgICAgICAgICAgICAgICAib2siOiBUcnVlLAogICAgICAgICAgICAgICAgImFjdGlvbiI6ICJibG9ja19wZW5kaW5nX2F1dGhvcml6ZWQiLAogICAgICAgICAgICAgICAgInRhcmdldCI6IHRhcmdldCwKICAgICAgICAgICAgICAgICJtaW5fc2FmZSI6IG1pbl9zYWZlLAogICAgICAgICAgICAgICAgImJsb2NrZWQiOiBibG9ja2VkLAogICAgICAgICAgICAgICAgInJlbWFpbmluZ19hdXRob3JpemVkIjogMCwKICAgICAgICAgICAgfSkKICAgICAgICAgICAgcmV0dXJuIDAKCiAgICAgICAgX2VtaXQoeyJvayI6IFRydWUsICJhY3Rpb24iOiAiYWxsb3ciLCAidGFyZ2V0IjogdGFyZ2V0LCAibWluX3NhZmUiOiBtaW5fc2FmZX0pCiAgICAgICAgcmV0dXJuIDAKICAgIGV4Y2VwdCBzcWxpdGUzLkVycm9yIGFzIGV4YzoKICAgICAgICBfZW1pdCh7Im9rIjogRmFsc2UsICJhY3Rpb24iOiAiZGJfZXJyb3IiLCAidGFyZ2V0IjogdGFyZ2V0LCAiZXJyb3IiOiBzdHIoZXhjKX0pCiAgICAgICAgcmV0dXJuIDMKICAgIGZpbmFsbHk6CiAgICAgICAgY29ubi5jbG9zZSgpCgoKZGVmIG1haW4oYXJndjogbGlzdFtzdHJdIHwgTm9uZSA9IE5vbmUpIC0+IGludDoKICAgIHBhcnNlciA9IGFyZ3BhcnNlLkFyZ3VtZW50UGFyc2VyKGRlc2NyaXB0aW9uPSJTdWstVG9yIOWbnua7muWuieWFqOmXuCIpCiAgICBwYXJzZXIuYWRkX2FyZ3VtZW50KCItLWRiIiwgcmVxdWlyZWQ9VHJ1ZSkKICAgIHBhcnNlci5hZGRfYXJndW1lbnQoIi0tdGFyZ2V0IiwgcmVxdWlyZWQ9VHJ1ZSkKICAgIHBhcnNlci5hZGRfYXJndW1lbnQoIi0tbWluLXNhZmUiLCBkZWZhdWx0PSIyMDI2LTEyLTE3YyIpCiAgICBhcmdzID0gcGFyc2VyLnBhcnNlX2FyZ3MoYXJndikKICAgIHJldHVybiBnYXRlKGFyZ3MuZGIsIGFyZ3MudGFyZ2V0LCBhcmdzLm1pbl9zYWZlKQoKCmlmIF9fbmFtZV9fID09ICJfX21haW5fXyI6CiAgICBzeXMuZXhpdChtYWluKCkpCg=='

[[ -n "$TAG" ]] || { echo "用法：$0 TAG（例如 2026-11-24a）" >&2; exit 2; }
[[ "$TAG" =~ ^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$ ]] || { echo "非法 tag：$TAG" >&2; exit 2; }
[[ "$MIN_SAFE_TAG" =~ ^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$ ]] || { echo "非法 MIN_SAFE_TAG：$MIN_SAFE_TAG" >&2; exit 2; }

echo "==> 升级 $HOST → $IMAGE:$TAG（最低安全回滚版本 $MIN_SAFE_TAG）"
ssh -p "$SSH_PORT" -o BatchMode=yes "$HOST" \
  "IMAGE='$IMAGE' TAG='$TAG' HEALTH_TIMEOUT='$HEALTH_TIMEOUT' MIN_SAFE_TAG='$MIN_SAFE_TAG' SUK_DIR='$SUK_DIR' GATE_B64='$GATE_B64' bash -s" <<'REMOTE'
set -euo pipefail
cd "$SUK_DIR"

prev="$(cat .suk-image 2>/dev/null || true)"

stop_service() {
  # 停止容器而不是删除容器/数据；保留现场供人工复核。
  docker compose stop suk >/dev/null 2>&1 || docker stop suk >/dev/null 2>&1 || true
}

run_gate() {
  local target="$1"
  printf '%s' "$GATE_B64" | base64 -d | \
    docker run --rm -i --entrypoint python -v "$SUK_DIR/data:/data" \
      "$IMAGE:$TAG" - --db /data/suk.db --target "$target" --min-safe "$MIN_SAFE_TAG"
}

rollback() {
  if [[ -z "$prev" ]]; then
    echo "!! 没有可回滚的上一版 tag；停止服务等待人工复核" >&2
    stop_service
    return 1
  fi
  echo "==> 回滚安全闸：检查 $prev" >&2
  if ! run_gate "$prev"; then
    echo "!! 安全闸拒绝自动回滚到 $prev；已停止服务，等待人工复核（未启动旧版本 worker）" >&2
    stop_service
    return 1
  fi
  echo "==> 回滚到 $prev" >&2
  if ! docker pull "$IMAGE:$prev" >/dev/null; then
    echo "!! 拉取回滚镜像失败；停止服务等待人工复核" >&2
    stop_service
    return 1
  fi
  if ! docker tag "$IMAGE:$prev" "$IMAGE:latest"; then
    stop_service
    return 1
  fi
  if ! docker compose up -d --force-recreate; then
    echo "!! 回滚容器启动失败；停止服务等待人工复核" >&2
    stop_service
    return 1
  fi
  local prev_id
  prev_id="$(docker image inspect "$IMAGE:$prev" --format '{{.Id}}')"
  for _ in $(seq 1 30); do
    local st rid
    st="$(docker inspect -f '{{.State.Health.Status}}' suk 2>/dev/null || echo starting)"
    rid="$(docker inspect -f '{{.Image}}' suk 2>/dev/null || true)"
    if [[ "$st" == healthy && "$rid" == "$prev_id" ]]; then
      echo "$prev" > .suk-image
      echo "==> 已回滚到 $prev" >&2
      return 0
    fi
    sleep 2
  done
  echo "!! 回滚后仍未健康或镜像不符；停止服务等待人工复核" >&2
  stop_service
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
  if ! rollback; then
    echo "!! 升级失败且无法安全回滚；服务已停止，请人工复核后再决定是否启动" >&2
  fi
  exit 1
fi

# 只有新版本健康后才推进 previous；失败时保留原来的 .suk-previous 语义。
if [[ -n "$prev" ]]; then
  printf '%s\n' "$prev" > .suk-previous
fi
printf '%s\n' "$TAG" > .suk-image
docker inspect -f '{{.Config.Image}} {{.Image}}' suk
echo "==> 升级完成：$TAG"
REMOTE
