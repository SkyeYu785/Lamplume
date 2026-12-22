from __future__ import annotations

import json
import zipfile
from pathlib import Path

import docx
from openpyxl import Workbook
from pptx import Presentation
from pptx.util import Inches

from lamplume.services.chunking import chunk_sections
from lamplume.services.parsing import detect_extension, parse_file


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
    assert "巡检周期为每周一次。" in text
    assert "https://example.com" not in text
    assert parsed.meta["format"] == "markdown"
    assert parsed.meta["front_matter"] == ["tags", "title"]

    tables = [section.table for section in parsed.sections if section.table is not None]
    assert len(tables) == 1
    assert tables[0].headers == ["型号", "压力", "库存"]
    assert tables[0].rows[0] == ["E-201", "0.8MPa", "12"]

    chunks = chunk_sections(parsed.sections, child_tokens=80, parent_tokens=300)
    child_text = "\n".join(chunk.text for chunk in chunks if chunk.level == "child")
    assert "型号: E-201；压力: 0.8MPa；库存: 12" in child_text


def test_markdown_horizontal_rules_are_not_front_matter(tmp_path):
    path = tmp_path / "rules.md"
    path.write_text("---\n正文内容不能丢。\n---\n\n# 标题\n\n结尾。\n", encoding="utf-8")

    parsed = parse_file(path)
    text = "\n".join(section.text for section in parsed.sections if section.text)
    assert "正文内容不能丢。" in text
    assert "# 标题" in text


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
