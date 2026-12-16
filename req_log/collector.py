"""在线侧采集入口：一次接口请求拆成 N 条日志，按天分表落 SQLite。

``record_request()`` 是旁路：任何异常只告警并返回 0，绝不阻断话术响应。
"""
from __future__ import annotations

import threading
from datetime import datetime, timedelta

from . import store
from .config import ReqLogConfig, load_config, warn

_LOCK = threading.RLock()
_CFG: ReqLogConfig | None = None
# 「每天清理一次」的进程内闸门：只记日历日，不落状态文件（与 sftp_avl2db/runner.py 同风格）。
_LAST_PURGE_DAY: str | None = None


def _cfg() -> ReqLogConfig:
    global _CFG
    if _CFG is None:
        with _LOCK:
            if _CFG is None:
                _CFG = load_config()
    return _CFG


def get_config() -> ReqLogConfig:
    return _cfg()


def retention_cutoff(now: datetime, retention_days: int) -> str:
    """保留最近 ``retention_days`` 个自然日（含今天）时的最小数据日。"""
    return (now.date() - timedelta(days=max(1, int(retention_days)) - 1)).strftime("%Y%m%d")


def purge_expired(*, now=None, cfg=None) -> list[str]:
    """DROP 掉超过保留窗口的天表，返回被删的数据日列表。"""
    now = now or datetime.now()
    cfg = cfg or _cfg()
    return store.drop_days_before(cfg.db_path, retention_cutoff(now, cfg.retention_days))


def _maybe_purge(now: datetime, cfg: ReqLogConfig) -> None:
    """在线进程每天首次采集时顺带清理一次，导出进程没起也不会无限增长。"""
    global _LAST_PURGE_DAY
    day = now.strftime("%Y%m%d")
    with _LOCK:
        if _LAST_PURGE_DAY == day:
            return
        _LAST_PURGE_DAY = day
    try:
        doomed = purge_expired(now=now, cfg=cfg)
        if doomed:
            warn(f"请求采集日志已清理过期天表: {','.join(doomed)}")
    except Exception as e:
        warn(f"请求采集日志过期清理失败: {e}")


def build_rows(staffid, telnum, product_ids, *, now=None):
    """一次请求 → N 行 5 字段元组（N = productId 列表长度）。

    - ``op_time``：请求当天的 ``yyyy-mm-dd``
    - ``req_time``：请求时刻的 ``yyyy-mm-dd HH:MM:SS``
    - ``staffid``：CRM 工号，不传 / null / 空串统一为空串
    - ``product_no``：入参里的手机号 ``telnum``
    - ``strategy_id``：``productId`` 列表中的每一个 ``id``
    """
    now = now or datetime.now()
    op_time = now.strftime("%Y-%m-%d")
    req_time = now.strftime("%Y-%m-%d %H:%M:%S")
    staff = "" if staffid is None else str(staffid)
    phone = "" if telnum is None else str(telnum)
    return [(op_time, req_time, staff, phone, "" if p is None else str(p))
            for p in (product_ids or [])], now.strftime("%Y%m%d")


def record_request(staffid, telnum, product_ids, *, now=None, cfg=None) -> int:
    """采集一次请求；返回实际落库行数（一次请求一个事务）。

    时间戳取进程本地时间，与项目既有的按天计数 / 日志轮转口径一致
    （容器由 Dockerfile 设 ``TZ=Asia/Shanghai``）。
    """
    try:
        cfg = cfg or _cfg()
        rows, day = build_rows(staffid, telnum, product_ids, now=now)
        n = store.append_rows(cfg.db_path, day, rows)
        _maybe_purge(now or datetime.now(), cfg)
        return n
    except Exception as e:
        warn(f"请求采集日志旁路失败（不影响话术响应）: {e}")
        return 0
