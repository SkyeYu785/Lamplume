"""OpenDocument (ODT / ODS / ODP) parsing.

OpenDocument files are ZIP archives with XML inside, so no LibreOffice install
is needed.  We keep headings, paragraphs, lists and tables, and map spreadsheet
sheets and presentation slides to the same :class:`Table` / :class:`Section`
model used by the other parsers.
"""

from __future__ import annotations

import zipfile
from pathlib import Path
from xml.etree import ElementTree as ET

from .document import ParsedDocument, Section, Table
from .parser_core import ParseError, split_header
from .text import normalize

_MAX_REPEAT = 2000


def _local(tag: str) -> str:
    return tag.rsplit("}", 1)[-1]


def _attr(element: ET.Element, name: str, default: str = "") -> str:
    for key, value in element.attrib.items():
        if _local(key) == name:
            return value
    return default


def _int_attr(element: ET.Element, name: str, default: int = 1) -> int:
    try:
        return int(_attr(element, name, str(default)) or default)
    except ValueError:
        return default


def _inline_text(element: ET.Element) -> str:
    parts: list[str] = []
    if element.text:
        parts.append(element.text)
    for child in element:
        name = _local(child.tag)
        if name == "line-break":
            parts.append("\n")
        elif name == "tab":
            parts.append("\t")
        elif name == "s":
            parts.append(" " * max(1, min(_int_attr(child, "c", 1), 50)))
        elif name == "soft-page-break":
            parts.append("\n")
        else:
            parts.append(_inline_text(child))
        if child.tail:
            parts.append(child.tail)
    return "".join(parts)


def _paragraph_text(element: ET.Element) -> str:
    return normalize(_inline_text(element)).replace("\n", " ").strip()


def _cell_text(cell: ET.Element) -> str:
    paragraphs = [
        _paragraph_text(child)
        for child in cell
        if _local(child.tag) in {"p", "h"}
    ]
    text = " ".join(part for part in paragraphs if part)
    return normalize(text).replace("\n", " ").strip()


def _table_rows(table: ET.Element) -> list[list[str]]:
    rows: list[list[str]] = []

    def walk(container: ET.Element) -> None:
        for child in container:
            name = _local(child.tag)
            if name in {"table-header-rows", "table-rows", "table-row-group"}:
                walk(child)
                continue
            if name != "table-row":
                continue
            repeat = max(1, min(_int_attr(child, "number-rows-repeated", 1), _MAX_REPEAT))
            cells: list[str] = []
            for cell in child:
                cell_name = _local(cell.tag)
                if cell_name not in {"table-cell", "covered-table-cell"}:
                    continue
                value = _cell_text(cell)
                span = max(1, min(_int_attr(cell, "number-columns-spanned", 1), 100))
                cells.append(value)
                cells.extend([""] * (span - 1))
                repeat_cells = max(
                    1, min(_int_attr(cell, "number-columns-repeated", 1), _MAX_REPEAT)
                )
                if repeat_cells > 1 and value:
                    cells.extend([value] * (repeat_cells - 1))
                elif repeat_cells > 1:
                    cells.extend([""] * (repeat_cells - 1))
            while cells and not cells[-1]:
                cells.pop()
            if any(cells):
                for _ in range(repeat):
                    rows.append(list(cells))

    walk(table)
    return rows


def _append_table(sections: list[Section], table: ET.Element, title: str) -> None:
    rows = _table_rows(table)
    parsed = split_header(rows, "列")
    if parsed is None or not parsed.rows:
        return
    parsed.title = title or _attr(table, "name") or "表格"
    sections.append(Section(table=parsed))


def _walk_text_body(body: ET.Element, sections: list[Section], depth: int = 0) -> None:
    buffer: list[str] = []

    def flush() -> None:
        nonlocal buffer
        text = normalize("\n\n".join(buffer))
        if text:
            sections.append(Section(text=text))
        buffer = []

    def visit(container: ET.Element) -> None:
        nonlocal buffer
        for child in container:
            name = _local(child.tag)
            if name == "h":
                flush()
                level = max(1, min(_int_attr(child, "outline-level", 1), 6))
                text = _paragraph_text(child)
                if text:
                    buffer.append("#" * level + " " + text)
            elif name == "p":
                text = _paragraph_text(child)
                if text:
                    buffer.append(text)
            elif name == "list":
                flush()
                for item in child:
                    if _local(item.tag) != "list-item":
                        continue
                    item_parts = [
                        _paragraph_text(node)
                        for node in item
                        if _local(node.tag) in {"p", "h"}
                    ]
                    item_text = " ".join(part for part in item_parts if part)
                    if item_text:
                        buffer.append("- " + item_text)
            elif name == "table":
                flush()
                _append_table(sections, child, _attr(child, "name"))
            elif name in {"section", "text-box", "frame", "annotation"}:
                if depth < 8:
                    visit(child)
            elif name == "soft-page-break":
                flush()

    visit(body)
    flush()


def _parse_odt(archive: zipfile.ZipFile) -> ParsedDocument:
    try:
        root = ET.fromstring(archive.read("content.xml"))
    except (KeyError, ET.ParseError) as exc:
        raise ParseError("ODT 内容损坏或缺少 content.xml") from exc

    sections: list[Section] = []
    for element in root.iter():
        if _local(element.tag) == "text":
            _walk_text_body(element, sections)
            break

    if not sections:
        raise ParseError("ODT 中没有可提取的文本")
    return ParsedDocument(sections=sections, meta={"engine": "odt"})


def _parse_ods(archive: zipfile.ZipFile) -> ParsedDocument:
    try:
        root = ET.fromstring(archive.read("content.xml"))
    except (KeyError, ET.ParseError) as exc:
        raise ParseError("ODS 内容损坏或缺少 content.xml") from exc

    sections: list[Section] = []
    for element in root.iter():
        if _local(element.tag) != "table":
            continue
        name = _attr(element, "name") or "工作表"
        rows = _table_rows(element)
        parsed = split_header(rows, f"{name}列")
        if parsed is None or not parsed.rows:
            continue
        parsed.title = f"工作表 {name}"
        sections.append(Section(table=parsed))

    if not sections:
        raise ParseError("ODS 中没有可读取的内容")
    return ParsedDocument(sections=sections, meta={"engine": "ods", "sheets": len(sections)})


def _parse_odp(archive: zipfile.ZipFile) -> ParsedDocument:
    try:
        root = ET.fromstring(archive.read("content.xml"))
    except (KeyError, ET.ParseError) as exc:
        raise ParseError("ODP 内容损坏或缺少 content.xml") from exc

    sections: list[Section] = []
    pages = 0
    for element in root.iter():
        if _local(element.tag) != "page":
            continue
        pages += 1
        page_sections: list[Section] = []
        _walk_text_body(element, page_sections)
        page_title = _attr(element, "name") or f"幻灯片 {pages}"
        if not page_sections:
            continue
        for section in page_sections:
            section.page = pages
            sections.append(section)
        if not any(
            section.text.startswith("#") for section in page_sections if section.text
        ):
            sections.insert(
                len(sections) - len(page_sections),
                Section(text="# " + page_title, page=pages),
            )

    if not sections:
        raise ParseError("ODP 中没有可提取的文本")
    return ParsedDocument(sections=sections, meta={"engine": "odp", "pages": pages})


def parse_odf(path: Path, engine: str = "") -> ParsedDocument:
    try:
        with zipfile.ZipFile(path) as archive:
            names = set(archive.namelist())
            if "content.xml" not in names:
                raise ParseError("不是有效的 OpenDocument 文件")
            mimetype = ""
            if "mimetype" in names:
                mimetype = archive.read("mimetype").decode("ascii", errors="ignore")
            if not engine:
                if "spreadsheet" in mimetype:
                    engine = "ods"
                elif "presentation" in mimetype:
                    engine = "odp"
                else:
                    engine = "odt"
            if engine == "ods":
                return _parse_ods(archive)
            if engine == "odp":
                return _parse_odp(archive)
            return _parse_odt(archive)
    except zipfile.BadZipFile as exc:
        raise ParseError("OpenDocument 文件已损坏") from exc
