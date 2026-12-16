"""每日调度：凌晨 01:00 把前一天全量采集日志导出为 AVL 并 SFTP 回传。

- 数据日恒为「触发当天 - 1 天」，与文件名 ``WA0636<yyyyMMdd>000000.AVL``
  的日期一致（文件名日期 = 数据日期，不是导出动作日期）。
- 成功导出后写 ``req_log_meta`` 幂等标记；进程在 01:00 之后启动 / 重启 /
  漏跑会在启动时补偿一次，同一数据日不会重复上传。
- 每次成功后 DROP 超过保留窗口的天表（默认最多 30 天）。
"""
from __future__ import annotations

import time
from datetime import datetime, timedelta

from . import store
from .collector import purge_expired
from .config import ReqLogConfig, load_config, warn
from .export import export_day
from .upload import upload_file


def data_day_for(now: datetime) -> str:
    """触发时刻对应的数据日：前一天（YYYYMMDD）。"""
    return (now.date() - timedelta(days=1)).strftime("%Y%m%d")


def next_run(now: datetime, hour: int) -> datetime:
    """下一个本地时间 ``hour``:00。"""
    target = now.replace(hour=hour, minute=0, second=0, microsecond=0)
    if now >= target:
        target += timedelta(days=1)
    return target


def run_daily(data_day: str, *, cfg: ReqLogConfig = None, local_dir=None,
              force: bool = False, now: datetime = None) -> dict:
    """导出 + 上传 + 标记 + 清理单个数据日；返回本次动作摘要。"""
    cfg = cfg or load_config()
    now = now or datetime.now()
    day = store.table_name(data_day)[len(store.TABLE_PREFIX):]

    if not force and store.exported(cfg.db_path, day):
        return {"status": "already", "data_day": day,
                "detail": "该数据日已成功导出上传，跳过（--force 可重跑）"}

    result = export_day(day, cfg=cfg)
    if cfg.skip_empty_export and result.rows == 0:
        # 当天无请求：按业务口径不上传空文件，也不写标记（后续补采仍可导出）
        return {"status": "skipped_empty", "data_day": day,
                "filename": result.filename, "rows": 0}

    remote_dir = upload_file(result.path, local_dir=local_dir)
    store.mark_exported(cfg.db_path, day, result.rows, result.filename,
                        remote_dir, now=now)
    dropped = purge_expired(now=now, cfg=cfg)
    return {"status": "ok", "data_day": day, "filename": result.filename,
            "path": str(result.path), "rows": result.rows,
            "remote_dir": remote_dir, "dropped_days": dropped}


def serve_forever(*, cfg: ReqLogConfig = None, local_dir=None, sleeper=None,
                  now=None, max_rounds: int = None) -> int:
    """常驻调度循环；``now`` / ``sleeper`` / ``max_rounds`` 供离线自检注入。"""
    cfg = cfg or load_config()
    sleep = sleeper if sleeper is not None else time.sleep
    raw_now = now if now is not None else datetime.now
    now_fn = raw_now if callable(raw_now) else (lambda: raw_now)
    rounds = 0

    while max_rounds is None or rounds < max_rounds:
        current = now_fn()
        # 启动补偿：今天已过点且前一天尚未导出，立刻补一次。
        due_today = current.replace(hour=cfg.export_hour, minute=0,
                                    second=0, microsecond=0)
        if current >= due_today:
            day = data_day_for(current)
            if not store.exported(cfg.db_path, day):
                try:
                    warn(f"每日 AVL 导出启动补偿: {run_daily(day, cfg=cfg, local_dir=local_dir, now=current)}")
                except Exception as e:
                    warn(f"每日 AVL 导出启动补偿失败（下轮重试）: {e}")

        target = next_run(current, cfg.export_hour)
        wait = max(0.0, (target - current).total_seconds())
        if wait:
            sleep(wait)
        fired = now_fn()
        try:
            warn(f"每日 AVL 导出: {run_daily(data_day_for(fired), cfg=cfg, local_dir=local_dir, now=fired)}")
        except Exception as e:
            # 失败不写标记：下次触发 / 进程重启补偿会重试同一数据日
            warn(f"每日 AVL 导出失败（未写成功标记，下轮重试）: {e}")
        rounds += 1
    return 0
