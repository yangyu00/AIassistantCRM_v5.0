"""分业务调用量的统计口径：业务 key 常量与合法性校验。

本模块只有标准库、零 I/O、零第三方依赖；``import call_stat`` 不会因它产生副作用。

``BUSINESS_KEYS`` 与 ``services/routing.py::BUSINESS_KEY_BY_TYPE`` 是同一套口径的
两份声明（路由侧决定「对象属于哪类业务」，统计侧决定「查询返回哪些列」），
改动时必须同步，见 ``call_stat/Readme.md`` 第 1 节。新增「新兜底」后由 5 个
key 扩到 6 个；`call_business_sum` 以 `(date, business)` 为键，无需改表结构。
"""
from __future__ import annotations

import re

# 六类路由（五类业务 + 兜底）的固定统计口径，顺序即 byBusiness / CSV 的列顺序。
BUSINESS_KEYS = (
    "opportunity_recall",   # 商机回捞：F09554 / F09555 / F09556
    "loss_control",         # 控损：F09591
    "diagnosis",            # 诊断：8 表（7 表关联 + F09635 标签反查）
    "new_fallback",         # 新兜底：product_info_and_scripts.xlsx 三表
    "selling_point",        # 旧兜底（卖点维表话术）：dimensions.db 的 selling_points 一行
    "raw",                  # 兜底 ProductInfoRaw，响应 code: "2"
)

_KEY_RE = re.compile(r"^[a-z0-9_]{1,32}$")


def is_valid_business_key(value) -> bool:
    """统计侧只接受小写字母 / 数字 / 下划线，避免脏 key 写进库。"""
    return isinstance(value, str) and bool(_KEY_RE.fullmatch(value))


def normalize_business_key(value):
    """合法返回原值；非法返回 ``None``。"""
    return value if is_valid_business_key(value) else None


__all__ = ["BUSINESS_KEYS", "is_valid_business_key", "normalize_business_key"]
