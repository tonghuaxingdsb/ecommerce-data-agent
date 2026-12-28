from __future__ import annotations

import json

import psycopg
import pytest

from ecommerce_agent.answering import build_fallback_analysis
from ecommerce_agent.conversation import inherited_query_spec
from ecommerce_agent.semantic import build_query_spec
from ecommerce_agent.text_to_sql import fallback_sql_plan, parse_sql_plan
from ecommerce_agent.time_intelligence import is_time_only_question, parse_time_intent


@pytest.mark.parametrize(
    ("question", "quarter", "start_month", "label"),
    [
        ("2026年第三季度销售额", 3, 7, "2026年第三季度"),
        ("2026 年第一季度销售额", 1, 1, "2026年第一季度"),
        ("2026年一季度销售额", 1, 1, "2026年第一季度"),
        ("2026年Q3销售额", 3, 7, "2026年第三季度"),
        ("2026 Q3 revenue", 3, 7, "2026年第三季度"),
        ("revenue in 2026 Q3", 3, 7, "2026年第三季度"),
        ("Q3 2026 revenue", 3, 7, "2026年第三季度"),
        ("Q3 of 2026 revenue", 3, 7, "2026年第三季度"),
        ("revenue in Q3 2026", 3, 7, "2026年第三季度"),
        ("2026年第4季度销售额", 4, 10, "2026年第四季度"),
    ],
)
def test_numbered_quarter_controls_query_scope_and_summary(question, quarter, start_month, label):
    period = parse_time_intent(question)
    assert (period.calendar_year, period.calendar_quarter, period.calendar_period) == (2026, quarter, "quarter")

    model_sql = "SELECT SUM(o.amount) AS gmv FROM fact_orders o WHERE o.status = 'paid'"
    plan = parse_sql_plan(
        json.dumps({"query_spec": {"time_range": "2026年"}, "candidate_sql": model_sql}),
        "sales_overview",
        question,
    )
    assert not plan.needs_clarification
    assert plan.query_spec["time_range"] == label
    start = f"date_trunc('quarter', make_date(2026, {start_month}, 1))"
    assert f"o.order_date >= {start}::date AND o.order_date < {start} + INTERVAL '3 months'" in plan.candidate_sql
    assert label in plan.summary


@pytest.mark.parametrize(
    ("question", "label", "dimensions"),
    [
        ("今年第三季度销售额", "今年第三季度", ()),
        ("今年Q3销售额", "今年第三季度", ()),
        ("今年三季度销售额", "今年第三季度", ()),
        ("今年 的 Q3 销售额", "今年第三季度", ()),
        ("今年第四季度销售额", "今年第四季度", ()),
        ("去年第三季度销售额", "去年第三季度", ()),
        ("前年Q1销售额", "前年第一季度", ()),
        ("明年Q2销售额", "明年第二季度", ()),
        ("今年第三季度各渠道销售额", "今年第三季度", ("channel",)),
        ("Q3 this year revenue", "今年第三季度", ()),
        ("revenue for Q3 this year", "今年第三季度", ()),
        ("Q3 revenue this year", "今年第三季度", ()),
        ("Q3 of this year revenue", "今年第三季度", ()),
        ("this year's Q3 revenue", "今年第三季度", ()),
        ("Q4 this year revenue", "今年第四季度", ()),
        ("Q1 last year revenue", "去年第一季度", ()),
        ("revenue by channel for Q2 next year", "明年第二季度", ("channel",)),
    ],
)
def test_relative_year_quarters_use_the_data_year(question, label, dimensions):
    model = json.dumps({
        "query_spec": {"time_range": "2024年"},
        "candidate_sql": "SELECT SUM(amount) FROM fact_orders",
    })
    for plan in (fallback_sql_plan(question, "sales_overview"), parse_sql_plan(model, "sales_overview", question)):
        assert not plan.needs_clarification
        assert plan.query_spec["time_range"] == label
        assert plan.query_spec["dimensions"] == dimensions
        assert "max(order_date) AS end_date" in plan.candidate_sql
        assert "EXTRACT(YEAR FROM end_date)" in plan.candidate_sql
        assert "INTERVAL '3 months'" in plan.candidate_sql


@pytest.mark.parametrize(
    ("question", "message"),
    [
        ("第三季度销售额", "年份"),
        ("Q3 revenue", "Which year"),
        ("2026年第三季度和10月销售额", "明确"),
        ("2026年第三季度和上季度销售额", "明确"),
        ("去年2026年Q3销售额", "明确"),
        ("今年Q3 2026 sales", "明确"),
        ("大前年Q3销售额", "明确"),
        ("今年第三季度和上个月销售额", "明确"),
        ("今年Q3和去年Q3销售额", "明确"),
        ("2026 Q3 and 2025 Q3 revenue", "time range"),
        ("revenue in 2026 Q3 and this month", "time range"),
        ("revenue in Q3 2026 and this month", "time range"),
        ("Q3 2026 revenue this year", "time range"),
        ("Q3 or this year revenue", "time range"),
        ("this year Q3 2026 revenue", "time range"),
        ("revenue for Q3 this year and last month", "time range"),
        ("Q3 this year and Q4 last year revenue", "time range"),
        ("Q3 2026 and Q4 of 2025 revenue", "time range"),
        ("revenue in Q3 2026-09", "time range"),
        ("2026年Q5销售额", "明确"),
    ],
)
def test_numbered_quarter_clarifies_missing_year_or_conflicting_time_scope(question, message):
    plan = fallback_sql_plan(question, "sales_overview")
    assert plan.needs_clarification
    assert message in plan.clarifying_question
    assert not plan.candidate_sql


def test_numbered_quarter_followup_preserves_metric_dimension_and_filter():
    inherited = build_query_spec("近 30 天华东各渠道订单量").to_dict()
    plan = fallback_sql_plan("那 2026 年第三季度呢？", "sales_overview", inherited)

    assert plan.query_spec["time_range"] == "2026年第三季度"
    assert plan.query_spec["metrics"] == ("orders",)
    assert plan.query_spec["dimensions"] == ("channel",)
    assert "r.area = '华东'" in plan.candidate_sql


def test_relative_quarter_followup_inherits_the_year_unless_replaced():
    inherited = build_query_spec("去年第三季度销售额").to_dict()
    plan = fallback_sql_plan("What about Q1?", "sales_overview", inherited)
    assert not plan.needs_clarification
    assert plan.query_spec["time_range"] == "去年第一季度"
    assert "Q1 last year" in build_fallback_analysis("What about Q1?", "sales_overview", [], "en", plan.query_spec)

    current = fallback_sql_plan("那今年Q3呢？", "sales_overview", inherited)
    assert not current.needs_clarification
    assert current.query_spec["time_range"] == "今年第三季度"


def test_explicit_quarter_forecast_does_not_query_historical_sales():
    plan = fallback_sql_plan("预测明年第三季度销售额", "sales_overview")
    assert plan.needs_clarification
    assert not plan.candidate_sql


@pytest.mark.parametrize(
    ("previous_question", "question", "year", "quarter", "month"),
    [
        ("2026年第三季度销售额", "那 Q1 呢？", 2026, "一", 1),
        ("2026年第三季度销售额", "那第三季度呢？", 2026, "三", 7),
        ("Q3 2026 revenue", "What about Q1?", 2026, "一", 1),
        ("2026年第三季度销售额", "那 Q1 2025 呢？", 2025, "一", 1),
        ("2026年华东各渠道订单量", "那 Q1 呢？", 2026, "一", 1),
        ("2026年双十一销售额", "那 Q1 呢？", 2026, "一", 1),
    ],
)
def test_numbered_quarter_followup_inherits_only_the_missing_year(previous_question, question, year, quarter, month):
    previous = build_query_spec(previous_question)
    history = [{"question": previous_question, "query_spec": previous.to_dict()}]
    inherited = inherited_query_spec(question, history)
    label = f"{year}年第{quarter}季度"

    baseline_sql = "SELECT SUM(o.amount) AS gmv FROM fact_orders o WHERE o.status = 'paid'"
    for plan in (
        fallback_sql_plan(question, "sales_overview", inherited),
        parse_sql_plan(
            json.dumps({"query_spec": previous.to_dict(), "candidate_sql": baseline_sql}),
            "sales_overview", question, inherited,
        ),
    ):
        assert not plan.needs_clarification
        assert plan.query_spec["time_range"] == label
        assert plan.query_spec["metrics"] == previous.metrics
        assert plan.query_spec["dimensions"] == previous.dimensions
        assert plan.query_spec["filters"] == previous.to_dict()["filters"]
        assert f"date_trunc('quarter', make_date({year}, {month}, 1))" in plan.candidate_sql


@pytest.mark.parametrize(
    ("previous_question", "question", "message"),
    [
        ("", "第三季度呢？", "年份"),
        ("", "What about Q1?", "Which year"),
        ("近 30 天销售额", "那 Q1 呢？", "年份"),
        ("去年销售额", "那 Q1 呢？", "年份"),
        ("2026年第三季度销售额", "那第十一季度销售额呢？", "时间范围"),
        ("2026年第三季度销售额", "那 Q1 和本月销售额呢？", "时间范围"),
    ],
)
def test_numbered_quarter_followup_validates_time_scope_before_inheriting_year(previous_question, question, message):
    inherited = build_query_spec(previous_question).to_dict() if previous_question else None
    plan = fallback_sql_plan(question, "sales_overview", inherited)
    assert plan.needs_clarification
    assert message in plan.clarifying_question
    assert not plan.candidate_sql


@pytest.mark.parametrize(
    ("question", "label"),
    [
        ("What about Q3 of 2026?", "2026年第三季度"),
        ("In Q3 2026?", "2026年第三季度"),
        ("What about Q1 last year?", "去年第一季度"),
        ("And this year’s Q3?", "今年第三季度"),
    ],
)
def test_quarter_first_followup_preserves_english_query_scope(question, label):
    previous_question = "orders by channel for East China last month"
    history = [{"question": previous_question, "query_spec": build_query_spec(previous_question).to_dict()}]
    inherited = inherited_query_spec(question, history)
    plan = fallback_sql_plan(question, "sales_overview", inherited)

    assert not plan.needs_clarification
    assert plan.query_spec["time_range"] == label
    assert plan.query_spec["metrics"] == ("orders",)
    assert plan.query_spec["dimensions"] == ("channel",)
    assert "r.area = '华东'" in plan.candidate_sql


def test_quarter_with_metric_is_not_a_time_only_followup():
    assert not is_time_only_question("Q3 revenue this year")


@pytest.mark.parametrize(
    ("question", "predicate"),
    [
        ("Q3 this year Gold members revenue", "u.vip_level = '金卡'"),
        ("Q3 of this year Search channel revenue", "o.channel = '搜索'"),
        ("last year’s Q1 East China region sales", "r.area = '华东'"),
    ],
)
def test_english_relative_quarter_does_not_hide_leading_filters(question, predicate):
    plan = fallback_sql_plan(question, "sales_overview")
    assert not plan.needs_clarification
    assert predicate in plan.candidate_sql


@pytest.mark.parametrize(
    "question",
    [
        "revenue by channel for East China in Q3 2026",
        "revenue by channel in Q3 of 2026 for East China",
    ],
)
def test_quarter_first_keeps_english_filter_and_grouping(question):
    expected = fallback_sql_plan("revenue by channel for East China in 2026 Q3", "sales_overview")
    plan = fallback_sql_plan(question, "sales_overview")

    assert not plan.needs_clarification
    assert plan.query_spec["time_range"] == "2026年第三季度"
    assert plan.query_spec["dimensions"] == ("channel",)
    assert "r.area = '华东'" in plan.candidate_sql
    assert plan.candidate_sql == expected.candidate_sql


def test_numbered_quarter_amount_and_missing_data_use_exact_postgres_boundaries():
    try:
        connection = psycopg.connect("postgresql://agent:agent@localhost:5432/ecommerce_agent", connect_timeout=1)
    except psycopg.OperationalError:
        pytest.skip("PostgreSQL is not available.")
    with connection:
        connection.execute("CREATE TEMP TABLE fact_orders (order_id int, order_date date, status text, amount numeric, quantity int)")
        connection.execute("""
            INSERT INTO fact_orders VALUES
                (1, '2025-07-01', 'paid', 11, 1),
                (2, '2026-06-30', 'paid', 99, 1),
                (3, '2026-07-01', 'paid', 110, 1),
                (4, '2026-09-30', 'paid', 200, 1),
                (5, '2026-10-01', 'paid', 300, 1),
                (6, '2026-07-01', 'refunded', 500, 1)
        """)
        for question in ("2026年第三季度销售额", "Q3 2026 revenue", "Q3 of 2026 revenue", "revenue in Q3 2026"):
            plan = fallback_sql_plan(question, "sales_overview")
            assert connection.execute(plan.candidate_sql).fetchall() == [(310,)]

        for question, amount in [
            ("今年Q3销售额", 310), ("今年第四季度销售额", 300), ("去年第三季度销售额", 11),
            ("revenue for Q3 this year", 310), ("Q4 this year revenue", 300), ("Q3 revenue last year", 11),
        ]:
            plan = fallback_sql_plan(question, "sales_overview")
            assert connection.execute(plan.candidate_sql).fetchall() == [(amount,)]

        for question in ("2026年第三季度销售额同比去年同期", "今年第三季度销售额同比去年同期"):
            comparison = fallback_sql_plan(question, "sales_overview")
            assert connection.execute(comparison.candidate_sql).fetchone()[0:6:3] == (310, 11)

        inherited = build_query_spec("2026年第三季度销售额").to_dict()
        repeated_question = "那第三季度呢？"
        repeated_plan = fallback_sql_plan(repeated_question, "sales_overview", inherited)
        assert connection.execute(repeated_plan.candidate_sql).fetchall() == [(310,)]
        assert "2026年第三季度" in build_fallback_analysis(
            repeated_question, "sales_overview", [{"gmv": 310}], "zh", repeated_plan.query_spec,
        )

        for empty_question, language, message in [
            ("2026 年第一季度销售额", "zh", "没有2026年第一季度"),
            ("去年第四季度销售额", "zh", "没有去年第四季度"),
            ("2026 Q1 revenue", "en", "no records matching the query for Q1 2026"),
            ("Q1 last year revenue", "en", "no records matching the query for Q1 last year"),
            ("那 Q1 呢？", "zh", "没有2026年第一季度"),
            ("What about Q1?", "en", "no records matching the query for Q1 2026"),
        ]:
            plan = fallback_sql_plan(empty_question, "sales_overview", inherited)
            rows = connection.execute(plan.candidate_sql).fetchall()
            assert rows == []
            assert message in build_fallback_analysis(empty_question, "sales_overview", rows, language, plan.query_spec)


@pytest.mark.parametrize("question", ["2026 Q3 revenue", "Q3 2026 revenue", "Q3 of 2026 revenue", "revenue in Q3 2026"])
def test_english_numbered_quarter_summary_names_the_period(question):
    plan = fallback_sql_plan(question, "sales_overview")
    assert build_fallback_analysis(question, "sales_overview", [{"gmv": 310}], "en", plan.query_spec) == (
        "GMV was CNY 310.00 in Q3 2026."
    )
