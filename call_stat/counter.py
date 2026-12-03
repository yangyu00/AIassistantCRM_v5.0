"""内存计数核心：总量与分业务各两个全局字典 + RLock，热路径不读库（除非恰好触发 flush）。"""
from __future__ import annotations

import atexit
import calendar
import datetime
import threading
from dataclasses import replace
from pathlib import Path

from . import store
from .business import BUSINESS_KEYS, is_valid_business_key
from .config import CallStatConfig, RUNTIME_DIR, load_config, warn

_LOCK = threading.RLock()
# 总量：所有 HTTP 访问（middleware 计数，含 GET /api/callStat 自身）
_DAY_TOTAL = {}              # date -> 当天完整累计（重启时从库恢复）
_PENDING = {}                # date -> 尚未落库的增量
# 分业务：只统计 POST /api/speechQryService 里每个 productId 命中的业务对象
_BUSINESS_DAY_TOTAL = {}     # date -> {business: 当天完整累计}
_BUSINESS_PENDING = {}       # date -> {business: 尚未落库的增量}
_CFG = None                  # 首次使用时加载并冻结，import 零 I/O
_THRESHOLD_OVERRIDE = None   # configure() 覆盖值，供启动 / 自检使用


def _cfg() -> CallStatConfig:
    global _CFG
    if _CFG is None:
        with _LOCK:
            if _CFG is None:
                _CFG = load_config()
    return _CFG


def get_config() -> CallStatConfig:
    """返回本进程冻结的配置对象（首次调用时读一次包内 .env）。"""
    return _cfg()


def _threshold() -> int:
    return (_THRESHOLD_OVERRIDE if _THRESHOLD_OVERRIDE is not None
            else _cfg().flush_threshold)


def configure(flush_threshold: int = None, *, db_path=None) -> int:
    """覆盖落库阈值（启动时或自检时调用），返回生效值。"""
    global _CFG, _THRESHOLD_OVERRIDE
    cfg = _cfg()
    if flush_threshold is not None:
        n = int(flush_threshold)
        if n <= 0:
            raise ValueError(f"flush_threshold 必须为正整数，当前为 {n}")
        _THRESHOLD_OVERRIDE = n
    if db_path is not None:
        p = Path(db_path).resolve()
        base = RUNTIME_DIR.resolve()
        if p != base and base not in p.parents:
            raise ValueError(f"db_path 必须位于 {base} 内，当前为 {p}")
        cfg = replace(cfg, db_path=p)
        _CFG = cfg
    return _threshold()


def _today() -> str:
    return datetime.date.today().strftime("%Y-%m-%d")


def _ensure_day(date_str: str) -> int:
    """确保 _DAY_TOTAL 有该日期的基数。"""
    if date_str not in _DAY_TOTAL:
        _DAY_TOTAL[date_str] = (store.read_day(_cfg().db_path, date_str)
                                + _PENDING.get(date_str, 0))
    return _DAY_TOTAL[date_str]


def _ensure_business_day(date_str: str) -> dict:
    """确保 _BUSINESS_DAY_TOTAL 有该日期的基数（库 + 未落库增量）。"""
    if date_str not in _BUSINESS_DAY_TOTAL:
        merged = dict(store.read_day_business(_cfg().db_path, date_str))
        for key, n in _BUSINESS_PENDING.get(date_str, {}).items():
            merged[key] = merged.get(key, 0) + n
        _BUSINESS_DAY_TOTAL[date_str] = merged
    return _BUSINESS_DAY_TOTAL[date_str]


def _full_counts(merged: dict) -> dict:
    """按固定口径补齐 0；库里出现过的历史 / 新增 key 也保留，不丢数。"""
    out = {key: int(merged.get(key, 0)) for key in BUSINESS_KEYS}
    for key in sorted(merged):
        if key not in out:
            out[key] = int(merged[key])
    return out


def startup() -> int:
    """lifespan 启动阶段调用：确保两张表存在并恢复当天总量 / 分业务基数。"""
    with _LOCK:
        try:
            conn = store.connect(_cfg().db_path)
            conn.close()
        except Exception as e:
            warn(f"调用量库初始化失败: {e}")
        _ensure_business_day(_today())
        return _ensure_day(_today())


def _flush_date(date_str: str) -> bool:
    """把 date_str 的未落库总量增量写入 SQLite。"""
    delta = _PENDING.get(date_str, 0)
    if not delta:
        return True
    if store.add_delta(_cfg().db_path, date_str, delta):
        _PENDING.pop(date_str, None)
        return True
    return False


def _flush_business_date(date_str: str) -> bool:
    """把 date_str 的未落库业务增量一次性写入 SQLite（多 key 单事务）。"""
    deltas = {k: n for k, n in _BUSINESS_PENDING.get(date_str, {}).items() if n}
    if not deltas:
        _BUSINESS_PENDING.pop(date_str, None)
        return True
    if store.add_business_delta(_cfg().db_path, date_str, deltas):
        _BUSINESS_PENDING.pop(date_str, None)
        return True
    return False


def flush() -> dict:
    """把所有未落库增量写入 SQLite，返回仍待重试的增量（正常应为空）。

    总量残留用 ``date`` 作 key；分业务残留用 ``date:business:<key>`` 作 key，
    这样 ``flush() == {}`` 的既有断言与 ``--flush`` 打印都保持不变。
    """
    with _LOCK:
        if not _PENDING and not _BUSINESS_PENDING:
            # 零 I/O：仅 import 未计数时，atexit 兜底不建库、不读配置
            return {}
        for d in list(_PENDING):
            _flush_date(d)
        for d in list(_BUSINESS_PENDING):
            _flush_business_date(d)
        remaining = dict(_PENDING)
        for d, by_business in _BUSINESS_PENDING.items():
            for key, n in by_business.items():
                if n:
                    remaining[f"{d}:business:{key}"] = n
        return remaining


def record_call() -> int:
    """一次 HTTP 访问计数：内存 +1，达到阈值才写一次库，返回当天累计调用量。"""
    today = _today()
    with _LOCK:
        _ensure_day(today)
        _DAY_TOTAL[today] += 1
        _PENDING[today] = _PENDING.get(today, 0) + 1
        if _PENDING[today] >= _threshold():
            _flush_date(today)
        # 跨天残留（前一天不足阈值就跨天）顺带重试落库，成功即从字典移除
        for d in [d for d in _PENDING if d != today]:
            _flush_date(d)
        return _DAY_TOTAL[today]


def record_business_call(business, n=1) -> dict:
    """一次业务命中计数：``business`` 为业务 key，``n`` 通常为 1（一个 productId）。

    由 ``main.py`` 在组装 allScripts 时按对象类型调用；不区分接口、状态码与用户。
    非法 key 降级计入 ``raw`` 并告警，绝不因统计旁路抛异常阻断在线请求。
    """
    key = business if is_valid_business_key(business) else None
    if key is None:
        warn(f"分业务调用量收到非法 business={business!r}，降级计入 raw")
        key = "raw"
    try:
        n = int(n)
    except (TypeError, ValueError):
        n = 1
    today = _today()
    with _LOCK:
        if n <= 0:
            return _full_counts(_BUSINESS_DAY_TOTAL.get(today, {}))
        day = _ensure_business_day(today)
        day[key] = day.get(key, 0) + n
        pend = _BUSINESS_PENDING.setdefault(today, {})
        pend[key] = pend.get(key, 0) + n
        # 与总量一致：当天所有业务的未落库增量之和达到阈值才写一次库
        if sum(pend.values()) >= _threshold():
            _flush_business_date(today)
        for d in [d for d in _BUSINESS_PENDING if d != today]:
            _flush_business_date(d)
        return _full_counts(day)


def get_call_count(date_str: str) -> int:
    """单日总调用量：本进程有活动直接用 _DAY_TOTAL，否则读库 + 未落库增量。"""
    with _LOCK:
        if date_str in _DAY_TOTAL:
            return _DAY_TOTAL[date_str]
        return store.read_day(_cfg().db_path, date_str) + _PENDING.get(date_str, 0)


def get_business_counts(date_str: str) -> dict:
    """单日分业务调用量，按固定口径补齐 0（含尚未落库的增量）。"""
    with _LOCK:
        if date_str in _BUSINESS_DAY_TOTAL:
            merged = dict(_BUSINESS_DAY_TOTAL[date_str])
        else:
            merged = dict(store.read_day_business(_cfg().db_path, date_str))
            for key, n in _BUSINESS_PENDING.get(date_str, {}).items():
                merged[key] = merged.get(key, 0) + n
    return _full_counts(merged)


def get_month_counts(month: str):
    """整月每天的总调用量，无记录补 0。"""
    year, mon = int(month[:4]), int(month[5:7])
    days = calendar.monthrange(year, mon)[1]
    with _LOCK:
        persisted = store.read_month(_cfg().db_path, month)
        pending = dict(_PENDING)
        totals = dict(_DAY_TOTAL)
    out = []
    for d in range(1, days + 1):
        date_str = f"{month}-{d:02d}"
        if date_str in totals:
            # _DAY_TOTAL 已是完整累计，不能再叠加 pending
            count = totals[date_str]
        else:
            count = persisted.get(date_str, 0) + pending.get(date_str, 0)
        out.append((date_str, count))
    return out


def get_month_business_counts(month: str):
    """整月每天的分业务调用量，返回 ``[(date, {business: count}), ...]``。"""
    year, mon = int(month[:4]), int(month[5:7])
    days = calendar.monthrange(year, mon)[1]
    with _LOCK:
        persisted = store.read_month_business(_cfg().db_path, month)
        pending = {d: dict(by) for d, by in _BUSINESS_PENDING.items()}
        totals = {d: dict(by) for d, by in _BUSINESS_DAY_TOTAL.items()}
    out = []
    for d in range(1, days + 1):
        date_str = f"{month}-{d:02d}"
        if date_str in totals:
            merged = dict(totals[date_str])
        else:
            merged = dict(persisted.get(date_str, {}))
            for key, n in pending.get(date_str, {}).items():
                merged[key] = merged.get(key, 0) + n
        out.append((date_str, _full_counts(merged)))
    return out


def _reset_state_for_test():
    """仅自检用：清空进程内状态，模拟一次冷启动。"""
    global _CFG, _THRESHOLD_OVERRIDE
    with _LOCK:
        _DAY_TOTAL.clear()
        _PENDING.clear()
        _BUSINESS_DAY_TOTAL.clear()
        _BUSINESS_PENDING.clear()
        _CFG = None
        _THRESHOLD_OVERRIDE = None


# atexit 作为非 ASGI 运行方式的兜底；ASGI 正常关闭由 main.py 的 lifespan
# 在 yield 之后调用 flush（uvicorn 的 SIGTERM 退出路径不经过 atexit）。
# 两处都是幂等的。
atexit.register(flush)
