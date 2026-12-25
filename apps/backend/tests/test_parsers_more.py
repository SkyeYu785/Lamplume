from __future__ import annotations

from pathlib import Path

from openpyxl import Workbook
from pptx import Presentation
from pptx.util import Inches

from lamplume.services.parsing import (
    SUPPORTED_EXTENSIONS,
    detect_extension,
    is_table_continuation,
    parse_file,
)


def _write_pptx(path: Path) -> None:
    presentation = Presentation()
    slide = presentation.slides.add_slide(presentation.slide_layouts[1])
    slide.shapes.title.text = "设备巡检规范"
    body = slide.placeholders[1].text_frame
    body.text = "每日巡检一次"
    paragraph = body.add_paragraph()
    paragraph.text = "记录轴承温度"
    paragraph.level = 1

    table = slide.shapes.add_table(3, 2, Inches(1), Inches(4), Inches(4), Inches(1.5)).table
    values = [["型号", "温度上限"], ["E-201", "75℃"], ["GA-75", "95℃"]]
    for row, cells in enumerate(values):
        for column, value in enumerate(cells):
            table.cell(row, column).text = value

    slide.notes_slide.notes_text_frame.text = "巡检结果录入设备系统"
    presentation.save(path)


def test_pptx_is_parsed_with_slides_tables_and_notes(tmp_path):
    path = tmp_path / "deck.pptx"
    _write_pptx(path)

    parsed = parse_file(path)
    assert parsed.meta["engine"] == "pptx"
    assert parsed.meta["pages"] == 1

    text = "\n".join(section.text for section in parsed.sections if section.text)
    assert "设备巡检规范" in text
    assert "每日巡检一次" in text
    assert "备注：巡检结果录入设备系统" in text

    tables = [section.table for section in parsed.sections if section.table is not None]
    assert len(tables) == 1
    assert tables[0].headers == ["型号", "温度上限"]
    assert tables[0].rows == [["E-201", "75℃"], ["GA-75", "95℃"]]


def _add_pptx_textbox(slide, text, left, top, width, height):
    box = slide.shapes.add_textbox(left, top, width, height)
    box.text_frame.text = text
    return box


def test_pptx_reads_visual_order_and_merges_toc_rows(tmp_path):
    presentation = Presentation()
    slide = presentation.slides.add_slide(presentation.slide_layouts[6])
    # Insert in scrambled z-order: the parser must sort by slide position.
    _add_pptx_textbox(slide, "标准化对象", Inches(1.9), Inches(2), Inches(4), Inches(0.4))
    _add_pptx_textbox(slide, "可行性", Inches(1.9), Inches(2.7), Inches(4), Inches(0.4))
    _add_pptx_textbox(slide, "01.", Inches(1), Inches(2), Inches(0.8), Inches(0.4))
    _add_pptx_textbox(slide, "02.", Inches(1), Inches(2.7), Inches(0.8), Inches(0.4))
    _add_pptx_textbox(slide, "目录", Inches(8), Inches(0.4), Inches(2), Inches(0.5))
    path = tmp_path / "toc.pptx"
    presentation.save(path)

    parsed = parse_file(path)
    text = "\n".join(section.text for section in parsed.sections if section.text)
    lines = [line for line in text.splitlines() if line.strip()]
    assert lines[0] == "# 目录"
    assert "01. 标准化对象" in lines
    assert "02. 可行性" in lines
    assert lines.index("01. 标准化对象") < lines.index("02. 可行性")
    assert "01.\n标准化对象" not in text


def test_pptx_orders_tables_by_position_and_drops_duplicate_title_and_footer(tmp_path):
    presentation = Presentation()
    slide = presentation.slides.add_slide(presentation.slide_layouts[6])
    table = slide.shapes.add_table(2, 2, Inches(0.5), Inches(2.3), Inches(8), Inches(1)).table
    values = [["编号", "说明"], ["E-201", "设备巡检"]]
    for row, cells in enumerate(values):
        for column, value in enumerate(cells):
            table.cell(row, column).text = value
    # Scrambled insertion order, including a misplaced footer and a duplicated
    # title line inside a content box.
    _add_pptx_textbox(slide, "结论：符合要求", Inches(0.5), Inches(5.5), Inches(8), Inches(0.4))
    _add_pptx_textbox(slide, "总体情况\n国内现有标准未覆盖该接口。", Inches(0.5), Inches(1.5), Inches(8), Inches(0.6))
    _add_pptx_textbox(slide, "国内标准现状", Inches(0.3), Inches(1), Inches(4), Inches(0.4))
    _add_pptx_textbox(slide, "页脚单位", Inches(3), Inches(7.05), Inches(4), Inches(0.3))
    _add_pptx_textbox(slide, "总体情况", Inches(3), Inches(0.3), Inches(6), Inches(0.5))
    path = tmp_path / "ordered.pptx"
    presentation.save(path)

    parsed = parse_file(path)
    texts = [section.text for section in parsed.sections if section.text]
    tables = [section.table for section in parsed.sections if section.table is not None]

    assert texts[0].startswith("# 总体情况")
    assert texts[0].count("总体情况") == 1
    assert texts[0].index("国内标准现状") < texts[0].index("国内现有标准")
    assert texts[-1] == "结论：符合要求"
    assert "页脚单位" not in "\n".join(texts)
    assert len(tables) == 1 and tables[0].headers == ["编号", "说明"]
    table_index = next(i for i, section in enumerate(parsed.sections) if section.table is not None)
    text_indexes = [i for i, section in enumerate(parsed.sections) if section.text]
    assert text_indexes[0] < table_index < text_indexes[-1]


def test_eml_extracts_headers_and_drops_quoted_reply(tmp_path):
    path = tmp_path / "mail.eml"
    path.write_bytes(
        "From: alice@example.com\n"
        "To: bob@example.com\n"
        "Subject: Leave request\n"
        "Date: Mon, 01 Jan 2026 10:00:00 +0800\n"
        "MIME-Version: 1.0\n"
        'Content-Type: text/plain; charset="utf-8"\n'
        "\n"
        "我下周一申请年假一天。\n"
        "> 上一封邮件的内容\n"
        "> 不应该出现在正文里\n".encode("utf-8")
    )

    parsed = parse_file(path)
    text = parsed.sections[0].text

    assert parsed.meta["engine"] == "eml"
    assert "主题: Leave request" in text
    assert "发件人: alice@example.com" in text
    assert "我下周一申请年假一天。" in text
    assert "上一封邮件的内容" not in text


def test_detect_extension_sniffs_content_not_suffix(tmp_path):
    disguised = tmp_path / "actually-a.pdf.txt"
    disguised.write_bytes(b"%PDF-1.4\n")
    assert detect_extension(disguised) == ".pdf"

    pptx_path = tmp_path / "deck.pptx"
    _write_pptx(pptx_path)
    renamed = pptx_path.rename(tmp_path / "deck.bin")
    assert detect_extension(renamed) == ".pptx"


def test_supported_extensions_include_new_formats():
    assert {".pptx", ".eml", ".pdf", ".docx", ".xlsx", ".csv"} <= SUPPORTED_EXTENSIONS


def test_xlsx_keeps_empty_cells_aligned(tmp_path):
    workbook = Workbook()
    sheet = workbook.active
    sheet.append(["型号", "压力", "库存"])
    sheet.append(["E-201", None, "12"])
    path = tmp_path / "parts.xlsx"
    workbook.save(path)

    table = parse_file(path).sections[0].table

    assert table is not None
    assert table.rows == [["E-201", "", "12"]]


def test_html_skips_hidden_and_keeps_richest_responsive_layout(tmp_path):
    path = tmp_path / "about.html"
    path.write_text(
        "<html><head><title>关于圆周旅迹</title></head><body>"
        "<div style='display:none'>隐藏文案</div>"
        "<div hidden>隐藏属性</div>"
        "<main>"
        "<img alt='陪你出发的智能旅行伙伴'>"
        "<ol><li>2024.01 创建行程</li></ol>"
        "</main>"
        "<main>"
        "<h1>陪你出发的智能旅行伙伴</h1>"
        "<h2>一个懂你的智能旅行伙伴</h2>"
        "<p>圆周是一个聪明、为你带来惊喜的旅行伙伴。</p>"
        "<h2>每次迭代</h2>"
        "<p><strong>2024.01</strong><span>创建行程</span></p>"
        "</main></body></html>",
        encoding="utf-8",
    )

    parsed = parse_file(path)
    text = "\n".join(section.text for section in parsed.sections if section.text)

    assert "隐藏文案" not in text and "隐藏属性" not in text
    assert text.count("陪你出发的智能旅行伙伴") == 1
    assert "2024.01 创建行程" in text
    assert "图片:" not in text


def test_html_drops_image_alt_duplicating_visible_text(tmp_path):
    path = tmp_path / "page.html"
    path.write_text(
        "<html><body><main>"
        "<img alt='设备巡检规范'>"
        "<h1>设备巡检规范</h1>"
        "<p>每日巡检一次。</p>"
        "<img alt='巡检流程图'>"
        "</main></body></html>",
        encoding="utf-8",
    )

    text = "\n".join(section.text for section in parse_file(path).sections if section.text)

    assert "[图片: 设备巡检规范]" not in text
    assert "[图片: 巡检流程图]" in text


def test_html_uses_image_ocr_text_and_replaces_shorter_copy(tmp_path):
    path = tmp_path / "about.html"
    path.write_text(
        "<html><body>"
        "<main><img alt='简介' data-lamplume-ocr='一个懂你的智能旅行伙伴&#10;"
        "圆周是一个聪明、为我、带来惊喜并能陪我出发的智能旅行伙伴。&#10;"
        "圆周的智能感能把嘈杂信息变清晰。'></main>"
        "<main><h1>陪你出发</h1><h2>一个懂你的智能旅行伙伴</h2>"
        "<p>圆周是一个聪明、为你、带来惊喜并能陪你出发的智能旅行伙伴：</p>"
        "<p>圆周的智能感能把嘈杂信息变清晰。</p></main>"
        "</body></html>",
        encoding="utf-8",
    )

    parsed = parse_file(path)
    text = "\n".join(section.text for section in parsed.sections if section.text)

    assert "圆周是一个聪明、为我、带来惊喜并能陪我出发的智能旅行伙伴。" in text
    assert "为你、带来惊喜" not in text
    assert "[图片: 简介]" not in text
    assert text.count("圆周的智能感能把嘈杂信息变清晰。") == 1


def test_table_continuation_heuristics():
    last = {
        "page": 1,
        "bottom": 780.0,
        "height": 800.0,
        "columns": 3,
        "headers": ["a", "b", "c"],
        "title": "表格 1",
    }

    assert is_table_continuation(last, 2, 50.0, 3)  # top of the next page, same width
    assert not is_table_continuation(last, 3, 50.0, 3)  # not the next page
    assert not is_table_continuation(last, 2, 400.0, 3)  # starts mid-page
    assert not is_table_continuation(last, 2, 50.0, 2)  # different column count

