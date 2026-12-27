from __future__ import annotations

import re
from dataclasses import asdict, dataclass, field, replace
from typing import Any, Iterable

from ecommerce_agent.capabilities import (
    CHINESE_REGISTRATION_HEADCOUNT,
    CHINESE_TIER_GROUP,
    CHINESE_USER_COUNT,
    english_metric_or_group_follow_up,
    match_capability,
)
from ecommerce_agent.dimension_filters import (
    DIMENSION_FILTER_COLUMNS,
    DIMENSION_FILTER_JOINS,
    DIMENSION_FILTER_LABELS,
    ENGLISH_GROUPS,
    ENGLISH_TOP_GROUP,
    MEMBERSHIP_LEVELS,
    dimension_filter_equalities,
    dimension_filter_sql,
    dimension_filter_value,
    english_filter_follow_up,
    extract_dimension_filters,
)
from ecommerce_agent.language import ENGLISH_METRIC, detect_response_language
from ecommerce_agent.time_intelligence import (
    SALES_COMPARISON_METRICS,
    build_period_predicates,
    build_sales_overview_sql,
    campaign_match,
    is_time_only_question,
    parse_time_intent,
    time_scope_issue,
)


SUPPORTED_METRICS = {
    "gmv": "销售额/GMV",
    "orders": "订单量",
    "refunded_orders": "退款订单数",
    "registered_users": "新增用户数",
    "users": "用户数",
    "units": "销量",
    "avg_order_value": "客单价",
    "repurchase_rate": "复购率",
}

SUPPORTED_DIMENSIONS = {
    "product": "商品",
    "category": "类目",
    "channel": "渠道",
    "area": "地区",
    "vip_level": "会员等级",
    "order_date": "日期",
    "order_month": "月份",
}

METRIC_RESULT_COLUMNS = {
    "gmv": "gmv",
    "orders": "orders",
    "refunded_orders": "refunded_orders",
    "registered_users": "registered_users",
    "users": "users",
    "units": "units",
    "avg_order_value": "avg_order_value",
    "repurchase_rate": "repurchase_rate_pct",
}

DIMENSION_RESULT_COLUMNS = {
    "product": "product_name",
    "category": "category",
    "channel": "channel",
    "area": "area",
    "vip_level": "vip_level",
    "order_date": "order_date",
    "order_month": "order_month",
}

_METRIC_ALIASES = {
    "gmv": "gmv",
    "销售额": "gmv",
    "成交额": "gmv",
    "金额": "gmv",
    "orders": "orders",
    "order_count": "orders",
    "refunded_orders": "refunded_orders",
    "退款订单数": "refunded_orders",
    "registered_users": "registered_users",
    "新增用户数": "registered_users",
    "users": "users",
    "用户数": "users",
    "订单量": "orders",
    "订单数": "orders",
    "units": "units",
    "销量": "units",
    "件数": "units",
    "avg_order_value": "avg_order_value",
    "aov": "avg_order_value",
    "客单价": "avg_order_value",
    "repurchase_rate": "repurchase_rate",
    "repurchase_rate_pct": "repurchase_rate",
    "复购": "repurchase_rate",
    "复购率": "repurchase_rate",
}

_DIMENSION_ALIASES = {
    "product": "product",
    "product_name": "product",
    "商品": "product",
    "sku": "product",
    "category": "category",
    "类目": "category",
    "品类": "category",
    "channel": "channel",
    "渠道": "channel",
    "area": "area",
    "地区": "area",
    "区域": "area",
    "大区": "area",
    "vip_level": "vip_level",
    "会员等级": "vip_level",
    "order_date": "order_date",
    "日期": "order_date",
    "每日": "order_date",
    "order_month": "order_month",
    "月份": "order_month",
    "按月": "order_month",
    "月度": "order_month",
}

_AREA_NAMES = ("华东", "华南", "华北", "西南", "华中", "西北", "东北")
_INVENTORY_SCOPE = re.compile(
    r"地区|区域|大区|省份|城市|会员|渠道|品牌|仓库|分仓|门店|(?ai:\bVIP\b)"
    # Short names need a grouping marker and can also start words like 市场 or 区间.
    r"|(?:各(?:个)?|每(?:个)?|按|分|逐)\s*"
    r"(?:省(?!钱|时|力)|市(?!场|价|售)|县|区(?!间|分)|店|铺|商家|站点|国家)"
)
_ENGLISH_GROUP_WORDS = r"[a-z]+(?:\s+(?:levels?|tiers?))?"
_ENGLISH_GROUP_SEPARATOR = r"\s*,\s*(?:and\s+)?|\s+and\s+"
_ENGLISH_GROUP_LIST = rf"{_ENGLISH_GROUP_WORDS}(?:(?:{_ENGLISH_GROUP_SEPARATOR}){_ENGLISH_GROUP_WORDS})*"
_ENGLISH_GROUP = re.compile(rf"\bby\s+({_ENGLISH_GROUP_LIST})", re.IGNORECASE)
_ENGLISH_SHARE_NOUN = r"(?:shares?|percentages?|percent|proportions?|mix)"
_ENGLISH_SHARE_PHRASE = re.compile(rf"\b{_ENGLISH_SHARE_NOUN}\s+(?:of|by)\b", re.IGNORECASE)
_ENGLISH_SHARE_AFTER_METRIC = re.compile(
    rf"\s+(?:breakdown\s+)?{_ENGLISH_SHARE_NOUN}\b(?!\s+(?:change|growth|increase|decrease|decline)\b)",
    re.IGNORECASE,
)
_ENGLISH_SHARE_GROUP = re.compile(rf"\b({_ENGLISH_GROUP_LIST})\s+{_ENGLISH_SHARE_NOUN}\s+of\b", re.IGNORECASE)
_ENGLISH_RANK_BY = re.compile(r"\s+by\s+", re.IGNORECASE)
USER_METRICS = {"registered_users", "users"}
_SELL_THROUGH_RANKING = ("卖得最差", "卖得最少", "卖得最好", "卖得最多")
_RANKING_MARKERS = ("最高", "最低", "top", "前", "排名", "排行", "哪些", "什么", "更高", *_SELL_THROUGH_RANKING)


@dataclass(frozen=True)
class QueryFilter:
    field: str
    operator: str
    value: str

    @classmethod
    def from_dict(cls, value: dict[str, Any]) -> QueryFilter | None:
        field_name = str(value.get("field") or "").strip()
        operator = str(value.get("operator") or "=").strip()
        filter_value = str(value.get("value") or "").strip()
        if not field_name or not filter_value:
            return None
        return cls(field=field_name, operator=operator, value=filter_value)


@dataclass(frozen=True)
class QuerySpec:
    metrics: tuple[str, ...] = ()
    dimensions: tuple[str, ...] = ()
    filters: tuple[QueryFilter, ...] = ()
    time_range: str | None = None
    sort_by: str | None = None
    sort_direction: str = "desc"
    limit: int | None = None
    minimum_sample_size: int | None = None
    analysis_type: str = "aggregate"
    comparison: str | None = None
    task_type: str = "descriptive_analysis"
    capability: str = "semantic_sql"
    training_window_days: int | None = None
    forecast_horizon: str | None = None
    safety_stock_days: int | None = None
    assumptions: tuple[str, ...] = ()
    needs_clarification: bool = False
    clarifying_question: str = ""

    @classmethod
    def from_dict(cls, value: dict[str, Any]) -> QuerySpec:
        return cls(
            **{
                **value,
                "metrics": tuple(value.get("metrics", ())),
                "dimensions": tuple(value.get("dimensions", ())),
                "filters": tuple(QueryFilter(**item) for item in value.get("filters", ())),
                "assumptions": tuple(value.get("assumptions", ())),
            }
        )

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class CompiledQuery:
    sql: str
    summary: str
    chart_type: str = "table"
    chart_x: str | None = None
    chart_y: str | None = None


@dataclass(frozen=True)
class SemanticValidation:
    ok: bool
    errors: tuple[str, ...] = field(default_factory=tuple)

    @property
    def message(self) -> str:
        return "；".join(self.errors)


def build_query_spec(
    question: str,
    payload: dict[str, Any] | None = None,
    inherited: dict[str, Any] | None = None,
) -> QuerySpec:
    """Ground an LLM plan against explicit metric/dimension words in the question.

    The model is free to infer omitted slots, while explicit user constraints always
    win.  This prevents a fluent but semantically different plan from silently
    replacing "复购率" with GMV or dropping a requested dimension.
    """

    inherited = inherited or {}
    filter_follow_up = bool(inherited) and english_filter_follow_up(question) is not None
    follow_up_slot, follow_up_value = (english_metric_or_group_follow_up(question) if inherited else None) or (None, None)
    if filter_follow_up or follow_up_slot:
        payload = inherited
    else:
        payload = {} if inherited and is_time_only_question(question) else payload or {}
    capability = match_capability(question, has_query_context=bool(inherited))
    english = detect_response_language(question) == "en"
    if capability.capability == "inventory_forecast":
        explicit_filters, grouping_question, ambiguous_filters = extract_dimension_filters(question)
        dimensions = _detect_dimensions(grouping_question)
        if (
            explicit_filters
            or ambiguous_filters
            or set(dimensions).intersection(DIMENSION_FILTER_COLUMNS)
            or _INVENTORY_SCOPE.search(grouping_question)
        ):
            return QuerySpec(
                task_type=capability.task_type,
                capability=capability.capability,
                needs_clarification=True,
                clarifying_question=(
                    "目前只有商品总库存。补货计划只支持按商品计算整体补货量，"
                    "暂不支持按地区、门店、商家、会员、渠道等范围筛选或拆分。"
                    "如需整体计划，可以问「未来 30 天各商品补货量」。"
                ),
            )
        return QuerySpec(
            metrics=("units",),
            dimensions=("product",),
            filters=(QueryFilter(field="status", operator="=", value="paid"),),
            analysis_type="inventory_plan",
            task_type=capability.task_type,
            capability=capability.capability,
            training_window_days=90,
            forecast_horizon=capability.forecast_horizon or "next_30_days",
            safety_stock_days=7,
            assumptions=(
                "使用最近 90 天逐日 paid 销量的线性趋势作为基线预测",
                "安全库存按预测日均销量的 7 天计算",
                "当前数据没有在途库存和采购提前期，暂按 0 处理",
            ),
        )
    if not capability.supported:
        return QuerySpec(
            task_type=capability.task_type,
            capability=capability.capability,
            needs_clarification=True,
            clarifying_question=(
                f"{capability.reason}。如需库存规划，可以问「下个月各商品补货量」。"
                if capability.capability == "unsupported_forecast" and not english else capability.reason
            ),
        )
    supplied_metrics = _normalize_many(payload.get("metrics"), _METRIC_ALIASES)
    supplied_dimensions = _normalize_many(payload.get("dimensions"), _DIMENSION_ALIASES)
    inherited_metrics = _normalize_many(inherited.get("metrics"), _METRIC_ALIASES)
    inherited_dimensions = _normalize_many(inherited.get("dimensions"), _DIMENSION_ALIASES)
    explicit_filters, grouping_question, ambiguous_filters = extract_dimension_filters(question)
    explicit_metrics, unsupported_metric = _detect_metrics(grouping_question if english else question)
    if follow_up_slot == "metric" and follow_up_value is not None:
        explicit_metrics = (follow_up_value,)
    explicit_analysis = _detect_analysis_type(question)
    if explicit_analysis == "share":
        if explicit_metrics == ("repurchase_rate",) and re.search(r"复购(?:的)?(?:用户|会员|客户)占比", question.replace(" ", "")):
            explicit_analysis = "aggregate"
        elif not explicit_metrics and not unsupported_metric and "销售" in question:
            explicit_metrics = ("gmv",)
    explicit_dimensions = _detect_dimensions(grouping_question)
    if follow_up_slot == "dimension" and follow_up_value is not None:
        explicit_dimensions = (follow_up_value,)
    if not filter_follow_up:
        filter_fields = explicit_filters.keys() | set(ambiguous_filters)
        supplied_dimensions = tuple(dimension for dimension in supplied_dimensions if dimension not in filter_fields)
        inherited_dimensions = tuple(dimension for dimension in inherited_dimensions if dimension not in filter_fields)

    metrics = explicit_metrics or supplied_metrics or inherited_metrics
    dimensions = explicit_dimensions or supplied_dimensions or inherited_dimensions
    if english and explicit_analysis == "share":
        dimensions = explicit_dimensions or inherited_dimensions
    if not explicit_dimensions and {"registered_users", "refunded_orders"}.intersection(explicit_metrics):
        dimensions = inherited_dimensions
    if not metrics and not unsupported_metric and _can_default_to_gmv(question, dimensions):
        metrics = ("gmv",)

    filters = _merge_filters(_payload_filters(inherited.get("filters")), _payload_filters(payload.get("filters")))
    filters = _merge_filters(
        filters,
        tuple(QueryFilter(field=field, operator="=", value=value) for field, value in explicit_filters.items()),
    )
    filters = tuple(item for item in filters if item.field != "status" and item.field not in ambiguous_filters)
    if not USER_METRICS.intersection(metrics):
        status = "refunded" if "refunded_orders" in metrics else "paid"
        filters = (*filters, QueryFilter(field="status", operator="=", value=status))

    monthly = "order_month" in dimensions
    inherited_time_range = _optional_string(inherited.get("time_range"))
    time_issue = time_scope_issue(question)
    inherited_year = None
    inherited_quarter_year = None
    if inherited_time_range and time_issue in (None, "quarter_year"):
        prior_period = parse_time_intent(inherited_time_range)
        inherited_year = prior_period.calendar_year or prior_period.campaign_year
        inherited_quarter_year = inherited_year or prior_period.relative_quarter_year
        if time_issue == "quarter_year" and inherited_quarter_year is not None:
            time_issue = None
    time_intent = parse_time_intent(
        question, inherited_quarter_year=inherited_quarter_year, inherited_month_year=inherited_year
    )
    time_range = (
        (time_intent.label if time_intent.explicit else None)
        or (None if monthly else _optional_string(payload.get("time_range")))
        or inherited_time_range
    )
    if "order_date" in dimensions and not time_range:
        time_range = "近 30 天"

    # Preserve a prior percentage breakdown on implicit follow-ups. A model payload
    # cannot introduce a share analysis that the user did not request.
    inherited_share = inherited.get("analysis_type") == "share" and not explicit_metrics
    analysis_type = (
        explicit_analysis
        or ("share" if inherited_share else None)
        or _normalize_analysis_type(payload.get("analysis_type"))
        or _normalize_analysis_type(inherited.get("analysis_type"))
        or "aggregate"
    )
    comparison = (
        _detect_comparison(question)
        or (time_intent.comparison if not dimensions else None)
        or _normalize_comparison(payload.get("comparison"))
        or _normalize_comparison(inherited.get("comparison"))
    )
    if analysis_type == "contribution" and not comparison:
        comparison = "mom"

    sort_by = _normalize_metric(payload.get("sort_by")) or _normalize_metric(inherited.get("sort_by"))
    if follow_up_slot == "metric" and sort_by not in metrics:
        sort_by = None
    if metrics and (_is_ranking_question(question) or dimensions) and (not filter_follow_up or sort_by is None):
        sort_by = metrics[0]
    direction = "asc" if any(token in question.lower() for token in ("最低", "最少", "最差", "倒数", "滞销")) else "desc"
    if str(payload.get("sort_direction") or "").lower() in {"asc", "desc"} and not _is_ranking_question(question):
        direction = str(payload["sort_direction"]).lower()
    if dimensions in {("order_date",), ("order_month",)} and not _is_ranking_question(question):
        sort_by = dimensions[0]
        direction = "asc"

    limit = _extract_limit(question)
    if limit is None and "product" in dimensions and any(marker in question for marker in _SELL_THROUGH_RANKING) and "哪个" in question:
        limit = 1
    if limit is None:
        candidate_limit = payload.get("limit")
        if isinstance(candidate_limit, int) and (not monthly or _is_ranking_question(question)):
            limit = max(1, min(candidate_limit, 200))
        elif isinstance(inherited.get("limit"), int) and not explicit_dimensions:
            limit = max(1, min(int(inherited["limit"]), 200))
        elif dimensions and _is_ranking_question(question):
            limit = 10

    minimum_sample_size = payload.get("minimum_sample_size")
    if follow_up_slot == "metric" and "repurchase_rate" not in metrics:
        minimum_sample_size = None
    if not isinstance(minimum_sample_size, int) or minimum_sample_size < 1:
        minimum_sample_size = 20 if "repurchase_rate" in metrics and dimensions else None

    clarification = ""
    if unsupported_metric == "conversion_rate":
        clarification = "当前数据只有订单，没有曝光、访问或点击数据，无法计算转化率。请补充漏斗数据或改问销售额、订单量等已有指标。"
    elif unsupported_metric == "profit":
        clarification = "当前数据没有成本字段，无法计算利润或毛利率。请补充成本数据或改问销售额。"
    elif time_issue:
        if time_issue == "quarter_year":
            clarification = (
                "请补充要查询的季度年份，例如「2026 年第三季度销售额」。"
                if not english else "Which year should I use for that quarter? You can ask for 2026 Q3 revenue."
            )
        else:
            clarification = (
                "请明确要查询的时间范围，例如上个月、近 7 天或 2026 年。"
                if not english
                else "Please specify a supported time range, such as last month or the last 7 days."
            )
    elif any(group not in ENGLISH_GROUPS for group in _english_group_labels(grouping_question)):
        clarification = (
            "请明确要分组的维度，例如渠道、类目或地区。"
            if not english
            else "Please choose a supported breakdown, such as channel, category, or region."
        )
    elif ambiguous_filters:
        if english:
            clarification = "Please specify one supported value per filter, such as Search, East China, or Black Gold."
        elif "vip_level" in ambiguous_filters:
            clarification = f"请指定一个会员等级，支持的等级有{'、'.join(MEMBERSHIP_LEVELS)}。"
        else:
            labels = "、".join(DIMENSION_FILTER_LABELS[field] for field in ambiguous_filters)
            clarification = f"请为每个筛选维度提供一个值：{labels}。"
    elif not campaign_match(time_range or "") and any(word in question for word in ("大促", "活动日")):
        clarification = "请指定要分析的活动，例如双十一或618。"
    elif campaign_match(time_range or "") and comparison == "mom":
        clarification = "请指定活动的对比日期，或询问与去年同一活动的同比。"
    elif "refunded_orders" in metrics and len(metrics) > 1:
        clarification = (
            "Please query refunded orders and paid-order metrics separately."
            if english else "退款订单数和已支付订单指标使用不同口径，请分别查询。"
        )
    elif analysis_type == "share":
        market_share = "市场份额" in question or re.search(r"\bmarket\s+shares?\b", question, re.IGNORECASE)
        if metrics != ("gmv",) or len(dimensions) != 1 or comparison or market_share:
            if not english:
                clarification = "目前只支持按单个维度统计同一周期内的销售额占比，例如各渠道销售额占比。请明确要比较的口径。"
            elif not dimensions and metrics == ("gmv",) and not (comparison or market_share):
                clarification = "Which breakdown should the revenue share use? For example, channel, region, or category."
            else:
                clarification = (
                    "I can calculate each group's share of total revenue for one period. "
                    "Try asking for revenue share by channel."
                )
    elif comparison and metrics and not _supports_sales_comparison(metrics, dimensions, analysis_type):
        clarification = _comparison_clarification(english)
    elif USER_METRICS.intersection(metrics) and (
        set(metrics) - USER_METRICS
        or set(dimensions) - {"vip_level", "area", "order_date", "order_month"}
        or any(item.field not in {"area", "vip_level"} for item in filters)
        or comparison
    ):
        clarification = (
            "Please specify how to count users. You can group them by membership level, region, or registration date."
            if english else "用户统计可按会员等级、地区或注册日期查询，请明确用户统计口径。"
        )
    elif not metrics:
        clarification = (
            "Please choose a metric, such as sales, order count, units sold, average order value, or repurchase rate."
            if english else "请明确要分析的指标，例如销售额、订单量、销量、客单价或复购率。"
        )

    return QuerySpec(
        metrics=_unique(metrics),
        dimensions=_unique(dimensions),
        filters=filters,
        time_range=time_range,
        sort_by=sort_by,
        sort_direction=direction,
        limit=limit,
        minimum_sample_size=minimum_sample_size,
        analysis_type=analysis_type,
        comparison=comparison,
        task_type=capability.task_type,
        capability=capability.capability,
        needs_clarification=bool(clarification),
        clarifying_question=clarification,
    )


def compile_query_spec(spec: QuerySpec, question: str) -> CompiledQuery:
    if spec.needs_clarification:
        return CompiledQuery(sql="", summary=spec.clarifying_question)
    if not spec.metrics:
        return CompiledQuery(sql="", summary="没有解析到可执行指标。")
    if spec.capability == "inventory_forecast":
        return _compile_inventory_forecast_query(spec)
    if spec.comparison:
        if not _supports_sales_comparison(spec.metrics, spec.dimensions, spec.analysis_type):
            return CompiledQuery(sql="", summary=_comparison_clarification(detect_response_language(question) == "en"))
        if spec.analysis_type == "contribution":
            return _compile_gmv_contribution_query(spec, question)
        return _compile_sales_comparison(spec, question)
    if USER_METRICS.intersection(spec.metrics):
        return _compile_user_query(spec)
    if "repurchase_rate" in spec.metrics:
        return _compile_repurchase_query(spec)
    return _compile_additive_query(spec)


def _supports_sales_comparison(metrics: tuple[str, ...], dimensions: tuple[str, ...], analysis_type: str) -> bool:
    if dimensions:
        return analysis_type == "contribution" and metrics == ("gmv",)
    return analysis_type == "aggregate" and SALES_COMPARISON_METRICS.issuperset(metrics)


def _comparison_clarification(english: bool) -> str:
    if english:
        return (
            "Please compare overall GMV, order count, units sold, or average order value. "
            "Grouped comparisons are supported for contributions to GMV change."
        )
    return "请比较整体销售额、订单量、销量或客单价。分组比较目前支持分析各组对销售额变动的贡献。"


def _compile_sales_comparison(spec: QuerySpec, question: str) -> CompiledQuery:
    period = parse_time_intent(spec.time_range or question)
    time_intent = replace(period, comparison=spec.comparison)
    dimension_filters = {item.field: item.value for item in spec.filters if item.operator == "="}
    metrics = metrics_in_question_order(question, spec.metrics)
    sql, _ = build_sales_overview_sql(question, time_intent=time_intent, dimension_filters=dimension_filters, metrics=metrics)
    if detect_response_language(question) == "en":
        comparison_label = "Year-over-year" if spec.comparison == "yoy" else "Period-over-period"
        summary = f"{comparison_label} comparison for paid orders"
    else:
        comparison_label = "去年同期" if spec.comparison == "yoy" else "前一周期"
        metric_labels = {"gmv": "销售额", **{metric: SUPPORTED_METRICS[metric] for metric in metrics if metric != "gmv"}}
        labels = "、".join(metric_labels[metric] for metric in metrics)
        summary = f"{time_intent.label}与{comparison_label}的{labels}对比（已支付订单）"
    return CompiledQuery(sql=sql, summary=summary)


def validate_sql_semantics(spec: QuerySpec, sql: str) -> SemanticValidation:
    if spec.needs_clarification:
        return SemanticValidation(ok=True)
    normalized = " ".join(sql.lower().split())
    errors: list[str] = []
    if not normalized:
        return SemanticValidation(ok=False, errors=("候选 SQL 为空",))
    user_query = bool(USER_METRICS.intersection(spec.metrics))
    status = "refunded" if "refunded_orders" in spec.metrics else "paid"
    if not user_query and not re.search(rf"\bstatus\s*=\s*'{status}'", normalized):
        errors.append(f"查询必须过滤 {status} 订单")

    if spec.capability == "inventory_forecast":
        required = (
            "product_name",
            "quantity",
            "current_stock",
            "forecast_units",
            "safety_stock_units",
            "target_stock",
            "recommended_restock",
        )
        missing = [column for column in required if column not in normalized]
        if missing:
            errors.append(f"库存规划查询缺少字段：{', '.join(missing)}")

    for metric in spec.metrics:
        if metric == "gmv" and not ("sum(" in normalized and ".amount" in normalized and "gmv" in normalized):
            errors.append("销售额必须由 amount 求和并输出 gmv")
        elif metric == "orders" and not ("count(distinct" in normalized and "order_id" in normalized and "orders" in normalized):
            errors.append("订单量必须去重统计 order_id 并输出 orders")
        elif metric == "refunded_orders" and not ("count(distinct" in normalized and "order_id" in normalized and "refunded_orders" in normalized):
            errors.append("退款订单数必须去重统计 order_id 并输出 refunded_orders")
        elif metric in USER_METRICS and not all(token in normalized for token in ("dim_user", "count(distinct", "user_id", metric)):
            errors.append(f"{SUPPORTED_METRICS[metric]}必须去重统计 dim_user.user_id 并输出 {metric}")
        elif metric == "units" and not ("sum(" in normalized and "quantity" in normalized and "units" in normalized):
            errors.append("销量必须由 quantity 求和并输出 units")
        elif metric == "avg_order_value" and not ("amount" in normalized and "order_id" in normalized and "avg_order_value" in normalized):
            errors.append("客单价必须使用销售额除以去重订单量并输出 avg_order_value")
        elif metric == "repurchase_rate":
            required = ("user_id", "order_id", ">= 2", "repurchase_rate_pct", "repeat_users")
            if not all(token in normalized for token in required):
                errors.append("复购率必须先按用户统计 paid 订单数，再计算 paid_orders >= 2 的用户占比")

    for dimension in spec.dimensions:
        column = DIMENSION_RESULT_COLUMNS.get(dimension)
        if column and column not in normalized:
            errors.append(f"查询缺少{SUPPORTED_DIMENSIONS[dimension]}维度 {column}")

    if spec.time_range and ("register_date" if user_query else "order_date") not in normalized:
        errors.append(f"查询遗漏时间范围：{spec.time_range}")
    dimension_filters = tuple(item for item in spec.filters if item.field in DIMENSION_FILTER_COLUMNS)
    if dimension_filters:
        equalities = dimension_filter_equalities(sql)
        for item in dimension_filters:
            column = DIMENSION_FILTER_COLUMNS[item.field].split(".")[-1]
            if (column, item.value) not in equalities:
                errors.append(f"查询遗漏{DIMENSION_FILTER_LABELS[item.field]}筛选：{item.value}")

    if spec.sort_by and spec.dimensions:
        result_column = "gmv_change" if spec.analysis_type == "contribution" else METRIC_RESULT_COLUMNS.get(spec.sort_by, spec.sort_by)
        order_pattern = rf"order\s+by\s+(?:\w+\.)?{re.escape(result_column)}\s+{spec.sort_direction}"
        if not re.search(order_pattern, normalized):
            errors.append(f"排名必须按 {result_column} {spec.sort_direction.upper()} 排序")
    if spec.analysis_type == "share" and "share_pct" not in normalized:
        errors.append("销售额占比查询必须输出 share_pct")

    return SemanticValidation(ok=not errors, errors=tuple(errors))


def extract_area_filter(question: str) -> str | None:
    return next((area for area in _AREA_NAMES if area in question), None)


def _compile_inventory_forecast_query(spec: QuerySpec) -> CompiledQuery:
    training_days = spec.training_window_days or 90
    safety_days = spec.safety_stock_days or 7
    forecast_start_sql, forecast_end_sql = _forecast_period_expressions(spec.forecast_horizon)
    horizon_label = _forecast_horizon_label(spec.forecast_horizon)
    sql = f"""
WITH bounds AS (
  SELECT max(order_date)::date AS end_date,
         {forecast_start_sql} AS forecast_start,
         {forecast_end_sql} AS forecast_end
  FROM fact_orders
), product_days AS (
  SELECT p.product_id,
         p.product_name,
         p.stock AS current_stock,
         d.day::date AS sales_date,
         (d.day::date - (b.end_date - INTERVAL '{training_days - 1} days')::date) AS day_index,
         COALESCE(SUM(o.quantity), 0)::numeric AS daily_units
  FROM dim_product p
  CROSS JOIN bounds b
  CROSS JOIN LATERAL generate_series(
    b.end_date - INTERVAL '{training_days - 1} days',
    b.end_date,
    INTERVAL '1 day'
  ) AS d(day)
  LEFT JOIN fact_orders o
    ON o.product_id = p.product_id
   AND o.order_date = d.day::date
   AND o.status = 'paid'
  WHERE p.product_status = 'active'
  GROUP BY p.product_id, p.product_name, p.stock, d.day, b.end_date
), trend_stats AS (
  SELECT product_id,
         product_name,
         current_stock,
         ROUND(AVG(daily_units), 4) AS avg_daily_units,
         ROUND(COALESCE(regr_slope(daily_units, day_index), 0)::numeric, 6) AS trend_units_per_day
  FROM product_days
  GROUP BY product_id, product_name, current_stock
), forecast AS (
  SELECT s.product_id,
         s.product_name,
         s.current_stock,
         s.avg_daily_units,
         s.trend_units_per_day,
         b.forecast_start,
         b.forecast_end,
         COUNT(f.day)::int AS forecast_horizon_days,
         CEIL(SUM(GREATEST(
           0,
           s.avg_daily_units + s.trend_units_per_day * (f.day::date - b.end_date)
         )))::int AS forecast_units
  FROM trend_stats s
  CROSS JOIN bounds b
  CROSS JOIN LATERAL generate_series(b.forecast_start, b.forecast_end, INTERVAL '1 day') AS f(day)
  GROUP BY s.product_id, s.product_name, s.current_stock, s.avg_daily_units,
           s.trend_units_per_day, b.forecast_start, b.forecast_end
), inventory_plan AS (
  SELECT *,
         ((forecast_units * {safety_days} + forecast_horizon_days - 1) / NULLIF(forecast_horizon_days, 0))::int AS safety_stock_units
  FROM forecast
), recommendations AS (
  SELECT product_name,
         forecast_start,
         forecast_end,
         current_stock,
         avg_daily_units,
         trend_units_per_day,
         forecast_units,
         safety_stock_units,
         forecast_units + safety_stock_units AS target_stock,
         GREATEST(forecast_units + safety_stock_units - current_stock, 0)::int AS recommended_restock
  FROM inventory_plan
)
SELECT product_name,
       forecast_start,
       forecast_end,
       current_stock,
       avg_daily_units,
       trend_units_per_day,
       forecast_units,
       safety_stock_units,
       target_stock,
       recommended_restock
FROM recommendations
WHERE recommended_restock > 0
ORDER BY recommended_restock DESC, forecast_units DESC, product_name
""".strip()
    return CompiledQuery(
        sql=sql,
        summary=(
            f"使用最近 {training_days} 天逐日 paid 销量趋势预测{horizon_label}各商品需求，"
            f"并按 {safety_days} 天安全库存减去当前库存计算建议补货量，仅列出建议补货量大于 0 的商品。"
        ),
        chart_type="bar",
        chart_x="product_name",
        chart_y="recommended_restock",
    )


def _forecast_period_expressions(horizon: str | None) -> tuple[str, str]:
    calendar_periods = {
        "next_calendar_week": (
            "(date_trunc('week', max(order_date)) + INTERVAL '1 week')::date",
            "(date_trunc('week', max(order_date)) + INTERVAL '2 weeks' - INTERVAL '1 day')::date",
        ),
        "next_calendar_month": (
            "(date_trunc('month', max(order_date)) + INTERVAL '1 month')::date",
            "(date_trunc('month', max(order_date)) + INTERVAL '2 months' - INTERVAL '1 day')::date",
        ),
        "next_calendar_quarter": (
            "(date_trunc('quarter', max(order_date)) + INTERVAL '3 months')::date",
            "(date_trunc('quarter', max(order_date)) + INTERVAL '6 months' - INTERVAL '1 day')::date",
        ),
        "next_calendar_year": (
            "(date_trunc('year', max(order_date)) + INTERVAL '1 year')::date",
            "(date_trunc('year', max(order_date)) + INTERVAL '2 years' - INTERVAL '1 day')::date",
        ),
    }
    if horizon in calendar_periods:
        return calendar_periods[horizon]
    matched = re.fullmatch(r"next_(\d+)_days", horizon or "")
    days = max(1, min(int(matched.group(1)), 366)) if matched else 30
    return (
        "(max(order_date) + INTERVAL '1 day')::date",
        f"(max(order_date) + INTERVAL '{days} days')::date",
    )


def _forecast_horizon_label(horizon: str | None) -> str:
    labels = {
        "next_calendar_week": "下个自然周",
        "next_calendar_month": "下个自然月",
        "next_calendar_quarter": "下个自然季度",
        "next_calendar_year": "下个自然年",
    }
    if horizon in labels:
        return labels[horizon]
    matched = re.fullmatch(r"next_(\d+)_days", horizon or "")
    return f"未来 {matched.group(1)} 天" if matched else "未来 30 天"


def _metric_query(
    spec: QuerySpec, *, sql: str, summary: str, chart_y: str | None, chart_type: str = "bar"
) -> CompiledQuery:
    # A single x column cannot identify a group formed by multiple dimensions.
    if len(spec.dimensions) > 1:
        return CompiledQuery(sql=sql, summary=summary)
    if not spec.dimensions:
        return CompiledQuery(sql=sql, summary=summary, chart_y=chart_y)
    return CompiledQuery(
        sql=sql,
        summary=summary,
        chart_type=chart_type,
        chart_x=DIMENSION_RESULT_COLUMNS[spec.dimensions[0]],
        chart_y=chart_y,
    )


def _compile_user_query(spec: QuerySpec) -> CompiledQuery:
    columns = {
        "vip_level": "u.vip_level",
        "area": "r.area",
        "order_date": "u.register_date",
        "order_month": "date_trunc('month', u.register_date)::date",
    }
    groups = [columns[dimension] for dimension in spec.dimensions]
    selects = [f"{columns[dimension]} AS {DIMENSION_RESULT_COLUMNS[dimension]}" for dimension in spec.dimensions]
    selects.extend(f"COUNT(DISTINCT u.user_id) AS {metric}" for metric in spec.metrics)
    bounds, time_filters = _time_fragments(spec.time_range, date_column="u.register_date")
    joins = _merge_joins(
        "CROSS JOIN bounds" if bounds else "",
        "JOIN dim_region r ON r.region_id = u.region_id"
        if "area" in spec.dimensions or any(item.field == "area" for item in spec.filters) else "",
    )
    where_parts = [*time_filters, *_filter_fragments(spec.filters)]
    where = f"\nWHERE {' AND '.join(where_parts)}" if where_parts else ""
    group_by = f"\nGROUP BY {', '.join(groups)}" if groups else ""
    order_by = _order_by_fragment(spec)
    limit = f"\nLIMIT {spec.limit}" if spec.limit and groups else ""
    coverage = _period_coverage_clause(spec.time_range, users=True) if not groups else ""
    sql = f"{bounds}SELECT {', '.join(selects)}\nFROM dim_user u\n{joins}{where}{group_by}{coverage}{order_by}{limit}".strip()
    return _metric_query(
        spec,
        sql=sql,
        summary=f"按用户注册记录统计{'、'.join(SUPPORTED_METRICS[metric] for metric in spec.metrics)}。",
        chart_type="line" if spec.dimensions in {("order_month",), ("order_date",)} else "bar",
        chart_y=spec.metrics[0],
    )


def _compile_additive_query(spec: QuerySpec) -> CompiledQuery:
    dimensions = _dimension_fragments(spec.dimensions)
    metrics = [_metric_expression(metric) for metric in spec.metrics]
    select_parts = [*dimensions.selects, *metrics]
    is_share = spec.analysis_type == "share"
    if is_share:
        # The window covers every group in the filtered scope before LIMIT is applied.
        select_parts.append("ROUND(100 * SUM(o.amount) / NULLIF(SUM(SUM(o.amount)) OVER (), 0), 2) AS share_pct")
    bounds, time_filter = _time_fragments(spec.time_range)
    joins = _merge_joins("CROSS JOIN bounds" if bounds else "", dimensions.joins, _filter_joins(spec.filters))
    status = "refunded" if "refunded_orders" in spec.metrics else "paid"
    where_parts = [f"o.status = '{status}'", *time_filter, *_filter_fragments(spec.filters)]
    group_by = f"\nGROUP BY {', '.join(dimensions.groups)}" if dimensions.groups else ""
    coverage = _period_coverage_clause(spec.time_range) if not dimensions.groups else ""
    order_by = _order_by_fragment(spec)
    limit = f"\nLIMIT {spec.limit}" if spec.limit and dimensions.groups else ""
    sql = f"""
{bounds}SELECT {', '.join(select_parts)}
FROM fact_orders o
{joins}
WHERE {' AND '.join(where_parts)}{group_by}{coverage}{order_by}{limit}
""".strip()

    dimension_label = "、".join(SUPPORTED_DIMENSIONS[item] for item in spec.dimensions) or "整体"
    metric_label = "、".join(SUPPORTED_METRICS[item] for item in spec.metrics)
    if is_share:
        metric_label = "销售额占比"
    period_label = spec.time_range or "全部可用周期"
    metric_scope = f"{period_label}的"
    if status == "paid":
        if any(item.field in DIMENSION_FILTER_COLUMNS for item in spec.filters):
            metric_scope = f"{period_label}（已支付订单）的"
        else:
            metric_scope += " paid "
    return _metric_query(
        spec,
        sql=sql,
        summary=f"按{dimension_label}统计{metric_scope}{metric_label}。",
        chart_type="line" if spec.dimensions in {("order_date",), ("order_month",)} else "bar",
        chart_y="share_pct" if is_share else METRIC_RESULT_COLUMNS.get(spec.metrics[0]),
    )


def _compile_gmv_contribution_query(spec: QuerySpec, question: str) -> CompiledQuery:
    dimensions = _dimension_fragments(spec.dimensions)
    time_intent = parse_time_intent(spec.time_range or question)
    time_intent = replace(time_intent, comparison=spec.comparison)
    current_predicate, comparison_predicate = build_period_predicates(time_intent)
    joins = _merge_joins(dimensions.joins, _filter_joins(spec.filters))
    where_parts = ["o.status = 'paid'", *_filter_fragments(spec.filters)]
    group_by = ", ".join(dimensions.groups)
    dimension_columns = ", ".join(DIMENSION_RESULT_COLUMNS[item] for item in spec.dimensions)
    limit = f"\nLIMIT {spec.limit}" if spec.limit else ""
    sql = f"""
WITH bounds AS (SELECT max(order_date) AS end_date FROM fact_orders),
contribution_base AS (
  SELECT {', '.join(dimensions.selects)},
         COALESCE(SUM(o.amount) FILTER (WHERE {current_predicate}), 0) AS current_gmv,
         COALESCE(SUM(o.amount) FILTER (WHERE {comparison_predicate}), 0) AS previous_gmv
  FROM fact_orders o
  CROSS JOIN bounds
  {joins}
  WHERE {' AND '.join(where_parts)}
  GROUP BY {group_by}
), contribution_result AS (
  SELECT {dimension_columns}, current_gmv, previous_gmv,
         ROUND(current_gmv - previous_gmv, 2) AS gmv_change,
         ROUND((current_gmv - previous_gmv) / NULLIF(previous_gmv, 0) * 100, 2) AS change_pct
  FROM contribution_base
)
SELECT *,
       ROUND(gmv_change / NULLIF(SUM(gmv_change) OVER (), 0) * 100, 2) AS contribution_pct
FROM contribution_result
ORDER BY gmv_change {spec.sort_direction.upper()}{limit}
""".strip()
    dimension_label = "、".join(SUPPORTED_DIMENSIONS[item] for item in spec.dimensions)
    comparison_label = "同比" if spec.comparison == "yoy" else "环比"
    return _metric_query(
        spec,
        sql=sql,
        summary=f"按{dimension_label}拆解{spec.time_range or time_intent.label} paid GMV 的{comparison_label}增量贡献。",
        chart_y="gmv_change",
    )


def _compile_repurchase_query(spec: QuerySpec) -> CompiledQuery:
    dimensions = _dimension_fragments(spec.dimensions)
    bounds, time_filter = _time_fragments(spec.time_range)
    joins = _merge_joins("CROSS JOIN bounds" if bounds else "", dimensions.joins, _filter_joins(spec.filters))
    where_parts = ["o.status = 'paid'", *time_filter, *_filter_fragments(spec.filters)]
    inner_dimensions = f"{', '.join(dimensions.selects)}, " if dimensions.selects else ""
    inner_groups = [*dimensions.groups, "o.user_id"]
    outer_dimensions = f"{', '.join(DIMENSION_RESULT_COLUMNS[item] for item in spec.dimensions)}, " if spec.dimensions else ""
    outer_groups = [DIMENSION_RESULT_COLUMNS[item] for item in spec.dimensions]
    extra_metrics = _repurchase_extra_metrics(spec.metrics)
    outer_group_sql = f"\nGROUP BY {', '.join(outer_groups)}" if outer_groups else ""
    having = ""
    if outer_groups and spec.minimum_sample_size:
        having = f"\nHAVING COUNT(*) >= {spec.minimum_sample_size}"
    if not outer_groups:
        having = _period_coverage_clause(spec.time_range)
    order_by = _order_by_fragment(spec)
    limit = f"\nLIMIT {spec.limit}" if spec.limit and outer_groups else ""
    cte_prefix = f"{bounds.rstrip()},\n" if bounds else "WITH "
    sql = f"""
{cte_prefix}user_orders AS (
  SELECT {inner_dimensions}o.user_id,
         COUNT(DISTINCT o.order_id) AS paid_orders,
         SUM(o.amount) AS user_gmv,
         SUM(o.quantity) AS user_units
  FROM fact_orders o
  {joins}
  WHERE {' AND '.join(where_parts)}
  GROUP BY {', '.join(inner_groups)}
)
SELECT {outer_dimensions}COUNT(*) AS paid_users,
       COUNT(*) FILTER (WHERE paid_orders >= 2) AS repeat_users,
       ROUND(COUNT(*) FILTER (WHERE paid_orders >= 2)::numeric / NULLIF(COUNT(*), 0) * 100, 2) AS repurchase_rate_pct{extra_metrics}
FROM user_orders{outer_group_sql}{having}{order_by}{limit}
""".strip()
    dimension_label = "、".join(SUPPORTED_DIMENSIONS[item] for item in spec.dimensions) or "整体"
    period_label = spec.time_range or "全部可用周期"
    return _metric_query(
        spec,
        sql=sql,
        summary=f"按{dimension_label}统计{period_label}内同一用户 paid 订单数不少于 2 次的复购率。",
        chart_type="line" if spec.dimensions == ("order_month",) else "bar",
        chart_y="repurchase_rate_pct" if spec.dimensions else None,
    )


@dataclass(frozen=True)
class _DimensionFragments:
    selects: tuple[str, ...]
    groups: tuple[str, ...]
    joins: str


def _dimension_fragments(dimensions: Iterable[str]) -> _DimensionFragments:
    selects: list[str] = []
    groups: list[str] = []
    joins: list[str] = []
    for dimension in dimensions:
        if dimension == "product":
            selects.append("p.product_name")
            groups.append("p.product_name")
            joins.append("JOIN dim_product p ON p.product_id = o.product_id")
        elif dimension == "category":
            selects.append("p.category")
            groups.append("p.category")
            joins.append("JOIN dim_product p ON p.product_id = o.product_id")
        elif dimension == "channel":
            selects.append("o.channel")
            groups.append("o.channel")
        elif dimension == "area":
            selects.append("r.area")
            groups.append("r.area")
            joins.append("JOIN dim_region r ON r.region_id = o.region_id")
        elif dimension == "vip_level":
            selects.append("u.vip_level")
            groups.append("u.vip_level")
            joins.append("JOIN dim_user u ON u.user_id = o.user_id")
        elif dimension == "order_date":
            selects.append("o.order_date")
            groups.append("o.order_date")
        elif dimension == "order_month":
            month = "date_trunc('month', o.order_date)::date"
            selects.append(f"{month} AS order_month")
            groups.append(month)
    unique_joins = tuple(dict.fromkeys(joins))
    return _DimensionFragments(tuple(selects), tuple(groups), "\n".join(unique_joins))


def _metric_expression(metric: str) -> str:
    expressions = {
        "gmv": "SUM(o.amount) AS gmv",
        "orders": "COUNT(DISTINCT o.order_id) AS orders",
        "refunded_orders": "COUNT(DISTINCT o.order_id) AS refunded_orders",
        "units": "SUM(o.quantity) AS units",
        "avg_order_value": "ROUND(SUM(o.amount) / NULLIF(COUNT(DISTINCT o.order_id), 0), 2) AS avg_order_value",
    }
    return expressions[metric]


def _repurchase_extra_metrics(metrics: Iterable[str]) -> str:
    extras: list[str] = []
    for metric in metrics:
        if metric == "gmv":
            extras.append("SUM(user_gmv) AS gmv")
        elif metric == "orders":
            extras.append("SUM(paid_orders) AS orders")
        elif metric == "units":
            extras.append("SUM(user_units) AS units")
        elif metric == "avg_order_value":
            extras.append("ROUND(SUM(user_gmv) / NULLIF(SUM(paid_orders), 0), 2) AS avg_order_value")
    return "" if not extras else ",\n       " + ",\n       ".join(extras)


def _time_fragments(
    time_range: str | None, *, date_column: str = "o.order_date"
) -> tuple[str, list[str]]:
    if not time_range:
        return "", []
    intent = parse_time_intent(time_range)
    predicate, _ = build_period_predicates(intent, date_column)
    return "WITH bounds AS (SELECT max(order_date) AS end_date FROM fact_orders)\n", [predicate]


def _period_coverage_clause(time_range: str | None, *, users: bool = False) -> str:
    intent = parse_time_intent(time_range or "")
    if not intent.explicit:
        return ""
    table, column = ("dim_user", "register_date") if users else ("fact_orders", "order_date")
    predicate, _ = build_period_predicates(intent, f"observed.{column}")
    return f"\nHAVING EXISTS (SELECT 1 FROM {table} observed CROSS JOIN bounds WHERE {predicate})"


def _filter_fragments(filters: Iterable[QueryFilter]) -> list[str]:
    return [
        dimension_filter_sql(item.field, item.value)
        for item in filters
        if item.field in DIMENSION_FILTER_COLUMNS and item.operator == "="
    ]


def _filter_joins(filters: Iterable[QueryFilter]) -> str:
    return "\n".join(dict.fromkeys(
        DIMENSION_FILTER_JOINS[item.field]
        for item in filters
        if item.field in DIMENSION_FILTER_JOINS and item.operator == "="
    ))


def _merge_joins(*groups: str) -> str:
    lines = []
    for group in groups:
        lines.extend(line for line in group.splitlines() if line.strip())
    return "\n".join(dict.fromkeys(lines))


def _order_by_fragment(spec: QuerySpec) -> str:
    if not spec.sort_by or not spec.dimensions:
        return ""
    column = METRIC_RESULT_COLUMNS.get(spec.sort_by, spec.sort_by)
    secondary = ", paid_users DESC" if spec.sort_by == "repurchase_rate" else ""
    return f"\nORDER BY {column} {spec.sort_direction.upper()}{secondary}"


_QUESTION_METRIC_ALIASES = {
    "repurchase_rate": ("复购率", "复购"),
    "avg_order_value": ("客单价",),
    "units": ("销量", "件数"),
    "orders": ("订单量", "订单数", "单量"),
    "gmv": ("销售额", "成交额", "金额"),
}


def metrics_in_question_order(question: str, metrics: tuple[str, ...]) -> tuple[str, ...]:
    """Use mention order for display while preserving the plan's metric order."""
    text = question.lower().replace(" ", "")
    positions = {
        metric: min((index for alias in aliases if (index := text.find(alias)) >= 0), default=len(text))
        for metric, aliases in _QUESTION_METRIC_ALIASES.items()
    }
    for match in ENGLISH_METRIC.finditer(question):
        metric = match.lastgroup
        if metric in positions:
            index = len(question[:match.start()].replace(" ", ""))
            positions[metric] = min(positions[metric], index)
    return tuple(sorted(metrics, key=lambda metric: positions.get(metric, len(text))))


def _detect_metrics(question: str) -> tuple[tuple[str, ...], str | None]:
    text = question.lower().replace(" ", "")
    if "滞销" in text:
        return ("units",), None
    if "转化率" in text or "转化" in text:
        return (), "conversion_rate"
    if "毛利" in text or "利润" in text:
        return (), "profit"
    english_metrics = {match.lastgroup for match in ENGLISH_METRIC.finditer(question)}
    refund_count = "refunded_orders" in english_metrics or bool(
        re.search(r"退款(?:的)?订单|订单退款|退款(?:单量|单数|有多少|多少单)", text)
    )
    registrations = CHINESE_REGISTRATION_HEADCOUNT.search(text) or re.search(
        r"(?:新增的?(?:注册)?|新?注册的?)(?:了?多少[个名位]?)?(?:用户|会员(?!等级))|新客(?:数|量)", text
    )
    distribution = ("会员等级" in text or "vip等级" in text) and "分布" in text
    metrics = tuple(
        metric for metric, aliases in _QUESTION_METRIC_ALIASES.items()
        if metric in english_metrics or any(alias in text for alias in aliases)
    )
    if refund_count:
        metrics = ("refunded_orders", *(metric for metric in metrics if metric != "orders"))
    if registrations or "registered_users" in english_metrics:
        metrics = ("registered_users", *metrics)
    user_count = CHINESE_USER_COUNT.search(text) and not registrations and "repurchase_rate" not in metrics
    if "users" in english_metrics or user_count or (distribution and not metrics):
        metrics = (*metrics, "users")
    if not metrics and any(marker in text for marker in _SELL_THROUGH_RANKING):
        metrics = ("units",)
    return metrics, None


def has_explicit_grouping(question: str) -> bool:
    _, grouping_question, _ = extract_dimension_filters(question)
    return bool(_detect_dimensions(grouping_question))


def _detect_dimensions(question: str) -> tuple[str, ...]:
    text = question.lower().replace(" ", "")
    dimensions: list[str] = []
    if any(token in text for token in ("类目", "品类")):
        dimensions.append("category")
    elif any(token in text for token in ("商品", "货品", "sku")):
        dimensions.append("product")
    if "渠道" in text:
        dimensions.append("channel")
    if re.search(r"(?:各|哪个|哪些|按|查看|看看|换成|改成|和|与|、)(?:地区|区域|大区)|(?:地区|区域|大区)呢", text):
        dimensions.append("area")
    if "会员等级" in text or "vip等级" in text or CHINESE_TIER_GROUP.search(text):
        dimensions.append("vip_level")
    if any(token in text for token in ("各月", "每月", "每个月", "逐月", "按月", "分月", "月度")):
        dimensions.append("order_month")
    elif any(token in text for token in ("趋势", "每日", "每天", "按天")):
        dimensions.append("order_date")
    if ranked_group := ENGLISH_TOP_GROUP.search(question):
        dimensions.append(ENGLISH_GROUPS[" ".join(ranked_group[1].lower().split())])
    dimensions.extend(
        ENGLISH_GROUPS[group] for group in _english_group_labels(question) if group in ENGLISH_GROUPS
    )
    return _unique(dimensions)


def _english_group_labels(question: str) -> tuple[str, ...]:
    # In "top 5 products by units", "by units" names the sort metric.
    if (ranked_group := ENGLISH_TOP_GROUP.search(question)) and (
        rank_by := _ENGLISH_RANK_BY.match(question, ranked_group.end())
    ):
        if metric := ENGLISH_METRIC.match(question, rank_by.end()):
            question = question[:rank_by.start()] + question[metric.end():]
    question = question.lower()
    groups = [
        " ".join(group.split())
        for labels in _ENGLISH_GROUP.findall(question)
        for group in re.split(_ENGLISH_GROUP_SEPARATOR, labels)
    ]
    for prefix in _ENGLISH_SHARE_GROUP.findall(question):
        prefix_groups = [" ".join(group.split()) for group in re.split(_ENGLISH_GROUP_SEPARATOR, prefix)]
        if any(group in ENGLISH_GROUPS for group in prefix_groups):
            groups.extend(prefix_groups)
    return tuple(groups)


def _payload_filters(value: Any) -> tuple[QueryFilter, ...]:
    if not isinstance(value, (list, tuple)):
        return ()
    filters = []
    for item in value:
        if isinstance(item, dict):
            parsed = QueryFilter.from_dict(item)
            if parsed:
                if parsed.field in DIMENSION_FILTER_COLUMNS:
                    if parsed.operator != "=":
                        continue
                    parsed = replace(parsed, value=dimension_filter_value(parsed.field, parsed.value))
                filters.append(parsed)
    return tuple(filters)


def _merge_filters(*groups: tuple[QueryFilter, ...]) -> tuple[QueryFilter, ...]:
    merged: dict[str, QueryFilter] = {}
    for group in groups:
        for item in group:
            merged[item.field] = item
    return tuple(merged.values())


def _normalize_many(value: Any, aliases: dict[str, str]) -> tuple[str, ...]:
    # QuerySpec.to_dict() preserves tuples, while JSON model payloads use lists.
    # Accept both so a spec can round-trip through the in-memory conversation store.
    if not isinstance(value, (list, tuple)):
        return ()
    normalized = []
    for item in value:
        key = str(item).strip().lower()
        if key in aliases:
            normalized.append(aliases[key])
    return _unique(normalized)


def _normalize_metric(value: Any) -> str | None:
    if value is None:
        return None
    return _METRIC_ALIASES.get(str(value).strip().lower())


def _detect_analysis_type(question: str) -> str | None:
    text = question.lower().replace(" ", "")
    if any(token in text for token in ("贡献来源", "主要贡献", "增长贡献", "拉动", "驱动")):
        return "contribution"
    if (
        any(token in text for token in ("占比", "份额", "构成", "销售结构"))
        or _ENGLISH_SHARE_PHRASE.search(question)
        or any(_ENGLISH_SHARE_AFTER_METRIC.match(question, match.end()) for match in ENGLISH_METRIC.finditer(question))
    ):
        return "share"
    return None


def _normalize_analysis_type(value: Any) -> str | None:
    normalized = str(value or "").strip().lower()
    return normalized if normalized in {"aggregate", "contribution"} else None


def _detect_comparison(question: str) -> str | None:
    text = question.lower().replace(" ", "")
    if "同比" in text or "去年同期" in text or re.search(
        r"\b(?:yoy|year[- ]over[- ]year)\b", question, re.IGNORECASE | re.ASCII
    ):
        return "yoy"
    if any(token in text for token in ("环比", "前一周期", "上一周期", "上期")) or re.search(
        r"\b(?:mom|month[- ]over[- ]month|period[- ]over[- ]period)\b", question, re.IGNORECASE | re.ASCII
    ):
        return "mom"
    return None


def _normalize_comparison(value: Any) -> str | None:
    normalized = str(value or "").strip().lower()
    return normalized if normalized in {"mom", "yoy"} else None


def _can_default_to_gmv(question: str, dimensions: tuple[str, ...]) -> bool:
    text = question.lower()
    ranking_default = bool(dimensions) and any(token in text for token in ("top", "最高", "排名", "排行", "哪些"))
    trend_default = bool({"order_date", "order_month"}.intersection(dimensions)) and any(
        token in text for token in ("销售", "成交", "流水", "趋势")
    )
    return ranking_default or trend_default


def _is_ranking_question(question: str) -> bool:
    text = question.lower().replace(" ", "")
    return any(marker in text for marker in _RANKING_MARKERS)


def _extract_limit(question: str) -> int | None:
    match = re.search(r"(?:top|前)\s*(\d+)", question.lower())
    return max(1, min(int(match.group(1)), 200)) if match else None


def _optional_string(value: Any) -> str | None:
    text = str(value or "").strip()
    return text or None


def _unique(values: Iterable[str]) -> tuple[str, ...]:
    return tuple(dict.fromkeys(values))
