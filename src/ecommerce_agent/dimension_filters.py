from __future__ import annotations

import re
from collections.abc import Iterable, Mapping

from sqlglot import exp, parse_one
from sqlglot.errors import SqlglotError

from ecommerce_agent.language import ENGLISH_QUARTER_YEAR, detect_response_language


DIMENSION_FILTER_LABELS = {
    "area": "地区",
    "channel": "渠道",
    "category": "类目",
    "vip_level": "会员等级",
    "brand": "品牌",
}

DIMENSION_FILTER_COLUMNS = {
    "area": "r.area",
    "channel": "o.channel",
    "category": "p.category",
    "vip_level": "u.vip_level",
    "brand": "p.brand",
}

_FILTER_LABELS_EN = {
    "area": "Region",
    "channel": "Channel",
    "category": "Category",
    "vip_level": "Membership tier",
    "brand": "Brand",
}

ENGLISH_DIMENSION_VALUES = {
    "channel": {
        "搜索": "Search", "推荐": "Recommendations", "直播": "Livestream", "广告": "Advertising",
        "自然流量": "Organic traffic", "社群": "Community",
    },
    "area": {
        "华东": "East China", "华南": "South China", "华北": "North China", "西南": "Southwest China",
        "华中": "Central China", "西北": "Northwest China", "东北": "Northeast China",
    },
    "category": {
        "美妆个护": "Beauty and personal care", "家居日用": "Home essentials", "数码配件": "Electronics accessories",
        "食品饮料": "Food and beverages", "服饰鞋包": "Clothing, shoes and bags", "母婴玩具": "Baby products and toys",
        "运动户外": "Sports and outdoors", "图书文创": "Books and creative goods",
    },
    "vip_level": {"普通": "Standard", "银卡": "Silver", "金卡": "Gold", "黑金": "Black Gold"},
}

ENGLISH_GROUPS = {
    "channel": "channel",
    "channels": "channel",
    "category": "category",
    "categories": "category",
    "region": "area",
    "regions": "area",
    "product": "product",
    "products": "product",
    "sku": "product",
    "skus": "product",
    "membership tier": "vip_level",
    "membership tiers": "vip_level",
    "membership level": "vip_level",
    "membership levels": "vip_level",
    "vip level": "vip_level",
    "vip levels": "vip_level",
    "day": "order_date",
    "month": "order_month",
}
ENGLISH_TOP_GROUP = re.compile(
    rf"\btop(?:\s*\d+)?\s+({'|'.join(group.replace(' ', r'\s+') for group in ENGLISH_GROUPS)})\b",
    re.IGNORECASE | re.ASCII,
)

_FILTER_VALUE_LABELS_ZH = {
    "area": "{value}地区",
    "channel": "{value}渠道",
    "category": "「{value}」类目",
    "vip_level": "{value}会员",
    "brand": "「{value}」品牌",
}

DIMENSION_FILTER_JOINS = {
    "area": "JOIN dim_region r ON r.region_id = o.region_id",
    "category": "JOIN dim_product p ON p.product_id = o.product_id",
    "vip_level": "JOIN dim_user u ON u.user_id = o.user_id",
    "brand": "JOIN dim_product p ON p.product_id = o.product_id",
}

MEMBERSHIP_LEVELS = tuple(ENGLISH_DIMENSION_VALUES["vip_level"])

_LABELS = {
    "area": r"地区|区域|大区",
    "channel": r"(?:流量)?渠道",
    "category": r"商品类目|类目|品类",
    "vip_level": r"会员等级|VIP\s*等级|VIP\s*会员|会员|用户",
    "brand": r"商品品牌|品牌",
}
_VALUES = {
    "area": dict.fromkeys(("华东", "华南", "华北", "西南", "华中", "西北", "东北")),
    "channel": dict.fromkeys(("搜索", "推荐", "直播", "广告", "自然流量", "社群")),
    "category": {
        **dict.fromkeys(("美妆个护", "家居日用", "数码配件", "食品饮料", "服饰鞋包", "母婴玩具", "运动户外", "图书文创")),
        "美妆": "美妆个护",
        "个护": "美妆个护",
        "家居": "家居日用",
        "数码": "数码配件",
        "食品": "食品饮料",
        "服饰": "服饰鞋包",
        "母婴": "母婴玩具",
        "图书": "图书文创",
    },
    "vip_level": dict.fromkeys(MEMBERSHIP_LEVELS),
    "brand": dict.fromkeys(("云禾", "北桥", "鹿屿", "橙造", "拾光", "小满", "星野", "南枝", "青木", "朴作")),
}
_LABEL_REQUIRED = {"channel": {"搜索", "推荐", "广告"}, "vip_level": {"普通"}}
_QUOTED_VALUE = r'''[“「\x22](?P<value>[^”」\x22\r\n]+)[”」\x22]'''

_CHINESE_TIER_TIME = r"(?:最?近\s*\d+|[上这]个?|[本今昨去当])\s*[年月日天周季][份度]?|双十[一二]"
# Match the whole tier before looking for known substrings (白金卡 is not 金卡).
_CHINESE_TIER_FILTERS = (
    r"(?:会员等级|VIP\s*等级)\s*(?:为|是|等于|[:：=])\s*['‘]?(?P<value>[\u4e00-\u9fffA-Za-z0-9、]+?)"
    r"(?=的|会员|用户|按|在|且|各|[、和与](?:地区|区域|渠道|类目|品牌)|销售|订单|客单价|销量|复购|退款|GMV|"
    rf"{_CHINESE_TIER_TIME}|[^\w、]|$)",
    r"^\s*(?:会员等级|VIP\s*等级)\s*(?![的和与及各按]|分组|分布|统计|划分|排名|新增|注册|复购)"
    r"(?P<value>[\u4e00-\u9fff]{2,4}?)(?=的|会员)",
)
# Consume time, count and grouping phrases without backtracking into them as tiers.
_CHINESE_MEMBER_TIER = re.compile(
    r"(?:^|[\s，,、：:和与或]|\d\s*[年月日天周季][份度]?+)"
    rf"(?:{_CHINESE_TIER_TIME}|当前|目前|"
    r"请问?|帮我|查询?|统计|看看|查看|一下|换成|改成|的|全部|所有|全体|总共|一共|共有?|"
    r"有?多少[个名位]?|新增|注册|复购|付费|活跃|累计|各个?|每个?|按(?:[年月日天周季][份度]?)?|"
    r"(?:会员)?等级(?:为|是|等于)?|地区|区域|渠道|类目|品牌)*+"
    r"(?P<tier>[\u4e00-\u9fff]{2,4}?)\s*(?:的\s*)?会员(?!等级)"
)

_ENGLISH_VALUES = {
    field: {label.lower(): value for value, label in values.items()}
    for field, values in ENGLISH_DIMENSION_VALUES.items()
}
_ENGLISH_VALUES["area"]["north region"] = "华北"
_ENGLISH_VALUES["channel"].update({
    "live": "直播", "live stream": "直播", "recommendation": "推荐", "ads": "广告", "organic": "自然流量",
})
_ENGLISH_VALUES["category"].update({"beauty": "美妆个护", "personal care": "美妆个护"})
_ENGLISH_VALUES["vip_level"]["black-gold"] = "黑金"

_ENGLISH_FIELD_LABELS = {
    "area": r"regions?|areas?",
    "channel": r"(?:traffic\s+)?channels?",
    "category": r"(?:product\s+)?categor(?:y|ies)",
    "vip_level": r"(?:vip\s+)?members?|(?:membership|vip)\s+(?:tiers?|levels?)",
    "brand": r"brands?",
}
_ENGLISH_FIELD = "|".join(_ENGLISH_FIELD_LABELS.values())
_ENGLISH_TIME_REFERENCE = (
    rf"q[1-4]\s+(?:of\s+)?{ENGLISH_QUARTER_YEAR}|{ENGLISH_QUARTER_YEAR}(?:['’]s)?\s+q[1-4]|"
    r"(?:last|past|this|next|current|previous)\s+(?:\w+\s+)?(?:days?|weeks?|months?|quarters?|years?)"
    r"|today|yesterday|tomorrow|q[1-4]|january|february|march|april|may|june|july|august"
    r"|september|october|november|december|\d{4}"
)
_MEMBER_PREPOSITION = r"(?:from|of|to)(?=\s+(?:[\w-]+\s+){0,4}members\b)"
_ENGLISH_SCOPE = re.compile(
    rf"\b(?:(?:for|in|among|(?P<member_prep>{_MEMBER_PREPOSITION}))\s+(?:the\s+)?"
    rf"|(?P<label>{_ENGLISH_FIELD})\s*(?:[:=]|\bis\b)\s*)"
    rf"(?P<scope>.+?)(?=\s+(?:{_ENGLISH_TIME_REFERENCE}|for|in|among|{_MEMBER_PREPOSITION}|"
    r"by|during|compared|versus|vs|"
    r"year[-\s]over[-\s]year|month[-\s]over[-\s]month)\b|[!?;\n]|$)",
    re.IGNORECASE,
)
_ENGLISH_TIME_SCOPE = re.compile(rf"(?:{_ENGLISH_TIME_REFERENCE})\b", re.IGNORECASE)
# Consume time and count phrases without backtracking into them as tier names.
_ENGLISH_MEMBER_TIER = re.compile(
    rf"^\s*(?:(?:{_ENGLISH_TIME_REFERENCE})\s+)?+"
    r"(?:(?:show(?:\s+me)?|count|list|what\s+is|what\s+about|how\s+about|and|switch\s+to|the|our|"
    r"how\s+many|number\s+of|new|registered|total|all)\s+)*+"
    r"(?!members?\b)(?P<tier>[\w-]+(?:\s+[\w-]+){0,2}?)"
    r"(?=\s+(?:members\b|member(?:ship)?\s+count\b))",
    re.IGNORECASE,
)
_ENGLISH_PAID_ORDER_SCOPE = re.compile(r"paid orders?")
_ENGLISH_REFUNDED_ORDERS = re.compile(r"\brefunded\s+orders?\b", re.IGNORECASE)
_ENGLISH_METRIC_SCOPE = (
    r"sales|revenue|gmv|gross merchandise value|aov|(?:average|avg)\s+order value"
    r"|(?:refunded\s+)?orders?|units?(?:\s+sold)?|repurchase rates?"
)
_ENGLISH_ORDER_METRIC = re.compile(rf"\b(?:{_ENGLISH_METRIC_SCOPE})\b", re.IGNORECASE)
_ALL_MEMBER_SCOPES = {"members", "all members", "all vip members"}
_ENGLISH_LEADING_VALUE = re.compile(
    rf"^\s*(?:(?:{_ENGLISH_TIME_REFERENCE})\s+)?"
    r"(?:(?:show(?:\s+me)?|what\s+(?:is|are))\s+)?(?:(?:the|our)\s+)?"
    rf"(?P<scope>members|[\w'-]+(?:\s+[\w'-]+){{0,3}}?\s+(?:{_ENGLISH_FIELD}))\b"
    rf"(?=(?:['’]s?)?\s+(?:{_ENGLISH_METRIC_SCOPE})\b)",
    re.IGNORECASE,
)
_ENGLISH_FOLLOW_UP = re.compile(
    r"(?:(?:what|how)\s+about|and(?:\s+for)?|same\s+for|switch\s+to)\s+(?:the\s+)?"
    r"(?P<scope>.+?)(?:\s+instead)?[?.!？。！]*",
    re.IGNORECASE,
)


def dimension_filter_value(field: str, value: str) -> str:
    return _VALUES[field].get(value) or _ENGLISH_VALUES.get(field, {}).get(_normalize_english_value(value)) or value


def _normalize_english_value(value: str) -> str:
    return " ".join(value.strip(" .,\"'“”‘’").lower().split())


def _english_filter_label(label: str) -> str | None:
    return next((field for field, pattern in _ENGLISH_FIELD_LABELS.items() if re.fullmatch(pattern, label)), None)


def _resolve_english_filter(scope: str, field: str | None = None) -> tuple[str, str] | None:
    for candidate, values in _ENGLISH_VALUES.items():
        if field and candidate != field:
            continue
        labels = _ENGLISH_FIELD_LABELS[candidate]
        suffix = re.sub(rf"\s+(?:{labels})$", "", scope)
        prefix = re.sub(rf"^(?:{labels})\s+", "", scope)
        value = values.get(scope) or values.get(suffix) or values.get(prefix)
        if value:
            return candidate, value
    return None


def english_follow_up_subject(question: str) -> str | None:
    if match := _ENGLISH_FOLLOW_UP.fullmatch(question.strip()):
        return _normalize_english_value(match["scope"])
    return None


def english_filter_follow_up(question: str) -> tuple[str, str] | None:
    """Resolve an English filter-only continuation to a canonical field and value."""
    if subject := english_follow_up_subject(question):
        return _resolve_english_filter(subject)
    return None


def _extract_english_filters(question: str) -> tuple[dict[str, set[str]], list[tuple[int, int]], bool]:
    if resolved := english_filter_follow_up(question):
        field, value = resolved
        return {field: {value}}, [(0, len(question))], False

    values: dict[str, set[str]] = {}
    spans = []
    unknown = False
    for match in _ENGLISH_SCOPE.finditer(question):
        # In "sales and number of members", the count is a separate metric.
        if match["member_prep"]:
            prefix = question[:match.start()]
            if not _ENGLISH_ORDER_METRIC.search(prefix) or re.search(r"\bnumber\s+$", prefix, re.IGNORECASE):
                continue
        scope = _normalize_english_value(match["scope"])
        field = _english_filter_label(match["label"].lower()) if match["label"] else None
        if not field and _ENGLISH_PAID_ORDER_SCOPE.fullmatch(scope):
            # The metric compiler already defaults to paid, except for refunded-order counts.
            spans.append(match.span())
            unknown |= bool(_ENGLISH_REFUNDED_ORDERS.search(question))
            continue
        if not field and scope in _ALL_MEMBER_SCOPES:
            spans.append(match.span())
            continue
        if not field and (
            _ENGLISH_TIME_SCOPE.match(scope)
            or ENGLISH_TOP_GROUP.fullmatch(scope)
            or scope in {"ascending order", "descending order", "detail", "total", "cny", "rmb"}
            or re.fullmatch(rf"all(?:\s+(?:{_ENGLISH_FIELD}))?", scope)
            or re.fullmatch(_ENGLISH_METRIC_SCOPE, scope)
        ):
            continue
        if resolved := _resolve_english_filter(scope, field):
            field, value = resolved
            values.setdefault(field, set()).add(value)
            spans.append(match.span())
        else:
            unknown = True
    if (leading := _ENGLISH_LEADING_VALUE.match(question)) and not re.search(
        r"\b(?:by|of|for|in|among)\b", leading["scope"], re.IGNORECASE
    ):
        scope = _normalize_english_value(leading["scope"])
        if scope in _ALL_MEMBER_SCOPES:
            spans.append(leading.span())
        elif resolved := _resolve_english_filter(scope):
            field, value = resolved
            values.setdefault(field, set()).add(value)
            spans.append(leading.span())
        else:
            unknown = True
    # Only mask the tier in "how many Gold members". A scope like "for Gold members"
    # already belongs to another metric (e.g. "how many orders for Gold members").
    match = _ENGLISH_MEMBER_TIER.match(question)
    if match and not any(start < match.end() and end > match.start("tier") for start, end in spans):
        tier = _normalize_english_value(match["tier"])
        if value := _ENGLISH_VALUES["vip_level"].get(tier):
            values.setdefault("vip_level", set()).add(value)
            spans.append(match.span("tier"))
        else:
            unknown = True
    return values, spans, unknown


def format_dimension_scope(filters: Iterable[Mapping[str, str]], language: str) -> str:
    values = {
        item["field"]: " ".join(item["value"].split())
        for item in filters
        if item.get("field") in DIMENSION_FILTER_COLUMNS and item.get("operator") == "=" and item.get("value")
    }
    if language == "zh":
        return "·".join(
            template.format(value=values[field])
            for field, template in _FILTER_VALUE_LABELS_ZH.items()
            if field in values
        )
    return ", ".join(
        f"{label} = {ENGLISH_DIMENSION_VALUES.get(field, {}).get(values[field], values[field])}"
        for field, label in _FILTER_LABELS_EN.items()
        if field in values
    )


def extract_dimension_filters(question: str) -> tuple[dict[str, str], str, tuple[str, ...]]:
    """Return equality scopes, question with value phrases masked, and ambiguous fields."""
    filters: dict[str, str] = {}
    english_values, spans, unknown = (
        _extract_english_filters(question) if detect_response_language(question) == "en" else ({}, [], False)
    )
    ambiguous = ["scope"] if unknown else []
    tier_spans = []
    for field, candidates in _VALUES.items():
        labels = _LABELS[field]
        values = "|".join(map(re.escape, sorted(candidates, key=len, reverse=True)))
        value = rf"(?P<value>{values})"
        patterns = (
            rf"(?:{labels})\s*(?:为|是|等于|[:：=])?\s*{_QUOTED_VALUE}",
            rf"{_QUOTED_VALUE}\s*(?:的\s*)?(?:{labels})",
            *(_CHINESE_TIER_FILTERS if field == "vip_level" else ()),
            rf"(?:{labels})\s*(?:为|是|等于|[:：=])?\s*{value}",
            rf"{value}\s*(?:的\s*)?(?:{labels})",
        )
        standalone = [
            name for name in candidates
            if name not in _LABEL_REQUIRED.get(field, ()) and candidates[name] is None
        ]
        if standalone:
            bare = "|".join(map(re.escape, sorted(standalone, key=len, reverse=True)))
            patterns += (rf"(?P<value>{bare})",)

        matches: list[re.Match[str]] = []
        for pattern in patterns:
            for match in re.finditer(pattern, question, re.IGNORECASE):
                if any(match.start() < other.end() and match.end() > other.start() for other in matches):
                    continue
                matches.append(match)
        resolved = dict.fromkeys(dimension_filter_value(field, match["value"].strip()) for match in matches)
        resolved.update(dict.fromkeys(english_values.get(field, ())))
        if len(resolved) > 1 or (field == "vip_level" and resolved.keys() - candidates.keys()):
            ambiguous.append(field)
        elif resolved and (value := next(iter(resolved))):
            filters[field] = value
        field_spans = tier_spans if field == "vip_level" else spans
        field_spans.extend(match.span() for match in matches)

    # Hide other scopes first so 华东金卡会员 and 华东的钻石会员 have clean tier boundaries.
    masked_question = list(question)
    for start, end in spans:
        masked_question[start:end] = " " * (end - start)
    if "vip_level" not in ambiguous and any(
        match["tier"] not in MEMBERSHIP_LEVELS for match in _CHINESE_MEMBER_TIER.finditer("".join(masked_question))
    ):
        filters.pop("vip_level", None)
        ambiguous.append("vip_level")
    for start, end in tier_spans:
        masked_question[start:end] = " " * (end - start)
    return filters, "".join(masked_question), tuple(ambiguous)


def dimension_filter_sql(field: str, value: str) -> str:
    literal = exp.Literal.string(value).sql(dialect="postgres")
    return f"{DIMENSION_FILTER_COLUMNS[field]} = {literal}"


def dimension_filter_equalities(sql: str) -> set[tuple[str, str]]:
    """Read required column equalities from WHERE predicates, including CTEs."""
    try:
        expression = parse_one(sql, read="postgres")
    except SqlglotError:
        return set()
    equalities: set[tuple[str, str]] = set()
    pending = [where.this for where in expression.find_all(exp.Where)]
    while pending:
        condition = pending.pop().unnest()
        if isinstance(condition, exp.And):
            pending.extend((condition.this, condition.expression))
        elif isinstance(condition, exp.EQ):
            left, right = condition.this, condition.expression
            if isinstance(right, exp.Column):
                left, right = right, left
            if isinstance(left, exp.Column) and isinstance(right, exp.Literal) and right.is_string:
                equalities.add((left.name.lower(), right.this))
    return equalities
