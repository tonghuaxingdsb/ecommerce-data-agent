import json

import pytest

from ecommerce_agent.charting import build_chart_spec
from ecommerce_agent.text_to_sql import fallback_sql_plan, parse_sql_plan


@pytest.mark.parametrize(
    ("question", "group", "metric"),
    [
        ("各等级各渠道销售额", {"channel": "搜索"}, "gmv"),
        ("各会员等级各渠道销售额", {"channel": "搜索"}, "gmv"),
        ("各等级商品销售额", {"product_name": "测试商品"}, "gmv"),
        ("各渠道各等级复购率", {"channel": "搜索"}, "repurchase_rate_pct"),
        ("各等级各渠道销售额增长贡献", {"channel": "搜索"}, "gmv_change"),
        ("各地区各等级用户数", {"area": "华东"}, "users"),
    ],
)
def test_tier_breakdowns_keep_all_groups_in_the_table(question, group, metric):
    plan = fallback_sql_plan(question, "general_analysis")
    rows = [{**group, "vip_level": "普通", metric: 60}, {**group, "vip_level": "银卡", metric: 40}]

    chart = build_chart_spec(plan.to_dict(), list(rows[0]), rows)

    assert (plan.chart_type, plan.chart_x, plan.chart_y) == ("table", None, None)
    assert chart == {"type": "table", "x": None, "y": None, "title": plan.summary, "data_points": 2}


def test_daily_channel_breakdown_is_not_inferred_as_a_single_trend():
    plan = fallback_sql_plan("各渠道每日销售额", "general_analysis")
    rows = [
        {"channel": "搜索", "order_date": "2026-11-11", "gmv": 100},
        {"channel": "直播", "order_date": "2026-11-12", "gmv": 80},
    ]
    chart = build_chart_spec(plan.to_dict(), list(rows[0]), rows)

    assert chart["type"] == "table"
    assert chart["x"] is None and chart["y"] is None


def test_single_channel_dimension_keeps_one_bar_per_channel():
    plan = fallback_sql_plan("各渠道销售额", "general_analysis")
    rows = [{"channel": name, "gmv": 100} for name in ("搜索", "直播", "社群", "推荐", "广告", "活动")]
    chart = build_chart_spec(plan.to_dict(), list(rows[0]), rows)

    assert chart == {"type": "bar", "x": "channel", "y": "gmv", "title": plan.summary, "data_points": 6}


def test_model_chart_cannot_drop_the_second_dimension():
    question = "各等级各渠道销售额"
    sql = fallback_sql_plan(question, "general_analysis").candidate_sql
    payload = {"candidate_sql": sql, "chart_type": "bar", "chart_x": "channel", "chart_y": "gmv"}
    plan = parse_sql_plan(json.dumps(payload), "general_analysis", question)

    assert plan.candidate_sql == sql
    assert (plan.chart_type, plan.chart_x, plan.chart_y) == ("table", None, None)


@pytest.mark.parametrize("plan", [{}, {"chart_type": "bar", "chart_x": "channel", "chart_y": "gmv"}])
def test_repeated_labels_with_another_category_are_ambiguous_without_a_query_spec(plan):
    rows = [
        {"channel": "搜索", "vip_level": "普通", "gmv": 60},
        {"channel": "搜索", "vip_level": "银卡", "gmv": 40},
    ]
    chart = build_chart_spec(plan, list(rows[0]), rows)

    assert (chart["type"], chart["x"], chart["y"]) == ("table", None, None)
