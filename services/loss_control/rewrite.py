"""控损话术对象：把 ``strategy_name`` 里的自定义标签转成 HTML。"""
from __future__ import annotations

import re

from services.product_info_raw import ProductInfoBase

_DOLLAR_TAG_RE = re.compile(r"<\$([^>]+)>")
_COLOR_TAG_RE = re.compile(r"<#([0-9A-Fa-f]{6})>")
_CLOSE_TAG_RE = re.compile(r"</>")
_COLOR_CODE_RE = re.compile(r"#([0-9A-Fa-f]{6})")

# 大模块标题：去掉 HTML 标签后以「一、」「二、」… 开头的一整行，
# 例如「一、客户诊断」「二、挽留策略」；不绑定具体模块名。
_MODULE_HEADING_RE = re.compile(r"^[一二三四五六七八九十]+、")
_HTML_TAG_RE = re.compile(r"<[^>]*>")


def _is_module_heading(line: str) -> bool:
    """判断一行是不是话术里的大模块标题。"""
    return bool(_MODULE_HEADING_RE.match(_HTML_TAG_RE.sub("", line).strip()))


def _ensure_module_blank_lines(html: str) -> str:
    """保证大模块之间存在空行；原文已有空行时不重复插入。

    写入侧续行解析会保留样例 AVL 里的模块空行；这里再做一层兜底，让历史
    库里被吃掉空行的旧数据（或外部直接传入的 strategy_name）在输出层同样
    满足「大的模块之间不能省略空行」。空行最终在出口转成 ``<br><br>``。
    """
    result = []
    for line in html.split("\n"):
        if result and _is_module_heading(line) and result[-1].strip():
            result.append("")
        result.append(line)
    return "\n".join(result)


def parse_custom_tags(text: str) -> str:
    """自定义标签 → HTML，纯函数、可单独单测。"""
    result, tag_stack = [], []
    i, length = 0, len(text)

    while i < length:
        dollar = _DOLLAR_TAG_RE.search(text, i)
        color = _COLOR_TAG_RE.search(text, i)
        close = _CLOSE_TAG_RE.search(text, i)

        pos_dollar = dollar.start() if dollar else length
        pos_color = color.start() if color else length
        pos_close = close.start() if close else length
        next_pos = min(pos_dollar, pos_color, pos_close)

        # 后面没有标签了，追加剩余文本并退出
        if next_pos == length:
            result.append(text[i:])
            break

        result.append(text[i:next_pos])

        if next_pos == pos_dollar:                       # <$...> 组合标签
            content = dollar.group(1)
            for flag, html in (("B", "<b>"), ("I", "<i>"), ("U", "<u>")):
                if flag in content:
                    result.append(html)
                    tag_stack.append(flag.lower())
            code = _COLOR_CODE_RE.search(content)
            if code:
                result.append(f'<span style="color: #{code.group(1)}">')
                tag_stack.append("span")
            i = dollar.end()
        elif next_pos == pos_color:                      # <#RRGGBB>
            result.append(f'<span style="color: #{color.group(1)}">')
            tag_stack.append("span")
            i = color.end()
        else:                                            # </>
            while tag_stack:
                tag = tag_stack.pop()
                result.append("</span>" if tag == "span" else f"</{tag}>")
            i = close.end()

    return "".join(result)


class ProductInfoByLossControl(ProductInfoBase):
    """控损业务话术对象：只消费 ``record['strategy_name']``。"""

    def __init__(self, product_id, record=None):
        super().__init__(product_id, product_name="控损业务专用")
        self.record = record
        self.output_script = self._build_output_script()

    def _build_output_script(self):
        raw = (self.record or {}).get("strategy_name", "")
        if not raw:
            # 业务库未就绪 / 查无记录：按空记录出话术，不落到诊断 / 卖点话术 / 兜底
            return "无历史话术记录"
        html = parse_custom_tags(raw).strip()
        return _ensure_module_blank_lines(html).replace("\n", "<br>")


__all__ = ["parse_custom_tags", "ProductInfoByLossControl"]
