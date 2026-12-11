from __future__ import annotations

import json
from datetime import date

import psycopg
import pytest

from ecommerce_agent.agent import build_agent_graph
from ecommerce_agent.conversation import ConversationTurn
from ecommerce_agent.llm import RuleBasedGateway
from ecommerce_agent.sql_tool import SQLExecutionResult
from ecommerce_agent.text_to_sql import fallback_sql_plan, parse_sql_plan
from ecommerce_agent.time_intelligence import build_period_predicates, parse_time_intent


@pytest.mark.parametrize(
    ("follow_up", "period", "sql_fragment"),
    [
        ("那上个月呢？", "上个月", "date_trunc('month', end_date - INTERVAL '1 month')"),
        ("那 7 月呢？", "7月", "make_date(EXTRACT(YEAR FROM end_date)::int"),
        ("那上周呢？", "上周", "date_trunc('week', end_date - INTERVAL '1 week')"),
        ("What about last month?", "上个月", "date_trunc('month', end_date - INTERVAL '1 month')"),
    ],
)
def test_time_only_follow_up_inherits_metric_through_graph(follow_up, period, sql_fragment):
    questions_sql = []

    def run_sql(sql):
        questions_sql.append(sql)
        return SQLExecutionResult(
            ok=True, sql=sql, executable_sql=sql, columns=["gmv"], rows=[{"gmv": 42}], row_count=1, elapsed_ms=1
        )

    graph = build_agent_graph(RuleBasedGateway(), sql_runner=run_sql)
    first = graph.invoke({"question": "近 30 天销售额"})
    history = [ConversationTurn(question=first["question"], query_spec=first["query_spec"])]
    result = graph.invoke({"question": follow_up, "history": history})

    assert len(questions_sql) == 2
    assert sql_fragment in questions_sql[-1]
    assert result["capability"] == "semantic_sql"
    assert result["query_spec"]["metrics"] == ("gmv",)
    assert result["query_spec"]["time_range"] == period
    assert "42.00" in result["answer"]


@pytest.mark.parametrize(
    "clarification_questions",
    [("卖得怎么样？",), ("那第三季度呢？",), ("那卖得怎么样呢？", "那第三季度呢？")],
)
def test_time_only_follow_up_resumes_analytics_after_clarifications(clarification_questions):
    questions_sql = []

    def run_sql(sql):
        questions_sql.append(sql)
        return SQLExecutionResult(
            ok=True, sql=sql, executable_sql=sql, columns=["gmv"], rows=[{"gmv": 42}], row_count=1, elapsed_ms=1
        )

    graph = build_agent_graph(RuleBasedGateway(), sql_runner=run_sql)
    first = graph.invoke({"question": "近 30 天华东销售额"})
    history = [ConversationTurn(question=first["question"], query_spec=first["query_spec"])]
    for question in clarification_questions:
        clarification = graph.invoke({"question": question, "history": history})
        assert clarification["plan"]["needs_clarification"]
        assert clarification["query_spec"]["needs_clarification"]
        history.append(ConversationTurn(question=question, query_spec=clarification["query_spec"]))
    assert len(questions_sql) == 1

    result = graph.invoke({"question": "那上个月呢？", "history": history})

    assert len(questions_sql) == 2
    assert "date_trunc('month', end_date - INTERVAL '1 month')" in questions_sql[-1]
    assert "r.area = '华东'" in questions_sql[-1]
    assert result["intent"] == "sales_overview"
    assert result["query_spec"]["metrics"] == ("gmv",)
    assert result["query_spec"]["time_range"] == "上个月"
    assert result["inherited_query_spec"] == first["query_spec"]
    assert first["question"] in result["effective_question"]
    assert all(question not in result["effective_question"] for question in clarification_questions)
    assert "42.00" in result["answer"]


def test_time_only_follow_up_uses_canonical_slots_even_with_stale_model_plan():
    previous = fallback_sql_plan("近 30 天各渠道销售额", "channel_analysis").query_spec
    model = json.dumps({
        "candidate_sql": "SELECT 0 AS orders",
        "query_spec": {"metrics": ["orders"], "dimensions": ["product"], "time_range": "本月"},
    })
    plan = parse_sql_plan(model, "channel_analysis", "那本周呢？", inherited_query_spec=previous)
    assert plan.query_spec["metrics"] == ("gmv",)
    assert plan.query_spec["dimensions"] == ("channel",)
    assert plan.query_spec["time_range"] == "本周"
    assert "GROUP BY o.channel" in plan.candidate_sql
    assert "date_trunc('week', end_date)" in plan.candidate_sql


def test_time_only_follow_up_requires_successful_analytics_context_and_does_not_route_other_topics():
    def run_sql(sql):
        pytest.fail(f"Unexpected SQL: {sql}")

    graph = build_agent_graph(RuleBasedGateway(), sql_runner=run_sql)
    analytics = ConversationTurn(question="销售额", query_spec=fallback_sql_plan("销售额", "sales_overview").query_spec)
    invalid = ConversationTurn(question="天气怎么样", query_spec={"capability": "out_of_scope"})
    for question, history in (
        ("那上个月呢？", []),
        ("那上个月呢？", [analytics, invalid]),
        ("上个月天气呢？", [analytics]),
    ):
        assert graph.invoke({"question": question, "history": history})["capability"] == "out_of_scope"


@pytest.mark.parametrize(
    ("end_date", "expected_year"),
    [(date(2026, 11, 25), 2026), (date(2026, 6, 30), 2025)],
)
def test_numbered_month_uses_latest_occurrence_relative_to_data(end_date, expected_year):
    try:
        connection = psycopg.connect("postgresql://agent:agent@localhost:5432/ecommerce_agent", connect_timeout=1)
    except psycopg.OperationalError:
        pytest.skip("PostgreSQL is not available.")
    predicate, _ = build_period_predicates(parse_time_intent("7 月"))
    with connection:
        matches = connection.execute(
            f"""
            SELECT o.order_date FROM (VALUES (%s::date), (%s::date), (%s::date), (%s::date)) AS o(order_date)
            CROSS JOIN (SELECT %s::date AS end_date) AS bounds
            WHERE {predicate}
            ORDER BY o.order_date
            """,
            (date(expected_year, 6, 30), date(expected_year, 7, 1), date(expected_year, 7, 31),
             date(expected_year, 8, 1), end_date),
        ).fetchall()
    assert matches == [(date(expected_year, 7, 1),), (date(expected_year, 7, 31),)]
