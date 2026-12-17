# syntax=docker/dockerfile:1
# AIassistantCRM_v5.0 —— 在线 API + 写入侧一体化镜像（15 个常驻进程）
#
# 构建：docker build -t aiassistantcrm:v5.0 .
# 启动：./run.sh                 # 唯一的容器启动入口，整目录挂载 + 非 root + 端口取 .env
# 说明：./run.sh 的用法见 how_to_run.txt
#
# 与旧镜像的三点差异（重新打包时必须带上）：
#   1) ENTRYPOINT 指向挂载目录里的 /app/docker-entrypoint.sh，不再 install 到
#      /usr/local/bin —— 旧版镜像固化 14 进程版脚本、挂载覆盖不到，导致 req_log 不起。
#      用 sh 调用可绕开 codeload tarball 里脚本没有执行位的问题。
#   2) CMD 从 ["api"] 改为 ["full"]，裸 docker run 也默认起 15 个进程。
#   3) USER 1000:1000：镜像默认非 root；./run.sh 会用宿主机真实 uid/gid 覆盖。
FROM python:3.12-slim

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUTF8=1 \
    PYTHONPATH=/app \
    TZ=Asia/Shanghai

WORKDIR /app

# 上游 HTTPS / SFTP 需要 CA 证书；其余依赖全部有预编译 wheel，无需编译工具链
RUN apt-get update \
 && apt-get install -y --no-install-recommends ca-certificates tzdata \
 && rm -rf /var/lib/apt/lists/*

COPY requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt

COPY . .

# 项目各组件只认包内 .env、不读系统环境变量；这里用仓库自带的 .env.example
# 初始化默认配置，并预生成维表库，让镜像开箱即可响应请求。
RUN set -eu; \
    for d in IOP call_stat services sftp_avl2db req_log; do \
        [ -f "$d/.env" ] || cp "$d/.env.example" "$d/.env"; \
    done; \
    [ -f .env ] || printf 'CRM_PORT=8989\n' > .env; \
    mkdir -p log/startup \
             call_stat/runtime call_stat/runtime/export \
             req_log/runtime req_log/runtime/export \
             local_excel2db/runtime/sqlite_db local_excel2db/runtime/state local_excel2db/runtime/log \
             sftp_avl2db/runtime/sqlite_db sftp_avl2db/runtime/local_files \
             sftp_avl2db/runtime/state sftp_avl2db/runtime/log; \
    python -m local_excel2db --once

# 业务配置（CRM_PORT 与各包 .env）一律来自挂载进来的 /app/.env 与各包目录内 .env，
# 每次进程启动时读取，docker restart 即生效；这里刻意不写死、不 ENV 固化。
# 镜像自带的 /app 产物目录先归给 1000，保证不挂载直接跑镜像时也能写。
RUN chown -R 1000:1000 /app
USER 1000:1000

EXPOSE 8989

HEALTHCHECK --interval=30s --timeout=5s --start-period=60s --retries=3 \
    CMD python -c "import socket; from app_config import resolve_port; s=socket.create_connection(('127.0.0.1', resolve_port()), 3); s.close()"

# 统一入口：脚本来自挂载目录，PID 1 负责首次初始化、起 15 个进程与信号转发。
# full 分支是默认；./run.sh 的带参数调用会覆盖 CMD，落到 *) exec "$@" 跑一次性任务。
ENTRYPOINT ["sh", "/app/docker-entrypoint.sh"]
CMD ["full"]
