"""Markdown-aware parsing for notes, READMEs and Obsidian-style vaults.

Plain text is fine for retrieval, but Markdown carries two things worth keeping:
headings (chunk boundaries) and pipe tables (which the chunker can render row by
row with the header repeated).  YAML front matter is converted into searchable
``key: value`` lines instead of noisy ``---`` fences.
"""

from __future__ import annotations

import re
from pathlib import Path

from .document import ParsedDocument, Section, Table
from .parser_core import ParseError, read_text, split_header
from .text import CONTROL_RE, SPACE_RE, join_inline, map_compat

_ATX_HEADING = re.compile(r"^(#{1,6})\s+(.+?)\s*#*\s*$")
_SETEXT = re.compile(r"^\s*(=+|-+)\s*$")
_FENCE = re.compile(r"^\s*(```+|~~~+)")
_TABLE_SEP = re.compile(
    r"^\s*\|?\s*:?-{3,}:?\s*(?:\|\s*:?-{3,}:?\s*)+\|?\s*$"
)
_IMAGE = re.compile(r"!\[([^\]]*)\]\([^)]*\)")
_LINK = re.compile(r"\[([^\]]+)\]\(((?:[^()]|\([^)]*\))*)\)")
_REF_LINK = re.compile(r"\[([^\]]+)\]\[[^\]]*\]")
_WIKILINK = re.compile(r"(!?)\[\[([^\]|#]+)(?:#[^\]|]*)?(?:\|([^\]]+))?\]\]")
_OBSIDIAN_TAG = re.compile(r"(?<!\w)#([\w\u4e00-\u9fff/-]+)")
_INLINE_CODE = re.compile(r"`([^`]+)`")
_BOLD = re.compile(r"\*\*(.+?)\*\*|__(.+?)__")
_ITALIC = re.compile(r"(?<![\w*])\*([^*\n]+)\*(?![\w*])|(?<![\w_])_([^_\n]+)_(?![\w_])")
_STRIKE = re.compile(r"~~(.+?)~~")
_HTML_TAG = re.compile(r"</?[a-zA-Z][^>]*>")


def _wikilink_replacement(match: re.Match[str]) -> str:
    embed, target, alias = match.group(1), match.group(2).strip(), match.group(3)
    label = (alias or target).strip()
    if embed:
        if target.lower().endswith((".png", ".jpg", ".jpeg", ".webp", ".gif", ".svg")):
            return f"[图片: {label}]"
        return f"[嵌入: {label}]"
    return label


def _link_replacement(match: re.Match[str]) -> str:
    label, url = match.group(1).strip(), match.group(2).strip()
    if url.lower().startswith(("http://", "https://")) and url not in label:
        return f"{label} ({url})"
    return label


def _clean_inline(text: str) -> str:
    text = _IMAGE.sub(lambda m: f"[图片: {m.group(1).strip()}]" if m.group(1).strip() else "[图片]", text)
    text = _WIKILINK.sub(_wikilink_replacement, text)
    text = _LINK.sub(_link_replacement, text)
    text = _REF_LINK.sub(r"\1", text)
    text = _INLINE_CODE.sub(r"\1", text)
    text = _BOLD.sub(lambda m: m.group(1) or m.group(2) or "", text)
    text = _ITALIC.sub(lambda m: m.group(1) or m.group(2) or "", text)
    text = _STRIKE.sub(r"\1", text)
    text = _HTML_TAG.sub("", text)
    return text.replace("\\*", "*").replace("\\_", "_").replace("\\|", "|")


def _join_paragraph(lines: list[str]) -> str:
    text = ""
    for raw in lines:
        line = raw.strip()
        if not line:
            continue
        if not text:
            text = line
            continue
        hard = text.endswith(("  ", "\\"))
        text = text.rstrip("\\").rstrip()
        if hard:
            text += "\n" + line
        else:
            text += join_inline(text[-1], line[0]) + line
    return text


def _split_row(line: str) -> list[str]:
    stripped = line.strip()
    if stripped.startswith("|"):
        stripped = stripped[1:]
    if stripped.endswith("|"):
        stripped = stripped[:-1]
    cells = re.split(r"(?<!\\)\|", stripped)
    return [_clean_inline(cell.strip()).strip() for cell in cells]


def _parse_front_matter(lines: list[str]) -> tuple[dict[str, object], int]:
    if not lines or lines[0].strip() != "---":
        return {}, 0
    end = None
    for index in range(1, min(len(lines), 200)):
        if lines[index].strip() in {"---", "..."}:
            end = index
            break
    if end is None:
        return {}, 0

    data: dict[str, object] = {}
    current_key = ""
    for raw in lines[1:end]:
        line = raw.rstrip()
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        if line.lstrip().startswith("- ") and current_key:
            existing = data.get(current_key)
            if not isinstance(existing, list):
                existing = [] if existing in {"", None} else [existing]
                data[current_key] = existing
            existing.append(_clean_inline(line.lstrip()[2:].strip()))
            continue
        if ":" in line and not line.startswith(" "):
            key, value = line.split(":", 1)
            current_key = key.strip()
            data[current_key] = _clean_inline(value.strip().strip("\"'"))
    if not data:
        # Two horizontal rules around ordinary text are not front matter.
        return {}, 0
    return data, end + 1


def _front_matter_section(data: dict[str, object]) -> str:
    lines: list[str] = []
    for key, value in data.items():
        if isinstance(value, list):
            if value:
                lines.append(f"{key}: {'、'.join(str(item) for item in value)}")
        elif value:
            lines.append(f"{key}: {value}")
    return "\n".join(lines)


_LEADING_WS = re.compile(r"^[ \t\u3000]*")


def _clean_markdown_line(line: str) -> str:
    """Clean a normal Markdown line while keeping leading indentation."""
    leading = _LEADING_WS.match(line).group(0)
    rest = line[len(leading) :]
    rest = CONTROL_RE.sub(" ", rest)
    rest = map_compat(rest).replace("\u200b", "").replace("\ufeff", "")
    rest = SPACE_RE.sub(" ", rest).rstrip()
    return leading + rest


def _clean_code_line(line: str) -> str:
    """Clean a code line without touching its indentation or internal spacing."""
    line = CONTROL_RE.sub(" ", line).replace("\u200b", "").replace("\ufeff", "")
    return map_compat(line).rstrip()


def _normalize_markdown_lines(text: str) -> list[str]:
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    lines: list[str] = []
    fence_marker = ""
    for raw in text.split("\n"):
        if fence_marker:
            cleaned = _clean_code_line(raw)
            lines.append(cleaned)
            if cleaned.strip().startswith(fence_marker):
                fence_marker = ""
            continue
        fence = _FENCE.match(raw)
        if fence:
            fence_marker = fence.group(1)
        lines.append(_clean_markdown_line(raw))
    return lines


def parse_markdown_text(text: str, *, stem: str = "", engine: str = "text") -> ParsedDocument:
    lines = _normalize_markdown_lines(text)
    front_matter, start = _parse_front_matter(lines)
    sections: list[Section] = []
    blocks: list[str] = []
    if front_matter:
        meta_text = _front_matter_section(front_matter)
        if meta_text:
            blocks.append(meta_text)

    paragraph: list[str] = []
    index = start
    table_count = 0

    def flush_paragraph() -> None:
        nonlocal paragraph
        body = _join_paragraph(paragraph)
        if body:
            blocks.append(body)
        paragraph = []

    def flush_section() -> None:
        flush_paragraph()
        nonlocal blocks
        text = "\n\n".join(block for block in blocks if block.strip())
        if text:
            sections.append(Section(text=text))
        blocks = []

    while index < len(lines):
        line = lines[index]
        stripped = line.strip()

        fence = _FENCE.match(line)
        if fence:
            flush_section()
            marker = fence.group(1)
            block = [line]
            index += 1
            while index < len(lines):
                block.append(lines[index])
                if lines[index].strip().startswith(marker[0] * len(marker)):
                    index += 1
                    break
                index += 1
            sections.append(Section(text="\n".join(block)))
            continue

        if not stripped:
            flush_paragraph()
            index += 1
            continue

        heading = _ATX_HEADING.match(stripped)
        if heading:
            flush_paragraph()
            level = len(heading.group(1))
            blocks.append("#" * level + " " + _clean_inline(heading.group(2)).strip())
            index += 1
            continue

        if (
            index + 1 < len(lines)
            and _SETEXT.match(lines[index + 1])
            and stripped
            and not stripped.startswith(("-", "*", ">", "|"))
        ):
            flush_paragraph()
            level = 1 if lines[index + 1].strip().startswith("=") else 2
            blocks.append("#" * level + " " + _clean_inline(stripped))
            index += 2
            continue

        if "|" in line and index + 1 < len(lines) and _TABLE_SEP.match(lines[index + 1]):
            flush_section()
            headers = _split_row(line)
            rows: list[list[str]] = []
            index += 2
            while index < len(lines):
                row_line = lines[index]
                if not row_line.strip() or "|" not in row_line:
                    break
                if _ATX_HEADING.match(row_line.strip()) or _FENCE.match(row_line):
                    break
                cells = _split_row(row_line)
                if len(cells) < len(headers):
                    cells += [""] * (len(headers) - len(cells))
                rows.append(cells[: len(headers)])
                index += 1
            if headers:
                table_count += 1
                table = Table(headers=headers, rows=rows, title=f"表格 {table_count}")
                sections.append(Section(table=table))
            continue

        if stripped.startswith(">"):
            flush_paragraph()
            quote: list[str] = []
            while index < len(lines) and lines[index].strip().startswith(">"):
                quote.append(_clean_inline(lines[index].strip().lstrip(">").strip()))
                index += 1
            body = _join_paragraph(quote)
            if body:
                blocks.append(body)
            continue

        if re.match(r"^\s*(?:[-*+]|\d+[.)])\s+", line):
            flush_paragraph()
            items: list[str] = []
            while index < len(lines):
                item_line = lines[index]
                if not item_line.strip():
                    break
                if not re.match(r"^\s*(?:[-*+]|\d+[.)])\s+", item_line):
                    if item_line.startswith((" ", "\t")):
                        items.append(_clean_inline(item_line.strip()))
                        index += 1
                        continue
                    break
                items.append(_clean_inline(item_line.strip()))
                index += 1
            if items:
                blocks.append("\n".join(items))
            continue

        paragraph.append(_clean_inline(line))
        index += 1

    flush_section()

    if not sections:
        raise ParseError("Markdown 中没有可提取的文本")
    title = ""
    for section in sections:
        if not section.text:
            continue
        match = re.search(r"^# (.+)$", section.text, re.MULTILINE)
        if match:
            title = match.group(1).strip()
            break
    front_title = front_matter.get("title")
    if isinstance(front_title, str) and front_title.strip():
        title = front_title.strip()
    tags: list[str] = []
    raw_tags = front_matter.get("tags") or front_matter.get("tag")
    if isinstance(raw_tags, list):
        tags.extend(str(item).strip() for item in raw_tags if str(item).strip())
    elif isinstance(raw_tags, str) and raw_tags.strip():
        tags.extend(
            item.strip()
            for item in re.split(r"[,，、\s]+", raw_tags)
            if item.strip()
        )
    for section in sections:
        if section.text and not section.text.lstrip().startswith("```"):
            for tag in _OBSIDIAN_TAG.findall(section.text):
                if tag and tag not in tags and not tag.isdigit():
                    tags.append(tag)
    return ParsedDocument(
        sections=sections,
        meta={
            "engine": engine,
            "format": "markdown",
            "title": title or stem,
            "front_matter": sorted(front_matter),
            "front_matter_data": front_matter,
            "tags": tags,
        },
    )


def parse_markdown(path: Path) -> ParsedDocument:
    return parse_markdown_text(read_text(path), stem=path.stem)
