from __future__ import annotations

import json
from functools import partial

import psycopg
import pytest

from ecommerce_agent.agent import build_agent_graph
from ecommerce_agent.answering import build_fallback_analysis
from ecommerce_agent.config import Settings
from ecommerce_agent.llm import RuleBasedGateway
from ecommerce_agent.sql_tool import execute_sql
from ecommerce_agent.text_to_sql import fallback_sql_plan, parse_sql_plan


@pytest.mark.parametrize(
    ("question", "dimension"),
    [
        ("各渠道销售额占比", "channel"),
        ("各商品销售额占比前5", "product_name"),
        ("各会员等级销售额占比", "vip_level"),
        ("各地区的销售占比", "area"),
    ],
)
def test_sales_share_uses_percentages_even_when_model_supplies_a_ranking(question, dimension):
    candidate = json.dumps({"candidate_sql": "SELECT SUM(o.amount) AS gmv FROM fact_orders o"})
    offline = fallback_sql_plan(question, "sales_overview")
    model = parse_sql_plan(candidate, "sales_overview", question)
    assert not model.needs_clarification
    assert model.candidate_sql == offline.candidate_sql
    assert "SUM(SUM(o.amount)) OVER ()" in model.candidate_sql
    assert (model.chart_x, model.chart_y) == (dimension, "share_pct")
    assert "销售额占比" in model.summary


@pytest.mark.parametrize("question", ["各渠道客单价占比", "各渠道销售额和订单量份额", "滞销商品销量占比"])
def test_unsupported_shares_request_clarification_without_sql(question):
    plan = fallback_sql_plan(question, "sales_overview")
    assert plan.needs_clarification
    assert "销售额占比" in plan.clarifying_question
    assert plan.candidate_sql == ""


def test_share_with_zero_total_has_no_percentage():
    answer = build_fallback_analysis(
        "各渠道销售额占比", "channel_analysis", [{"channel": "搜索", "gmv": 0, "share_pct": None}], "zh"
    )
    assert "无法计算销售额占比" in answer
    assert "%" not in answer


def test_share_carries_over_to_follow_up_without_forcing_an_explicit_new_metric():
    previous = fallback_sql_plan("各渠道销售额占比", "sales_overview").query_spec
    follow_up = fallback_sql_plan("再看上个月呢", "sales_overview", inherited_query_spec=previous)
    answer = build_fallback_analysis(
        "再看上个月呢", "channel_analysis", [{"channel": "搜索", "gmv": 10, "share_pct": 20}],
        "zh", follow_up.query_spec,
    )
    assert follow_up.query_spec["time_range"] == "上个月"
    assert follow_up.chart_y == "share_pct"
    assert "20.00%" in answer

    new_metric = fallback_sql_plan("再看各渠道订单量", "sales_overview", inherited_query_spec=previous)
    assert not new_metric.needs_clarification
    assert new_metric.chart_y == "orders"


def test_model_cannot_introduce_a_share_without_user_wording_or_history():
    payload = json.dumps({"query_spec": {"analysis_type": "share"}})
    plan = parse_sql_plan(payload, "sales_overview", "各渠道销售额")
    assert plan.query_spec["analysis_type"] == "aggregate"
    assert plan.chart_y == "gmv"


def test_repurchase_user_share_remains_a_repurchase_rate():
    plan = fallback_sql_plan("各渠道复购用户占比", "sales_overview")
    assert not plan.needs_clarification
    assert "repurchase_rate_pct" in plan.candidate_sql
    assert plan.chart_y == "repurchase_rate_pct"


def test_top_products_share_uses_total_paid_sales_as_denominator():
    settings = Settings(database_url="postgresql://agent:agent@localhost:5432/ecommerce_agent")
    try:
        with psycopg.connect(settings.database_url, connect_timeout=1) as connection:
            total = connection.execute("SELECT SUM(amount) FROM fact_orders WHERE status = 'paid'").fetchone()[0]
    except psycopg.OperationalError:
        pytest.skip("PostgreSQL is not available.")

    graph = build_agent_graph(RuleBasedGateway(settings), sql_runner=partial(execute_sql, settings=settings))
    result = graph.invoke({"question": "各商品销售额占比前5", "trace": []})

    assert not result.get("sql_error")
    assert len(result["rows"]) == 5
    for row in result["rows"]:
        assert row["share_pct"] == pytest.approx(100 * row["gmv"] / float(total), abs=0.00501)
    assert sum(row["share_pct"] for row in result["rows"]) < 100
    assert result["chart"]["y"] == "share_pct"
    assert "%" in result["answer"]
