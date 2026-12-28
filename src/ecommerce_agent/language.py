from __future__ import annotations

import re


ENGLISH_QUARTER_YEAR = r"(?:this|last|next)\s+year"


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


def detect_response_language(text: str) -> str:
    return "zh" if any("\u4e00" <= char <= "\u9fff" for char in text) else "en"

