from __future__ import annotations

from math import isfinite
from typing import Any

from ecommerce_agent.capabilities import english_metric_or_group_follow_up
from ecommerce_agent.dimension_filters import ENGLISH_DIMENSION_VALUES, english_filter_follow_up
from ecommerce_agent.semantic import (
    DIMENSION_RESULT_COLUMNS,
    METRIC_RESULT_COLUMNS,
    SUPPORTED_DIMENSIONS,
    SUPPORTED_METRICS,
    USER_METRICS,
    QuerySpec,
    build_query_spec,
    metrics_in_question_order,
)
from ecommerce_agent.time_intelligence import (
    SALES_COMPARISON_METRICS,
    campaign_match,
    explicit_calendar_year,
    is_time_only_question,
    parse_time_intent,
)


def build_fallback_analysis(
    question: str, intent: str, rows: list[dict[str, Any]], language: str, query_spec: dict[str, Any] | None = None
) -> str:
    if language == "zh":
        return build_chinese_analysis(question, intent, rows, query_spec)
    return build_english_analysis(question, intent, rows, query_spec)


def is_usable_analysis(text: str, language: str) -> bool:
    stripped = text.strip()
    minimum_length = 16 if language == "zh" else 30
    if len(stripped) < minimum_length:
        return False
    if stripped.endswith(("（", "(", "[", "【", "：", ":", "，", ",", "；", ";", "、")):
        return False
    for opening, closing in (("（", "）"), ("(", ")"), ("[", "]"), ("【", "】")):
        if stripped.count(opening) != stripped.count(closing):
            return False
    incomplete_endings = ("例如", "包括", "分别为", "如下", "其中", "以及", "因为", "因此为")
    return not stripped.endswith(incomplete_endings)


def build_chinese_analysis(
    question: str, intent: str, rows: list[dict[str, Any]], query_spec: dict[str, Any] | None = None
) -> str:
    # A month follow-up can repeat the metric while omitting the year resolved by the plan.
    reuse_context = is_time_only_question(question) or parse_time_intent(question).calendar_month is not None
    spec = build_query_spec(question, query_spec, inherited=query_spec if reuse_context else None)
    if not rows:
        if campaign_match(spec.time_range or ""):
            return f"现有数据在{spec.time_range}当天未返回符合查询条件的记录。"
        period = parse_time_intent(spec.time_range or question)
        if period.calendar_quarter or (period.calendar_month and (period.calendar_year or period.relative_month_year)):
            return f"现有数据中没有{period.label}符合查询条件的记录。"
        year = explicit_calendar_year(spec.time_range or question)
        if year is not None:
            return f"现有数据中没有 {year} 年符合查询条件的记录。"
        if intent == "inventory_planning":
            return "按当前趋势预测和安全库存假设，没有商品需要补货。建议仍结合在途库存、采购提前期和活动计划复核。"
        if spec.time_range:
            return f"{spec.time_range}没有符合查询条件的数据。"
        return "这次查询没有返回数据。建议先放宽时间范围或确认筛选条件是否过窄。"

    first = rows[0]
    if "share_pct" in first and (spec.analysis_type == "share" or (query_spec or {}).get("analysis_type") == "share"):
        if first["share_pct"] is None:
            return "查询范围内的销售额合计为 0 元，无法计算销售额占比。"
        dimension = spec.dimensions[0]
        column = DIMENSION_RESULT_COLUMNS[dimension]
        shares = "、".join(f"「{row[column]}」 {row['share_pct']:.2f}%" for row in rows[:3])
        return f"按{SUPPORTED_DIMENSIONS[dimension]}统计，{shares}，占比以查询范围内的全部销售额为分母。"
    if "recommended_restock" in first:
        total_restock = sum(number_or_zero(row.get("recommended_restock")) for row in rows)
        top_rows = [row for row in rows if number_or_zero(row.get("recommended_restock")) > 0][:3]
        top_items = "、".join(
            f"{row.get('product_name')} {format_int(row.get('recommended_restock'))} 件" for row in top_rows
        ) or "暂无需要补货的商品"
        return (
            f"按最近 {spec.training_window_days or 90} 天逐日 paid 销量趋势估算，"
            f"{first.get('forecast_start')} 至 {first.get('forecast_end')} 共有 {len(rows)} 个商品需要补货，"
            f"建议补货合计约 {format_int(total_restock)} 件。"
            f"建议补货量最高的商品为：{top_items}。"
            f"该结果按 {spec.safety_stock_days or 7} 天安全库存计算，并假设在途库存和采购提前期为 0；"
            "它是基线计划，不是确定采购指令，实际下单前应补充在途库存、采购提前期和目标服务水平。"
        )
    if "gmv_change" in first and spec.dimensions:
        change = number_or_zero(first.get("gmv_change"))
        effect = "拉动" if change >= 0 else "拖累"
        groups = [_chinese_group_label(row, spec.dimensions) for row in rows[:3]]
        return (
            f"{groups[0]}是当前排名第一的 GMV {effect}来源，"
            f"本期销售额 {format_money(first.get('current_gmv'))}，比较期 {format_money(first.get('previous_gmv'))}，"
            f"增量 {format_money(change)}，占整体净增量约 {number_or_zero(first.get('contribution_pct')):.2f}%。"
            f"按增量排序，前 {len(groups)} 组为{'、'.join(groups)}。建议同时关注负贡献项，区分增长来源与下滑拖累。"
        )
    if intent == "sales_overview" and not spec.dimensions and has_sales_comparison_results(first):
        return _build_chinese_sales_overview(question, first, spec)
    if len(spec.metrics) > 1:
        return _build_chinese_metric_summary(question, rows, spec)

    if "order_month" in first and not any(
        column in first for dimension, column in DIMENSION_RESULT_COLUMNS.items() if dimension != "order_month"
    ):
        metrics = spec.metrics or tuple(metric for metric, column in METRIC_RESULT_COLUMNS.items() if column in first)
        if metrics:
            metric = metrics[0]
            metric_column = METRIC_RESULT_COLUMNS[metric]
            peak = max(rows, key=lambda row: number_or_zero(row.get(metric_column)))
            period = spec.time_range or "所查询周期"
            monthly_summary = f"{period}共返回 {len(rows)} 个月的{SUPPORTED_METRICS[metric]}数据。"
            if metric in {"gmv", "orders", "units"}:
                total = sum(number_or_zero(row.get(metric_column)) for row in rows)
                monthly_summary = f"{period}累计{SUPPORTED_METRICS[metric]}为 {format_metric_value(metric, total)}。"
            return (
                monthly_summary
                + f"峰值出现在 {str(peak['order_month'])[:7]}，当月指标值为 {format_metric_value(metric, peak.get(metric_column))}。"
            )

    if "order_date" in first and spec.metrics and len(spec.dimensions) <= 1:
        metric = spec.metrics[0]
        metric_column = METRIC_RESULT_COLUMNS[metric]
        total = sum(number_or_zero(row.get(metric_column)) for row in rows)
        peak = max(rows, key=lambda row: number_or_zero(row.get(metric_column)))
        return (
            f"{spec.time_range or '当前周期'}累计{SUPPORTED_METRICS[metric]}为 {format_metric_value(metric, total)}。"
            f"峰值出现在 {peak.get('order_date')}，当日指标值为 {format_metric_value(metric, peak.get(metric_column))}。"
            "建议结合活动日和渠道进一步解释峰值来源。"
        )

    if "repurchase_rate_pct" in first:
        if spec.dimensions:
            group = _chinese_group_label(first, spec.dimensions)
            direction = "最低" if spec.sort_direction == "asc" else "最高"
            return (
                f"按当前口径，{group}的复购率{direction}，为 "
                f"{number_or_zero(first.get('repurchase_rate_pct')):.2f}%。购买用户 {format_int(first.get('paid_users'))} 人，"
                f"其中复购用户 {format_int(first.get('repeat_users'))} 人。"
                "同一用户在同一分组内至少产生 2 个不同的已支付订单才算复购，"
                "排名时需要同时关注购买用户数，避免小样本放大。"
            )
        return (
            f"当前口径下付费用户数为 {format_int(first.get('paid_users'))} 人，其中复购用户 "
            f"{format_int(first.get('repeat_users'))} 人，复购率为 {number_or_zero(first.get('repurchase_rate_pct')):.2f}%。"
            "建议继续按商品、会员等级、渠道或地区拆分。"
        )

    primary_metric = spec.metrics[0] if spec.metrics else None
    if primary_metric and len(spec.dimensions) > 1:
        return _build_chinese_metric_summary(question, rows, spec)
    primary_dimension = spec.dimensions[0] if spec.dimensions else None
    if primary_metric and primary_dimension:
        metric_column = METRIC_RESULT_COLUMNS[primary_metric]
        dimension_column = DIMENSION_RESULT_COLUMNS[primary_dimension]
        if first.get(dimension_column) is not None and _finite_number(first.get(metric_column)) is not None:
            if spec.dimensions == ("vip_level",) and primary_metric in USER_METRICS and (
                "分布" in question or (primary_metric == "users" and spec.limit is None)
            ):
                distribution = "、".join(
                    f"{row[dimension_column]} {format_int(row[metric_column])} 人" for row in rows
                )
                return f"按会员等级统计的{SUPPORTED_METRICS[primary_metric]}为 {distribution}。"
            direction = "最高" if spec.sort_direction == "desc" else "最低"
            return (
                f"按{SUPPORTED_METRICS[primary_metric]}看，{SUPPORTED_DIMENSIONS[primary_dimension]}"
                f"「{first.get(dimension_column)}」排名{direction}，指标值为 {format_metric_value(primary_metric, first.get(metric_column))}。"
                f"结果已按 {metric_column} {spec.sort_direction.upper()} 排序，可在明细表继续查看其他{SUPPORTED_DIMENSIONS[primary_dimension]}。"
            )

    if intent == "product_analysis":
        product_summary = _build_chinese_product_summary(first)
        if product_summary:
            return product_summary

    if primary_metric and not primary_dimension:
        metric_column = METRIC_RESULT_COLUMNS.get(primary_metric)
        if metric_column in first:
            if _finite_number(first[metric_column]) is None:
                return f"{spec.time_range or '当前统计周期'}没有可用的{SUPPORTED_METRICS[primary_metric]}数据。"
            summary = (
                f"{spec.time_range or '当前统计周期'}的{SUPPORTED_METRICS[primary_metric]}为 "
                f"{format_metric_value(primary_metric, first.get(metric_column))}。"
            )
            if primary_metric in USER_METRICS:
                return summary
            return summary + "可以继续按商品、渠道、地区或日期拆分查看贡献。"

    if intent == "channel_analysis":
        top = first
        return (
            f"销售额最高的渠道是「{top.get('channel')}」，销售额 {format_money(top.get('gmv'))}，"
            f"订单量 {format_int(top.get('orders'))} 单，销量 {format_int(top.get('units'))} 件，"
            f"客单价约 {format_money(top.get('avg_order_value'))}。"
            "建议优先复盘该渠道的投放、人群和商品组合，再对比低销售额渠道的转化与客单价差异。"
        )

    if intent == "user_analysis":
        paid_users = format_int(first.get("paid_users"))
        repeat_users = format_int(first.get("repeat_users"))
        rate = number_or_zero(first.get("repurchase_rate_pct"))
        return (
            f"当前口径下付费用户数为 {paid_users} 人，其中复购用户 {repeat_users} 人，复购率为 {rate:.2f}%。"
            "如果这是核心运营指标，建议继续按会员等级、注册时间和渠道拆分，定位复购表现更好的用户群。"
        )

    return f"已根据问题「{question}」完成查询，共返回 {len(rows)} 行结果。建议查看结果表中的头部项，并继续按时间、地区或渠道做拆分。"


def _chinese_group_label(row: dict[str, Any], dimensions: tuple[str, ...]) -> str:
    groups = []
    for dimension in dimensions:
        name = row.get(DIMENSION_RESULT_COLUMNS[dimension])
        label = name if name is not None else "未标明"
        groups.append(f"{SUPPORTED_DIMENSIONS[dimension]}「{label}」")
    return " × ".join(groups)


def _build_chinese_metric_summary(question: str, rows: list[dict[str, Any]], spec: QuerySpec) -> str:
    metrics = metrics_in_question_order(question, spec.metrics)
    period = spec.time_range or "查询范围内"
    details = []
    if not spec.dimensions:
        for metric in metrics:
            value = _finite_number(rows[0].get(METRIC_RESULT_COLUMNS[metric]))
            label = SUPPORTED_METRICS[metric]
            details.append(f"{label}为 {format_metric_value(metric, value)}" if value is not None else f"{label}无可用数据")
        return f"{period}{'，'.join(details)}。"

    for metric in metrics:
        column = METRIC_RESULT_COLUMNS[metric]
        label = SUPPORTED_METRICS[metric]
        values = ((value, row) for row in rows if (value := _finite_number(row.get(column))) is not None)
        use_minimum = spec.sort_by == metric and spec.sort_direction == "asc"
        extreme = min if use_minimum else max
        best = extreme(values, key=lambda item: item[0], default=None)
        if best is None:
            details.append(f"{label}无可用数据。")
            continue
        value, row = best
        group = _chinese_group_label(row, spec.dimensions)
        direction = "最低" if use_minimum else "最高"
        details.append(f"{label}{direction}的是{group}，为 {format_metric_value(metric, value)}。")
    return f"{period}返回的 {len(rows):,} 组数据中，{''.join(details)}"


def _build_chinese_product_summary(row: dict[str, Any]) -> str:
    product = row.get("product_name")
    category = row.get("category")
    if product is not None:
        description = f"结果中的首个商品为「{product}」"
        details = [f"类目为「{category}」"] if category is not None else []
    elif category is not None:
        description = f"结果中的首个类目为「{category}」"
        details = []
    else:
        return ""
    for column, label, unit in (("gmv", "销售额", ""), ("units", "销量", " 件"), ("orders", "订单量", " 单")):
        value = _finite_number(row.get(column))
        if value is not None:
            details.append(f"{label} {format_metric_value(column, value)}{unit}")
    return "，".join([description, *details]) + "。"


def has_sales_comparison_results(row: dict[str, Any]) -> bool:
    return (
        ("current_gmv" in row and "previous_gmv" in row)
        or any(f"{metric}_change_pct" in row for metric in SALES_COMPARISON_METRICS)
    )


def _sales_comparison_numbers(row: dict[str, Any], metric: str) -> tuple[float | None, float | None, float | None]:
    change_pct = row.get(f"{metric}_change_pct")
    if metric == "gmv" and "gmv_change_pct" not in row:
        change_pct = row.get("change_pct", row.get("gmv_mom_pct"))
    return (
        _finite_number(row.get(f"current_{metric}")),
        _finite_number(row.get(f"previous_{metric}")),
        _finite_number(change_pct),
    )


def _build_chinese_sales_overview(question: str, row: dict[str, Any], spec: QuerySpec) -> str:
    time_intent = parse_time_intent(spec.time_range or question)
    comparison = spec.comparison or parse_time_intent(question).comparison
    comparison_label, comparison_period = (
        ("同比", "去年同期") if comparison == "yoy" else ("环比", "前一周期")
    )
    metrics = metrics_in_question_order(question, spec.metrics) or ("gmv",)
    summaries = []
    for metric in metrics:
        label = "销售额" if metric == "gmv" else SUPPORTED_METRICS[metric]
        unit = {"orders": " 单", "units": " 件"}.get(metric, "")
        current, previous, change_pct = _sales_comparison_numbers(row, metric)
        if current is None:
            current_summary = f"{time_intent.label}没有可用的{label}数据。"
        else:
            current_summary = f"{time_intent.label}{label}为 {format_metric_value(metric, current)}{unit}。"
        if previous is None:
            comparison_summary = f"缺少{comparison_period}的{label}数据，无法计算{comparison_label}。"
        else:
            comparison_summary = f"{comparison_period}{label}为 {format_metric_value(metric, previous)}{unit}。"
            if previous == 0:
                comparison_summary += f"比较基数为零，无法计算{comparison_label}。"
            elif current is None or change_pct is None:
                comparison_summary += f"现有数据无法计算{comparison_label}。"
            elif change_pct == 0:
                comparison_summary += f"{label}{comparison_label}持平。"
            else:
                direction = "增长" if change_pct > 0 else "下降"
                comparison_summary += f"{label}{comparison_label}{direction} {abs(change_pct):.2f}%。"
        summaries.append(current_summary + comparison_summary)
    if metrics != ("gmv",) or _finite_number(row.get("current_gmv")) is None:
        return "".join(summaries)

    metrics = []
    for column, label, unit in (("current_orders", "订单量", "单"), ("current_units", "销量", "件")):
        value = _finite_number(row.get(column))
        if value is not None:
            metrics.append(f"{label} {format_int(value)} {unit}")
    aov = _finite_number(row.get("current_avg_order_value"))
    if aov is not None:
        metrics.append(f"客单价约 {format_money(aov)}")
    metrics_summary = f"本期{'，'.join(metrics)}。" if metrics else ""
    return "".join(summaries) + metrics_summary


def _finite_number(value: Any) -> float | None:
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return number if isfinite(number) else None


_ENGLISH_METRICS = {
    "gmv": ("GMV", "currency"),
    "orders": ("Order count", "count"),
    "refunded_orders": ("Refunded order count", "count"),
    "units": ("Quantity sold", "count"),
    "avg_order_value": ("Average order value", "currency"),
    "users": ("User count", "count"),
    "registered_users": ("New registration count", "count"),
    "paid_users": ("Purchasing customer count", "count"),
    "repeat_users": ("Repeat customer count", "count"),
    "repurchase_rate_pct": ("Repurchase rate", "percent"),
    "current_gmv": ("Current GMV", "currency"),
    "previous_gmv": ("Comparison period GMV", "currency"),
    "gmv_change": ("GMV change", "currency"),
    "change_pct": ("GMV change", "percent"),
    "contribution_pct": ("Share of net GMV change", "percent"),
    "share_pct": ("Share of total GMV", "percent"),
    "stock": ("Quantity in stock", "count"),
    "recommended_restock": ("Recommended restock quantity", "count"),
}

_ENGLISH_GROUPS = {
    "channel": ("channel", ENGLISH_DIMENSION_VALUES["channel"]),
    "area": ("region", ENGLISH_DIMENSION_VALUES["area"]),
    "category": ("category", ENGLISH_DIMENSION_VALUES["category"]),
    "vip_level": ("membership tier", ENGLISH_DIMENSION_VALUES["vip_level"]),
    "product_name": ("product", {}),
    "order_date": ("date", {}),
    "order_month": ("month", {}),
}


_ENGLISH_QUARTER_YEARS = {"前年": "the year before last", "去年": "last year", "今年": "this year", "明年": "next year"}


def build_english_analysis(
    question: str, intent: str, rows: list[dict[str, Any]], query_spec: dict[str, Any] | None = None
) -> str:
    time_range = (query_spec or {}).get("time_range") or question
    period = parse_time_intent(time_range)
    quarter = None
    if period.calendar_quarter:
        year = _ENGLISH_QUARTER_YEARS[period.relative_quarter_year] if period.relative_quarter_year else period.calendar_year
        quarter = f"Q{period.calendar_quarter} {year}"
    if not rows:
        if quarter:
            return f"The available data has no records matching the query for {quarter}."
        year = explicit_calendar_year(time_range)
        if year is not None:
            return f"The available data has no records matching the query for {year}."
        return "The query returned no rows. Try widening the time range or relaxing the filters."
    first = rows[0]
    if intent == "sales_overview" and not (query_spec or {}).get("dimensions") and has_sales_comparison_results(first):
        context_only = (
            is_time_only_question(question)
            or english_filter_follow_up(question) is not None
            or english_metric_or_group_follow_up(question) is not None
        )
        spec = build_query_spec(question, query_spec, inherited=query_spec if context_only else None)
        return _build_english_sales_comparison(question, first, spec, quarter or "the current period")

    group_columns = [column for column in _ENGLISH_GROUPS if column in first]
    trend = group_columns in (["order_date"], ["order_month"])
    primary_metric = next((column for column in _ENGLISH_METRICS if _finite_number(first.get(column)) is not None), None)
    if group_columns == ["vip_level"] and primary_metric in USER_METRICS and len(rows) > 1:
        tiers = ENGLISH_DIMENSION_VALUES["vip_level"]
        counts = [
            f"{tiers.get(row['vip_level'], row['vip_level'])} {value:,.0f}"
            for row in rows
            if (value := _finite_number(row.get(primary_metric))) is not None
        ]
        if len(counts) == len(rows):
            period_label = f" in {quarter}" if quarter else ""
            return f"{_ENGLISH_METRICS[primary_metric][0]} by membership tier{period_label}: {', '.join(counts)}."
    if trend and primary_metric and len(rows) > 1:
        numeric_rows = (row for row in rows if _finite_number(row.get(primary_metric)) is not None)
        first = max(numeric_rows, key=lambda row: _finite_number(row[primary_metric]))

    details = []
    for column, (label, kind) in _ENGLISH_METRICS.items():
        value = _finite_number(first.get(column))
        if value is None:
            continue
        if kind == "currency":
            formatted = f"CNY {value:,.2f}"
        elif kind == "percent":
            formatted = f"{value:,.2f}%"
        else:
            formatted = f"{value:,.0f}"
        details.append(f"{label} was {formatted}")

    if not details:
        if set(_ENGLISH_METRICS).intersection(first):
            return f"The query returned no usable metric values for {quarter or 'the selected scope'}."
        return f"The query returned {len(rows):,} result{'s' if len(rows) != 1 else ''}. See the results table for details."

    groups = [
        f"{label} {translations.get(str(first[column]), str(first[column]))}"
        for column, (label, translations) in _ENGLISH_GROUPS.items() if first.get(column) is not None
    ]
    scope = f" for {', '.join(groups)}" if groups else ""
    if quarter:
        scope += f" in {quarter}"
    summary = f"{'. '.join(details)}{scope}."
    if len(rows) == 1:
        return summary
    if trend:
        return f"{summary} This period had the highest {_ENGLISH_METRICS[primary_metric][0]} among the {len(rows):,} periods returned."
    return f"{summary} The results table includes {len(rows):,} groups."


def _build_english_sales_comparison(
    question: str, row: dict[str, Any], spec: QuerySpec, current_period: str
) -> str:
    year_over_year = spec.comparison == "yoy"
    comparison_period = "the same period last year" if year_over_year else "the previous period"
    comparison_label = "year over year" if year_over_year else "from the previous period"
    summaries = []
    for metric in metrics_in_question_order(question, spec.metrics) or ("gmv",):
        label, kind = _ENGLISH_METRICS[metric]
        current, previous, change_pct = _sales_comparison_numbers(row, metric)
        if current is None:
            summaries.append(f"{label} was unavailable for {current_period}.")
        else:
            current_value = f"CNY {current:,.2f}" if kind == "currency" else f"{current:,.0f}"
            summaries.append(f"{label} was {current_value} for {current_period}.")
        if previous is None:
            summaries.append(f"{label} was unavailable for {comparison_period}.")
        else:
            previous_value = f"CNY {previous:,.2f}" if kind == "currency" else f"{previous:,.0f}"
            summaries.append(f"{label} was {previous_value} for {comparison_period}.")
        if previous == 0:
            summaries.append(f"A zero baseline prevents calculating the percentage change in {label}.")
        elif current is None or previous is None or change_pct is None:
            summaries.append(f"The percentage change in {label} is unavailable.")
        elif change_pct == 0:
            summaries.append(f"{label} was unchanged {comparison_label}.")
        else:
            direction = "increased" if change_pct > 0 else "decreased"
            summaries.append(f"{label} {direction} by {abs(change_pct):.2f}% {comparison_label}.")
    return " ".join(summaries)


def format_money(value: Any) -> str:
    amount = number_or_zero(value)
    if abs(amount) >= 10_000:
        return f"{amount / 10_000:.2f} 万元"
    return f"{amount:.2f} 元"


def format_int(value: Any) -> str:
    return f"{int(number_or_zero(value)):,}"


def format_metric_value(metric: str, value: Any) -> str:
    if metric in {"gmv", "avg_order_value"}:
        return format_money(value)
    if metric == "repurchase_rate":
        return f"{number_or_zero(value):.2f}%"
    return format_int(value)


def number_or_zero(value: Any) -> float:
    if value is None:
        return 0.0
    try:
        return float(value)
    except (TypeError, ValueError):
        return 0.0
