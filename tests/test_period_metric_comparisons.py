from __future__ import annotations

import json
from typing import Any

import psycopg
import pytest

from ecommerce_agent.agent import build_agent_graph
from ecommerce_agent.config import Settings
from ecommerce_agent.llm import LLMResult
from ecommerce_agent.sql_tool import SQLExecutionResult, execute_sql
from ecommerce_agent.text_to_sql import fallback_sql_plan, parse_sql_plan


@pytest.mark.parametrize(
    ("question", "message"),
    [
        ("各渠道销售额环比", "分组比较"),
        ("销量同比最高的前 5 个商品", "分组比较"),
        ("近30天退款订单数环比", "请比较整体"),
        ("近30天复购率同比", "请比较整体"),
        ("GMV by channel month over month", "Grouped comparisons"),
    ],
)
def test_unsupported_comparisons_clarify_instead_of_running_single_period(question: str, message: str):
    model_output = json.dumps({"candidate_sql": "SELECT SUM(o.amount) AS gmv FROM fact_orders o"})
    for plan in (
        fallback_sql_plan(question, "sales_overview"),
        parse_sql_plan(model_output, "sales_overview", question),
    ):
        assert plan.needs_clarification
        assert message in plan.clarifying_question
        assert not plan.candidate_sql


class _ConfiguredGateway:
    is_configured = True

    def complete(self, **kwargs: Any) -> LLMResult:
        payload = {"candidate_sql": "SELECT COUNT(DISTINCT o.order_id) AS orders FROM fact_orders o WHERE o.status = 'paid'"}
        return LLMResult(text=json.dumps(payload), configured=True)

    def summarize(self, **kwargs: Any) -> LLMResult:
        raise AssertionError("The agent must summarize deterministic comparison results directly")


def test_compare_orders_forces_sql_and_summarizes_both_periods():
    def run_sql(sql: str) -> SQLExecutionResult:
        assert "orders_change_pct" in sql
        assert "INTERVAL '59 days'" in sql
        row = {"current_orders": 45, "previous_orders": 50, "orders_change_pct": -10}
        return SQLExecutionResult(ok=True, sql=sql, executable_sql=sql, columns=list(row), rows=[row], row_count=1, elapsed_ms=1)

    result = build_agent_graph(_ConfiguredGateway(), sql_runner=run_sql).invoke({"question": "近 30 天订单量环比"})

    assert result["query_spec"]["comparison"] == "mom"
    assert result["columns"] == ["current_orders", "previous_orders", "orders_change_pct"]
    assert "近 30 天订单量为 45 单" in result["answer"]
    assert "前一周期订单量为 50 单" in result["answer"]
    assert "订单量环比下降 10.00%" in result["answer"]


DATABASE_URL = "postgresql://agent:agent@localhost:5432/ecommerce_agent"

ORDER_FIXTURE = """
WITH fact_orders (order_date, order_id, amount, quantity, status, channel) AS (
  VALUES
    (DATE '2026-11-25', 1, 120.0, 12, 'paid', '推荐'),
    (DATE '2026-11-25', 1, 80.0, 8, 'paid', '推荐'),
    (DATE '2026-11-20', 2, 10.0, 1, 'refunded', '搜索'),
    (DATE '2026-10-26', 3, 100.0, 10, 'paid', '广告'),
    (DATE '2026-10-04', 4, 50.0, 5, 'paid', '搜索'),
    (DATE '2026-10-01', 5, 1000.0, 100, 'pending', '搜索')
),
""".lstrip()


@pytest.fixture(scope="module")
def comparison_graph():
    try:
        with psycopg.connect(DATABASE_URL, connect_timeout=1):
            pass
    except psycopg.OperationalError:
        pytest.skip("PostgreSQL is not available.")

    settings = Settings(database_url=DATABASE_URL)

    def run_sql(sql: str) -> SQLExecutionResult:
        assert sql.startswith("WITH bounds AS")
        return execute_sql(ORDER_FIXTURE + sql.removeprefix("WITH "), settings)

    return build_agent_graph(_ConfiguredGateway(), sql_runner=run_sql)


@pytest.mark.parametrize(
    ("question", "expected_fields", "summary_parts"),
    [
        (
            "近30天销售额和订单量环比",
            {"current_gmv": 200, "previous_gmv": 150, "gmv_change_pct": 33.33,
             "current_orders": 1, "previous_orders": 2, "orders_change_pct": -50},
            ("销售额环比增长 33.33%", "订单量环比下降 50.00%"),
        ),
        (
            "近30天销量和客单价环比",
            {"current_units": 20, "previous_units": 15, "units_change_pct": 33.33,
             "current_avg_order_value": 200, "previous_avg_order_value": 75, "avg_order_value_change_pct": 166.67},
            ("销量环比增长 33.33%", "客单价环比增长 166.67%"),
        ),
        (
            "近30天订单量同比",
            {"current_orders": 1, "previous_orders": None, "orders_change_pct": None},
            ("缺少去年同期的订单量数据，无法计算同比",),
        ),
        (
            "近30天推荐渠道订单量环比",
            {"current_orders": 1, "previous_orders": 0, "orders_change_pct": None},
            ("前一周期订单量为 0 单", "比较基数为零，无法计算环比"),
        ),
        (
            "Order count for the last 30 days month over month",
            {"current_orders": 1, "previous_orders": 2, "orders_change_pct": -50},
            ("Order count decreased by 50.00% from the previous period.",),
        ),
    ],
)
def test_metric_comparison_values_in_postgresql(comparison_graph, question, expected_fields, summary_parts):
    result = comparison_graph.invoke({"question": question})

    assert not result["sql_error"]
    assert result["rows"] == [expected_fields]
    assert all(part in result["answer"] for part in summary_parts)
