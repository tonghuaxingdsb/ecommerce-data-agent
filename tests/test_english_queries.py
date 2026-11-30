from __future__ import annotations

import pytest

from ecommerce_agent.agent import build_agent_graph
from ecommerce_agent.llm import RuleBasedGateway
from ecommerce_agent.sql_tool import SQLExecutionResult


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
        ("Show channels last month", "semantic_sql", "Please choose a metric"),
        ("Sales by salesperson last month", "semantic_sql", "Please choose a supported breakdown"),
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
