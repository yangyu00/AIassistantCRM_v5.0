"""在线侧卖点维表只读（``services`` 读取侧之一）。"""
from __future__ import annotations

import re
import sqlite3
from dataclasses import dataclass
from pathlib import Path

from services import db_config

# 「标签ID」单元格是多个 ID，样例用换行分隔；支持竖线 / 逗号 / 分号与全角变体。
_SPLIT_LABEL_IDS_RE = re.compile(r"[\n\r|｜,，;；]+")

_CHUNK = 500                      # SQLite 绑定参数上限的保守分块
DEFAULT_DIMENSIONS_DB = db_config.default_dimensions_db()
_DB_PATH = None                   # None → db_config 声明的默认库路径


def _warn(msg):
    print(f"WARNING:: {msg}", flush=True)


def _error(msg):
    print(f"ERROR:: {msg}", flush=True)


@dataclass(frozen=True)
class SellingPointRow:
    """一行卖点维表：只保留在线链路真正消费的列。"""

    product_id: str
    product_name: str
    selling_point: str
    label_ids: tuple[str, ...]
    fallback_script: str = ""
    match_result: str = ""
    tag_texts: tuple[str, ...] = ()


def split_label_ids(raw, *, unique: bool = True) -> tuple[str, ...]:
    """把标签 ID 单元格拆成 ID 元组：去空白、去空项、保序。"""
    if raw is None:
        return ()
    parts = [p.strip() for p in _SPLIT_LABEL_IDS_RE.split(str(raw))]
    if not unique:
        return tuple(p for p in parts if p)
    seen, out = set(), []
    for p in parts:
        if p and p not in seen:
            seen.add(p)
            out.append(p)
    return tuple(out)


def configure(db_path) -> None:
    """替换读取侧的库路径（仅离线自检 / 单测注入用）。"""
    global _DB_PATH
    _DB_PATH = Path(db_path) if db_path is not None else None


def _db_path() -> Path:
    return _DB_PATH if _DB_PATH is not None else DEFAULT_DIMENSIONS_DB


def _row_to_value(row) -> SellingPointRow:
    cols = db_config.SELLING_POINTS_SELECT_COLUMNS
    tag_cols = db_config.SELLING_POINTS_TAG_COLUMNS
    d = dict(zip(cols, row))
    return SellingPointRow(
        product_id=str(d.get("product_id") or "").strip(),
        product_name=str(d.get("product_name") or "").strip(),
        selling_point=str(d.get("selling_point") or ""),
        label_ids=split_label_ids(d.get("label_id")),
        fallback_script=str(d.get("fallback_script") or ""),
        match_result=str(d.get("match_result") or ""),
        tag_texts=tuple(str(d.get(c) or "") for c in tag_cols),
    )


def load_label_name_mapping() -> dict[str, str]:
    """读「标签转换维表」→ ``{label_id: 营销助手显示名字}``。

    ``local_excel2db`` 把 ``标签转换维表.xlsx`` 落成 ``label_name_mapping``
    表，在线侧按 ``db_config`` 声明只读两列。表缺失 / 列漂移 / 查询异常一律
    降级 ``{}``：此时辅助画像直接用 IOP 返回的 ``ITEMNAME``，输出结构不变。
    """
    db = _db_path()
    if not Path(db).is_file():
        _warn(f"标签名称映射库不存在: {db}")
        return {}
    try:
        cols = list(db_config.LABEL_NAME_MAPPING_COLUMNS)
        quoted = ", ".join(cols)
        uri = Path(db).resolve().as_uri() + "?mode=ro"
        out: dict[str, str] = {}
        conn = sqlite3.connect(uri, uri=True)
        try:
            sql = (f"SELECT {quoted} FROM "
                   f"{db_config.LABEL_NAME_MAPPING_TABLE}")
            for row in conn.execute(sql):
                d = dict(zip(cols, row))
                label_id = str(d.get("label_id") or "").strip()
                display_name = str(d.get("display_name") or "").strip()
                if label_id and display_name:
                    out[label_id] = display_name
        finally:
            conn.close()
        return out
    except Exception as e:
        _error(f"读取标签名称映射失败: {e}")
        return {}


def load_selling_points(product_ids) -> dict[str, SellingPointRow]:
    """按 product_id 批量取卖点维表行。"""
    # 去重保序：同一请求里重复的产品 ID 只查一次
    ids, seen = [], set()
    for pid in product_ids:
        s = str(pid).strip()
        if s and s not in seen:
            seen.add(s)
            ids.append(s)
    if not ids:
        return {}

    db = _db_path()
    if not Path(db).is_file():
        _warn(f"卖点维表库不存在: {db}")
        return {}

    try:
        cols = list(db_config.SELLING_POINTS_SELECT_COLUMNS)
        uri = Path(db).resolve().as_uri() + "?mode=ro"
        out: dict[str, SellingPointRow] = {}
        conn = sqlite3.connect(uri, uri=True)
        try:
            # 老库 / 手工建库可能缺可选列（如「兜底话术」→ fallback_script）：
            # 缺列用 NULL AS 补齐，避免整表 SELECT 失败后降级成 {}（那样会一路
            # 落到 code: "2"，连【卖点】都拿不到）。NULL 由 _row_to_value 转空串。
            actual_cols = {r[1] for r in conn.execute(
                f"PRAGMA table_info({db_config.SELLING_POINTS_TABLE})")}
            quoted = ", ".join(
                c if c in actual_cols else f"NULL AS {c}" for c in cols)
            # 分块避免单次绑定参数过多
            for start in range(0, len(ids), _CHUNK):
                chunk = ids[start:start + _CHUNK]
                placeholders = ", ".join("?" for _ in chunk)
                sql = (f"SELECT {quoted} FROM {db_config.SELLING_POINTS_TABLE} "
                       f"WHERE product_id IN ({placeholders})")
                for row in conn.execute(sql, tuple(chunk)):
                    value = _row_to_value(row)
                    if value.product_id:
                        out[value.product_id] = value
        finally:
            conn.close()
        return out
    except Exception as e:
        _error(f"读取卖点维表失败: {e}")
        return {}


# ---------------------------------------------------------------------------
# 新兜底：product_info_and_scripts.xlsx 的三张工作表落进同一个 dimensions.db。
# 库里只存原始单元格文本（营销话术 JSON / 判断条件 JSON 都不预解析），
# 拆解与选话术一律放在 services/new_fallback_script/logic.py。
# ---------------------------------------------------------------------------
@dataclass(frozen=True)
class NewFallbackProductionRow:
    """最新生产数据一行：产品名称（→ 资费摘要 / productName）+ 营销话术 JSON。"""

    product_id: str
    product_name: str
    marketing_script_json: str


@dataclass(frozen=True)
class NewFallbackEntryRow:
    """切入话术结果表一行；row_no 还原原表顺序。"""

    row_no: int
    product_id: str
    script_type: str
    label_id: str
    condition_json: str
    entry_script: str


@dataclass(frozen=True)
class NewFallbackRetainRow:
    """拒绝挽留话术结果表一行；拒绝原因用于挽留段的加粗前缀。"""

    row_no: int
    product_id: str
    reject_reason: str
    retain_script: str


@dataclass(frozen=True)
class NewFallbackRows:
    """一个 product_id 在三张新兜底表里的原始行集合。"""

    production: NewFallbackProductionRow | None
    entry: tuple[NewFallbackEntryRow, ...]
    retain: tuple[NewFallbackRetainRow, ...]


_NF_TABLES = (
    (db_config.NEW_FALLBACK_PRODUCTION_TABLE,
     db_config.NEW_FALLBACK_PRODUCTION_COLUMNS, "product_id"),
    (db_config.NEW_FALLBACK_ENTRY_TABLE,
     db_config.NEW_FALLBACK_ENTRY_COLUMNS, "row_no"),
    (db_config.NEW_FALLBACK_RETAIN_TABLE,
     db_config.NEW_FALLBACK_RETAIN_COLUMNS, "row_no"),
)


def load_new_fallback(product_ids) -> dict[str, NewFallbackRows]:
    """按全部 ``product_id`` 一次 ``mode=ro`` 连接读新兜底三表。

    返回 ``{product_id: NewFallbackRows}``；三表任一缺表 / 列漂移 / 库缺失 /
    查询异常都降级 ``{}``（新兜底不命中 → 路由继续走旧兜底），不抛给在线接口。
    去重保序、IN 列表按 500 分块，与其它维表读取口径一致。
    """
    ids, seen = [], set()
    for pid in product_ids:
        s = str(pid).strip()
        if s and s not in seen:
            seen.add(s)
            ids.append(s)
    if not ids:
        return {}

    db = _db_path()
    if not Path(db).is_file():
        _warn(f"新兜底维表库不存在: {db}")
        return {}

    try:
        conn = sqlite3.connect(Path(db).resolve().as_uri() + "?mode=ro", uri=True)
        try:
            # 老库 / 未重灌的库没有这三张表时整层降级，避免半套数据拼出带「无」的话术。
            for table, cols, _ in _NF_TABLES:
                actual = {r[1] for r in conn.execute(
                    f"PRAGMA table_info({table})")}
                missing = set(cols) - actual
                if missing:
                    _warn(f"新兜底表 {table} 不存在或缺少列 {sorted(missing)}，"
                          f"降级为不命中")
                    return {}

            gathered = {table: [] for table, _, _ in _NF_TABLES}
            for start in range(0, len(ids), _CHUNK):
                chunk = ids[start:start + _CHUNK]
                placeholders = ", ".join("?" for _ in chunk)
                for table, cols, order in _NF_TABLES:
                    quoted = ", ".join(cols)
                    sql = (f"SELECT {quoted} FROM {table} "
                           f"WHERE product_id IN ({placeholders}) "
                           f"ORDER BY {order}")
                    gathered[table].extend(conn.execute(sql, tuple(chunk)))

            out: dict[str, NewFallbackRows] = {}

            def bucket(pid):
                return out.setdefault(pid, NewFallbackRows(None, (), ()))

            ptable = db_config.NEW_FALLBACK_PRODUCTION_TABLE
            etable = db_config.NEW_FALLBACK_ENTRY_TABLE
            rtable = db_config.NEW_FALLBACK_RETAIN_TABLE
            for row in gathered[ptable]:
                d = dict(zip(db_config.NEW_FALLBACK_PRODUCTION_COLUMNS, row))
                pid = str(d.get("product_id") or "").strip()
                if not pid:
                    continue
                cur = bucket(pid)
                out[pid] = NewFallbackRows(
                    NewFallbackProductionRow(
                        pid, str(d.get("product_name") or ""),
                        str(d.get("marketing_script_json") or "")),
                    cur.entry, cur.retain)
            for row in gathered[etable]:
                d = dict(zip(db_config.NEW_FALLBACK_ENTRY_COLUMNS, row))
                pid = str(d.get("product_id") or "").strip()
                if not pid:
                    continue
                cur = bucket(pid)
                out[pid] = NewFallbackRows(
                    cur.production, cur.entry + (NewFallbackEntryRow(
                        int(d.get("row_no") or 0), pid,
                        str(d.get("script_type") or "").strip(),
                        str(d.get("label_id") or "").strip(),
                        str(d.get("condition_json") or ""),
                        str(d.get("entry_script") or "")),), cur.retain)
            for row in gathered[rtable]:
                d = dict(zip(db_config.NEW_FALLBACK_RETAIN_COLUMNS, row))
                pid = str(d.get("product_id") or "").strip()
                if not pid:
                    continue
                cur = bucket(pid)
                out[pid] = NewFallbackRows(
                    cur.production, cur.entry, cur.retain + (NewFallbackRetainRow(
                        int(d.get("row_no") or 0), pid,
                        str(d.get("reject_reason") or ""),
                        str(d.get("retain_script") or "")),))
            return out
        finally:
            conn.close()
    except Exception as e:
        _error(f"读取新兜底维表失败: {e}")
        return {}


__all__ = [
    "SellingPointRow", "split_label_ids", "configure",
    "load_selling_points", "load_label_name_mapping",
    "NewFallbackProductionRow", "NewFallbackEntryRow",
    "NewFallbackRetainRow", "NewFallbackRows", "load_new_fallback",
]
