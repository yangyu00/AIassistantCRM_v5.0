"""每日导出：前一天全量采集日志 → ``WA0636<yyyyMMdd>000000.AVL``。

文件格式（与 io_samples/ 里的上游 AVL 一致）：UTF-8、无题头、字段按
``op_time, req_time, staffid, product_no, strategy_id`` 顺序以 tab 分隔、
每行 LF 结尾；空字段就是相邻两个 tab（不写 NULL / 不用引号）。
"""
from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

from . import store
from .config import ReqLogConfig, load_config

DELIMITER = "\t"
LINE_END = "\n"
ENCODING = "utf-8"


@dataclass(frozen=True)
class ExportResult:
    data_day: str                  # YYYYMMDD（文件名里的日期，即前一天）
    filename: str
    path: Path
    rows: int


def build_filename(prefix: str, data_day: str) -> str:
    """``WA0636`` + ``yyyyMMdd`` + ``000000.AVL``；日期非法直接拒绝。"""
    day = store.table_name(data_day)[len(store.TABLE_PREFIX):]
    return f"{prefix}{day}000000.AVL"


def format_line(row) -> str:
    """5 字段按固定顺序拼一行；字段内的 tab / 换行不允许破坏列分隔。"""
    cells = []
    for value in row:
        cell = "" if value is None else str(value)
        cell = cell.replace("\t", " ").replace("\r", " ").replace("\n", " ")
        cells.append(cell)
    return DELIMITER.join(cells) + LINE_END


def export_day(data_day: str, *, cfg: ReqLogConfig = None) -> ExportResult:
    """把 ``data_day`` 当天表的全量行导出成 AVL 文件（表不存在则产出空文件）。

    先写同目录 ``.tmp`` 再原子 rename，上传进程绝不会拿到写了一半的文件。
    """
    cfg = cfg or load_config()
    day = store.table_name(data_day)[len(store.TABLE_PREFIX):]
    filename = build_filename(cfg.avl_prefix, day)
    cfg.export_dir.mkdir(parents=True, exist_ok=True)
    path = cfg.export_dir / filename
    tmp = path.with_name(filename + ".tmp")

    rows = 0
    with tmp.open("w", encoding=ENCODING, newline="") as f:
        for row in store.iter_day(cfg.db_path, day):
            f.write(format_line(row))
            rows += 1
    os.replace(tmp, path)
    return ExportResult(data_day=day, filename=filename, path=path, rows=rows)
