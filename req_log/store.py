"""SQLite 落库层：只负责 I/O，不持有全局状态。

存储选型（**每天新建一张表**）：库内每天一张 ``req_log_YYYYMMDD``，固定元数据表
``req_log_meta`` 记录每日导出 / 上传的幂等状态。选型理由与「一张大表」方案的
对比见 ``req_log/README.md`` 第 3 节。
"""
from __future__ import annotations

import sqlite3
import time
from datetime import datetime
from pathlib import Path

from .config import warn

# 采集字段顺序 = AVL 导出字段顺序 = 需求 2 中给出的顺序，不得调整。
FIELDS = ("op_time", "req_time", "staffid", "product_no", "strategy_id")
TABLE_PREFIX = "req_log_"

# 导出 / 上传幂等标记：一个数据日一行，重复触发不会重复上传。
META_TABLE_SQL = """
CREATE TABLE IF NOT EXISTS req_log_meta (
    data_day    TEXT PRIMARY KEY,               -- 数据日期 YYYYMMDD（文件名里的日期）
    rows        INTEGER NOT NULL DEFAULT 0,     -- 导出行数
    filename    TEXT    NOT NULL,               -- WA0636<yyyyMMdd>000000.AVL
    remote_path TEXT    NOT NULL DEFAULT '',    -- 上传到的远端目录 / 离线目标目录
    exported_at TEXT    NOT NULL                -- 完成时刻 yyyy-mm-dd HH:MM:SS
)
"""

_DAY_TABLE_SQL = """
CREATE TABLE IF NOT EXISTS "{table}" (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,  -- 写入顺序，导出按 id 升序
    op_time     TEXT NOT NULL DEFAULT '',       -- 日期 yyyy-mm-dd
    req_time    TEXT NOT NULL DEFAULT '',       -- 请求时间 yyyy-mm-dd HH:MM:SS
    staffid     TEXT NOT NULL DEFAULT '',       -- CRM 工号（允许空）
    product_no  TEXT NOT NULL DEFAULT '',       -- 号码（入参 telnum）
    strategy_id TEXT NOT NULL DEFAULT ''        -- 策略 ID（productId 中的一个 id）
)
"""

_RETRIES = 4
_BACKOFF = 0.03


def table_name(day: str) -> str:
    """``YYYYMMDD`` → 当天表名；非法日期直接拒绝，避免动态 DDL 注入。"""
    day = str(day)
    if len(day) != 8 or not day.isdigit():
        raise ValueError(f"数据日期必须是 YYYYMMDD，当前为 {day!r}")
    return TABLE_PREFIX + day


def day_of_table(name: str) -> str | None:
    """``req_log_YYYYMMDD`` → ``YYYYMMDD``；非本模块表返回 None。"""
    if not name.startswith(TABLE_PREFIX):
        return None
    tail = name[len(TABLE_PREFIX):]
    return tail if len(tail) == 8 and tail.isdigit() else None


def _close(conn):
    if conn is None:
        return
    try:
        conn.close()
    except Exception:
        pass


def _open(db_path):
    db_path = Path(db_path)
    db_path.parent.mkdir(parents=True, exist_ok=True)
    if not db_path.exists():
        # 先落一个 0 字节文件：部分挂载上 SQLite 自己「首次创建」会瞬时 I/O 错误
        db_path.touch()
    conn = None
    try:
        conn = sqlite3.connect(str(db_path), timeout=5.0)
        # 在线进程写、导出进程读同一个库：WAL 让两边互不阻塞。
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA synchronous=NORMAL")
        conn.execute("PRAGMA busy_timeout=5000")
        conn.execute(META_TABLE_SQL)
        return conn
    except Exception:
        _close(conn)
        raise


def connect(db_path):
    """打开库（确保元数据表存在）并返回连接。"""
    last_error = None
    for _ in range(_RETRIES):
        try:
            return _open(db_path)
        except sqlite3.OperationalError as e:
            last_error = e
            time.sleep(_BACKOFF)
    raise last_error


def append_rows(db_path, day: str, rows) -> int:
    """把一次请求的 N 行采集日志在**一个事务**里写入当天表，返回写入行数。

    ``rows`` 为 5 元组序列，顺序见 ``FIELDS``。当天表不存在则先建；
    一次请求一个事务，不做内存缓冲，进程被强杀也不会丢已提交的那批。
    """
    rows = [tuple(r) for r in rows]
    if not rows:
        return 0
    tbl = table_name(day)
    placeholders = ",".join("?" for _ in FIELDS)
    sql = (f'INSERT INTO "{tbl}" ({",".join(FIELDS)}) '
           f"VALUES ({placeholders})")
    conn = None
    committed = False
    try:
        conn = connect(db_path)
        conn.execute(_DAY_TABLE_SQL.format(table=tbl))
        conn.execute("BEGIN IMMEDIATE")
        conn.executemany(sql, rows)
        conn.commit()
        committed = True
        return len(rows)
    except Exception as e:
        if committed:
            # commit 已成功，只剩收尾异常：不能让调用方重试造成重复行
            return len(rows)
        warn(f"请求采集日志落库失败（本次 {len(rows)} 行未采集）: {e}")
        return 0
    finally:
        _close(conn)


def iter_day(db_path, day: str):
    """按写入顺序流式读出当天全量 5 字段；表不存在时产出空序列（当天无请求）。"""
    tbl = table_name(day)
    conn = None
    try:
        conn = connect(db_path)
        if not conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?",
                (tbl,)).fetchone():
            return
        cur = conn.execute(
            f'SELECT {",".join(FIELDS)} FROM "{tbl}" ORDER BY id')
        for row in cur:
            yield tuple("" if v is None else str(v) for v in row)
    except Exception as e:
        warn(f"请求采集日志读取失败（{day}）: {e}")
    finally:
        _close(conn)


def count_day(db_path, day: str) -> int:
    tbl = table_name(day)
    conn = None
    try:
        conn = connect(db_path)
        if not conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?",
                (tbl,)).fetchone():
            return 0
        return conn.execute(f'SELECT COUNT(*) FROM "{tbl}"').fetchone()[0]
    except Exception as e:
        warn(f"请求采集日志计数失败（{day}）: {e}")
        return 0
    finally:
        _close(conn)


def list_days(db_path) -> list[str]:
    """库内全部日志表的数据日期（升序）。"""
    conn = None
    try:
        conn = connect(db_path)
        names = conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table'").fetchall()
        return sorted(d for (n,) in names if (d := day_of_table(n)) is not None)
    except Exception as e:
        warn(f"请求采集日志表清单读取失败: {e}")
        return []
    finally:
        _close(conn)


def drop_days_before(db_path, cutoff_day: str) -> list[str]:
    """DROP 掉数据日期 < ``cutoff_day``(YYYYMMDD) 的天表，返回被删日期。"""
    cutoff = table_name(cutoff_day)[len(TABLE_PREFIX):]
    doomed = [d for d in list_days(db_path) if d < cutoff]
    if not doomed:
        return []
    conn = None
    try:
        conn = connect(db_path)
        conn.execute("BEGIN IMMEDIATE")
        for d in doomed:
            conn.execute(f'DROP TABLE IF EXISTS "{table_name(d)}"')
        conn.commit()
        return doomed
    except Exception as e:
        warn(f"请求采集日志过期表清理失败: {e}")
        return []
    finally:
        _close(conn)


def exported(db_path, day: str) -> dict | None:
    """查该数据日的成功导出标记；未导出返回 None。"""
    tbl_day = table_name(day)[len(TABLE_PREFIX):]
    conn = None
    try:
        conn = connect(db_path)
        row = conn.execute(
            "SELECT data_day, rows, filename, remote_path, exported_at "
            "FROM req_log_meta WHERE data_day = ?", (tbl_day,)).fetchone()
        if row is None:
            return None
        return dict(zip(("data_day", "rows", "filename", "remote_path",
                         "exported_at"), row))
    except Exception as e:
        warn(f"导出标记读取失败: {e}")
        return None
    finally:
        _close(conn)


def mark_exported(db_path, day: str, rows: int, filename: str,
                  remote_path: str, *, now: datetime = None) -> None:
    """登记一次成功导出；同日重复调用只覆盖标记，不产生第二份上传。"""
    day = table_name(day)[len(TABLE_PREFIX):]
    stamp = (now or datetime.now()).strftime("%Y-%m-%d %H:%M:%S")
    conn = None
    try:
        conn = connect(db_path)
        conn.execute("BEGIN IMMEDIATE")
        conn.execute(
            "INSERT INTO req_log_meta(data_day, rows, filename, remote_path, exported_at) "
            "VALUES (?, ?, ?, ?, ?) "
            "ON CONFLICT(data_day) DO UPDATE SET rows=excluded.rows, "
            "filename=excluded.filename, remote_path=excluded.remote_path, "
            "exported_at=excluded.exported_at",
            (day, rows, filename, remote_path, stamp))
        conn.commit()
    except Exception as e:
        warn(f"导出标记写入失败: {e}")
    finally:
        _close(conn)
