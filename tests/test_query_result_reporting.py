from __future__ import annotations

import json

import psycopg
import pytest

from ecommerce_agent.agent import build_agent_graph
from ecommerce_agent.answering import build_fallback_analysis
from ecommerce_agent.config import Settings
from ecommerce_agent.llm import build_gateway
from ecommerce_agent.sql_tool import SQLExecutionResult
from ecommerce_agent.text_to_sql import fallback_sql_plan, parse_sql_plan


@pytest.mark.parametrize(
    ("question", "metric", "period"),
    [("去年销售额", "gmv", "去年"), ("去年订单量", "orders", "去年"), ("上季度销售额", "gmv", "上季度")],
)
def test_relative_period_without_observations_returns_no_rows(question, metric, period):
    try:
        connection = psycopg.connect("postgresql://agent:agent@localhost:5432/ecommerce_agent", connect_timeout=1)
    except psycopg.OperationalError:
        pytest.skip("PostgreSQL is not available.")
    with connection:
        connection.execute("CREATE TEMP TABLE fact_orders (order_id int, order_date date, status text, amount numeric)")
        connection.execute("INSERT INTO fact_orders VALUES (1, '2026-11-25', 'paid', 0), (2, '2026-11-25', 'refunded', 12)")
        model_plan = json.dumps({"candidate_sql": "SELECT 0 AS " + metric})
        plan = parse_sql_plan(model_plan, "sales_overview", question)
        rows = connection.execute(plan.candidate_sql).fetchall()
        assert rows == []
        assert build_fallback_analysis(question, "sales_overview", rows, "zh", plan.query_spec) == (
            f"{period}没有符合查询条件的数据。"
        )
        paid = fallback_sql_plan("本季度销售额", "sales_overview")
        assert connection.execute(paid.candidate_sql).fetchall() == [(0,)]


def test_null_sales_aggregate_is_not_formatted_as_zero():
    answer = build_fallback_analysis("去年销售额", "sales_overview", [{"gmv": None}], "zh")
    assert "去年没有可用的" in answer
    assert "0.00" not in answer


@pytest.mark.parametrize("question", ["各渠道退款订单数", "退款订单有多少"])
def test_refund_chart_title_matches_sql_status(question):
    def run_sql(sql):
        assert "o.status = 'refunded'" in sql
        row = {"refunded_orders": 4}
        if "GROUP BY" in sql:
            row["channel"] = "搜索"
        return SQLExecutionResult(
            ok=True, sql=sql, executable_sql=sql, columns=list(row), rows=[row], row_count=1, elapsed_ms=1
        )

    gateway = build_gateway(Settings(llm_provider="mock"))
    result = build_agent_graph(gateway, sql_runner=run_sql).invoke({"question": question})
    assert result["chart"]["title"].endswith("的退款订单数。")
    assert "paid" not in result["chart"]["title"]


@pytest.mark.parametrize(
    ("question", "rows", "expected"),
    [
        ("last week GMV", [{"gmv": 2256567.72}], "GMV was CNY 2,256,567.72."),
        (
            "GMV by channel last month",
            [{"channel": "搜索", "gmv": 2803244.17}, {"channel": "推荐", "gmv": 100}],
            "GMV was CNY 2,803,244.17 for channel Search. The results table includes 2 groups.",
        ),
        ("how many orders last week", [{"orders": 3230, "gmv": None}], "Order count was 3,230."),
        ("new users in the last 30 days", [{"registered_users": 641}], "New registration count was 641."),
        (
            "users by membership tier",
            [
                {"vip_level": "普通", "users": 12327},
                {"vip_level": "银卡", "users": 4654},
                {"vip_level": "金卡", "users": 2418},
                {"vip_level": "黑金", "users": 601},
            ],
            "User count by membership tier: Standard 12,327, Silver 4,654, Gold 2,418, Black Gold 601.",
        ),
        ("last year GMV", [{"gmv": None}], "The query returned no usable metric values for the selected scope."),
    ],
)
def test_english_offline_answers_describe_and_format_values(question, rows, expected):
    assert build_fallback_analysis(question, "sales_overview", rows, "en") == expected
