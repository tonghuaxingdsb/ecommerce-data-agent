from __future__ import annotations

import json

import psycopg
import pytest

from ecommerce_agent.answering import build_fallback_analysis
from ecommerce_agent.conversation import inherited_query_spec
from ecommerce_agent.text_to_sql import fallback_sql_plan, parse_sql_plan
from ecommerce_agent.time_intelligence import parse_time_intent


@pytest.mark.parametrize(
    ("name", "label"),
    [
        ("一月", "1月"), ("二月", "2月"), ("三月", "3月"), ("四月", "4月"),
        ("五月", "5月"), ("六月", "6月"), ("七月", "7月"), ("八月", "8月"),
        ("九月", "9月"), ("十月", "10月"), ("十一月", "11月"), ("十二月", "12月"),
        ("五月份", "5月"), ("2026年十一月", "2026年11月"),
    ],
)
def test_chinese_month_names_match_numeric_months(name, label):
    plan = fallback_sql_plan(f"{name}销售额", "sales_overview")
    numeric = fallback_sql_plan(f"{label}销售额", "sales_overview")

    assert not plan.needs_clarification
    assert plan.query_spec["time_range"] == label
    assert plan.candidate_sql == numeric.candidate_sql


@pytest.mark.parametrize(
    "question",
    ["2026年5月销售额", "2026年5月份销售额", "2026 年 5 月销售额", "2026年05月销售额", "2026年五月份销售额"],
)
def test_explicit_year_month_overrides_a_year_only_model_plan(question):
    period = parse_time_intent(question)
    assert (period.calendar_year, period.calendar_month, period.calendar_period) == (2026, 5, "month")

    model = {"query_spec": {"time_range": "2026年"}, "candidate_sql": "SELECT 0 AS gmv"}
    plan = parse_sql_plan(json.dumps(model), "sales_overview", question)

    assert not plan.needs_clarification
    assert plan.query_spec["time_range"] == "2026年5月"
    assert "make_date(2026, 5, 1)" in plan.candidate_sql
    assert "2026年5月" in plan.summary


@pytest.mark.parametrize(
    ("question", "label", "metrics", "dimensions"),
    [
        ("今年5月销售额", "今年5月", ("gmv",), ()),
        ("今年五月各渠道销售额", "今年5月", ("gmv",), ("channel",)),
        ("今年5月的销售额和订单量", "今年5月", ("orders", "gmv"), ()),
        ("去年12月销售额", "去年12月", ("gmv",), ()),
        ("今年12月销售额", "今年12月", ("gmv",), ()),
        ("前年 的 十一月份销售额", "前年11月", ("gmv",), ()),
        ("明年 05 月销售额", "明年5月", ("gmv",), ()),
    ],
)
def test_relative_year_months_use_the_data_year(question, label, metrics, dimensions):
    model = json.dumps({"query_spec": {"time_range": "2024年"}, "candidate_sql": "SELECT 0 AS gmv"})
    for plan in (fallback_sql_plan(question, "sales_overview"), parse_sql_plan(model, "sales_overview", question)):
        assert not plan.needs_clarification
        assert plan.query_spec["time_range"] == label
        assert plan.query_spec["metrics"] == metrics
        assert plan.query_spec["dimensions"] == dimensions
        assert "EXTRACT(YEAR FROM end_date)" in plan.candidate_sql
        assert "EXTRACT(MONTH FROM end_date)" not in plan.candidate_sql


@pytest.mark.parametrize(
    "question",
    [
        "2026年0月销售额", "2026年13月销售额", "12026年5月销售额",
        "2026年5月和6月销售额", "2026年5月和上个月销售额", "2026年5月份至6月份销售额",
        "今年5月和上个月销售额", "今年5月和去年5月销售额", "去年2026年5月销售额",
        "今年5月和第三季度销售额", "今年5月和双十一销售额", "大前年5月销售额", "今年5月1日销售额",
        "十三月销售额", "五月三日销售额", "五月和6月销售额", "近三个月销售额", "近两个月销售额",
    ],
)
def test_invalid_or_conflicting_year_month_requires_clarification(question):
    plan = fallback_sql_plan(question, "sales_overview")
    assert plan.needs_clarification
    assert not plan.candidate_sql


def test_explicit_month_comparison_keeps_the_requested_year():
    plan = fallback_sql_plan("2026年5月销售额同比去年同期", "sales_overview")

    assert not plan.needs_clarification
    assert plan.query_spec["comparison"] == "yoy"
    assert "make_date(2026, 5, 1) - INTERVAL '1 year'" in plan.candidate_sql


def test_relative_month_comparison_keeps_the_requested_year():
    plan = fallback_sql_plan("今年5月销售额同比去年同期", "sales_overview")
    assert not plan.needs_clarification
    assert plan.query_spec["comparison"] == "yoy"
    assert "make_date(EXTRACT(YEAR FROM end_date)::int + (0), 5, 1) - INTERVAL '1 year'" in plan.candidate_sql


def test_forecast_for_a_named_month_does_not_query_historical_sales():
    plan = fallback_sql_plan("预测明年5月销售额", "sales_overview")
    assert plan.needs_clarification
    assert not plan.candidate_sql


@pytest.mark.parametrize(
    ("previous_period", "question", "year", "month"),
    [
        ("2026年第三季度", "那 2025 年 12 月份呢？", 2025, 12),
        ("2026年第三季度", "那 2025 年 十二 月份呢？", 2025, 12),
        ("2025年第三季度", "那十一月呢？", 2025, 11),
        ("2025年十月", "那 11 月呢？", 2025, 11),
        ("2026年五月", "那六月呢？", 2026, 6),
    ],
)
def test_month_followup_inherits_only_missing_year_and_retains_scope(previous_period, question, year, month):
    previous = f"{previous_period}华东各渠道订单量"
    history = [{"question": previous, "query_spec": fallback_sql_plan(previous, "channel_analysis").query_spec}]
    plan = fallback_sql_plan(question, "channel_analysis", inherited_query_spec(question, history))

    assert not plan.needs_clarification
    assert plan.query_spec["time_range"] == f"{year}年{month}月"
    assert plan.query_spec["metrics"] == ("orders",)
    assert plan.query_spec["dimensions"] == ("channel",)
    assert "r.area = '华东'" in plan.candidate_sql
    assert f"make_date({year}, {month}, 1)" in plan.candidate_sql


def test_month_followup_without_known_year_uses_latest_occurrence():
    previous = fallback_sql_plan("近30天销售额", "sales_overview").query_spec
    plan = fallback_sql_plan("那十一月呢？", "sales_overview", previous)

    assert plan.query_spec["time_range"] == "11月"
    assert plan.candidate_sql == fallback_sql_plan("十一月销售额", "sales_overview").candidate_sql


@pytest.mark.parametrize(
    ("previous_period", "question", "label"),
    [
        ("2025年11月", "那今年5月呢？", "今年5月"),
        ("去年11月", "那12月呢？", "去年12月"),
        ("去年第三季度", "那五月呢？", "去年5月"),
        ("今年5月", "那去年12月呢？", "去年12月"),
        ("去年5月", "那Q3呢？", "去年第三季度"),
    ],
)
def test_relative_year_followup_preserves_scope(previous_period, question, label):
    previous = f"{previous_period}华东各渠道订单量"
    history = [{"question": previous, "query_spec": fallback_sql_plan(previous, "channel_analysis").query_spec}]
    plan = fallback_sql_plan(question, "channel_analysis", inherited_query_spec(question, history))

    assert not plan.needs_clarification
    assert plan.query_spec["time_range"] == label
    assert plan.query_spec["metrics"] == ("orders",)
    assert plan.query_spec["dimensions"] == ("channel",)
    assert "r.area = '华东'" in plan.candidate_sql


def test_explicit_month_uses_postgres_calendar_boundaries_and_reports_empty_month():
    try:
        connection = psycopg.connect("postgresql://agent:agent@localhost:5432/ecommerce_agent", connect_timeout=1)
    except psycopg.OperationalError:
        pytest.skip("PostgreSQL is not available.")
    with connection:
        connection.execute("CREATE TEMP TABLE fact_orders (order_date date, status text, amount numeric)")
        connection.execute("""
            INSERT INTO fact_orders VALUES
                ('2025-06-01', 'paid', 50),
                ('2025-12-31', 'paid', 60),
                ('2026-01-01', 'paid', 70),
                ('2026-04-30', 'paid', 100),
                ('2026-05-01', 'paid', 10),
                ('2026-05-31', 'paid', 20),
                ('2026-05-31', 'refunded', 30),
                ('2026-06-01', 'paid', 40)
        """)
        for question in ("2026年5月销售额", "5月销售额", "五月份销售额", "2026年五月份销售额", "今年5月销售额"):
            plan = fallback_sql_plan(question, "sales_overview")
            assert not plan.needs_clarification
            assert connection.execute(plan.candidate_sql).fetchall() == [(30,)]

        for question in ("去年12月销售额", "12月销售额"):
            plan = fallback_sql_plan(question, "sales_overview")
            assert not plan.needs_clarification
            assert connection.execute(plan.candidate_sql).fetchall() == [(60,)]

        previous = fallback_sql_plan("2025年四月销售额", "sales_overview").query_spec
        for question, context, label in (
            ("2025年5月销售额", None, "2025年5月"),
            ("那五月呢？", previous, "2025年5月"),
            ("那五月销售额呢？", previous, "2025年5月"),
            ("今年12月销售额", None, "今年12月"),
            ("去年五月销售额", None, "去年5月"),
        ):
            plan = fallback_sql_plan(question, "sales_overview", context)
            assert not plan.needs_clarification
            rows = connection.execute(plan.candidate_sql).fetchall()
            assert rows == []
            answer = build_fallback_analysis(question, "sales_overview", rows, "zh", plan.query_spec)
            assert label in answer and "没有" in answer
