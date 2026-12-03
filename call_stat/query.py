"""查询参数校验与响应组装：纯函数（除取数外），供 web / CLI 共用一处口径。"""
from __future__ import annotations

import calendar
import datetime
import re

from .business import BUSINESS_KEYS, is_valid_business_key
from .counter import (
    get_business_counts, get_call_count, get_month_business_counts,
    get_month_counts,
)

_DATE_RE = re.compile(r"\d{4}-\d{2}-\d{2}")
_MONTH_RE = re.compile(r"\d{4}-\d{2}")


def is_valid_date(value) -> bool:
    if not isinstance(value, str) or not _DATE_RE.fullmatch(value):
        return False
    try:
        datetime.datetime.strptime(value, "%Y-%m-%d")
        return True
    except ValueError:
        return False


def is_valid_month(value) -> bool:
    if not isinstance(value, str) or not _MONTH_RE.fullmatch(value):
        return False
    return 1 <= int(value[5:7]) <= 12


def validate_params(date, month, business=None):
    """返回 ``(ok, res_desc)``：date / month 必须且只能提供一个。

    ``business`` 是可选的附加筛选：不传表示返回全部业务，传了表示只看该业务。
    只做字符合法性校验（SQL 全参数化），未来新增业务 key 无需改这里。
    """
    if (date is None) == (month is None):
        return False, "请且仅提供一个参数：date(YYYY-MM-DD) 或 month(YYYY-MM)"
    if date is not None and not is_valid_date(date):
        return False, "date 格式不正确，应为 YYYY-MM-DD，如 2026-11-16"
    if month is not None and not is_valid_month(month):
        return False, "month 格式不正确，应为 YYYY-MM，如 2026-11"
    if business is not None and not is_valid_business_key(business):
        return False, ("business 参数不正确，只允许小写字母/数字/下划线；"
                       "已知业务: " + "/".join(BUSINESS_KEYS))
    return True, ""


def error_response(desc: str) -> dict:
    return {"res_code": 1, "res_desc": desc, "result": ""}


def date_result(date: str, business=None) -> dict:
    """单日：不筛选时保留原 ``callCount`` 并追加 ``byBusiness``；筛选时只给该业务量。"""
    counts = get_business_counts(date)
    if business is not None:
        return {"date": date, "business": business,
                "callCount": counts.get(business, 0)}
    return {"date": date, "callCount": get_call_count(date),
            "byBusiness": counts}


def month_result(month: str, business=None) -> dict:
    """整月：不筛选时每天追加 ``byBusiness``；筛选时每天 ``callCount`` 只给该业务量。"""
    rows = get_month_counts(month)
    by_day = dict(get_month_business_counts(month))
    if business is not None:
        return {"month": month, "business": business,
                "days": [{"date": d, "callCount": by_day[d].get(business, 0)}
                         for d, _ in rows]}
    return {"month": month,
            "days": [{"date": d, "callCount": c, "byBusiness": by_day[d]}
                     for d, c in rows]}


def month_day_count(month: str) -> int:
    return calendar.monthrange(int(month[:4]), int(month[5:7]))[1]
