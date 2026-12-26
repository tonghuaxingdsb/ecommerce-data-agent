from __future__ import annotations

import json

import psycopg
import pytest

from ecommerce_agent.config import Settings
from ecommerce_agent.sql_tool import execute_sql
from ecommerce_agent.text_to_sql import fallback_sql_plan, parse_sql_plan
from ecommerce_agent.time_intelligence import time_scope_issue


DATABASE_URL = "postgresql://agent:agent@localhost:5432/ecommerce_agent"


@pytest.mark.parametrize(
    ("question", "time_range", "dimension"),
    [
        ("GMV by channel last month", "上个月", "channel"),
        ("GMV by category for the last 7 days", "近 7 天", "category"),
        ("GMV by region yesterday", "昨天", "area"),
        ("GMV this quarter", "本季度", None),
        ("1999 年销售额", "1999年", None),
    ],
)
def test_explicit_time_scope_replaces_unbounded_model_sql(question, time_range, dimension):
    payload = {"candidate_sql": "SELECT SUM(o.amount) AS gmv FROM fact_orders o WHERE o.status = 'paid'"}
    plan = parse_sql_plan(json.dumps(payload), "sales_overview", question)
    assert not plan.needs_clarification
    assert plan.query_spec["time_range"] == time_range
    assert "o.order_date" in plan.candidate_sql
    assert bool(dimension) == ("GROUP BY" in plan.candidate_sql)
    if dimension:
        assert plan.query_spec["dimensions"] == (dimension,)


@pytest.mark.parametrize(
    "question",
    [
        "GMV by salesperson last month",
        "GMV by channel and salesperson last month",
        "GMV by channel next month",
        "GMV from last month to this month",
        "GMV by channel on Monday",
        "近 7 天或近 30 天销售额",
        "近 7 月销售额",
        "2026 年 5 月 3 日销售额",
    ],
)
def test_unsupported_explicit_scope_is_clarified(question):
    plan = fallback_sql_plan(question, "sales_overview")
    assert plan.needs_clarification
    assert not plan.candidate_sql


@pytest.mark.parametrize(
    "question",
    [
        "May revenue", "revenue in May", "may sales", "orders for MAY", "May 2026 revenue",
        "revenue in May 2026", "November revenue", "sales in May vs last month",
        "May I see revenue in May?", "How much did May sales grow?", "Did sales in May increase?",
        "May 1st revenue", "How large was the May increase in revenue?",
        "The report may include revenue in May", "May I see May revenue?",
        "May revenue by channel", "May total sales", "May sales last month", "Show May orders",
        "Sales May vs last month", "May revenue may increase", "May sales volume",
        "May monthly revenue", "May monthly sales", "May sales revenue",
        "May online sales", "May sales GMV",
        "Show me May monthly revenue", "What was May monthly revenue?", "May I see May monthly sales?",
        "May monthly sales revenue by channel", "May sales revenue performance",
    ],
)
def test_english_month_names_cannot_fall_back_to_unbounded_sales(question):
    payload = json.dumps({"candidate_sql": "SELECT SUM(amount) AS gmv FROM fact_orders WHERE status = 'paid'"})
    for plan in (fallback_sql_plan(question, "sales_overview"), parse_sql_plan(payload, "sales_overview", question)):
        assert plan.needs_clarification
        assert "time range" in plan.clarifying_question
        assert not plan.candidate_sql


@pytest.mark.parametrize(
    ("question", "period"),
    [
        ("May I see revenue?", None),
        ("May I see monthly sales?", None),
        ("May sales improve in 2026", "2026年"),
        ("May a report include sales last month?", "上个月"),
        ("May we see orders last month?", "上个月"),
        ("We may review revenue by channel", None),
        ("How much may sales grow?", None),
        ("What may the order count be?", None),
        ("Sales may increase", None),
        ("Revenue may be higher this month", "本月"),
        ("Sales may depend on traffic", None),
    ],
)
def test_modal_may_does_not_introduce_a_month_scope(question, period):
    assert time_scope_issue(question) is None
    plan = fallback_sql_plan(question, "sales_overview")
    assert not plan.needs_clarification
    assert plan.query_spec["time_range"] == period


@pytest.mark.parametrize(
    "question",
    [
        "the report may include revenue last month",
        "this may explain the revenue drop last month",
        "may revenue be higher last month",
        "The dashboard may summarize sales last month",
        "May sales outperform forecasts last month?",
        "May monthly sales exceed forecasts last month?",
        "May sales revenue be higher last month?",
        "The list may include revenue last month",
    ],
)
def test_modal_may_preserves_explicit_last_month_sales(question):
    expected = fallback_sql_plan("revenue last month", "sales_overview")
    payload = json.dumps({"candidate_sql": "SELECT SUM(amount) AS gmv FROM fact_orders"})

    for plan in (fallback_sql_plan(question, "sales_overview"), parse_sql_plan(payload, "sales_overview", question)):
        assert not plan.needs_clarification
        assert plan.query_spec["time_range"] == "上个月"
        assert plan.candidate_sql == expected.candidate_sql


def test_last_month_channel_gmv_matches_postgres():
    try:
        with psycopg.connect(DATABASE_URL, connect_timeout=1) as connection:
            expected = connection.execute("""
                SELECT channel, SUM(amount) FROM fact_orders
                WHERE status = 'paid'
                  AND order_date >= date_trunc('month', (SELECT MAX(order_date) FROM fact_orders)) - INTERVAL '1 month'
                  AND order_date < date_trunc('month', (SELECT MAX(order_date) FROM fact_orders))
                GROUP BY channel
            """).fetchall()
    except psycopg.OperationalError:
        pytest.skip("PostgreSQL is not available.")

    plan = fallback_sql_plan("GMV by channel last month", "sales_overview")
    result = execute_sql(plan.candidate_sql, settings=Settings(database_url=DATABASE_URL))
    assert result.ok, result.error
    assert {row["channel"]: row["gmv"] for row in result.rows} == {
        channel: float(gmv) for channel, gmv in expected
    }
