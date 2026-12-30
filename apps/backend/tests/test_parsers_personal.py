from __future__ import annotations

import json
import zipfile
from pathlib import Path

import docx
import pytest
from openpyxl import Workbook
from pptx import Presentation
from pptx.util import Inches

from lamplume.services.chunking import chunk_sections
from lamplume.services.parsing import ParseError, detect_extension, parse_file


def _write_zip(path: Path, files: dict[str, str], *, mimetype: str = "") -> None:
    with zipfile.ZipFile(path, "w") as archive:
        if mimetype:
            archive.writestr("mimetype", mimetype, compress_type=zipfile.ZIP_STORED)
        for name, content in files.items():
            archive.writestr(name, content)


# --------------------------------------------------------------------------- #
# markdown / html
# --------------------------------------------------------------------------- #
def test_markdown_front_matter_and_tables(tmp_path):
    path = tmp_path / "笔记.md"
    path.write_text(
        "---\n"
        "title: 设备巡检\n"
        "tags:\n"
        "  - 巡检\n"
        "  - 设备\n"
        "---\n\n"
        "# 设备巡检\n\n"
        "巡检周期为[每周一次](https://example.com)。\n\n"
        "| 型号 | 压力 | 库存 |\n"
        "| --- | --- | --- |\n"
        "| E-201 | 0.8MPa | 12 |\n"
        "| E-202 | 1.2MPa | 4 |\n\n"
        "## 备注\n\n"
        "发现异常立即停机。\n",
        encoding="utf-8",
    )

    parsed = parse_file(path)
    text = "\n".join(section.text for section in parsed.sections)
    assert "tags: 巡检、设备" in text
    assert "巡检周期为每周一次 (https://example.com)。" in text
    assert parsed.meta["format"] == "markdown"
    assert parsed.meta["front_matter"] == ["tags", "title"]
    assert parsed.meta["title"] == "设备巡检"
    assert parsed.meta["tags"] == ["巡检", "设备"]
    assert parsed.meta["front_matter_data"]["title"] == "设备巡检"

    tables = [section.table for section in parsed.sections if section.table is not None]
    assert len(tables) == 1
    assert tables[0].headers == ["型号", "压力", "库存"]
    assert tables[0].rows[0] == ["E-201", "0.8MPa", "12"]

    chunks = chunk_sections(parsed.sections, child_tokens=80, parent_tokens=300)
    child_text = "\n".join(chunk.text for chunk in chunks if chunk.level == "child")
    assert "型号: E-201；压力: 0.8MPa；库存: 12" in child_text


def test_markdown_tables_are_numbered_not_titled_by_upload_stem(tmp_path):
    # Uploaded files are stored under their doc id, so ``path.stem`` is a UUID.
    path = tmp_path / "444053e775b34fc99466ac1ee7b3ce00.md"
    path.write_text(
        "# 财务报告\n\n"
        "## 核心财务数据摘要\n\n"
        "| 指标 | 2024年度 |\n"
        "| --- | --- |\n"
        "| 净利润 | 0.83亿元 |\n"
        "| 经营活动现金流净额 | 1.12亿元 |\n\n"
        "## 收入结构\n\n"
        "| 产品线 | 收入 |\n"
        "| --- | --- |\n"
        "| 订阅服务 | 3.95 |\n",
        encoding="utf-8",
    )

    parsed = parse_file(path)
    tables = [section.table for section in parsed.sections if section.table is not None]
    assert [table.title for table in tables] == ["表格 1", "表格 2"]

    chunks = [
        chunk
        for chunk in chunk_sections(parsed.sections, child_tokens=120, parent_tokens=400)
        if chunk.level == "child" and chunk.meta.get("table")
    ]
    assert [chunk.meta["table"] for chunk in chunks] == ["表格 1", "表格 2"]
    assert all("[表格 " in chunk.text for chunk in chunks)
    assert all(path.stem not in chunk.text for chunk in chunks)


def test_markdown_wikilinks_and_obsidian_tags(tmp_path):
    path = tmp_path / "note.md"
    path.write_text(
        "---\ntitle: 笔记\n---\n\n# 笔记\n\n参见 [[项目计划|计划书]] 与 #工作/复盘，嵌入 ![[示意图.png]]。\n",
        encoding="utf-8",
    )
    parsed = parse_file(path)
    text = "\n".join(section.text for section in parsed.sections if section.text)
    assert "计划书" in text
    assert "[[项目计划" not in text
    assert "[图片: 示意图.png]" in text
    assert "工作/复盘" in parsed.meta["tags"]


def test_html_charset_ordered_list_links_and_distinct_main(tmp_path):
    html_bytes = (
        '<html><head><meta charset="gbk"><title>测试</title></head><body>'
        "<main><h1>正文</h1><ol><li>第一步</li><li>第二步</li></ol>"
        '<p><a href="https://example.com/doc">资料链接</a></p></main>'
        "<main><h2>附录</h2><p>独立的附录内容。</p></main>"
        '<div class="cookie-banner">Cookie 提示不应入库</div>'
        "</body></html>"
    ).encode("gbk")
    path = tmp_path / "page.html"
    path.write_bytes(html_bytes)

    parsed = parse_file(path)
    text = "\n".join(section.text for section in parsed.sections if section.text)
    assert "# 正文" in text
    assert "1. 第一步" in text and "2. 第二步" in text
    assert "https://example.com/doc" in text
    assert "独立的附录内容" in text
    assert "Cookie 提示" not in text


def test_html_same_main_duplicates_are_deduplicated(tmp_path):
    markup = (
        "<html><body>"
        "<main><p>桌面端正文内容一致。</p></main>"
        "<main><p>桌面端正文内容一致。</p></main>"
        "</body></html>"
    )
    path = tmp_path / "dup.html"
    path.write_text(markup, encoding="utf-8")
    parsed = parse_file(path)
    text = "\n".join(section.text for section in parsed.sections if section.text)
    assert text.count("桌面端正文内容一致") == 1


def test_table_chunks_keep_headers_and_rows(tmp_path):
    path = tmp_path / "table.md"
    path.write_text("| 型号 | 压力 |\n| --- | --- |\n| E-201 | 0.8MPa |\n", encoding="utf-8")
    parsed = parse_file(path)
    chunks = chunk_sections(parsed.sections, child_tokens=80, parent_tokens=300)
    child = next(chunk for chunk in chunks if chunk.level == "child" and "E-201" in chunk.text)
    assert child.meta["table_headers"] == ["型号", "压力"]
    assert child.meta["table_rows"] == [["E-201", "0.8MPa"]]
    assert child.meta["row_start"] == 1


def test_ofd_text_extraction(tmp_path):
    import zipfile

    path = tmp_path / "invoice.ofd"
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr(
            "Doc_0/Pages/Page_0/Content.xml",
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<ofd:Page xmlns:ofd="http://www.ofdspec.org/2016">'
            "<ofd:TextObject><ofd:TextCode>发票号码 12345678</ofd:TextCode></ofd:TextObject>"
            "</ofd:Page>",
        )
    parsed = parse_file(path)
    text = "\n".join(section.text for section in parsed.sections if section.text)
    assert "发票号码 12345678" in text
    assert parsed.meta["engine"] == "ofd"


def test_eml_attachment_is_parsed(tmp_path):
    from email.message import EmailMessage

    message = EmailMessage()
    message["Subject"] = "带附件的邮件"
    message["From"] = "a@example.com"
    message["To"] = "b@example.com"
    message.set_content("正文内容。")
    message.add_attachment(
        "附件笔记：巡检记录。".encode("utf-8"),
        maintype="text",
        subtype="plain",
        filename="note.md",
    )
    path = tmp_path / "mail.eml"
    path.write_bytes(message.as_bytes())
    parsed = parse_file(path)
    text = "\n".join(section.text for section in parsed.sections if section.text)
    assert "# 附件：note.md" in text
    assert "附件笔记：巡检记录" in text
    assert parsed.meta["attachments_parsed"] == 1


def test_markdown_horizontal_rules_are_not_front_matter(tmp_path):
    path = tmp_path / "rules.md"
    path.write_text("---\n正文内容不能丢。\n---\n\n# 标题\n\n结尾。\n", encoding="utf-8")

    parsed = parse_file(path)
    text = "\n".join(section.text for section in parsed.sections if section.text)
    assert "正文内容不能丢。" in text
    assert "# 标题" in text


def test_markdown_code_block_preserves_indentation(tmp_path):
    path = tmp_path / "code.md"
    path.write_text(
        "# 示例\n\n```python\ndef foo():\n    if True:\n        return 1\n```\n",
        encoding="utf-8",
    )

    parsed = parse_file(path)
    code_text = "\n".join(
        section.text or "" for section in parsed.sections if "def foo" in (section.text or "")
    )
    assert "    if True:" in code_text
    assert "        return 1" in code_text

    chunks = chunk_sections(parsed.sections, child_tokens=120, parent_tokens=300)
    child_text = "\n".join(chunk.text for chunk in chunks if chunk.level == "child")
    assert "    if True:" in child_text
    assert "        return 1" in child_text


def test_html_pre_preserves_indentation(tmp_path):
    path = tmp_path / "code.html"
    path.write_text(
        "<html><body><h1>示例</h1>"
        "<pre><code>def foo():\n    if True:\n        return 1\n</code></pre>"
        "</body></html>",
        encoding="utf-8",
    )

    parsed = parse_file(path)
    text = "\n".join(section.text or "" for section in parsed.sections if section.text)
    assert "    if True:" in text
    assert "        return 1" in text


def test_html_skips_chrome_and_keeps_tables(tmp_path):
    path = tmp_path / "page.html"
    path.write_text(
        "<html><head><title>设备手册</title><style>.x{display:none}</style></head>"
        "<body>"
        "<nav>首页 登录 注册</nav>"
        "<h1>设备巡检规范</h1>"
        "<p>每日<strong>巡检一次</strong>。</p>"
        "<table>"
        "<caption>温度上限</caption>"
        "<tr><th>型号</th><th colspan='2'>温度上限</th></tr>"
        "<tr><td rowspan='2'>E-201</td><td>报警</td><td>75℃</td></tr>"
        "<tr><td>停机</td><td>85℃</td></tr>"
        "</table>"
        "<script>alert('x')</script>"
        "<footer>版权所有</footer>"
        "</body></html>",
        encoding="utf-8",
    )

    parsed = parse_file(path)
    text = "\n".join(section.text for section in parsed.sections if section.text)
    assert "# 设备巡检规范" in text
    assert "每日巡检一次。" in text
    assert "首页" not in text
    assert "登录" not in text
    assert "alert" not in text
    assert "版权所有" not in text

    tables = [section.table for section in parsed.sections if section.table is not None]
    assert len(tables) == 1
    table = tables[0]
    assert table.title == "温度上限"
    assert table.headers == ["型号", "温度上限", "温度上限"]
    assert table.rows[0] == ["E-201", "报警", "75℃"]
    assert table.rows[1] == ["E-201", "停机", "85℃"]


# --------------------------------------------------------------------------- #
# epub / rtf / odf
# --------------------------------------------------------------------------- #
def _write_epub(path: Path) -> None:
    container = (
        '<?xml version="1.0"?>'
        '<container version="1.0" xmlns="urn:oasis:names:tc:opendocument:xmlns:container">'
        "<rootfiles>"
        '<rootfile full-path="OEBPS/content.opf" '
        'media-type="application/oebps-package+xml"/>'
        "</rootfiles></container>"
    )
    opf = (
        '<?xml version="1.0"?>'
        '<package xmlns="http://www.idpf.org/2007/opf" version="3.0">'
        '<metadata xmlns:dc="http://purl.org/dc/elements/1.1/">'
        "<dc:title>设备手册</dc:title></metadata>"
        "<manifest>"
        '<item id="c1" href="ch1.xhtml" media-type="application/xhtml+xml"/>'
        '<item id="c2" href="ch2.xhtml" media-type="application/xhtml+xml"/>'
        "</manifest>"
        '<spine><itemref idref="c1"/><itemref idref="c2"/></spine>'
        "</package>"
    )
    chapter1 = (
        "<html><head><title>第一章</title></head><body>"
        "<h1>第一章 概述</h1><p>泵站巡检说明。</p>"
        "<table><tr><th>型号</th><th>压力</th></tr>"
        "<tr><td>E-201</td><td>0.8MPa</td></tr></table>"
        "</body></html>"
    )
    chapter2 = (
        "<html><head><title>第二章</title></head><body>"
        "<p>第二章正文：每季度盘点一次。</p>"
        "</body></html>"
    )
    _write_zip(
        path,
        {
            "META-INF/container.xml": container,
            "OEBPS/content.opf": opf,
            "OEBPS/ch1.xhtml": chapter1,
            "OEBPS/ch2.xhtml": chapter2,
        },
        mimetype="application/epub+zip",
    )


def test_epub_reads_spine_in_order(tmp_path):
    path = tmp_path / "handbook.epub"
    _write_epub(path)

    assert detect_extension(path) == ".epub"
    parsed = parse_file(path)
    assert parsed.meta["engine"] == "epub"
    assert parsed.meta["title"] == "设备手册"
    assert parsed.meta["chapters"] == 2

    text = "\n".join(section.text for section in parsed.sections if section.text)
    assert "# 设备手册" in text
    assert text.index("第一章 概述") < text.index("每季度盘点一次")
    assert "# 第二章" in text

    tables = [section.table for section in parsed.sections if section.table is not None]
    assert len(tables) == 1
    assert tables[0].headers == ["型号", "压力"]
    assert tables[0].rows == [["E-201", "0.8MPa"]]


def test_rtf_handles_unicode_codepage_and_skips_font_table(tmp_path):
    path = tmp_path / "note.rtf"
    path.write_text(
        r"{\rtf1\ansi\ansicpg936"
        r"{\fonttbl{\f0\fnil\fcharset134 SimSun;}}"
        r"\f0 \'b2\'e2\'ca\'d4\par"
        r"{\b \u25991?\u26723?}\par "
        r"Version 2.0}",
        encoding="latin-1",
    )

    parsed = parse_file(path)
    text = parsed.sections[0].text
    assert parsed.meta["engine"] == "rtf"
    assert "测试" in text
    assert "文档" in text
    assert "Version 2.0" in text
    assert "SimSun" not in text


def test_odt_keeps_headings_paragraphs_and_tables(tmp_path):
    content = (
        '<?xml version="1.0"?>'
        '<office:document-content '
        'xmlns:office="urn:oasis:names:tc:opendocument:xmlns:office:1.0" '
        'xmlns:text="urn:oasis:names:tc:opendocument:xmlns:text:1.0" '
        'xmlns:table="urn:oasis:names:tc:opendocument:xmlns:table:1.0" '
        'office:version="1.3">'
        "<office:body><office:text>"
        '<text:h text:outline-level="1">人员手册</text:h>'
        "<text:p>第一段说明。</text:p>"
        '<table:table table:name="台账">'
        "<table:table-row>"
        "<table:table-cell><text:p>型号</text:p></table:table-cell>"
        "<table:table-cell><text:p>库存</text:p></table:table-cell>"
        "</table:table-row>"
        "<table:table-row>"
        "<table:table-cell><text:p>E-201</text:p></table:table-cell>"
        "<table:table-cell><text:p>12</text:p></table:table-cell>"
        "</table:table-row>"
        "</table:table>"
        "</office:text></office:body></office:document-content>"
    )
    path = tmp_path / "manual.odt"
    _write_zip(
        path,
        {"content.xml": content},
        mimetype="application/vnd.oasis.opendocument.text",
    )

    assert detect_extension(path) == ".odt"
    parsed = parse_file(path)
    assert parsed.meta["engine"] == "odt"
    text = "\n".join(section.text for section in parsed.sections if section.text)
    assert "# 人员手册" in text
    assert "第一段说明。" in text
    table = next(section.table for section in parsed.sections if section.table is not None)
    assert table.title == "台账"
    assert table.headers == ["型号", "库存"]
    assert table.rows == [["E-201", "12"]]


def test_ods_and_odp_are_parsed(tmp_path):
    ods_content = (
        '<?xml version="1.0"?>'
        '<office:document-content '
        'xmlns:office="urn:oasis:names:tc:opendocument:xmlns:office:1.0" '
        'xmlns:text="urn:oasis:names:tc:opendocument:xmlns:text:1.0" '
        'xmlns:table="urn:oasis:names:tc:opendocument:xmlns:table:1.0">'
        "<office:body><office:spreadsheet>"
        '<table:table table:name="预算">'
        "<table:table-row>"
        "<table:table-cell><text:p>部门</text:p></table:table-cell>"
        "<table:table-cell><text:p>预算</text:p></table:table-cell>"
        "</table:table-row>"
        "<table:table-row>"
        "<table:table-cell><text:p>研发</text:p></table:table-cell>"
        "<table:table-cell><text:p>100</text:p></table:table-cell>"
        "</table:table-row>"
        "</table:table>"
        "</office:spreadsheet></office:body></office:document-content>"
    )
    ods_path = tmp_path / "budget.ods"
    _write_zip(
        ods_path,
        {"content.xml": ods_content},
        mimetype="application/vnd.oasis.opendocument.spreadsheet",
    )
    ods = parse_file(ods_path)
    table = ods.sections[0].table
    assert table is not None
    assert table.title == "工作表 预算"
    assert table.headers == ["部门", "预算"]
    assert table.rows == [["研发", "100"]]

    odp_content = (
        '<?xml version="1.0"?>'
        '<office:document-content '
        'xmlns:office="urn:oasis:names:tc:opendocument:xmlns:office:1.0" '
        'xmlns:draw="urn:oasis:names:tc:opendocument:xmlns:drawing:1.0" '
        'xmlns:text="urn:oasis:names:tc:opendocument:xmlns:text:1.0">'
        "<office:body><office:presentation>"
        '<draw:page draw:name="巡检">'
        "<draw:frame><draw:text-box><text:p>每日巡检一次</text:p></draw:text-box></draw:frame>"
        "</draw:page>"
        "</office:presentation></office:body></office:document-content>"
    )
    odp_path = tmp_path / "deck.odp"
    _write_zip(
        odp_path,
        {"content.xml": odp_content},
        mimetype="application/vnd.oasis.opendocument.presentation",
    )
    odp = parse_file(odp_path)
    assert odp.meta["engine"] == "odp"
    assert odp.meta["pages"] == 1
    text = "\n".join(section.text for section in odp.sections if section.text)
    assert "每日巡检一次" in text


# --------------------------------------------------------------------------- #
# json / notebooks / subtitles / csv
# --------------------------------------------------------------------------- #
def test_json_records_become_table_and_nested_values_flatten(tmp_path):
    records = [
        {"型号": "E-201", "参数": {"压力": "0.8MPa"}},
        {"型号": "E-202", "参数": {"压力": "1.2MPa"}, "备注": "备用"},
    ]
    path = tmp_path / "parts.json"
    path.write_text(json.dumps(records, ensure_ascii=False), encoding="utf-8")

    parsed = parse_file(path)
    table = parsed.sections[0].table
    assert table is not None
    assert table.headers == ["型号", "参数", "备注"]
    assert table.rows[0][0] == "E-201"
    assert '"压力":"0.8MPa"' in table.rows[0][1]
    assert table.rows[1] == ["E-202", '{"压力":"1.2MPa"}', "备用"]

    nested = tmp_path / "config.json"
    nested.write_text(
        json.dumps({"设备": {"型号": "E-201", "参数": {"压力": "0.8MPa"}}, "库存": [1, 2]}, ensure_ascii=False),
        encoding="utf-8",
    )
    text = "\n".join(
        section.text for section in parse_file(nested).sections if section.text
    )
    assert "设备.型号: E-201" in text
    assert "设备.参数.压力: 0.8MPa" in text
    assert "库存[0]: 1" in text


def test_json_scalar_root_has_no_empty_prefix(tmp_path):
    path = tmp_path / "value.json"
    path.write_text('"hello"', encoding="utf-8")

    parsed = parse_file(path)
    assert parsed.sections[0].text == "hello"


def test_jsonl_skips_bad_lines(tmp_path):
    path = tmp_path / "events.jsonl"
    path.write_text(
        '{"型号": "E-201", "库存": 12}\n'
        "not-json\n"
        '{"型号": "E-202", "库存": 4}\n',
        encoding="utf-8",
    )

    parsed = parse_file(path)
    assert parsed.meta["engine"] == "jsonl"
    assert parsed.meta["bad_lines"] == 1
    table = parsed.sections[0].table
    assert table is not None
    assert table.rows == [["E-201", "12"], ["E-202", "4"]]


def test_ipynb_keeps_markdown_code_and_output(tmp_path):
    notebook = {
        "nbformat": 4,
        "nbformat_minor": 5,
        "metadata": {},
        "cells": [
            {
                "cell_type": "markdown",
                "metadata": {},
                "source": [
                    "# 笔记\n",
                    "\n",
                    "| 型号 | 压力 |\n",
                    "| --- | --- |\n",
                    "| E-201 | 0.8MPa |\n",
                ],
            },
            {
                "cell_type": "code",
                "metadata": {},
                "source": ["# 注释\n", "print('hi')"],
                "outputs": [
                    {"output_type": "stream", "name": "stdout", "text": ["hi\n"]}
                ],
            },
        ],
    }
    path = tmp_path / "analysis.ipynb"
    path.write_text(json.dumps(notebook, ensure_ascii=False), encoding="utf-8")

    parsed = parse_file(path)
    assert parsed.meta["engine"] == "ipynb"
    text = "\n".join(section.text for section in parsed.sections if section.text)
    assert "# 笔记" in text
    assert "```python" in text
    assert "print('hi')" in text
    assert "输出：" in text and "hi" in text
    assert any(section.table is not None for section in parsed.sections)


def test_srt_and_vtt_drop_timestamps(tmp_path):
    srt = tmp_path / "talk.srt"
    srt.write_text(
        "1\n"
        "00:00:01,000 --> 00:00:03,000\n"
        "<i>大家好</i>\n\n"
        "2\n"
        "00:00:04,000 --> 00:00:06,000\n"
        "今天讲设备巡检\n",
        encoding="utf-8",
    )
    parsed = parse_file(srt)
    assert parsed.meta["engine"] == "srt"
    assert parsed.meta["cues"] == 2
    text = parsed.sections[0].text
    assert "大家好" in text and "今天讲设备巡检" in text
    assert "00:00" not in text and "<i>" not in text

    vtt = tmp_path / "talk.vtt"
    vtt.write_text(
        "WEBVTT\n\n"
        "cue-1\n"
        "00:00:01.000 --> 00:00:03.000\n"
        "第一句\n\n"
        "00:00:04.000 --> 00:00:06.000\n"
        "第二句\n",
        encoding="utf-8",
    )
    parsed_vtt = parse_file(vtt)
    assert parsed_vtt.meta["engine"] == "vtt"
    assert "第一句" in parsed_vtt.sections[0].text
    assert "第二句" in parsed_vtt.sections[0].text


def test_subtitle_chunks_keep_time_ranges_in_meta(tmp_path):
    srt = tmp_path / "talk.srt"
    first_text = "第一段内容" * 7 + "。"
    second_text = "第二段内容" * 7 + "。"
    srt.write_text(
        "1\n"
        "00:00:01,000 --> 00:00:03,000\n"
        f"{first_text}\n\n"
        "2\n"
        "00:00:04,000 --> 00:00:06,500\n"
        f"{second_text}\n",
        encoding="utf-8",
    )
    parsed = parse_file(srt)
    assert parsed.meta["start_time"] == "00:00:01.000"
    assert parsed.meta["end_time"] == "00:00:06.500"
    assert parsed.sections[0].meta["kind"] == "subtitle"

    chunks = chunk_sections(
        parsed.sections,
        child_tokens=48,
        parent_tokens=120,
        subtitle_child_tokens=48,
        subtitle_overlap_tokens=0,
    )
    children = [chunk for chunk in chunks if chunk.level == "child"]
    first = next(chunk for chunk in children if "第一段内容" in chunk.text and "第二段内容" not in chunk.text)
    second = next(chunk for chunk in children if "第二段内容" in chunk.text and "第一段内容" not in chunk.text)
    assert first.meta["start_time"] == "00:00:01.000"
    assert first.meta["end_time"] == "00:00:03.000"
    assert second.meta["start_time"] == "00:00:04.000"
    assert second.meta["end_time"] == "00:00:06.500"


def test_csv_sniffs_delimiter_and_tsv_uses_tabs(tmp_path):
    semicolon = tmp_path / "parts.csv"
    semicolon.write_text("型号;压力\nE-201;0.8MPa\n", encoding="utf-8")
    table = parse_file(semicolon).sections[0].table
    assert table is not None
    assert table.headers == ["型号", "压力"]
    assert table.rows == [["E-201", "0.8MPa"]]

    tsv = tmp_path / "parts.tsv"
    tsv.write_text("型号\t库存\nE-201\t12\n", encoding="utf-8")
    table = parse_file(tsv).sections[0].table
    assert table is not None
    assert table.headers == ["型号", "库存"]
    assert table.rows == [["E-201", "12"]]


# --------------------------------------------------------------------------- #
# improved office parsers
# --------------------------------------------------------------------------- #
def test_xlsx_merged_cells_are_filled_and_hidden_sheets_skipped(tmp_path):
    workbook = Workbook()
    sheet = workbook.active
    sheet.title = "人员"
    sheet.append(["部门", "人数"])
    sheet["A2"] = "研发"
    sheet["B2"] = 10
    sheet.merge_cells("A2:A3")
    sheet["B3"] = 5
    sheet.append([])
    sheet["A4"] = "销售"
    sheet["B4"] = 3

    hidden = workbook.create_sheet("隐藏")
    hidden.append(["机密", "数值"])
    hidden.append(["x", "1"])
    hidden.sheet_state = "hidden"

    path = tmp_path / "staff.xlsx"
    workbook.save(path)

    parsed = parse_file(path)
    tables = [section.table for section in parsed.sections if section.table is not None]
    assert len(tables) == 1
    table = tables[0]
    assert table.title == "工作表 人员"
    assert ["研发", "10"] in table.rows
    assert ["研发", "5"] in table.rows
    assert ["销售", "3"] in table.rows


def test_docx_outline_level_and_hyperlink_text(tmp_path):
    document = docx.Document()
    heading = document.add_paragraph("二级标题")
    from docx.oxml import OxmlElement
    from docx.oxml.ns import qn

    p_pr = heading._p.get_or_add_pPr()
    outline = OxmlElement("w:outlineLvl")
    outline.set(qn("w:val"), "1")
    p_pr.append(outline)

    paragraph = document.add_paragraph("参考")
    hyperlink = OxmlElement("w:hyperlink")
    run = OxmlElement("w:r")
    text = OxmlElement("w:t")
    text.text = "设备手册"
    run.append(text)
    hyperlink.append(run)
    paragraph._p.append(hyperlink)

    path = tmp_path / "notes.docx"
    document.save(path)
    parsed = parse_file(path)
    body = "\n".join(section.text for section in parsed.sections if section.text)
    assert "## 二级标题" in body
    assert "参考设备手册" in body


def test_pptx_reads_text_inside_grouped_shapes(tmp_path):
    presentation = Presentation()
    slide = presentation.slides.add_slide(presentation.slide_layouts[6])
    group = slide.shapes.add_group_shape()
    box = group.shapes.add_textbox(Inches(1), Inches(1), Inches(4), Inches(1))
    box.text_frame.text = "分组里的文字"
    path = tmp_path / "grouped.pptx"
    presentation.save(path)

    parsed = parse_file(path)
    text = "\n".join(section.text for section in parsed.sections if section.text)
    assert "分组里的文字" in text


# --------------------------------------------------------------------------- #
# upload sniffing / health / image
# --------------------------------------------------------------------------- #
def test_upload_sniffs_content_instead_of_extension(client, kb, tmp_path):
    from reportlab.pdfgen import canvas

    pdf_path = tmp_path / "handbook.pdf"
    pdf = canvas.Canvas(str(pdf_path))
    pdf.drawString(72, 720, "Disguised PDF handbook")
    pdf.save()

    response = client.post(
        f"/v1/knowledge-bases/{kb['id']}/documents",
        files=[("files", ("handbook.txt", pdf_path.read_bytes(), "text/plain"))],
    )
    assert response.status_code == 202, response.text
    payload = response.json()
    assert payload["accepted"][0]["ext"] == ".pdf"
    document = client.get(f"/v1/documents/{payload['accepted'][0]['id']}").json()
    assert document["status"] == "ready"
    chunks = client.get(f"/v1/documents/{document['id']}/chunks").json()["items"]
    assert "Disguised PDF handbook" in "\n".join(item["text"] for item in chunks)

    bad = client.post(
        f"/v1/knowledge-bases/{kb['id']}/documents",
        files=[("files", ("tool.exe", b"MZ\x90\x00not a document", "application/octet-stream"))],
    )
    assert bad.status_code == 202
    assert bad.json()["accepted"] == []
    assert "不支持" in bad.json()["rejected"][0]["reason"]


def test_health_lists_formats_and_ocr(client):
    health = client.get("/v1/health").json()
    extensions = {
        extension
        for item in health["formats"]
        for extension in item["extensions"]
    }
    assert {".pdf", ".docx", ".epub", ".odt", ".json", ".ipynb", ".srt", ".png"} <= extensions
    assert "available" in health["ocr"]


def test_generic_suffix_and_extensionless_files_are_sniffed(tmp_path):
    html_path = tmp_path / "page.txt"
    html_path.write_text(
        "<html><body><h2>巡检</h2><p>每日一次</p></body></html>",
        encoding="utf-8",
    )
    assert detect_extension(html_path) == ".html"
    parsed = parse_file(html_path)
    assert parsed.meta["engine"] == "html"
    assert "# 巡检" in "\n".join(section.text for section in parsed.sections if section.text)

    json_path = tmp_path / "settings"
    json_path.write_text('{"设备": {"型号": "E-201"}}', encoding="utf-8")
    assert detect_extension(json_path) == ".json"
    parsed = parse_file(json_path)
    assert parsed.meta["engine"] == "json"
    assert "设备.型号: E-201" in parsed.sections[0].text

    srt_path = tmp_path / "transcript.noext"
    srt_path.write_text(
        "1\n00:00:01,000 --> 00:00:02,000\n你好\n",
        encoding="utf-8",
    )
    assert detect_extension(srt_path) == ".srt"
    assert parse_file(srt_path).meta["engine"] == "srt"


def test_image_without_ocr_reports_install_hint(tmp_path, monkeypatch):
    from PIL import Image

    from lamplume.services import ocr

    path = tmp_path / "scan.png"
    Image.new("RGB", (32, 32), "white").save(path)
    monkeypatch.setattr(
        ocr, "ocr_status", lambda: {"available": False, "engine": "", "hint": "未安装 OCR 引擎"}
    )
    with pytest.raises(ParseError, match="OCR"):
        parse_file(path)


def test_scanned_pdf_uses_ocr_when_engine_is_available(tmp_path, monkeypatch):
    from PIL import Image, ImageDraw

    image = Image.new("RGB", (400, 300), "white")
    ImageDraw.Draw(image).text((20, 20), "SCANNED", fill="black")
    path = tmp_path / "scan.pdf"
    image.save(path, "PDF", resolution=100)

    monkeypatch.setattr("lamplume.services.parsing.ocr_available", lambda: True)
    monkeypatch.setattr(
        "lamplume.services.parsing.ocr_status",
        lambda: {"available": True, "engine": "fake", "hint": ""},
    )
    monkeypatch.setattr(
        "lamplume.services.parsing.ocr_image",
        lambda image, lang="": "OCR 识别出的正文",
    )

    parsed = parse_file(path)
    assert parsed.meta["engine"] == "pdfplumber"
    assert parsed.meta["ocr_pages"] == 1
    text = "\n".join(section.text for section in parsed.sections if section.text)
    assert "OCR 识别出的正文" in text


def _write_mixed_pdf(path, *, full_page_image: bool = False):
    from PIL import Image
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.utils import ImageReader
    from reportlab.pdfgen import canvas

    image_path = path.with_suffix(".png")
    Image.new("RGB", (600, 240), "white").save(image_path)
    pdf = canvas.Canvas(str(path), pagesize=A4)
    pdf.setFont("Helvetica", 14)
    if full_page_image:
        pdf.drawImage(ImageReader(str(image_path)), 0, 0, width=A4[0], height=A4[1])
        pdf.drawString(60, 760, "PAGE TEXT LAYER")
    else:
        pdf.drawString(60, 780, "TOP BEFORE IMAGE")
        pdf.drawImage(ImageReader(str(image_path)), 60, 420, width=460, height=184)
        pdf.drawString(60, 340, "BOTTOM AFTER IMAGE")
    pdf.showPage()
    pdf.save()


def test_mixed_pdf_ocrs_embedded_image_in_reading_order(tmp_path, monkeypatch):
    from lamplume.services.ingestion import _quality_report

    path = tmp_path / "mixed.pdf"
    _write_mixed_pdf(path)
    calls: list[tuple[int, int]] = []

    def fake_ocr(image, lang=""):
        calls.append(image.size)
        return "# 截图标题\n截图正文内容。"

    monkeypatch.setattr("lamplume.services.parsing.ocr_available", lambda: True)
    monkeypatch.setattr(
        "lamplume.services.parsing.ocr_status",
        lambda: {"available": True, "engine": "fake", "hint": ""},
    )
    monkeypatch.setattr("lamplume.services.parsing.ocr_image", fake_ocr)

    parsed = parse_file(path)
    text = "\n".join(section.text for section in parsed.sections if section.text)
    assert parsed.meta["ocr_pages"] == 0
    assert parsed.meta["ocr_images"] == 1
    assert parsed.meta["images_without_ocr"] == 0
    assert calls
    assert text.index("TOP BEFORE IMAGE") < text.index("截图标题") < text.index("BOTTOM AFTER IMAGE")
    assert any(block.type == "heading" and block.text == "截图标题" for block in parsed.blocks)

    quality = _quality_report(parsed, [])
    assert quality["ocr_images"] == 1
    assert any("1 张嵌入图片通过 OCR 识别" in item for item in quality["warnings"])


def test_mixed_pdf_full_page_image_with_text_layer_is_not_ocr_duplicated(tmp_path, monkeypatch):
    path = tmp_path / "full-page.pdf"
    _write_mixed_pdf(path, full_page_image=True)
    calls: list[tuple[int, int]] = []

    def fake_ocr(image, lang=""):
        calls.append(image.size)
        return "重复的文本层内容"

    monkeypatch.setattr("lamplume.services.parsing.ocr_available", lambda: True)
    monkeypatch.setattr(
        "lamplume.services.parsing.ocr_status",
        lambda: {"available": True, "engine": "fake", "hint": ""},
    )
    monkeypatch.setattr("lamplume.services.parsing.ocr_image", fake_ocr)

    parsed = parse_file(path)
    assert calls == []
    assert parsed.meta["ocr_images"] == 0
    assert "PAGE TEXT LAYER" in parsed.sections[0].text


def test_mixed_pdf_without_ocr_reports_image_warning(tmp_path, monkeypatch):
    from lamplume.services.ingestion import _quality_report

    path = tmp_path / "mixed-no-ocr.pdf"
    _write_mixed_pdf(path)
    monkeypatch.setattr("lamplume.services.parsing.ocr_available", lambda: False)
    monkeypatch.setattr(
        "lamplume.services.parsing.ocr_status",
        lambda: {"available": False, "engine": "", "hint": "未安装 OCR 引擎"},
    )

    parsed = parse_file(path)
    assert parsed.meta["ocr_images"] == 0
    assert parsed.meta["images_without_ocr"] == 1
    quality = _quality_report(parsed, [])
    assert any("1 张嵌入图片未识别文字" in item for item in quality["warnings"])


def test_pdf_text_layer_preserves_hyperlinks(tmp_path):
    from reportlab.pdfgen import canvas

    path = tmp_path / "links.pdf"
    pdf = canvas.Canvas(str(path))
    pdf.setFont("Helvetica", 14)
    pdf.drawString(72, 720, "See TensorFlow docs here")
    pdf.linkURL("https://www.tensorflow.org/", (100, 714, 190, 734))
    pdf.drawString(72, 690, "And PaddleOCR again PaddleOCR")
    pdf.linkURL("https://github.com/PaddlePaddle/PaddleOCR", (100, 684, 177, 704))
    pdf.linkURL("https://paddlepaddle.org.cn/", (216, 684, 294, 704))
    pdf.showPage()
    pdf.save()

    parsed = parse_file(path)
    text = "\n".join(section.text for section in parsed.sections if section.text)
    assert "[TensorFlow](https://www.tensorflow.org/)" in text
    assert "[PaddleOCR](https://github.com/PaddlePaddle/PaddleOCR)" in text
    assert "[PaddleOCR](https://paddlepaddle.org.cn/)" in text
    chunks = chunk_sections(parsed.sections, child_tokens=320, parent_tokens=1400)
    chunk_text = "\n".join(chunk.text for chunk in chunks)
    assert "[TensorFlow](https://www.tensorflow.org/)" in chunk_text


def test_pdf_merges_split_adjacent_links_with_same_uri(tmp_path):
    from reportlab.pdfbase import pdfmetrics
    from reportlab.pdfbase.cidfonts import UnicodeCIDFont
    from reportlab.pdfgen import canvas

    pdfmetrics.registerFont(UnicodeCIDFont("STSong-Light"))
    path = tmp_path / "split-link.pdf"
    pdf = canvas.Canvas(str(path))
    pdf.setFont("STSong-Light", 12)
    text = "Chendra Suryanto 发表："
    x, y, size = 72, 720, 12
    pdf.drawString(x, y, text)
    first_width = pdfmetrics.stringWidth("Chendra", "STSong-Light", size)
    second_start = x + pdfmetrics.stringWidth("Chendra ", "STSong-Light", size)
    second_width = pdfmetrics.stringWidth("Suryanto", "STSong-Light", size)
    pdf.linkURL("https://example.com/u", (x, y - 3, x + first_width, y + size))
    pdf.linkURL(
        "https://example.com/u",
        (second_start, y - 3, second_start + second_width, y + size),
    )
    pdf.showPage()
    pdf.save()

    parsed = parse_file(path)
    body = "\n".join(section.text for section in parsed.sections if section.text)
    assert "[Chendra Suryanto](https://example.com/u) 发表：" in body
    assert "](https://example.com/u) [Suryanto]" not in body


def test_pdf_comment_blocks_keep_author_and_body_together(tmp_path):
    from reportlab.pdfbase import pdfmetrics
    from reportlab.pdfbase.cidfonts import UnicodeCIDFont
    from reportlab.pdfgen import canvas

    pdfmetrics.registerFont(UnicodeCIDFont("STSong-Light"))
    path = tmp_path / "comments.pdf"
    pdf = canvas.Canvas(str(path))
    pdf.setFont("Helvetica-Bold", 20)
    pdf.drawString(72, 760, "Guide")
    pdf.setFont("STSong-Light", 14)
    pdf.drawString(72, 735, "9 评论")
    pdf.setFont("STSong-Light", 12)
    pdf.drawString(72, 700, "Koutaroh Maki 发表：")
    pdf.setFont("STSong-Light", 10)
    pdf.drawString(72, 684, "2月 19, 2019")
    pdf.setFont("STSong-Light", 9)
    pdf.drawString(72, 660, "sizeof(this_process_path) might cause buffer overrun.")
    pdf.setFont("STSong-Light", 12)
    pdf.drawString(72, 620, "Russell S Gantman 发表：")
    pdf.setFont("STSong-Light", 10)
    pdf.drawString(72, 604, "2月 19, 2019")
    pdf.setFont("STSong-Light", 9)
    pdf.drawString(72, 580, "I will look into using that and let you know.")
    pdf.showPage()
    pdf.save()

    parsed = parse_file(path)
    body = "\n".join(section.text for section in parsed.sections if section.text)
    assert "### Koutaroh Maki · 2月 19, 2019" in body
    assert "### Russell S Gantman · 2月 19, 2019" in body
    assert "发表：" not in body

    chunks = chunk_sections(parsed.sections, child_tokens=320, parent_tokens=1400)
    children = [chunk for chunk in chunks if chunk.level == "child"]
    for author, content in [
        ("Koutaroh Maki", "buffer overrun"),
        ("Russell S Gantman", "look into using that"),
    ]:
        matched = [child for child in children if content in child.text]
        assert matched
        assert any(author in child.text for child in matched)
        assert all("2月 19, 2019" in child.text for child in matched)


def test_pdf_layout_rebuilds_headings_code_and_paragraphs(tmp_path):
    from reportlab.pdfgen import canvas

    path = tmp_path / "layout.pdf"
    pdf = canvas.Canvas(str(path))
    pdf.setFont("Helvetica-Bold", 20)
    pdf.drawString(72, 760, "Guide")
    pdf.setFont("Helvetica-Bold", 10)
    pdf.drawString(72, 735, "Introduction")
    pdf.setFont("Helvetica", 10)
    pdf.drawString(72, 715, "First body line that should")
    pdf.drawString(72, 703, "continue on one paragraph.")
    pdf.setFont("Courier", 8)
    pdf.drawString(72, 680, "int main() {")
    pdf.drawString(72, 668, "  return 0;")
    pdf.drawString(72, 656, "}")
    pdf.setFont("Helvetica-Bold", 16)
    pdf.drawString(72, 630, "Guidelines")
    pdf.showPage()
    pdf.save()

    parsed = parse_file(path)
    text = "\n".join(section.text for section in parsed.sections if section.text)

    assert text.startswith("# Guide")
    assert "## Introduction" in text
    assert "## Guidelines" in text
    assert "First body line that should continue on one paragraph." in text
    assert "```" in text
    assert "int main() {" in text
    assert "int main() {  return 0; }" not in text


def test_pdf_wrapped_title_merges_and_keeps_metadata_rows(tmp_path):
    from reportlab.pdfbase import pdfmetrics
    from reportlab.pdfbase.cidfonts import UnicodeCIDFont
    from reportlab.pdfgen import canvas

    pdfmetrics.registerFont(UnicodeCIDFont("STSong-Light"))
    path = tmp_path / "report.pdf"
    pdf = canvas.Canvas(str(path))
    pdf.setFont("STSong-Light", 22)
    pdf.drawString(72, 760, "企业内部资料：2024年度财务报告（精简")
    pdf.drawString(72, 730, "版）")
    pdf.setFont("STSong-Light", 10)
    y = 690
    for line in [
        "文档编号：FIN-AR-2024-001",
        "密级：内部公开（Internal Use Only）",
        "编制部门：财务部",
        "编制日期：2025年1月20日",
        "适用范围：公司全体正式员工（用于内部经营分析与管理决策参考）",
    ]:
        pdf.drawString(84, y, line)
        y -= 18
    pdf.setFont("STSong-Light", 17)
    pdf.drawString(72, y - 30, "一、公司概况与报告范围")
    pdf.setFont("STSong-Light", 10)
    pdf.drawString(72, y - 60, "本报告涵盖公司及其下属3家全资子公司2024年度经营与财务状况。")
    pdf.showPage()
    pdf.save()

    parsed = parse_file(path)
    text = "\n".join(section.text for section in parsed.sections if section.text)

    assert "# 企业内部资料：2024年度财务报告（精简版）" in text
    assert "# 版）" not in text
    assert "文档编号：FIN-AR-2024-001\n密级：" in text

    chunks = chunk_sections(parsed.sections, child_tokens=320, parent_tokens=1400)
    children = [chunk for chunk in chunks if chunk.level == "child"]
    assert children[0].meta["heading"] == "企业内部资料：2024年度财务报告（精简版）"
    assert "文档编号：FIN-AR-2024-001" in children[0].text
    assert "一、公司概况与报告范围" not in children[0].text


def test_pdf_links_escape_markdown_special_characters(tmp_path):
    from reportlab.pdfbase import pdfmetrics
    from reportlab.pdfgen import canvas

    from lamplume.services.text import snippet

    path = tmp_path / "links-special.pdf"
    pdf = canvas.Canvas(str(path))
    size = 14
    pdf.setFont("Helvetica", size)
    x = 72

    y = 720
    pdf.drawString(x, y, "See Python docs")
    start = x + pdfmetrics.stringWidth("See ", "Helvetica", size)
    end = start + pdfmetrics.stringWidth("Python", "Helvetica", size)
    pdf.linkURL(
        "https://en.wikipedia.org/wiki/Python_(programming_language)",
        (start, y - 4, end, y + size),
    )

    y = 690
    pdf.drawString(x, y, "Array[0] value")
    end = x + pdfmetrics.stringWidth("Array[0]", "Helvetica", size)
    pdf.linkURL("https://example.com/a?x=1", (x, y - 4, end, y + size))
    pdf.showPage()
    pdf.save()

    parsed = parse_file(path)
    text = "\n".join(section.text for section in parsed.sections if section.text)
    python_link = "[Python](https://en.wikipedia.org/wiki/Python_%28programming_language%29)"
    array_link = "[Array\\[0\\]](https://example.com/a?x=1)"
    assert python_link in text
    assert array_link in text

    preview = snippet(text)
    assert "Python" in preview and ")" not in preview
    assert "Array[0]" in preview
    assert "https://" not in preview

    chunks = chunk_sections(parsed.sections, child_tokens=320, parent_tokens=1400)
    chunk_text = "\n".join(chunk.text for chunk in chunks)
    assert python_link in chunk_text
    assert array_link in chunk_text


# --------------------------------------------------------------------------- #
# OCR reflow and chunking
# --------------------------------------------------------------------------- #
OCR_LINES = [
    ("轻量是什么意思", (30, 30, 180, 55)),
    (
        "PP-OCR 设计时就做了大量瘦身：选用轻量骨干（LCNet 等）、知识蒸馏、裁剪、量化，"
        "把检测 + 识别模型压到很小，早期版本甚至",
        (30, 70, 1100, 95),
    ),
    (
        "只有几 MB，在普通 CPU、手机、嵌入式板上也能跑，不需要强 GPU。"
        "它也有 server 大精度版本，我们说的“轻量两阶段”一般指",
        (30, 100, 1100, 125),
    ),
    ("mobile /tiny/small 这类小模型分支。", (30, 130, 500, 155)),
    ("PP-OCR vs RapidOCR", (30, 175, 300, 200)),
    (
        "• PP-OCR：是百度飞桨给出的这套“轻量两阶段”模型体系（检测模型 + 识别模型 + 配套策略），"
        "原生一般是 Paddle 权重，也可以",
        (30, 215, 1100, 240),
    ),
    ("导出 ONNX。", (30, 245, 160, 270)),
    (
        "• RapidOCR：是部署 SDK / 推理封装，默认加载 PP-OCR 导出的 ONNX 模型，"
        "换推理后端（ONNX Runtime、OpenVINO",
        (30, 285, 1100, 310),
    ),
    (
        "等）、简化依赖，方便别的语言和项目直接调用，不自己重新训练一套 OCR 模型。",
        (30, 315, 1100, 340),
    ),
    ("简单对比理解", (30, 365, 200, 390)),
    (
        "• 轻量两阶段：适合大批量、截图、证件、小票，追求速度 + 中文性价比;",
        (30, 405, 1100, 430),
    ),
]


def test_ocr_lines_reflow_paragraphs_and_headings():
    from lamplume.services.pdf_text import reflow_ocr_lines

    text = reflow_ocr_lines(OCR_LINES)
    lines = text.split("\n")
    assert lines[0] == "# 轻量是什么意思"
    assert lines[1].startswith("PP-OCR 设计时就做了大量瘦身")
    assert "早期版本甚至只有几 MB" in lines[1]
    assert "这类小模型分支。" in lines[1]
    assert "# PP-OCR vs RapidOCR" in lines
    assert "• PP-OCR：" in text
    assert "也可以导出 ONNX。" in text
    assert "# 简单对比理解" in lines
    assert "OpenVINO 等）、简化依赖" in text


def test_ocr_reflow_handles_blank_lines_with_boxes():
    from lamplume.services.pdf_text import reflow_ocr_lines

    lines = [
        ("第一段文字", (10, 10, 200, 30)),
        ("", None),
        ("第二段文字", (10, 100, 200, 120)),
    ]
    text = reflow_ocr_lines(lines)
    assert "第一段文字" in text
    assert "第二段文字" in text


def test_ocr_reflow_text_without_boxes():
    from lamplume.services.pdf_text import reflow_ocr_text

    raw = (
        "轻量是什么意思\n"
        "PP-OCR 设计时就做了大量瘦身：把检测与识别模型压到很小，\n"
        "普通 CPU 和嵌入式设备也能运行。\n"
        "• 优点：速度快、依赖少，\n"
        "适合批量处理。\n"
    )
    lines = reflow_ocr_text(raw).split("\n")
    assert lines[0] == "# 轻量是什么意思"
    assert lines[1] == "PP-OCR 设计时就做了大量瘦身：把检测与识别模型压到很小，普通 CPU 和嵌入式设备也能运行。"
    assert lines[2] == "• 优点：速度快、依赖少，适合批量处理。"


def test_ocr_reflow_ignores_side_badges_as_headings():
    from lamplume.services.pdf_text import reflow_ocr_lines

    lines = [
        ("轻量是什么意思", (12, 20, 171, 46)),
        ("正文第一行说明了主要思路，", (12, 77, 1185, 100)),
        ("正文第二行给出结论。", (12, 112, 343, 135)),
        ("arXiv", (338, 112, 394, 131)),
        ("PP-OCR vs RapidOCR", (13, 160, 254, 186)),
        ("正文第三段内容。", (12, 200, 500, 223)),
    ]
    text = reflow_ocr_lines(lines)
    assert text.split("\n")[0] == "# 轻量是什么意思"
    assert "# arXiv" not in text
    assert "arXiv" not in text
    assert "正文第二行给出结论。" in text
    assert "# PP-OCR vs RapidOCR" in text.split("\n")


def test_ocr_long_screenshot_is_tiled(tmp_path, monkeypatch):
    from PIL import Image

    from lamplume.services import ocr

    image = Image.new("RGB", (200, 5000), "white")
    calls: list[tuple[int, int]] = []

    def fake_rapidocr(tile):
        calls.append(tile.size)
        return [("每块中的文字", (5, 10, 150, 40))]

    monkeypatch.setattr(ocr, "_rapidocr", fake_rapidocr)
    lines = ocr._rapidocr_lines(image)
    assert len(calls) > 1
    assert all(height <= 640 for _, height in calls)
    assert all(width <= 640 for width, _ in calls)
    assert len(lines) == len(calls)


def test_ocr_long_screenshot_drops_partial_edge_lines(monkeypatch):
    from PIL import Image

    from lamplume.services import ocr

    image = Image.new("RGB", (200, 5000), "white")

    def fake_top_edge(tile):
        return [("被裁断的行", (5, 0, 150, 30))]

    monkeypatch.setattr(ocr, "_rapidocr", fake_top_edge)
    lines = ocr._rapidocr_tiled(image)
    assert len(lines) == 1  # only the first tile owns the top edge


def test_ocr_tile_helpers_merge_overlaps():
    from lamplume.services.ocr import _dedupe_ocr_lines, _tile_ranges

    assert _tile_ranges(5000, 1600, 200) == [
        (0, 1600),
        (1400, 3000),
        (2800, 4400),
        (4200, 5000),
    ]
    lines = [
        ("第一行文字", (10, 100, 300, 130)),
        ("第二行文字", (10, 135, 300, 165)),
        ("第一行文字", (10, 101, 300, 131)),
        ("第二行文", (10, 136, 300, 164)),
    ]
    merged = _dedupe_ocr_lines(lines)
    assert [text for text, _ in merged] == ["第一行文字", "第二行文字"]


def test_ocr_reflow_strips_source_badges_and_keeps_bullets():
    from lamplume.services.pdf_text import reflow_ocr_lines

    lines = [
        ("轻量是什么意思", (331, 279, 568, 321)),
        ("小模型分支。arxiv", (331, 472, 903, 507)),
        ("PP-OCR vs RapidOCR", (331, 551, 693, 592)),
        ("·PP-OCR：也可以导出ONNX。", (334, 631, 2088, 664)),
        ("PaddleOCR", (568, 678, 669, 709)),
        ("·RapidOCR：是部署 SDK / 推理封装，OpenVINO", (338, 735, 2008, 770)),
        ("等）、简化依赖。", (366, 777, 1457, 818)),
        ("rapidai.gi...", (1459, 783, 1565, 813)),
    ]
    text = reflow_ocr_lines(lines)
    assert "arxiv" not in text
    assert "PaddleOCR" not in text
    assert "rapidai" not in text
    assert "·RapidOCR：是部署 SDK" in text
    assert "OpenVINO 等）、简化依赖。" in text


def test_default_ocr_resolution_is_300(monkeypatch):
    from lamplume.config import get_settings

    monkeypatch.delenv("LAMPLUME_OCR_RESOLUTION", raising=False)
    get_settings.cache_clear()
    try:
        assert get_settings().ocr_resolution == 300
    finally:
        get_settings.cache_clear()


def test_ocr_chunks_do_not_break_on_wrapped_lines():
    from lamplume.services.document import Section
    from lamplume.services.pdf_text import reflow_ocr_lines

    text = reflow_ocr_lines(OCR_LINES)
    chunks = chunk_sections([Section(text=text)], child_tokens=120, parent_tokens=500)
    children = [chunk for chunk in chunks if chunk.level == "child"]
    assert children
    for chunk in children:
        assert "\n只有几 MB" not in chunk.text
        assert "\n导出 ONNX。" not in chunk.text
        assert chunk.text.startswith("[")
    combined = "\n".join(chunk.text for chunk in children)
    assert "早期版本甚至只有几 MB" in combined
    assert "也可以导出 ONNX。" in combined


def test_image_ocr_parses_headings_and_paragraphs(tmp_path, monkeypatch):
    from PIL import Image

    from lamplume.services import ocr
    from lamplume.services.document import Section
    from lamplume.services.pdf_text import reflow_ocr_lines

    path = tmp_path / "page.png"
    Image.new("RGB", (32, 32), "white").save(path)
    monkeypatch.setattr(
        ocr, "ocr_status", lambda: {"available": True, "engine": "rapidocr", "hint": ""}
    )
    monkeypatch.setattr(ocr, "_rapidocr", lambda image: OCR_LINES)
    parsed = ocr.parse_image(path)
    assert parsed.meta["engine"] == "image-ocr"
    assert parsed.meta["ocr_engine"] == "rapidocr"
    text = parsed.sections[0].text
    assert text.startswith("# 轻量是什么意思")
    assert "早期版本甚至只有几 MB" in text
    assert "# PP-OCR vs RapidOCR" in text
    assert any(block.type == "heading" for block in parsed.blocks)
    chunks = chunk_sections([Section(text=reflow_ocr_lines(OCR_LINES))], child_tokens=120)
    assert all(chunk.text.startswith("[") for chunk in chunks if chunk.level == "child")
