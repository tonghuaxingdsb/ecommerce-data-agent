from __future__ import annotations

import pytest

from ecommerce_agent.agent import build_agent_graph
from ecommerce_agent.llm import RuleBasedGateway
from ecommerce_agent.sql_tool import SQLExecutionResult
from ecommerce_agent.text_to_sql import fallback_sql_plan


@pytest.mark.parametrize(
    ("question", "scope"),
    [
        ("未来 30 天华东地区各商品补货量", "地区"),
        ("未来 30 天按地区各商品补货量", "地区"),
        ("未来 30 天黑金会员各商品补货量", "会员"),
        ("未来 30 天按VIP补货多少", "会员"),
        ("未来 30 天直播渠道各商品补货量", "渠道"),
        ("未来 30 天各商品补货量按渠道", "渠道"),
        ("未来 30 天各省补货量", "地区"),
        ("未来 30 天各市补货量", "地区"),
        ("未来 30 天各店铺补货量", "门店"),
        ("未来 30 天各商家补货量", "商家"),
        ("未来 30 天按市统计补货量", "地区"),
        ("未来 30 天分店铺补货量", "门店"),
    ],
)
def test_scoped_inventory_plan_clarifies_without_executing_sql(question, scope):
    def unexpected_query(sql):
        pytest.fail("Inventory planning must clarify the unsupported scope before querying stock")

    plan = fallback_sql_plan(question, "inventory_planning")

    assert plan.needs_clarification
    assert plan.candidate_sql == ""
    assert scope in plan.clarifying_question
    assert "商品总库存" in plan.clarifying_question

    result = build_agent_graph(llm=RuleBasedGateway(), sql_runner=unexpected_query).invoke({"question": question})

    assert result["plan"]["needs_clarification"]
    assert result["candidate_sql"] == ""
    assert not result.get("executed_sql")
    assert plan.clarifying_question in result["answer"]


@pytest.mark.parametrize(
    ("question", "horizon"),
    [
        ("未来 30 天各商品补货量", "next_30_days"),
        ("按趋势估算下个月各商品应补多少库存", "next_calendar_month"),
        ("为节省库存空间，未来 30 天按商品计算补货量", "next_30_days"),
        ("未来 30 天按市场需求估算各商品补货量", "next_30_days"),
        ("未来 30 天各 SKU 补货量", "next_30_days"),
    ],
)
def test_inventory_plan_uses_product_stock_without_a_scope_override(question, horizon):
    seen_sql = []

    def run_sql(sql):
        seen_sql.append(sql)
        return SQLExecutionResult(
            ok=True, sql=sql, executable_sql=sql, columns=[], rows=[], row_count=0, elapsed_ms=1,
        )

    result = build_agent_graph(llm=RuleBasedGateway(), sql_runner=run_sql).invoke({"question": question})

    assert not result["plan"]["needs_clarification"]
    assert result["query_spec"]["capability"] == "inventory_forecast"
    assert result["query_spec"]["dimensions"] == ("product",)
    assert result["query_spec"]["forecast_horizon"] == horizon
    assert result["query_spec"]["filters"] == ({"field": "status", "operator": "=", "value": "paid"},)
    assert seen_sql == [result["candidate_sql"]]
    assert "dim_product" in seen_sql[0]
    assert "current_stock" in seen_sql[0]
    assert "recommended_restock" in seen_sql[0]
