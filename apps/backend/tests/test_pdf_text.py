from __future__ import annotations

from lamplume.services.pdf_text import (
    clean_text,
    detect_boilerplate,
    heading_key,
    mark_headings,
    reflow,
    strip_boilerplate,
)
from lamplume.services.text import normalize


def test_normalize_replaces_control_characters_with_spaces():
    assert normalize("RAG\x01测试语料\x01V3.0") == "RAG 测试语料 V3.0"


def test_normalize_maps_kangxi_and_radical_glyphs():
    assert normalize("⽂档部⻔与员⼯") == "文档部门与员工"
    assert normalize("⻓期⻋辆⻬全") == "长期车辆齐全"


def test_reflow_joins_soft_wrapped_lines():
    raw = clean_text("本文档用于检索系统的切\n分、召回与问答。\x01\n下一段内容。")
    assert reflow(raw) == "本文档用于检索系统的切分、召回与问答。\n下一段内容。"


def test_reflow_keeps_headings_on_their_own_line():
    raw = clean_text("1. 文档说明\x01\n1.1 边界\x01\n正文开始。")
    assert reflow(raw).split("\n") == ["1. 文档说明", "1.1 边界", "正文开始。"]


def test_reflow_keeps_list_items_separate():
    raw = clean_text("• 公司名称：云启科技\x01\n• 业务线：智能硬件\x01\n")
    assert reflow(raw).split("\n") == ["• 公司名称：云启科技", "• 业务线：智能硬件"]


def test_reflow_does_not_join_across_sentence_end():
    raw = "第一段结束。\n第二段开始。"
    assert reflow(raw).split("\n") == ["第一段结束。", "第二段开始。"]


def test_reflow_joins_wrapped_line_starting_with_decimal():
    raw = "无长期借款。流动比率2.4，速动比率\n2.1。"
    assert reflow(raw) == "无长期借款。流动比率2.4，速动比率2.1。"

    raw = "云资源成本为\n3.41亿元，同比上升。"
    assert reflow(raw) == "云资源成本为3.41亿元，同比上升。"

    raw = "报告涵盖2024年1\n月1日至2024年12月31日。"
    assert reflow(raw) == "报告涵盖2024年1月1日至2024年12月31日。"


def test_reflow_keeps_numbered_list_items_separate():
    raw = "1. 第一项\n2. 第二项\n1.2 子项"
    assert reflow(raw).split("\n") == ["1. 第一项", "2. 第二项", "1.2 子项"]


def test_reflow_joins_latin_words_with_a_space():
    raw = "retrieval augmented\ngeneration pipeline"
    assert reflow(raw) == "retrieval augmented generation pipeline"


def test_reflow_keeps_metadata_rows_on_separate_lines():
    raw = clean_text(
        "文档编号：FIN-AR-2024-001\n"
        "密级：内部公开（Internal Use Only）\n"
        "编制部门：财务部\n"
        "正文第一行\n"
        "继续。"
    )
    lines = reflow(raw).split("\n")

    assert lines[:3] == [
        "文档编号：FIN-AR-2024-001",
        "密级：内部公开（Internal Use Only）",
        "编制部门：财务部",
    ]
    assert lines[3] == "正文第一行继续。"


def test_clean_text_strips_soft_hyphen_and_zero_width():
    assert clean_text("检\u00ad索\u200b系统") == "检索系统"


def test_boilerplate_detection_finds_repeated_headers():
    texts = ["内部资料\n第一页正文。", "内部资料\n第二页正文。", "内部资料\n第三页正文。"]
    boilerplate = detect_boilerplate(texts, 3)

    assert "内部资料" in boilerplate
    assert "第一页正文。" not in boilerplate


def test_boilerplate_stripping_removes_headers_and_page_numbers():
    boilerplate = {"内部资料"}
    cleaned, removed = strip_boilerplate("内部资料\n正文内容。\n- 3 -", boilerplate)

    assert "内部资料" not in cleaned
    assert "3" not in cleaned
    assert "正文内容。" in cleaned
    assert removed == 2


def test_heading_key_drops_numbering():
    assert heading_key("1.2 语料定位") == "语料定位"
    assert heading_key("一、概述") == "概述"
    assert heading_key("第 3 章 制度") == "制度"


def test_mark_headings_uses_numbering_and_font_levels():
    marked = mark_headings("一、概述\n正文。\n1.2 细节\n内容。")
    assert marked.startswith("# 一、概述")
    assert "## 1.2 细节" in marked

    marked = mark_headings("标题\n正文。", {"标题": 2})
    assert marked.startswith("## 标题")


def test_reflow_keeps_detected_headings_on_their_own_line():
    raw = clean_text("标题\n正文第一句\n继续。")
    flowed = reflow(raw, {"标题": 1})

    assert flowed.split("\n")[0] == "标题"
    assert "标题正文" not in flowed


def test_reflow_preserves_fenced_code_blocks():
    raw = clean_text(
        "示例说明：\n```python\ndef add(a, b):\n    return a + b\n```\n后续正文。"
    )
    flowed = reflow(raw)
    lines = flowed.split("\n")

    assert "```python" in lines
    assert "def add(a, b):" in lines
    assert "    return a + b" in lines
    assert lines.count("```") == 1
    assert "后续正文。" in lines


def test_detect_boilerplate_normalizes_timestamps_and_page_suffixes():
    texts = [
        "2026/5/19 09:56 Article Title\n正文第一页。\n"
        "https://example.com/a/very/long/footer/url 1/3",
        "2026/5/20 10:01 Article Title\n正文第二页。\n"
        "https://example.com/a/very/long/footer/url 2/3",
        "2026/5/21 11:02 Article Title\n正文第三页。\n"
        "https://example.com/a/very/long/footer/url 3/3",
    ]
    boilerplate = detect_boilerplate(texts, 3)
    assert "Article Title" in boilerplate
    assert "https://example.com/a/very/long/footer/url" in boilerplate

    cleaned, removed = strip_boilerplate(texts[0], boilerplate)
    assert "正文第一页。" in cleaned
    assert "Article Title" not in cleaned
    assert "very/long/footer" not in cleaned
    assert removed == 2


def test_strip_boilerplate_keeps_fenced_code_intact():
    text = "```python\nprint('header')\n```\n正文。"
    cleaned, removed = strip_boilerplate(text, {"print('header')"})
    assert "```python" in cleaned and cleaned.count("```") == 2
    assert "print('header')" in cleaned
    assert removed == 0
