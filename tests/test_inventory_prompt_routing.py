from __future__ import annotations

import re

import pytest

from ecommerce_agent.agent import build_agent_graph
from ecommerce_agent.llm import RuleBasedGateway
from ecommerce_agent.sql_tool import SQLExecutionResult


def run_inventory_sql(sql):
    assert "recommended_restock" in sql
    return SQLExecutionResult(
        ok=True, sql=sql, executable_sql=sql, columns=[], rows=[], row_count=0, elapsed_ms=1
    )


@pytest.mark.parametrize(
    ("question", "horizon"),
    [
        ("未来 30 天各商品应补多少库存", "next_30_days"),
        ("按趋势估算下个月各商品应补多少库存", "next_calendar_month"),
        ("下月各商品库存还要补多少", "next_calendar_month"),
        ("未来 14 天库存规划", "next_14_days"),
    ],
)
def test_inventory_replenishment_questions_execute_registered_plan(question, horizon):
    graph = build_agent_graph(RuleBasedGateway(), sql_runner=run_inventory_sql)
    result = graph.invoke({"question": question})

    assert result["intent"] == "inventory_planning"
    assert result["query_spec"]["forecast_horizon"] == horizon
    assert result["executed_sql"]
    assert "没有商品需要补货" in result["answer"]


def test_inventory_guidance_contains_an_executable_example():
    graph = build_agent_graph(RuleBasedGateway(), sql_runner=run_inventory_sql)
    response = graph.invoke({"question": "近 30 天库存预测"})

    assert response["capability"] == "unsupported_forecast"
    assert not response["candidate_sql"]
    example = re.search(r"「([^」]+)」", response["answer"])[1]

    result = graph.invoke({"question": example})
    assert result["intent"] == "inventory_planning"
    assert result["executed_sql"]
