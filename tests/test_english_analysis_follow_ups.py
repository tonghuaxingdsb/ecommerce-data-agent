from __future__ import annotations

import json

import pytest

import ecommerce_agent.agent as agent
from ecommerce_agent.conversation import ConversationTurn
from ecommerce_agent.llm import RuleBasedGateway
from ecommerce_agent.sql_tool import SQLExecutionResult
from ecommerce_agent.text_to_sql import fallback_sql_plan, parse_sql_plan


@pytest.fixture
def graph(monkeypatch):
    monkeypatch.setattr(agent, "retrieve_rag_context", lambda question: ("", "", []))

    def run_sql(sql):
        if "AS orders" in sql:
            row = {"orders": 4605}
        elif "AS units" in sql:
            row = {"units": 7401}
        elif "GROUP BY r.area" in sql:
            row = {"area": "华东", "gmv": 2501322.28}
        elif "GROUP BY o.channel" in sql:
            row = {"channel": "搜索", "gmv": 2501322.28}
        else:
            row = {"gmv": 2501322.28}
        return SQLExecutionResult(
            ok=True, sql=sql, executable_sql=sql, columns=list(row), rows=[row], row_count=1, elapsed_ms=1,
        )

    return agent.build_agent_graph(RuleBasedGateway(), sql_runner=run_sql)


def ask_follow_up(graph, first, question):
    previous = graph.invoke({"question": first})
    history = [ConversationTurn(question=first, query_spec=previous["query_spec"])]
    return graph.invoke({"question": question, "history": history})


@pytest.mark.parametrize(
    ("question", "metric", "sql_fragment", "answer_fragment"),
    [
        ("what about orders?", "orders", "COUNT(DISTINCT o.order_id) AS orders", "4,605"),
        ("and units?", "units", "SUM(o.quantity) AS units", "7,401"),
    ],
)
def test_english_metric_follow_up_keeps_period_and_filters(graph, question, metric, sql_fragment, answer_fragment):
    result = ask_follow_up(graph, "sales in east china last month", question)

    spec = result["query_spec"]
    assert spec["metrics"] == (metric,)
    assert spec["time_range"] == "上个月"
    assert spec["dimensions"] == ()
    assert {item["field"]: item["value"] for item in spec["filters"]} == {"area": "华东", "status": "paid"}
    assert "date_trunc('month', end_date - INTERVAL '1 month')" in result["executed_sql"]
    assert "r.area = '华东'" in result["executed_sql"]
    assert sql_fragment in result["executed_sql"]
    assert "Region = East China" in result["answer"]
    assert answer_fragment in result["answer"]


@pytest.mark.parametrize("question", ["and by region?", "what about regions?"])
def test_english_grouping_follow_up_keeps_metric_and_period(graph, question):
    result = ask_follow_up(graph, "sales by channel last month", question)

    spec = result["query_spec"]
    assert not spec["needs_clarification"]
    assert spec["metrics"] == ("gmv",)
    assert spec["time_range"] == "上个月"
    assert spec["dimensions"] == ("area",)
    assert "date_trunc('month', end_date - INTERVAL '1 month')" in result["executed_sql"]
    assert "SUM(o.amount) AS gmv" in result["executed_sql"]
    assert "GROUP BY r.area" in result["executed_sql"]
    assert "GROUP BY o.channel" not in result["executed_sql"]
    assert result["chart"]["x"] == "area"


def test_model_suggestions_cannot_discard_inherited_scope_on_english_metric_change():
    previous = fallback_sql_plan("sales by channel in East China last month", "sales_overview").query_spec
    candidate = json.dumps({
        "candidate_sql": "SELECT 1 AS units",
        "query_spec": {
            "metrics": ["units"],
            "time_range": "本月",
            "dimensions": ["product"],
            "filters": [{"field": "area", "operator": "=", "value": "华南"}],
        },
    })

    plan = parse_sql_plan(candidate, "sales_overview", "what about orders?", inherited_query_spec=previous)

    assert plan.query_spec["metrics"] == ("orders",)
    assert plan.query_spec["time_range"] == "上个月"
    assert plan.query_spec["dimensions"] == ("channel",)
    assert "r.area = '华东'" in plan.candidate_sql
    assert "GROUP BY o.channel" in plan.candidate_sql
    assert "COUNT(DISTINCT o.order_id) AS orders" in plan.candidate_sql


def test_configured_gateway_compiles_an_english_metric_follow_up_from_the_stored_query(monkeypatch):
    class ConfiguredGateway(RuleBasedGateway):
        @property
        def is_configured(self):
            return True

        def complete(self, **kwargs):
            pytest.fail("The prior query and explicit metric are sufficient to compile the follow-up")

    monkeypatch.setattr(agent, "retrieve_rag_context", lambda question: ("", "", []))
    previous = fallback_sql_plan("sales in East China last month", "sales_overview").query_spec

    def run_sql(sql):
        assert "r.area = '华东'" in sql
        assert "COUNT(DISTINCT o.order_id) AS orders" in sql
        return SQLExecutionResult(
            ok=True, sql=sql, executable_sql=sql, columns=["orders"], rows=[{"orders": 42}], row_count=1, elapsed_ms=1,
        )

    graph = agent.build_agent_graph(ConfiguredGateway(), sql_runner=run_sql)
    result = graph.invoke({"question": "what about orders?", "history": [ConversationTurn(question="Sales", query_spec=previous)]})
    assert "generate_sql:structured_follow_up" in result["trace"]
    assert result["query_spec"]["time_range"] == "上个月"


def test_english_group_change_keeps_share_and_metric_change_replaces_it():
    previous = fallback_sql_plan("revenue share by channel last month", "sales_overview").query_spec
    regrouped = fallback_sql_plan("and by region?", "sales_overview", inherited_query_spec=previous)
    metric_changed = fallback_sql_plan("what about orders?", "sales_overview", inherited_query_spec=previous)

    assert regrouped.query_spec["analysis_type"] == "share"
    assert regrouped.query_spec["dimensions"] == ("area",)
    assert "share_pct" in regrouped.candidate_sql
    assert metric_changed.query_spec["analysis_type"] == "aggregate"
    assert metric_changed.query_spec["dimensions"] == ("channel",)
    assert "COUNT(DISTINCT o.order_id) AS orders" in metric_changed.candidate_sql


@pytest.mark.parametrize(
    ("question", "capability", "area"),
    [
        ("what about south china?", "semantic_sql", "华南"),
        ("what about the weather?", "out_of_scope", None),
    ],
)
def test_english_follow_up_distinguishes_filters_from_unrelated_topics(graph, question, capability, area):
    result = ask_follow_up(graph, "sales in east china last month", question)

    assert result["capability"] == capability
    if area is None:
        assert result["inherited_query_spec"] == {}
        assert not result["candidate_sql"]
    else:
        assert result["query_spec"]["metrics"] == ("gmv",)
        assert result["query_spec"]["time_range"] == "上个月"
        assert f"r.area = '{area}'" in result["executed_sql"]


@pytest.mark.parametrize("question", ["what about orders?", "and by region?"])
def test_english_analysis_follow_up_requires_usable_query_context(graph, question):
    incomplete = ConversationTurn(
        question="sales by channel last month",
        query_spec={"capability": "semantic_sql", "metrics": ("gmv",), "needs_clarification": True},
    )
    for history in ([], [incomplete]):
        result = graph.invoke({"question": question, "history": history})

        assert not result["candidate_sql"]
        assert result["inherited_query_spec"] == {}
        assert result["query_spec"]["needs_clarification"]


def test_new_english_query_does_not_inherit_previous_filters(graph):
    result = ask_follow_up(graph, "sales in east china last month", "how many orders this month?")

    spec = result["query_spec"]
    assert spec["metrics"] == ("orders",)
    assert spec["time_range"] == "本月"
    assert {item["field"]: item["value"] for item in spec["filters"]} == {"status": "paid"}
