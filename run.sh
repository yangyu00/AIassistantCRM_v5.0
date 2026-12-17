#!/usr/bin/env bash
# AIassistantCRM_v5.0：用 docker run 一键起 15 个常驻进程，本脚本是唯一的容器启动入口。
# 参考 doc2md-api/run.sh 的模式（整目录挂载 / 非 root / 端口取 .env / 启动前自检）。
# 详细用法见同目录的 how_to_run.txt。
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$ROOT_DIR"

IMAGE="${IMAGE:-aiassistantcrm:v5.0}"
NAME="${NAME:-crm5}"

# 容器以「宿主机当前用户」的 uid/gid 运行：bind mount 按数字 uid 判权，
# 容器写出的 log/ 与各包 runtime/ 产物属主就是宿主机当前用户，不用 sudo 即可改删。
RUN_UID="${RUN_UID:-$(id -u)}"
RUN_GID="${RUN_GID:-$(id -g)}"

# 端口：与容器内 app_config.resolve_port() 读的是同一份 /app/.env 的 CRM_PORT。
# 优先级：显式 PORT 环境变量 > .env 里的 CRM_PORT > 默认 8989。
# 刻意不用 --env-file、也不传 -e CRM_PORT：docker run 会在「创建容器」时把值固化，
# restart 不重读；本项目的配置体系是各包进程启动时自己读包内 .env。
_env_port() {
  [ -f "$ROOT_DIR/.env" ] || return 0
  grep -E '^[[:space:]]*CRM_PORT[[:space:]]*=' "$ROOT_DIR/.env" 2>/dev/null \
    | tail -n 1 | cut -d= -f2 | tr -d '[:space:]' || true
}
PORT="${PORT:-$(_env_port)}"
PORT="${PORT:-8989}"
if ! [[ "$PORT" =~ ^[0-9]+$ ]] || [ "$PORT" -lt 1 ] || [ "$PORT" -gt 65535 ]; then
  echo ".env 的 CRM_PORT 必须是 1~65535 的整数，当前值: ${PORT}" >&2
  exit 1
fi

if [ "$RUN_UID" = "0" ]; then
  echo "警告：当前以 root(uid=0) 启动，容器内 15 个进程仍是 root，" >&2
  echo "      写出的 log/ 与 runtime/ 产物属主会是 root，宿主机清理时可能仍需 sudo。" >&2
  echo "      建议用普通用户执行 ./run.sh，或显式指定 RUN_UID=<uid> RUN_GID=<gid>。" >&2
fi

if [ ! -f .env ]; then
  echo "缺少 .env，请先执行：cp .env.example .env 并按实际环境填写" >&2
  exit 1
fi

# 镜像由使用者自行准备，本脚本只做「存在性检查」，不自动 build、也不自动 load 镜像包。
# 事前手动准备（二选一）：
#   a) 加载离线镜像包：docker load -i aiassistantcrm-v50-image.tar
#   b) 从源码构建：    docker build -t aiassistantcrm:v5.0 .
if ! docker image inspect "$IMAGE" >/dev/null 2>&1; then
  echo "镜像 $IMAGE 不存在。请先手动准备镜像（二选一）：" >&2
  echo "  a) docker load -i aiassistantcrm-v50-image.tar" >&2
  echo "  b) docker build -t $IMAGE ." >&2
  exit 1
fi

# 非 root 进程必须能写挂载目录；实际写探针文件，比 test -w 更贴近容器真实行为。
_check_writable() {
  local d="$1" probe="$1/.write_probe.$$"
  if ! (umask 022; : > "$probe") 2>/dev/null; then
    echo "目录不可写: $d (uid=$RUN_UID)" >&2
    echo "一次性修复：sudo chown -R $RUN_UID:$RUN_GID $ROOT_DIR" >&2
    exit 1
  fi
  rm -f "$probe" 2>/dev/null || true
}
_check_writable "$ROOT_DIR"

# 预建全部产物目录并逐个自检：避免容器起来后写产物失败却只记在日志里。
# 这些目录都在挂载目录之内，不需要再单独 -v 产物卷。
PRODUCT_DIRS=(
  log/startup
  call_stat/runtime call_stat/runtime/export
  req_log/runtime req_log/runtime/export
  local_excel2db/runtime/sqlite_db local_excel2db/runtime/state local_excel2db/runtime/log
  sftp_avl2db/runtime/sqlite_db sftp_avl2db/runtime/local_files
  sftp_avl2db/runtime/state sftp_avl2db/runtime/log
)
for d in "${PRODUCT_DIRS[@]}"; do
  mkdir -p "$d"
  _check_writable "$ROOT_DIR/$d"
done

# 旧版 root 容器留下的 db / 日志属主是 root，非 root 进程改不动也删不掉。
if [ "$RUN_UID" != "0" ]; then
  stale=""
  for d in "${PRODUCT_DIRS[@]}"; do
    hit="$(find "$d" -mindepth 1 ! -user "$RUN_UID" -print -quit 2>/dev/null || true)"
    if [ -n "$hit" ]; then stale="$hit"; break; fi
  done
  if [ -n "$stale" ]; then
    echo "检测到旧版 root 生成的产物: $stale" >&2
    echo "非 root 容器无法改写它。一次性修复：sudo chown -R $RUN_UID:$RUN_GID log call_stat/runtime req_log/runtime local_excel2db/runtime sftp_avl2db/runtime" >&2
    exit 1
  fi
fi

# 整个项目挂进 /app；镜像 ENTRYPOINT 是 sh /app/docker-entrypoint.sh，
# 脚本本身也来自挂载目录 —— 改代码 / 改 .env / 改入口脚本后 docker restart 即生效，
# 只有 requirements.txt 变更才需要重新 build 镜像。
# 注意：刻意不用 --env-file .env（创建时固化、restart 不重读，且优先级高于各包 .env）。
MOUNT=(-v "$ROOT_DIR:/app")
# --user 用数字 uid/gid，容器内没有对应 passwd 条目时把 HOME 指到 /tmp。
RUN_AS=(--user "$RUN_UID:$RUN_GID" -e HOME=/tmp)

# 不带参数：启动常驻容器；镜像 CMD ["full"] 由 docker-entrypoint.sh 起 15 个进程
# （12 AVL 写入 + 维表轮询 + req_log 每日导出 + 在线 API），PID 1 负责信号转发。
if [ "$#" -eq 0 ]; then
  if docker ps -a --format '{{.Names}}' | grep -qx "$NAME"; then
    echo "容器 $NAME 已存在。如需重建，请先执行：docker rm -f $NAME" >&2
    exit 1
  fi
  exec docker run -dit \
    --name "$NAME" \
    --restart unless-stopped \
    -p "${PORT}:${PORT}" \
    "${MOUNT[@]}" \
    "${RUN_AS[@]}" \
    "$IMAGE"
fi

# 带参数：一次性任务（自检 / 单次补跑 / 调试），退出后自动删除容器。
# 参数会覆盖 CMD，落到 docker-entrypoint.sh 的 *) exec "$@" 分支。
# 一次性任务不做端口映射，避免与已在运行的常驻服务抢占宿主端口。
exec docker run --rm \
  "${MOUNT[@]}" \
  "${RUN_AS[@]}" \
  "$IMAGE" "$@"
