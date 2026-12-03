from __future__ import annotations

from typing import Any

import pytest

from ecommerce_agent.agent import build_agent_graph
from ecommerce_agent.capabilities import match_capability
from ecommerce_agent.config import Settings
from ecommerce_agent.conversation import ConversationTurn
from ecommerce_agent.llm import RuleBasedGateway
from ecommerce_agent.sql_tool import SQLExecutionResult
from ecommerce_agent.text_to_sql import fallback_sql_plan
from ecommerce_agent.time_intelligence import build_period_predicates, parse_time_intent


@pytest.mark.parametrize(
    ("question", "label", "date_expression"),
    [
        ("去年双十一销售额", "去年双十一", "make_date(EXTRACT(YEAR FROM end_date)::int + (-1), 11, 11)"),
        ("今年双十一销售额", "今年双十一", "make_date(EXTRACT(YEAR FROM end_date)::int + (0), 11, 11)"),
        ("明年双十一销售额", "明年双十一", "make_date(EXTRACT(YEAR FROM end_date)::int + (1), 11, 11)"),
        ("前年 的 618 销售额", "前年618", "make_date(EXTRACT(YEAR FROM end_date)::int + (-2), 6, 18)"),
        ("2025 双十一销售额", "2025年双十一", "make_date(2025, 11, 11)"),
        ("双十一销售额", "双十一", "(CASE WHEN make_date(EXTRACT(YEAR FROM end_date)::int, 11, 11) <= end_date"),
    ],
)
def test_campaign_scope_reaches_query_plan(question: str, label: str, date_expression: str):
    plan = fallback_sql_plan(question, "sales_overview")

    assert not plan.needs_clarification
    assert plan.query_spec["capability"] == "semantic_sql"
    assert plan.query_spec["time_range"] == label
    assert f"o.order_date = {date_expression}" in plan.candidate_sql
    assert f"observed.order_date = {date_expression}" in plan.candidate_sql


def test_campaign_comparison_uses_previous_year_of_requested_event():
    question = "去年双十一销售额同比去年增长多少？"
    plan = fallback_sql_plan(question, "sales_overview")
    intent = parse_time_intent(question)
    current, previous = build_period_predicates(intent)

    assert not plan.needs_clarification
    assert intent.label == "去年双十一"
    assert intent.comparison == "yoy"
    assert "o.order_date = make_date(EXTRACT(YEAR FROM end_date)::int + (-1), 11, 11)" == current
    assert "o.order_date = (make_date(EXTRACT(YEAR FROM end_date)::int + (-1), 11, 11) - INTERVAL '1 year')::date" == previous


@pytest.mark.parametrize("question", ["去年双十一和今年双十一销售额", "大前年双十一销售额"])
def test_conflicting_or_unsupported_campaign_scopes_clarify(question: str):
    plan = fallback_sql_plan(question, "sales_overview")

    assert plan.needs_clarification
    assert not plan.candidate_sql


@pytest.mark.parametrize(
    ("question", "capability"),
    [
        ("明年双十一销售额", "semantic_sql"),
        ("预测明年双十一销售额", "unsupported_forecast"),
        ("明年各商品需要备货多少？", "inventory_forecast"),
    ],
)
def test_named_future_campaign_preserves_explicit_forecast_routing(question: str, capability: str):
    assert match_capability(question).capability == capability


def test_year_qualified_campaign_answers_preserve_scope_and_report_no_data():
    def run_sql(sql: str) -> SQLExecutionResult:
        rows: list[dict[str, Any]] = [{"gmv": 500.0}] if "+ (0)" in sql else []
        return SQLExecutionResult(ok=True, sql=sql, executable_sql=sql, columns=["gmv"], rows=rows, row_count=len(rows), elapsed_ms=1)

    graph = build_agent_graph(RuleBasedGateway(Settings(llm_provider="mock")), sql_runner=run_sql)
    current = graph.invoke({"question": "今年双十一销售额"})
    history = [ConversationTurn(question=current["question"], query_spec=current["query_spec"])]
    previous = graph.invoke({"question": "那去年双十一呢？", "history": history})
    future = graph.invoke({"question": "明年双十一销售额"})

    assert "今年双十一" in current["answer"] and "500.00 元" in current["answer"]
    assert previous["query_spec"]["time_range"] == "去年双十一"
    assert previous["rows"] == [] and "去年双十一" in previous["answer"] and "未返回" in previous["answer"]
    assert future["rows"] == [] and "明年双十一" in future["answer"] and "未返回" in future["answer"]
