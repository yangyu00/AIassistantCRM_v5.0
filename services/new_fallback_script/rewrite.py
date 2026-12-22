"""**新兜底**业务对象：按诊断同款四段格式输出话术。

插入在「诊断」与「旧兜底（卖点维表话术）」之间；输出直接调用诊断的
``build_output_script(omit=(\"痛点诊断\",))``，保证模板逐字符一致。
"""
from __future__ import annotations

from services.diagnosis.logic import build_output_script
from services.product_info_raw import ProductInfoBase

from .logic import extract_new_fallback_fields


class ProductInfoByNewFallback(ProductInfoBase):
    """命中新兜底三表后由工厂创建（``code: "0"``）。"""

    def __init__(self, product_id, record=None):
        super().__init__(product_id, product_name="")
        self.record = record or {}
        self.product_name = self.record.get("business_name") or ""
        self.output_script = build_output_script(
            self.record, omit=self.record.get("omit_sections") or ())

    def _extra_str_lines(self):
        r = self.record
        return [
            f'fee_summary: {r.get("fee_summary")}',
            f'entry_script: {r.get("entry_script")}',
            f'marketing_scripts: {r.get("marketing_scripts")}',
            f'retain_pairs: {r.get("retain_pairs")}',
            f'omit_sections: {r.get("omit_sections")}',
        ]


def build_new_fallback_object(product_id, new_fallback_data,
                              custom_label_info=None):
    """新兜底三表原始行 + IOP 返回 → 业务对象；数据不全返回 ``None``。

    ``None`` 只表示本层不适用，由 ``routing`` 继续降级到**旧兜底**
    （``selling_point_script``），再不行才是 ``ProductInfoRaw``。
    """
    data = (new_fallback_data or {}).get(product_id)
    record = extract_new_fallback_fields(
        product_id, data, custom_label_info)
    if record is None:
        return None
    return ProductInfoByNewFallback(product_id, record)


__all__ = ["ProductInfoByNewFallback", "build_new_fallback_object"]
