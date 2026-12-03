from pathlib import Path

from streamlit.testing.v1 import AppTest

from ecommerce_agent.agent import agent_graph


def test_analysis_and_history_survive_widget_reruns(monkeypatch, caplog):
    calls = []

    def invoke(state):
        calls.append((state["question"], tuple(state["history"])))
        return {
            "answer": f"第 {len(calls)} 次分析结论",
            "intent": "sales_overview",
            "query_spec": {"capability": "semantic_sql", "metrics": ("gmv",)},
            "rows": [{"channel": "搜索", "gmv": 120.0}],
            "columns": ["channel", "gmv"],
            "chart": {"type": "bar", "x": "channel", "y": "gmv", "title": "各渠道销售额（华东地区）"},
        }

    monkeypatch.setattr(agent_graph, "invoke", invoke)
    app_path = Path(__file__).resolve().parents[1] / "apps" / "streamlit_app.py"
    app = AppTest.from_file(str(app_path), default_timeout=30)
    app.run()
    original_question = app.text_input[0].value
    app.button[0].click().run()

    def assert_first_result():
        assert not app.exception
        assert app.markdown[0].value == "第 1 次分析结论"
        assert app.dataframe[0].value.to_dict("records") == [{"channel": "搜索", "gmv": 120.0}]
        assert len(app.get("vega_lite_chart")) == 1
        assert app.text[0].value == "各渠道销售额（华东地区）"

    assert_first_result()
    app.selectbox[0].select_index(2).run()
    assert_first_result()
    app.text_input[0].set_value("各渠道销售额").run()
    assert_first_result()
    assert calls == [(original_question, ())]

    app.button[0].click().run()
    assert not app.exception
    assert app.markdown[0].value == "第 2 次分析结论"
    assert calls[1][0] == "各渠道销售额"
    assert [turn.question for turn in calls[1][1]] == [original_question]
    assert calls[1][1][0].query_spec["metrics"] == ("gmv",)
    history = next(expander for expander in app.expander if expander.label == "会话历史")
    assert [element.value for element in history.text] == [f"问题：{original_question}", "问题：各渠道销售额"]
    assert [element.value for element in history.markdown] == ["第 1 次分析结论", "第 2 次分析结论"]
    assert "use_container_width" not in caplog.text
