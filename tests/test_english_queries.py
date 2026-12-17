from __future__ import annotations

import json

import pytest

from ecommerce_agent.agent import build_agent_graph
from ecommerce_agent.llm import RuleBasedGateway
from ecommerce_agent.sql_tool import SQLExecutionResult
from ecommerce_agent.text_to_sql import fallback_sql_plan, parse_sql_plan


@pytest.mark.parametrize(
    ("question", "metric", "dimensions", "period", "limit", "sql_fragments"),
    [
        ("GMV by channel last month", "gmv", ("channel",), "上个月", None, ("GROUP BY o.channel",)),
        ("revenue this month", "gmv", (), "本月", None, ("SUM(o.amount) AS gmv",)),
        ("sales by region last month", "gmv", ("area",), "上个月", None, ("GROUP BY r.area",)),
        ("top 5 products by units", "units", ("product",), None, 5, ("ORDER BY units DESC", "LIMIT 5")),
        (
            "top 5 regions by average order value", "avg_order_value", ("area",), None, 5,
            ("ORDER BY avg_order_value DESC", "LIMIT 5"),
        ),
        ("how many orders last week", "orders", (), "上周", None, ("COUNT(DISTINCT o.order_id)",)),
        ("new users last month", "registered_users", (), "上个月", None, ("COUNT(DISTINCT u.user_id)",)),
        ("registered users last month", "registered_users", (), "上个月", None, ("u.register_date >=",)),
        ("new customers last month", "registered_users", (), "上个月", None, ("FROM dim_user u",)),
        ("number of new users last month", "registered_users", (), "上个月", None, ("u.register_date >=",)),
        (
            "new users in the last 30 days", "registered_users", (), "近 30 天", None,
            ("u.register_date BETWEEN end_date - INTERVAL '29 days' AND end_date",),
        ),
        ("users by membership tier", "users", ("vip_level",), None, None, ("GROUP BY u.vip_level",)),
        ("user count by membership level", "users", ("vip_level",), None, None, ("GROUP BY u.vip_level",)),
        ("members last month", "users", (), "上个月", None, ("u.register_date >=",)),
        ("last month members", "users", (), "上个月", None, ("u.register_date >=",)),
        ("member count", "users", (), None, None, ("COUNT(DISTINCT u.user_id)",)),
        ("membership count", "users", (), None, None, ("FROM dim_user u",)),
        ("number of members", "users", (), None, None, ("FROM dim_user u",)),
        ("how many members are there", "users", (), None, None, ("COUNT(DISTINCT u.user_id)",)),
        ("members by membership tier", "users", ("vip_level",), None, None, ("GROUP BY u.vip_level",)),
        ("new members last month", "registered_users", (), "上个月", None, ("u.register_date >=",)),
        ("registered members last month", "registered_users", (), "上个月", None, ("u.register_date >=",)),
    ],
)
def test_english_analytics_run_through_offline_graph(question, metric, dimensions, period, limit, sql_fragments):
    seen_sql = []

    def run_sql(sql):
        seen_sql.append(sql)
        return SQLExecutionResult(
            ok=True, sql=sql, executable_sql=sql, columns=[metric], rows=[{metric: 42}], row_count=1, elapsed_ms=1.0,
        )

    graph = build_agent_graph(llm=RuleBasedGateway(), sql_runner=run_sql)
    result = graph.invoke({"question": question})

    assert result["query_spec"]["capability"] == "semantic_sql"
    assert result["query_spec"]["metrics"] == (metric,)
    assert result["query_spec"]["dimensions"] == dimensions
    assert result["query_spec"]["time_range"] == period
    assert result["query_spec"]["limit"] == limit
    assert len(seen_sql) == 1
    assert all(fragment in seen_sql[0] for fragment in sql_fragments)


@pytest.mark.parametrize(
    ("question", "capability", "answer_fragment"),
    [
        ("What is the weather today?", "out_of_scope", "I can analyze ecommerce sales"),
        ("Write a poem about orders", "out_of_scope", "I can analyze ecommerce sales"),
        ("Write a story about new users", "out_of_scope", "membership"),
        ("Show channels last month", "semantic_sql", "Please choose a metric"),
        ("Sales by salesperson last month", "semantic_sql", "Please choose a supported breakdown"),
        ("active users last month", "unsupported_business", "metric definition"),
        ("paying customers by membership tier", "unsupported_business", "metric definition"),
        ("active members last month", "unsupported_business", "metric definition"),
        ("delete all members", "unsupported_business", "aggregate analysis"),
        ("membership tier", "semantic_sql", "Please choose a metric"),
        ("Order conversion rate", "unsupported_business", "Conversion rate requires"),
    ],
)
def test_english_clarification_and_scope_messages_do_not_run_sql(question, capability, answer_fragment):
    def run_sql(sql):
        pytest.fail(f"Unexpected SQL: {sql}")

    graph = build_agent_graph(llm=RuleBasedGateway(), sql_runner=run_sql)
    result = graph.invoke({"question": question})

    assert result["query_spec"]["capability"] == capability
    assert result["candidate_sql"] == ""
    assert answer_fragment in result["answer"]


@pytest.mark.parametrize(
    ("question", "dimension", "column"),
    [
        ("revenue share by channel last month", "channel", "channel"),
        ("sales share by region last month", "area", "area"),
        ("channel share of revenue last month", "channel", "channel"),
        ("percentage of sales by category last month", "category", "category"),
        ("sales mix by channel last month", "channel", "channel"),
    ],
)
def test_english_share_executes_percentage_query_and_renders_percentage(question, dimension, column):
    def run_sql(sql):
        return SQLExecutionResult(
            ok=True,
            sql=sql,
            executable_sql=sql,
            columns=[column, "gmv", "share_pct"],
            rows=[{column: "Example", "gmv": 42, "share_pct": 21.50}],
            row_count=1,
            elapsed_ms=1.0,
        )

    result = build_agent_graph(llm=RuleBasedGateway(), sql_runner=run_sql).invoke({"question": question})

    assert result["query_spec"]["analysis_type"] == "share"
    assert result["query_spec"]["dimensions"] == (dimension,)
    assert result["query_spec"]["time_range"] == "上个月"
    assert "SUM(SUM(o.amount)) OVER ()" in result["executed_sql"]
    assert (result["chart"]["x"], result["chart"]["y"]) == (column, "share_pct")
    assert "21.50%" in result["answer"]


@pytest.mark.parametrize("question", ["revenue share last month", "What percentage of sales was last month?"])
def test_english_share_requires_a_breakdown_even_if_model_guesses_one(question):
    payload = json.dumps({"query_spec": {"dimensions": ["channel"]}, "candidate_sql": "SELECT 1"})
    for plan in (
        fallback_sql_plan(question, "sales_overview"),
        parse_sql_plan(payload, "sales_overview", question),
    ):
        assert plan.query_spec["analysis_type"] == "share"
        assert plan.needs_clarification
        assert "Which breakdown" in plan.clarifying_question
        assert plan.candidate_sql == ""


@pytest.mark.parametrize("question", ["order share by channel", "market share by channel", "channel and region share of revenue"])
def test_unsupported_english_share_asks_for_supported_scope(question):
    plan = fallback_sql_plan(question, "sales_overview")

    assert plan.query_spec["analysis_type"] == "share"
    assert plan.needs_clarification
    assert "share of total revenue" in plan.clarifying_question
    assert plan.candidate_sql == ""


def test_english_verb_share_does_not_change_revenue_metric():
    plan = fallback_sql_plan("Please share sales by channel last month", "sales_overview")

    assert not plan.needs_clarification
    assert plan.query_spec["analysis_type"] == "aggregate"
    assert plan.chart_y == "gmv"
