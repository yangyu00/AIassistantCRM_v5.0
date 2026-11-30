"""F09633 写入新契约自检：product_no 唯一主键 + 分号融合 + 原子切换。

不打任何服务、不连 SFTP。在临时目录跑完整 ``atomic_swap`` 流程，断言：
主键 ``(product_no,)`` / 物理 DDL 含 ``PRIMARY KEY (product_no)``、``scene``
与 ``reason`` 为 TEXT / 写入 SQL 为 ``INSERT OR REPLACE`` / 重复号码由数据库
收敛为一行 / 主键自带唯一索引、不再额外建 stage 索引 / 在线侧 ``reader`` 按
``product_no`` 命中主键索引 / 融合串按位置展开可读 / 连续两轮原子切换数据
全量替换。

用法：``python3 tests/check_f09633_write_optimization.py``
"""
from __future__ import annotations

import asyncio
import sqlite3
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from services import db_config, reader                        # noqa: E402
from services.diagnosis import logic                          # noqa: E402
from sftp_avl2db.avl_specs import shard_index, table_name      # noqa: E402
from sftp_avl2db.config import load_profiles                   # noqa: E402
from sftp_avl2db.sink import build_layout, build_sink          # noqa: E402
from sftp_avl2db.sink.schema import TableSchema                # noqa: E402
from sftp_avl2db.table_schemas import (                        # noqa: E402
    TABLE_PRIMARY_KEYS, has_physical_primary_key)

TMP = Path(tempfile.mkdtemp(prefix="f09633_write_check_"))
FILES = ("F0963320261120000000.AVL", "F0963320261121000000.AVL")
TEL = "15054675009"

_failures = []


def check(label, condition, detail=""):
    ok = bool(condition)
    print(f'  [{"PASS" if ok else "FAIL"}] {label}' +
          (f" → {detail}" if detail else ""))
    if not ok:
        _failures.append(label)


def rows_for(date, tag, *, duplicate=False):
    """一个 product_no 一行，SCENE / REASON 分号融合、按位置配对。"""
    out = []
    for i in range(24):
        tel = "15%09d" % (i + 1)
        out.append((date, "U_%d" % i, tel,
                    "超套;低套内流量",
                    f"痛点{tag}-{i}-A;痛点{tag}-{i}-B"))
    # 人为写一组重复 product_no，验证 INSERT OR REPLACE 由数据库收敛
    out.append(("2026-11-20", "U_DUP", TEL, "无宽带", f"痛点{tag}-旧"))
    if duplicate:
        out.append(("2026-11-20", "U_DUP", TEL, "无移动高清", f"痛点{tag}-新"))
    return out


def table_ddl(conn, name):
    row = conn.execute(
        "SELECT sql FROM sqlite_master WHERE type='table' AND name=?",
        (name,)).fetchone()
    return (row[0] or "") if row else ""


def indexes(conn, name):
    return [(r[1], r[2]) for r in conn.execute(f"PRAGMA index_list({name})")]


def current_table(conf, tel=TEL):
    return table_name("F09633", shard_index(tel, conf.num_tables))


def main():
    conf = load_profiles(runtime_dir=str(TMP))["F09633"]
    layout = build_layout(conf)
    db = conf.db_dir / "F09633.db"
    schema = TableSchema.from_profile(conf)

    print("=== 1. 主键 / 物理 DDL / 写入 SQL ===")
    check("conf_user_scene 主键为 (product_no,)",
          TABLE_PRIMARY_KEYS["conf_user_scene"] == ("product_no",) and
          conf.primary_key == ("product_no",))
    check("恢复物理主键（不再跳过 PRIMARY KEY）",
          conf.physical_pk is True and
          has_physical_primary_key("conf_user_scene") is True and
          has_physical_primary_key("loss_control") is True)
    ddl = schema.create_table_sql("F09633_stage_0")
    check("stage 建表 DDL 含 PRIMARY KEY (product_no)",
          "PRIMARY KEY (product_no)" in ddl, ddl)
    check("scene / reason 升为 TEXT 以容纳融合串",
          "scene TEXT" in ddl and "reason TEXT" in ddl, ddl)
    check("product_no 自动补 NOT NULL",
          "product_no VARCHAR(50) NOT NULL" in ddl, ddl)
    check("离线直调 insert_sql 按表能力推导为 upsert",
          "ON CONFLICT(product_no) DO UPDATE" in schema.insert_sql("T"),
          schema.insert_sql("T"))

    sink = build_sink(conf, layout=layout, atomic_swap=True)
    sql = sink._sql_for("F09633_stage_0")
    check("全量替换模式下写入 SQL 为 INSERT OR REPLACE",
          sql.startswith("INSERT OR REPLACE INTO ") and
          "CONFLICT" not in sql, sql)

    print("=== 2. 第一轮：灌 stage（主键即索引）→ 原子切换 ===")
    rows = rows_for("2026-11-20", "A", duplicate=True)
    n = sink.write(FILES[0], rows, layout)
    check("逻辑写入行数正确", n == len(rows), f"{n} 行")
    check("主键自带唯一索引，不再额外建 stage 索引",
          sink.stats.stage_indexes == 0, str(sink.stats.stage_indexes))
    check("128 组 RENAME 在同一事务提交",
          sink.stats.swapped_tables == conf.num_tables,
          str(sink.stats.swapped_tables))

    conn = sqlite3.connect(str(db))
    try:
        cur_tbl = current_table(conf)
        check("首轮切换后当前套存在", cur_tbl in {r[0] for r in conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table'")})
        check("当前套 DDL 含 PRIMARY KEY (product_no)",
              "PRIMARY KEY (product_no)" in table_ddl(conn, cur_tbl),
              table_ddl(conn, cur_tbl))
        idx = indexes(conn, cur_tbl)
        check("当前套只有主键自带的唯一索引",
              len(idx) == 1 and idx[0][1] == 1, str(idx))
        idx_name = idx[0][0]
        check("唯一索引列为 product_no",
              [r[2] for r in conn.execute(
                  f"PRAGMA index_info({idx_name})")] == ["product_no"])
        plan = conn.execute(
            f"EXPLAIN QUERY PLAN SELECT * FROM {cur_tbl} "
            "WHERE product_no = ? ORDER BY op_time DESC", (TEL,)).fetchall()
        check("在线查询命中 product_no 主键索引",
              any(idx_name in str(r) for r in plan), str(plan))
        explicit_idx = conn.execute(
            "SELECT COUNT(*) FROM sqlite_master WHERE type='index' "
            "AND name LIKE 'idx_F09633%'").fetchone()[0]
        check("没有额外建的 idx_F09633* 索引", explicit_idx == 0,
              explicit_idx)
        dup = conn.execute(
            f"SELECT scene, reason FROM {cur_tbl} WHERE product_no = ?",
            (TEL,)).fetchall()
        check("重复 product_no 由数据库收敛为一行，保留后写入的一条",
              len(dup) == 1 and dup[0] == ("无移动高清", "痛点A-新"), str(dup))
        all_rows = sum(
            conn.execute(f"SELECT COUNT(*) FROM {r[0]}").fetchone()[0]
            for r in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table' "
                "AND name LIKE 'F09633_%' AND name NOT LIKE '%_stage_%' "
                "AND name NOT LIKE '%_old_%'"))
        check("物理行数 = 逻辑行数 - 被收敛的重复行",
              all_rows == len(rows) - 1, f"入库 {all_rows} / 写入 {len(rows)}")
        meta = conn.execute(
            "SELECT latest_file_date FROM _avl_meta WHERE avl='F09633'").fetchone()
        check("切换事务内推进 _avl_meta 水位", meta == ("20261120",), str(meta))
        leftovers = conn.execute(
            "SELECT COUNT(*) FROM sqlite_master WHERE name LIKE 'F09633_stage_%' "
            "OR name LIKE 'F09633_old_%'").fetchone()[0]
        check("stage / old 套已释放", leftovers == 0, str(leftovers))
        check("库为 WAL 模式（未关闭回滚日志）",
              str(conn.execute("PRAGMA journal_mode").fetchone()[0]).lower()
              == "wal")
    finally:
        conn.close()

    print("=== 3. 在线侧 reader 按 product_no 精确定位 ===")
    read_config = db_config.load(
        avl_db_root=TMP / "sqlite_db",
        dimensions_db=TMP / "dimensions.db",
    )
    reader.configure(read_config)
    db_config.validate(read_config)
    hit = asyncio.run(reader.query_many("F09633", where={"product_no": TEL}))
    check("一个号码只返回 1 行", len(hit) == 1, f"{len(hit)} 行")
    check("该行的融合串按位置展开",
          logic.expand_user_scenes(hit) == [("无移动高清", "痛点A-新")],
          logic.expand_user_scenes(hit))
    check("缺 product_no 的分表查询降级为 []",
          asyncio.run(reader.query_many(
              "F09633", where={"scene": "超套"})) == [])

    print("=== 4. 第二轮切换：数据全量替换，主键索引仍在 ===")
    sink.write(FILES[1], rows_for("2026-11-21", "B"), layout)
    conn = sqlite3.connect(str(db))
    try:
        cur_tbl = current_table(conf)
        idx = indexes(conn, cur_tbl)
        check("第二轮后当前套仍只有主键唯一索引",
              len(idx) == 1 and idx[0][1] == 1, str(idx))
        total = conn.execute(
            f"SELECT COUNT(*) FROM {cur_tbl}").fetchone()[0]
        fresh = conn.execute(
            f"SELECT COUNT(*) FROM {cur_tbl} WHERE reason LIKE '痛点B%'"
        ).fetchone()[0]
        check("全量替换后该分表只剩第二批数据",
              total > 0 and total == fresh, f"总 {total} / 第二批 {fresh}")
        check("上一批数据不残留", total - fresh == 0, str(total - fresh))
    finally:
        conn.close()

    print("=== 结论 ===")
    if _failures:
        print("FAILED: %d 项 → %s" % (len(_failures), _failures))
        return 1
    print("ALL PASS")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
