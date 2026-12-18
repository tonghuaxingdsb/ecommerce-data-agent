from __future__ import annotations

import pytest

from ecommerce_agent.agent import build_agent_graph
from ecommerce_agent.dimension_filters import english_filter_follow_up, extract_dimension_filters
from ecommerce_agent.llm import RuleBasedGateway
from ecommerce_agent.sql_tool import SQLExecutionResult
from ecommerce_agent.text_to_sql import fallback_sql_plan


@pytest.mark.parametrize(
    ("question", "field", "value"),
    [
        ("what about south china?", "area", "华南"),
        ("What about the North Region？", "area", "华北"),
        ("and the search channel?", "channel", "搜索"),
        ("How about Beauty?", "category", "美妆个护"),
        ("same for Black Gold members", "vip_level", "黑金"),
        ("switch to Livestream instead!", "channel", "直播"),
    ],
)
def test_english_filter_only_follow_up_resolves_a_canonical_value(question, field, value):
    assert english_filter_follow_up(question) == (field, value)
    filters, grouping_question, ambiguous = extract_dimension_filters(question)
    assert filters == {field: value}
    assert not grouping_question.strip()
    assert not ambiguous


@pytest.mark.parametrize(
    "question",
    [
        "what about the weather in South China?",
        "what about last month?",
        "what about South China and North China?",
        "and the premium members?",
        "switch to the north region for order count",
        "search",
    ],
)
def test_unrelated_or_non_filter_only_text_is_not_a_filter_follow_up(question):
    assert english_filter_follow_up(question) is None


@pytest.mark.parametrize(
    ("question", "dimensions", "field", "value", "predicate", "scope", "row"),
    [
        (
            "average order value for black gold members last month",
            (), "vip_level", "黑金", "u.vip_level = '黑金'", "Membership tier = Black Gold",
            {"avg_order_value": 578.77},
        ),
        (
            "gmv for east china last month",
            (), "area", "华东", "r.area = '华东'", "Region = East China", {"gmv": 42},
        ),
        (
            "sales by channel for search last month",
            ("channel",), "channel", "搜索", "o.channel = '搜索'", "Channel = Search", {"channel": "搜索", "gmv": 42},
        ),
    ],
)
def test_english_filter_scope_reaches_executed_sql_and_response(question, dimensions, field, value, predicate, scope, row):
    def run_sql(sql):
        assert predicate in sql
        return SQLExecutionResult(ok=True, sql=sql, executable_sql=sql, columns=list(row), rows=[row], row_count=1, elapsed_ms=1)

    result = build_agent_graph(llm=RuleBasedGateway(), sql_runner=run_sql).invoke({"question": question})

    assert result["query_spec"]["dimensions"] == dimensions
    assert result["query_spec"]["time_range"] == "上个月"
    assert {"field": field, "operator": "=", "value": value} in result["query_spec"]["filters"]
    assert scope in result["answer"]
    assert scope in result["chart"]["title"]
    assert result["rows"] == [row]


@pytest.mark.parametrize(
    ("question", "predicate"),
    [
        ("sales for LIVE channel last month", "o.channel = '直播'"),
        ("units in Beauty last week", "p.category = '美妆个护'"),
        ("Black Gold members' average order value", "u.vip_level = '黑金'"),
        ("how many Gold members are there", "u.vip_level = '金卡'"),
        ("how many orders for Gold members", "u.vip_level = '金卡'"),
        ("Black Gold member count", "u.vip_level = '黑金'"),
        ("how many new Silver members last month", "u.vip_level = '银卡'"),
        ("GMV region: East China", "r.area = '华东'"),
        ("sales for clothing, shoes and bags", "p.category = '服饰鞋包'"),
    ],
)
def test_english_aliases_and_typed_filter_phrases(question, predicate):
    plan = fallback_sql_plan(question, "sales_overview")

    assert not plan.needs_clarification
    assert predicate in plan.candidate_sql


@pytest.mark.parametrize(
    "question",
    [
        "sales by channel for social media last month",
        "average order value for rose gold members last month",
        "average order value for premium members last month",
        "orders from premium members last month",
        "how many premium members are there",
        "Rose Gold members",
        "Platinum member count",
        "how many Gold or Silver members are there",
        "platinum members average order value last month",
        "GMV for search and live last month",
    ],
)
def test_unknown_or_conflicting_english_scope_requires_clarification(question):
    def fail_if_executed(sql):
        pytest.fail("An unresolved filter must be clarified before executing SQL")

    result = build_agent_graph(llm=RuleBasedGateway(), sql_runner=fail_if_executed).invoke({"question": question})

    assert "supported value per filter" in result["answer"]
    assert result["candidate_sql"] == ""


@pytest.mark.parametrize(
    ("question", "dimensions", "period"),
    [
        ("GMV by category for the last 7 days", ("category",), "近 7 天"),
        ("GMV in 2025", (), "2025年"),
        ("Show me revenue by channel", ("channel",), None),
    ],
)
def test_grouping_and_time_are_not_english_filter_values(question, dimensions, period):
    plan = fallback_sql_plan(question, "sales_overview")

    assert not plan.needs_clarification
    assert plan.query_spec["dimensions"] == dimensions
    assert plan.query_spec["time_range"] == period
    assert plan.query_spec["filters"] == ({"field": "status", "operator": "=", "value": "paid"},)


@pytest.mark.parametrize(
    ("question", "metric", "dimensions", "limit", "sql_fragment"),
    [
        ("revenue for paid orders last month", "gmv", (), None, "SUM(o.amount) AS gmv"),
        ("sales for all members last month", "gmv", (), None, "SUM(o.amount) AS gmv"),
        ("sales for members last month", "gmv", (), None, "SUM(o.amount) AS gmv"),
        ("revenue from members last month", "gmv", (), None, "SUM(o.amount) AS gmv"),
        ("revenue of members last month", "gmv", (), None, "SUM(o.amount) AS gmv"),
        ("sales to members last month", "gmv", (), None, "SUM(o.amount) AS gmv"),
        ("members' revenue last month", "gmv", (), None, "SUM(o.amount) AS gmv"),
        ("members’ orders last month", "orders", (), None, "COUNT(DISTINCT o.order_id) AS orders"),
        ("members revenue last month", "gmv", (), None, "SUM(o.amount) AS gmv"),
        ("members sales last month", "gmv", (), None, "SUM(o.amount) AS gmv"),
        ("last month all members’ orders", "orders", (), None, "COUNT(DISTINCT o.order_id) AS orders"),
        ("show me Gold members' revenue last month", "gmv", (), None, "u.vip_level = '金卡'"),
        (
            "members average order value last month", "avg_order_value", (), None,
            "ROUND(SUM(o.amount) / NULLIF(COUNT(DISTINCT o.order_id), 0), 2) AS avg_order_value",
        ),
        ("orders from gold members last month", "orders", (), None, "u.vip_level = '金卡'"),
        ("number of orders from Black Gold members last month", "orders", (), None, "u.vip_level = '黑金'"),
        (
            "average order value for paid orders last month", "avg_order_value", (), None,
            "ROUND(SUM(o.amount) / NULLIF(COUNT(DISTINCT o.order_id), 0), 2) AS avg_order_value",
        ),
        ("revenue for the top 10 products last month", "gmv", ("product",), 10, "GROUP BY p.product_name"),
        ("sales for the top 5 channels last month", "gmv", ("channel",), 5, "GROUP BY o.channel"),
        ("how many paid orders last month", "orders", (), None, "COUNT(DISTINCT o.order_id) AS orders"),
    ],
)
def test_paid_order_and_ranked_phrases_keep_the_requested_metric_and_scope(
    question, metric, dimensions, limit, sql_fragment,
):
    def run_sql(sql):
        assert sql_fragment in sql
        assert "o.status = 'paid'" in sql
        if limit is not None:
            assert f"ORDER BY {metric} DESC\nLIMIT {limit}" in sql
        row = {metric: 42}
        return SQLExecutionResult(ok=True, sql=sql, executable_sql=sql, columns=list(row), rows=[row], row_count=1, elapsed_ms=1)

    result = build_agent_graph(llm=RuleBasedGateway(), sql_runner=run_sql).invoke({"question": question})

    assert result["query_spec"]["metrics"] == (metric,)
    assert result["query_spec"]["dimensions"] == dimensions
    assert result["query_spec"]["time_range"] == "上个月"
    assert result["query_spec"]["limit"] == limit
    assert result["row_count"] == 1


@pytest.mark.parametrize(
    ("question", "filters"),
    [
        ("number of members last month", ()),
        ("members last month", ()),
        ("how many gold members last month", ({"field": "vip_level", "operator": "=", "value": "金卡"},)),
    ],
)
def test_member_counts_keep_their_metric_and_scope(question, filters):
    plan = fallback_sql_plan(question, "user_analysis")

    assert not plan.needs_clarification
    assert plan.query_spec["metrics"] == ("users",)
    assert plan.query_spec["time_range"] == "上个月"
    assert plan.query_spec["filters"] == filters


@pytest.mark.parametrize("question", ["sales and number of members last month", "member count and revenue last month"])
def test_explicit_member_count_is_not_discarded_when_asking_for_sales_too(question):
    plan = fallback_sql_plan(question, "sales_overview")

    assert plan.needs_clarification
    assert set(plan.query_spec["metrics"]) == {"gmv", "users"}
    assert not plan.candidate_sql


@pytest.mark.parametrize(
    "question",
    [
        "revenue for refunded orders last month",
        "average order value for canceled orders last month",
        "number of refunded orders for paid orders last month",
    ],
)
def test_incompatible_order_status_needs_clarification(question):
    plan = fallback_sql_plan(question, "sales_overview")

    assert plan.needs_clarification
    assert plan.candidate_sql == ""


def test_refunded_order_counts_keep_refunded_scope():
    plan = fallback_sql_plan("number of refunded orders last month", "sales_overview")

    assert not plan.needs_clarification
    assert plan.query_spec["metrics"] == ("refunded_orders",)
    assert "o.status = 'refunded'" in plan.candidate_sql
