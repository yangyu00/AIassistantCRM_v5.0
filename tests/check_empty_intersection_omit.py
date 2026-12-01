"""场景交集为空：整段取消【痛点诊断】【切入话术】，其余段照常输出。

纯内存桩替换 ``diagnosis.query.reader``，不打任何服务、不连 SFTP / IOP / SQLite。
跑真实 ``build_diagnosis_record()`` + ``ProductInfoByDiagnosis``，断言：

1. 交集为空仍返回 record（不再返回 ``None``、不再落卖点话术兜底）；
2. 跳过只服务于切入话术的 F09627 / F09630，不误判 ``db_empty``；
3. 输出逐字符为【资费摘要 / 营销话术 / 挽留话术】三段，两段标题与「无」
   占位都不出现（不是输出内容为空）；
4. 其余段的 ``#标签名&`` → IOP ``ITEMVALUE`` 替换照常；
5. 回归：交集非空仍是固定五段、F09627 / F09630 照常查询。

用法：``python3 tests/check_empty_intersection_omit.py``
"""
from __future__ import annotations

import asyncio
import sys
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from services.diagnosis import query as dq                     # noqa: E402
from services.diagnosis import ProductInfoByDiagnosis         # noqa: E402
from services.diagnosis.logic import build_output_script      # noqa: E402
from services.diagnosis.constants import (                    # noqa: E402
    AVL_CONF_USER_SCENE, AVL_PRODUCT_BUSINESS, AVL_PRODUCT_SCENE,
    AVL_PRODUCT_WLHUASHU, AVL_PRODUCT_YXHUASHU, AVL_SCENE_QRHUASHU,
    AVL_SCENE_RANK, AVL_TAGID_TAGNAME,
    OMIT_SECTIONS_ON_EMPTY_INTERSECTION,
)

_failures = []


def check(label, condition, detail=""):
    ok = bool(condition)
    print(f'  [{"PASS" if ok else "FAIL"}] {label}' +
          (f" → {detail}" if detail else ""))
    if not ok:
        _failures.append(label)


def make_stub(user_scene, *, marketing="营销话术A",
              retain=("价格贵", "挽留话术A")):
    """7 表关联的内存桩；记录 query_in 调用以确认跳过 F09627 / F09630。"""
    calls = []

    async def query_many(avl, *, where, limit=None):
        if avl == AVL_PRODUCT_BUSINESS:
            return [{"business_name": "【交集空套餐】交集空摘要",
                     "business_type": "BT"}]
        if avl == AVL_PRODUCT_SCENE:
            return [{"scene": "超套"}]
        if avl == AVL_CONF_USER_SCENE:
            return [{"scene": user_scene, "reason": "痛点X"}]
        if avl == AVL_PRODUCT_YXHUASHU:
            return [{"yx_huashu": marketing}] if marketing else []
        if avl == AVL_PRODUCT_WLHUASHU:
            return [{"reject_reason": retain[0], "wl_huashu": retain[1]}] \
                if retain else []
        if avl == AVL_TAGID_TAGNAME:
            return [{"tag_name": "客运个性化运营标签34", "tag_id": "TAG34"}]
        return []

    async def query_in(avl, column, values, *, limit=None):
        calls.append(avl)
        if avl == AVL_SCENE_RANK:
            return [{"scene": "超套", "rn": 1}]
        if avl == AVL_SCENE_QRHUASHU:
            return [{"scene": s, "qr_huashu": "切入话术原文"} for s in values]
        return []

    return query_many, query_in, calls


def run(user_scene, *, labels=None, marketing="营销话术A",
        retain=("价格贵", "挽留话术A")):
    qm, qi, calls = make_stub(user_scene, marketing=marketing, retain=retain)
    with patch.object(dq.reader, "query_many", qm), \
         patch.object(dq.reader, "query_in", qi):
        record = asyncio.run(dq.build_diagnosis_record(
            "P", "T", custom_label_info=labels))
    return record, calls


def main():
    print("=== 1. 场景交集为空 ===")
    rec, calls = run("完全不相关场景")
    check("仍返回诊断 record（不再返回 None）", rec is not None)
    check("omit_sections 标记取消两段",
          rec["omit_sections"] == list(OMIT_SECTIONS_ON_EMPTY_INTERSECTION),
          str(rec["omit_sections"]))
    check("无匹配场景 / 痛点 / 切入话术 / top_scene",
          rec["matched_scenes"] == [] and rec["pain_points"] == [] and
          rec["entry_script"] == "" and rec["top_scene"] is None)
    check("跳过 F09627 / F09630（不误判 db_empty）",
          AVL_SCENE_RANK not in calls and AVL_SCENE_QRHUASHU not in calls,
          str(calls))

    script = ProductInfoByDiagnosis("P", rec).output_script
    expected = (
        '<span style="color:red;"><strong>【资费摘要】</strong>交集空摘要</span>'
        '<br><strong><span style="color:blue;">【营销话术】</span></strong>营销话术A'
        '<br><strong><span style="color:blue;">【挽留话术】</span></strong>'
        '<strong>价格贵：</strong>挽留话术A'
    )
    check("输出逐字符 = 三段（痛点 / 切入整段消失）", script == expected,
          script)
    check("不含【痛点诊断】【切入话术】标题",
          "【痛点诊断】" not in script and "【切入话术】" not in script)
    check("不是「输出内容为空」：全文无「无」占位", "无" not in script)
    check("其余三段标题与真实内容都在",
          all(f"【{s}】" in script for s in
              ("资费摘要", "营销话术", "挽留话术")) and
          "交集空摘要" in script and "营销话术A" in script and
          "挽留话术A" in script)
    check("段间只有 2 个 <br>（被取消段不留空位）", script.count("<br>") == 2)

    print("=== 2. 交集为空时其余段的标签替换照常 ===")
    rec2, _ = run("完全不相关场景",
                  marketing="超出后#客运个性化运营标签34&收费较高",
                  labels={"TAG34": ("标签34", "38元")})
    tagged = ProductInfoByDiagnosis("P", rec2).output_script
    check("营销话术里的 #标签名& 仍换成 ITEMVALUE",
          "超出后38元收费较高" in tagged and
          "#客运个性化运营标签34&" not in tagged, tagged[:160])

    print("=== 3. 回归：交集非空仍是固定五段 ===")
    rec3, calls3 = run("超套")
    check("正常 record 的 omit_sections 为空", rec3["omit_sections"] == [])
    s3 = ProductInfoByDiagnosis("P", rec3).output_script
    segments = ("痛点诊断", "切入话术", "资费摘要", "营销话术", "挽留话术")
    pos = [s3.index(f"【{x}】") for x in segments]
    check("五段标题齐全且顺序不变", pos == sorted(pos), str(pos))
    check("痛点 / 切入内容照常输出",
          "痛点X" in s3 and "切入话术原文" in s3)
    check("F09627 / F09630 仍被查询",
          AVL_SCENE_RANK in calls3 and AVL_SCENE_QRHUASHU in calls3,
          str(calls3))

    print("=== 4. 纯函数 omit 边界 ===")
    omitted = build_output_script(
        {"fee_summary": "X"}, omit=OMIT_SECTIONS_ON_EMPTY_INTERSECTION)
    check("omit 两段 → 连标题与「无」都不生成",
          omitted.count("<br>") == 2 and
          "【痛点诊断】" not in omitted and "【切入话术】" not in omitted)

    print("=== 结论 ===")
    if _failures:
        print(f"FAILED: {len(_failures)} 项 → {_failures}")
        return 1
    print("ALL PASS")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
