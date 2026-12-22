"""Structured HTML extraction.

Web pages and EPUB chapters are not plain text: headings carry structure and
tables carry most of the useful facts.  This parser keeps both, skips chrome
(navigation, scripts, forms) and turns every table into a :class:`Table` so the
chunker can repeat its header row in every chunk.
"""

from __future__ import annotations

import re
from html.parser import HTMLParser

from .document import ParsedDocument, Section, Table
from .parser_core import ParseError, split_header
from .text import normalize

_SKIP_TAGS = {
    "script",
    "style",
    "noscript",
    "template",
    "svg",
    "canvas",
    "iframe",
    "object",
    "embed",
    "form",
    "button",
    "input",
    "select",
    "textarea",
    "nav",
    "footer",
    "aside",
}
_BLOCK_TAGS = {
    "p",
    "div",
    "section",
    "article",
    "main",
    "header",
    "blockquote",
    "pre",
    "figure",
    "figcaption",
    "dl",
    "dt",
    "dd",
    "table",
    "ul",
    "ol",
    "h1",
    "h2",
    "h3",
    "h4",
    "h5",
    "h6",
}
_HEADINGS = {"h1": 1, "h2": 2, "h3": 3, "h4": 4, "h5": 5, "h6": 6}
_VOID_TAGS = {"br", "hr", "img", "meta", "link", "input", "source", "wbr"}
_WS = re.compile(r"[ \t\r\f\v]+")


class _TableBuilder:
    def __init__(self) -> None:
        self.rows: list[list[str]] = []
        self.row: list[str] = []
        self.carry: dict[int, tuple[str, int]] = {}
        self.next_column = 0
        self.cell: list[str] = []
        self.cell_span = 1
        self.cell_rowspan = 1
        self.in_cell = False
        self.caption: list[str] = []
        self.in_caption = False

    def start_row(self) -> None:
        self.row = []
        self.next_column = 0

    def _take_carry(self) -> None:
        while self.next_column in self.carry:
            value, remaining = self.carry[self.next_column]
            self.row.append(value)
            if remaining <= 1:
                del self.carry[self.next_column]
            else:
                self.carry[self.next_column] = (value, remaining - 1)
            self.next_column += 1

    def start_cell(self, colspan: int, rowspan: int) -> None:
        self._take_carry()
        self.cell = []
        self.cell_span = max(1, min(colspan, 50))
        self.cell_rowspan = max(1, min(rowspan, 500))
        self.in_cell = True

    def end_cell(self) -> None:
        if not self.in_cell:
            return
        value = normalize(" ".join(self.cell)).replace("\n", " ")
        for _ in range(self.cell_span):
            self.row.append(value)
            if self.cell_rowspan > 1:
                self.carry[self.next_column] = (value, self.cell_rowspan - 1)
            self.next_column += 1
        self.in_cell = False
        self.cell = []

    def end_row(self) -> None:
        self.end_cell()
        self._take_carry()
        while self.carry and self.next_column in self.carry:
            self._take_carry()
        if any(cell for cell in self.row):
            self.rows.append(self.row)
        self.row = []

    def finish(self, fallback_title: str = "") -> Table | None:
        self.end_row()
        if not self.rows:
            return None
        table = split_header(self.rows, "列")
        if table is None:
            return None
        caption = normalize(" ".join(self.caption)).strip()
        table.title = caption or fallback_title
        return table


class HTMLDocumentParser(HTMLParser):
    """HTML -> sections with headings and structured tables."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.sections: list[Section] = []
        self.title = ""
        self._text: list[str] = []
        self._skip_tag: str | None = None
        self._table: _TableBuilder | None = None
        self._table_depth = 0
        self._heading_level = 0
        self._heading: list[str] = []
        self._last_heading = ""
        self._list_depth = 0
        self._in_title = False
        self._pre_depth = 0

    # -- text helpers ------------------------------------------------------- #
    def _append(self, text: str) -> None:
        if self._table is not None:
            if self._table.in_caption:
                self._table.caption.append(text)
            elif self._table.in_cell:
                self._table.cell.append(text)
            return
        if self._heading_level:
            self._heading.append(text)
            return
        self._text.append(text)

    def _newline(self) -> None:
        if self._table is not None:
            if self._table.in_cell:
                self._table.cell.append(" ")
            elif self._table.in_caption:
                self._table.caption.append(" ")
            return
        if self._heading_level:
            self._heading.append(" ")
            return
        if self._text and self._text[-1] not in {"\n", " "}:
            self._text.append("\n")

    def _flush_text(self) -> None:
        text = normalize("".join(self._text))
        if text:
            self.sections.append(Section(text=text))
        self._text = []

    # -- HTMLParser --------------------------------------------------------- #
    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        tag = tag.lower()
        if self._skip_tag is not None:
            return
        if tag in _SKIP_TAGS:
            if tag not in _VOID_TAGS:
                self._skip_tag = tag
            return
        if tag == "title":
            self._in_title = True
            return
        if tag == "br":
            self._newline()
            return
        if tag == "hr":
            self._newline()
            return
        if tag == "img":
            alt = dict(attrs).get("alt") or ""
            if alt.strip():
                self._append(f"[图片: {alt.strip()}]")
            return
        if tag in _VOID_TAGS:
            return

        if self._table_depth:
            if tag == "table":
                self._table_depth += 1
                return
            if self._table_depth > 1:
                return
            if tag == "tr":
                self._table.start_row()
            elif tag in {"td", "th"}:
                values = dict(attrs)
                try:
                    colspan = int(values.get("colspan") or 1)
                except ValueError:
                    colspan = 1
                try:
                    rowspan = int(values.get("rowspan") or 1)
                except ValueError:
                    rowspan = 1
                self._table.start_cell(colspan, rowspan)
            elif tag == "caption":
                self._table.in_caption = True
            elif tag in _BLOCK_TAGS:
                self._newline()
            return

        if tag == "table":
            self._flush_text()
            self._table = _TableBuilder()
            self._table_depth = 1
            return

        if tag in _HEADINGS:
            self._flush_text()
            self._heading_level = _HEADINGS[tag]
            self._heading = []
            return

        if tag in {"ul", "ol"}:
            self._list_depth += 1
            self._newline()
            return
        if tag == "li":
            indent = "  " * max(0, self._list_depth - 1)
            self._newline()
            self._text.append(f"{indent}- ")
            return
        if tag == "pre":
            self._pre_depth += 1
            self._newline()
            return
        if tag in _BLOCK_TAGS:
            self._newline()

    def handle_endtag(self, tag: str) -> None:
        tag = tag.lower()
        if self._skip_tag is not None:
            if tag == self._skip_tag:
                self._skip_tag = None
            return
        if tag == "title":
            self._in_title = False
            return

        if self._table_depth:
            if tag == "table":
                self._table_depth -= 1
                if self._table_depth == 0 and self._table is not None:
                    table = self._table.finish(self._last_heading)
                    if table is not None and table.rows:
                        self.sections.append(Section(table=table))
                    self._table = None
                return
            if self._table_depth > 1:
                return
            if tag == "tr":
                self._table.end_row()
            elif tag in {"td", "th"}:
                self._table.end_cell()
            elif tag == "caption":
                self._table.in_caption = False
            elif tag in _BLOCK_TAGS:
                self._newline()
            return

        if tag in _HEADINGS and self._heading_level:
            heading = normalize(" ".join(self._heading)).strip()
            level = self._heading_level
            self._heading_level = 0
            self._heading = []
            if heading:
                self._last_heading = heading
                self._text.append("\n" + "#" * level + " " + heading + "\n")
            return

        if tag in {"ul", "ol"}:
            self._list_depth = max(0, self._list_depth - 1)
            self._newline()
            return
        if tag == "li":
            self._newline()
            return
        if tag == "pre":
            self._pre_depth = max(0, self._pre_depth - 1)
            self._newline()
            return
        if tag in _BLOCK_TAGS:
            self._newline()

    def handle_data(self, data: str) -> None:
        if self._skip_tag is not None:
            return
        if self._in_title:
            self.title += data
            return
        if not data:
            return
        if not self._pre_depth:
            data = _WS.sub(" ", data)
        self._append(data)

    def close(self) -> None:
        super().close()
        if self._table is not None:
            table = self._table.finish(self._last_heading)
            if table is not None and table.rows:
                self.sections.append(Section(table=table))
            self._table = None
        self._flush_text()


def parse_html_text(text: str, *, engine: str = "html", source: str = "") -> ParsedDocument:
    parser = HTMLDocumentParser()
    parser.feed(text)
    parser.close()
    if not parser.sections:
        raise ParseError("HTML 中没有可提取的文本")
    return ParsedDocument(
        sections=parser.sections,
        meta={
            "engine": engine,
            "title": normalize(parser.title).strip(),
            "source": source,
        },
    )


def html_to_text(html: str) -> str:
    parser = HTMLDocumentParser()
    parser.feed(html)
    parser.close()
    parts: list[str] = []
    for section in parser.sections:
        if section.table is not None:
            parts.append(section.table.header_line())
            parts.extend(" | ".join(row) for row in section.table.rows)
        elif section.text:
            parts.append(section.text)
    return normalize("\n\n".join(parts))
