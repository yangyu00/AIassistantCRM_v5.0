"""诊断业务对象：把结构化 record 拼成 ``output_script``（默认五段）。

场景交集为空时 record 带 ``omit_sections``，对应两段整段不出现（不是填「无」），
其余段照常输出；正常链路 ``omit_sections`` 为空，仍是固定五段。
"""
from __future__ import annotations

from services.product_info_raw import ProductInfoBase

from .logic import build_output_script


class ProductInfoByDiagnosis(ProductInfoBase):
    """命中诊断 8 表后由工厂创建。"""

    def __init__(self, product_id, record=None):
        super().__init__(product_id, product_name="")
        self.record = record or {}
        self.product_name = self.record.get("business_name") or ""
        self.output_script = build_output_script(
            self.record, omit=self.record.get("omit_sections") or ())

    def _extra_str_lines(self):
        r = self.record
        return [
            f'business_type: {r.get("business_type")}',
            f'matched_scenes: {r.get("matched_scenes")}',
            f'top_scene: {r.get("top_scene")} ({r.get("top_scene_source")})',
            f'pain_points: {r.get("pain_points")}',
            f'omit_sections: {r.get("omit_sections")}',
            f'marketing_scripts: {r.get("marketing_scripts")}',
            f'retain_pairs: {r.get("retain_pairs")}',
        ]


__all__ = ["ProductInfoByDiagnosis"]
