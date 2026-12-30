from __future__ import annotations

from lamplume.services.bm25 import BM25Index
from lamplume.services.chunking import chunk_sections
from lamplume.services.parsing import Section, Table
from lamplume.services.text import normalize, tokenize
from lamplume.services.tokens import count_tokens


def _children(chunks):
    return [chunk for chunk in chunks if chunk.level == "child"]


def _parents(chunks):
    return [chunk for chunk in chunks if chunk.level == "parent"]


def test_join_inline_keeps_space_after_sentence_punctuation():
    from lamplume.services.text import join_inline

    assert join_inline(".", "T") == " "
    assert join_inline(")", "A") == " "
    assert join_inline("a", "b") == " "
    assert join_inline(".", "。") == " "
    assert join_inline("中", "文") == ""
    assert join_inline("(", "a") == ""


def test_chunk_keeps_space_between_sentences():
    text = "First sentence. Second sentence. Third sentence."
    chunks = chunk_sections([Section(text)], child_tokens=60, parent_tokens=200)
    child = _children(chunks)[0]
    assert "First sentence. Second sentence." in child.text
    assert "sentence.Second" not in child.text


def test_merge_adjacent_same_uri_markdown_links():
    from lamplume.services.parsing import _merge_adjacent_links

    merged = _merge_adjacent_links(
        "[Chendra](https://example.com/u) [Suryanto](https://example.com/u) 发表："
    )
    assert merged == "[Chendra Suryanto](https://example.com/u) 发表："

    distinct = _merge_adjacent_links(
        "[PaddleOCR](https://a.example/) [PaddleOCR](https://b.example/)"
    )
    assert distinct == "[PaddleOCR](https://a.example/) [PaddleOCR](https://b.example/)"

    across_line = _merge_adjacent_links(
        "[Lenovo.CertificateValidation -](https://example.com/x)\n"
        "[False Positives](https://example.com/x)"
    )
    assert across_line == (
        "[Lenovo.CertificateValidation - False Positives](https://example.com/x)"
    )


def test_comment_headers_become_headings_with_author_and_date():
    from lamplume.services.parsing import _annotate_comment_blocks

    text = (
        "## 9 评论\n\n"
        "[Koutaroh Maki](https://example.com/kmaki) 发表：\n\n"
        "2月 19, 2019\n\n"
        "```text\n"
        "sizeof(this_process_path) might overflow.\n"
        "```\n\n"
        "[Russell S Gantman](https://example.com/rg) 发表： 2月 19, 2019\n\n"
        "I will look into that.\n"
    )
    annotated = _annotate_comment_blocks(text)
    assert "### Koutaroh Maki · 2月 19, 2019" in annotated
    assert "### Russell S Gantman · 2月 19, 2019" in annotated
    assert "发表：" not in annotated
    assert "```text" in annotated


def test_token_counter_is_language_aware():
    assert count_tokens("") == 0
    assert count_tokens("最大工作压力") == 6
    assert count_tokens("hello world") <= 4
    assert count_tokens("E-201") <= 3


def test_chunking_produces_parents_and_children():
    text = "# 技术参数\n\n" + "额定流量 120 立方米每小时，最大工作压力 0.8MPa。" * 30
    chunks = chunk_sections([Section(text)], child_tokens=60, parent_tokens=200, overlap_tokens=10)

    parents = _parents(chunks)
    children = _children(chunks)

    assert parents and children
    assert len(children) > len(parents)
    assert all(count_tokens(child.text) <= 60 for child in children)
    assert all(count_tokens(parent.text) <= 200 for parent in parents)

    keys = {parent.key for parent in parents}
    assert all(child.parent_key in keys for child in children)


def test_chunking_keeps_heading_prefix():
    text = "# E-201 离心泵\n\n## 技术参数\n\n型号 E-201，最大工作压力 0.8MPa。"
    chunks = chunk_sections([Section(text)], child_tokens=120, parent_tokens=300)

    child = _children(chunks)[0]
    assert child.text.startswith("[E-201 离心泵 > 技术参数]")
    assert child.meta["heading"] == "E-201 离心泵 > 技术参数"


def test_offsets_point_into_the_section_text():
    body = "额定流量 120 立方米每小时。"
    text = "# 参数\n\n" + body
    chunks = chunk_sections([Section(text)], child_tokens=60, parent_tokens=200)

    child = _children(chunks)[0]
    assert child.start_offset is not None and child.end_offset is not None
    assert text[child.start_offset : child.end_offset] == body


def test_tiny_heading_block_merges_into_next_nested_section():
    sections = [
        Section("# 出发"),
        Section("# 出发\n\n智能旅行伙伴。"),
        Section("# 出发\n\n## 详情\n\n圆周是一个聪明的旅行伙伴。"),
    ]
    chunks = chunk_sections(sections, child_tokens=320, parent_tokens=1400)
    children = _children(chunks)

    assert len(children) == 1
    assert children[0].meta["heading"] == "出发 > 详情"
    assert "智能旅行伙伴。" in children[0].text
    assert "圆周是一个聪明的旅行伙伴。" in children[0].text


def test_chunking_preserves_page_numbers():
    chunks = chunk_sections(
        [Section("第一页的内容。", page=1), Section("第二页的内容。", page=2)],
        child_tokens=60,
        parent_tokens=200,
    )
    assert [chunk.page for chunk in _children(chunks)] == [1, 2]


def test_overlap_tail_does_not_start_inside_markdown_link():
    from lamplume.services.chunking import _overlap_tail

    text = (
        "这是一段正文。" * 20
        + "参考 [PaddleOCR](https://github.com/PaddlePaddle/PaddleOCR) 文档。"
    )
    tail = _overlap_tail(text, 20)
    assert tail == "[PaddleOCR](https://github.com/PaddlePaddle/PaddleOCR) 文档。"


def test_overlap_tail_starts_at_a_word_boundary():
    from lamplume.services.chunking import _overlap_tail

    text = "alpha beta gamma delta epsilon zeta"
    tail = _overlap_tail(text, 4)

    assert tail and text.endswith(tail)
    assert tail.split()[0] in text.split()
    assert tail == "epsilon zeta"


def test_overlap_tail_never_breaks_a_list_marker():
    from lamplume.services.chunking import _overlap_tail

    text = "- first item\n- second item ended with enough words to overlap"
    tail = _overlap_tail(text, 6)

    assert tail == "" or tail.startswith("- ")


def test_chunk_overlap_keeps_markdown_link_whole():
    text = (
        "这是一段正文。" * 30
        + "参考 [PaddleOCR](https://github.com/PaddlePaddle/PaddleOCR) 文档。"
    )
    chunks = chunk_sections(
        [Section(text)], child_tokens=80, parent_tokens=300, overlap_tokens=20
    )
    for child in _children(chunks):
        if "PaddleOCR" in child.text:
            assert "[PaddleOCR](https://github.com/PaddlePaddle/PaddleOCR)" in child.text


def test_hard_split_keeps_escaped_markdown_link_whole():
    from lamplume.services.chunking import _hard_split

    link = "[Array\\[0\\]](https://example.com/a?x=1)"
    text = "前言" * 20 + link + "结尾" * 20
    parts = _hard_split(text, 8, 0)
    assert "".join(part.text for part in parts) == text
    assert any(link in part.text for part in parts)
    assert all(
        "Array\\[0\\]" not in part.text or link in part.text for part in parts
    )


def test_table_rows_are_rendered_as_key_value_pairs():
    table = Table(
        headers=["型号", "最大压力"],
        rows=[["E-201", "0.8MPa"], ["E-202", "1.2MPa"]],
        title="台账",
    )
    chunks = chunk_sections([Section(table=table)], child_tokens=50, parent_tokens=200)
    children = _children(chunks)

    assert children
    for child in children:
        assert "型号 | 最大压力" in child.text  # header injected into every chunk
    joined = "\n".join(child.text for child in children)
    assert "型号: E-201；最大压力: 0.8MPa" in joined
    assert "型号: E-202；最大压力: 1.2MPa" in joined


def test_table_parent_contains_all_rows():
    table = Table(headers=["型号", "压力"], rows=[["E-201", "0.8MPa"], ["E-202", "1.2MPa"]])
    parents = _parents(chunk_sections([Section(table=table)], child_tokens=50, parent_tokens=200))

    assert len(parents) == 1
    assert "E-201" in parents[0].text and "E-202" in parents[0].text


def test_long_table_row_repeats_column_names_when_split():
    table = Table(
        headers=["型号", "说明", "压力"],
        rows=[["E-201", "这是一段很长的设备说明。" * 30, "0.8MPa"]],
        title="台账",
    )
    chunks = chunk_sections([Section(table=table)], child_tokens=60, parent_tokens=240)
    children = _children(chunks)

    assert len(children) > 1
    for child in children:
        assert "型号 | 说明 | 压力" in child.text
        if "很长的设备说明" in child.text:
            assert "说明: " in child.text
    assert any("压力: 0.8MPa" in child.text for child in children)


def test_fenced_code_block_is_kept_whole_with_language():
    text = "# 示例\n\n```python\ndef add(a, b):\n    return a + b\n```\n"
    chunks = chunk_sections([Section(text=text)], child_tokens=120, parent_tokens=300)
    code_children = [c for c in _children(chunks) if c.meta.get("code") == "python"]

    assert len(code_children) == 1
    assert code_children[0].text.startswith("[示例]")
    assert "```python" in code_children[0].text
    assert "def add(a, b):" in code_children[0].text
    assert "return a + b" in code_children[0].text


def test_long_code_block_splits_on_line_boundaries_and_keeps_language():
    lines = [f"value_{index} = {index}" for index in range(80)]
    text = "```python\n" + "\n".join(lines) + "\n```"
    chunks = chunk_sections([Section(text=text)], child_tokens=60, parent_tokens=200)
    code_children = [c for c in _children(chunks) if c.meta.get("code") == "python"]

    assert len(code_children) > 1
    for child in code_children:
        assert "```python" in child.text
        assert child.text.count("```") >= 2
    joined = "\n".join(child.text for child in code_children)
    assert all(f"value_{index} = {index}" in joined for index in range(80))


def test_per_type_chunk_budget_overrides_global_default():
    table = Table(
        headers=["型号", "说明"],
        rows=[["E-201", "设备说明内容。" * 40]],
    )
    chunks = chunk_sections(
        [Section(table=table)],
        child_tokens=200,
        parent_tokens=400,
        table_child_tokens=60,
    )
    children = _children(chunks)
    assert children
    assert all(count_tokens(child.text) <= 60 for child in children)


def test_pdf_fallback_heading_heuristic():
    from lamplume.services.pdf_text import guess_text_headings, mark_headings

    text = "设备手册\n\n这是一段很长的正文内容，用于说明设备的安装与维护方法。"
    marked = mark_headings(text, guess_text_headings(text))
    assert marked.startswith("# 设备手册")


def test_bm25_ranks_the_matching_document_first():
    index = BM25Index(["离心泵的额定流量是 120 立方米每小时", "更换机械密封需要 2000 小时", "完全无关的文本"])
    results = index.search("机械密封", 3)
    assert results[0][0] == 1
    assert results[0][1] > 0


def test_tokenize_handles_chinese_and_english():
    tokens = tokenize("E-201 泵 pressure")
    assert "pressure" in tokens
    assert "泵" in tokens


def test_normalize_collapses_blank_lines():
    assert normalize("a\r\n\r\n\r\n\r\nb") == "a\n\nb"
