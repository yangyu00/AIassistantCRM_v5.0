"""F09633 写入连接自检：固定 WAL + synchronous=NORMAL，主键与 REPLACE 契约。

不打任何服务、不连 SFTP。在临时目录跑完整原子切换流程，断言：

1. ``_configure()`` 只下发 WAL + NORMAL 两条 PRAGMA，不含任何 ``= OFF``；
2. 切换后库文件仍是 WAL，bulk 写入连接 ``synchronous=NORMAL``；
3. 建表 DDL 含 ``PRIMARY KEY (product_no)``，写入 SQL 为 ``INSERT OR REPLACE``；
4. ``sftp_avl2db/.env.example`` 保持 68 个必需键，12 个 AVL 正常装配。

用法：``python3 tests/check_f09633_write_connection.py``
"""
from __future__ import annotations

import sqlite3
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from sftp_avl2db.config import load_profiles                 # noqa: E402
from sftp_avl2db.sink import build_layout, build_sink        # noqa: E402
from sftp_avl2db.sink.sqlite_sink import _configure          # noqa: E402
from sftp_avl2db.sink.schema import TableSchema              # noqa: E402

TMP = Path(tempfile.mkdtemp(prefix="f09633_write_check_"))
AVLS = ("F09554", "F09555", "F09556", "F09591",
        "F09627", "F09628", "F09629", "F09630", "F09631",
        "F09632", "F09633", "F09635")
_failures = []


def check(label, condition, detail=""):
    ok = bool(condition)
    print(f'  [{"PASS" if ok else "FAIL"}] {label}' +
          (f" → {detail}" if detail else ""))
    if not ok:
        _failures.append(label)


def env_keys(path):
    return [l.split("=", 1)[0].strip()
            for l in Path(path).read_text(encoding="utf-8").splitlines()
            if "=" in l and not l.strip().startswith("#")]


def main():
    profiles = load_profiles(runtime_dir=str(TMP))

    print("=== 1. 配置契约 ===")
    n_keys = len(env_keys(ROOT / "sftp_avl2db" / ".env.example"))
    check(".env.example 仍是 68 个必需键", n_keys == 68, n_keys)
    check("全部 12 个 AVL 正常装配",
          len(profiles) == len(AVLS) and all(a in profiles for a in AVLS))

    print("=== 2. _configure() 固定 WAL + NORMAL ===")
    conn = sqlite3.connect(str(TMP / "probe.db"))
    sqls = []
    conn.set_trace_callback(sqls.append)
    try:
        _configure(conn)
    finally:
        conn.close()
    pragmas = [s for s in sqls if s.strip().upper().startswith("PRAGMA")]
    check("只下发 2 条 PRAGMA", len(pragmas) == 2, pragmas)
    check("含 journal_mode = WAL",
          any("journal_mode = WAL" in s for s in pragmas), pragmas)
    check("含 synchronous = NORMAL",
          any("synchronous = NORMAL" in s for s in pragmas), pragmas)
    check("没有任何 = OFF",
          not any("= OFF" in s.upper().replace(" ", "") for s in pragmas),
          pragmas)

    print("=== 3. 完整原子切换后仍是 WAL + NORMAL ===")
    conf = profiles["F09633"]
    layout = build_layout(conf)
    sink = build_sink(conf, layout=layout, atomic_swap=True)
    rows = [
        ("2026-11-20", "U1", "13900000001", "超套;低套内流量", "痛点A;痛点B"),
        ("2026-11-20", "U2", "13900000002", "无宽带", "痛点C"),
        ("2026-11-20", "U3", "13900000003", "停机次数", "痛点D"),
    ]
    n = sink.write("F0963320261120000000.AVL", rows, layout)
    check("原子切换正常完成", n == 3 and
          sink.stats.swapped_tables == conf.num_tables,
          f"{n} 行 / {sink.stats.swapped_tables} 组")
    real_db = conf.db_dir / "F09633.db"
    rconn = sqlite3.connect(str(real_db))
    try:
        check("库文件为 WAL 模式",
              str(rconn.execute("PRAGMA journal_mode").fetchone()[0]).lower()
              == "wal")
    finally:
        rconn.close()
    wconn = sink._connect(real_db)
    try:
        check("bulk 写入连接 synchronous=NORMAL",
              int(wconn.execute("PRAGMA synchronous").fetchone()[0]) == 1)
        check("bulk 写入连接 journal_mode=WAL",
              str(wconn.execute("PRAGMA journal_mode").fetchone()[0]).lower()
              == "wal")
    finally:
        wconn.close()

    print("=== 4. 主键与 REPLACE 契约 ===")
    ddl = TableSchema.from_profile(conf).create_table_sql("F09633_stage_0")
    check("建表 DDL 含 PRIMARY KEY (product_no)",
          "PRIMARY KEY (product_no)" in ddl, ddl)
    sql = sink._sql_for("F09633_stage_0")
    check("写入 SQL 为 INSERT OR REPLACE",
          sql.startswith("INSERT OR REPLACE"), sql)

    print("=== 结论 ===")
    if _failures:
        print("FAILED: %d 项 → %s" % (len(_failures), _failures))
        return 1
    print("ALL PASS")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
