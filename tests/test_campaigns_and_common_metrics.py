from __future__ import annotations

import json
from functools import partial

import psycopg
import pytest

from ecommerce_agent.agent import build_agent_graph
from ecommerce_agent.config import Settings
from ecommerce_agent.conversation import ConversationTurn, is_follow_up_question
from ecommerce_agent.llm import RuleBasedGateway
from ecommerce_agent.sql_tool import execute_sql
from ecommerce_agent.text_to_sql import fallback_sql_plan, parse_sql_plan


DATABASE_URL = "postgresql://agent:agent@localhost:5432/ecommerce_agent"
USERS_TOTAL_SQL = "SELECT COUNT(DISTINCT user_id) FROM dim_user"
USERS_BY_TIER_SQL = "SELECT vip_level, COUNT(DISTINCT user_id) FROM dim_user GROUP BY vip_level"
PAID_BY_TIER_SQL = (
    "SELECT vip_level, {} FROM fact_orders JOIN dim_user USING (user_id) "
    "WHERE status = 'paid' GROUP BY vip_level"
)
USERS_LAST_MONTH_SQL = (
    "WITH bounds AS (SELECT date_trunc('month', MAX(order_date)) AS month FROM fact_orders) "
    "SELECT COUNT(DISTINCT user_id) FROM dim_user CROSS JOIN bounds "
    "WHERE register_date >= month - INTERVAL '1 month' AND register_date < month"
)
USERS_LAST_30_DAYS_SQL = (
    "WITH bounds AS (SELECT MAX(order_date) AS end_date FROM fact_orders) "
    "SELECT COUNT(DISTINCT user_id) FROM dim_user CROSS JOIN bounds "
    "WHERE register_date BETWEEN end_date - INTERVAL '29 days' AND end_date"
)


@pytest.mark.parametrize("question", ["双十一期间的销售额是多少？", "双11销售额是多少？"])
def test_named_campaign_overrides_unbounded_model_sql(question):
    plan = parse_sql_plan(json.dumps({"candidate_sql": "SELECT SUM(amount) FROM fact_orders"}), "sales_overview", question)
    assert plan.query_spec["time_range"] == "双十一"
    assert "o.order_date = (CASE WHEN make_date(" in plan.candidate_sql
    assert ", 11, 11)" in plan.candidate_sql


def test_ambiguous_campaign_requires_a_named_event():
    plan = fallback_sql_plan("大促期间的销售额是多少？", "sales_overview")
    assert plan.needs_clarification
    assert "双十一" in plan.clarifying_question
    assert not plan.candidate_sql


@pytest.mark.parametrize(
    ("question", "metric", "dimensions", "period"),
    [
        ("近 30 天用户数", "users", (), "近 30 天"),
        ("上个月用户数", "users", (), "上个月"),
        ("上个月用户数情况怎么样？", "users", (), "上个月"),
        ("各会员等级用户数", "users", ("vip_level",), None),
        ("按地区看用户量", "users", ("area",), None),
        ("用户人数", "users", (), None),
        ("有多少用户", "users", (), None),
        ("用户总数", "users", (), None),
        ("会员总数是多少", "users", (), None),
        ("近 30 天会员数", "users", (), "近 30 天"),
        ("各会员等级会员数", "users", ("vip_level",), None),
        ("各会员等级人数", "users", ("vip_level",), None),
        ("各等级人数", "users", ("vip_level",), None),
        ("各等级用户数", "users", ("vip_level",), None),
        ("各等级会员数", "users", ("vip_level",), None),
        ("每个等级的会员总数", "users", ("vip_level",), None),
        ("按等级统计用户数量", "users", ("vip_level",), None),
        ("会员数按等级分组", "users", ("vip_level",), None),
        ("近 30 天各等级新增用户数", "registered_users", ("vip_level",), "近 30 天"),
        ("每个等级的注册会员", "registered_users", ("vip_level",), None),
        ("各会员等级的累计人数", "users", ("vip_level",), None),
        ("各等级新增人数", "registered_users", ("vip_level",), None),
        ("各等级复购人数", "repurchase_rate", ("vip_level",), None),
        ("会员总人数是多少", "users", (), None),
        ("近 30 天会员人数", "users", (), "近 30 天"),
        ("会员人数", "users", (), None),
        ("会员总量", "users", (), None),
        ("会员数量", "users", (), None),
        ("有多少会员", "users", (), None),
        ("新增会员数", "registered_users", (), None),
        ("新增人数", "registered_users", (), None),
        ("复购人数", "repurchase_rate", (), None),
        ("复购会员数", "repurchase_rate", (), None),
        ("近 30 天新增用户数", "registered_users", (), "近 30 天"),
        ("新增了多少用户？", "registered_users", (), None),
        ("复购用户数", "repurchase_rate", (), None),
    ],
)
def test_chinese_user_counts_preserve_metric_and_scope(question, metric, dimensions, period):
    plan = fallback_sql_plan(question, "general_analysis")
    assert not plan.needs_clarification
    assert plan.query_spec["metrics"] == (metric,)
    assert plan.query_spec["dimensions"] == dimensions
    assert plan.query_spec["time_range"] == period


def test_explicit_user_counts_by_region_start_a_new_query():
    history = [ConversationTurn(question="上个月销售额", query_spec={"metrics": ["gmv"], "time_range": "上个月"})]
    assert not is_follow_up_question("按地区看用户数", history)


@pytest.mark.parametrize(
    "question",
    [
        "用户数据", "近 30 天活跃用户数", "上个月付费用户数", "多少用户退款？",
        "会员等级", "有多少个会员等级？", "会员数据", "付费会员数",
        "会员等级数量", "付费人数", "员工总人数",
    ],
)
def test_unspecified_or_qualified_users_do_not_default_to_all_users(question):
    plan = fallback_sql_plan(question, "general_analysis")
    assert plan.needs_clarification
    assert not plan.candidate_sql


@pytest.mark.parametrize(
    ("question", "reference_sql", "columns"),
    [
        ("2026年双十一期间的销售额是多少？", "SELECT SUM(amount) FROM fact_orders WHERE status = 'paid' AND order_date = DATE '2026-11-11' HAVING EXISTS (SELECT 1 FROM fact_orders WHERE order_date = DATE '2026-11-11')", ["gmv"]),
        ("哪个商品卖得最差？", "SELECT p.product_name, SUM(o.quantity) AS units FROM fact_orders o JOIN dim_product p USING (product_id) WHERE o.status = 'paid' GROUP BY 1 ORDER BY units LIMIT 1", ["product_name", "units"]),
        ("退款订单有多少？", "SELECT COUNT(DISTINCT order_id) FROM fact_orders WHERE status = 'refunded'", ["refunded_orders"]),
        ("会员等级分布如何？", USERS_BY_TIER_SQL, ["vip_level", "users"]),
        ("各会员等级用户数", USERS_BY_TIER_SQL, ["vip_level", "users"]),
        ("各会员等级会员数", USERS_BY_TIER_SQL, ["vip_level", "users"]),
        ("各会员等级人数", USERS_BY_TIER_SQL, ["vip_level", "users"]),
        ("各等级人数", USERS_BY_TIER_SQL, ["vip_level", "users"]),
        ("各等级用户数", USERS_BY_TIER_SQL, ["vip_level", "users"]),
        ("各等级会员数", USERS_BY_TIER_SQL, ["vip_level", "users"]),
        ("各等级销售额", PAID_BY_TIER_SQL.format("SUM(amount)::float8"), ["vip_level", "gmv"]),
        ("各等级订单量", PAID_BY_TIER_SQL.format("COUNT(DISTINCT order_id)"), ["vip_level", "orders"]),
        (
            "各等级客单价",
            PAID_BY_TIER_SQL.format("ROUND(SUM(amount) / COUNT(DISTINCT order_id), 2)::float8"),
            ["vip_level", "avg_order_value"],
        ),
        ("会员总人数", USERS_TOTAL_SQL, ["users"]),
        ("会员总数是多少", USERS_TOTAL_SQL, ["users"]),
        ("member count", USERS_TOTAL_SQL, ["users"]),
        ("members last month", USERS_LAST_MONTH_SQL, ["users"]),
        ("members by membership tier", USERS_BY_TIER_SQL, ["vip_level", "users"]),
        ("users by membership tier", USERS_BY_TIER_SQL, ["vip_level", "users"]),
        ("new users last month", USERS_LAST_MONTH_SQL, ["registered_users"]),
        ("上个月用户数", USERS_LAST_MONTH_SQL, ["users"]),
        ("近 30 天用户数", USERS_LAST_30_DAYS_SQL, ["users"]),
        ("近 30 天会员数", USERS_LAST_30_DAYS_SQL, ["users"]),
        ("近 30 天会员人数", USERS_LAST_30_DAYS_SQL, ["users"]),
        ("本月新增用户有多少？", "WITH bounds AS (SELECT date_trunc('month', MAX(order_date)) AS month FROM fact_orders) SELECT COUNT(DISTINCT user_id) FROM dim_user CROSS JOIN bounds WHERE register_date >= month AND register_date < month + INTERVAL '1 month'", ["registered_users"]),
    ],
)
def test_mock_agent_matches_database_for_campaign_and_common_metrics(question, reference_sql, columns):
    try:
        with psycopg.connect(DATABASE_URL, connect_timeout=1) as connection:
            expected = connection.execute(reference_sql).fetchall()
    except psycopg.OperationalError:
        pytest.skip("PostgreSQL is not available.")

    settings = Settings(database_url=DATABASE_URL)
    graph = build_agent_graph(RuleBasedGateway(settings), sql_runner=partial(execute_sql, settings=settings))
    result = graph.invoke({"question": question, "trace": []})

    assert result["columns"] == columns
    actual = [tuple(row[column] for column in columns) for row in result["rows"]]
    if columns == ["gmv"] and expected:
        assert actual == [(float(expected[0][0]),)]
    elif columns == ["product_name", "units"] and expected:
        assert len(actual) == 1 and actual[0][1] == expected[0][1]
        assert "最低" in result["answer"]
    else:
        assert set(actual) == set(expected)
    if question.startswith("各") and columns == ["vip_level", "users"]:
        for tier, count in expected:
            assert f"{tier} {count:,} 人" in result["answer"]


def test_campaign_outside_database_history_has_no_rows():
    try:
        with psycopg.connect(DATABASE_URL, connect_timeout=1):
            pass
    except psycopg.OperationalError:
        pytest.skip("PostgreSQL is not available.")

    settings = Settings(database_url=DATABASE_URL)
    graph = build_agent_graph(RuleBasedGateway(settings), sql_runner=partial(execute_sql, settings=settings))
    result = graph.invoke({"question": "2000年618销量是多少？", "trace": []})

    assert result["columns"] == ["units"]
    assert result["rows"] == []
    assert "2000年618" in result["answer"]
