"""**新兜底**的纯逻辑：Excel 三表原始行 → 诊断格式的 record。

数据来源（由 ``services.dimensions.load_new_fallback()`` 一次只读取回）：

* ``NewFallbackProductionRow``：「最新生产数据」的 `产品名称` → 响应
  `productName`（原文）；按诊断同口径拆掉【】后 → 【资费摘要】；
  `营销话术` JSON → 【营销话术】；
* ``NewFallbackEntryRow``：「切入话术结果表」的 `判断条件` / `标签ID` /
  `切入话术` → 【切入话术】；
* ``NewFallbackRetainRow``：「拒绝挽留话术结果表」的 `拒绝原因` /
  `拒绝挽留话术` → 【挽留话术】的 `(拒绝原因, 话术)` 召回。

本模块零 I/O、零第三方依赖（只用标准库 + diagnosis 的占位符正则常量与
``split_fee_name``），不 import IOP、不查诊断 8 表；标签值由编排层按请求注入。

**输出格式直接复用诊断的 ``build_output_script(omit=(\"痛点诊断\",))``**：
四段顺序【切入话术 / 资费摘要 / 营销话术 / 挽留话术】，与诊断链路逐字符
同模板（标题标蓝、资费摘要整段标红、段间 `<br>`、挽留原因只加粗）。

**不适用即返回 ``None``**（由路由继续走旧兜底），判定在进模板之前完成：
三张表都要有该 `product_id`，且四段最终都能产出非空文本；`生成状态 !=
success`、缺少「无标签兜底」行也一律算缺失。诊断模板对空值填「无」，
若把判定放到拼装之后，就会输出四段带「无」的话术而不是回落旧兜底。
"""
from __future__ import annotations

import json
import re

from services.diagnosis.constants import TAG_PLACEHOLDER_RE
from services.diagnosis.logic import split_fee_name

# 切入话术结果表的两种话术类型。
NO_LABEL_FALLBACK_TYPE = "无标签兜底"
TAG_ENTRY_TYPE = "标签切入"

# 「判断条件」JSON 里 `表达式` 的形态：tags['标签ID'] <op> <右值>。
# 不用 eval：只认这一组固定结构，避免把维表内容当代码执行。
_COND_RE = re.compile(
    r"""^\s*tags\[\s*['"](?P<label>[^'"]+)['"]\s*\]\s*
    (?P<op>==|!=|>=|<=|>|<)\s*
    (?P<rhs>.+?)\s*$""", re.VERBOSE)

_OPS = frozenset({"==", "!=", ">=", "<=", ">", "<"})


def _warn(msg):
    print(f"WARNING:: {msg}", flush=True)


# ---------------------------------------------------------------------------
# ① IOP 标签值
# ---------------------------------------------------------------------------
def item_value(custom_label_info, label_id):
    """取某个 ITEMCODE 的 ITEMVALUE；异常形状 / 缺失一律返回 ``None``。

    兼容 ``{ITEMCODE: [ITEMNAME, ITEMVALUE]}``、``{ITEMCODE: {"ITEMVALUE": ...}}``
    与 tuple 形态，与诊断链路 ``diagnosis/query.py::_load_tag_values`` 同口径。
    """
    labels = custom_label_info or {}
    item = labels.get(label_id)
    if item is None:
        item = labels.get(str(label_id))
    if isinstance(item, dict):
        return item.get("ITEMVALUE")
    if isinstance(item, (list, tuple)) and len(item) >= 2:
        return item[1]
    return None


def _parse_rhs(text):
    """右值：带引号的字符串 / 数字 / 兜底按原文字符串。"""
    text = str(text).strip()
    if len(text) >= 2 and text[0] == text[-1] and text[0] in ("'", '"'):
        return text[1:-1]
    try:
        return float(text) if any(ch in text for ch in ".eE") else int(text)
    except (TypeError, ValueError):
        return text


def parse_conditions(raw):
    """「判断条件」JSON 数组 → ``[(标签ID, 运算符, 右值), ...]``。"""
    if not raw:
        return []
    try:
        items = json.loads(str(raw))
    except (TypeError, ValueError):
        _warn(f"新兜底判断条件不是合法 JSON: {str(raw)[:80]}")
        return []
    if isinstance(items, dict):
        items = [items]
    if not isinstance(items, list):
        return []
    out = []
    for item in items:
        expr = item.get("表达式") if isinstance(item, dict) else None
        if not expr:
            continue
        m = _COND_RE.match(str(expr))
        if m is None:
            _warn(f"新兜底判断条件表达式不支持: {str(expr)[:80]}")
            continue
        out.append((m.group("label").strip(), m.group("op"),
                    _parse_rhs(m.group("rhs"))))
    return out


def _compare(left, op, right):
    if op == ">":
        return left > right
    if op == "<":
        return left < right
    if op == ">=":
        return left >= right
    if op == "<=":
        return left <= right
    if op == "==":
        return left == right
    if op == "!=":
        return left != right
    return False


def evaluate_condition(label_id, op, rhs, custom_label_info):
    """求一个条件；标签值缺失 / 类型不可比一律 ``False``。"""
    if op not in _OPS:
        return False
    value = item_value(custom_label_info, label_id)
    if value is None or str(value) == "":
        return False
    if isinstance(rhs, (int, float)) and not isinstance(rhs, bool):
        try:
            return _compare(float(value), op, float(rhs))
        except (TypeError, ValueError):
            return False
    text = str(value)
    if op in ("==", "!="):
        return _compare(text, op, str(rhs))
    # 数值型比较但右值是原文字符串：两侧都转 float 再比。
    try:
        return _compare(float(text), op, float(rhs))
    except (TypeError, ValueError):
        return False


def row_matches(row, custom_label_info):
    """一行标签切入是否满足全部 `表达式`（数组内 AND）。"""
    conds = parse_conditions(getattr(row, "condition_json", ""))
    if not conds:
        return False
    return all(evaluate_condition(label, op, rhs, custom_label_info)
               for label, op, rhs in conds)


def has_no_label_fallback(entry_rows):
    """是否存在「无标签兜底」行；缺少该行即视为新兜底数据不全。"""
    return any(str(getattr(r, "script_type", "") or "").strip()
               == NO_LABEL_FALLBACK_TYPE for r in (entry_rows or ()))


def select_entry_script(entry_rows, custom_label_info):
    """**按表顺序取第一条命中**的标签切入话术；全不命中用「无标签兜底」行。

    ``entry_rows`` 已由读取层按 ``row_no`` 升序排好（= 原表顺序）。
    """
    rows = list(entry_rows or ())
    for row in rows:
        if str(getattr(row, "script_type", "") or "").strip() == NO_LABEL_FALLBACK_TYPE:
            continue
        if not str(getattr(row, "condition_json", "") or "").strip():
            continue
        if row_matches(row, custom_label_info):
            return str(getattr(row, "entry_script", "") or "").strip()
    for row in rows:
        if str(getattr(row, "script_type", "") or "").strip() == NO_LABEL_FALLBACK_TYPE:
            return str(getattr(row, "entry_script", "") or "").strip()
    return ""


# ---------------------------------------------------------------------------
# ② 营销话术 JSON
# ---------------------------------------------------------------------------
def build_marketing_script(production, custom_label_info):
    """【营销话术】文本；不适用返回 ``""``（外层据此回落旧兜底）。

    解析 `营销话术` JSON，读 `个性化主版本话术` / `通用兜底版本话术`：
    把个性化段里每个 ``#标签ID&`` 换成对应标签值并保留原文单位；**任一
    标签值缺失时整段改用通用兜底版本**。`生成状态 != success` 视为缺失。
    占位符语法复用诊断的 ``TAG_PLACEHOLDER_RE``（两者同为 ``#…&``）。
    """
    if production is None:
        return ""
    try:
        data = json.loads(str(getattr(production, "marketing_script_json", "") or ""))
    except (TypeError, ValueError):
        _warn("新兜底营销话术 JSON 解析失败")
        return ""
    if not isinstance(data, dict):
        return ""
    if str(data.get("生成状态") or "").strip() != "success":
        return ""
    personal = str(data.get("个性化主版本话术") or "").strip()
    generic = str(data.get("通用兜底版本话术") or "").strip()
    if not personal:
        return generic

    names = TAG_PLACEHOLDER_RE.findall(personal)
    if not names:
        return personal
    values = {}
    for name in names:
        value = item_value(custom_label_info, name.strip())
        if value is None or str(value) == "":
            return generic
        values[name.strip()] = str(value)
    return TAG_PLACEHOLDER_RE.sub(
        lambda m: values.get(m.group(1).strip(), m.group(0)), personal)


def build_retain_pairs(retain_rows):
    """【挽留话术】召回：``(拒绝原因, 拒绝挽留话术)``，过滤掉任一列为空的行。

    ``拒绝原因`` 非空是硬要求：诊断模板会输出 ``<strong>原因：</strong>``
    前缀，缺原因会变成「无：」。随机选一条由诊断模板的 ``pick_retain_pair()``
    完成（需求：召回多行时随机选取一行输出，无需匹配客户原话）。
    """
    out = []
    for row in retain_rows or ():
        reason = str(getattr(row, "reject_reason", "") or "").strip()
        huashu = str(getattr(row, "retain_script", "") or "").strip()
        if reason and huashu:
            out.append((reason, huashu))
    return out


# ---------------------------------------------------------------------------
# ③ 唯一抽取点 + 完整性判定
# ---------------------------------------------------------------------------
def extract_new_fallback_fields(product_id, data, custom_label_info=None):
    """三表原始行 → 诊断格式 record；数据不全返回 ``None`` 让路由走旧兜底。

    缺失判定：三张表都要有该 `product_id`、必须有「无标签兜底」行、
    四段（切入 / 资费摘要 / 营销 / 挽留）最终都能产出非空文本；其中
    【资费摘要】按诊断同口径拆掉【】后再判定，拆完为空即算缺失。
    """
    if data is None:
        return None
    production = getattr(data, "production", None)
    entry_rows = getattr(data, "entry", ()) or ()
    retain_rows = getattr(data, "retain", ()) or ()
    # 三张表都有该 pid
    if production is None or not entry_rows or not retain_rows:
        return None
    # 缺少「无标签兜底」行算缺失
    if not has_no_label_fallback(entry_rows):
        return None

    labels = custom_label_info or {}
    product_name = str(getattr(production, "product_name", "") or "").strip()
    # 与诊断 ``F09629.BUSINESS_NAME`` 同口径：按【】/[] 拆出资费名称 / 资费摘要，
    # 资费名称只用于拆分、不输出；productName 仍用「产品名称」原文。
    # 拆后摘要为空（如产品名称只有「【xxx】」）会在下面判为缺失、回落旧兜底。
    _, fee_summary = split_fee_name(product_name)
    entry_script = select_entry_script(entry_rows, labels)
    marketing = build_marketing_script(production, labels)
    retain_pairs = build_retain_pairs(retain_rows)
    # 各段最终能产出非空文本（诊断模板对空值填「无」，判定必须在拼装之前）
    if not (fee_summary and entry_script and marketing and retain_pairs):
        return None

    return {
        "product_id": product_id,
        # productName 取「最新生产数据」的「产品名称」原文
        "business_name": product_name,
        "fee_summary": fee_summary,
        "entry_script": entry_script,
        "marketing_scripts": [marketing],
        "retain_pairs": retain_pairs,
        # 新兜底固定四段：与诊断唯一的结构差异就是不出【痛点诊断】
        "omit_sections": ("痛点诊断",),
    }


__all__ = [
    "NO_LABEL_FALLBACK_TYPE", "TAG_ENTRY_TYPE",
    "item_value", "parse_conditions", "evaluate_condition", "row_matches",
    "has_no_label_fallback", "select_entry_script",
    "build_marketing_script", "build_retain_pairs",
    "extract_new_fallback_fields",
]
