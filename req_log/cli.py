"""命令行入口 ``python -m req_log``：常驻调度 / 单次补跑 / 清理 / 离线自检。"""
from __future__ import annotations

import argparse
import json
import shutil
from dataclasses import replace
from datetime import datetime
from pathlib import Path

from .config import RUNTIME_DIR, load_config
from .export import build_filename, format_line
from .scheduler import data_day_for, next_run, run_daily, serve_forever
from . import store
from .collector import purge_expired, record_request, retention_cutoff


def build_arg_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="python -m req_log",
        description="请求采集日志 → 每日 01:00 导出 WA0636<yyyyMMdd>000000.AVL 并 SFTP 回传")
    p.add_argument("--date", default=None,
                   help="单次补跑指定数据日 YYYYMMDD（文件名日期 = 数据日）；不传则常驻调度")
    p.add_argument("--local-dir", default=None,
                   help="离线上传目录：把该目录当远端，只复制不连 SFTP")
    p.add_argument("--force", action="store_true",
                   help="忽略已导出标记，强制重新导出上传")
    p.add_argument("--purge", action="store_true",
                   help="只清理超过保留窗口的天表后退出")
    p.add_argument("--self-check", action="store_true",
                   help="在 runtime/selftest/ 跑一遍离线自检后清理")
    p.add_argument("--max-rounds", type=int, default=None,
                   help="常驻模式最多运行轮数（离线测试用）")
    return p


def _self_check() -> int:
    """自检：采集拆行 / 空工号 / 字段顺序 / AVL 格式 / 幂等 / 30 天清理。"""
    probe = RUNTIME_DIR / "selftest"
    if probe.exists():
        shutil.rmtree(probe)
    cfg = replace(load_config(),
                  db_path=probe / "req_log.db",
                  export_dir=probe / "export")
    remote_dir = probe / "remote"
    moment = datetime(2026, 12, 15, 10, 30, 5)
    day = "20261215"
    try:
        assert store.FIELDS == ("op_time", "req_time", "staffid",
                                "product_no", "strategy_id"), "采集字段顺序漂移"

        # 一次请求 3 个 productId → 3 条记录
        ids = ["202608041615335173", "202609180955095402", "202608041615335174"]
        n = record_request("S001", "15020868271", ids, now=moment, cfg=cfg)
        assert n == 3, n
        # 不传 / null / 空串都允许，落库为空串
        assert record_request(None, "15020868271", ["id_null"], now=moment, cfg=cfg) == 1
        assert record_request("", "15020868271", ["id_empty"], now=moment, cfg=cfg) == 1

        rows = list(store.iter_day(cfg.db_path, day))
        assert len(rows) == 5, rows
        assert all(len(r) == 5 for r in rows), "每行必须 5 字段"
        assert [r[4] for r in rows[:3]] == ids, "strategy_id 必须是 productId 的每个 id"
        assert all(r[0] == "2026-12-15" for r in rows), "op_time 格式 yyyy-mm-dd"
        assert all(r[1] == "2026-12-15 10:30:05" for r in rows), "req_time 格式"
        assert all(r[2] == "S001" for r in rows[:3]), "staffid"
        assert rows[3][2] == "" and rows[4][2] == "", "空工号须落空串"
        assert all(r[3] == "15020868271" for r in rows), "product_no 必须是 telnum"

        # 文件名 / 行格式
        assert build_filename("WA0636", day) == "WA063620261215000000.AVL"
        assert format_line(("2026-12-15", "2026-12-15 10:30:05", "", "15020868271", "id")) \
               == "2026-12-15\t2026-12-15 10:30:05\t\t15020868271\tid\n"

        # 导出 + 离线上传 + 幂等
        triggered = datetime(2026, 12, 16, 1, 0, 0)
        assert data_day_for(triggered) == day, "凌晨 1 点应导出前一天"
        assert next_run(datetime(2026, 12, 16, 0, 30), 1) == triggered
        assert next_run(triggered, 1) == datetime(2026, 12, 17, 1, 0, 0)
        outcome = run_daily(day, cfg=cfg, local_dir=remote_dir, now=triggered)
        assert outcome["status"] == "ok" and outcome["rows"] == 5, outcome
        assert outcome["filename"] == "WA063620261215000000.AVL", outcome
        body = (cfg.export_dir / outcome["filename"]).read_bytes()
        assert body == (remote_dir / outcome["filename"]).read_bytes(), "上传内容须与导出一致"
        assert b"\r" not in body and body.endswith(b"\n"), "LF 行尾、无题头"
        lines = body.decode("utf-8").splitlines()
        assert len(lines) == 5 and all(len(l.split("\t")) == 5 for l in lines), lines
        assert lines[0].split("\t")[0] == "2026-12-15", "首列不能是题头"
        assert run_daily(day, cfg=cfg, local_dir=remote_dir, now=triggered)["status"] == "already"
        assert run_daily(day, cfg=cfg, local_dir=remote_dir, now=triggered,
                         force=True)["status"] == "ok"

        # 最多 30 天：造一张老天表，再按今天清一次
        record_request("", "15020868271", ["old"], now=datetime(2026, 10, 1, 9, 0, 0), cfg=cfg)
        assert "20261001" in store.list_days(cfg.db_path)
        assert retention_cutoff(triggered, 30) == "20261117"
        dropped = purge_expired(now=triggered, cfg=cfg)
        assert "20261001" in dropped and "20261215" in store.list_days(cfg.db_path), dropped

        print("SELF-CHECK OK: 采集拆行 / 空工号 / 字段顺序 / AVL 格式 / "
              "离线上传 / 幂等 / 30 天清理", flush=True)
        return 0
    finally:
        if probe.exists():
            shutil.rmtree(probe)


def main(argv=None) -> int:
    parser = build_arg_parser()
    args = parser.parse_args(argv)
    try:
        if args.self_check:
            return _self_check()
        if args.purge:
            print(json.dumps({"dropped_days": purge_expired()}, ensure_ascii=False), flush=True)
            return 0
        if args.date:
            datetime.strptime(args.date, "%Y%m%d")
            print(json.dumps(run_daily(args.date, local_dir=args.local_dir,
                                       force=args.force), ensure_ascii=False), flush=True)
            return 0
        return serve_forever(local_dir=args.local_dir, max_rounds=args.max_rounds)
    except Exception as e:
        print(f"ERROR:: {e}", flush=True)
        return 2


__all__ = ["build_arg_parser", "main"]
