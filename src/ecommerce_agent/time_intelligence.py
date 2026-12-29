from __future__ import annotations

import re
from dataclasses import dataclass

from ecommerce_agent.dimension_filters import DIMENSION_FILTER_COLUMNS, DIMENSION_FILTER_JOINS, dimension_filter_sql
from ecommerce_agent.language import ENGLISH_METRIC, ENGLISH_QUARTER_YEAR


SALES_COMPARISON_METRICS = frozenset({"gmv", "orders", "units", "avg_order_value"})


@dataclass(frozen=True)
class TimeIntent:
    window_days: int = 30
    comparison: str | None = "mom"
    label: str = "近 30 天"
    anchor_sql: str = "(SELECT max(order_date) FROM fact_orders)"
    calendar_period: str | None = None
    period_offset: int = 0
    campaign_day: tuple[int, int] | None = None
    campaign_year: int | None = None
    calendar_year: int | None = None
    explicit: bool = False
    calendar_month: int | None = None
    campaign_year_offset: int | None = None
    calendar_quarter: int | None = None
    relative_quarter_year: str | None = None
    relative_month_year: str | None = None

    @property
    def relative_calendar_year(self) -> str | None:
        return self.relative_quarter_year or self.relative_month_year


_RELATIVE_YEAR_OFFSETS = {"前年": -2, "去年": -1, "今年": 0, "明年": 1}
_RELATIVE_YEAR = r"(?P<relative_year>(?<!大)前年|去年|今年|明年)"
_CAMPAIGN_PATTERN = re.compile(
    rf"(?:(?:(?<!\d)(?P<year>[12]\d{{3}})\s*年?|{_RELATIVE_YEAR})\s*(?:的\s*)?)?"
    r"(?P<event>双\s*(?:十一|11)|(?<![\d近])618(?!\d|\s*[天日]))"
)


def campaign_match(question: str) -> re.Match[str] | None:
    return _CAMPAIGN_PATTERN.search(question)


_YEAR_PATTERN = re.compile(r"(?<!\d)([1-9]\d{3})\s*年(?!\s*[0-9０-９一二三四五六七八九十]+\s*月)")
_ENGLISH_YEAR = re.compile(r"\bin\s+([1-9]\d{3})\b(?![-/.]\d)", re.IGNORECASE)
_QUARTER_ORDINALS = "一二三四"
_NUMBERED_QUARTER = re.compile(
    r"(?<![a-z0-9０-９一二三四五六七八九十])(?:"
    r"q(?P<index_first>[1-4])\s+(?:(?:of\s+)?(?P<year_last>[1-9][0-9]{3})\b(?![-/.]\d)"
    # Permit a metric between Q3 and its year, but never join separate periods across 'and' or 'vs'.
    rf"|(?:(?:of|(?P<quarter_metric>{ENGLISH_METRIC.pattern}))\s+)?"
    rf"(?P<relative_last>{ENGLISH_QUARTER_YEAR})\b(?!\s+\d{{4}}))"
    r"|(?:(?P<year_first>[1-9][0-9]{3})\s*(?:年\s*(?:的\s*)?|-\s*)?"
    rf"|(?P<relative_first>{ENGLISH_QUARTER_YEAR})(?:['’]s)?\s+"
    rf"|{_RELATIVE_YEAR}\s*(?:的\s*)?)?"
    r"(?:第?\s*(?P<ordinal>[一二三四1-4])\s*季度|q(?P<index_last>[1-4])(?![a-z0-9]|\s+(?:of\s+)?\d{4})))",
    re.IGNORECASE,
)
_ENGLISH_RELATIVE = {
    "last month": "上个月",
    "this month": "本月",
    "last week": "上周",
    "this week": "本周",
    "last year": "去年",
    "this year": "今年",
    "yesterday": "昨天",
    "today": "今天",
    "this quarter": "本季度",
    "last quarter": "上季度",
}
_ROLLING_DAYS_PATTERN = re.compile(r"(?:近|最近)\s*(\d+)\s*(?:天|日)")
_CHINESE_MONTHS = ("一", "二", "三", "四", "五", "六", "七", "八", "九", "十", "十一", "十二")
_NUMBERED_MONTH = re.compile(
    r"(?<![\d零〇一二三四五六七八九十百两])(?:(?P<year>[1-9]\d{3})\s*年\s*"
    rf"|{_RELATIVE_YEAR}\s*(?:的\s*)?)?"
    rf"(?P<month>0?[1-9]|1[0-2]|{'|'.join(_CHINESE_MONTHS)})\s*月"
    r"(?!\s*份?\s*(?:[0-9０-９一二三四五六七八九十]|底|初|至|到))份?"
)
_OTHER_MONTH_SCOPE = re.compile(
    # A malformed year must not fall back to the latest occurrence of a bare month.
    r"(?:近|过去|未来|接下来|前|(?<!\d)(?![1-9]\d{3}\s*年)\d+\s*年)"
    r"\s*[0-9０-９一二三四五六七八九十]+\s*月"
)
_RELATIVE_PERIOD = re.compile(
    r"上(?:个)?月|本月|这个月|上周|上星期|本周|这周|这个星期|上季度|本季度|这个季度|去年|今年|昨天|今天"
)
_ENGLISH_DATE = re.compile(
    r"\b(?:" + "|".join(_ENGLISH_RELATIVE) + r"|(?:last|past) +(?P<days>\d+) +days?)\b"
)
_MAY_DATE_PREFIX = re.compile(
    r"\b(?:in|for|during|from|since|until|through|between|before|after|by|of|last|next|the|\d{4})$"
)
_MAY_REQUEST = re.compile(
    r"(?:(?:can|could|would|may) (?:you|i|we) )?(?:please )?(?:show|give|see|list|compare)(?: me| us)?"
    r"|(?:what|how(?: much| many)?) (?:about|is|are|was|were|did)"
)
_MAY_DATE_SUFFIX = re.compile(r"(?![a-z])|(?:by|for|in|from|of|per|across|on|and|or|vs|versus|compared)\b")
_MAY_MODAL_SUBJECT = re.compile(r"(?:i|we|you|he|she|it|they|there|an?|the|our|your|my|their)\b")
_MAY_METRIC_PREFIX = re.compile(r"(?:(?:total|overall|daily|weekly|paid|channel|product|category|regional) )+")
_MAY_METRIC_QUALIFIER = re.compile(
    r"(?:last|this|next|past|growth|breakdown|trends?|share|total|volume|report|please"
    r"|is|are|was|were|has|had|may)\b"
)
_UNSUPPORTED_DATE = re.compile(
    r"(?<!\d)\d{4}[-/.]\d{1,2}|[0-9０-９一二三四五六七八九十]+\s*月"
    r"|(?:近|最近|过去|未来|接下来)\s*[0-9０-９一二三四五六七八九十两]+\s*(?:个?月|周|年|天|日)"
    r"|(?:大前年|前年|明年|前天|明天|上半年|下半年|上个月底|月初|月底|上上周|上上个月)"
    r"|\b(?:last|past|next|previous|this|current)\s+(?:(?:\d+|[a-z]+)\s+)?(?:days?|weeks?|months?|quarters?|years?)\b"
    r"|\b(?:monday|tuesday|wednesday|thursday|friday|saturday|sunday)\b"
    r"|(?<![a-z0-9])q[0-9]+(?![a-z0-9])|[0-9０-９一二三四五六七八九十]+\s*季度"
    r"|\b(?:in|since|before|after|during|from)\s+\d{4}\b"
    r"|\b(?:january|february|march|april|june|july|august|september|october|november|december)\b"
    r"|\b\d{1,2}/\d{1,2}/\d{2,4}\b"
)


def explicit_calendar_year(question: str) -> int | None:
    remaining = _NUMBERED_QUARTER.sub(" ", question)
    match = _YEAR_PATTERN.search(remaining) or _ENGLISH_YEAR.search(remaining)
    return int(match[1]) if match else None


def _quarter_year(quarter: re.Match[str]) -> str | None:
    if relative := quarter["relative_first"] or quarter["relative_last"]:
        return {"this": "今年", "last": "去年", "next": "明年"}[relative.lower().split()[0]]
    return quarter["year_first"] or quarter["year_last"] or quarter["relative_year"]


def _calendar_year_parts(year: int | str | None) -> tuple[int | None, str | None]:
    if isinstance(year, str) and year in _RELATIVE_YEAR_OFFSETS:
        return None, year
    return (int(year) if year is not None else None), None


def is_time_only_question(question: str) -> bool:
    text = " ".join(question.strip().rstrip("？?。.!！").split()).lower()
    text = re.sub(r"^(?:那\s*|(?:what|how)\s+about\s+|and\s+)", "", text)
    text = re.sub(r"\s*呢$", "", text)
    if quarter := _NUMBERED_QUARTER.fullmatch(text.removeprefix("in ")):
        return not quarter["quarter_metric"]
    return any(pattern.fullmatch(text) for pattern in (
        _RELATIVE_PERIOD, _NUMBERED_MONTH, _ROLLING_DAYS_PATTERN, _ENGLISH_DATE, _ENGLISH_YEAR, _YEAR_PATTERN,
        _CAMPAIGN_PATTERN,
    ))


def needs_time_clarification(question: str) -> bool:
    return time_scope_issue(question) is not None


def _mentions_may_as_month(text: str) -> bool:
    # Check each occurrence separately: "May I see sales in May?" contains both uses.
    for match in re.finditer(r"\bmay\b", text):
        before, after = text[:match.start()].rstrip(), text[match.end():].lstrip()
        if _MAY_DATE_PREFIX.search(before) or _MAY_REQUEST.fullmatch(before):
            return True
        if _MAY_DATE_SUFFIX.match(after) or _ENGLISH_DATE.match(after):
            return True
        if before and not re.search(r"\b(?:how(?: much| many)?|what|when|where|why)$", before):
            # Do not search past a possible verb in "the report may include sales".
            prefix = _MAY_METRIC_PREFIX.match(after)
            if ENGLISH_METRIC.match(after, prefix.end() if prefix else 0):
                return True
            continue
        if _MAY_MODAL_SUBJECT.match(after):
            continue
        # A leading May can qualify a whole phrase, e.g. "May monthly sales revenue".
        # A predicate after that phrase can instead signal "May sales revenue grow?"
        metric = ENGLISH_METRIC.search(after)
        if not metric:
            continue
        tail = after[metric.end():].lstrip()
        while next_metric := ENGLISH_METRIC.match(tail):
            tail = tail[next_metric.end():].lstrip()
        if _MAY_DATE_SUFFIX.match(tail) or _MAY_METRIC_QUALIFIER.match(tail):
            return True
        # Ambiguous standalone headings should not silently query all history.
        if before or text.endswith(("?", "？")) or re.match(r"(?:be|have|not)\b", tail):
            continue
        if not parse_time_intent(tail).explicit:
            return True
    return False


def time_scope_issue(question: str) -> str | None:
    text = " ".join(question.lower().split())
    if _mentions_may_as_month(text):
        return "unsupported"
    # Count an event, quarter or month together with its attached year.
    without_campaigns, campaign_count = _CAMPAIGN_PATTERN.subn(" ", text)
    quarter = _NUMBERED_QUARTER.search(without_campaigns)
    other_scopes, quarter_count = _NUMBERED_QUARTER.subn(" ", without_campaigns)
    if _OTHER_MONTH_SCOPE.search(other_scopes):
        return "unsupported"
    other_scopes, month_count = _NUMBERED_MONTH.subn(" ", other_scopes)
    other_periods = re.sub(r"同比\s*去年(?:同期)?|去年\s*同比|去年同期", "", other_scopes)
    named_count = campaign_count + quarter_count + month_count
    if named_count and _RELATIVE_PERIOD.search(other_periods):
        return "unsupported"
    explicit_count = named_count + sum(
        len(pattern.findall(other_scopes))
        for pattern in (_ENGLISH_DATE, _ENGLISH_YEAR, _YEAR_PATTERN, _ROLLING_DAYS_PATTERN)
    )
    if explicit_count > 1:
        return "unsupported"
    remaining = _ENGLISH_YEAR.sub("", _ENGLISH_DATE.sub("", other_scopes))
    remaining = _ROLLING_DAYS_PATTERN.sub("", remaining)
    if _UNSUPPORTED_DATE.search(remaining):
        return "unsupported"
    return "quarter_year" if quarter and not _quarter_year(quarter) else None


def parse_time_intent(
    question: str, *, inherited_quarter_year: int | str | None = None, inherited_month_year: int | str | None = None
) -> TimeIntent:
    # Resolve the year attached to a quarter before translating standalone English dates.
    quarter = _NUMBERED_QUARTER.search(question)
    english_text = " ".join(question.lower().split())
    english_date = _ENGLISH_DATE.search(english_text)
    if english_date:
        translated = f"近 {english_date['days']} 天" if english_date["days"] else _ENGLISH_RELATIVE[english_date[0]]
        question = f"{translated} {question}"
    text = re.sub(r"\s+", "", question.lower())
    day_match = _ROLLING_DAYS_PATTERN.search(text)
    calendar_quarter = None
    relative_quarter_year = None
    if quarter and (year := _quarter_year(quarter) or inherited_quarter_year):
        calendar_year, relative_quarter_year = _calendar_year_parts(year)
        ordinal = quarter["ordinal"]
        calendar_quarter = (
            _QUARTER_ORDINALS.index(ordinal) + 1
            if ordinal and ordinal in _QUARTER_ORDINALS
            else int(ordinal or quarter["index_first"] or quarter["index_last"])
        )
    else:
        calendar_year = explicit_calendar_year(question)
    month_match = None if _OTHER_MONTH_SCOPE.search(question) else _NUMBERED_MONTH.search(question)
    calendar_month = None
    relative_month_year = None
    if month_match:
        month = month_match["month"]
        calendar_month = int(month) if month.isdecimal() else _CHINESE_MONTHS.index(month) + 1
        calendar_year, relative_month_year = _calendar_year_parts(
            month_match["year"] or month_match["relative_year"] or calendar_year or inherited_month_year
        )
    explicit = True
    calendar_period: str | None = None
    period_offset = 0
    event = campaign_match(question)
    campaign_day = None
    campaign_year = None
    campaign_year_offset = None
    if event:
        name = "618" if event["event"] == "618" else "双十一"
        campaign_day = (6, 18) if name == "618" else (11, 11)
        campaign_year = int(event["year"]) if event["year"] else None
        relative_year = event["relative_year"]
        days, label = 1, name
        if campaign_year is not None:
            label = f"{campaign_year}年{name}"
        elif relative_year is not None:
            campaign_year_offset = _RELATIVE_YEAR_OFFSETS[relative_year]
            label = f"{relative_year}{name}"
    elif calendar_quarter:
        year_prefix = relative_quarter_year or f"{calendar_year}年"
        days, label = 90, f"{year_prefix}第{_QUARTER_ORDINALS[calendar_quarter - 1]}季度"
        calendar_period = "quarter"
    elif calendar_month:
        year_prefix = relative_month_year or (f"{calendar_year}年" if calendar_year else "")
        days, label = 30, f"{year_prefix}{calendar_month}月"
        calendar_period = "month"
    elif calendar_year:
        days, label = 365, f"{calendar_year}年"
        calendar_period = "year"
    elif day_match:
        days = max(1, min(int(day_match.group(1)), 366))
        label = f"近 {days} 天"
    elif "上周" in text or "上星期" in text:
        days, label = 7, "上周"
        calendar_period = "week"
        period_offset = -1
    elif "本周" in text or "这周" in text or "这个星期" in text:
        days, label = 7, "本周"
        calendar_period = "week"
    elif "本月" in text or "这个月" in text:
        days, label = 30, "本月"
        calendar_period = "month"
    elif "上月" in text or "上个月" in text:
        days, label = 30, "上个月"
        calendar_period = "month"
        period_offset = -1
    elif "去年" in text and "去年同期" not in text:
        days, label = 365, "去年"
        calendar_period, period_offset = "year", -1
    elif "上季度" in text or "本季度" in text or "这个季度" in text:
        days, label = 90, "上季度" if "上季度" in text else "本季度"
        calendar_period, period_offset = "quarter", -1 if label == "上季度" else 0
    elif "昨天" in text or "今天" in text:
        days, label = 1, "昨天" if "昨天" in text else "今天"
        calendar_period, period_offset = "day", -1 if label == "昨天" else 0
    elif "今年" in text or "年度" in text:
        days, label = 365, "今年"
        calendar_period = "year"
    else:
        days, label = 30, "近 30 天"
        explicit = False

    if "同比" in text or "去年同期" in text:
        comparison = "yoy"
    elif any(token in text for token in ("环比", "对比", "相比", "增长", "变化")):
        comparison = "mom"
    else:
        comparison = None
    return TimeIntent(
        window_days=days, comparison=comparison, label=label, calendar_period=calendar_period,
        period_offset=period_offset, campaign_day=campaign_day, campaign_year=campaign_year,
        calendar_year=calendar_year, explicit=explicit, calendar_month=calendar_month,
        campaign_year_offset=campaign_year_offset, calendar_quarter=calendar_quarter,
        relative_quarter_year=relative_quarter_year, relative_month_year=relative_month_year,
    )


def build_period_sql(time_intent: TimeIntent) -> str:
    """Return reusable current/comparison predicates anchored to dataset max date."""
    current, comparison = build_period_predicates(time_intent)
    return f"current_period: {current}\ncomparison_period: {comparison}"


def build_period_predicates(time_intent: TimeIntent, date_column: str = "o.order_date") -> tuple[str, str]:
    """Build current and comparison predicates for reusable dimensional analysis."""
    anchor_year = "EXTRACT(YEAR FROM end_date)::int"
    if time_intent.campaign_day:
        month, day = time_intent.campaign_day
        if time_intent.campaign_year is not None:
            event_date = f"make_date({time_intent.campaign_year}, {month}, {day})"
        elif time_intent.campaign_year_offset is not None:
            year = f"{anchor_year} + ({time_intent.campaign_year_offset})"
            event_date = f"make_date({year}, {month}, {day})"
        else:
            this_year = f"make_date({anchor_year}, {month}, {day})"
            previous_year = f"make_date({anchor_year} - 1, {month}, {day})"
            event_date = f"(CASE WHEN {this_year} <= end_date THEN {this_year} ELSE {previous_year} END)"
        interval = "1 year" if time_intent.comparison == "yoy" else "1 day"
        return f"{date_column} = {event_date}", f"{date_column} = ({event_date} - INTERVAL '{interval}')::date"
    days = time_intent.window_days
    anchor = "end_date"
    if time_intent.calendar_month or time_intent.calendar_year or time_intent.relative_calendar_year:
        month = time_intent.calendar_month or 1 + 3 * ((time_intent.calendar_quarter or 1) - 1)
        year = time_intent.calendar_year
        if relative_year := time_intent.relative_calendar_year:
            year = f"{anchor_year} + ({_RELATIVE_YEAR_OFFSETS[relative_year]})"
        elif year is None:
            # Only a month with no year uses its latest occurrence in the dataset.
            year = f"{anchor_year} - CASE WHEN EXTRACT(MONTH FROM end_date) < {month} THEN 1 ELSE 0 END"
        anchor = f"make_date({year}, {month}, 1)"
    elif time_intent.period_offset:
        unit = "3 months" if time_intent.calendar_period == "quarter" else f"{abs(time_intent.period_offset)} {time_intent.calendar_period}"
        anchor = f"end_date - INTERVAL '{unit}'"
    if time_intent.calendar_period in {"day", "quarter"}:
        period = time_intent.calendar_period
        unit = "1 day" if period == "day" else "3 months"
        previous_interval = "1 year" if time_intent.comparison == "yoy" else unit
        start = f"date_trunc('{period}', {anchor})"
        previous = f"date_trunc('{period}', {anchor} - INTERVAL '{previous_interval}')"
        return (
            f"{date_column} >= {start}::date AND {date_column} < {start} + INTERVAL '{unit}'",
            f"{date_column} >= {previous}::date AND {date_column} < {previous} + INTERVAL '{unit}'",
        )
    if time_intent.calendar_period == "month":
        current = f"{date_column} >= date_trunc('month', {anchor})::date AND {date_column} < date_trunc('month', {anchor}) + INTERVAL '1 month'"
        comparison_anchor = f"{anchor} - INTERVAL '{'1 year' if time_intent.comparison == 'yoy' else '1 month'}'"
        comparison = f"{date_column} >= date_trunc('month', {comparison_anchor})::date AND {date_column} < date_trunc('month', {comparison_anchor}) + INTERVAL '1 month'"
    elif time_intent.calendar_period == "week":
        current = f"{date_column} >= date_trunc('week', {anchor})::date AND {date_column} < date_trunc('week', {anchor}) + INTERVAL '1 week'"
        comparison_anchor = f"{anchor} - INTERVAL '{'1 year' if time_intent.comparison == 'yoy' else '7 days'}'"
        comparison = f"{date_column} >= date_trunc('week', {comparison_anchor})::date AND {date_column} < date_trunc('week', {comparison_anchor}) + INTERVAL '1 week'"
    elif time_intent.calendar_period == "year":
        current = f"{date_column} >= date_trunc('year', {anchor})::date AND {date_column} < date_trunc('year', {anchor}) + INTERVAL '1 year'"
        comparison_anchor = f"{anchor} - INTERVAL '1 year'"
        comparison = f"{date_column} >= date_trunc('year', {comparison_anchor})::date AND {date_column} < date_trunc('year', {comparison_anchor}) + INTERVAL '1 year'"
    else:
        current = f"{date_column} BETWEEN end_date - INTERVAL '{days - 1} days' AND end_date"
        if time_intent.comparison == "yoy":
            comparison = f"{date_column} BETWEEN end_date - INTERVAL '{days + 364} days' AND end_date - INTERVAL '365 days'"
        else:
            comparison = f"{date_column} BETWEEN end_date - INTERVAL '{(days * 2) - 1} days' AND end_date - INTERVAL '{days} days'"
    return current, comparison


def build_sales_overview_sql(
    question: str,
    *,
    area_filter: str | None = None,
    time_intent: TimeIntent | None = None,
    dimension_filters: dict[str, str] | None = None,
    metrics: tuple[str, ...] = ("gmv",),
) -> tuple[str, TimeIntent]:
    intent = time_intent or parse_time_intent(question)
    current_predicate, comparison_predicate = build_period_predicates(intent)
    filters = dict(dimension_filters or {})
    if area_filter:
        filters["area"] = area_filter
    filter_joins = "\n  ".join(dict.fromkeys(DIMENSION_FILTER_JOINS[key] for key in filters if key in DIMENSION_FILTER_JOINS))
    filter_where = "".join(
        f" AND {dimension_filter_sql(field, value)}" for field, value in filters.items() if field in DIMENSION_FILTER_COLUMNS
    )
    period_totals = f"""
WITH bounds AS (
  SELECT max(order_date) AS end_date FROM fact_orders
), periods AS (
  SELECT
    SUM(o.amount) FILTER (WHERE {current_predicate}) AS current_gmv,
    COUNT(DISTINCT o.order_id) FILTER (WHERE {current_predicate}) AS current_orders,
    SUM(o.quantity) FILTER (WHERE {current_predicate}) AS current_units,
    SUM(o.amount) FILTER (WHERE {comparison_predicate}) AS previous_gmv,
    COUNT(DISTINCT o.order_id) FILTER (WHERE {comparison_predicate}) AS previous_orders,
    SUM(o.quantity) FILTER (WHERE {comparison_predicate}) AS previous_units
  FROM fact_orders o CROSS JOIN bounds
  {filter_joins}
  WHERE o.status = 'paid'{filter_where}
)
""".strip()
    # A covered period can have zero matching paid orders. An uncovered period has no baseline.
    coverage = f"""
coverage AS (
  SELECT EXISTS (SELECT 1 FROM fact_orders o WHERE {current_predicate}) AS current_available,
         EXISTS (SELECT 1 FROM fact_orders o WHERE {comparison_predicate}) AS previous_available
  FROM bounds
)
""".strip()
    measures = []
    gmv_overview = metrics == ("gmv",)
    selected_metrics = ("gmv", "orders", "units") if gmv_overview else metrics
    for metric in selected_metrics:
        for period in ("current", "previous"):
            expressions = {
                "gmv": f"COALESCE({period}_gmv, 0)",
                "orders": f"{period}_orders",
                "units": f"COALESCE({period}_units, 0)",
                "avg_order_value": f"{period}_gmv / NULLIF({period}_orders, 0)",
            }
            measures.append(f"CASE WHEN {period}_available THEN {expressions[metric]} END AS {period}_{metric}")

    covered_measures = f"""{period_totals}, {coverage}, measures AS (
  SELECT {', '.join(measures)}
  FROM periods CROSS JOIN coverage
)
""".strip()
    if gmv_overview:
        return f"""{covered_measures}, changes AS (
  SELECT *, ROUND((current_gmv - previous_gmv) / NULLIF(previous_gmv, 0) * 100, 2) AS change_pct
  FROM measures
)
SELECT current_gmv, current_orders, current_units, previous_gmv, previous_orders, previous_units,
       change_pct, change_pct AS gmv_mom_pct,
       ROUND(current_gmv / NULLIF(current_orders, 0), 2) AS current_avg_order_value
FROM changes
""".strip(), intent

    result = []
    for metric in metrics:
        current, previous = f"current_{metric}", f"previous_{metric}"
        if metric == "avg_order_value":
            result.extend((f"ROUND({current}, 2) AS {current}", f"ROUND({previous}, 2) AS {previous}"))
        else:
            result.extend((current, previous))
        result.append(f"ROUND(100.0 * ({current} - {previous}) / NULLIF({previous}, 0), 2) AS {metric}_change_pct")

    return f"""{covered_measures}
SELECT {', '.join(result)}
FROM measures
""".strip(), intent
