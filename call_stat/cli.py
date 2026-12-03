"""命令行入口 ``python -m call_stat``：脱离在线 API 也能查 / 导出 / 落库 / 自检。"""
from __future__ import annotations

import argparse
import csv
import datetime
import json
import shutil
import sqlite3
from pathlib import Path

from . import counter
from .business import BUSINESS_KEYS
from .config import RUNTIME_DIR, warn
from .query import date_result, month_day_count, month_result, validate_params


def build_arg_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="python -m call_stat",
        description="调用量统计：总量 + 分业务，查询 / 导出 / 落库 / 自检")
    g = p.add_mutually_exclusive_group()
    g.add_argument("--date", default=None, help="单日查询 YYYY-MM-DD")
    g.add_argument("--month", default=None, help="整月查询 YYYY-MM")
    p.add_argument("--business", default=None,
                   help="只看某一业务（默认返回全部分业务）；可选 " + "/".join(BUSINESS_KEYS))
    p.add_argument("--export", action="store_true",
                   help="配合 --month：导出 CSV 到 runtime/export/")
    p.add_argument("--flush", action="store_true",
                   help="把本进程未落库增量写入库（幂等）")
    p.add_argument("--self-check", action="store_true",
                   help="在 runtime/selftest/ 跑一遍自检后清理")
    return p


def _db_count(db_path, date_str) -> int:
    conn = sqlite3.connect(str(db_path))
    try:
        row = conn.execute(
            "SELECT call_count FROM call_sum WHERE date = ?", (date_str,)).fetchone()
        return row[0] if row else 0
    finally:
        conn.close()


def _db_business_count(db_path, date_str, business) -> int:
    conn = sqlite3.connect(str(db_path))
    try:
        row = conn.execute(
            "SELECT call_count FROM call_business_sum WHERE date = ? AND business = ?",
            (date_str, business)).fetchone()
        return row[0] if row else 0
    finally:
        conn.close()


def _export_csv(month: str, result: dict, business=None) -> Path:
    cfg = counter.get_config()
    cfg.export_dir.mkdir(parents=True, exist_ok=True)
    name = (f"call_stat_{month}_{business}.csv" if business
            else f"call_stat_{month}.csv")
    path = cfg.export_dir / name
    with path.open("w", encoding="utf-8-sig", newline="") as f:
        writer = csv.writer(f)
        if business:
            writer.writerow(["date", "business", "callCount"])
            for row in result["days"]:
                writer.writerow([row["date"], business, row["callCount"]])
        else:
            keys = list(BUSINESS_KEYS)
            writer.writerow(["date", "callCount"] + keys + ["other"])
            for row in result["days"]:
                by = row.get("byBusiness", {})
                other = sum(v for k, v in by.items() if k not in BUSINESS_KEYS)
                writer.writerow([row["date"], row["callCount"]]
                                + [by.get(k, 0) for k in keys] + [other])
    print(f"已导出: {path}", flush=True)
    return path


def _self_check() -> int:
    """自检：阈值落库 / 重启恢复 / 月补齐 / 参数校验 / 产物边界 / 分业务统计。"""
    probe = RUNTIME_DIR / "selftest"
    if probe.exists():
        shutil.rmtree(probe)
    db = probe / "call_sum.db"
    today = datetime.date.today().strftime("%Y-%m-%d")
    try:
        counter._reset_state_for_test()
        counter.configure(flush_threshold=3, db_path=db)
        assert counter.startup() == 0, "空库启动基数应为 0"

        # 总量：7 次 HTTP 访问，阈值 3 → 第 3、6 次落库，库里 6、内存 7
        values = [counter.record_call() for _ in range(7)]
        assert values == [1, 2, 3, 4, 5, 6, 7], values
        assert _db_count(db, today) == 6, "7 次调用 / 阈值 3 应落库 6 次"
        assert counter.get_call_count(today) == 7, "完整累计须含未落库增量"

        # 分业务：7 个 productId 命中分布到 4 个业务 key，合计必须等于 7
        biz_seq = ["opportunity_recall", "loss_control", "diagnosis", "raw",
                   "selling_point", "opportunity_recall", "loss_control"]
        for key in biz_seq:
            counter.record_business_call(key)
        counts = counter.get_business_counts(today)
        assert counts["opportunity_recall"] == 2, counts
        assert counts["loss_control"] == 2, counts
        assert counts["diagnosis"] == 1, counts
        assert counts["selling_point"] == 1, counts
        assert counts["raw"] == 1, counts
        assert sum(counts.values()) == 7, counts

        assert counter.flush() == {}, "flush 后总量与分业务都不应有 pending"
        assert _db_count(db, today) == 7, "flush 应补齐总量尾部增量"
        for key in BUSINESS_KEYS:
            assert _db_business_count(db, today, key) == counts[key], key

        # 查询响应形状：不筛选保留 callCount + byBusiness，筛选只给该业务量
        assert date_result(today)["callCount"] == 7
        assert date_result(today)["byBusiness"] == counts
        assert date_result(today, "diagnosis") == {
            "date": today, "business": "diagnosis", "callCount": 1}
        month = today[:7]
        idx = int(today[8:10]) - 1
        mres = month_result(month)
        assert len(mres["days"]) == month_day_count(month), "月查询须补齐整月每一天"
        assert mres["days"][idx]["byBusiness"] == counts
        assert month_result(month, "raw")["days"][idx]["callCount"] == 1

        # 模拟进程重启：清空内存后 startup() 必须从库读回总量 7 与分业务 7
        counter._reset_state_for_test()
        counter.configure(flush_threshold=3, db_path=db)
        assert counter.startup() == 7, "重启后应从库恢复总量基数"
        assert counter.get_business_counts(today) == counts, "重启后应从库恢复分业务基数"
        assert counter.record_call() == 8
        counter.flush()
        assert _db_count(db, today) == 8

        rows = counter.get_month_counts(month)
        assert len(rows) == month_day_count(month), "月查询须补齐整月每一天"
        assert dict(rows)[today] == 8
        assert dict(counter.get_month_business_counts(month))[today] == counts

        assert validate_params(None, None)[0] is False
        assert validate_params(today, month)[0] is False
        assert validate_params("2026-1-6", None)[0] is False
        assert validate_params(None, "2026-13")[0] is False
        assert validate_params(today, None)[0] is True
        assert validate_params(today, None, "diagnosis")[0] is True
        assert validate_params(today, None, "BAD KEY!")[0] is False
        assert db.resolve().is_relative_to(RUNTIME_DIR.resolve()), "产物越出模块目录"

        print("SELF-CHECK OK: 阈值落库 / 重启恢复 / 月补齐 / 参数校验 / "
              "产物边界 / 分业务统计", flush=True)
        return 0
    finally:
        counter._reset_state_for_test()
        if probe.exists():
            shutil.rmtree(probe)


def main(argv=None) -> int:
    """解析参数、执行动作、返回进程退出码。"""
    parser = build_arg_parser()
    args = parser.parse_args(argv)
    try:
        if args.self_check:
            return _self_check()
        if args.flush:
            print(f"flush 后待落库: {counter.flush()}", flush=True)
            return 0
        if not args.date and not args.month:
            parser.print_help()
            return 2
        ok, desc = validate_params(args.date, args.month, args.business)
        if not ok:
            print(f"ERROR:: {desc}", flush=True)
            return 1
        if args.date:
            if args.export:
                warn("--export 仅对 --month 生效，本次忽略")
            print(json.dumps(date_result(args.date, args.business),
                             ensure_ascii=False), flush=True)
            return 0
        result = month_result(args.month, args.business)
        if args.export:
            _export_csv(args.month, result, args.business)
        print(json.dumps(result, ensure_ascii=False), flush=True)
        return 0
    except Exception as e:
        print(f"ERROR:: {e}", flush=True)
        return 2


__all__ = ["build_arg_parser", "main"]
