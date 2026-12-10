from __future__ import annotations

import psycopg
import pytest

from ecommerce_agent.agent import build_agent_graph
from ecommerce_agent.answering import build_chinese_analysis
from ecommerce_agent.config import Settings
from ecommerce_agent.llm import RuleBasedGateway
from ecommerce_agent.sql_tool import execute_sql


DATABASE_URL = "postgresql://agent:agent@localhost:5432/ecommerce_agent"
ORDER_FIXTURE = """\
WITH fact_orders (order_date, order_id, amount, quantity, status, channel) AS (
  VALUES
    (DATE '2026-11-25', 1, 120.0, 12, 'paid', '推荐'),
    (DATE '2026-08-15', 2, 300.0, 3, 'paid', '搜索'),
    (DATE '2026-08-16', 3, 40.0, 1, 'refunded', '推荐'),
    (DATE '2026-05-30', 4, 100.0, 5, 'paid', '推荐')
),
"""
LEGACY_COLUMNS = [
    "current_gmv", "current_orders", "current_units", "previous_gmv", "previous_orders", "previous_units",
    "change_pct", "gmv_mom_pct", "current_avg_order_value",
]


@pytest.fixture(scope="module")
def comparison_graph():
    try:
        with psycopg.connect(DATABASE_URL, connect_timeout=1):
            pass
    except psycopg.OperationalError:
        pytest.skip("PostgreSQL is not available.")

    settings = Settings(database_url=DATABASE_URL)

    def run_sql(sql):
        assert sql.startswith("WITH ")
        return execute_sql(ORDER_FIXTURE + sql.removeprefix("WITH "), settings)

    return build_agent_graph(RuleBasedGateway(), sql_runner=run_sql)


@pytest.mark.parametrize(
    ("question", "comparison"),
    [
        ("2026年第一季度销售额同比", "同比"),
        ("2026年第一季度销售额环比", "环比"),
        ("去年双十一销售额同比", "同比"),
    ],
)
def test_gmv_comparison_uses_null_for_uncovered_periods(comparison_graph, question, comparison):
    result = comparison_graph.invoke({"question": question})

    assert not result["sql_error"]
    assert result["columns"] == LEGACY_COLUMNS
    assert result["rows"] == [dict.fromkeys(LEGACY_COLUMNS)]
    assert "没有可用的销售额数据" in result["answer"]
    assert f"无法计算{comparison}" in result["answer"]
    assert "0 单" not in result["answer"]


def test_gmv_comparison_keeps_zero_for_covered_period_without_matching_paid_orders(comparison_graph):
    result = comparison_graph.invoke({"question": "2026年第三季度推荐渠道销售额环比"})

    assert not result["sql_error"]
    assert result["columns"] == LEGACY_COLUMNS
    assert result["rows"] == [{
        "current_gmv": 0, "current_orders": 0, "current_units": 0,
        "previous_gmv": 100, "previous_orders": 1, "previous_units": 5,
        "change_pct": -100, "gmv_mom_pct": -100, "current_avg_order_value": None,
    }]
    assert "销售额环比下降 100.00%" in result["answer"]
    assert "本期订单量 0 单" in result["answer"]


def test_gmv_comparison_distinguishes_uncovered_current_period_from_covered_baseline(comparison_graph):
    result = comparison_graph.invoke({"question": "2027年第二季度销售额同比"})

    assert not result["sql_error"]
    assert result["rows"] == [{
        "current_gmv": None, "current_orders": None, "current_units": None,
        "previous_gmv": 100, "previous_orders": 1, "previous_units": 5,
        "change_pct": None, "gmv_mom_pct": None, "current_avg_order_value": None,
    }]
    assert "没有可用的销售额数据" in result["answer"]
    assert "去年同期销售额为 100.00 元" in result["answer"]
    assert "0 单" not in result["answer"]


def test_sales_comparison_does_not_render_legacy_zero_counts_without_current_gmv():
    answer = build_chinese_analysis(
        "2026年第一季度销售额同比", "sales_overview",
        [{"current_gmv": None, "current_orders": 0, "current_units": 0, "previous_gmv": None}],
    )

    assert "没有可用的销售额数据" in answer
    assert "0 单" not in answer
    assert "0 件" not in answer
