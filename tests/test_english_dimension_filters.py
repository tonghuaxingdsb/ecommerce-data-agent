from __future__ import annotations

import pytest

from ecommerce_agent.agent import build_agent_graph
from ecommerce_agent.llm import RuleBasedGateway
from ecommerce_agent.sql_tool import SQLExecutionResult
from ecommerce_agent.text_to_sql import fallback_sql_plan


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
