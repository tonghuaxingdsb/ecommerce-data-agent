from __future__ import annotations

import json
from typing import Any, Callable, TypedDict

from langgraph.graph import END, START, StateGraph

from ecommerce_agent.answering import build_fallback_analysis, has_sales_comparison_results, is_usable_analysis
from ecommerce_agent.capabilities import english_metric_or_group_follow_up, match_capability
from ecommerce_agent.charting import build_chart_spec
from ecommerce_agent.conversation import ConversationTurn, inherited_query_spec, resolve_follow_up
from ecommerce_agent.dimension_filters import english_filter_follow_up, format_dimension_scope
from ecommerce_agent.language import detect_response_language
from ecommerce_agent.llm import CompletionGateway, LLMResult, build_gateway
from ecommerce_agent.rag import retrieve_rag_context
from ecommerce_agent.schema_context import DEFAULT_SCHEMA_CONTEXT, METRIC_CONTEXT
from ecommerce_agent.semantic import QuerySpec, has_explicit_grouping, validate_sql_semantics
from ecommerce_agent.sql_tool import SQLExecutionResult, execute_sql
from ecommerce_agent.text_to_sql import fallback_sql_plan, parse_sql_plan
from ecommerce_agent.time_intelligence import campaign_match, explicit_calendar_year, parse_time_intent


class AgentState(TypedDict, total=False):
    question: str
    effective_question: str
    history: list[ConversationTurn | dict[str, Any]]
    conversation_id: str
    schema_context: str
    metric_context: str
    intent: str
    task_type: str
    capability: str
    llm_response: str
    llm_configured: bool
    plan: dict[str, Any]
    query_spec: dict[str, Any]
    inherited_query_spec: dict[str, Any]
    response_language: str
    candidate_sql: str
    executed_sql: str
    executable_sql: str
    columns: list[str]
    rows: list[dict[str, Any]]
    row_count: int
    sql_error: str
    semantic_error: str
    elapsed_ms: int
    retry_count: int
    max_retries: int
    chart: dict[str, Any]
    natural_language_analysis: str
    answer: str
    trace: list[str]
    retrieval_sources: list[str]


SQLRunner = Callable[[str], SQLExecutionResult]


def build_agent_graph(llm: CompletionGateway | None = None, sql_runner: SQLRunner | None = None, max_retries: int = 2):
    gateway = llm or build_gateway()
    run_sql = sql_runner or execute_sql

    def classify_intent(state: AgentState) -> AgentState:
        question = state["question"]
        effective_question = resolve_follow_up(question, state.get("history"))
        inherited_spec = inherited_query_spec(question, state.get("history"))
        capability = match_capability(question, has_query_context=bool(inherited_spec))
        intent = infer_intent(effective_question)
        response_language = detect_response_language(question)
        return {
            **state,
            "effective_question": effective_question,
            "inherited_query_spec": inherited_spec,
            "intent": intent,
            "task_type": capability.task_type,
            "capability": capability.capability,
            "response_language": response_language,
            "retry_count": state.get("retry_count", 0),
            "max_retries": state.get("max_retries", max_retries),
            "trace": [
                *state.get("trace", []),
                f"conversation_context:history={len(state.get('history') or [])},inherited={bool(inherited_spec)}",
                f"match_capability:{capability.capability}",
                f"classify_intent:{intent}",
                f"detect_language:{response_language}",
            ],
        }

    def prepare_context(state: AgentState) -> AgentState:
        retrieved_schema, retrieved_metrics, sources = retrieve_rag_context(state.get("effective_question", state["question"]))
        base_schema = state.get("schema_context") or DEFAULT_SCHEMA_CONTEXT
        base_metrics = state.get("metric_context") or METRIC_CONTEXT
        schema_context = f"{base_schema}\n\n相关数据字典（RAG）：\n{retrieved_schema}" if retrieved_schema else base_schema
        metric_context = f"{base_metrics}\n\n相关指标字典（RAG）：\n{retrieved_metrics}" if retrieved_metrics else base_metrics
        return {
            **state,
            "schema_context": schema_context,
            "metric_context": metric_context,
            "retrieval_sources": sources,
            "trace": [*state.get("trace", []), "prepare_context:default_schema_and_metrics"],
        }

    def generate_sql(state: AgentState) -> AgentState:
        question = state["question"]
        inherited = state.get("inherited_query_spec")
        use_capability_plan = state.get("capability") != "semantic_sql"
        grounded_follow_up = inherited and (
            not gateway.is_configured
            or has_explicit_grouping(question)
            or english_filter_follow_up(question) is not None
            or english_metric_or_group_follow_up(question) is not None
        )
        if use_capability_plan or grounded_follow_up:
            plan = fallback_sql_plan(
                question,
                state["intent"],
                inherited_query_spec=inherited,
            )
            if use_capability_plan:
                trace = f"plan_capability:{state.get('capability')}"
            else:
                trace = "generate_sql:structured_follow_up" if gateway.is_configured else "generate_sql:fallback"
            return {
                **state,
                "intent": plan.intent,
                "llm_response": "",
                "llm_configured": gateway.is_configured,
                "plan": plan.to_dict(),
                "query_spec": plan.query_spec,
                "candidate_sql": plan.candidate_sql,
                "semantic_error": "",
                "sql_error": "",
                "trace": [*state.get("trace", []), trace],
            }
        metric_context = state["metric_context"]
        if inherited:
            metric_context += f"\n\n上一轮结构化查询参数：\n{json.dumps(inherited, ensure_ascii=False)}"
        result = gateway.complete(
            question=question,
            schema_context=state["schema_context"],
            metric_context=metric_context,
            intent=state["intent"],
            previous_sql=state.get("candidate_sql") if state.get("retry_count", 0) > 0 else None,
            sql_error=state.get("sql_error") if state.get("retry_count", 0) > 0 else None,
        )
        plan = parse_sql_plan(
            result.text,
            default_intent=state["intent"],
            question=question,
            inherited_query_spec=inherited,
        )
        return {
            **state,
            "intent": plan.intent,
            "llm_response": result.text,
            "llm_configured": result.configured,
            "plan": plan.to_dict(),
            "query_spec": plan.query_spec,
            "candidate_sql": plan.candidate_sql,
            "semantic_error": "",
            "sql_error": "",
            "trace": [*state.get("trace", []), "generate_sql:deepseek" if result.configured else "generate_sql:fallback"],
        }

    def validate_semantics(state: AgentState) -> AgentState:
        plan = state.get("plan", {})
        if plan.get("needs_clarification") or not state.get("candidate_sql"):
            return {
                **state,
                "semantic_error": "",
                "trace": [*state.get("trace", []), "validate_semantics:skipped"],
            }
        spec = QuerySpec.from_dict(plan["query_spec"])
        validation = validate_sql_semantics(spec, state["candidate_sql"])
        semantic_error = validation.message if not validation.ok else ""
        return {
            **state,
            "semantic_error": semantic_error,
            "sql_error": semantic_error,
            "trace": [
                *state.get("trace", []),
                "validate_semantics:ok" if validation.ok else f"validate_semantics:error:{semantic_error}",
            ],
        }

    def execute_sql_node(state: AgentState) -> AgentState:
        if state.get("plan", {}).get("needs_clarification") or not state.get("candidate_sql"):
            return {
                **state,
                "trace": [*state.get("trace", []), "execute_sql:skipped"],
            }

        result = run_sql(state["candidate_sql"])
        return {
            **state,
            "executed_sql": result.sql,
            "executable_sql": result.executable_sql,
            "columns": result.columns,
            "rows": result.rows,
            "row_count": result.row_count,
            "elapsed_ms": result.elapsed_ms,
            "sql_error": result.error or "",
            "trace": [*state.get("trace", []), "execute_sql:ok" if result.ok else "execute_sql:error"],
        }

    def prepare_retry(state: AgentState) -> AgentState:
        retry_count = state.get("retry_count", 0) + 1
        return {
            **state,
            "retry_count": retry_count,
            "trace": [*state.get("trace", []), f"react_retry:{retry_count}"],
        }

    def finalize(state: AgentState) -> AgentState:
        plan = state.get("plan", {})
        chart = build_chart_spec(plan, state.get("columns", []), state.get("rows", []))
        answer = build_answer(state)
        if state.get("candidate_sql") and not (plan.get("needs_clarification") or state.get("sql_error")):
            language = state.get("response_language", "zh")
            scope = format_dimension_scope(plan.get("query_spec", {}).get("filters", ()), language)
            if scope and language == "zh":
                answer = f"统计范围为{scope}。{answer}"
                chart["title"] = f'{chart["title"].rstrip("。")}（{scope}）'
            elif scope:
                answer = f"Filters applied to this analysis are {scope}. {answer}"
                chart["title"] = f'{chart["title"].rstrip(".。")} ({scope})'
        return {
            **state,
            "chart": chart,
            "answer": answer,
            "trace": [*state.get("trace", []), "finalize:done"],
        }

    def summarize_result(state: AgentState) -> AgentState:
        language = state.get("response_language", "zh")
        rows = state.get("rows", [])
        fallback_analysis = build_fallback_analysis(
            question=state["question"],
            intent=state["intent"],
            rows=rows,
            language=language,
            query_spec=state.get("query_spec"),
        )
        if state.get("capability") == "inventory_forecast":
            return {
                **state,
                "natural_language_analysis": fallback_analysis,
                "trace": [*state.get("trace", []), "summarize_result:deterministic_capability"],
            }
        query_spec = state.get("query_spec") or {}
        time_range = query_spec.get("time_range") or ""
        deterministic_summary = None
        if (
            state["intent"] == "sales_overview"
            and not query_spec.get("dimensions")
            and rows
            and has_sales_comparison_results(rows[0])
        ):
            deterministic_summary = "sales_comparison"
        elif language == "zh" and not rows and campaign_match(time_range):
            deterministic_summary = "empty_campaign"
        elif not rows and explicit_calendar_year(time_range or state["question"]) is not None:
            deterministic_summary = "empty_year"
        elif not rows and parse_time_intent(time_range).explicit:
            deterministic_summary = "empty_period"
        elif query_spec.get("analysis_type") == "share" and rows and "share_pct" in rows[0]:
            deterministic_summary = "sales_share"
        if deterministic_summary:
            return {
                **state,
                "natural_language_analysis": fallback_analysis,
                "trace": [*state.get("trace", []), f"summarize_result:{deterministic_summary}"],
            }
        result = gateway.summarize(
            question=state["question"],
            intent=state["intent"],
            plan=state.get("plan", {}),
            columns=state.get("columns", []),
            rows=state.get("rows", []),
            language=language,
        )
        use_model_analysis = result.configured and is_usable_analysis(result.text, language)
        return {
            **state,
            "natural_language_analysis": result.text.strip() if use_model_analysis else fallback_analysis,
            "llm_configured": state.get("llm_configured", False) or result.configured,
            "trace": [
                *state.get("trace", []),
                "summarize_result:deepseek"
                if result.configured and use_model_analysis
                else "summarize_result:fallback_invalid"
                if result.configured
                else "summarize_result:fallback",
            ],
        }

    def route_after_execute(state: AgentState) -> str:
        if state.get("plan", {}).get("needs_clarification") or not state.get("candidate_sql"):
            return "finalize"
        if not state.get("sql_error"):
            return "summarize_result"
        if state.get("retry_count", 0) < state.get("max_retries", max_retries):
            return "prepare_retry"
        return "finalize"

    def route_after_semantic_validation(state: AgentState) -> str:
        if state.get("plan", {}).get("needs_clarification") or not state.get("candidate_sql"):
            return "finalize"
        if not state.get("semantic_error"):
            return "execute_sql"
        if state.get("retry_count", 0) < state.get("max_retries", max_retries):
            return "prepare_retry"
        return "finalize"

    graph = StateGraph(AgentState)
    graph.add_node("classify_intent", classify_intent)
    graph.add_node("prepare_context", prepare_context)
    graph.add_node("generate_sql", generate_sql)
    graph.add_node("validate_semantics", validate_semantics)
    graph.add_node("execute_sql", execute_sql_node)
    graph.add_node("prepare_retry", prepare_retry)
    graph.add_node("summarize_result", summarize_result)
    graph.add_node("finalize", finalize)
    graph.add_edge(START, "classify_intent")
    graph.add_conditional_edges(
        "classify_intent",
        lambda state: "prepare_context" if state.get("capability") == "semantic_sql" else "generate_sql",
        {"prepare_context": "prepare_context", "generate_sql": "generate_sql"},
    )
    graph.add_edge("prepare_context", "generate_sql")
    graph.add_edge("generate_sql", "validate_semantics")
    graph.add_conditional_edges(
        "validate_semantics",
        route_after_semantic_validation,
        {
            "prepare_retry": "prepare_retry",
            "execute_sql": "execute_sql",
            "finalize": "finalize",
        },
    )
    graph.add_conditional_edges(
        "execute_sql",
        route_after_execute,
        {
            "prepare_retry": "prepare_retry",
            "summarize_result": "summarize_result",
            "finalize": "finalize",
        },
    )
    graph.add_edge("prepare_retry", "generate_sql")
    graph.add_edge("summarize_result", "finalize")
    graph.add_edge("finalize", END)
    return graph.compile()


def infer_intent(question: str) -> str:
    capability = match_capability(question)
    if capability.capability == "inventory_forecast":
        return "inventory_planning"
    if not capability.supported:
        return capability.task_type
    normalized = question.lower()
    if any(keyword in normalized for keyword in ["复购", "会员等级"]):
        return "user_analysis"
    if any(keyword in normalized for keyword in ["top", "商品", "类目", "滞销", "动销", "销量"]):
        return "product_analysis"
    if any(keyword in normalized for keyword in ["用户", "新客", "老客", "复购", "会员"]):
        return "user_analysis"
    if any(keyword in normalized for keyword in ["渠道", "搜索", "推荐", "直播", "广告", "转化"]):
        return "channel_analysis"
    if any(keyword in normalized for keyword in ["同比", "环比", "趋势", "近", "上周", "本周", "本月", "上月", "上个月", "今年", "销售", "gmv"]):
        return "sales_overview"
    return "general_analysis"


def build_answer(state: AgentState) -> str:
    plan = state.get("plan", {})
    language = state.get("response_language", "zh")
    if plan.get("needs_clarification"):
        if state.get("capability") != "semantic_sql":
            return str(plan.get("clarifying_question") or "当前请求不在已注册的数据分析能力范围内。")
        if language == "zh":
            return f"需要先澄清口径：{plan.get('clarifying_question')}"
        return f"I need to clarify the query first: {plan.get('clarifying_question')}"

    sql_error = state.get("sql_error")
    semantic_error = state.get("semantic_error")
    if semantic_error:
        if language == "zh":
            return f"生成的查询没有通过业务语义校验，已重试 {state.get('retry_count', 0)} 次。问题：{semantic_error}"
        return f"The generated query failed semantic validation after {state.get('retry_count', 0)} retries: {semantic_error}"
    if sql_error:
        if language == "zh":
            return f"已生成查询，但执行失败，已重试 {state.get('retry_count', 0)} 次。错误：{sql_error}"
        return f"The query failed after {state.get('retry_count', 0)} retries. Error: {sql_error}"

    analysis = state.get("natural_language_analysis")
    if analysis:
        return analysis.strip()
    return build_fallback_analysis(
        question=state["question"],
        intent=state["intent"],
        rows=state.get("rows", []),
        language=language,
        query_spec=state.get("query_spec"),
    )


def format_sample_rows(rows: list[dict[str, Any]], columns: list[str], max_rows: int = 3) -> str:
    if not rows:
        return "结果为空。"
    rendered_rows = []
    for row in rows[:max_rows]:
        rendered_rows.append(", ".join(f"{column}={row.get(column)}" for column in columns[:6]))
    return "结果样例：\n" + "\n".join(rendered_rows)


agent_graph = build_agent_graph()


def stream_agent_events(
    input_state: AgentState,
    *,
    llm: CompletionGateway | None = None,
    sql_runner: SQLRunner | None = None,
    max_retries: int = 2,
):
    """Yield stable, small events while the compiled graph executes.

    Consumers do not receive the entire internal state (which may contain
    conversation history or prompts); only node name, latest trace item and a
    final answer/result payload are exposed.
    """
    graph = build_agent_graph(llm=llm, sql_runner=sql_runner, max_retries=max_retries)
    final_state: AgentState = {}
    for update in graph.stream(input_state, stream_mode="updates"):
        for node, state in update.items():
            final_state = {**final_state, **state}
            trace = state.get("trace", [])
            yield {
                "event": "trace",
                "node": node,
                "trace": trace[-1] if trace else node,
            }
    yield {
        "event": "result",
        "node": "finalize",
        "result": {
            "question": final_state.get("question", ""),
            "intent": final_state.get("intent", ""),
            "answer": final_state.get("answer", ""),
            "sql": final_state.get("executed_sql") or final_state.get("candidate_sql", ""),
            "columns": final_state.get("columns", []),
            "rows": final_state.get("rows", []),
            "row_count": final_state.get("row_count", 0),
            "elapsed_ms": final_state.get("elapsed_ms", 0),
            "sql_error": final_state.get("sql_error", ""),
            "semantic_error": final_state.get("semantic_error", ""),
            "query_spec": final_state.get("query_spec", {}),
            "chart": final_state.get("chart", {}),
            "trace": final_state.get("trace", []),
            "retrieval_sources": final_state.get("retrieval_sources", []),
        },
    }
