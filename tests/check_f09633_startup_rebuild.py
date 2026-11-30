"""F09633 安全口径自检：不再自动删库、不再有启动损坏检查。

历史上为「8 亿行 / 8 小时」窗口关闭 WAL 与 fsync 后，进程启动时会检查
``F09633.db``，判定损坏就**直接删除、不留副本**并重建空库。上游收敛为
「一个 product_no 一行、SCENE / REASON 分号融合」后规模稳定在 7000~8000
万行，写入连接恢复 WAL + synchronous=NORMAL，原子切换事务完整可回滚，
该兜底与临时开关一并移除。本自检断言：

1. runner / sink 都不再有启动健康检查、删库重建、``unsafe_mode`` 标记；
2. ``serve_forever()`` 启动流程不再触发任何删库动作；
3. 损坏库文件不会被自动删除（需要人工备份后处理）；
4. profile 不再有 ``unsafe_no_durability`` / ``startup_full_check``；
5. ``FetchedManifest.clear()`` 契约仍可用（断点续传清单本身不受影响）。

用法：``python3 tests/check_f09633_startup_rebuild.py``
"""
from __future__ import annotations

import inspect
import shutil
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from sftp_avl2db import runner as runner_mod                  # noqa: E402
from sftp_avl2db import sink as sink_pkg                      # noqa: E402
from sftp_avl2db.config import load_profiles                 # noqa: E402
from sftp_avl2db.runner import Avl2DbRunner                  # noqa: E402
from sftp_avl2db.sink import build_layout, build_sink         # noqa: E402
from sftp_avl2db.sink.sqlite_sink import SqliteSink           # noqa: E402
from sftp_avl2db.state import FetchedManifest                 # noqa: E402

TMP = Path(tempfile.mkdtemp(prefix="f09633_safe_startup_"))
_failures = []


def check(label, condition, detail=""):
    ok = bool(condition)
    print(f'  [{"PASS" if ok else "FAIL"}] {label}' +
          (f" → {detail}" if detail else ""))
    if not ok:
        _failures.append(label)


def main():
    conf = load_profiles(runtime_dir=str(TMP))["F09633"]

    print("=== 1. 启动删库链路已移除 ===")
    check("Avl2DbRunner 不再有 _startup_db_health_check",
          not hasattr(Avl2DbRunner, "_startup_db_health_check"))
    check("SqliteSink 不再有 startup_health_check / rebuild_corrupt_db",
          not hasattr(SqliteSink, "startup_health_check") and
          not hasattr(SqliteSink, "rebuild_corrupt_db"))
    check("sink 包不再导出 DbHealth",
          "DbHealth" not in getattr(sink_pkg, "__all__", ()))
    check("runner 模块不再有 unsafe_mode 标记常量",
          not hasattr(runner_mod, "_UNSAFE_MARKER_SUFFIX"))
    src = inspect.getsource(Avl2DbRunner.serve_forever)
    check("serve_forever 启动流程不含健康检查 / 删库重建调用",
          "health_check" not in src and "rebuild_corrupt" not in src
          and "unsafe" not in src)

    print("=== 2. profile 不再带临时吞吐字段 ===")
    check("profile 无 unsafe_no_durability / startup_full_check",
          not hasattr(conf, "unsafe_no_durability") and
          not hasattr(conf, "startup_full_check"))
    check("F09633 仍为分表 + 全量替换（原子切换照常生效）",
          conf.sharded is True and conf.num_tables == 128 and
          conf.retention.drop_before_insert == 1)

    print("=== 3. 损坏库文件不会被自动删除 ===")
    sink = build_sink(conf, layout=build_layout(conf), atomic_swap=True)
    db = conf.db_dir / "F09633.db"
    db.parent.mkdir(parents=True, exist_ok=True)
    bad_bytes = b"NOT A SQLITE DATABASE\x00" * 8
    db.write_bytes(bad_bytes)
    # 启动阶段不再有任何「先检查、判定损坏就删库」的路径；直接建表只会报错
    try:
        sink.ensure_schema()
    except Exception:
        pass
    check("损坏库文件仍在且内容未被改动",
          db.is_file() and db.read_bytes() == bad_bytes,
          db.stat().st_size if db.is_file() else "已被删除")
    check("sink 不提供任何删库重建方法",
          not callable(getattr(sink, "rebuild_corrupt_db", None)))

    print("=== 4. FetchedManifest.clear() 契约 ===")
    mf = TMP / "manifest_clear" / "x.fetched"
    mf.parent.mkdir(parents=True, exist_ok=True)
    mf.write_text("A.AVL\nB.AVL\n", encoding="utf-8")
    st = FetchedManifest(mf)
    check("clear 前读到 2 条", len(st) == 2 and st.has("A.AVL"))
    st.clear()
    check("clear 后内存集合与文件都为空",
          len(st) == 0 and not st.has("A.AVL")
          and mf.read_text(encoding="utf-8") == "")
    st.add("C.AVL")
    st2 = FetchedManifest(mf)
    check("clear 后仍可正常 add 且重新加载只读到新条目",
          st.has("C.AVL") and list(st2) == ["C.AVL"], str(list(st2)))

    print("=== 结论 ===")
    if _failures:
        print("FAILED: %d 项 → %s" % (len(_failures), _failures))
        return 1
    print("ALL PASS")
    return 0


if __name__ == "__main__":
    try:
        rc = main()
    finally:
        shutil.rmtree(TMP, ignore_errors=True)
    raise SystemExit(rc)
