"""Structured HTML extraction.

Web pages and EPUB chapters are not plain text: headings carry structure and
tables carry most of the useful facts.  This parser keeps both, skips chrome
(navigation, scripts, forms) and turns every table into a :class:`Table` so the
chunker can repeat its header row in every chunk.
"""

from __future__ import annotations

import re
from difflib import SequenceMatcher
from html.parser import HTMLParser

from .document import ParsedDocument, Section, Table
from .parser_core import ParseError, split_header
from .text import CONTROL_RE, map_compat, normalize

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
_INLINE_TAGS = {
    "a",
    "abbr",
    "b",
    "bdi",
    "bdo",
    "cite",
    "code",
    "data",
    "dfn",
    "em",
    "font",
    "i",
    "kbd",
    "label",
    "mark",
    "q",
    "s",
    "samp",
    "small",
    "span",
    "strong",
    "sub",
    "sup",
    "time",
    "u",
    "var",
}
_WS = re.compile(r"[ \t\r\f\v]+")
_IMAGE_LINE_RE = re.compile(r"^\[图片[:：]\s*(.*)\]\s*$")
_COMPACT_RE = re.compile(r"[\W_]+", re.UNICODE)
_HIDDEN_STYLE_RE = re.compile(r"(?:display\s*:\s*none|visibility\s*:\s*hidden)", re.IGNORECASE)
_NO_SPACE_BEFORE = set("，。、；：！？,.;:!?)]}）】》」』\"'")


_NOISE_ATTR_RE = re.compile(
    r"(?:^|[\s_-])(?:cookie|consent|advert|sponsor|breadcrumb|share|social|popup|modal)(?:$|[\s_-])",
    re.IGNORECASE,
)
_NOISE_ROLES = {"navigation", "banner", "contentinfo", "complementary", "search"}


def _is_hidden(attrs: list[tuple[str, str | None]]) -> bool:
    values = dict(attrs)
    if "hidden" in values:
        return True
    if str(values.get("aria-hidden") or "").strip().lower() == "true":
        return True
    if str(values.get("role") or "").strip().lower() in _NOISE_ROLES:
        return True
    marker = f"{values.get('class') or ''} {values.get('id') or ''}"
    return bool(_NOISE_ATTR_RE.search(marker)) or bool(
        _HIDDEN_STYLE_RE.search(values.get("style") or "")
    )


def _compact(text: str) -> str:
    return _COMPACT_RE.sub("", text).lower()


def _image_alt(line: str) -> str | None:
    match = _IMAGE_LINE_RE.match(line.strip())
    return match.group(1).strip() if match else None


def _section_score(section: Section) -> int:
    if section.table is not None:
        table = section.table
        cells = [cell for row in table.rows for cell in row if cell]
        return len(_compact(table.title + "".join(cells)))
    score = 0
    for line in (section.text or "").split("\n"):
        stripped = line.strip()
        if not stripped or _image_alt(stripped) is not None:
            continue
        score += len(_compact(stripped))
    return score


def _main_text(entries: list[tuple[int | None, Section]], key: int) -> str:
    parts: list[str] = []
    for entry_key, section in entries:
        if entry_key != key:
            continue
        if section.table is not None:
            parts.append(section.table.title)
            parts.extend(section.table.headers)
            for row in section.table.rows:
                parts.extend(row)
        elif section.text:
            parts.append(section.text)
    return _compact("\n".join(parts))


def _select_sections(entries: list[tuple[int | None, Section]]) -> list[Section]:
    """Drop responsive duplicates but keep genuinely distinct main regions."""
    main_ids = sorted({key for key, _ in entries if key is not None})
    if len(main_ids) <= 1:
        return [section for _, section in entries]
    scores = {key: 0 for key in main_ids}
    for key, section in entries:
        if key is not None:
            scores[key] += _section_score(section)
    best = max(main_ids, key=lambda key: scores[key])
    best_text = _main_text(entries, best)
    keep = {best}
    for key in main_ids:
        if key == best:
            continue
        text = _main_text(entries, key)
        if not text or not best_text:
            keep.add(key)
            continue
        shorter, longer = sorted((len(text), len(best_text)))
        similar = (
            shorter / longer >= 0.6
            and SequenceMatcher(None, text, best_text).ratio() >= 0.85
        )
        if not similar:
            keep.add(key)
    return [section for key, section in entries if key is None or key in keep]


def _similar_alt(left: str, right: str) -> bool:
    if not left or not right:
        return False
    shorter, longer = sorted((len(left), len(right)))
    if shorter / longer < 0.6:
        return False
    return SequenceMatcher(None, left, right).ratio() >= 0.85


def _dedupe_image_alts(sections: list[Section], title: str = "") -> list[Section]:
    """Drop image alt text that repeats the page's visible text."""
    existing_lines: list[str] = []
    for section in sections:
        if section.table is not None:
            table = section.table
            existing_lines.append(_compact(table.title))
            existing_lines.extend(_compact(cell) for cell in table.headers)
            for row in table.rows:
                existing_lines.extend(_compact(cell) for cell in row)
            continue
        for line in (section.text or "").split("\n"):
            if line.strip() and _image_alt(line) is None:
                existing_lines.append(_compact(line))
    existing_lines = [line for line in existing_lines if line]
    combined = _compact(title) + "".join(existing_lines)
    seen_alts: set[str] = set()
    result: list[Section] = []

    for section in sections:
        if section.table is not None:
            result.append(section)
            continue
        text = section.text or ""
        if "[图片" not in text:
            result.append(section)
            continue
        kept: list[str] = []
        for line in text.split("\n"):
            alt = _image_alt(line)
            if alt is None:
                kept.append(line)
                continue
            compact = _compact(alt)
            if len(compact) < 4:
                kept.append(line)
                continue
            duplicate = compact in seen_alts or compact in combined
            if not duplicate:
                duplicate = any(_similar_alt(compact, existing) for existing in existing_lines)
            seen_alts.add(compact)
            if duplicate:
                continue
            kept.append(line)
        cleaned = normalize("\n".join(kept))
        if cleaned:
            result.append(
                Section(text=cleaned, page=section.page, bbox=section.bbox, meta=section.meta)
            )
    return result


def _normalize_pre(text: str) -> str:
    """Clean a <pre> block while preserving indentation and internal spacing."""
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    text = CONTROL_RE.sub(" ", text).replace("\u200b", "").replace("\ufeff", "")
    text = map_compat(text)
    lines = [line.rstrip() for line in text.split("\n")]
    while lines and not lines[0].strip():
        lines.pop(0)
    while lines and not lines[-1].strip():
        lines.pop()
    return "\n".join(lines)


def _apply_ocr_updates(sections: list[Section], ocr_texts: list[str]) -> list[Section]:
    """Replace a shortened layout paragraph with the fuller OCR text of its image."""
    if not ocr_texts:
        return sections
    used: set[int] = set()
    result: list[Section] = []
    for section in sections:
        if section.table is not None or not section.text:
            result.append(section)
            continue
        if (section.text or "").lstrip().startswith("```"):
            result.append(section)
            continue
        lines = section.text.split("\n")
        heading_lines = [line for line in lines if line.strip().startswith("#")]
        body_lines = [
            line.strip()
            for line in lines
            if line.strip() and not line.strip().startswith("#")
        ]
        if not body_lines:
            result.append(section)
            continue
        body_compact = _compact("".join(body_lines))
        heading_compacts = {
            _compact(line.lstrip("#").strip()) for line in heading_lines
        }
        best: tuple[float, int, list[str]] | None = None
        for index, ocr in enumerate(ocr_texts):
            if index in used:
                continue
            ocr_lines = [line.strip() for line in ocr.split("\n") if line.strip()]
            if len(ocr_lines) >= 2 and heading_compacts:
                if _compact(ocr_lines[0]) in heading_compacts:
                    ocr_lines = ocr_lines[1:]
            ocr_compact = _compact("".join(ocr_lines))
            if len(ocr_compact) < len(body_compact) or ocr_compact == body_compact:
                continue
            ratio = SequenceMatcher(None, ocr_compact, body_compact).ratio()
            if (
                ratio >= 0.6
                and (best is None or ratio > best[0])
            ):
                best = (ratio, index, ocr_lines)
        if best is None:
            result.append(section)
            continue
        _, index, ocr_lines = best
        used.add(index)
        new_lines = heading_lines[:]
        if new_lines:
            new_lines.append("")
        new_lines.extend(ocr_lines)
        result.append(
            Section(
                text="\n".join(new_lines),
                page=section.page,
                bbox=section.bbox,
                meta=section.meta,
            )
        )
    return result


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
        self._entries: list[tuple[int | None, Section]] = []
        self._text: list[str] = []
        self._skip_tag: str | None = None
        self._skip_depth = 0
        self._table: _TableBuilder | None = None
        self._table_depth = 0
        self._heading_level = 0
        self._heading: list[str] = []
        self._last_heading = ""
        self._list_depth = 0
        self._list_stack: list[list[object]] = []
        self._link_stack: list[str] = []
        self._in_title = False
        self._pre_depth = 0
        self._pre_text: list[str] = []
        self._main_depth = 0
        self._main_index: int | None = None
        self._next_main = 0
        self._inline_gap = False
        self._ocr_texts: list[str] = []

    # -- text helpers ------------------------------------------------------- #
    def _emit(self, section: Section) -> None:
        self._entries.append((self._main_index, section))

    def _append_target(self, buffer: list[str], text: str) -> None:
        if self._inline_gap:
            self._inline_gap = False
            last = ""
            for chunk in reversed(buffer):
                if chunk:
                    last = chunk[-1]
                    break
            first = text[:1]
            if (
                last
                and first
                and last.isascii()
                and last.isalnum()
                and not first.isspace()
                and first not in _NO_SPACE_BEFORE
            ):
                buffer.append(" ")
        buffer.append(text)

    def _append(self, text: str) -> None:
        if self._table is not None:
            if self._table.in_caption:
                self._append_target(self._table.caption, text)
            elif self._table.in_cell:
                self._append_target(self._table.cell, text)
            return
        if self._heading_level:
            self._append_target(self._heading, text)
            return
        self._append_target(self._text, text)

    def _newline(self) -> None:
        self._inline_gap = False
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
        self._inline_gap = False
        text = normalize("".join(self._text))
        if text:
            self._emit(Section(text=text))
        self._text = []

    # -- HTMLParser --------------------------------------------------------- #
    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        tag = tag.lower()
        if self._skip_tag is not None:
            if tag == self._skip_tag and tag not in _VOID_TAGS:
                self._skip_depth += 1
            return
        if tag in _SKIP_TAGS or _is_hidden(attrs):
            if tag not in _VOID_TAGS:
                self._skip_tag = tag
                self._skip_depth = 1
                self._inline_gap = False
            return
        if self._pre_depth:
            if tag == "pre":
                self._pre_depth += 1
            elif tag == "br":
                self._pre_text.append("\n")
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
        if tag == "a":
            values = dict(attrs)
            href = (values.get("href") or "").strip()
            self._link_stack.append(
                href if href.lower().startswith(("http://", "https://")) else ""
            )
            return
        if tag == "img":
            values = dict(attrs)
            ocr_text = normalize(values.get("data-lamplume-ocr") or "").strip()
            if ocr_text:
                self._ocr_texts.append(ocr_text)
                self._newline()
                self._append(ocr_text)
                self._newline()
                return
            alt = values.get("alt") or ""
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

        if tag == "main":
            self._flush_text()
            if self._main_depth == 0:
                self._main_index = self._next_main
                self._next_main += 1
            self._main_depth += 1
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
            self._list_stack.append([tag, 0])
            self._newline()
            return
        if tag == "li":
            indent = "  " * max(0, self._list_depth - 1)
            self._newline()
            prefix = "- "
            if self._list_stack and self._list_stack[-1][0] == "ol":
                self._list_stack[-1][1] = int(self._list_stack[-1][1]) + 1
                prefix = f"{self._list_stack[-1][1]}. "
            self._text.append(f"{indent}{prefix}")
            return
        if tag == "pre":
            self._flush_text()
            self._pre_depth += 1
            self._pre_text = []
            return
        if tag in _BLOCK_TAGS:
            self._newline()

    def handle_endtag(self, tag: str) -> None:
        tag = tag.lower()
        if self._skip_tag is not None:
            if tag == self._skip_tag and tag not in _VOID_TAGS:
                self._skip_depth -= 1
                if self._skip_depth <= 0:
                    self._skip_tag = None
                    self._skip_depth = 0
            return
        if self._pre_depth:
            if tag == "pre":
                self._pre_depth -= 1
                if self._pre_depth == 0:
                    cleaned = _normalize_pre("".join(self._pre_text))
                    self._pre_text = []
                    if cleaned:
                        fence = "~~~~" if "```" in cleaned else "```"
                        self._emit(Section(text=f"{fence}\n{cleaned}\n{fence}"))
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
                        self._emit(Section(table=table))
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

        if tag == "main":
            self._flush_text()
            if self._main_depth > 0:
                self._main_depth -= 1
                if self._main_depth == 0:
                    self._main_index = None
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

        if tag == "a":
            href = self._link_stack.pop() if self._link_stack else ""
            if href:
                self._append(f" ({href})")
            self._inline_gap = True
            return
        if tag in {"ul", "ol"}:
            self._list_depth = max(0, self._list_depth - 1)
            if self._list_stack:
                self._list_stack.pop()
            self._newline()
            return
        if tag == "li":
            self._newline()
            return
        if tag in _INLINE_TAGS:
            self._inline_gap = True
            return
        if tag in _BLOCK_TAGS:
            self._newline()

    def handle_data(self, data: str) -> None:
        if self._skip_tag is not None:
            return
        if self._pre_depth:
            self._pre_text.append(data)
            return
        if self._in_title:
            self.title += data
            return
        if not data:
            return
        data = _WS.sub(" ", data)
        self._append(data)

    def close(self) -> None:
        super().close()
        if self._table is not None:
            table = self._table.finish(self._last_heading)
            if table is not None and table.rows:
                self._emit(Section(table=table))
            self._table = None
        self._flush_text()
        self.sections = _apply_ocr_updates(
            _select_sections(self._entries), self._ocr_texts
        )


def parse_html_text(text: str, *, engine: str = "html", source: str = "") -> ParsedDocument:
    parser = HTMLDocumentParser()
    parser.feed(text)
    parser.close()
    title = normalize(parser.title).strip()
    sections = _dedupe_image_alts(parser.sections, title)
    if not sections:
        raise ParseError("HTML 中没有可提取的文本")
    return ParsedDocument(
        sections=sections,
        meta={
            "engine": engine,
            "title": title,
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
