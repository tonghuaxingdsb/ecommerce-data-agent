from __future__ import annotations

import pytest

from ecommerce_agent.agent import build_agent_graph
from ecommerce_agent.answering import build_fallback_analysis
from ecommerce_agent.llm import RuleBasedGateway
from ecommerce_agent.sql_tool import SQLExecutionResult


@pytest.mark.parametrize(
    ("question", "expected"),
    [
        ("近 30 天销售额和客单价", ("销售额/GMV为 1029.20 万元", "客单价为 546.34 元")),
        ("近 30 天 GMV 和订单量分别是多少", ("销售额/GMV为 1029.20 万元", "订单量为 18,838")),
        (
            "近 30 天销售额、订单量和客单价",
            ("销售额/GMV为 1029.20 万元", "订单量为 18,838", "客单价为 546.34 元"),
        ),
        ("近 30 天客单价和销售额", ("客单价为 546.34 元", "销售额/GMV为 1029.20 万元")),
    ],
)
def test_chinese_multi_metric_scalar_answers_include_every_value_in_mention_order(question, expected):
    row = {"avg_order_value": 546.34, "orders": 18838, "gmv": 10292029.42}

    def run_sql(sql):
        return SQLExecutionResult(
            ok=True,
            sql=sql,
            executable_sql=sql,
            columns=list(row),
            rows=[row],
            row_count=1,
            elapsed_ms=1.0,
        )

    graph = build_agent_graph(llm=RuleBasedGateway(), sql_runner=run_sql)
    result = graph.invoke({"question": question})

    answer = result["answer"]
    assert all(fragment in answer for fragment in expected), answer
    positions = [answer.index(fragment) for fragment in expected]
    assert positions == sorted(positions)


def test_chinese_multi_metric_breakdown_constrains_each_extreme_to_returned_groups():
    answer = build_fallback_analysis(
        "各渠道销售额和订单量前2",
        "channel_analysis",
        [
            {"channel": "搜索", "orders": 18000, "gmv": 2500.0},
            {"channel": "直播", "orders": 12000, "gmv": 4000.0},
        ],
        "zh",
    )

    assert "返回的 2 组数据中" in answer
    assert "销售额/GMV最高的是渠道「直播」，为 4000.00 元" in answer
    assert "订单量最高的是渠道「搜索」，为 18,000" in answer


def test_chinese_multi_metric_answers_distinguish_missing_values_from_zero():
    answer = build_fallback_analysis(
        "近 30 天复购率、销量和客单价",
        "sales_overview",
        [{"repurchase_rate_pct": 7.125, "units": 0, "avg_order_value": None}],
        "zh",
    )

    assert "复购率为 7.12%" in answer
    assert "销量为 0" in answer
    assert "客单价无可用数据" in answer


def test_chinese_daily_multi_metric_answers_do_not_sum_average_order_values():
    answer = build_fallback_analysis(
        "近 7 天每日销售额和客单价趋势",
        "sales_overview",
        [
            {"order_date": "2026-12-01", "gmv": 3000, "avg_order_value": 250},
            {"order_date": "2026-12-02", "gmv": 6000, "avg_order_value": 125},
        ],
        "zh",
    )

    assert "销售额/GMV最高的是日期「2026-12-02」，为 6000.00 元" in answer
    assert "客单价最高的是日期「2026-12-01」，为 250.00 元" in answer
