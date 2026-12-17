from __future__ import annotations

from lamplume.services.document import (
    ParsedDocument,
    Section,
    Table,
    blocks_from_sections,
)


def test_blocks_are_typed_and_keep_levels():
    sections = [
        Section(text="# 标题\n\n第一段。\n第二段。"),
        Section(table=Table(["型号", "压力"], [["E-201", "0.8MPa"]])),
        Section(text="## 小节\n内容。"),
    ]

    blocks = blocks_from_sections(sections)

    assert [block.type for block in blocks] == [
        "heading",
        "paragraph",
        "table",
        "heading",
        "paragraph",
    ]
    assert blocks[0].level == 1
    assert blocks[3].level == 2
    assert blocks[2].table is not None
    assert blocks[2].table.headers == ["型号", "压力"]


def test_parsed_document_derives_blocks_and_pages():
    sections = [
        Section(text="# 第一页\n正文。", page=1),
        Section(text="# 第二页\n正文。", page=2),
    ]
    document = ParsedDocument(sections=sections)

    assert len(document.blocks) == 4
    pages = document.to_pages()
    assert [page.number for page in pages] == [1, 2]
    assert [block.type for block in pages[0].blocks] == ["heading", "paragraph"]
