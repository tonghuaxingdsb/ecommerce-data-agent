from __future__ import annotations

import pytest

from ecommerce_agent.agent import build_agent_graph, stream_agent_events
from ecommerce_agent.conversation import ConversationTurn
from ecommerce_agent.llm import RuleBasedGateway
from ecommerce_agent.sql_tool import SQLExecutionResult


def stub_results(sql):
    if "share_pct" in sql:
        rows = [{"channel": "搜索", "gmv": 500, "share_pct": 50.0}]
    elif "avg_order_value" in sql:
        rows = [{"avg_order_value": 120}]
    else:
        rows = [{"gmv": 1000}]
    return SQLExecutionResult(
        ok=True, sql=sql, executable_sql=sql, columns=list(rows[0]), rows=rows, row_count=len(rows), elapsed_ms=1,
    )


@pytest.mark.parametrize(
    ("question", "scope", "predicates"),
    [
        ("近 30 天黑金会员客单价", "黑金会员", ("u.vip_level = '黑金'",)),
        ("近 30 天华东地区直播渠道销售额", "华东地区·直播渠道", ("r.area = '华东'", "o.channel = '直播'")),
        ("华东地区各渠道销售额占比", "华东地区", ("r.area = '华东'", "share_pct")),
    ],
)
def test_filter_scope_is_visible_in_answer_and_chart(question, scope, predicates):
    gateway = RuleBasedGateway()
    result = build_agent_graph(gateway, sql_runner=stub_results).invoke({"question": question})
    streamed = list(stream_agent_events({"question": question}, llm=gateway, sql_runner=stub_results))[-1]["result"]

    assert all(predicate in result["executed_sql"] for predicate in predicates)
    assert scope in result["answer"] == streamed["answer"]
    assert scope in result["chart"]["title"] == streamed["chart"]["title"]
    assert "已支付" in result["chart"]["title"]


def test_filter_scope_distinguishes_queries_with_the_same_result():
    graph = build_agent_graph(RuleBasedGateway(), sql_runner=stub_results)
    overall = graph.invoke({"question": "近 30 天客单价"})
    filtered = graph.invoke({"question": "近 30 天黑金会员客单价"})

    assert overall["rows"] == filtered["rows"]
    assert "统计范围" not in overall["answer"]
    assert "黑金" not in overall["chart"]["title"]
    assert overall["answer"] != filtered["answer"]
    assert overall["chart"]["title"] != filtered["chart"]["title"]


@pytest.mark.parametrize(
    ("question", "period"),
    [
        ("去年双十一华东地区销售额", "去年双十一"),
        ("2026年618华东地区销售额", "2026年618"),
        ("今天华东地区销售额", "今天"),
        ("上个月华东地区销售额", "上个月"),
    ],
)
def test_filtered_chart_title_separates_period_from_order_status(question, period):
    graph = build_agent_graph(RuleBasedGateway(), sql_runner=stub_results)
    result = graph.invoke({"question": question})
    assert result["chart"]["title"] == f"按整体统计{period}（已支付订单）的销售额/GMV（华东地区）"


def test_follow_up_describes_effective_inherited_and_replaced_filters():
    graph = build_agent_graph(RuleBasedGateway(), sql_runner=stub_results)
    initial = graph.invoke({"question": "华东地区直播渠道的销售额"})
    history = [ConversationTurn(question=initial["question"], query_spec=initial["query_spec"])]
    result = graph.invoke({"question": "搜索渠道呢", "history": history})

    for text in (result["answer"], result["chart"]["title"]):
        assert "华东地区·搜索渠道" in text
        assert "直播" not in text
