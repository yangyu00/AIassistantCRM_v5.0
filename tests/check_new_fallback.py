"""**新兜底**自检：诊断与旧兜底之间新增的一层，离线不连服务。

用法：``python3 tests/check_new_fallback.py``

覆盖：

1. 写入侧 registry.json 与在线侧 db_config 的三张新表声明同步；
2. 真实 ``dimensions.db`` 取回三表原始行（row_no 还原原表顺序）；
3. 四段输出与诊断同模板（无【痛点诊断】）、资费摘要按诊断同口径拆【】、productName / 统计归属；
4. 切入话术「按表顺序取第一条命中」、营销话术占位符与通用兜底版本；
5. 缺失判定的各种形态一律返回 ``None``（回落旧兜底）；
6. 路由顺序：诊断 → 新兜底 → 旧兜底 → ``ProductInfoRaw``。

维表库不存在时打印 SKIP 并返回 0（先跑 ``python -m local_excel2db --once``）。
"""
from __future__ import annotations

import asyncio
import json
import re
import sys
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from call_stat.business import BUSINESS_KEYS                            # noqa: E402
from local_excel2db.config import load_registry                        # noqa: E402
from services import db_config, dimensions, routing                    # noqa: E402
from services.diagnosis.logic import (                                 # noqa: E402
    build_output_script, split_fee_name,
)
from services.new_fallback_script import (                             # noqa: E402
    ProductInfoByNewFallback, build_new_fallback_object,
    extract_new_fallback_fields, select_entry_script,
)
from services.selling_point_script import ProductInfoBySellingPoint     # noqa: E402
from services.product_info_raw import ProductInfoRaw                   # noqa: E402

_failures = []


def check(label, condition, detail=""):
    ok = bool(condition)
    print(f'  [{"PASS" if ok else "FAIL"}] {label}' +
          (f" → {detail}" if detail else ""))
    if not ok:
        _failures.append(label)


PID_A = "2025082010430265858"      # 【原价接盘】
PID_B = "202605091929322414"       # 【模组焕新+权益】，切入有 3 条标签命中行
PIDS = ("2025082010430265858", "202412231557458", "202605091929322414")

# 原表里的真实标签 ID
TAG_PLAN = "964d53c39155b53f2498aa0194a426bb"   # 统一套餐档次（营销占位符）
TAG_DOWNGRADE = "b16302ee8695587deff4e1eb14929f2a"
TAG_MOU = "d4539ddbbcff2baf67e231fa69324eb3"
TAG_DAY_OVER = "7bc1aec09628c9ad5016634a129295db"
TAG_SUBCARD = "8b2f57c38c76d7c82aae4f6c83ffc53f"


def _labels(d):
    """构造 IOP 形状 ``{ITEMCODE: [ITEMNAME, ITEMVALUE]}``。"""
    return {k: [k[:6], v] for k, v in d.items()}


def section_titles(script):
    return [t for t in ("痛点诊断", "切入话术", "资费摘要", "营销话术", "挽留话术")
            if f"【{t}】" in script]


def fee_summary_of(script):
    """取【资费摘要】段的正文（红色 span 里的内容），便于逐字符断言。"""
    m = re.search(
        r'<span style="color:red;"><strong>【资费摘要】</strong>(.*?)</span>',
        script)
    return m.group(1) if m else None


def _rows(production=None, entry=(), retain=()):
    return dimensions.NewFallbackRows(production, tuple(entry), tuple(retain))


def _production(pid=PID_A, name="【原价接盘】模组合约190-40",
                personal="您现在的套餐档次是#964d53c39155b53f2498aa0194a426bb&元。",
                generic="通用兜底营销话术", status="success"):
    return dimensions.NewFallbackProductionRow(pid, name, json.dumps({
        "生成状态": status, "个性化主版本话术": personal,
        "通用兜底版本话术": generic,
    }, ensure_ascii=False))


def _entry(row_no, pid=PID_A, script_type="标签切入", label_id=TAG_DOWNGRADE,
           cond=None, text="切入话术文本"):
    if script_type == "无标签兜底":
        label_id, cond = "", ""
    elif cond is None:
        cond = json.dumps([{"表达式": f"tags['{label_id}'] > 0"}],
                          ensure_ascii=False)
    return dimensions.NewFallbackEntryRow(
        row_no, pid, script_type, label_id, cond, text)


def _retain(row_no, pid=PID_A, reason="想直接降档", text="挽留话术文本"):
    return dimensions.NewFallbackRetainRow(row_no, pid, reason, text)


def _good_data():
    return _rows(_production(), [_entry(1), _entry(2, "无标签兜底", text="无标签切入话术")],
                 [_retain(1)])


def main():
    print("=== 1. 两侧声明同步 ===")
    reg = load_registry()
    specs = {t.table: t for t in reg.tables}
    declared = (
        (db_config.NEW_FALLBACK_PRODUCTION_TABLE,
         db_config.NEW_FALLBACK_PRODUCTION_COLUMNS),
        (db_config.NEW_FALLBACK_ENTRY_TABLE,
         db_config.NEW_FALLBACK_ENTRY_COLUMNS),
        (db_config.NEW_FALLBACK_RETAIN_TABLE,
         db_config.NEW_FALLBACK_RETAIN_COLUMNS),
    )
    for table, cols in declared:
        spec = specs.get(table)
        check(f"{table} 在 registry.json 注册且列集合一致",
              spec is not None and set(cols) <= set(spec.column_names),
              f"online={cols} writer={spec.column_names if spec else None}")

    print("=== 2. 统计口径 ===")
    route_keys = [k for _, k in routing.BUSINESS_KEY_BY_TYPE]
    check("new_fallback 在 BUSINESS_KEYS 里",
          "new_fallback" in BUSINESS_KEYS, str(BUSINESS_KEYS))
    check("路由侧 key 与统计侧一致",
          set(BUSINESS_KEYS) == set(route_keys) | {"raw"},
          f"route={route_keys}")

    print("=== 2b. 资费摘要与诊断同口径拆分 ===")
    name = "【原价接盘】模组合约190-40"

    def _data(product_name):
        return _rows(_production(name=product_name),
                     [_entry(2, script_type="无标签兜底", text="无标签切入")],
                     [_retain(1)])

    def _fee_summary(product_name):
        return (extract_new_fallback_fields(PID_A, _data(product_name), {})
                or {}).get("fee_summary")

    rec = extract_new_fallback_fields(PID_A, _data(name), {})
    check("productName 仍为「产品名称」原文",
          rec is not None and rec["business_name"] == name,
          str((rec or {}).get("business_name")))
    check("【资费摘要】= 诊断 split_fee_name 的【】外文本",
          rec is not None and rec["fee_summary"] == split_fee_name(name)[1]
          == "模组合约190-40", str((rec or {}).get("fee_summary")))
    script = build_output_script(rec, omit=("痛点诊断",))
    check("【资费摘要】输出不含【】/资费名称",
          fee_summary_of(script) == "模组合约190-40"
          and "【原价接盘】" not in script,
          str(fee_summary_of(script)))
    check("无【】的产品名称 → 摘要为全文",
          _fee_summary("无括号产品名称") == "无括号产品名称")
    check("ASCII [] 写法同样拆掉",
          _fee_summary("[权益]铂金会员（标准版）") == "铂金会员（标准版）")
    check("产品名称只有【资费名称】→ 摘要为空、回落旧兜底",
          extract_new_fallback_fields(PID_A, _data("【原价接盘】"), {}) is None)

    print("=== 3. 真实维表库取数 ===")
    db = db_config.default_dimensions_db()
    if not Path(db).is_file():
        print(f"[SKIP] 维表库不存在：{db}，先跑 python -m local_excel2db --once")
        return 0
    dimensions.configure(db)
    try:
        data = dimensions.load_new_fallback(list(PIDS) + ["NOT_EXIST"])
        check("只返回三张表里出现的 pid", set(data) == set(PIDS), str(sorted(data)))
        check("三表行数 3 / 9 / 8",
              sum(bool(d.production) for d in data.values()) == 3
              and sum(len(d.entry) for d in data.values()) == 9
              and sum(len(d.retain) for d in data.values()) == 8)
        check("切入 / 挽留行按 row_no 升序（原表顺序）",
              all(list(d.entry) == sorted(d.entry, key=lambda r: r.row_no)
                  and list(d.retain) == sorted(d.retain, key=lambda r: r.row_no)
                  for d in data.values()))
        check("每个 pid 都有「无标签兜底」行",
              all(any(r.script_type == "无标签兜底" for r in d.entry)
                  for d in data.values()))

        print("=== 4. 四段格式与归属 ===")
        obj = build_new_fallback_object(PID_A, data, _labels({
            TAG_DOWNGRADE: 1, TAG_PLAN: 190}))
        check("命中新兜底对象", isinstance(obj, ProductInfoByNewFallback))
        check("productName 取「产品名称」",
              obj.product_name == "【原价接盘】模组合约190-40", obj.product_name)
        check("【资费摘要】按诊断口径去掉【】、productName 仍是原文",
              fee_summary_of(obj.output_script) == "模组合约190-40"
              and obj.product_name == "【原价接盘】模组合约190-40"
              and "【原价接盘】" not in obj.output_script,
              str(fee_summary_of(obj.output_script)))
        check("四段顺序、无【痛点诊断】",
              section_titles(obj.output_script)
              == ["切入话术", "资费摘要", "营销话术", "挽留话术"],
              str(section_titles(obj.output_script)))
        check("输出等于诊断模板 omit=('痛点诊断',)",
              obj.output_script == build_output_script(obj.record, omit=("痛点诊断",)))
        check("资费摘要整段标红",
              '<span style="color:red;"><strong>【资费摘要】</strong>'
              in obj.output_script)
        check("挽留段带加粗拒绝原因前缀",
              '<strong>想直接降档：</strong>' in obj.output_script
              or '<strong>担心优惠到期涨价：</strong>' in obj.output_script)
        check("营销话术完成 #标签ID& 替换并保留单位",
              "套餐档次是190元" in obj.output_script)
        check("统计归属 new_fallback / code=0 类型",
              routing.business_key_of(obj) == "new_fallback"
              and isinstance(obj, routing.BUSINESS_OBJECT_TYPES))

        print("=== 5. 切入选话术与营销降级 ===")
        no_labels = build_new_fallback_object(PID_A, data, {})
        check("无标签 → 无标签兜底切入话术",
              "特别关心优惠能用多久" in no_labels.output_script)
        check("占位符标签值缺失 → 通用兜底版本话术",
              "如果您想继续用190元模组" in no_labels.output_script
              and "#964d" not in no_labels.output_script)
        both_hit = _labels({TAG_DAY_OVER: "日已超", TAG_SUBCARD: 1})
        first_entry = select_entry_script(data[PID_B].entry, both_hit)
        check("按表顺序取第一条命中，第二条不覆盖第一条",
              first_entry.startswith("您好，您平时在外面用流量")
              and "家里几张卡用流量" not in first_entry, first_entry[:40])
        check("对象工厂用同一条命中",
              first_entry in build_new_fallback_object(PID_B, data, both_hit)
              .output_script)

        print("=== 6. 缺失判定（全部回落旧兜底） ===")
        cases = [
            ("三表无该 pid", {"X": _good_data()}, PID_A, {}),
            ("缺生产表行", {PID_A: _rows(None, [_entry(2, "无标签兜底")], [_retain(1)])}, PID_A, {}),
            ("缺切入表行", {PID_A: _rows(_production(), (), [_retain(1)])}, PID_A, {}),
            ("缺挽留表行", {PID_A: _rows(_production(), [_entry(2, "无标签兜底")], ())}, PID_A, {}),
            ("缺少「无标签兜底」行",
             {PID_A: _rows(_production(), [_entry(1)], [_retain(1)])}, PID_A, {}),
            ("生成状态 != success",
             {PID_A: _rows(_production(status="failed"),
                           [_entry(1), _entry(2, "无标签兜底")], [_retain(1)])}, PID_A, {}),
            ("营销话术 JSON 非法",
             {PID_A: _rows(dimensions.NewFallbackProductionRow(PID_A, "名称", "不是JSON"),
                           [_entry(1), _entry(2, "无标签兜底")], [_retain(1)])}, PID_A, {}),
            ("标签值缺失且通用兜底版本为空",
             {PID_A: _rows(_production(generic=""),
                           [_entry(1), _entry(2, "无标签兜底")], [_retain(1)])}, PID_A, {}),
            ("最终切入话术为空",
             {PID_A: _rows(_production(),
                           [_entry(1), _entry(2, "无标签兜底", text="")], [_retain(1)])},
             PID_A, _labels({TAG_PLAN: 190})),
            ("挽留行拒绝原因为空",
             {PID_A: _rows(_production(),
                           [_entry(1), _entry(2, "无标签兜底")],
                           [_retain(1, reason="")])}, PID_A, _labels({TAG_PLAN: 190})),
            ("产品名称为空",
             {PID_A: _rows(_production(name=""),
                           [_entry(1), _entry(2, "无标签兜底")], [_retain(1)])},
             PID_A, _labels({TAG_PLAN: 190})),
            ("产品名称只有【资费名称】、拆后资费摘要为空",
             {PID_A: _rows(_production(name="【原价接盘】"),
                           [_entry(1), _entry(2, "无标签兜底")], [_retain(1)])},
             PID_A, _labels({TAG_PLAN: 190})),
        ]
        for label, payload, pid, labels in cases:
            check(label, build_new_fallback_object(pid, payload, labels) is None)
        check("extract_new_fallback_fields 直接返回 None",
              extract_new_fallback_fields(PID_A, None, {}) is None)

        print("=== 7. 路由顺序（诊断 miss 时） ===")
        async def diagnosis_miss(*a, **kw):
            return None

        sp_row = dimensions.SellingPointRow(
            product_id="OLD_ONLY", product_name="旧兜底产品",
            selling_point="1、资费：卖点内容", label_ids=())
        with patch.object(routing, "build_diagnosis_record", diagnosis_miss):
            def build(pid, *, nf=None, sp=None):
                return asyncio.run(routing.build_product_object(
                    pid, "15020868271", custom_label_info={},
                    selling_points=sp or {}, label_name_mapping={},
                    new_fallback=nf or {}))

            check("诊断未命中 → 新兜底优先于旧兜底",
                  isinstance(build(PID_A, nf=data,
                                   sp={"X": sp_row}), ProductInfoByNewFallback))
            check("新兜底缺失 → 旧兜底仍生效",
                  isinstance(build("OLD_ONLY", sp={"OLD_ONLY": sp_row}),
                             ProductInfoBySellingPoint))
            check("新兜底与旧兜底都缺失 → ProductInfoRaw",
                  isinstance(build("NO_MATCH"), ProductInfoRaw))
    finally:
        dimensions.configure(None)

    print("=== 结论 ===")
    if _failures:
        print(f"FAILED: {len(_failures)} 项 → {_failures}")
        return 1
    print("ALL PASS")
    return 0


if __name__ == "__main__":
    sys.exit(main())
