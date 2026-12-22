from __future__ import annotations

import json

from conftest import SAMPLE, upload

from lamplume.services.answer import (
    _citations,
    _extract_evidence,
    _format_history,
    _is_refusal,
    _query_key,
    _retry_is_grounded,
    _source_block,
    _source_text,
    _subject_matches,
    answer_question,
    clean_history,
)
from lamplume.services.conversation import _rewrite_messages
from lamplume.services.llm import LLMUnavailable


class FakeLLM:
    model = "fake-llm"

    def __init__(self, answer: str | list[str]) -> None:
        self.answers = [answer] if isinstance(answer, str) else list(answer)
        self.calls = 0
        self.messages: list[list[dict]] = []

    def chat(self, messages, **kwargs) -> str:
        self.messages.append(messages)
        reply = self.answers[min(self.calls, len(self.answers) - 1)]
        self.calls += 1
        return reply


def test_answer_returns_citations(client, kb, monkeypatch):
    upload(client, kb["id"], "E-201.md", SAMPLE)
    fake = FakeLLM("E-201 的最大工作压力是 0.8MPa [1]。")
    monkeypatch.setattr("lamplume.services.answer.get_llm", lambda: fake)

    payload = client.post(
        "/v1/answer",
        json={"kb_id": kb["id"], "query": "E-201 最大工作压力是多少？", "top_k": 3},
    ).json()

    assert payload["refused"] is False
    assert payload["grounded"] is True
    assert "0.8MPa" in payload["answer"]
    assert payload["citations"]
    assert payload["citations"][0]["doc_name"] == "E-201.md"
    assert fake.calls == 1


def test_answer_refuses_when_knowledge_base_is_empty(client, kb, monkeypatch):
    def boom():
        raise AssertionError("LLM must not be called when there are no hits")

    monkeypatch.setattr("lamplume.services.answer.get_llm", boom)

    payload = client.post(
        "/v1/answer", json={"kb_id": kb["id"], "query": "公司 CEO 是谁？"}
    ).json()

    assert payload["refused"] is True
    assert payload["grounded"] is False
    assert payload["citations"] == []
    assert "无法回答" in payload["answer"]


def test_answer_marks_llm_refusal(client, kb, monkeypatch):
    upload(client, kb["id"], "E-201.md", SAMPLE)
    fake = FakeLLM("根据现有资料无法回答。")
    monkeypatch.setattr("lamplume.services.answer.get_llm", lambda: fake)

    payload = client.post(
        "/v1/answer", json={"kb_id": kb["id"], "query": "2026 年的营收目标是多少？"}
    ).json()

    assert payload["refused"] is True
    assert payload["grounded"] is False
    assert payload["citations"] == []


def test_extract_evidence_stops_before_answer():
    text = "证据：期末研发人员总数412人，占员工总数的38.4%。\n答案：412人[1]"
    assert _extract_evidence(text) == "期末研发人员总数412人，占员工总数的38.4%。"


def test_retry_guard_rejects_computed_numbers():
    sources = "期末研发人员总数412人，占员工总数的38.4%。"
    evidence = "期末研发人员总数412人，占员工总数的38.4%。"

    assert _retry_is_grounded("412人[1]", evidence, sources, "研发人员总数")
    assert _retry_is_grounded("2024年研发人员总数是412人[1]", evidence, sources, "2024年研发人员总数")
    # 412 / (1 - 38.4%) ≈ 657 is a computation, not a quote
    assert not _retry_is_grounded("657人[1]", evidence, sources, "员工总人数")


def test_retry_guard_accepts_table_bullets():
    sources = "[表格 1]\n- 指标：毛利率；2024年度：60.4%；2023年度：57.8%；同比变动：+2.6个百分点"
    evidence = "[表格 1] 指标：毛利率；2024年度：60.4%；2023年度：57.8%；同比变动：+2.6个百分点"

    assert _retry_is_grounded("2023年毛利率是57.8%[1]", evidence, sources, "2023年毛利率")


def test_retry_guard_rejects_wrong_subject():
    sources = "全年研发人员净增87人，期末研发人员总数412人，占员工总数的38.4%。"
    evidence = sources

    assert not _retry_is_grounded("412人[1]", evidence, sources, "公司员工总人数")
    assert _retry_is_grounded("412人[1]", evidence, sources, "2024年研发人员总数")


def test_retry_guard_rejects_neighbouring_table_row():
    sources = (
        "指标：营业收入；2024年度：8.62亿元；2023年度：7.15亿元\n"
        "指标：经营活动现金流净额；2024年度：1.12亿元；2023年度：0.74亿元"
    )
    revenue = "指标：营业收入；2024年度：8.62亿元；2023年度：7.15亿元"
    cashflow = "指标：经营活动现金流净额；2024年度：1.12亿元；2023年度：0.74亿元"

    assert not _retry_is_grounded("7.15亿元[1]", revenue, sources, "2023年经营活动现金流净额")
    assert _retry_is_grounded("0.74亿元[1]", cashflow, sources, "2023年经营活动现金流净额")


def test_retry_guard_accepts_share_answers():
    sources = "按区域划分：华东区贡献收入3.36亿元（39.0%），华北区2.15亿元（24.9%）"
    evidence = "按区域划分：华东区贡献收入3.36亿元（39.0%），华北区2.15亿元（24.9%）"

    assert _retry_is_grounded("39.0%[1]", evidence, sources, "华东区收入占比")


def test_answer_returns_503_when_llm_is_down(client, kb, monkeypatch):
    upload(client, kb["id"], "E-201.md", SAMPLE)

    def unavailable():
        raise LLMUnavailable("LLM 调用失败：connection refused")

    monkeypatch.setattr("lamplume.services.answer.get_llm", unavailable)

    response = client.post(
        "/v1/answer", json={"kb_id": kb["id"], "query": "最大工作压力"}
    )
    assert response.status_code == 503
    assert "LLM" in response.json()["detail"]


def _hit(text: str, context: str | None = None, doc_name: str = "SkyeYu785_Lamplume at develop.html") -> dict:
    return {
        "chunk_id": "c1",
        "doc_id": "d1",
        "doc_name": doc_name,
        "page": None,
        "text": text,
        "context": context,
        "meta": {},
        "score": 0.99,
    }


def test_source_block_keeps_matched_child_inside_long_parent():
    child = "amplume\n灯翎（Lamplume）是一个最小可用的自托管 RAG 检索后端。"
    boilerplate = "GitHub 导航菜单 SkyeYu785/Lamplume at develop " * 80
    hit = _hit(child, boilerplate + child + "后续说明")

    block = _source_block(1, hit)
    assert block.startswith("[1] 《SkyeYu785_Lamplume at develop.html》")
    assert "灯翎（Lamplume）" in block
    assert len(_source_text(hit)) <= 1202


def test_source_text_falls_back_to_child_when_context_misses_it():
    child = "灯翎（Lamplume）是一个最小可用的自托管 RAG 检索后端。"
    hit = _hit(child, "完全无关的导航文本 " * 200)

    text = _source_text(hit)
    assert "灯翎（Lamplume）" in text
    assert len(text) <= 1202


def test_source_block_and_citations_include_time_range():
    hit = _hit("第一段内容。", "第一段内容。第二段内容。")
    hit["meta"] = {"start_time": "00:00:01.000", "end_time": "00:00:03.000"}

    block = _source_block(1, hit)
    assert "00:00:01.000–00:00:03.000" in block

    citations = _citations("答案 [1]", [hit])
    assert citations[0]["start_time"] == "00:00:01.000"
    assert citations[0]["end_time"] == "00:00:03.000"


def test_answer_prompt_and_sources_include_matched_child(monkeypatch):
    child = "灯翎（Lamplume）是一个最小可用的自托管 RAG 检索后端：上传文档 → 解析分块 → 混合检索。"
    boilerplate = "SkyeYu785/Lamplume at develop\nOpen menu\nHomepage\n" * 60
    hit = _hit(child, boilerplate + child)
    monkeypatch.setattr(
        "lamplume.services.answer.retrieval.retrieve",
        lambda *args, **kwargs: ([hit], 1, 12.0, {}),
    )
    fake = FakeLLM("灯翎（Lamplume）是一个自托管 RAG 检索后端 [1]。")

    result = answer_question("kb-1", "灯翎是什么", llm=fake)

    assert result["refused"] is False
    assert "灯翎（Lamplume）" in fake.messages[0][1]["content"]
    assert "灯翎（Lamplume）" in result["sources"][0]["text"]
    assert fake.calls == 1


def test_is_refusal_only_matches_pure_refusals():
    assert _is_refusal("根据现有资料无法回答。") is True
    assert _is_refusal("根据现有资料无法回答。资料中未出现“灯翎”相关的信息。[1]") is True
    assert _is_refusal("资料不足，没有找到相关条款。[1]") is True
    assert _is_refusal("根据现有资料无法回答。请补充相关文档后再试。") is True
    assert _is_refusal("资料中没有相关信息。建议您咨询相关部门。") is True
    assert (
        _is_refusal(
            "根据现有资料无法回答。资料中提到截至2025年6月，全职员工人数为1,860人，"
            "但未说明这是当前人数还是历史最高人数。[1]"
        )
        is False
    )
    assert _is_refusal("资料中提到截至2025年6月，全职员工人数为1,860人。[1]") is False
    assert _is_refusal("资料不足，无法确定具体金额，但2024年营收为8.62亿元[1]。") is False
    assert _is_refusal("该套餐不包含国际漫游[1]。") is False
    assert _is_refusal("系统找不到配置文件时会使用默认值[1]。") is False
    assert _is_refusal("服务未包含硬件维护[1]。") is False


def test_refusal_with_advice_still_triggers_retry(monkeypatch):
    source = "人员规模：截至 2025 年 6 月，全职员工 1,860 人，其中研发人员占比 46%。"
    monkeypatch.setattr(
        "lamplume.services.answer.retrieval.retrieve",
        lambda *args, **kwargs: ([_hit(source, source, "公司介绍.pdf")], 1, 8.0, {}),
    )
    fake = FakeLLM(
        [
            "根据现有资料无法回答。请补充相关文档后再试。",
            f"证据：{source}\n答案：公司有 1,860 人[1]",
        ]
    )

    result = answer_question("kb-1", "公司有多少人", llm=fake)

    assert result["refused"] is False
    assert result["retried"] is True
    assert fake.calls == 2


def test_negative_factual_answer_is_not_marked_refused(monkeypatch):
    source = "国际漫游服务说明：该套餐不包含国际漫游。"
    monkeypatch.setattr(
        "lamplume.services.answer.retrieval.retrieve",
        lambda *args, **kwargs: ([_hit(source, source, "套餐说明.md")], 1, 8.0, {}),
    )
    fake = FakeLLM("该套餐不包含国际漫游[1]。")

    result = answer_question("kb-1", "该套餐包含国际漫游吗？", llm=fake)

    assert result["refused"] is False
    assert result["grounded"] is True
    assert fake.calls == 1


def test_mixed_refusal_answer_is_not_marked_refused(monkeypatch):
    source = "人员规模：截至 2025 年 6 月，全职员工 1,860 人，其中研发人员占比 46%。"
    monkeypatch.setattr(
        "lamplume.services.answer.retrieval.retrieve",
        lambda *args, **kwargs: ([_hit(source, source, "公司介绍.pdf")], 1, 8.0, {}),
    )
    mixed = (
        "根据现有资料无法回答。资料中提到截至2025年6月，全职员工人数为1,860人，"
        "但未说明这是当前人数还是历史最高人数。[1]"
    )
    fake = FakeLLM(mixed)

    result = answer_question("kb-1", "公司有多少人", llm=fake)

    assert result["refused"] is False
    assert result["grounded"] is True
    assert result["retried"] is False
    assert fake.calls == 1


def test_subject_matching_handles_general_questions():
    evidence = "人员规模：截至 2025 年 6 月，全职员工 1,860 人，其中研发人员占比 46%。"
    assert _query_key("公司有多少人") == "人数"
    assert _subject_matches("公司有多少人", evidence) is True
    assert _subject_matches("公司有多少人", "其中研发人员占比 46%。") is False
    assert (
        _retry_is_grounded("46%[1]", "其中研发人员占比 46%。", "其中研发人员占比 46%。", "公司有多少人")
        is False
    )
    assert _subject_matches("公司什么时候成立的？", "公司成立于 2016 年 3 月。") is True
    assert _subject_matches("灯翎是什么", "灯翎（Lamplume）是一个 RAG 检索后端。") is True


def test_retry_accepts_general_question_with_generic_instruction(monkeypatch):
    source = "人员规模：截至 2025 年 6 月，全职员工 1,860 人，其中研发人员占比 46%。"
    monkeypatch.setattr(
        "lamplume.services.answer.retrieval.retrieve",
        lambda *args, **kwargs: ([_hit(source, source, "公司介绍.pdf")], 1, 8.0, {}),
    )
    fake = FakeLLM(
        [
            "根据现有资料无法回答。",
            f"证据：{source}\n答案：公司有 1,860 人[1]",
        ]
    )

    result = answer_question("kb-1", "公司有多少人", llm=fake)

    assert result["refused"] is False
    assert result["retried"] is True
    assert "1,860" in result["answer"]
    assert fake.calls == 2
    retry_prompt = fake.messages[1][1]["content"]
    assert "毛利率" not in retry_prompt
    assert "直接回答" in retry_prompt


def test_clean_history_drops_refused_assistant_turns():
    history = [
        {"role": "user", "content": "主题自由、洒脱、", "meta": "{}"},
        {
            "role": "assistant",
            "content": "根据现有资料无法回答。",
            "meta": json.dumps({"refused": True}, ensure_ascii=False),
        },
        {"role": "user", "content": "公司什么时候成立的？", "meta": "{}"},
        {
            "role": "assistant",
            "content": "公司成立于 2016 年 3 月。[1]",
            "meta": json.dumps({"refused": False}, ensure_ascii=False),
        },
    ]

    cleaned = clean_history(history)
    assert [item["content"] for item in cleaned] == [
        "公司什么时候成立的？",
        "公司成立于 2016 年 3 月。[1]",
    ]
    formatted = _format_history(history)
    assert "主题自由" not in formatted
    assert "无法回答" not in formatted
    assert "公司成立于 2016 年 3 月" in formatted


def test_rewrite_messages_ignore_refused_turns():
    refused_turn = [
        {"role": "user", "content": "主题自由、洒脱、", "meta": "{}"},
        {
            "role": "assistant",
            "content": "根据现有资料无法回答。",
            "meta": json.dumps({"refused": True}, ensure_ascii=False),
        },
    ]

    assert _rewrite_messages("它是什么意思？", refused_turn) is None

    history = refused_turn + [
        {"role": "user", "content": "公司什么时候成立的？", "meta": "{}"},
        {
            "role": "assistant",
            "content": "公司成立于 2016 年 3 月。[1]",
            "meta": json.dumps({"refused": False}, ensure_ascii=False),
        },
    ]
    messages = _rewrite_messages("它有多少人？", history)
    assert messages is not None
    prompt = messages[1]["content"]
    assert "主题自由" not in prompt
    assert "公司什么时候成立的？" in prompt
