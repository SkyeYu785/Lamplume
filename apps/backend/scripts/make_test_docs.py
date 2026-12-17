"""Generate the P0 document test matrix.

Usage::

    python scripts/make_test_docs.py --out testdata/p0

The generated files intentionally exercise the hard parts of parsing:

* ``scanned.pdf``              - image only, no text layer (OCR territory)
* ``two_column.pdf``           - two columns, interleaving risk
* ``header_footer.pdf``        - running header/footer + diagonal watermark
* ``merged_cells.docx``        - horizontally and vertically merged cells
* ``multi_sheet.xlsx``         - two sheets, empty cells, merged title
* ``faq.docx``                 - question/answer pairs that must stay together

They are generated on demand (no binaries in the repository).
"""

from __future__ import annotations

import argparse
from pathlib import Path

from reportlab.lib.pagesizes import A4
from reportlab.lib.units import mm
from reportlab.pdfgen import canvas


def _wrap(c: canvas.Canvas, text: str, font: str, size: float, width: float) -> list[str]:
    lines: list[str] = []
    current = ""
    for word in text.split():
        trial = f"{current} {word}".strip()
        if c.stringWidth(trial, font, size) <= width:
            current = trial
        else:
            if current:
                lines.append(current)
            current = word
    if current:
        lines.append(current)
    return lines


def make_scanned(path: Path) -> None:
    """A raster-only PDF: no extractable text, simulating a scanned page."""
    from PIL import Image, ImageDraw

    image = Image.new("RGB", (1240, 1754), "white")
    draw = ImageDraw.Draw(image)
    draw.rectangle((80, 80, 1160, 1674), outline="#888888", width=3)
    draw.text((140, 180), "SCANNED DOCUMENT", fill="black")
    draw.text((140, 240), "This page has no text layer.", fill="black")
    draw.text((140, 300), "An OCR pipeline would be required.", fill="black")
    for index in range(12):
        draw.line((140, 380 + index * 70, 1100, 380 + index * 70), fill="#bbbbbb", width=6)
    image.save(path, "PDF", resolution=150)


def make_two_column(path: Path) -> None:
    c = canvas.Canvas(str(path), pagesize=A4)
    width, height = A4
    margin = 18 * mm
    gutter = 8 * mm
    column_width = (width - 2 * margin - gutter) / 2
    left_x = margin
    right_x = margin + column_width + gutter

    for page in range(1, 3):
        c.setFont("Helvetica-Bold", 15)
        c.drawString(left_x, height - margin, f"Two Column Report - Page {page}")
        c.setFont("Helvetica", 10)

        for column, x in enumerate((left_x, right_x)):
            label = "LEFT" if column == 0 else "RIGHT"
            y = height - margin - 22 * mm
            for index in range(1, 13):
                sentence = (
                    f"{label}-{page:02d}-{index:02d} This paragraph belongs to the "
                    f"{label.lower()} column and describes item number {index}."
                )
                for line in _wrap(c, sentence, "Helvetica", 10, column_width):
                    c.drawString(x, y, line)
                    y -= 13
                y -= 6
        c.showPage()
    c.save()


def make_header_footer(path: Path) -> None:
    c = canvas.Canvas(str(path), pagesize=A4)
    width, height = A4
    total = 3

    for page in range(1, total + 1):
        c.setFont("Helvetica-Bold", 9)
        c.drawString(18 * mm, height - 12 * mm, "ACME Internal - Confidential")
        c.drawRightString(width - 18 * mm, 10 * mm, f"Page {page} of {total}")

        c.saveState()
        c.setFillGray(0.85)
        c.setFont("Helvetica-Bold", 64)
        c.translate(width / 2, height / 2)
        c.rotate(35)
        c.drawCentredString(0, 0, "DRAFT")
        c.restoreState()

        c.setFillGray(0)
        c.setFont("Helvetica", 10)
        y = height - 40 * mm
        for index in range(1, 6):
            text = (
                f"Body page {page} paragraph {index}: retention policy and approval "
                f"limits are described in section {page}.{index}."
            )
            for line in _wrap(c, text, "Helvetica", 10, width - 36 * mm):
                c.drawString(18 * mm, y, line)
                y -= 14
            y -= 6
        c.showPage()
    c.save()


def make_merged_cells(path: Path) -> None:
    import docx

    document = docx.Document()
    document.add_heading("差旅住宿标准（合并单元格）", level=1)
    document.add_paragraph("下表包含横向与纵向合并的单元格。")

    table = document.add_table(rows=4, cols=3)
    table.cell(0, 0).merge(table.cell(0, 1))
    table.cell(0, 0).text = "城市类别"
    table.cell(0, 2).text = "住宿上限"

    table.cell(1, 0).merge(table.cell(2, 0))
    table.cell(1, 0).text = "A 类"
    table.cell(1, 1).text = "P5-P6"
    table.cell(1, 2).text = "550"
    table.cell(2, 1).text = "P7 及以上"
    table.cell(2, 2).text = "700"

    table.cell(3, 0).text = "B 类"
    table.cell(3, 1).text = "P5-P6"
    table.cell(3, 2).text = "450"

    document.add_paragraph("以上标准自 2026 年起执行。")
    document.save(path)


def make_multi_sheet(path: Path) -> None:
    from openpyxl import Workbook

    workbook = Workbook()
    sheet = workbook.active
    sheet.title = "部门"
    sheet.append(["部门", "人数", "预算"])
    sheet.append(["研发中心", None, "1200"])
    sheet.append(["销售部", 30, None])
    sheet.append(["财务部", 12, "300"])

    summary = workbook.create_sheet("汇总")
    summary.merge_cells("A1:C1")
    summary["A1"] = "2026 年预算汇总（单位：万元）"
    summary.append([])
    summary.append(["指标", "数值"])
    summary.append(["总人数", 60])
    summary.append(["总预算", 1500])
    workbook.save(path)


def make_faq(path: Path) -> None:
    import docx

    pairs = [
        ("Q1 年假有多少天？", "A1 入职满 1 年 5 天，满 3 年 10 天，满 5 年 15 天。"),
        ("Q2 病假需要什么材料？", "A2 需要二级以上医院出具的病假证明，并在 OA 提交申请。"),
        ("Q3 报销多久到账？", "A3 审批通过后 5 个工作日内打款。"),
        ("Q4 出差住宿上限是多少？", "A4 A 类城市 P5-P6 每晚 550 元，P7 及以上 700 元。"),
        ("Q5 补卡有次数限制吗？", "A5 每月最多补卡 3 次，超过需直属上级审批。"),
    ]

    document = docx.Document()
    document.add_heading("人事常见问题（FAQ）", level=1)
    for question, answer in pairs:
        paragraph = document.add_paragraph()
        paragraph.add_run(question).bold = True
        document.add_paragraph(answer)
    document.save(path)


def build_all(out_dir: Path) -> list[Path]:
    out_dir.mkdir(parents=True, exist_ok=True)
    files: list[Path] = []

    builders = {
        "scanned.pdf": make_scanned,
        "two_column.pdf": make_two_column,
        "header_footer.pdf": make_header_footer,
        "merged_cells.docx": make_merged_cells,
        "multi_sheet.xlsx": make_multi_sheet,
        "faq.docx": make_faq,
    }
    for name, builder in builders.items():
        path = out_dir / name
        builder(path)
        files.append(path)
    return files


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", default="testdata/p0", type=Path)
    args = parser.parse_args()

    for path in build_all(args.out):
        print(f"{path}  ({path.stat().st_size / 1024:.1f} KB)")


if __name__ == "__main__":
    main()
