from __future__ import annotations

from typing import Any

import pytest

from ecommerce_agent.agent import build_agent_graph, stream_agent_events
from ecommerce_agent.answering import build_fallback_analysis
from ecommerce_agent.config import Settings
from ecommerce_agent.conversation import ConversationTurn
from ecommerce_agent.llm import build_gateway
from ecommerce_agent.sql_tool import SQLExecutionResult
from ecommerce_agent.text_to_sql import fallback_sql_plan


def _result(sql: str, columns: list[str], rows: list[dict[str, Any]]) -> SQLExecutionResult:
    return SQLExecutionResult(
        ok=True, sql=sql, executable_sql=sql, columns=columns, rows=rows, row_count=len(rows), elapsed_ms=1
    )


def _repurchase_result(sql: str) -> SQLExecutionResult:
    row = {"product_name": "测试商品", "paid_users": 80, "repeat_users": 40, "repurchase_rate_pct": 50.0}
    return _result(sql, list(row), [row])


@pytest.mark.parametrize("provider", ["mock", "deepseek"])
def test_offline_ranking_followup_uses_current_metric(provider: str):
    def run_sql(sql: str) -> SQLExecutionResult:
        if "repurchase_rate_pct" in sql:
            return _repurchase_result(sql)
        assert "ORDER BY units DESC" in sql
        return _result(sql, ["product_name", "units"], [{"product_name": "测试商品", "units": 3920}])

    gateway = build_gateway(Settings(llm_provider=provider, deepseek_api_key=None))
    graph = build_agent_graph(gateway, sql_runner=run_sql)
    first = graph.invoke({"question": "什么商品的复购率高"})
    history = [ConversationTurn(question=first["question"], query_spec=first["query_spec"])]

    second = graph.invoke({"question": "那销量呢？", "history": history})

    assert second["query_spec"]["metrics"] == ("units",)
    assert second["query_spec"]["dimensions"] == ("product",)
    assert second["columns"] == ["product_name", "units"]
    assert "按销量看，商品「测试商品」排名最高" in second["answer"]
    assert "3,920" in second["answer"]
    assert all(text not in second["answer"] for text in ("None", "0.00 元", "0 单", "贡献", "复购率"))


@pytest.mark.parametrize(
    ("question", "group", "label"),
    [
        ("各等级各渠道销售额", {"channel": "搜索"}, "渠道「搜索」"),
        ("各会员等级各渠道销售额", {"channel": "搜索"}, "渠道「搜索」"),
        ("各等级商品销售额", {"product_name": "测试商品"}, "商品「测试商品」"),
    ],
)
def test_offline_sales_ranking_identifies_the_full_group(question, group, label):
    rows = [
        {**group, "vip_level": "普通", "gmv": 10366497.26},
        {**group, "vip_level": "银卡", "gmv": 6401502.74},
    ]

    answer = build_fallback_analysis(question, "sales_overview", rows, "zh")

    assert f"{label} × 会员等级「普通」" in answer
    assert "返回的 2 组数据中" in answer
    assert "最高" in answer and "1036.65 万元" in answer


def test_offline_ascending_ranking_identifies_the_lowest_group():
    rows = [
        {"channel": "直播", "vip_level": "黑金", "orders": 13},
        {"channel": "搜索", "vip_level": "金卡", "orders": 42},
    ]
    answer = build_fallback_analysis("各等级各渠道订单量最低", "general_analysis", rows, "zh")

    assert "渠道「直播」" in answer and "会员等级「黑金」" in answer
    assert "最低" in answer and "13" in answer


def test_offline_channel_ranking_keeps_the_channel_total():
    answer = build_fallback_analysis("各渠道销售额", "sales_overview", [{"channel": "搜索", "gmv": 16768000}], "zh")

    assert "渠道「搜索」排名最高" in answer and "1676.80 万元" in answer
    assert "会员等级" not in answer


def test_daily_ranking_names_the_channel_and_date_instead_of_reporting_a_daily_total():
    rows = [
        {"channel": "搜索", "order_date": "2026-11-11", "gmv": 3000},
        {"channel": "直播", "order_date": "2026-11-11", "gmv": 2000},
    ]
    answer = build_fallback_analysis("各渠道每日销售额趋势", "sales_overview", rows, "zh")

    assert "渠道「搜索」 × 日期「2026-11-11」" in answer
    assert "3000.00 元" in answer and "当日指标值" not in answer


def test_repurchase_ranking_keeps_the_sample_with_the_full_group():
    row = {"channel": "社群", "vip_level": "金卡", "paid_users": 80, "repeat_users": 10, "repurchase_rate_pct": 12.5}
    answer = build_fallback_analysis("各等级各渠道复购率最低", "user_analysis", [row], "zh")

    assert "渠道「社群」 × 会员等级「金卡」" in answer
    assert "最低" in answer and "12.50%" in answer
    assert "购买用户 80 人" in answer and "复购用户 10 人" in answer


def test_contribution_ranking_distinguishes_groups_with_the_same_channel():
    rows = [
        {
            "channel": "搜索", "vip_level": "普通", "current_gmv": 130, "previous_gmv": 100,
            "gmv_change": 30, "contribution_pct": 75,
        },
        {
            "channel": "搜索", "vip_level": "银卡", "current_gmv": 50, "previous_gmv": 40,
            "gmv_change": 10, "contribution_pct": 25,
        },
    ]
    answer = build_fallback_analysis("近30天各等级各渠道销售额增长贡献", "sales_overview", rows, "zh")

    assert answer.startswith("渠道「搜索」 × 会员等级「普通」")
    assert "增量 30.00 元" in answer and "渠道「搜索」 × 会员等级「银卡」" in answer


def test_product_summary_uses_only_available_values_without_query_spec():
    answer = build_fallback_analysis(
        "查看商品数据",
        "product_analysis",
        [{"product_name": "测试商品", "category": None, "gmv": None, "units": 3920}],
        "zh",
    )

    assert "测试商品" in answer
    assert "销量 3,920 件" in answer
    assert all(text not in answer for text in ("None", "类目", "销售额", "订单量", "贡献"))


def test_offline_chart_title_only_describes_analysis_in_query_and_stream():
    question = "什么商品的复购率高"
    gateway = build_gateway(Settings(llm_provider="mock", deepseek_api_key=None))

    result = build_agent_graph(gateway, sql_runner=_repurchase_result).invoke({"question": question})
    stream_result = list(stream_agent_events({"question": question}, llm=gateway, sql_runner=_repurchase_result))[-1]
    title = fallback_sql_plan(question, "user_analysis").summary

    assert result["chart"]["title"] == title
    assert stream_result["result"]["chart"]["title"] == title
    assert "provider" not in title


@pytest.mark.parametrize(
    ("question", "language", "expected"),
    [
        ("1999 年销售额", "zh", "现有数据中没有 1999 年符合查询条件的记录。"),
        ("GMV in 1999", "en", "The available data has no records matching the query for 1999."),
    ],
)
def test_explicit_year_reports_empty_results_in_the_query_language(question, language, expected):
    gateway = build_gateway(Settings(llm_provider="mock", deepseek_api_key=None))
    graph = build_agent_graph(gateway, sql_runner=lambda sql: _result(sql, ["gmv"], []))

    result = graph.invoke({"question": question})

    assert result["response_language"] == language
    assert result["columns"] == ["gmv"]
    assert result["answer"] == expected
    assert "summarize_result:empty_year" in result["trace"]
