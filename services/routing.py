"""在线话术业务路由：``product_id`` → 数据源 → 产品对象。"""
from __future__ import annotations

from services import reader
from services.diagnosis import ProductInfoByDiagnosis, build_diagnosis_record
from services.loss_control import ProductInfoByLossControl
from services.new_fallback_script import (
    ProductInfoByNewFallback, build_new_fallback_object,
)
from services.opportunity_recall import ProductInfoByOpportunityRecall
from services.product_info_raw import ProductInfoRaw
from services.selling_point_script import (
    ProductInfoBySellingPoint, build_selling_point_object,
)

OPPORTUNITY_RECALL_AVLS = {
    "202608041615335173": "F09554",  # 号卡业务
    "202608041615335172": "F09555",  # 套餐业务
    "202608041615335174": "F09556",  # 宽带业务
}
LOSS_CONTROL_AVLS = {
    "202609180955095402": "F09591",  # 控损
}
OPPORTUNITY_RECALL_PRODUCT_IDS = frozenset(OPPORTUNITY_RECALL_AVLS)
LOSS_CONTROL_PRODUCT_IDS = frozenset(LOSS_CONTROL_AVLS)


def need_labels(product_id):
    """该 ``product_id`` 是否需要查 IOP 标签。

    商机回捞用标签拼【辅助画像】；诊断链路用标签把三类话术里的
    ``#标签名&`` 换成 IOP 的 ITEMVALUE；新兜底用标签求「判断条件」并替换
    营销话术里的 ``#标签ID&``；卖点话术模块同样要用 IOP 返回拼
    【辅助画像】并决定命中哪组切入 / 挽留话术。诊断由 F09629 动态命中、没有
    静态 ID 白名单，因此除控损外一律返回 True；标签由 main.py 的请求级提供者
    保证整请求最多查 1 次 IOP，不会跨请求共享。
    """
    return product_id not in LOSS_CONTROL_PRODUCT_IDS


# 五类业务对象返回 code "0"，ProductInfoRaw 兜底返回 code "2"。
# 按类型判定，不靠 product_name 是否为空。
BUSINESS_OBJECT_TYPES = (
    ProductInfoByOpportunityRecall,
    ProductInfoByLossControl,
    ProductInfoByDiagnosis,
    ProductInfoByNewFallback,
    ProductInfoBySellingPoint,
)

# 分业务调用量的业务 key：与 call_stat/business.py::BUSINESS_KEYS 是同一套口径的
# 两份声明（路由侧定归属、统计侧定列），改动必须同步。顺序与六类路由一致。
BUSINESS_KEY_BY_TYPE = (
    (ProductInfoByOpportunityRecall, "opportunity_recall"),
    (ProductInfoByLossControl, "loss_control"),
    (ProductInfoByDiagnosis, "diagnosis"),
    (ProductInfoByNewFallback, "new_fallback"),
    (ProductInfoBySellingPoint, "selling_point"),
)


def business_key_of(product_obj):
    """按产品对象类型返回统计用的业务 key；兜底 / 未知对象一律 ``raw``。

    与 ``main.py`` 判定 ``code`` 用的是同一组 isinstance，不会出现
    「code=0 但记到 raw」的错位。
    """
    for cls, key in BUSINESS_KEY_BY_TYPE:
        if isinstance(product_obj, cls):
            return key
    return "raw"


async def build_product_object(product_id, telnum, *, custom_label_info,
                               selling_points, label_name_mapping=None,
                               new_fallback=None):
    """按「五类业务 + 兜底」顺序构造一个产品对象。

    诊断未命中时先问**新兜底**（Excel 三表、诊断同款四段格式）；新兜底数据
    不全才继续**旧兜底**（卖点维表话术），最后才是 ``ProductInfoRaw``。
    """
    # 1. 商机回捞（3 个 ID）：单条记录，即使库里无记录也按空记录出四段话术；
    #    唯一持有辅助画像组件
    if product_id in OPPORTUNITY_RECALL_PRODUCT_IDS:
        avl = OPPORTUNITY_RECALL_AVLS[product_id]
        record = await reader.query(avl, telnum)
        return ProductInfoByOpportunityRecall(
            product_id, custom_label_info, selling_points, record)

    # 2. 控损：命中即返回，无记录按空记录出话术
    if product_id in LOSS_CONTROL_PRODUCT_IDS:
        avl = LOSS_CONTROL_AVLS[product_id]
        record = await reader.query(avl, telnum)
        return ProductInfoByLossControl(product_id, record)

    # 3. 诊断：只认自己的 8 张表（7 表关联 + F09635 标签反查）。
    #    任一环节为空返回 None，不碰任何维表；由下面的层级依次接手。
    diagnosis_record = await build_diagnosis_record(
        product_id, telnum, custom_label_info=custom_label_info)
    if diagnosis_record:
        return ProductInfoByDiagnosis(product_id, diagnosis_record)

    # 4. 新兜底（诊断与旧兜底之间新增的一层）：用 product_info_and_scripts.xlsx
    #    三张表的行 + 请求级 IOP 标签，按诊断格式输出四段（无【痛点诊断】）。
    #    三表无该 pid / 四段任一缺失 / 生成状态非 success / 缺「无标签兜底」行
    #    → 返回 None，继续走旧兜底。
    nf_obj = build_new_fallback_object(
        product_id, new_fallback, custom_label_info)
    if nf_obj is not None:
        return nf_obj

    # 5. 旧兜底：卖点维表话术，与前面各层平级的独立业务。消费维表行 +
    #    请求级 IOP 返回 + 标签显示名映射；不查诊断 8 表、不做 #标签名& 替换。
    sp_obj = build_selling_point_object(
        product_id, selling_points, custom_label_info, label_name_mapping)
    if sp_obj is not None:
        return sp_obj

    # 6. 兜底：只需 ID 与维表行映射（日志产品名）
    return ProductInfoRaw(product_id, selling_points)


__all__ = [
    "need_labels", "build_product_object", "BUSINESS_OBJECT_TYPES",
    "BUSINESS_KEY_BY_TYPE", "business_key_of",
    "OPPORTUNITY_RECALL_AVLS", "LOSS_CONTROL_AVLS",
    "OPPORTUNITY_RECALL_PRODUCT_IDS", "LOSS_CONTROL_PRODUCT_IDS",
]
