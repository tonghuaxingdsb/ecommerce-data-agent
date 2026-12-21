from __future__ import annotations

import re
from dataclasses import dataclass

from ecommerce_agent.dimension_filters import ENGLISH_GROUPS, english_filter_follow_up, english_follow_up_subject
from ecommerce_agent.language import detect_response_language
from ecommerce_agent.time_intelligence import campaign_match, is_time_only_question, time_scope_issue


@dataclass(frozen=True)
class CapabilityDecision:
    task_type: str
    capability: str
    supported: bool = True
    inherit_context: bool = True
    reason: str = ""
    forecast_horizon: str | None = None


CAPABILITY_REGISTRY = {
    "semantic_sql": {
        "task_types": ("descriptive_analysis", "comparative_analysis", "diagnostic_analysis"),
        "description": "指标、维度、筛选、时间与排名的通用只读 SQL 分析",
    },
    "inventory_forecast": {
        "task_types": ("inventory_planning",),
        "description": "按商品预测未来周/月/季度/年度或指定天数的销量并结合当前库存计算建议补货量",
    },
    "unsupported_business": {
        "task_types": ("unsupported_business",),
        "description": "当前数据或工具不支持的电商分析与操作请求，明确解释缺口",
    },
    "out_of_scope": {
        "task_types": ("out_of_scope",),
        "description": "电商数据分析范围外的请求，直接说明可用能力",
    },
}


_BUSINESS_TERMS = (
    "销售", "成交", "gmv", "营收", "订单", "销量", "件数", "客单价", "复购", "商品", "货品", "sku",
    "类目", "品类", "渠道", "地区", "区域", "大区", "华东", "华南", "华北", "华中", "西南", "西北", "东北",
    "会员", "用户", "客户", "库存", "备货", "补货", "采购", "退款", "退货", "留存", "流失", "物流",
    "竞品", "投放", "广告", "利润", "毛利", "转化", "卖得", "卖了", "流水", "营业额",
)
_FOLLOW_UP_TERMS = ("环比", "同比", "贡献", "拉动", "驱动", "拆解", "再看", "继续", "刚才", "该指标")
_NON_ANALYTIC_ACTIONS = ("写一首", "写首诗", "翻译", "写代码", "写一个python", "讲笑话", "做菜", "旅游路线")
_UNSUPPORTED_DATA_TERMS = (
    "转化率", "转化", "毛利", "利润", "roi", "roas", "广告投放", "投放", "退款率", "退货率",
    "留存率", "流失", "签收", "物流", "竞品", "曝光", "点击率", "访客", "独立访客", "页面浏览量", "获客成本",
)

_HEADCOUNT = r"的?(?:累计|全部)?总?人数"
CHINESE_TIER_GROUP = re.compile(r"(?:各个?|每个?|按)等级")
CHINESE_TIER_HEADCOUNT = re.compile(
    rf"(?:会员等级|vip等级|{CHINESE_TIER_GROUP.pattern})(?:看|统计)?(?:新增|注册|复购|用户|会员)?{_HEADCOUNT}"
)
CHINESE_REGISTRATION_HEADCOUNT = re.compile(rf"(?:新增|注册){_HEADCOUNT}")
CHINESE_USER_COUNT = re.compile(
    rf"(?:用户|会员)(?:数(?!据)|量|{_HEADCOUNT}|总数|总量)|多少[个名位]?(?:用户|会员(?!等级))"
    rf"|{CHINESE_TIER_HEADCOUNT.pattern}|{CHINESE_REGISTRATION_HEADCOUNT.pattern}"
)

ENGLISH_METRIC = re.compile(
    r"\b(?:"
    r"(?P<repurchase_rate>repurchase(?:\s+rates?)?)|"
    r"(?P<avg_order_value>aov|(?:avg|average)\s+order\s+value)|"
    r"(?P<units>units?(?:\s+sold)?)|"
    r"(?P<refunded_orders>refunded\s+orders?)|"
    r"(?P<orders>number\s+of\s+orders|orders|order\s+(?:count|volume))|"
    r"(?P<registered_users>(?:new|registered)\s+(?:(?:users?|customers?|members?)(?:\s+count)?|membership\s+count))|"
    r"(?P<users>(?:user|customer|member|membership)\s+count|users|customers|members)|"
    r"(?P<gmv>gmv|revenue|sales|gross\s+merchandise\s+value)"
    r")\b",
    re.IGNORECASE | re.ASCII,
)
_ENGLISH_BUSINESS_TERMS = re.compile(
    r"\b(?:products?|skus?|categor(?:y|ies)|channels?|regions?|member(?:s|ship)?|inventory)\b",
    re.IGNORECASE | re.ASCII,
)
_ENGLISH_NON_ANALYTIC_ACTIONS = re.compile(
    r"\b(?:write|generate|compose|create)\s+(?:(?:me|us)\s+)?"
    r"(?:(?:a|an|the|some)\s+)?(?:poems?|stories|story|jokes?|code)\b",
)
_ENGLISH_SENSITIVE_ACTIONS = re.compile(
    r"\b(?:drop|delete|update|insert|modify|remove)\s+(?:all\s+|the\s+)?"
    r"(?:from|into|tables?|orders?|users?|customers?|members?|membership|products?|inventory)\b"
    r"|\b(?:export|show|list|provide)\b.*\b(?:phone numbers?|e-?mails?|passwords?)\b",
)
_ENGLISH_UNSUPPORTED_DATA_TERMS = re.compile(
    r"\b(?:refund rates?|return rates?|retention rates?|churn(?: rates?)?|advertising|roi|roas|net sales"
    r"|(?:active|inactive|paying|paid|returning) (?:users?|customers?|members?|membership))\b",
)
_INVENTORY_REPLENISHMENT = re.compile(
    r"补(?:充)?(?:多少件?|几件)库存|库存(?:应该|应|要|需要|需|还要|还需)?补(?:充)?(?:多少|几件)"
)


def english_metric_or_group_follow_up(question: str) -> tuple[str, str] | None:
    """Recognize a continuation that changes just one analytical slot."""
    subject = english_follow_up_subject(question)
    if not subject:
        return None
    if (match := ENGLISH_METRIC.fullmatch(subject)) and match.lastgroup:
        return "metric", match.lastgroup
    if group := ENGLISH_GROUPS.get(subject.removeprefix("by ")):
        return "dimension", group
    return None


def match_capability(question: str, *, has_query_context: bool = False) -> CapabilityDecision:
    """Map an open-ended request to a registered executable capability.

    This is deliberately a coarse task/capability match rather than a catalogue
    of user utterances.  The semantic layer still resolves metrics, dimensions,
    filters and time slots for ordinary analysis requests.
    """

    words = " ".join(question.lower().split())
    text = words.replace(" ", "")
    english = detect_response_language(question) == "en"
    scope_reason = (
        "I can analyze ecommerce sales, orders, products, channels, regions, and membership, and help plan inventory."
        if english
        else "我只处理电商订单、商品、渠道、地区、会员指标分析和商品库存规划；可以改问近 30 天销售额或商品销量。"
    )
    non_analytic = (
        _ENGLISH_NON_ANALYTIC_ACTIONS.search(words)
        or any(token in text for token in _NON_ANALYTIC_ACTIONS)
        or re.search(r"(?:写|生成|创作).{0,12}(?:诗|文案|故事|文章|介绍)", text)
    )
    user_count = CHINESE_USER_COUNT.search(text)
    in_scope = (
        ENGLISH_METRIC.search(words)
        or _ENGLISH_BUSINESS_TERMS.search(words)
        or user_count
        or any(token in text for token in (*_BUSINESS_TERMS, *_FOLLOW_UP_TERMS))
    )
    if non_analytic:
        return CapabilityDecision(
            task_type="out_of_scope", capability="out_of_scope", supported=False, inherit_context=False,
            reason=scope_reason,
        )
    if (
        _ENGLISH_SENSITIVE_ACTIONS.search(words)
        or re.search(r"(?:导出|显示|列出|提供).*(?:手机号|手机号码|邮箱|身份证|密码)", text)
        or re.search(r"(?:删除|修改|更新|写入|清空|drop|delete|update|insert).*(?:订单|用户|商品|库存|table|from)", text)
    ):
        return CapabilityDecision(
            task_type="unsupported_business", capability="unsupported_business", supported=False, inherit_context=False,
            reason=(
                "I only provide aggregate analysis. Personal contact details and data changes are outside this capability."
                if english else "当前 agent 只做汇总分析，不提供个人联系方式或执行数据写入、删除操作。"
            ),
        )
    filter_follow_up = english_filter_follow_up(question) is not None
    if filter_follow_up and has_query_context:
        return CapabilityDecision(task_type="descriptive_analysis", capability="semantic_sql")

    conversion = "转化" in text or re.search(r"\bconversion\s+rates?\b", words)
    profit = "毛利" in text or "利润" in text or re.search(r"\b(?:profits?|gross margins?)\b", words)
    unsupported_user_count = (
        user_count
        and "复购" not in text
        and re.search(r"活跃|付费|支付|下单|购买|消费|回流|退款|退货", text)
    )
    if conversion or profit or unsupported_user_count or _ENGLISH_UNSUPPORTED_DATA_TERMS.search(words) or any(
        token in text for token in _UNSUPPORTED_DATA_TERMS
    ):
        if conversion:
            reason = (
                "Conversion rate requires visit, impression, or click data. You can supply funnel data or ask about sales or orders."
                if english else "当前数据只有订单，没有曝光、访问或点击数据，无法计算转化率；请补充漏斗数据或改问销售额、订单量。"
            )
        elif profit:
            reason = (
                "Calculating profit or gross margin requires cost data. You can supply costs or ask about sales."
                if english else "当前数据没有成本字段，无法计算利润或毛利率；请补充成本数据或改问销售额。"
            )
        else:
            reason = (
                "Please supply the data and metric definition needed for this analysis."
                if english else "当前数据或指标层缺少该问题所需的字段和口径，无法给出可信结果；请补充相应数据与指标定义。"
            )
        return CapabilityDecision(
            task_type="unsupported_business", capability="unsupported_business", supported=False, inherit_context=False,
            reason=reason,
        )
    analysis_follow_up = english_metric_or_group_follow_up(question) is not None
    if analysis_follow_up and not has_query_context:
        return CapabilityDecision(
            task_type="out_of_scope", capability="out_of_scope", supported=False, inherit_context=False,
            reason="Please include the metric and scope in a full question to start an analysis.",
        )
    time_only = is_time_only_question(question)
    context_in_scope = has_query_context and (time_only or analysis_follow_up)
    missing_quarter_year = time_only and time_scope_issue(question) == "quarter_year"
    if filter_follow_up or not (in_scope or context_in_scope or missing_quarter_year):
        return CapabilityDecision(
            task_type="out_of_scope", capability="out_of_scope", supported=False, inherit_context=False,
            reason=scope_reason,
        )
    forecast_horizon = detect_forecast_horizon(question)
    inventory_action = (
        any(token in text for token in ("备货", "补货", "采购量", "准备多少库存", "库存量", "库存规划"))
        or _INVENTORY_REPLENISHMENT.search(text)
    )
    future_signal = forecast_horizon is not None or any(token in text for token in ("预测", "预计", "预估", "趋势"))
    if inventory_action and future_signal:
        return CapabilityDecision(
            task_type="inventory_planning",
            capability="inventory_forecast",
            inherit_context=False,
            reason="检测到未来周期的商品备货/补货决策请求",
            forecast_horizon=forecast_horizon or "next_30_days",
        )

    event = campaign_match(question)
    named_future_campaign = (
        forecast_horizon == "next_calendar_year" and event is not None and event["relative_year"] == "明年"
    )
    forecast_signal = (
        (forecast_horizon is not None and not named_future_campaign)
        or any(token in text for token in ("预测", "预计", "预估"))
        or re.search(r"\b(?:forecast|predict)\b", words)
    )
    if forecast_signal:
        return CapabilityDecision(
            task_type="forecasting",
            capability="unsupported_forecast",
            supported=False,
            inherit_context=False,
            reason=(
                "The available forecasting tool covers product demand for inventory planning only."
                if english else "当前仅注册了按商品销量预测的库存规划能力；其他预测目标尚无可执行工具"
            ),
            forecast_horizon=forecast_horizon,
        )

    task_type = "diagnostic_analysis" if any(token in text for token in ("原因", "为什么", "贡献", "拉动", "驱动", "拆解")) else "descriptive_analysis"
    if any(token in text for token in ("同比", "环比", "对比", "相比", "变化", "增长")):
        task_type = "comparative_analysis"
    return CapabilityDecision(task_type=task_type, capability="semantic_sql")


def requires_fresh_context(question: str) -> bool:
    decision = match_capability(question)
    return not decision.inherit_context


def detect_forecast_horizon(question: str) -> str | None:
    text = question.lower().replace(" ", "")
    calendar_horizons = (
        ("next_calendar_week", ("下周", "下星期", "下个星期")),
        ("next_calendar_month", ("下个月", "下月")),
        ("next_calendar_quarter", ("下季度", "下个季度", "下一季度")),
        ("next_calendar_year", ("明年", "下一年", "下年度")),
    )
    for horizon, markers in calendar_horizons:
        if any(marker in text for marker in markers):
            return horizon

    rolling_patterns = (
        (r"(?:未来|接下来)(\d+)天", 1),
        (r"(?:未来|接下来)(\d+)周", 7),
        (r"(?:未来|接下来)(\d+)个月", 30),
    )
    for pattern, multiplier in rolling_patterns:
        matched = re.search(pattern, text)
        if matched:
            days = max(1, min(int(matched.group(1)) * multiplier, 366))
            return f"next_{days}_days"
    if "未来" in text or "接下来" in text:
        return "next_30_days"
    return None
