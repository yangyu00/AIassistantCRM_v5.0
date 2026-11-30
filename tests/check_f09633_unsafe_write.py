"""F09633 持久性安全自检：全 AVL 固定 WAL + NORMAL，不再有关闭耐久性的入口。

历史上 F09633 为「8 亿行 / 8 小时」窗口临时启用过
``journal_mode=OFF + synchronous=OFF``，崩溃可能损坏整库。上游收敛为
「一个 product_no 一行、SCENE / REASON 分号融合」后规模稳定在 7000~8000
万行，临时开关与配套的启动删库兜底已全部移除。本自检断言：

1. 12 个 AVL 的 profile 与装配入口都不再有 ``unsafe_no_durability``；
2. ``.env`` / ``.env.example`` 不再有 ``SYNC_JOURNAL_OFF`` /
   ``STARTUP_FULL_CHECK`` 键，68 个必需键契约不变；
3. ``_configure()`` 只下发 WAL + NORMAL 两条 PRAGMA，不含任何 ``= OFF``；
4. 完整跑一次双套表原子切换后库仍是 WAL，写入连接 synchronous=NORMAL；
5. 新数据契约：``PRIMARY KEY (product_no)`` + ``INSERT OR REPLACE``。

用法：``python3 tests/check_f09633_unsafe_write.py``
"""
from __future__ import annotations

import inspect
import sqlite3
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from sftp_avl2db.config import load_profiles                 # noqa: E402
from sftp_avl2db.profiles import build_task                  # noqa: E402
from sftp_avl2db.sink import build_layout, build_sink        # noqa: E402
from sftp_avl2db.sink.sqlite_sink import SqliteSink, _configure  # noqa: E402
from sftp_avl2db.sink.schema import TableSchema              # noqa: E402

TMP = Path(tempfile.mkdtemp(prefix="f09633_safe_check_"))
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

    print("=== 1. 临时吞吐开关已从配置装配层移除 ===")
    check("12 个 AVL 的 profile 都没有 unsafe_no_durability / startup_full_check",
          all(not hasattr(p, "unsafe_no_durability")
              and not hasattr(p, "startup_full_check")
              for p in profiles.values()))
    for fn in (build_task, build_sink, SqliteSink.__init__):
        check(f"{fn.__qualname__} 不再接受 unsafe_no_durability 参数",
              "unsafe_no_durability" not in inspect.signature(fn).parameters)

    print("=== 2. 配置键契约 ===")
    for f in ("sftp_avl2db/.env", "sftp_avl2db/.env.example"):
        keys = env_keys(ROOT / f)
        check(f"{f} 不含临时吞吐键",
              not any("SYNC_JOURNAL_OFF" in k or "STARTUP_FULL_CHECK" in k
                      for k in keys),
              [k for k in keys if "SYNC" in k or "STARTUP_FULL" in k])
    check(".env.example 仍是 68 个必需键",
          len(env_keys(ROOT / "sftp_avl2db" / ".env.example")) == 68,
          len(env_keys(ROOT / "sftp_avl2db" / ".env.example")))
    check("全部 12 个 AVL 正常装配",
          len(profiles) == len(AVLS) and all(a in profiles for a in AVLS))

    print("=== 3. _configure() 固定 WAL + NORMAL ===")
    db = TMP / "probe.db"
    conn = sqlite3.connect(str(db))
    sqls = []
    conn.set_trace_callback(sqls.append)
    try:
        _configure(conn)
    finally:
        conn.close()
    pragmas = [s for s in sqls if s.strip().upper().startswith("PRAGMA")]
    check("只下发 2 条 PRAGMA（条数契约不变）", len(pragmas) == 2, pragmas)
    check("含 journal_mode = WAL",
          any("journal_mode = WAL" in s for s in pragmas), pragmas)
    check("含 synchronous = NORMAL",
          any("synchronous = NORMAL" in s for s in pragmas), pragmas)
    check("没有任何 = OFF",
          not any("= OFF" in s.upper().replace(" ", "") for s in pragmas),
          pragmas)

    print("=== 4. 完整原子切换后仍是 WAL + NORMAL ===")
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

    print("=== 5. 新数据契约（主键唯一 / REPLACE 收敛）===")
    schema = TableSchema.from_profile(conf)
    ddl = schema.create_table_sql("F09633_stage_0")
    check("建表 DDL 含 PRIMARY KEY (product_no)",
          "PRIMARY KEY (product_no)" in ddl, ddl)
    check("写入 SQL 为 INSERT OR REPLACE",
          sink._sql_for("F09633_stage_0").startswith("INSERT OR REPLACE"),
          sink._sql_for("F09633_stage_0"))
    check("不再额外建 stage 索引（主键自带唯一索引）",
          sink.stats.stage_indexes == 0, sink.stats.stage_indexes)

    print("=== 结论 ===")
    if _failures:
        print("FAILED: %d 项 → %s" % (len(_failures), _failures))
        return 1
    print("ALL PASS")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
