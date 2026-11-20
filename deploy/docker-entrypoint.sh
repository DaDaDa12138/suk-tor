#!/bin/sh
# 容器以 root 起步，把 /data 修成应用用户可写，再降权执行真正的命令。
# 这样宿主机上的 ./data 是 root 建的也不会启动失败（Bind mount 会覆盖镜像里的 chown）。
set -e

APP_UID=10001
APP_GID=10001

if [ "$(id -u)" = "0" ]; then
    mkdir -p "${SUK_DATA_DIR:-/data}"
    chown -R "$APP_UID:$APP_GID" "${SUK_DATA_DIR:-/data}" 2>/dev/null || true
    exec setpriv --reuid="$APP_UID" --regid="$APP_GID" --clear-groups "$@"
fi

exec "$@"
