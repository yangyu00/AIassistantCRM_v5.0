#!/bin/sh
# AIassistantCRM_v5.0 容器入口：PID 1，负责首次初始化、15 进程编排与信号转发。
#   full  —— 默认（镜像 CMD）：12 个 AVL 写入 + 维表轮询 + 每日 AVL 导出 + 在线 API
#   api   —— 只起在线 API（本地联调）
#   shell —— 进入容器调试
#   其它  —— 原样 exec，例如 ./run.sh python -m req_log --self-check
#
# 支持整目录挂载：-v <宿主机项目目录>:/app
#   · 代码 / 各包 .env / excels/ 全部来自宿主机，改完 docker restart 即生效
#   · 本脚本本身也在挂载目录内（镜像 ENTRYPOINT 用 sh 调用），不再 install 到
#     /usr/local/bin —— 旧镜像固化 14 进程版脚本、挂载覆盖不到，导致 req_log 不起
#   · 解释器与 site-packages 在 /usr/local，不会被 /app 覆盖
#   · runtime/ log/ 等产物会写回宿主机目录，由 ./run.sh 保证 uid 可写
#   · 端口只由 /app/.env 的 CRM_PORT 决定（app_config.resolve_port()），
#     不再用 -e CRM_PORT 写回 /app/.env，避免创建容器时固化配置
set -eu

cd /app

# 整目录挂载最常见的踩坑：挂错代码版本或挂成空目录
if [ ! -f app_config.py ] || [ ! -f local_excel2db/registry.json ]; then
    echo "[entrypoint][ERROR] /app 不是本项目根目录" >&2
    echo "  期望包含: app_config.py requirements.txt main.py IOP/ call_stat/ local_excel2db/ sftp_avl2db/ services/ excels/" >&2
    echo "  请挂载 codeload tarball 解出的目录（不要用其它代码快照）" >&2
    exit 2
fi

mkdir -p log/startup \
         call_stat/runtime call_stat/runtime/export \
         req_log/runtime req_log/runtime/export \
         local_excel2db/runtime/sqlite_db local_excel2db/runtime/state local_excel2db/runtime/log \
         sftp_avl2db/runtime/sqlite_db sftp_avl2db/runtime/local_files \
         sftp_avl2db/runtime/state sftp_avl2db/runtime/log

# 整目录挂载会遮蔽镜像里预灌的 dimensions.db，首次启动自动补建
if [ ! -s local_excel2db/runtime/sqlite_db/dimensions.db ]; then
    echo "[entrypoint] dimensions.db 缺失，首次导入 excels/*.xlsx（约数十秒）..."
    python3 -m local_excel2db --once || echo "[warn] dimensions.db 初始化失败，API 将降级返回" >&2
fi

MODE="${1:-full}"
case "$MODE" in
  api)
    shift 2>/dev/null || true
    exec python3 main.py "$@"
    ;;

  full)
    shift 2>/dev/null || true
    AVL_TASKS="F09554 F09555 F09556 F09591 F09627 F09628 F09629 F09630 F09631 F09632 F09633 F09635"
    pids=""
    for avl in $AVL_TASKS; do
        python3 -m sftp_avl2db --task "$avl" &
        pids="$pids $!"
    done
    python3 -m local_excel2db &
    pids="$pids $!"
    # 每日 01:00 导出前一天采集日志为 WA0636<yyyyMMdd>000000.AVL 并 SFTP 回传
    python3 -m req_log &
    pids="$pids $!"

    python3 main.py &
    api_pid=$!

    terminate() {
        trap - TERM INT
        kill -TERM $pids "$api_pid" 2>/dev/null || true
        wait 2>/dev/null || true
    }
    trap terminate TERM INT
    # API 是主进程，它退出则容器退出，其余 14 个后台进程由 trap 收尾
    wait "$api_pid"
    ;;

  shell)
    exec /bin/sh
    ;;

  *)
    # ./run.sh 带参数的一次性任务走这里；必须保留，否则 CMD 覆盖后无事可做
    exec "$@"
    ;;
esac
