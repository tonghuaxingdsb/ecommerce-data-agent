from __future__ import annotations

import json

import pytest

from ecommerce_agent.semantic import build_query_spec, compile_query_spec, validate_sql_semantics
from ecommerce_agent.text_to_sql import fallback_sql_plan, parse_sql_plan


@pytest.mark.parametrize(
    ("question", "field", "value", "predicate", "join"),
    [
        ("搜索渠道的销售额是多少", "channel", "搜索", "o.channel = '搜索'", None),
        ("美妆类目的销量是多少", "category", "美妆个护", "p.category = '美妆个护'", "JOIN dim_product p"),
        ("黑金会员的客单价是多少", "vip_level", "黑金", "u.vip_level = '黑金'", "JOIN dim_user u"),
        ("会员等级为金卡的销售额", "vip_level", "金卡", "u.vip_level = '金卡'", "JOIN dim_user u"),
        ("会员等级为黑金的销售额", "vip_level", "黑金", "u.vip_level = '黑金'", "JOIN dim_user u"),
        ("查询华东金卡会员销售额", "vip_level", "金卡", "u.vip_level = '金卡'", "JOIN dim_user u"),
        ("会员等级为银卡近30天的销售额", "vip_level", "银卡", "u.vip_level = '银卡'", "JOIN dim_user u"),
        ("会员等级为金卡和渠道为直播的销售额", "vip_level", "金卡", "u.vip_level = '金卡'", "JOIN dim_user u"),
        ("普通的会员销售额", "vip_level", "普通", "u.vip_level = '普通'", "JOIN dim_user u"),
        ("直播渠道的复购率", "channel", "直播", "o.channel = '直播'", None),
        ("品牌为星野的销售额", "brand", "星野", "p.brand = '星野'", "JOIN dim_product p"),
    ],
)
def test_dimension_values_scope_the_query(question, field, value, predicate, join):
    plan = fallback_sql_plan(question, "general_analysis")
    spec = build_query_spec(question, {"dimensions": [field]})

    assert not plan.needs_clarification
    assert plan.query_spec["dimensions"] == spec.dimensions == ()
    assert {"field": field, "operator": "=", "value": value} in plan.query_spec["filters"]
    assert predicate in plan.candidate_sql
    if join:
        assert join in plan.candidate_sql
    assert validate_sql_semantics(spec, plan.candidate_sql).ok


@pytest.mark.parametrize(
    "question",
    [
        "会员等级为钻石的销售额", "会员等级是白金的销售额", "钻石会员销售额", "翡翠会员的销售额",
        "会员等级等于至尊的订单量", "白金卡会员销售额", "会员等级为“钻石”的销售额", "上个月钻石会员销售额",
        "会员等级为金卡和钻石的销售额", "VIP等级：白金的销售额", "会员等级钻石的销售额",
        "华东的钻石会员销售额", "金卡会员和钻石会员的销售额", "请帮我查金牌会员销售额",
        "会员等级为金卡、钻石的销售额", "近 30 天钻石会员客单价",
    ],
)
def test_unknown_chinese_membership_tiers_require_clarification(question):
    payload = json.dumps({
        "candidate_sql": "SELECT SUM(amount) AS gmv FROM fact_orders WHERE status = 'paid'",
        "query_spec": {
            "dimensions": ["vip_level"],
            "filters": [{"field": "vip_level", "operator": "=", "value": "金卡"}],
        },
    })
    for plan in (fallback_sql_plan(question, "sales_overview"), parse_sql_plan(payload, "sales_overview", question)):
        assert plan.needs_clarification
        assert all(tier in plan.clarifying_question for tier in ("普通", "银卡", "金卡", "黑金"))
        assert "vip_level" not in plan.query_spec["dimensions"]
        assert not any(item["field"] == "vip_level" for item in plan.query_spec["filters"])
        assert not plan.candidate_sql


@pytest.mark.parametrize(
    ("question", "dimensions"),
    [
        ("各会员等级销售额", ("vip_level",)),
        ("按会员等级划分的销售额", ("vip_level",)),
        ("各会员等级各渠道的销售额", ("channel", "vip_level")),
    ],
)
def test_chinese_membership_tier_grouping_does_not_require_a_filter(question, dimensions):
    plan = fallback_sql_plan(question, "sales_overview")

    assert not plan.needs_clarification
    assert plan.query_spec["dimensions"] == dimensions
    assert "u.vip_level" in plan.candidate_sql.partition("GROUP BY")[2]


@pytest.mark.parametrize("question", ["全部会员销售额", "上个月会员人数", "华东地区会员数", "直播渠道会员销售额"])
def test_chinese_member_scopes_without_a_tier(question):
    plan = fallback_sql_plan(question, "sales_overview")

    assert not plan.needs_clarification
    assert "vip_level" not in plan.candidate_sql


def test_dimension_scopes_coexist_with_grouping_and_deduplicate_the_product_join():
    question = "华东地区星野品牌和美妆品类的销售额按渠道排行"
    spec = build_query_spec(question)
    compiled = compile_query_spec(spec, question)

    assert spec.dimensions == ("channel",)
    assert "GROUP BY o.channel" in compiled.sql
    assert "r.area = '华东'" in compiled.sql
    assert "p.category = '美妆个护'" in compiled.sql
    assert "p.brand = '星野'" in compiled.sql
    assert compiled.sql.count("JOIN dim_product p") == 1


def test_explicit_scope_overrides_inherited_scope_and_preserves_other_filters():
    inherited = build_query_spec("华东地区直播渠道的销售额").to_dict()
    question = "搜索渠道呢"
    spec = build_query_spec(question, inherited=inherited)
    compiled = compile_query_spec(spec, question)

    assert spec.metrics == ("gmv",)
    assert "o.channel = '搜索'" in compiled.sql
    assert "r.area = '华东'" in compiled.sql
    assert "直播" not in compiled.sql


def test_scope_and_explicit_grouping_can_use_the_same_dimension():
    assert build_query_spec("搜索渠道销售额按渠道看").dimensions == ("channel",)


def test_quoted_brand_name_round_trips_as_one_literal():
    question = "品牌为“Nature's Way”的销量"
    spec = build_query_spec(question)
    compiled = compile_query_spec(spec, question)

    assert "p.brand = 'Nature''s Way'" in compiled.sql
    assert validate_sql_semantics(spec, compiled.sql).ok


def test_dimension_filter_validation_checks_where_predicate():
    spec = build_query_spec("搜索渠道的销售额是多少")
    sql = "SELECT SUM(o.amount) AS gmv, '搜索' AS note FROM fact_orders o WHERE o.status = 'paid'"

    assert not validate_sql_semantics(spec, sql).ok
    assert not validate_sql_semantics(spec, sql + " AND (o.channel = '搜索' OR o.channel = '直播')").ok
    assert validate_sql_semantics(spec, sql + " AND (o.channel = '搜索' AND o.user_id > 0)").ok


def test_conflicting_values_ask_for_clarification():
    plan = fallback_sql_plan("渠道为搜索和直播渠道的销售额", "general_analysis")

    assert plan.needs_clarification
    assert "渠道" in plan.clarifying_question
    assert not plan.candidate_sql


def test_dimension_filters_apply_to_both_sides_of_sales_comparison():
    question = "星野品牌本月销售额同比"
    plan = fallback_sql_plan(question, "sales_overview")
    spec = build_query_spec(question, plan.query_spec)

    assert "p.brand = '星野'" in plan.candidate_sql
    assert "JOIN dim_product p" in plan.candidate_sql
    assert validate_sql_semantics(spec, plan.candidate_sql).ok
