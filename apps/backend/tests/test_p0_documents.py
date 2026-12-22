from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

from lamplume.services.chunking import chunk_sections
from lamplume.services.parsing import ParseError, parse_file

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture(scope="module")
def p0_dir(tmp_path_factory):
    out = tmp_path_factory.mktemp("p0docs")
    subprocess.run(
        [sys.executable, str(ROOT / "scripts" / "make_test_docs.py"), "--out", str(out)],
        check=True,
    )
    return out


def test_scanned_pdf_reports_ocr_needed(p0_dir, monkeypatch):
    monkeypatch.setattr("lamplume.services.parsing.ocr_available", lambda: False)
    monkeypatch.setattr(
        "lamplume.services.parsing.ocr_status",
        lambda: {"available": False, "engine": "", "hint": ""},
    )
    with pytest.raises(ParseError, match="扫描件"):
        parse_file(p0_dir / "scanned.pdf")


def test_two_column_pdf_is_read_column_by_column(p0_dir):
    parsed = parse_file(p0_dir / "two_column.pdf")
    text = "\n".join(section.text for section in parsed.sections if section.text)

    assert "LEFT-01-01" in text and "RIGHT-01-01" in text
    assert text.index("LEFT-01-12") < text.index("RIGHT-01-01")
    for line in text.split("\n"):
        assert not ("LEFT-" in line and "RIGHT-" in line)
    assert all(section.table is None for section in parsed.sections)


def test_running_header_footer_and_watermark_are_removed(p0_dir):
    parsed = parse_file(p0_dir / "header_footer.pdf")
    text = "\n".join(section.text for section in parsed.sections if section.text)

    assert parsed.meta["boilerplate_lines"] >= 6
    assert "ACME Internal" not in text
    assert "DRAFT" not in text
    assert "Page 1 of 3" not in text
    assert "Body page 1 paragraph 1" in text
    assert "Body page 3 paragraph 5" in text


def test_merged_cells_keep_every_column(p0_dir):
    parsed = parse_file(p0_dir / "merged_cells.docx")
    tables = [section.table for section in parsed.sections if section.table is not None]

    assert len(tables) == 1
    table = tables[0]
    assert "住宿上限" in table.headers
    assert len(table.headers) == 3
    assert all(len(row) == 3 for row in table.rows)
    assert ["A 类", "P5-P6", "550"] in table.rows
    assert ["A 类", "P7 及以上", "700"] in table.rows


def test_multi_sheet_xlsx_keeps_columns_and_titles(p0_dir):
    parsed = parse_file(p0_dir / "multi_sheet.xlsx")
    tables = [section.table for section in parsed.sections if section.table is not None]

    assert len(tables) == 2
    departments, summary = tables

    assert departments.headers == ["部门", "人数", "预算"]
    assert ["研发中心", "", "1200"] in departments.rows
    assert ["销售部", "30", ""] in departments.rows

    assert summary.headers == ["指标", "数值"]
    assert ["总人数", "60"] in summary.rows
    assert "2026 年预算汇总" in summary.title


def test_faq_question_and_answer_stay_in_the_same_chunk(p0_dir):
    parsed = parse_file(p0_dir / "faq.docx")
    chunks = chunk_sections(parsed.sections, child_tokens=320, parent_tokens=1400)
    children = [chunk for chunk in chunks if chunk.level == "child"]

    for index in range(1, 6):
        question = f"Q{index}"
        answer = f"A{index}"
        matches = [chunk for chunk in children if question in chunk.text]
        assert matches, question
        assert any(answer in chunk.text for chunk in matches), question
