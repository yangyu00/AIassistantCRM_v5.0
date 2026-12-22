"""**新兜底**：诊断与「旧兜底（卖点维表话术）」之间新增的一层兜底。

数据源是 ``product_info_and_scripts.xlsx`` 的三张工作表，输出复用诊断的
四段模板（不出【痛点诊断】）。取数口径见 ``logic.py``，对象在 ``rewrite.py``。
"""
from __future__ import annotations

from .logic import (
    NO_LABEL_FALLBACK_TYPE, TAG_ENTRY_TYPE, build_marketing_script,
    build_retain_pairs, evaluate_condition, extract_new_fallback_fields,
    has_no_label_fallback, item_value, parse_conditions, row_matches,
    select_entry_script,
)
from .rewrite import ProductInfoByNewFallback, build_new_fallback_object

__all__ = [
    "ProductInfoByNewFallback", "build_new_fallback_object",
    "NO_LABEL_FALLBACK_TYPE", "TAG_ENTRY_TYPE", "item_value",
    "parse_conditions", "evaluate_condition", "row_matches",
    "has_no_label_fallback", "select_entry_script",
    "build_marketing_script", "build_retain_pairs",
    "extract_new_fallback_fields",
]
