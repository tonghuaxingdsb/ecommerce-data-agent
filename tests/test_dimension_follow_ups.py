from __future__ import annotations

import re

import pytest

import ecommerce_agent.agent as agent
from ecommerce_agent.config import Settings
from ecommerce_agent.conversation import ConversationTurn
from ecommerce_agent.llm import DeepSeekGateway
from ecommerce_agent.sql_tool import SQLExecutionResult
from ecommerce_agent.text_to_sql import fallback_sql_plan


@pytest.fixture(autouse=True)
def no_pgvector_lookup(monkeypatch):
    monkeypatch.setattr(agent, "retrieve_rag_context", lambda question: ("", "", []))


def capture_sql(sql: str) -> SQLExecutionResult:
    return SQLExecutionResult(
        ok=True, sql=sql, executable_sql=sql, columns=[], rows=[], row_count=0, elapsed_ms=0, error=None,
    )


@pytest.mark.parametrize(
    ("previous", "question", "dimensions", "group_by", "chart_x"),
    [
        ("各渠道销售额", "各地区呢？", ("area",), "r.area", "area"),
        ("各渠道销售额", "改成按地区", ("area",), "r.area", "area"),
        ("各渠道销售额", "换成地区", ("area",), "r.area", "area"),
        ("各渠道销售额", "看看地区", ("area",), "r.area", "area"),
        ("各商品销售额", "那按渠道呢？", ("channel",), "o.channel", "channel"),
        ("各商品销售额", "那按类目呢？", ("category",), "p.category", "category"),
        ("各商品销售额", "改成按渠道和地区", ("channel", "area"), "o.channel, r.area", None),
    ],
)
def test_offline_dimension_follow_up_replaces_the_previous_grouping(previous, question, dimensions, group_by, chart_x):
    gateway = DeepSeekGateway(Settings(deepseek_api_key=None))
    graph = agent.build_agent_graph(gateway, sql_runner=capture_sql)
    initial = graph.invoke({"question": previous})
    result = graph.invoke({
        "question": question,
        "history": [ConversationTurn(question=previous, query_spec=initial["query_spec"])],
    })

    assert result["query_spec"]["dimensions"] == dimensions
    assert result["plan"]["query_spec"] == result["query_spec"]
    assert result["plan"]["chart_type"] == ("table" if chart_x is None else "bar")
    assert result["plan"]["chart_x"] == chart_x
    assert result["executed_sql"] == result["candidate_sql"] == result["plan"]["candidate_sql"]
    assert re.search(r"^GROUP BY (.+)$", result["executed_sql"], re.MULTILINE)[1] == group_by
    assert "LIMIT" not in result["executed_sql"]


def test_regrouping_keeps_inherited_metric_period_and_filter_for_configured_gateway():
    class ConfiguredGateway(DeepSeekGateway):
        @property
        def is_configured(self) -> bool:
            return True

        def complete(self, **kwargs):
            pytest.fail("A dimension change with a known query spec should use the semantic compiler")

    previous = "上个月华东地区各商品订单量"
    initial = fallback_sql_plan(previous, "product_analysis")
    graph = agent.build_agent_graph(ConfiguredGateway(Settings(deepseek_api_key=None)), sql_runner=capture_sql)
    result = graph.invoke({
        "question": "那按渠道呢？",
        "history": [ConversationTurn(question=previous, query_spec=initial.query_spec)],
    })

    assert result["query_spec"]["metrics"] == ("orders",)
    assert result["query_spec"]["dimensions"] == ("channel",)
    assert result["query_spec"]["time_range"] == initial.query_spec["time_range"]
    assert result["query_spec"]["filters"] == initial.query_spec["filters"]
    assert result["plan"]["chart_y"] == "orders"
    assert "COUNT(DISTINCT o.order_id) AS orders" in result["executed_sql"]
    assert "r.area = '华东'" in result["executed_sql"]
    assert "GROUP BY o.channel\n" in result["executed_sql"]
