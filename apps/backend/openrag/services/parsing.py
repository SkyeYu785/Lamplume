"""File parsers.

A parsed document is a list of :class:`Section` objects in original order.
A section is either free text (with an optional page number) or a structured
table, so the chunker can keep table headers attached to every row chunk.

Parsers are pluggable: register a :class:`ParserSpec` with
:func:`register_parser` and it becomes available to ``parse_file`` and the
upload validator automatically.
"""

from __future__ import annotations

import csv
import io
import logging
import re
import zipfile
from dataclasses import dataclass
from email import policy as email_policy
from email.parser import BytesParser
from html.parser import HTMLParser
from pathlib import Path
from typing import Any, Callable, Iterator
from collections import Counter

from ..config import get_settings
from .document import Block, Page, ParsedDocument, Section, Table, blocks_from_sections
from .pdf_text import (
    clean_text,
    detect_boilerplate,
    heading_key,
    mark_headings,
    reflow,
    strip_boilerplate,
)
from .text import join_inline, normalize

logger = logging.getLogger(__name__)

_QUOTE_START = re.compile(
    r"^(-{2,}\s*(Original Message|原始邮件)\s*-{2,}"
    r"|在\s*.+写道[:：]"
    r"|On\s.+wrote:"
    r"|From:\s.+)",
    re.IGNORECASE,
)


class ParseError(Exception):
    """Raised when a file cannot be turned into text."""


@dataclass(frozen=True)
class ParserSpec:
    name: str
    extensions: tuple[str, ...]
    parse: Callable[[Path], ParsedDocument]
    description: str = ""


_REGISTRY: list[ParserSpec] = []


def register_parser(spec: ParserSpec) -> ParserSpec:
    """Register a parser. Later registrations win for overlapping extensions."""
    _REGISTRY.insert(0, spec)
    _EXT_TO_SPEC.update({extension: spec for extension in spec.extensions})
    return spec


def detect_extension(path: Path) -> str:
    """Sniff the real format from file content, falling back to the suffix."""
    path = Path(path)
    suffix = path.suffix.lower()
    try:
        head = path.open("rb").read(512)
    except OSError:
        return suffix

    stripped = head.lstrip()
    if stripped.startswith(b"%PDF"):
        return ".pdf"

    if head.startswith(b"PK\x03\x04"):
        try:
            with zipfile.ZipFile(path) as archive:
                names = archive.namelist()
        except zipfile.BadZipFile:
            return suffix
        if any(name.startswith("word/") for name in names):
            return ".docx"
        if any(name.startswith("xl/") for name in names):
            return ".xlsx"
        if any(name.startswith("ppt/") for name in names):
            return ".pptx"
        return suffix

    if suffix == ".eml" or stripped.startswith(
        (b"Return-Path:", b"Received:", b"MIME-Version:")
    ):
        return ".eml"

    return suffix


def parse_file(path: Path, ext: str | None = None) -> ParsedDocument:
    path = Path(path)
    suffix = detect_extension(path)
    spec = _EXT_TO_SPEC.get(suffix)
    if spec is None and ext:
        spec = _EXT_TO_SPEC.get(ext.lower())
    if spec is None:
        raise ParseError(f"不支持的文件类型: {suffix or '未知'}")
    return spec.parse(path)


# --------------------------------------------------------------------------- #
# helpers
# --------------------------------------------------------------------------- #
def _split_header(rows: list[list[str]], prefix: str) -> Table | None:
    """Treat the first non-empty row as the header row."""
    cleaned = []
    for row in rows:
        cells = [" ".join(cell.split()) for cell in row]
        if any(cells):
            cleaned.append(cells)
    if not cleaned:
        return None

    headers = cleaned[0]
    width = len(headers)
    for index, cell in enumerate(headers):
        if not cell:
            headers[index] = f"{prefix}列{index + 1}"

    data = []
    for row in cleaned[1:]:
        if len(row) < width:
            row = row + [""] * (width - len(row))
        data.append(row[:width] if width else row)
    return Table(headers=headers, rows=data)


def _read_text(path: Path) -> str:
    raw = path.read_bytes()
    for encoding in ("utf-8-sig", "utf-8", "gb18030", "utf-16"):
        try:
            return raw.decode(encoding)
        except (UnicodeDecodeError, UnicodeError):
            continue
    return raw.decode("utf-8", errors="ignore")


# --------------------------------------------------------------------------- #
# plain text like formats
# --------------------------------------------------------------------------- #
def _parse_text(path: Path) -> ParsedDocument:
    text = normalize(_read_text(path))
    if not text:
        raise ParseError("文件内容为空")
    return ParsedDocument(sections=[Section(text=text)], meta={"engine": "text"})


def _parse_csv(path: Path) -> ParsedDocument:
    reader = csv.reader(io.StringIO(_read_text(path)))
    rows: list[list[str]] = []
    for index, row in enumerate(reader):
        if index > 20000:
            break
        if any(cell.strip() for cell in row):
            rows.append(row)

    table = _split_header(rows, "列")
    if table is None:
        raise ParseError("CSV 中没有可读取的行")
    table.title = path.stem
    return ParsedDocument(
        sections=[Section(table=table)], meta={"engine": "csv", "rows": len(table.rows)}
    )


class _HTMLTextExtractor(HTMLParser):
    skip_tags = {"script", "style", "noscript", "template"}

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self._parts: list[str] = []
        self._skip_depth = 0
        self._block_tags = {
            "p", "div", "br", "li", "tr", "h1", "h2", "h3", "h4", "h5", "h6", "section", "article",
        }

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag in self.skip_tags:
            self._skip_depth += 1
        elif tag in self._block_tags:
            self._parts.append("\n")
        elif tag in {"td", "th"}:
            self._parts.append(" | ")

    def handle_endtag(self, tag: str) -> None:
        if tag in self.skip_tags and self._skip_depth:
            self._skip_depth -= 1
        elif tag in self._block_tags:
            self._parts.append("\n")

    def handle_data(self, data: str) -> None:
        if not self._skip_depth and data.strip():
            self._parts.append(data)

    def text(self) -> str:
        return normalize("".join(self._parts))


def _parse_html(path: Path) -> ParsedDocument:
    parser = _HTMLTextExtractor()
    parser.feed(_read_text(path))
    text = parser.text()
    if not text:
        raise ParseError("HTML 中没有可提取的文本")
    return ParsedDocument(sections=[Section(text=text)], meta={"engine": "html"})


# --------------------------------------------------------------------------- #
# pdf
# --------------------------------------------------------------------------- #
def _parse_pdf(path: Path) -> ParsedDocument:
    """Parse a PDF, preferring pdfplumber (tables + layout) when available."""
    engine = get_settings().pdf_engine
    if engine in {"auto", "pdfplumber"}:
        try:
            import pdfplumber  # noqa: F401
        except ImportError:
            if engine == "pdfplumber":
                raise ParseError("缺少 pdfplumber 依赖，无法解析 PDF") from None
            logger.info("pdfplumber 未安装，PDF 解析回退到 pypdf")
        else:
            return _parse_pdf_pdfplumber(path)
    return _parse_pdf_pypdf(path)


def _page_region_raw(page, top: float, bottom: float, width: float, gap: float | None) -> str:
    """Raw text of a page region (cleaned, not reflowed).

    Two-column pages are read column by column so the text does not interleave.
    """
    if bottom - top < 2:
        return ""
    try:
        if gap:
            left = page.crop((0, top, gap, bottom)).extract_text() or ""
            right = page.crop((gap, top, width, bottom)).extract_text() or ""
            raw = f"{left}\n\n{right}"
        else:
            raw = page.crop((0, top, width, bottom)).extract_text() or ""
    except Exception:  # noqa: BLE001 - keep the rest of the page
        return ""
    return clean_text(raw)


def _page_columns(page) -> float | None:
    """Return the gutter x position when the page is a two-column layout.

    Two columns leave a vertical band in the body with no words at all. Long
    lines in a single-column layout cover the full width, so the band is absent.
    """
    try:
        words = page.extract_words()
    except Exception:  # noqa: BLE001
        return None
    if not words:
        return None

    height = float(page.height)
    width = float(page.width)
    body = [word for word in words if height * 0.08 < float(word["top"]) < height * 0.92]
    if not body:
        return None

    intervals = sorted((float(word["x0"]), float(word["x1"])) for word in body)
    merged: list[tuple[float, float]] = []
    for x0, x1 in intervals:
        if merged and x0 <= merged[-1][1] + 1:
            merged[-1] = (merged[-1][0], max(merged[-1][1], x1))
        else:
            merged.append((x0, x1))

    gaps = [
        (merged[index][1], merged[index + 1][0])
        for index in range(len(merged) - 1)
        if merged[index + 1][0] - merged[index][1] >= 12
        and width * 0.3 < (merged[index][1] + merged[index + 1][0]) / 2 < width * 0.7
    ]
    if len(gaps) != 1:
        return None

    gap_start, gap_end = gaps[0]
    left = sum(1 for word in body if word["x1"] <= gap_start + 1)
    right = sum(1 for word in body if word["x0"] >= gap_end - 1)
    if left < max(5, len(body) * 0.2) or right < max(5, len(body) * 0.2):
        return None
    return (gap_start + gap_end) / 2


def _page_headings(page) -> dict[str, int]:
    """Detect heading lines by font size (normalized line text -> level)."""
    try:
        words = page.extract_words(extra_attrs=["size"])
    except Exception:  # noqa: BLE001
        return {}
    if not words:
        return {}

    sizes = Counter(round(float(word["size"])) for word in words)
    body = sizes.most_common(1)[0][0]
    lines: dict[int, list] = {}
    for word in words:
        lines.setdefault(round(float(word["top"]) / 3), []).append(word)

    headings: dict[str, int] = {}
    for group in lines.values():
        plain = "".join("".join(str(word["text"]) for word in group).split())
        if not (4 <= len(plain) <= 40):
            continue
        if plain[0] in "）】》」、，。；：":
            continue
        size = max(round(float(word["size"])) for word in group)
        if size >= body * 1.25:
            headings[heading_key(plain)] = 1 if size >= body * 1.8 else 2
    return headings


def _pdf_cell_text(cell: str) -> str:
    """Join the visual lines inside one table cell."""
    lines = [line.strip() for line in cell.split("\n") if line.strip()]
    text = ""
    for line in lines:
        text = line if not text else text + join_inline(text[-1], line[0]) + line
    return normalize(text)


def _pdfplumber_table(table, title: str) -> Table | None:
    try:
        rows = table.extract()
    except Exception:  # noqa: BLE001
        return None

    cleaned: list[list[str]] = []
    for row in rows:
        cells = [_pdf_cell_text(cell) if cell else "" for cell in row]
        if any(cells):
            cleaned.append(cells)

    parsed = _split_header(cleaned, "列")
    if parsed is not None:
        parsed.title = title
    return parsed


def _find_tables(page, two_column: bool = False) -> list:
    """Ruled tables first; fall back to whitespace-aligned tables."""
    width = float(page.width)
    height = float(page.height)

    def plausible(table) -> bool:
        try:
            x0, top, x1, bottom = (float(value) for value in table.bbox)
        except Exception:  # noqa: BLE001
            return False
        if top < -2 or bottom > height + 2 or x1 < -2 or x0 > width + 2:
            return False
        if bottom - top > height * 0.85:  # a "table" covering the whole page is a stray line
            return False
        return bottom - top >= 15 and x1 - x0 >= 40

    ruled = [table for table in page.find_tables() if plausible(table)]
    if ruled:
        return ruled
    if two_column or not get_settings().pdf_table_fallback:
        # a column layout looks like a borderless table to the text strategy
        return []

    try:
        candidates = page.find_tables(
            {"vertical_strategy": "text", "horizontal_strategy": "text"}
        )
    except Exception:  # noqa: BLE001
        return []

    good = []
    for table in candidates:
        if not plausible(table):
            continue
        try:
            rows = table.extract()
        except Exception:  # noqa: BLE001
            continue
        if not rows or len(rows) < 2:
            continue
        columns = max(len(row) for row in rows)
        if columns < 2:
            continue
        filled = sum(1 for row in rows for cell in row if cell and str(cell).strip())
        if filled / (len(rows) * columns) < 0.4:
            continue
        good.append(table)
    return good


def _same_row(row: list[str], headers: list[str]) -> bool:
    normalise = lambda value: " ".join(str(value or "").split())
    return [normalise(cell) for cell in row] == [normalise(cell) for cell in headers]


def is_table_continuation(
    last_table: dict[str, Any] | None, page_number: int, top: float, columns: int
) -> bool:
    """A table that starts at the top of the next page continues the previous one."""
    if last_table is None:
        return False
    return (
        page_number == last_table["page"] + 1
        and top < 120
        and last_table["bottom"] > last_table["height"] - 220
        and columns == last_table["columns"]
    )


_CAPTION_NUMBERING = re.compile(
    r"^(\(?\d+(?:\.\d+)*[\.、\)]?|[一二三四五六七八九十百]+、|第[0-9一二三四五六七八九十百]+[章节])"
)


def _split_trailing_caption(text: str, headings: dict[str, int] | None = None) -> tuple[str, str]:
    """Split a short trailing line (table caption / unit note) off a text block."""
    lines = text.rstrip().split("\n")
    if not lines:
        return text, ""
    last = lines[-1].strip()
    if not (2 <= len(last) <= 40):
        return text, ""
    if last.endswith(("。", "！", "？", "；", "!", "?", ";", "，", ",")):
        return text, ""
    if last.startswith(("-", "•", "·", "*", ">", "#")):
        return text, ""
    if _CAPTION_NUMBERING.match(last):
        return text, ""  # a section heading, not a caption
    if headings and heading_key(last) in headings:
        return text, ""
    body = "\n".join(lines[:-1]).strip()
    return body, last


def _parse_pdf_pdfplumber(path: Path) -> ParsedDocument:
    import pdfplumber

    settings = get_settings()
    logging.getLogger("pdfminer").setLevel(logging.ERROR)

    flat: list[dict[str, Any]] = []
    empty_pages = 0
    with pdfplumber.open(str(path)) as pdf:
        page_count = len(pdf.pages)
        for number, page in enumerate(pdf.pages, start=1):
            width = float(page.width)
            height = float(page.height)
            headings = _page_headings(page)
            gap = _page_columns(page)
            tables = sorted(
                _find_tables(page, gap is not None), key=lambda item: float(item.bbox[1])
            )
            cursor = 0.0
            used = False

            for table in tables:
                bbox = tuple(float(value) for value in table.bbox)
                top = max(0.0, bbox[1])
                bottom = min(height, bbox[3])
                if top > cursor:
                    text = _page_region_raw(page, cursor, top, width, gap)
                    if text:
                        flat.append(
                            {
                                "page": number,
                                "height": height,
                                "kind": "text",
                                "bbox": (0.0, cursor, width, top),
                                "payload": text,
                                "headings": headings,
                            }
                        )
                        used = True
                parsed = _pdfplumber_table(table, "")
                if parsed is not None and parsed.rows:
                    flat.append(
                        {
                            "page": number,
                            "height": height,
                            "kind": "table",
                            "bbox": bbox,
                            "payload": parsed,
                            "headings": headings,
                        }
                    )
                    used = True
                cursor = max(cursor, bottom)

            if cursor < height:
                text = _page_region_raw(page, cursor, height, width, gap)
                if text:
                    flat.append(
                        {
                            "page": number,
                            "height": height,
                            "kind": "text",
                            "bbox": (0.0, cursor, width, height),
                            "payload": text,
                            "headings": headings,
                        }
                    )
                    used = True

            if not used:
                empty_pages += 1

    # a short line right before a table is usually its caption or unit note
    captions: dict[int, str] = {}
    for index, item in enumerate(flat):
        if item["kind"] != "table" or index == 0:
            continue
        previous = flat[index - 1]
        if previous["kind"] != "text":
            continue
        body, caption = _split_trailing_caption(previous["payload"], previous.get("headings"))
        if caption:
            previous["payload"] = body
            captions[index] = caption

    texts = [item["payload"] for item in flat if item["kind"] == "text"]
    boilerplate = detect_boilerplate(texts, page_count) if settings.strip_boilerplate else set()

    sections: list[Section] = []
    removed_lines = 0
    table_index = 0
    continuations = 0
    last_table: dict[str, Any] | None = None

    for index, item in enumerate(flat):
        if item["kind"] == "text":
            text, removed = strip_boilerplate(item["payload"], boilerplate)
            removed_lines += removed
            if text:
                headings = item.get("headings")
                text = normalize(mark_headings(reflow(text, headings), headings))
                if text:
                    sections.append(Section(text=text, page=item["page"], bbox=item["bbox"]))
            continue

        table: Table = item["payload"]
        table_index += 1
        continued = is_table_continuation(
            last_table, item["page"], item["bbox"][1], len(table.headers)
        )
        caption = captions.get(index)

        if continued and last_table is not None:
            continuations += 1
            if table.rows and _same_row(table.rows[0], last_table["headers"]):
                table.rows = table.rows[1:]
            table.headers = list(last_table["headers"])
            table.title = f"{last_table['title']}（续）"
        elif caption:
            table.title = caption
        else:
            table.title = f"表格 {table_index}"

        if not table.rows:
            continue

        sections.append(Section(table=table, page=item["page"], bbox=item["bbox"]))
        last_table = {
            "page": item["page"],
            "bottom": item["bbox"][3],
            "height": item["height"],
            "columns": len(table.headers),
            "headers": list(table.headers),
            "title": table.title,
        }

    if not sections:
        raise ParseError("没有从 PDF 中提取到文本，可能是扫描件（当前版本不支持 OCR）")
    return ParsedDocument(
        sections=sections,
        meta={
            "pages": page_count,
            "engine": "pdfplumber",
            "empty_pages": empty_pages,
            "boilerplate_lines": removed_lines,
            "table_continuations": continuations,
        },
    )


def _parse_pdf_pypdf(path: Path) -> ParsedDocument:
    try:
        from pypdf import PdfReader
    except ImportError as exc:  # pragma: no cover
        raise ParseError("缺少 pypdf 依赖，无法解析 PDF") from exc

    reader = PdfReader(str(path))
    if reader.is_encrypted:
        try:
            reader.decrypt("")
        except Exception as exc:
            raise ParseError("PDF 已加密，无法读取") from exc

    settings = get_settings()
    page_texts: list[tuple[int, str]] = []
    empty_pages = 0
    for number, page in enumerate(reader.pages, start=1):
        try:
            raw = page.extract_text() or ""
        except Exception:
            raw = ""
        text = normalize(mark_headings(reflow(clean_text(raw))))
        if text:
            page_texts.append((number, text))
        else:
            empty_pages += 1

    boilerplate = (
        detect_boilerplate([text for _, text in page_texts], len(reader.pages))
        if settings.strip_boilerplate
        else set()
    )

    sections: list[Section] = []
    removed_lines = 0
    for number, text in page_texts:
        cleaned, removed = strip_boilerplate(text, boilerplate)
        removed_lines += removed
        if cleaned:
            sections.append(Section(text=cleaned, page=number))

    if not sections:
        raise ParseError("没有从 PDF 中提取到文本，可能是扫描件（当前版本不支持 OCR）")
    return ParsedDocument(
        sections=sections,
        meta={
            "pages": len(reader.pages),
            "engine": "pypdf",
            "empty_pages": empty_pages,
            "boilerplate_lines": removed_lines,
        },
    )


# --------------------------------------------------------------------------- #
# office formats
# --------------------------------------------------------------------------- #
def _iter_docx_blocks(document) -> Iterator[Any]:
    from docx.oxml.ns import qn
    from docx.table import Table as DocxTable
    from docx.text.paragraph import Paragraph

    for child in document.element.body.iterchildren():
        if child.tag == qn("w:p"):
            yield Paragraph(child, document)
        elif child.tag == qn("w:tbl"):
            yield DocxTable(child, document)


def _docx_table(table, title: str) -> Table | None:
    rows: list[list[str]] = []
    for row in table.rows:
        # keep merged cells as duplicated values: dropping them shifts columns
        cells = [" ".join(cell.text.split()) for cell in row.cells]
        if any(cells):
            rows.append(cells)

    parsed = _split_header(rows, "列")
    if parsed is not None:
        parsed.title = title
    return parsed


def _parse_docx(path: Path) -> ParsedDocument:
    try:
        import docx
        from docx.text.paragraph import Paragraph
    except ImportError as exc:  # pragma: no cover
        raise ParseError("缺少 python-docx 依赖，无法解析 DOCX") from exc

    document = docx.Document(str(path))
    sections: list[Section] = []
    buffer: list[str] = []
    table_count = 0

    def flush() -> None:
        nonlocal buffer
        text = normalize("\n\n".join(buffer))
        if text:
            sections.append(Section(text=text))
        buffer = []

    for block in _iter_docx_blocks(document):
        if isinstance(block, Paragraph):
            text = block.text.strip()
            if not text:
                continue
            style = (block.style.name or "") if block.style is not None else ""
            if style.lower().startswith("heading"):
                level = int("".join(ch for ch in style if ch.isdigit()) or "1")
                buffer.append("#" * min(level, 6) + " " + text)
            else:
                buffer.append(text)
        else:
            table_count += 1
            table = _docx_table(block, title=f"表格 {table_count}")
            if table is not None and table.rows:
                flush()
                sections.append(Section(table=table))

    flush()

    if not sections:
        raise ParseError("DOCX 中没有可提取的文本")
    return ParsedDocument(sections=sections, meta={"engine": "docx", "tables": table_count})


def _parse_xlsx(path: Path) -> ParsedDocument:
    try:
        from openpyxl import load_workbook
    except ImportError as exc:  # pragma: no cover
        raise ParseError("缺少 openpyxl 依赖，无法解析 XLSX") from exc

    workbook = load_workbook(str(path), read_only=True, data_only=True)
    sections: list[Section] = []
    try:
        for sheet in workbook.worksheets:
            rows: list[list[str]] = []
            for index, row in enumerate(sheet.iter_rows(values_only=True)):
                if index > 5000:
                    break
                cells = ["" if cell is None else str(cell).strip() for cell in row]
                while cells and not cells[-1]:
                    cells.pop()
                if any(cells):
                    rows.append(cells)

            if not rows:
                continue

            # a merged single-cell title row above the real header is common
            header_index = next(
                (i for i, row in enumerate(rows) if sum(1 for cell in row if cell) >= 2),
                0,
            )
            title = "；".join(cell for row in rows[:header_index] for cell in row if cell)
            table = _split_header(rows[header_index:], f"{sheet.title}列")
            if table is not None:
                table.title = f"工作表 {sheet.title}" + (f"：{title}" if title else "")
                sections.append(Section(table=table))
    finally:
        workbook.close()

    if not sections:
        raise ParseError("XLSX 中没有可读取的内容")
    return ParsedDocument(
        sections=sections, meta={"engine": "xlsx", "sheets": len(sections)}
    )


def _pptx_table(table, title: str) -> Table | None:
    rows: list[list[str]] = []
    for row in table.rows:
        cells = [" ".join(cell.text.split()) for cell in row.cells]
        if any(cells):
            rows.append(cells)

    parsed = _split_header(rows, "列")
    if parsed is not None:
        parsed.title = title
    return parsed


def _parse_pptx(path: Path) -> ParsedDocument:
    try:
        from pptx import Presentation
    except ImportError as exc:  # pragma: no cover
        raise ParseError("缺少 python-pptx 依赖，无法解析 PPTX") from exc

    presentation = Presentation(str(path))
    sections: list[Section] = []
    table_count = 0

    for number, slide in enumerate(presentation.slides, start=1):
        blocks: list[str] = []
        title_shape = slide.shapes.title
        title = ""
        if title_shape is not None and getattr(title_shape, "has_text_frame", False):
            title = title_shape.text.strip()
            if title:
                blocks.append(f"# {title}")

        for shape in slide.shapes:
            if getattr(shape, "has_table", False) and shape.has_table:
                table_count += 1
                table = _pptx_table(shape.table, title=f"表格 {table_count}")
                if table is not None and table.rows:
                    text = normalize("\n\n".join(blocks))
                    if text:
                        sections.append(Section(text=text, page=number))
                    blocks = []
                    sections.append(Section(table=table, page=number))
                continue

            if not getattr(shape, "has_text_frame", False):
                continue
            for paragraph in shape.text_frame.paragraphs:
                line = "".join(run.text for run in paragraph.runs).strip()
                if not line or line == title:
                    continue
                indent = "  " * max(0, int(paragraph.level or 0))
                blocks.append(indent + line)

        if getattr(slide, "has_notes_slide", False):
            notes = slide.notes_slide.notes_text_frame.text.strip()
            if notes:
                blocks.append("备注：" + notes.replace("\n", " "))

        text = normalize("\n\n".join(blocks))
        if text:
            sections.append(Section(text=text, page=number))

    if not sections:
        raise ParseError("PPTX 中没有可提取的文本")
    return ParsedDocument(
        sections=sections, meta={"engine": "pptx", "pages": len(presentation.slides)}
    )


# --------------------------------------------------------------------------- #
# email
# --------------------------------------------------------------------------- #
def _eml_body(message) -> str:
    plain: list[str] = []
    html: list[str] = []

    parts = message.walk() if message.is_multipart() else [message]
    for part in parts:
        disposition = str(part.get("Content-Disposition") or "").lower()
        if "attachment" in disposition:
            continue
        content_type = part.get_content_type()
        if content_type not in {"text/plain", "text/html"}:
            continue
        try:
            payload = part.get_content()
        except Exception:  # noqa: BLE001 - broken charset
            continue
        if not isinstance(payload, str):
            continue
        (plain if content_type == "text/plain" else html).append(payload)

    if plain:
        return "\n".join(plain)
    if html:
        parser = _HTMLTextExtractor()
        parser.feed("\n".join(html))
        return parser.text()
    return ""


def _strip_quoted(text: str) -> str:
    lines: list[str] = []
    for line in text.splitlines():
        stripped = line.strip()
        if _QUOTE_START.match(stripped):
            break
        if stripped.startswith(">"):
            continue
        lines.append(line)
    return "\n".join(lines).strip()


def _parse_eml(path: Path) -> ParsedDocument:
    message = BytesParser(policy=email_policy.default).parsebytes(path.read_bytes())

    header_lines = []
    for key, label in (
        ("Subject", "主题"),
        ("From", "发件人"),
        ("To", "收件人"),
        ("Cc", "抄送"),
        ("Date", "时间"),
    ):
        value = message.get(key)
        if value:
            header_lines.append(f"{label}: {value}")

    body = _strip_quoted(_eml_body(message))
    text = normalize("\n\n".join(part for part in ("\n".join(header_lines), body) if part))
    if not text:
        raise ParseError("EML 中没有可提取的内容")
    return ParsedDocument(sections=[Section(text=text)], meta={"engine": "eml"})


# --------------------------------------------------------------------------- #
# registry
# --------------------------------------------------------------------------- #
_EXT_TO_SPEC: dict[str, ParserSpec] = {}

register_parser(ParserSpec("pdf", (".pdf",), _parse_pdf, "PDF（pdfplumber / pypdf）"))
register_parser(ParserSpec("docx", (".docx",), _parse_docx, "Word 文档"))
register_parser(ParserSpec("xlsx", (".xlsx",), _parse_xlsx, "Excel 工作簿"))
register_parser(ParserSpec("pptx", (".pptx",), _parse_pptx, "PowerPoint 演示文稿"))
register_parser(ParserSpec("csv", (".csv",), _parse_csv, "CSV"))
register_parser(ParserSpec("html", (".html", ".htm"), _parse_html, "HTML"))
register_parser(ParserSpec("eml", (".eml",), _parse_eml, "邮件"))
register_parser(ParserSpec("text", (".txt", ".md", ".markdown"), _parse_text, "纯文本 / Markdown"))

SUPPORTED_EXTENSIONS = frozenset(_EXT_TO_SPEC)
