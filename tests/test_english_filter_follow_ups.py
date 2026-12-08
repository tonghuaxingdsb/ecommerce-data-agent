from __future__ import annotations

import json

import pytest

from ecommerce_agent.agent import build_agent_graph
from ecommerce_agent.conversation import ConversationTurn
from ecommerce_agent.llm import RuleBasedGateway
from ecommerce_agent.sql_tool import SQLExecutionResult
from ecommerce_agent.text_to_sql import fallback_sql_plan, parse_sql_plan


@pytest.mark.parametrize(
    ("first", "question", "dimensions", "expected_filters", "scope"),
    [
        ("sales in east china last month", "what about south china?", (), {"area": "华南"}, "Region = South China"),
        ("sales in east china last month", "what about the north region?", (), {"area": "华北"}, "Region = North China"),
        (
            "sales by channel in east china last month", "and the search channel?", ("channel",),
            {"area": "华东", "channel": "搜索"}, "Channel = Search",
        ),
    ],
)
def test_english_filter_follow_up_preserves_query_context(first, question, dimensions, expected_filters, scope):
    def run_sql(sql):
        row = {"gmv": 42}
        if "GROUP BY o.channel" in sql:
            row["channel"] = "搜索"
        return SQLExecutionResult(
            ok=True, sql=sql, executable_sql=sql, columns=list(row), rows=[row], row_count=1, elapsed_ms=1,
        )

    graph = build_agent_graph(RuleBasedGateway(), sql_runner=run_sql)
    previous = graph.invoke({"question": first})
    history = [ConversationTurn(question=first, query_spec=previous["query_spec"])]
    result = graph.invoke({"question": question, "history": history})

    spec = result["query_spec"]
    assert spec["capability"] == "semantic_sql"
    assert spec["metrics"] == ("gmv",)
    assert spec["time_range"] == "上个月"
    assert spec["dimensions"] == dimensions
    filters = {item["field"]: item["value"] for item in spec["filters"]}
    assert filters == {"status": "paid", **expected_filters}
    assert "date_trunc('month', end_date - INTERVAL '1 month')" in result["executed_sql"]
    if "area" in expected_filters:
        assert f"r.area = '{expected_filters['area']}'" in result["executed_sql"]
    if "channel" in expected_filters:
        assert f"o.channel = '{expected_filters['channel']}'" in result["executed_sql"]
    assert scope in result["answer"] and "CNY 42.00" in result["answer"]


def test_filter_follow_up_uses_inherited_plan_instead_of_model_suggestions():
    previous = fallback_sql_plan("order count in east china last month", "sales_overview").query_spec
    candidate = json.dumps({
        "candidate_sql": "SELECT 42 AS gmv",
        "query_spec": {"metrics": ["gmv"], "time_range": "本月"},
    })

    plan = parse_sql_plan(candidate, "sales_overview", "same for South China", inherited_query_spec=previous)

    assert plan.query_spec["metrics"] == ("orders",)
    assert plan.query_spec["time_range"] == "上个月"
    assert "r.area = '华南'" in plan.candidate_sql
    assert "COUNT(DISTINCT o.order_id) AS orders" in plan.candidate_sql


def test_filter_follow_up_keeps_comparison_in_the_english_answer():
    def run_sql(sql):
        assert "r.area = '华南'" in sql
        row = {"current_orders": 12, "previous_orders": 10, "orders_change_pct": 20}
        return SQLExecutionResult(
            ok=True, sql=sql, executable_sql=sql, columns=list(row), rows=[row], row_count=1, elapsed_ms=1,
        )

    first = "order count in east china last month MoM"
    previous = fallback_sql_plan(first, "sales_overview")
    graph = build_agent_graph(RuleBasedGateway(), sql_runner=run_sql)
    result = graph.invoke({
        "question": "what about south china?",
        "history": [ConversationTurn(question=first, query_spec=previous.query_spec)],
    })

    assert result["query_spec"]["comparison"] == "mom"
    assert "Order count increased by 20.00%" in result["answer"]


def test_configured_provider_uses_structured_query_for_filter_only_follow_up():
    class ConfiguredGateway(RuleBasedGateway):
        @property
        def is_configured(self) -> bool:
            return True

        def complete(self, **kwargs):
            pytest.fail("A recognized filter change should be compiled from the prior query")

    first = "sales in east china last month"
    previous = fallback_sql_plan(first, "sales_overview")

    def run_sql(sql):
        return SQLExecutionResult(
            ok=True, sql=sql, executable_sql=sql, columns=["gmv"], rows=[{"gmv": 42}], row_count=1, elapsed_ms=1,
        )

    graph = build_agent_graph(ConfiguredGateway(), sql_runner=run_sql)
    result = graph.invoke({
        "question": "what about south china?",
        "history": [ConversationTurn(question=first, query_spec=previous.query_spec)],
    })

    assert "generate_sql:structured_follow_up" in result["trace"]
    assert "r.area = '华南'" in result["executed_sql"]


def test_filter_only_phrase_cannot_inherit_an_unrelated_or_unresolved_query():
    def run_sql(sql):
        pytest.fail(f"Unexpected SQL: {sql}")

    graph = build_agent_graph(RuleBasedGateway(), sql_runner=run_sql)
    previous = fallback_sql_plan("sales in east china last month", "sales_overview").query_spec
    for question, history in (
        ("and the search channel?", []),
        ("what about the weather?", [ConversationTurn(question="Sales", query_spec=previous)]),
        ("what about south china?", [ConversationTurn(question="Sales", query_spec={**previous, "needs_clarification": True})]),
    ):
        result = graph.invoke({"question": question, "history": history})
        assert result["capability"] == "out_of_scope"
        assert not result["candidate_sql"]
