"""File parsers.

A parsed document is a list of :class:`Section` objects in original order.
A section is either free text (with an optional page number) or a structured
table, so the chunker can keep table headers attached to every row chunk.

Parsers are pluggable: register a :class:`ParserSpec` with
:func:`register_parser` and it becomes available to ``parse_file`` and the
upload validator automatically.  The registry and format sniffing live in
:mod:`lamplume.services.parser_core`; extra personal-knowledge-base formats
(EPUB, RTF, OpenDocument, JSON, notebooks, subtitles, images) are registered
from :mod:`lamplume.services.parsing_extra`.
"""

from __future__ import annotations

import csv
import io
import logging
import re
import shutil
import statistics
import subprocess
import tempfile
from collections import Counter
from dataclasses import dataclass
from datetime import date, datetime
from email import policy as email_policy
from email.parser import BytesParser
from pathlib import Path
from typing import Any, Iterator

from ..config import get_settings
from .document import ParsedDocument, Section, Table
from .html_doc import html_to_text, parse_html_text
from .markdown_doc import parse_markdown
from .ocr import ocr_available, ocr_image, ocr_status
from .parser_core import (
    MAX_TABLE_ROWS,
    ParseError,
    ParserSpec,
    decode_html_bytes,
    detect_extension,
    detect_extension_from_bytes,
    format_catalog,
    parse_file,
    read_text,
    register_parser,
    split_header,
    supported_extensions,
)
from .pdf_text import (
    clean_text,
    detect_boilerplate,
    guess_text_headings,
    heading_key,
    mark_headings,
    reflow,
    strip_boilerplate,
)
from .text import join_inline, map_compat, normalize

logger = logging.getLogger(__name__)

_QUOTE_START = re.compile(
    r"^(-{2,}\s*(Original Message|原始邮件)\s*-{2,}"
    r"|在\s*.+写道[:：]"
    r"|On\s.+wrote:"
    r"|From:\s.+)",
    re.IGNORECASE,
)

# Backwards-compatible aliases used by the parsers below.
_split_header = split_header
_read_text = read_text


# --------------------------------------------------------------------------- #
# plain text like formats
# --------------------------------------------------------------------------- #
def _parse_text(path: Path) -> ParsedDocument:
    text = normalize(_read_text(path))
    if not text:
        raise ParseError("文件内容为空")
    return ParsedDocument(sections=[Section(text=text)], meta={"engine": "text"})


def _parse_markdown(path: Path) -> ParsedDocument:
    return parse_markdown(path)


def _parse_csv(path: Path) -> ParsedDocument:
    text = _read_text(path)
    delimiter = "\t" if path.suffix.lower() in {".tsv", ".tab"} else ","
    if delimiter == ",":
        try:
            dialect = csv.Sniffer().sniff(text[:8192], delimiters=",;\t|")
            delimiter = dialect.delimiter
        except csv.Error:
            delimiter = ","
    reader = csv.reader(io.StringIO(text), delimiter=delimiter)
    rows: list[list[str]] = []
    truncated = False
    for index, row in enumerate(reader):
        if index >= MAX_TABLE_ROWS:
            truncated = True
            break
        if any(cell.strip() for cell in row):
            rows.append(row)

    table = _split_header(rows, "列")
    if table is None:
        raise ParseError("CSV 中没有可读取的行")
    table.title = path.stem
    meta: dict[str, Any] = {
        "engine": "csv",
        "rows": len(table.rows),
        "delimiter": delimiter,
    }
    if truncated:
        meta["truncated"] = True
        meta["row_limit"] = MAX_TABLE_ROWS
    return ParsedDocument(
        sections=[Section(table=table)],
        meta=meta,
    )


def _parse_html(path: Path) -> ParsedDocument:
    return parse_html_text(
        decode_html_bytes(path.read_bytes()), engine="html", source=path.name
    )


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
            try:
                return _parse_pdf_pdfplumber(path)
            except ParseError:
                if engine == "pdfplumber":
                    raise
                logger.info("pdfplumber 解析失败，回退到 pypdf", exc_info=True)
    return _parse_pdf_pypdf(path)


_LINK_URI_PREFIXES = ("http://", "https://")


def _page_links(page) -> list[tuple[tuple[float, float, float, float], str]]:
    """Return external hyperlink annotations as ``(rect, uri)`` pairs."""
    try:
        annots = page.annots
    except Exception:  # noqa: BLE001 - annotations are best effort
        return []
    links: list[tuple[tuple[float, float, float, float], str]] = []
    for annot in annots or []:
        uri = annot.get("uri")
        if not isinstance(uri, str):
            continue
        uri = uri.strip()
        if not uri.lower().startswith(_LINK_URI_PREFIXES):
            continue
        try:
            rect = (
                float(annot["x0"]),
                float(annot["top"]),
                float(annot["x1"]),
                float(annot["bottom"]),
            )
        except (KeyError, TypeError, ValueError):
            continue
        if rect[2] <= rect[0] or rect[3] <= rect[1]:
            continue
        links.append((rect, uri))
    return links


def _char_link_uri(char: dict[str, Any], links) -> str | None:
    try:
        cx = (float(char["x0"]) + float(char["x1"])) / 2
        cy = (float(char["top"]) + float(char["bottom"])) / 2
    except (KeyError, TypeError, ValueError):
        return None
    for (x0, top, x1, bottom), uri in links:
        if x0 - 1 <= cx <= x1 + 1 and top - 1 <= cy <= bottom + 1:
            return uri
    return None


def _escape_link_label(label: str) -> str:
    return label.replace("\\", "\\\\").replace("[", "\\[").replace("]", "\\]")


def _encode_link_uri(uri: str) -> str:
    return re.sub(r"[\s()]", lambda match: f"%{ord(match.group(0)):02X}", uri)


def _line_with_links(line: dict[str, Any], links) -> str:
    """Wrap the characters covered by link annotations in Markdown links."""
    text = str(line.get("text") or "")
    chars = line.get("chars") or []
    if not text or not chars:
        return text

    spans: list[list[Any]] = []  # [start, end, uri]
    cursor = 0
    for char in chars:
        token = str(char.get("text") or "")
        if not token:
            continue
        start = text.find(token, cursor)
        if start < 0:
            continue
        end = start + len(token)
        cursor = end
        uri = _char_link_uri(char, links)
        if uri is None:
            continue
        if spans and spans[-1][2] == uri and spans[-1][1] == start:
            spans[-1][1] = end
        else:
            spans.append([start, end, uri])

    if not spans:
        return text

    # Some PDFs emit one link span per word. Merge a run of three or more
    # spans that share a URI and are separated only by whitespace back into a
    # single readable link here; two-span runs (names/anchors split per word)
    # are merged later by ``_merge_adjacent_links`` once line reflow is done.
    grouped: list[list[Any]] = []
    index = 0
    while index < len(spans):
        end = index + 1
        while (
            end < len(spans)
            and spans[end][2] == spans[index][2]
            and not text[spans[end - 1][1] : spans[end][0]].strip()
        ):
            end += 1
        if end - index >= 3:
            grouped.append([spans[index][0], spans[end - 1][1], spans[index][2]])
        else:
            grouped.extend(spans[index:end])
        index = end
    spans = grouped

    parts: list[str] = []
    last = 0
    for start, end, uri in spans:
        parts.append(text[last:start])
        label = text[start:end].strip()
        parts.append(
            f"[{_escape_link_label(label)}]({_encode_link_uri(uri)})"
            if label
            else text[start:end]
        )
        last = end
    parts.append(text[last:])
    return "".join(parts)


_LINK_SPAN_RE = re.compile(r"\[((?:\\.|[^\]\\\n])+)\]\((https?://[^)\s]+)\)")
_MD_ESCAPE_RE = re.compile(r"\\([\\\[\]])")
_MONTH_NAME = (
    r"(?:Jan(?:uary)?|Feb(?:ruary)?|Mar(?:ch)?|Apr(?:il)?|May|Jun(?:e)?"
    r"|Jul(?:y)?|Aug(?:ust)?|Sep(?:t(?:ember)?)?|Oct(?:ober)?|Nov(?:ember)?"
    r"|Dec(?:ember)?)"
)
_COMMENT_AUTHOR_RE = re.compile(
    r"^(?P<name>.+?)\s*(?:发表|posted)\s*[：:]\s*(?P<rest>.*)$", re.IGNORECASE
)
_COMMENT_DATE_RE = re.compile(
    rf"^(?:"
    rf"\d{{1,2}}\s*月\s*\d{{1,2}}\s*[,，]?\s*\d{{4}}"
    rf"|\d{{4}}\s*年\s*\d{{1,2}}\s*月(?:\s*\d{{1,2}}\s*日)?"
    rf"|{_MONTH_NAME}\.?\s+\d{{1,2}}(?:st|nd|rd|th)?(?:,?\s+\d{{4}})?"
    rf"|\d{{1,2}}\s+{_MONTH_NAME}\.?(?:,?\s+\d{{4}})?"
    rf"|\d{{4}}[-/.]\d{{1,2}}[-/.]\d{{1,2}}"
    rf")(?:\s+\d{{1,2}}:\d{{2}}(?::\d{{2}})?)?$",
    re.IGNORECASE,
)


def _merge_adjacent_links(text: str) -> str:
    """Merge consecutive equal-URI Markdown links split across spans/lines."""
    if "](" not in text:
        return text
    matches = list(_LINK_SPAN_RE.finditer(text))
    if len(matches) < 2:
        return text
    out: list[str] = []
    position = 0
    index = 0
    while index < len(matches):
        current = matches[index]
        label, uri, end = current.group(1), current.group(2), current.end()
        next_index = index + 1
        while next_index < len(matches):
            candidate = matches[next_index]
            gap = text[end : candidate.start()]
            followed_by_word = (
                candidate.end() < len(text)
                and text[candidate.end()].isalnum()
                and candidate.group(1)[-1:].isalnum()
            )
            if (
                candidate.group(2) != uri
                or gap.strip()
                or gap.count("\n") > 1
                or followed_by_word
            ):
                break
            if gap:
                label = label.rstrip() + " " + candidate.group(1).lstrip()
            else:
                label += candidate.group(1)
            end = candidate.end()
            next_index += 1
        out.append(text[position : current.start()])
        out.append(f"[{label}]({uri})")
        position = end
        index = next_index
    out.append(text[position:])
    return "".join(out)


def _plain_comment_author(raw: str) -> str:
    label = re.sub(r"^#{1,6}\s*", "", raw)
    label = _LINK_SPAN_RE.sub(lambda match: match.group(1), label)
    label = _MD_ESCAPE_RE.sub(r"\1", label)
    return re.sub(r"\s+", " ", label).strip()


def _annotate_comment_blocks(text: str) -> str:
    """Turn ``Author 发表：`` + date headers into per-comment Markdown headings.

    Confluence exports all comments as one flat section; without this, token
    chunking cuts between an author header and the comment body and leaves
    orphan chunks with no retrievable content. Each comment gets its own level-3
    heading so every chunk repeats its author/date in the heading prefix.
    """
    lowered = text.lower()
    if "发表" not in text and "posted" not in lowered:
        return text
    lines = text.split("\n")
    out: list[str] = []
    fence = ""
    index = 0
    while index < len(lines):
        line = lines[index]
        stripped = line.strip()
        if fence:
            out.append(line)
            if stripped.startswith(fence[0] * len(fence)):
                fence = ""
            index += 1
            continue
        fence_match = re.match(r"^(`{3,}|~{3,})", stripped)
        if fence_match:
            fence = fence_match.group(1)
            out.append(line)
            index += 1
            continue
        author_match = _COMMENT_AUTHOR_RE.match(stripped)
        if author_match:
            date = author_match.group("rest").strip()
            next_index = index + 1
            if not date:
                date_index = index + 1
                while date_index < len(lines) and not lines[date_index].strip():
                    date_index += 1
                if date_index < len(lines):
                    date = lines[date_index].strip()
                    next_index = date_index + 1
            if date and _COMMENT_DATE_RE.match(date):
                name = _plain_comment_author(author_match.group("name"))
                if name and len(name) <= 80:
                    if out and out[-1].strip():
                        out.append("")
                    out.append(f"### {name} · {date}")
                    out.append("")
                    index = next_index
                    while index < len(lines) and not lines[index].strip():
                        index += 1
                    continue
        out.append(line)
        index += 1
    return "\n".join(out)


_BOLD_FONT_RE = re.compile(r"(bold|black|semibold|heavy)", re.IGNORECASE)
_MONO_FONT_RE = re.compile(
    r"(consol|courier|mono|menlo|inconsolata|sourcecodepro|fixed)", re.IGNORECASE
)
_META_HINTS = ("发表：", "创建者：", "上次更新者：", "更新时间：")
_HEADING_END = ("。", "！", "？", "；", "!", "?", ";", "，", ",", ".")
_COMMENT_HEADING_RE = re.compile(r"^\d+\s*(?:条?评论|comments?)$", re.IGNORECASE)
_NOISE_LINE_RE = re.compile(r"^(?:无标签|no labels?)$", re.IGNORECASE)


def _is_meta_line(plain: str) -> bool:
    normalized = map_compat(plain)
    return any(hint in normalized for hint in _META_HINTS)


def _is_page_info_line(plain: str) -> bool:
    """Confluence page-info bar: creator, last editor and update time."""
    normalized = map_compat(plain)
    return sum(1 for hint in _META_HINTS if hint in normalized) >= 2


def _is_icon_char(char: dict[str, Any], token: str) -> bool:
    font = str(char.get("fontname") or "").lower()
    if "icon" in font:
        return True
    return any(0xE000 <= ord(value) <= 0xF8FF for value in token)


def _color_is_blue(color: Any) -> bool:
    if not isinstance(color, (list, tuple)) or len(color) < 3:
        return False
    try:
        red, green, blue = (float(value) for value in color[:3])
    except (TypeError, ValueError):
        return False
    return blue >= 0.55 and blue - red >= 0.2 and blue >= green + 0.1


def _color_is_white(color: Any) -> bool:
    if not isinstance(color, (list, tuple)) or len(color) < 3:
        return False
    try:
        return all(float(value) >= 0.98 for value in color[:3])
    except (TypeError, ValueError):
        return False


def _small_shape_anchors(page) -> list[tuple[float, float]]:
    anchors: list[tuple[float, float]] = []
    for attribute in ("curves", "rects"):
        try:
            shapes = getattr(page, attribute) or []
        except Exception:  # noqa: BLE001 - shapes are best effort
            shapes = []
        for shape in shapes:
            try:
                x0, x1 = float(shape["x0"]), float(shape["x1"])
                top, bottom = float(shape["top"]), float(shape["bottom"])
            except (KeyError, TypeError, ValueError):
                continue
            width, height = x1 - x0, bottom - top
            if not (0 < width <= 8 and 0 < height <= 8 and width * height >= 0.5):
                continue
            fill_color = shape.get("non_stroking_color")
            stroke_color = shape.get("stroking_color")
            if _color_is_white(fill_color) and _color_is_white(stroke_color):
                continue
            anchors.append(((x0 + x1) / 2, (top + bottom) / 2))
    return anchors


def _layout_lines(page, links) -> list[dict[str, Any]]:
    try:
        raw_lines = page.extract_text_lines(strip=False)
    except Exception:  # noqa: BLE001 - fall back to plain text
        return []

    lines: list[dict[str, Any]] = []
    for raw in raw_lines:
        chars = raw.get("chars") or []
        valid: list[dict[str, Any]] = []
        has_icon = False
        for char in chars:
            token = str(char.get("text") or "")
            if not token:
                continue
            if _is_icon_char(char, token):
                has_icon = True
                continue
            valid.append(char)
        text = re.sub(r"[\ue000-\uf8ff]", "", str(raw.get("text") or ""))
        if not text.strip() or not valid:
            continue
        if _NOISE_LINE_RE.match(map_compat(text).strip()):
            continue
        if _is_page_info_line(text):
            continue
        if has_icon and _is_meta_line(text):
            text = re.sub(r"\s*Add Approval\s*$", "", text)

        sizes: Counter[float] = Counter()
        bold = mono = blue = total = 0
        for char in valid:
            token = str(char.get("text") or "")
            weight = len(token.strip())
            if not weight:
                continue
            total += weight
            try:
                sizes[round(float(char.get("size") or 0), 1)] += weight
            except (TypeError, ValueError):
                pass
            font = str(char.get("fontname") or "").lower()
            if _BOLD_FONT_RE.search(font):
                bold += weight
            if _MONO_FONT_RE.search(font):
                mono += weight
            if _color_is_blue(char.get("non_stroking_color")):
                blue += weight
        if not total or not sizes:
            continue
        try:
            x0, x1 = float(raw["x0"]), float(raw["x1"])
            top, bottom = float(raw["top"]), float(raw["bottom"])
        except (KeyError, TypeError, ValueError):
            continue

        line = {
            "plain": text.strip(),
            "linked": _line_with_links({**raw, "text": text, "chars": valid}, links),
            "x0": x0,
            "x1": x1,
            "top": top,
            "bottom": bottom,
            "size": sizes.most_common(1)[0][0],
            "sizes": sizes,
            "bold": bold / total,
            "mono": mono / total >= 0.6,
            "blue": blue / total,
            "has_icon": has_icon,
        }
        lines.append(line)

    # A tiny severity badge can be emitted as its own line overlapping the heading.
    merged: list[dict[str, Any]] = []
    for line in lines:
        if merged:
            prev = merged[-1]
            overlap = min(prev["bottom"], line["bottom"]) - max(
                prev["top"], line["top"]
            )
            if (
                overlap > 0
                and line["size"] < prev["size"] * 0.75
                and line["x0"] >= prev["x1"] - 2
                and len(line["plain"]) <= 24
            ):
                addition = line["plain"].strip()
                prev["plain"] = f"{prev['plain'].rstrip()} {addition}".strip()
                prev["linked"] = f"{prev['linked'].rstrip()} {addition}".strip()
                prev["x1"] = max(prev["x1"], line["x1"])
                continue
        merged.append(line)
    return merged


def _body_font_size(lines: list[dict[str, Any]]) -> float:
    weighted: Counter[float] = Counter()
    for line in lines:
        if line["mono"] or line["has_icon"]:
            continue
        weighted.update(line["sizes"])
    if not weighted:
        for line in lines:
            weighted.update(line["sizes"])
    return weighted.most_common(1)[0][0] if weighted else 0.0


def _left_margin(lines: list[dict[str, Any]]) -> float:
    positions = Counter(
        round(line["x0"])
        for line in lines
        if not line["mono"] and not line["has_icon"]
    )
    if not positions:
        positions = Counter(round(line["x0"]) for line in lines)
    return float(positions.most_common(1)[0][0]) if positions else 0.0


def _drop_outline_lines(lines: list[dict[str, Any]], margin: float) -> list[dict[str, Any]]:
    """Drop Confluence/HTML-style blue outline/TOC blocks indented from body text."""
    def is_outline(line: dict[str, Any]) -> bool:
        return (
            not line["mono"]
            and line["blue"] >= 0.6
            and line["x0"] > margin + 10
            and not line["plain"].endswith(_HEADING_END)
            and not _is_meta_line(line["plain"])
            and 2 <= len(line["plain"]) <= 100
        )

    dropped: set[int] = set()
    index = 0
    while index < len(lines):
        if not is_outline(lines[index]):
            index += 1
            continue
        end = index
        while end < len(lines) and is_outline(lines[end]):
            end += 1
        if end - index >= 4:
            dropped.update(range(index, end))
        index = end
    return [line for idx, line in enumerate(lines) if idx not in dropped]


def _heading_level(line: dict[str, Any], body_size: float, margin: float) -> int:
    plain = line["plain"].strip()
    if (
        not plain
        or line["mono"]
        or line["has_icon"]
        or line["bullet"]
        or len(plain) < 2
        or len(plain) > 100
        or plain.endswith(_HEADING_END)
        or _is_meta_line(plain)
    ):
        return 0
    if _COMMENT_HEADING_RE.match(plain):
        # The comments block is a top-level section, not a child of References.
        return 2
    ratio = line["size"] / body_size if body_size else 1.0
    if ratio >= 1.25 and line["size"] - body_size >= 0.8:
        if ratio >= 1.85:
            return 1
        if ratio >= 1.55:
            return 2
        return 3
    if (
        line["bold"] >= 0.75
        and line["size"] >= body_size * 0.95
        and len(plain) <= 60
        and line["x0"] <= margin + 8
    ):
        return 4
    return 0


def _has_bullet(line: dict[str, Any], anchors) -> bool:
    for cx, cy in anchors:
        if (
            line["top"] - 1 <= cy <= line["bottom"] + 1
            and line["x0"] - 22 <= cx <= line["x0"] - 1
        ):
            return True
    return False


def _guess_code_language(code: str) -> str:
    lowered = code.lower()
    if (
        "#include" in lowered
        or "std::" in lowered
        or "createfile" in lowered
        or "loadlibrary" in lowered
        or "winapi" in lowered
        or "tchar" in lowered
        or "dllmain" in lowered
        or "getmodulefilename" in lowered
        or "closehandle" in lowered
    ):
        return "cpp"
    if (
        "system." in lowered
        or "dllimport" in lowered
        or "assembly:" in lowered
        or "console." in lowered
        or "new system." in lowered
    ):
        return "csharp"
    return "text"


def _render_code_group(group: list[dict[str, Any]]) -> list[str]:
    if not group:
        return []
    base_x0 = min(line["x0"] for line in group)
    size = statistics.median(line["size"] for line in group) or 7.0
    char_width = max(2.5, size * 0.6)
    gaps = [
        right["top"] - left["bottom"]
        for left, right in zip(group, group[1:])
        if right["top"] >= left["bottom"]
    ]
    median_gap = statistics.median(gaps) if gaps else size * 0.6

    rendered: list[str] = []
    previous = None
    for line in group:
        if previous is not None:
            gap = line["top"] - previous["bottom"]
            if gap > max(median_gap * 1.8, size * 0.8):
                blanks = max(1, min(3, int(round(gap / max(median_gap, 0.1))) - 1))
                rendered.extend([""] * blanks)
        indent = max(0, min(20, int(round((line["x0"] - base_x0) / char_width))))
        rendered.append(" " * indent + line["plain"].rstrip())
        previous = line

    code = "\n".join(rendered)
    language = _guess_code_language(code)
    marker = "````" if "```" in code else "```"
    return [f"{marker}{language}", *rendered, marker]


def _render_layout(lines: list[dict[str, Any]], anchors) -> str:
    if not lines:
        return ""
    body_size = _body_font_size(lines)
    margin = _left_margin(lines)
    lines = _drop_outline_lines(lines, margin)
    if not lines:
        return ""
    previous_heading_level = 0
    for line in lines:
        line["bullet"] = bool(
            not line["mono"]
            and not _is_meta_line(line["plain"])
            and _has_bullet(line, anchors)
        )
        level = _heading_level(line, body_size, margin)
        if level:
            # Avoid orphan jumps such as ``# title`` followed by ``#### intro``:
            # a heading may only descend one level at a time.
            if previous_heading_level and level > previous_heading_level + 1:
                level = previous_heading_level + 1
            previous_heading_level = level
        line["level"] = level

    # A long heading (most often the document title) wraps onto the next visual
    # line. Keep it as one heading instead of turning the tail into a new
    # section heading such as ``# 版）``.
    merged_lines: list[dict[str, Any]] = []
    for line in lines:
        if line["level"] and merged_lines:
            previous = merged_lines[-1]
            gap = line["top"] - previous["bottom"]
            if (
                previous["level"] == line["level"]
                and not previous["mono"]
                and not line["mono"]
                and abs(previous["size"] - line["size"]) < 0.4
                and abs(previous["x0"] - line["x0"]) <= 6
                and -1 <= gap <= max(previous["size"] * 0.75, 2.0)
                and len(previous["plain"].strip()) <= 60
                and len(line["plain"].strip()) <= 12
            ):
                separator = join_inline(previous["plain"][-1], line["plain"][0])
                previous["plain"] = (
                    previous["plain"].rstrip() + separator + line["plain"].strip()
                )
                link_separator = join_inline(previous["linked"][-1], line["linked"][0])
                previous["linked"] = (
                    previous["linked"].rstrip() + link_separator + line["linked"].strip()
                )
                previous["x1"] = max(previous["x1"], line["x1"])
                previous["bottom"] = max(previous["bottom"], line["bottom"])
                previous["sizes"].update(line["sizes"])
                continue
        merged_lines.append(line)
    lines = merged_lines

    gaps: list[float] = []
    for left, right in zip(lines, lines[1:]):
        if left["mono"] or right["mono"] or left["level"] or right["level"]:
            continue
        if abs(left["x0"] - right["x0"]) <= 6 and abs(left["size"] - right["size"]) < 0.4:
            gap = right["top"] - left["bottom"]
            if gap >= -1:
                gaps.append(max(0.0, gap))
    median_gap = statistics.median(gaps) if gaps else 0.0
    heights = [
        line["bottom"] - line["top"]
        for line in lines
        if line["bottom"] > line["top"]
    ]
    median_height = statistics.median(heights) if heights else 0.0
    gap_threshold = max(median_gap * 1.8, median_height * 0.35, 2.0)

    # Split a run of monospace lines into separate blocks when there is a large
    # vertical gap (two code snippets with different languages, for example).
    blocks: list[tuple[str, Any]] = []
    index = 0
    while index < len(lines):
        line = lines[index]
        if not line["mono"]:
            blocks.append(("text", line))
            index += 1
            continue
        run = [line]
        end = index + 1
        while end < len(lines) and lines[end]["mono"]:
            run.append(lines[end])
            end += 1
        run_gaps = [
            right["top"] - left["bottom"]
            for left, right in zip(run, run[1:])
            if right["top"] >= left["bottom"]
        ]
        run_median = statistics.median(run_gaps) if run_gaps else 0.0
        run_heights = [
            item["bottom"] - item["top"]
            for item in run
            if item["bottom"] > item["top"]
        ]
        run_height = statistics.median(run_heights) if run_heights else 0.0
        split_threshold = max(run_median * 4.0, run_height * 1.5, 18.0)
        current: list[dict[str, Any]] = []
        for item in run:
            if current:
                gap = item["top"] - current[-1]["bottom"]
                if gap > split_threshold:
                    blocks.append(("code", current))
                    current = []
            current.append(item)
        if current:
            blocks.append(("code", current))
        index = end

    out: list[str] = []
    previous = None
    previous_was_code = False
    for kind, payload in blocks:
        if kind == "code":
            if out and out[-1] != "":
                out.append("")
            out.extend(_render_code_group(payload))
            out.append("")
            previous = None
            previous_was_code = True
            continue
        line = payload
        if out and previous is not None:
            need_blank = False
            if previous_was_code or previous["level"] or line["level"]:
                need_blank = True
            elif line["bullet"]:
                need_blank = True
            elif abs(line["x0"] - previous["x0"]) > 6.0:
                need_blank = True
            elif abs(line["size"] - previous["size"]) >= 0.4:
                need_blank = True
            elif line["top"] - previous["bottom"] > gap_threshold:
                need_blank = True
            if need_blank and out and out[-1] != "":
                out.append("")
        if line["level"]:
            out.append("#" * min(line["level"], 6) + " " + line["plain"].strip())
        else:
            text = line["linked"].strip()
            if line["bullet"]:
                text = "- " + text
            out.append(text)
        previous = line
        previous_was_code = False
    while out and not out[-1].strip():
        out.pop()
    return "\n".join(out)


def _region_text(page) -> str:
    links = _page_links(page)
    try:
        lines = _layout_lines(page, links)
    except Exception:  # noqa: BLE001 - fall back to plain text
        lines = []
    if lines:
        anchors = _small_shape_anchors(page)
        rendered = _render_layout(lines, anchors)
        if rendered:
            return rendered
    if not links:
        return page.extract_text() or ""
    try:
        lines = page.extract_text_lines(strip=False)
    except Exception:  # noqa: BLE001 - fall back to plain text
        return page.extract_text() or ""
    return "\n".join(_line_with_links(line, links) for line in lines)


def _page_region_raw(page, top: float, bottom: float, width: float, gap: float | None) -> str:
    """Raw text of a page region (cleaned, not reflowed).

    Two-column pages are read column by column so the text does not interleave.
    Hyperlinks in the PDF text layer become Markdown links; OCR results never
    pass through here, so their source badges are unaffected.
    """
    if bottom - top < 2:
        return ""
    try:
        if gap:
            left = _region_text(page.crop((0, top, gap, bottom)))
            right = _region_text(page.crop((gap, top, width, bottom)))
            raw = f"{left}\n\n{right}"
        else:
            raw = _region_text(page.crop((0, top, width, bottom)))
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
        if (
            top < -2
            or bottom > height + 2
            or x0 < -2
            or x1 > width + 2
            or x1 < -2
            or x0 > width + 2
        ):
            return False
        if bottom - top > height * 0.85:  # a "table" covering the whole page is a stray line
            return False
        return bottom - top >= 15 and x1 - x0 >= 40

    def clean_rows(table) -> list[list[str]] | None:
        try:
            rows = table.extract()
        except Exception:  # noqa: BLE001
            return None
        cleaned = [
            [str(cell or "").strip() for cell in row]
            for row in rows
            if any(str(cell or "").strip() for cell in row)
        ]
        return cleaned

    ruled = []
    for table in page.find_tables():
        if not plausible(table):
            continue
        rows = clean_rows(table)
        if not rows or len(rows) < 2:
            continue
        columns = max(len(row) for row in rows)
        # Single-column "tables" are callout / code boxes, not tabular data.
        if columns < 2:
            continue
        ruled.append(table)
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
        rows = clean_rows(table)
        if not rows or len(rows) < 2:
            continue
        columns = max(len(row) for row in rows)
        if columns < 2:
            continue
        filled = sum(1 for row in rows for cell in row if cell)
        if filled / (len(rows) * columns) < 0.4:
            continue
        if sum(1 for row in rows if sum(1 for cell in row if cell) >= 2) < 2:
            continue
        if any(
            any(0xE000 <= ord(char) <= 0xF8FF for char in cell)
            for row in rows
            for cell in row
        ):
            continue
        transitions = split_words = 0
        for row in rows:
            values = [cell for cell in row if cell]
            for left, right in zip(values, values[1:]):
                transitions += 1
                if left[-1:].isalnum() and right[:1].islower():
                    split_words += 1
        if transitions and split_words / transitions > 0.3:
            # Text-strategy tables split justified prose mid-word into columns.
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


def _ocr_allowed(limit: int, used: int) -> bool:
    """``ocr_max_pages`` uses 0 to mean unlimited."""
    return limit <= 0 or used < limit


def _overlap_ratio(
    left: tuple[float, float, float, float],
    right: tuple[float, float, float, float],
) -> float:
    width = max(0.0, min(left[2], right[2]) - max(left[0], right[0]))
    height = max(0.0, min(left[3], right[3]) - max(left[1], right[1]))
    area = max(0.0, left[2] - left[0]) * max(0.0, left[3] - left[1])
    return (width * height / area) if area else 0.0


def _image_bbox(
    info: dict[str, Any],
    page_width: float,
    page_height: float,
) -> tuple[float, float, float, float] | None:
    """Return an image's visible page box in pdfplumber's top-down coordinates."""
    try:
        x0 = float(info["x0"])
        x1 = float(info["x1"])
        if "top" in info and "bottom" in info:
            top = float(info["top"])
            bottom = float(info["bottom"])
        else:
            top = page_height - float(info["y1"])
            bottom = page_height - float(info["y0"])
    except (KeyError, TypeError, ValueError):
        return None
    x0, x1 = sorted((max(0.0, x0), min(page_width, x1)))
    top, bottom = sorted((max(0.0, top), min(page_height, bottom)))
    if x1 <= x0 or bottom <= top:
        return None
    return (x0, top, x1, bottom)


def _page_image_regions(
    page,
    tables: list,
    page_width: float,
    page_height: float,
    has_text_layer: bool,
) -> list[dict[str, Any]]:
    """Embedded images worth OCR: skip icons, table pictures and full-page scans."""
    regions: list[dict[str, Any]] = []
    seen: set[tuple[Any, ...]] = set()
    table_boxes = [tuple(float(value) for value in table.bbox) for table in tables]
    for info in getattr(page, "images", None) or []:
        if info.get("imagemask"):
            continue
        bbox = _image_bbox(info, page_width, page_height)
        if bbox is None:
            continue
        x0, top, x1, bottom = bbox
        width = x1 - x0
        height = bottom - top
        # Small logos, icons and decorative rules rarely carry useful text.
        if width < 40 or height < 20 or width * height < 2000:
            continue
        key = (round(x0, 1), round(top, 1), round(x1, 1), round(bottom, 1))
        if key in seen:
            continue
        seen.add(key)
        if any(_overlap_ratio(bbox, table_box) >= 0.5 for table_box in table_boxes):
            continue
        # A full-page picture on a page that already has a text layer is a scan
        # with a hidden OCR layer or a page background; OCR would duplicate it.
        if (
            has_text_layer
            and width >= page_width * 0.9
            and height >= page_height * 0.9
        ):
            continue
        regions.append({"bbox": bbox, "info": info})
    return regions


def _image_ocr_dpi(info: dict[str, Any], requested: int) -> float:
    """Render at the embedded image's native DPI, capped by the OCR setting.

    Upscaling a screenshot past its source resolution only adds blur; RapidOCR
    works best when the crop keeps roughly its original pixels.
    """
    try:
        source_width, source_height = (float(value) for value in info["srcsize"])
        width = float(info["x1"]) - float(info["x0"])
        height = float(info["bottom"]) - float(info["top"])
    except (KeyError, TypeError, ValueError):
        return float(requested)
    if source_width <= 0 or source_height <= 0 or width <= 0 or height <= 0:
        return float(requested)
    native = min(source_width * 72.0 / width, source_height * 72.0 / height)
    if native <= 0:
        return float(requested)
    return max(72.0, min(float(requested), native))


def _compact_for_match(text: str) -> str:
    return re.sub(r"[\s#•·*>\-]+", "", text).lower()


def _mostly_existing_text(candidate: str, existing: str) -> bool:
    """True when OCR repeats text already present in the PDF text layer."""
    if not candidate or not existing:
        return False
    existing_compact = _compact_for_match(existing)
    if not existing_compact:
        return False
    lines = [
        compact
        for raw in candidate.splitlines()
        if len(compact := _compact_for_match(raw)) >= 6
    ]
    if not lines:
        return False
    hits = sum(1 for line in lines if line in existing_compact)
    return hits / len(lines) >= 0.6


def _ocr_pdf_page(page, lang: str, resolution: int) -> str:
    """OCR one rendered pdfplumber page; empty on failure/unavailable engine."""
    try:
        image = page.to_image(resolution=resolution).original
        return normalize(ocr_image(image, lang=lang))
    except Exception as exc:  # noqa: BLE001 - OCR is best effort
        logger.info("OCR failed on PDF page: %s", exc)
        return ""


def _image_name_key(name: Any) -> str:
    text = str(name or "").strip().lower()
    return Path(text).stem if text else ""


def _pypdf_page_image_map(reader, page_number: int) -> tuple[dict[str, Any], list[Any]]:
    """Decode original embedded images for a page (for lossless OCR)."""
    if reader is None:
        return {}, []
    try:
        page = reader.pages[page_number - 1]
        files = list(page.images)
    except Exception:  # noqa: BLE001 - optional fast path
        return {}, []
    by_name: dict[str, Any] = {}
    decoded: list[Any] = []
    for image_file in files:
        try:
            image = image_file.image
        except Exception:  # noqa: BLE001 - unsupported image codec
            continue
        key = _image_name_key(getattr(image_file, "name", ""))
        if key:
            by_name.setdefault(key, image)
        decoded.append(image)
    return by_name, decoded


def _embedded_image_for(
    info: dict[str, Any],
    by_name: dict[str, Any],
    decoded: list[Any],
) -> Any:
    if not decoded:
        return None
    try:
        source_size = tuple(int(value) for value in info.get("srcsize") or ())
    except (TypeError, ValueError):
        source_size = ()
    key = _image_name_key(info.get("name", ""))
    candidate = by_name.get(key)
    if candidate is not None and (not source_size or tuple(candidate.size) == source_size):
        return candidate
    if source_size:
        matches = [image for image in decoded if tuple(image.size) == source_size]
        if len(matches) == 1:
            return matches[0]
    return decoded[0] if len(decoded) == 1 else None


def _flatten_image(image):
    """Flatten transparent images onto white so OCR sees dark text."""
    try:
        has_alpha = image.mode in {"RGBA", "LA"} or (
            image.mode == "P" and "transparency" in image.info
        )
        if has_alpha:
            from PIL import Image

            rgba = image.convert("RGBA")
            background = Image.new("RGB", rgba.size, (255, 255, 255))
            background.paste(rgba, mask=rgba.getchannel("A"))
            return background
    except Exception:  # noqa: BLE001 - let ocr_image handle conversion
        pass
    return image


def _ocr_pdf_image(
    page,
    bbox: tuple[float, float, float, float],
    info: dict[str, Any],
    lang: str,
    resolution: int,
    embedded_by_name: dict[str, Any] | None = None,
    embedded_images: list[Any] | None = None,
) -> str:
    """OCR an embedded image, falling back to a crop of the rendered page."""
    embedded = _embedded_image_for(info, embedded_by_name or {}, embedded_images or [])
    if embedded is not None:
        try:
            text = normalize(ocr_image(_flatten_image(embedded), lang=lang))
            if text:
                return text
        except Exception as exc:  # noqa: BLE001 - fall through to rendered crop
            logger.info("OCR failed on embedded PDF image: %s", exc)
    try:
        dpi = _image_ocr_dpi(info, resolution)
        image = page.crop(bbox).to_image(resolution=dpi).original
        if image.width < 8 or image.height < 8:
            return ""
        return normalize(ocr_image(image, lang=lang))
    except Exception as exc:  # noqa: BLE001 - OCR is best effort
        logger.info("OCR failed on PDF image: %s", exc)
        return ""


def _ocr_pdf_page_from_path(path: Path, page_number: int, lang: str, resolution: int) -> str:
    """OCR one page through pypdfium2 when only pypdf is available."""
    try:
        import pypdfium2 as pdfium

        document = pdfium.PdfDocument(str(path))
        try:
            page = document[page_number - 1]
            bitmap = page.render(scale=max(1.0, resolution / 72.0))
            image = bitmap.to_pil()
        finally:
            document.close()
        return normalize(ocr_image(image, lang=lang))
    except Exception as exc:  # noqa: BLE001 - optional renderer/engine
        logger.info("OCR render failed on PDF page %s: %s", page_number, exc)
        return ""


def _ocr_error_message() -> str:
    status = ocr_status()
    if status.get("available"):
        return "没有从 PDF 中提取到文本，可能是扫描件且 OCR 未识别出文字"
    return (
        "没有从 PDF 中提取到文本，可能是扫描件。"
        "安装 OCR 依赖（pip install \"lamplume[ocr]\"）后可自动识别扫描页"
    )


def _parse_pdf_pdfplumber(path: Path) -> ParsedDocument:
    import pdfplumber

    settings = get_settings()
    logging.getLogger("pdfminer").setLevel(logging.ERROR)
    ocr_enabled = settings.ocr_mode != "off" and ocr_available()
    ocr_limit = max(0, settings.ocr_max_pages)
    ocr_pages = 0
    ocr_images = 0
    images_without_ocr = 0
    ocr_engine = str(ocr_status().get("engine") or "") if ocr_enabled else ""
    pypdf_reader = None
    if ocr_enabled:
        try:
            from pypdf import PdfReader

            pypdf_reader = PdfReader(str(path))
            if pypdf_reader.is_encrypted:
                try:
                    pypdf_reader.decrypt("")
                except Exception:  # noqa: BLE001 - rendered crop still works
                    pypdf_reader = None
        except Exception as exc:  # noqa: BLE001 - optional lossless image path
            logger.info("could not open PDF with pypdf for embedded images: %s", exc)

    flat: list[dict[str, Any]] = []
    empty_pages = 0
    with pdfplumber.open(str(path)) as pdf:
        page_count = len(pdf.pages)
        for number, page in enumerate(pdf.pages, start=1):
            width = float(page.width)
            height = float(page.height)
            used = False
            try:
                headings = _page_headings(page)
                gap = _page_columns(page)
                tables = sorted(
                    _find_tables(page, gap is not None), key=lambda item: float(item.bbox[1])
                )
                has_text_layer = bool(getattr(page, "chars", None)) or bool(tables)
                images = (
                    _page_image_regions(page, tables, width, height, has_text_layer)
                    if has_text_layer
                    else []
                )
                flow: list[dict[str, Any]] = [
                    {
                        "kind": "table",
                        "bbox": tuple(float(value) for value in table.bbox),
                        "table": table,
                    }
                    for table in tables
                ]
                flow.extend(
                    {"kind": "image", "bbox": image["bbox"], "info": image["info"]}
                    for image in images
                )
                flow.sort(key=lambda item: (item["bbox"][1], item["bbox"][0]))
                existing_text = (
                    (page.extract_text() or "")
                    if images and has_text_layer
                    else ""
                )
                image_map, decoded_images = (
                    _pypdf_page_image_map(pypdf_reader, number)
                    if images and ocr_enabled
                    else ({}, [])
                )
                cursor = 0.0

                for element in flow:
                    bbox = element["bbox"]
                    top = max(0.0, min(height, float(bbox[1])))
                    bottom = max(0.0, min(height, float(bbox[3])))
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

                    if element["kind"] == "table":
                        table = element["table"]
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
                    else:
                        if ocr_enabled and _ocr_allowed(
                            ocr_limit, ocr_pages + ocr_images
                        ):
                            text = _ocr_pdf_image(
                                page,
                                bbox,
                                element["info"],
                                settings.ocr_lang,
                                settings.ocr_resolution,
                                image_map,
                                decoded_images,
                            )
                            if text and not _mostly_existing_text(text, existing_text):
                                ocr_images += 1
                                flat.append(
                                    {
                                        "page": number,
                                        "height": height,
                                        "kind": "text",
                                        "source": "image",
                                        "bbox": bbox,
                                        "payload": text,
                                        "headings": {},
                                        "structured": True,
                                    }
                                )
                                used = True
                        else:
                            images_without_ocr += 1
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
            except Exception as exc:  # noqa: BLE001 - a bad page should not kill the document
                logger.warning("pdfplumber failed on page %s: %s", number, exc)

            if not used:
                empty_pages += 1
                if ocr_enabled and _ocr_allowed(ocr_limit, ocr_pages + ocr_images):
                    text = _ocr_pdf_page(page, settings.ocr_lang, settings.ocr_resolution)
                    if text:
                        empty_pages -= 1
                        ocr_pages += 1
                        flat.append(
                            {
                                "page": number,
                                "height": height,
                                "kind": "text",
                                "bbox": (0.0, 0.0, width, height),
                                "payload": text,
                                "headings": {},
                                "structured": True,
                            }
                        )

    # a short line right before a table is usually its caption or unit note
    captions: dict[int, str] = {}
    for index, item in enumerate(flat):
        if item["kind"] != "table" or index == 0:
            continue
        previous = flat[index - 1]
        if previous["kind"] != "text" or previous.get("source") == "image":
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
                if item.get("structured"):
                    # OCR already reflowed visual lines and marked headings.
                    text = normalize(text)
                else:
                    headings = item.get("headings")
                    text = normalize(mark_headings(reflow(text, headings), headings))
                    text = _annotate_comment_blocks(_merge_adjacent_links(text))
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
        raise ParseError(_ocr_error_message())
    return ParsedDocument(
        sections=sections,
        meta={
            "pages": page_count,
            "engine": "pdfplumber",
            "format": "pdf",
            "empty_pages": empty_pages,
            "boilerplate_lines": removed_lines,
            "table_continuations": continuations,
            "ocr_pages": ocr_pages,
            "ocr_images": ocr_images,
            "images_without_ocr": images_without_ocr,
            "ocr_engine": ocr_engine,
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
    ocr_enabled = settings.ocr_mode != "off" and ocr_available()
    ocr_limit = max(0, settings.ocr_max_pages)
    ocr_pages = 0
    ocr_images = 0
    ocr_engine = str(ocr_status().get("engine") or "") if ocr_enabled else ""

    page_texts: list[tuple[int, str]] = []
    empty_pages = 0
    for number, page in enumerate(reader.pages, start=1):
        try:
            raw = page.extract_text() or ""
        except Exception:
            raw = ""
        cleaned = clean_text(raw)
        guessed = guess_text_headings(cleaned)
        flowed = reflow(cleaned, guessed)
        text = normalize(mark_headings(flowed, guessed))
        had_text_layer = bool(text)
        if not text and ocr_enabled and _ocr_allowed(ocr_limit, ocr_pages + ocr_images):
            ocr_text = _ocr_pdf_page_from_path(
                path, number, settings.ocr_lang, settings.ocr_resolution
            )
            if ocr_text:
                text = normalize(ocr_text)
                ocr_pages += 1

        if had_text_layer and text and ocr_enabled:
            image_texts: list[str] = []
            try:
                page_images = list(page.images)
            except Exception:  # noqa: BLE001 - image extraction is best effort
                page_images = []
            for image_file in page_images:
                if not _ocr_allowed(ocr_limit, ocr_pages + ocr_images):
                    break
                try:
                    image = image_file.image
                    width, height = image.size
                    if width < 80 or height < 30 or width * height < 2400:
                        continue
                    image_text = normalize(ocr_image(image, lang=settings.ocr_lang))
                except Exception as exc:  # noqa: BLE001 - one bad image should not fail the page
                    logger.info("PDF image OCR failed on page %s: %s", number, exc)
                    continue
                if image_text and not _mostly_existing_text(image_text, text):
                    image_texts.append(image_text)
                    ocr_images += 1
            if image_texts:
                text = normalize("\n\n".join([text, *image_texts]))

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
        raise ParseError(_ocr_error_message())
    return ParsedDocument(
        sections=sections,
        meta={
            "pages": len(reader.pages),
            "engine": "pypdf",
            "format": "pdf",
            "empty_pages": empty_pages,
            "boilerplate_lines": removed_lines,
            "ocr_pages": ocr_pages,
            "ocr_images": ocr_images,
            "ocr_engine": ocr_engine,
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


def _docx_paragraph_text(paragraph) -> str:
    """Extract text including hyperlinks, text boxes and manual breaks."""
    from docx.oxml.ns import qn

    parts: list[str] = []
    for node in paragraph._p.iter():
        if node.tag == qn("w:t") and node.text:
            parts.append(node.text)
        elif node.tag == qn("w:tab"):
            parts.append("\t")
        elif node.tag in {qn("w:br"), qn("w:cr")}:
            parts.append("\n")
    return "".join(parts).strip()


def _docx_heading_level(paragraph) -> int:
    """Detect headings from built-in styles, localized style names or outline level."""
    from docx.oxml.ns import qn

    style = getattr(paragraph, "style", None)
    style_id = str(getattr(style, "style_id", "") or "") if style is not None else ""
    name = str(getattr(style, "name", "") or "") if style is not None else ""
    for candidate in (style_id, name):
        match = re.search(r"(?:heading|标题)\s*([1-9])", candidate, re.IGNORECASE)
        if match:
            return int(match.group(1))
    if style_id.lower() in {"title", "标题"} or name.lower() in {"title", "标题"}:
        return 1

    p_pr = getattr(paragraph._p, "pPr", None)
    if p_pr is not None:
        outline = p_pr.find(qn("w:outlineLvl"))
        if outline is not None:
            value = outline.get(qn("w:val"))
            if value is not None:
                try:
                    return max(1, min(int(value) + 1, 6))
                except ValueError:
                    pass
    return 0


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
    paragraph_count = 0

    def flush() -> None:
        nonlocal buffer
        text = normalize("\n\n".join(buffer))
        if text:
            sections.append(Section(text=text))
        buffer = []

    for block in _iter_docx_blocks(document):
        if isinstance(block, Paragraph):
            text = _docx_paragraph_text(block)
            if not text:
                continue
            paragraph_count += 1
            level = _docx_heading_level(block)
            if level:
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
    return ParsedDocument(
        sections=sections,
        meta={
            "engine": "docx",
            "tables": table_count,
            "paragraphs": paragraph_count,
        },
    )


def _xlsx_value(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, datetime):
        return value.isoformat(sep=" ")
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    return str(value).strip()


def _parse_xlsx(path: Path) -> ParsedDocument:
    try:
        from openpyxl import load_workbook
    except ImportError as exc:  # pragma: no cover
        raise ParseError("缺少 openpyxl 依赖，无法解析 XLSX") from exc

    workbook = load_workbook(str(path), data_only=True)
    sections: list[Section] = []
    truncated_sheets: list[str] = []
    try:
        visible = [sheet for sheet in workbook.worksheets if sheet.sheet_state == "visible"]
        for sheet in visible or workbook.worksheets:
            merged: dict[tuple[int, int], Any] = {}
            merged_title_rows: set[int] = set()
            try:
                ranges = list(sheet.merged_cells.ranges)
            except Exception:  # noqa: BLE001 - read-only/odd workbooks
                ranges = []
            for cell_range in ranges:
                anchor = sheet.cell(cell_range.min_row, cell_range.min_col).value
                if anchor is None:
                    continue
                if (
                    cell_range.min_row == cell_range.max_row
                    and cell_range.max_col > cell_range.min_col
                ):
                    merged_title_rows.add(cell_range.min_row)
                for row_index in range(cell_range.min_row, cell_range.max_row + 1):
                    for column_index in range(cell_range.min_col, cell_range.max_col + 1):
                        merged[(row_index, column_index)] = anchor

            rows: list[list[str]] = []
            row_numbers: list[int] = []
            total_rows = sheet.max_row or 0
            max_row = min(total_rows, MAX_TABLE_ROWS)
            if total_rows > MAX_TABLE_ROWS:
                truncated_sheets.append(sheet.title)
            for row in sheet.iter_rows(min_row=1, max_row=max_row):
                cells = [
                    _xlsx_value(
                        merged.get((cell.row, cell.column), cell.value)
                    )
                    for cell in row
                ]
                while cells and not cells[-1]:
                    cells.pop()
                if any(cells):
                    rows.append(cells)
                    row_numbers.append(row[0].row if row else 0)

            if not rows:
                continue

            def is_title_row(index: int) -> bool:
                if row_numbers[index] not in merged_title_rows:
                    return False
                values = [cell for cell in rows[index] if cell]
                return len(values) >= 2 and len(set(values)) == 1

            # a merged single-cell title row above the real header is common
            header_index = next(
                (
                    index
                    for index, row in enumerate(rows)
                    if not is_title_row(index)
                    and sum(1 for cell in row if cell) >= 2
                ),
                0,
            )
            title_cells: list[str] = []
            for row in rows[:header_index]:
                for cell in row:
                    if cell and cell not in title_cells:
                        title_cells.append(cell)
            title = "；".join(title_cells)
            table = _split_header(rows[header_index:], f"{sheet.title}列")
            if table is not None:
                table.title = f"工作表 {sheet.title}" + (f"：{title}" if title else "")
                sections.append(Section(table=table))
    finally:
        workbook.close()

    if not sections:
        raise ParseError("XLSX 中没有可读取的内容")
    meta: dict[str, Any] = {"engine": "xlsx", "sheets": len(sections)}
    if truncated_sheets:
        meta["truncated"] = True
        meta["truncated_sheets"] = truncated_sheets
        meta["row_limit"] = MAX_TABLE_ROWS
    return ParsedDocument(sections=sections, meta=meta)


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


def _pptx_chart_table(chart, title: str) -> Table | None:
    try:
        plots = list(chart.plots)
        if not plots:
            return None
        categories = [str(item) for item in plots[0].categories]
        series = list(chart.series)
        if not categories or not series:
            return None
        headers = ["类别"] + [
            str(series_item.name or f"系列{index + 1}")
            for index, series_item in enumerate(series)
        ]
        rows: list[list[str]] = []
        for index, category in enumerate(categories):
            row = [category]
            for series_item in series:
                values = list(series_item.values)
                row.append(_xlsx_value(values[index]) if index < len(values) else "")
            rows.append(row)
        if not rows:
            return None
        return Table(headers=headers, rows=rows, title=title)
    except Exception:  # noqa: BLE001 - charts vary across producers
        return None


@dataclass
class _PptxItem:
    kind: str  # text | table | chart | visual
    left: float
    top: float
    right: float
    bottom: float
    order: int = 0
    text: str = ""
    table: Table | None = None
    font_size: float = 0.0

    @property
    def cx(self) -> float:
        return (self.left + self.right) / 2

    @property
    def cy(self) -> float:
        return (self.top + self.bottom) / 2


_PPTX_ORDINAL_RE = re.compile(
    r"^(?:0?\d{1,2}|[一二三四五六七八九十]{1,3})[.、．]?$"
)


def _pptx_shape_hidden(shape: Any) -> bool:
    element = getattr(shape, "_element", None)
    if element is None:
        return False
    for attribute in ("nvSpPr", "nvPicPr", "nvGraphicFramePr", "nvGrpSpPr", "nvCxnSpPr"):
        non_visual = getattr(element, attribute, None)
        if non_visual is not None:
            properties = getattr(non_visual, "cNvPr", None)
            return properties is not None and properties.get("hidden") in {"1", "true"}
    return False


def _pptx_chrome_placeholder(shape: Any) -> bool:
    if not getattr(shape, "is_placeholder", False):
        return False
    try:
        from pptx.enum.shapes import PP_PLACEHOLDER

        placeholder_type = shape.placeholder_format.type
    except Exception:  # noqa: BLE001
        return False
    chrome = {
        getattr(PP_PLACEHOLDER, name, None)
        for name in ("FOOTER", "SLIDE_NUMBER", "DATE", "HEADER")
    } - {None}
    return placeholder_type in chrome


def _pptx_apply_transform(
    transform: tuple[float, float, float, float],
    box: tuple[float, float, float, float] | None,
) -> tuple[float, float, float, float] | None:
    if box is None:
        return None
    scale_x, scale_y, offset_x, offset_y = transform
    left, top, right, bottom = box
    x1 = offset_x + left * scale_x
    x2 = offset_x + right * scale_x
    y1 = offset_y + top * scale_y
    y2 = offset_y + bottom * scale_y
    return (min(x1, x2), min(y1, y2), max(x1, x2), max(y1, y2))


def _pptx_group_transform(
    shape: Any,
    parent: tuple[float, float, float, float],
) -> tuple[float, float, float, float]:
    try:
        xfrm = shape._element.grpSpPr.xfrm
        off_x, off_y = float(xfrm.off.x), float(xfrm.off.y)
        ext_x, ext_y = float(xfrm.ext.cx), float(xfrm.ext.cy)
        ch_x, ch_y = float(xfrm.chOff.x), float(xfrm.chOff.y)
        ch_ext_x, ch_ext_y = float(xfrm.chExt.cx), float(xfrm.chExt.cy)
        scale_x = ext_x / ch_ext_x if ch_ext_x else 1.0
        scale_y = ext_y / ch_ext_y if ch_ext_y else 1.0
    except Exception:  # noqa: BLE001 - malformed group geometry
        return parent
    parent_sx, parent_sy, parent_tx, parent_ty = parent
    new_sx = parent_sx * scale_x
    new_sy = parent_sy * scale_y
    new_tx = parent_tx + parent_sx * (off_x - ch_x * scale_x)
    new_ty = parent_ty + parent_sy * (off_y - ch_y * scale_y)
    return (new_sx, new_sy, new_tx, new_ty)


def _pptx_text_lines(shape: Any, title: str) -> list[str]:
    lines: list[str] = []
    for paragraph in shape.text_frame.paragraphs:
        indent = "  " * max(0, int(paragraph.level or 0))
        raw = paragraph.text.replace("\v", "\n")
        for piece in raw.split("\n"):
            line = piece.strip()
            if not line:
                continue
            if title and " ".join(line.split()) == title:
                continue
            if not any(character.isalnum() for character in line):
                continue
            lines.append(indent + line)
    return lines


def _pptx_font_size(shape: Any) -> float:
    largest = 0.0
    try:
        for paragraph in shape.text_frame.paragraphs:
            for run in paragraph.runs:
                size = run.font.size
                if size is not None:
                    value = float(size.pt)
                    if value > largest:
                        largest = value
    except Exception:  # noqa: BLE001
        return largest
    return largest


def _pptx_collect_items(
    shapes: Any,
    *,
    slide_width: float,
    slide_height: float,
    table_count: list[int],
    transform: tuple[float, float, float, float] = (1.0, 1.0, 0.0, 0.0),
    skip_element: Any = None,
    order: list[int] | None = None,
    title: str = "",
) -> list[_PptxItem]:
    try:
        from pptx.enum.shapes import MSO_SHAPE_TYPE
    except Exception:  # noqa: BLE001
        MSO_SHAPE_TYPE = None  # type: ignore[assignment]

    if order is None:
        order = [0]
    items: list[_PptxItem] = []

    for shape in shapes:
        order[0] += 1
        current_order = order[0]
        if skip_element is not None and getattr(shape, "_element", None) is skip_element:
            continue
        if _pptx_shape_hidden(shape) or _pptx_chrome_placeholder(shape):
            continue

        box: tuple[float, float, float, float] | None = None
        try:
            left = getattr(shape, "left", None)
            top = getattr(shape, "top", None)
            width = getattr(shape, "width", None)
            height = getattr(shape, "height", None)
            if None not in (left, top, width, height):
                box = _pptx_apply_transform(
                    transform,
                    (
                        float(left),
                        float(top),
                        float(left) + float(width),
                        float(top) + float(height),
                    ),
                )
        except Exception:  # noqa: BLE001
            box = None
        if box is None:
            box = (0.0, 1e12 + current_order, 0.0, 1e12 + current_order)

        if MSO_SHAPE_TYPE is not None and getattr(shape, "shape_type", None) == MSO_SHAPE_TYPE.GROUP:
            child_transform = _pptx_group_transform(shape, transform)
            items.extend(
                _pptx_collect_items(
                    shape.shapes,
                    slide_width=slide_width,
                    slide_height=slide_height,
                    table_count=table_count,
                    transform=child_transform,
                    order=order,
                    title=title,
                )
            )
            continue

        if getattr(shape, "has_table", False) and shape.has_table:
            table_count[0] += 1
            table = _pptx_table(shape.table, title=f"表格 {table_count[0]}")
            if table is not None and table.rows:
                items.append(
                    _PptxItem(
                        kind="table",
                        left=box[0],
                        top=box[1],
                        right=box[2],
                        bottom=box[3],
                        order=current_order,
                        table=table,
                    )
                )
            continue

        if getattr(shape, "has_chart", False) and shape.has_chart:
            chart = shape.chart
            chart_title = ""
            try:
                if chart.has_title:
                    chart_title = chart.chart_title.text_frame.text.strip()
            except Exception:  # noqa: BLE001
                chart_title = ""
            table_count[0] += 1
            chart_table = _pptx_chart_table(
                chart, title=chart_title or f"图表 {table_count[0]}"
            )
            items.append(
                _PptxItem(
                    kind="chart",
                    left=box[0],
                    top=box[1],
                    right=box[2],
                    bottom=box[3],
                    order=current_order,
                    text=f"图表：{chart_title}" if chart_title else "",
                    table=chart_table if chart_table is not None and chart_table.rows else None,
                )
            )
            continue

        if getattr(shape, "has_text_frame", False):
            lines = _pptx_text_lines(shape, title)
            if lines:
                # Footers and page numbers sit in the bottom margin; this deck
                # style also contains copied footer boxes that are no longer
                # real placeholders.
                if (
                    box[1] >= slide_height * 0.9
                    and box[3] <= slide_height * 1.08
                    and len(lines) <= 2
                ):
                    continue
                items.append(
                    _PptxItem(
                        kind="text",
                        left=box[0],
                        top=box[1],
                        right=box[2],
                        bottom=box[3],
                        order=current_order,
                        text="\n".join(lines),
                        font_size=_pptx_font_size(shape),
                    )
                )
                continue

        # Pictures keep side-by-side columns from being sliced row by row.
        if (
            MSO_SHAPE_TYPE is not None
            and getattr(shape, "shape_type", None) == MSO_SHAPE_TYPE.PICTURE
            and box[2] - box[0] < slide_width * 0.8
            and box[3] - box[1] < slide_height * 0.8
        ):
            items.append(
                _PptxItem(
                    kind="visual",
                    left=box[0],
                    top=box[1],
                    right=box[2],
                    bottom=box[3],
                    order=current_order,
                )
            )

    return items


def _pptx_gaps(items: list[_PptxItem], *, horizontal: bool) -> list[tuple[float, float]]:
    intervals = sorted(
        (item.left, item.right) if horizontal else (item.top, item.bottom)
        for item in items
    )
    gaps: list[tuple[float, float]] = []
    if not intervals:
        return gaps
    current_end = intervals[0][1]
    for start, end in intervals[1:]:
        if start > current_end:
            gaps.append((current_end, start))
        current_end = max(current_end, end)
    return gaps


def _pptx_layout_order(items: list[_PptxItem]) -> list[_PptxItem]:
    if len(items) <= 1:
        return list(items)

    y_gaps = _pptx_gaps(items, horizontal=False)
    x_gaps = _pptx_gaps(items, horizontal=True)
    y_cut = max(y_gaps, key=lambda gap: gap[1] - gap[0]) if y_gaps else None
    x_cut = max(x_gaps, key=lambda gap: gap[1] - gap[0]) if x_gaps else None

    # Prefer columns when the horizontal gutter is nearly as wide as the
    # vertical one: multi-column slides (cards, diagrams) read better column by
    # column, while tables of contents still split row by row.
    if x_cut is not None and (
        y_cut is None
        or (x_cut[1] - x_cut[0]) >= (y_cut[1] - y_cut[0]) * 0.7
    ):
        boundary = (x_cut[0] + x_cut[1]) / 2
        left = [item for item in items if item.cx < boundary]
        right = [item for item in items if item.cx >= boundary]
        if left and right:
            return _pptx_layout_order(left) + _pptx_layout_order(right)

    if y_cut is not None:
        boundary = (y_cut[0] + y_cut[1]) / 2
        top = [item for item in items if item.cy < boundary]
        bottom = [item for item in items if item.cy >= boundary]
        if top and bottom:
            return _pptx_layout_order(top) + _pptx_layout_order(bottom)

    if x_cut is not None:
        boundary = (x_cut[0] + x_cut[1]) / 2
        left = [item for item in items if item.cx < boundary]
        right = [item for item in items if item.cx >= boundary]
        if left and right:
            return _pptx_layout_order(left) + _pptx_layout_order(right)

    return sorted(items, key=lambda item: (item.top, item.left, item.order))


def _pptx_same_line(left: _PptxItem, right: _PptxItem) -> bool:
    left_text = left.text.strip()
    right_text = right.text.strip()
    if "\n" in left_text or "\n" in right_text:
        return False
    if max(len(left_text), len(right_text)) > 20:
        return False
    left_height = left.bottom - left.top
    right_height = right.bottom - right.top
    minimum_height = min(left_height, right_height)
    if minimum_height <= 0:
        return False
    overlap = min(left.bottom, right.bottom) - max(left.top, right.top)
    if overlap < minimum_height * 0.5:
        return False
    gap = right.left - left.right
    return -minimum_height * 0.5 <= gap <= minimum_height * 0.6


def _pptx_normalize_order(
    items: list[_PptxItem], *, has_title: bool = False
) -> list[_PptxItem]:
    merged: list[_PptxItem] = []
    for item in items:
        if (
            merged
            and item.kind == "text"
            and merged[-1].kind == "text"
            and _pptx_same_line(merged[-1], item)
        ):
            previous = merged[-1]
            left_text = previous.text.strip()
            right_text = item.text.strip()
            previous.text = left_text + " " + right_text
            previous.right = max(previous.right, item.right)
            previous.top = min(previous.top, item.top)
            previous.bottom = max(previous.bottom, item.bottom)
            continue
        merged.append(item)

    content_count = sum(1 for item in merged if item.kind != "visual")
    ordered: list[_PptxItem] = []
    for item in merged:
        if item.kind == "visual":
            continue
        if (
            item.kind == "text"
            and (has_title or content_count > 1)
            and _PPTX_ORDINAL_RE.match(item.text.strip())
        ):
            continue
        ordered.append(item)
    return ordered


def _pptx_title_text(item: _PptxItem) -> str:
    return " ".join(item.text.split())


def _pptx_infer_title(
    items: list[_PptxItem], slide_height: float
) -> tuple[str, _PptxItem | None]:
    candidates = [
        item
        for item in items
        if item.kind == "text"
        and not _PPTX_ORDINAL_RE.match(item.text.strip())
        and item.text.strip().count("\n") <= 2
        and len(_pptx_title_text(item)) <= 80
    ]
    top_candidates = [
        item for item in candidates if item.top <= slide_height * 0.22
    ]
    if top_candidates:
        title_item = min(
            top_candidates, key=lambda item: (item.top, item.left, item.order)
        )
        return _pptx_title_text(title_item), title_item

    # Section dividers and quote slides place the title mid-slide, but it is
    # still the largest type on the page. Ignore oversized ordinal markers.
    font_candidates = [
        item
        for item in candidates
        if item.font_size >= 24 and item.top <= slide_height * 0.65
    ]
    if not font_candidates:
        return "", None
    title_item = min(
        font_candidates,
        key=lambda item: (-item.font_size, item.top, item.left, item.order),
    )
    return _pptx_title_text(title_item), title_item


def _parse_pptx(path: Path) -> ParsedDocument:
    try:
        from pptx import Presentation
    except ImportError as exc:  # pragma: no cover
        raise ParseError("缺少 python-pptx 依赖，无法解析 PPTX") from exc

    presentation = Presentation(str(path))
    slide_width = float(presentation.slide_width or 1)
    slide_height = float(presentation.slide_height or 1)
    sections: list[Section] = []
    table_count = [0]

    for number, slide in enumerate(presentation.slides, start=1):
        title_shape = slide.shapes.title
        title = ""
        skip_element = None
        if title_shape is not None and getattr(title_shape, "has_text_frame", False):
            title = " ".join(title_shape.text.split())
            if title:
                skip_element = title_shape._element

        items = _pptx_collect_items(
            slide.shapes,
            slide_width=slide_width,
            slide_height=slide_height,
            table_count=table_count,
            skip_element=skip_element,
            title=title,
        )
        if not title:
            title, title_item = _pptx_infer_title(items, slide_height)
            if title_item is not None:
                items.remove(title_item)
        for item in items:
            if item.kind == "text" and title:
                kept = [
                    line
                    for line in item.text.split("\n")
                    if " ".join(line.split()) != title
                ]
                item.text = "\n".join(kept)

        ordered = _pptx_normalize_order(
            _pptx_layout_order(items), has_title=bool(title)
        )
        blocks: list[str] = [f"# {title}"] if title else []

        def flush_blocks() -> None:
            nonlocal blocks
            text = normalize("\n\n".join(blocks))
            if text:
                sections.append(Section(text=text, page=number))
            blocks = []

        for item in ordered:
            if item.kind == "text":
                if item.text.strip():
                    blocks.append(item.text)
                continue
            if item.kind == "chart" and item.text:
                blocks.append(item.text)
            if item.table is not None:
                flush_blocks()
                sections.append(Section(table=item.table, page=number))

        if getattr(slide, "has_notes_slide", False):
            notes = slide.notes_slide.notes_text_frame.text.strip()
            if notes:
                blocks.append("备注：" + " ".join(notes.split()))

        flush_blocks()

    if not sections:
        raise ParseError("PPTX 中没有可提取的文本")
    return ParsedDocument(
        sections=sections,
        meta={"engine": "pptx", "pages": len(presentation.slides)},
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
        return html_to_text("\n".join(html))
    return ""


def _eml_attachments(message) -> list[str]:
    names: list[str] = []
    parts = message.walk() if message.is_multipart() else [message]
    for part in parts:
        filename = part.get_filename()
        if filename and filename not in names:
            names.append(filename)
    return names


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


def _attachment_parts(message):
    parts = message.walk() if message.is_multipart() else [message]
    for part in parts:
        filename = part.get_filename()
        if not filename:
            continue
        try:
            payload = part.get_payload(decode=True)
        except Exception:  # noqa: BLE001 - broken attachment
            payload = None
        if isinstance(payload, bytes) and payload:
            yield filename, payload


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

    attachments = _eml_attachments(message)
    body = _strip_quoted(_eml_body(message))
    parts = ["\n".join(header_lines), body]
    if attachments:
        parts.append("附件: " + "、".join(attachments))
    text = normalize("\n\n".join(part for part in parts if part))
    sections: list[Section] = [Section(text=text)] if text else []

    parsed_attachments = 0
    max_bytes = get_settings().max_upload_mb * 1024 * 1024
    with tempfile.TemporaryDirectory(prefix="lamplume-eml-") as tmp:
        for index, (filename, payload) in enumerate(_attachment_parts(message)):
            if index >= 10 or len(payload) > max_bytes:
                continue
            safe_name = Path(filename).name
            ext = detect_extension_from_bytes(safe_name, payload)
            if ext not in SUPPORTED_EXTENSIONS:
                continue
            attachment_path = Path(tmp) / f"{index}{ext}"
            attachment_path.write_bytes(payload)
            try:
                parsed = parse_file(attachment_path, ext)
            except Exception as exc:  # noqa: BLE001 - keep the email readable
                sections.append(
                    Section(text=f"# 附件：{safe_name}\n\n（附件未能解析：{exc}）")
                )
                continue
            parsed_attachments += 1
            sections.append(Section(text=f"# 附件：{safe_name}"))
            sections.extend(parsed.sections)

    if not sections:
        raise ParseError("EML 中没有可提取的内容")
    return ParsedDocument(
        sections=sections,
        meta={
            "engine": "eml",
            "attachments": len(attachments),
            "attachments_parsed": parsed_attachments,
        },
    )


def _libreoffice_convert(path: Path, target_ext: str) -> ParsedDocument:
    binary = shutil.which("soffice") or shutil.which("libreoffice")
    if not binary:
        raise ParseError(
            "解析旧版 Office / WPS 文件需要安装 LibreOffice，并将 soffice 加入 PATH"
        )
    with tempfile.TemporaryDirectory(prefix="lamplume-lo-") as tmp:
        outdir = Path(tmp) / "out"
        outdir.mkdir()
        try:
            subprocess.run(
                [
                    binary,
                    "--headless",
                    "--convert-to",
                    target_ext.lstrip("."),
                    "--outdir",
                    str(outdir),
                    str(path),
                ],
                capture_output=True,
                timeout=120,
                check=False,
            )
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise ParseError(f"LibreOffice 转换失败：{exc}") from exc
        converted = list(outdir.glob(f"*{target_ext}"))
        if not converted:
            raise ParseError("LibreOffice 未能转换该文件，可能文件已损坏或格式不受支持")
        parsed = parse_file(converted[0], target_ext)
        parsed.meta["engine"] = "libreoffice"
        return parsed


def _parse_doc(path: Path) -> ParsedDocument:
    return _libreoffice_convert(path, ".docx")


def _parse_xls(path: Path) -> ParsedDocument:
    return _libreoffice_convert(path, ".xlsx")


def _parse_ppt(path: Path) -> ParsedDocument:
    return _libreoffice_convert(path, ".pptx")


# --------------------------------------------------------------------------- #
# registry
# --------------------------------------------------------------------------- #
register_parser(ParserSpec("pdf", (".pdf",), _parse_pdf, "PDF（pdfplumber / pypdf）"))
register_parser(ParserSpec("docx", (".docx",), _parse_docx, "Word 文档"))
register_parser(ParserSpec("xlsx", (".xlsx",), _parse_xlsx, "Excel 工作簿"))
register_parser(ParserSpec("pptx", (".pptx",), _parse_pptx, "PowerPoint 演示文稿"))
register_parser(ParserSpec("csv", (".csv", ".tsv", ".tab"), _parse_csv, "CSV / TSV 表格"))
register_parser(ParserSpec("html", (".html", ".htm", ".xhtml"), _parse_html, "HTML 网页"))
register_parser(ParserSpec("eml", (".eml",), _parse_eml, "邮件（含附件）"))
register_parser(ParserSpec("doc", (".doc",), _parse_doc, "旧版 Word（需 LibreOffice）"))
register_parser(ParserSpec("xls", (".xls",), _parse_xls, "旧版 Excel（需 LibreOffice）"))
register_parser(ParserSpec("ppt", (".ppt",), _parse_ppt, "旧版 PowerPoint（需 LibreOffice）"))
register_parser(ParserSpec("wps", (".wps",), _parse_doc, "WPS 文字（需 LibreOffice）"))
register_parser(ParserSpec("et", (".et",), _parse_xls, "WPS 表格（需 LibreOffice）"))
register_parser(ParserSpec("dps", (".dps",), _parse_ppt, "WPS 演示（需 LibreOffice）"))
register_parser(ParserSpec("text", (".txt", ".log"), _parse_text, "纯文本 / 日志"))
register_parser(
    ParserSpec("markdown", (".md", ".markdown", ".mdx"), _parse_markdown, "Markdown 笔记")
)

from . import parsing_extra  # noqa: E402

parsing_extra.register_all()
SUPPORTED_EXTENSIONS = supported_extensions()
