"""Hierarchical, structure aware chunking.

Two levels are produced for every document:

* **parent**  - a structural block (a heading section, or a whole table) that is
                large enough to answer a question on its own,
* **child**   - the retrieval unit. Small chunks are indexed and searched, and
                the API returns their parent as ``context`` (small-to-big).

Sizing is done in **tokens** (:mod:`lamplume.services.tokens`), never in raw
characters, so Chinese and English documents end up with comparable chunk
sizes. Tables are rendered row by row as ``列名: 值`` pairs and every chunk
repeats the header line, so a single row is still interpretable out of context.
Fenced code blocks are kept whole when possible, and long rows / code lines are
split while repeating their column or language context.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any, Iterator

from .parsing import Section, Table
from .text import join_inline
from .tokens import count_tokens, trim_to_tokens

_HEADING_RE = re.compile(r"^(#{1,6})\s+(.+?)\s*$")
_FENCE_RE = re.compile(r"^(```+|~~~+)\s*(.*)$")
_SPLIT_RE = re.compile(r"(?<=[。！？；])|(?<=[.!?])\s+|\n+")
_MD_LINK_RE = re.compile(r"\[(?:\\.|[^\]\\\n])+\]\(https?://[^\s)]+\)")


@dataclass
class Part:
    text: str
    start: int | None = None
    end: int | None = None
    newline: bool = False  # this part starts a new paragraph in the source
    row: int | None = None


@dataclass
class Chunk:
    text: str
    page: int | None = None
    meta: dict[str, Any] = field(default_factory=dict)
    level: str = "child"
    key: str | None = None
    parent_key: str | None = None
    start_offset: int | None = None
    end_offset: int | None = None


@dataclass
class Block:
    heading: str
    text: str
    page: int | None
    offset: int
    table: Table | None
    section: int
    meta: dict[str, Any] = field(default_factory=dict)
    kind: str = "text"  # text | table | code
    language: str = ""


# --------------------------------------------------------------------------- #
# block extraction
# --------------------------------------------------------------------------- #
def _flush_lines(
    lines: list[tuple[str, int, int]], headings: list[str], page: int | None, section: int
) -> Iterator[Block]:
    if not lines:
        return
    first = 0
    while first < len(lines) and not lines[first][0].strip():
        first += 1
    last = len(lines) - 1
    while last >= first and not lines[last][0].strip():
        last -= 1
    if last < first:
        return

    selected = lines[first : last + 1]
    body = "\n".join(item[0] for item in selected)
    yield Block(
        heading=" > ".join(headings),
        text=body,
        page=page,
        offset=selected[0][1],
        table=None,
        section=section,
    )


def _iter_blocks(section: Section, headings: list[str], section_index: int) -> Iterator[Block]:
    if section.table is not None:
        yield Block(
            heading=" > ".join(headings),
            text="",
            page=section.page,
            offset=0,
            table=section.table,
            section=section_index,
            kind="table",
        )
        return

    text = section.text or ""
    buffer: list[tuple[str, int, int]] = []
    lines = text.split("\n")
    offsets: list[tuple[int, int]] = []
    cursor = 0
    for line in lines:
        offsets.append((cursor, cursor + len(line)))
        cursor += len(line) + 1
    index = 0
    while index < len(lines):
        line = lines[index]
        start, end = offsets[index]
        stripped = line.strip()
        fence = _FENCE_RE.match(stripped)
        if fence:
            yield from _flush_lines(buffer, headings, section.page, section_index)
            buffer = []
            marker = fence.group(1)
            language = fence.group(2).strip()
            code_lines: list[str] = []
            index += 1
            content_start = offsets[index][0] if index < len(lines) else end + 1
            while index < len(lines):
                code_line = lines[index]
                index += 1
                if code_line.strip().startswith(marker[0] * len(marker)):
                    break
                code_lines.append(code_line)
            if code_lines and any(item.strip() for item in code_lines):
                yield Block(
                    heading=" > ".join(headings),
                    text="\n".join(code_lines),
                    page=section.page,
                    offset=content_start,
                    table=None,
                    section=section_index,
                    kind="code",
                    language=language,
                )
            continue

        match = _HEADING_RE.match(stripped)
        if match:
            yield from _flush_lines(buffer, headings, section.page, section_index)
            buffer = []
            level = len(match.group(1))
            headings[:] = headings[: level - 1] + [match.group(2).strip()]
        else:
            buffer.append((line, start, end))
        index += 1
    yield from _flush_lines(buffer, headings, section.page, section_index)


def _block_prefix(block: Block) -> str:
    lines: list[str] = []
    if block.heading:
        lines.append(f"[{block.heading}]")
    if block.table is not None:
        if block.table.title:
            lines.append(f"[{block.table.title}]")
        header = block.table.header_line()
        if header:
            lines.append(header)
    return "\n".join(lines) + "\n" if lines else ""


# --------------------------------------------------------------------------- #
# parts (sentence / row level units that never exceed a child chunk)
# --------------------------------------------------------------------------- #
def _make_part(segment: str, base: int, max_tokens: int) -> list[Part]:
    stripped = segment.strip()
    if not stripped:
        return []
    lead = len(segment) - len(segment.lstrip())
    start = base + lead
    if count_tokens(stripped) <= max_tokens:
        return [Part(stripped, start, start + len(stripped))]
    return _hard_split(stripped, max_tokens, start)


def _extend_past_link(text: str, end: int) -> int:
    for match in _MD_LINK_RE.finditer(text):
        if match.start() < end < match.end():
            return match.end()
    return end


def _hard_split(text: str, max_tokens: int, base: int | None) -> list[Part]:
    """Split on character boundaries with a binary search on token count."""
    parts: list[Part] = []
    index = 0
    length = len(text)
    while index < length:
        low, high = index + 1, length
        while low < high:
            middle = (low + high + 1) // 2
            if count_tokens(text[index:middle]) <= max_tokens:
                low = middle
            else:
                high = middle - 1
        end = _extend_past_link(text, max(low, index + 1))
        segment = text[index:end]
        stripped = segment.strip()
        if stripped:
            lead = len(segment) - len(segment.lstrip())
            start = None if base is None else base + index + lead
            parts.append(
                Part(stripped, start, None if start is None else start + len(stripped))
            )
        index = end
    return parts


def _split_parts(text: str, max_tokens: int, base_offset: int = 0) -> list[Part]:
    segments: list[tuple[str, int, bool]] = []
    previous = 0
    newline = False
    for match in _SPLIT_RE.finditer(text):
        if match.start() > previous:
            segments.append((text[previous : match.start()], previous, newline))
            newline = False
        if "\n" in match.group(0):
            newline = True
        previous = max(previous, match.end())
    if previous < len(text):
        segments.append((text[previous:], previous, newline))

    parts: list[Part] = []
    for segment, offset, is_newline in segments:
        made = _make_part(segment, base_offset + offset, max_tokens)
        if made:
            made[0].newline = is_newline
            parts.extend(made)
    return parts


def _split_table_pair(pair: str, max_tokens: int) -> list[Part]:
    """Split one ``列名: 值`` pair while repeating the column name."""
    separator = pair.find(": ")
    if separator < 0:
        return _hard_split(pair, max_tokens, None)
    prefix = pair[: separator + 2]
    value = pair[separator + 2 :]
    prefix_tokens = count_tokens(prefix)
    budget = max_tokens - prefix_tokens
    if budget < 8:
        return _hard_split(pair, max_tokens, None)
    parts: list[Part] = []
    for piece in _hard_split(value, budget, None):
        text = prefix + piece.text
        if count_tokens(text) <= max_tokens:
            parts.append(Part(text))
        else:
            parts.extend(_hard_split(text, max_tokens, None))
    return parts


def _table_parts(table: Table, max_tokens: int) -> list[Part]:
    parts: list[Part] = []
    for row_index, row in enumerate(table.rows, start=1):
        pairs: list[str] = []
        for index, cell in enumerate(row):
            value = (cell or "").strip()
            if not value:
                continue
            name = table.headers[index].strip() if index < len(table.headers) else ""
            name = name or f"列{index + 1}"
            pairs.append(f"{name}: {value}")
        if not pairs:
            continue
        line = "；".join(pairs)
        if count_tokens(line) <= max_tokens:
            parts.append(Part(line, row=row_index))
            continue

        group: list[str] = []
        group_tokens = 0
        for pair in pairs:
            pair_tokens = count_tokens(pair)
            if pair_tokens <= max_tokens:
                if group and group_tokens + pair_tokens + 1 > max_tokens:
                    parts.append(Part("；".join(group), row=row_index))
                    group = []
                    group_tokens = 0
                group.append(pair)
                group_tokens += pair_tokens + 1
                continue
            if group:
                parts.append(Part("；".join(group), row=row_index))
                group = []
                group_tokens = 0
            for piece in _split_table_pair(pair, max_tokens):
                piece.row = row_index
                parts.append(piece)
        if group:
            parts.append(Part("；".join(group), row=row_index))
    return parts


def _code_parts(text: str, max_tokens: int, base_offset: int | None = None) -> list[Part]:
    """Split code on line boundaries; a single overlong line is hard-split."""
    if not text.strip():
        return []
    if count_tokens(text) <= max_tokens:
        start = base_offset
        end = None if start is None else start + len(text)
        return [Part(text, start, end, True)]

    parts: list[Part] = []
    cursor = 0
    for line in text.split("\n"):
        start, end = cursor, cursor + len(line)
        cursor = end + 1
        line_start = None if base_offset is None else base_offset + start
        line_end = None if base_offset is None else base_offset + end
        if count_tokens(line) <= max_tokens:
            parts.append(Part(line, line_start, line_end, True))
        else:
            for piece in _hard_split(line, max_tokens, line_start):
                piece.newline = True
                parts.append(piece)
    return parts


def _join_separator(left: str, right: str) -> str:
    return join_inline(left, right)


def _group_text(group: list[Part], table: bool = False, code: bool = False) -> str:
    if table or code:
        return "\n".join(part.text for part in group)
    text = ""
    for part in group:
        if not text:
            text = part.text
            continue
        if part.newline:
            text += "\n" + part.text
            continue
        text += _join_separator(text[-1], part.text[0]) + part.text
    return text


def _group_bounds(group: list[Part]) -> tuple[int, int] | None:
    starts = [part.start for part in group if part.start is not None]
    ends = [part.end for part in group if part.end is not None]
    if not starts or not ends:
        return None
    return min(starts), max(ends)


_WORD_CHARS = frozenset(
    "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_"
)
_OVERLAP_LEADING_PUNCT = " \t\r\n.,;:!?)]}%/"


_STRUCTURED_LINE_RE = re.compile(r"^(?:[-*+]\s|\d+[.)]\s|#{1,6}\s|```|~~~|\|)")


def _trim_overlap_start(text: str, start: int) -> int:
    """Move a character cut forward to the next safe word/line boundary."""
    length = len(text)
    if start <= 0 or start >= length:
        return start
    line_start = text.rfind("\n", 0, start) + 1
    line_end = text.find("\n", start)
    if line_end == -1:
        line_end = length
    current_line = text[line_start:line_end]
    # Cutting inside a list item or heading loses its marker; start at the next
    # line instead so the overlap never duplicates a broken bullet.
    if line_start > 0 and _STRUCTURED_LINE_RE.match(current_line.lstrip()):
        return line_end + 1 if line_end < length else length
    if text[start] in _WORD_CHARS and text[start - 1] in _WORD_CHARS:
        while start < length and text[start] in _WORD_CHARS:
            start += 1
    while start < length and text[start] in _OVERLAP_LEADING_PUNCT:
        start += 1
    return start


def _overlap_tail(text: str, max_tokens: int) -> str:
    """Trim an overlap tail without leaving a half Markdown link or word behind."""
    tail = trim_to_tokens(text, max_tokens)
    if not tail:
        return tail
    start = len(text) - len(tail)
    for match in _MD_LINK_RE.finditer(text):
        if match.start() < start < match.end():
            start = match.start()
            break
    start = _trim_overlap_start(text, start)
    if start <= 0:
        tail = text
    else:
        tail = text[start:]
    tail = re.sub(
        r"\[(?:\\.|[^\]\\\n])*\]\([^\s)]*$|\[(?:\\.|[^\]\\\n])*$", "", tail
    ).rstrip()
    close = tail.find("](")
    opening = tail.find("[")
    if close != -1 and (opening == -1 or close < opening):
        end = tail.find(")", close)
        if end != -1:
            tail = tail[end + 1 :].lstrip()
    return tail


def _overlap_tail_lines(text: str, max_tokens: int) -> str:
    """Line-aligned overlap for code and table chunks."""
    if not text or max_tokens <= 0:
        return ""
    if count_tokens(text) <= max_tokens:
        return text
    kept: list[str] = []
    total = 0
    for line in reversed(text.split("\n")):
        tokens = count_tokens(line)
        if kept and total + tokens + 1 > max_tokens:
            break
        if not kept and tokens > max_tokens:
            return _overlap_tail(line, max_tokens)
        kept.append(line)
        total += tokens + 1
    return "\n".join(reversed(kept)).strip("\n")


def _pack_parts(
    parts: list[Part],
    budget: int,
    overlap_tokens: int,
    table: bool = False,
    code: bool = False,
) -> list[list[Part]]:
    """Greedily pack parts into groups no larger than ``budget`` tokens."""
    if not parts:
        return []

    groups: list[list[Part]] = []
    current: list[Part] = []
    current_tokens = 0

    for part in parts:
        tokens = count_tokens(part.text)
        if not current:
            current = [part]
            current_tokens = tokens
            continue
        if current_tokens + tokens + 1 <= budget:
            current.append(part)
            current_tokens += tokens + 1
            continue

        groups.append(current)
        carry: Part | None = None
        if overlap_tokens > 0:
            text = _group_text(current, table, code)
            tail = (
                _overlap_tail_lines(text, overlap_tokens)
                if table or code
                else _overlap_tail(text, overlap_tokens)
            )
            if tail and count_tokens(tail) + tokens + 1 <= budget:
                bounds = _group_bounds(current)
                if bounds:
                    carry = Part(tail, max(0, bounds[1] - len(tail)), bounds[1])
                else:
                    carry = Part(tail)
        current = [carry, part] if carry is not None else [part]
        current_tokens = tokens + (count_tokens(carry.text) + 1 if carry is not None else 0)

    if current:
        groups.append(current)
    return groups


def _apply_timeline(chunk: Chunk, timeline: list[dict[str, Any]] | None) -> None:
    if not timeline or chunk.start_offset is None or chunk.end_offset is None:
        return
    start, end = chunk.start_offset, chunk.end_offset
    hits = [item for item in timeline if item["end"] > start and item["start"] < end]
    if not hits:
        return
    first, last = hits[0], hits[-1]
    chunk.meta["start_time"] = first["start_time"]
    chunk.meta["end_time"] = last["end_time"]
    chunk.meta["start_seconds"] = first["start_seconds"]
    chunk.meta["end_seconds"] = last["end_seconds"]


def _merge_tiny_heading_blocks(
    items: list[tuple[Any, int, int, Block]],
    limit: int,
) -> list[tuple[Any, int, int, Block]]:
    """Merge a tiny heading-only block into the next nested section block."""
    merged: list[tuple[Any, int, int, Block]] = []
    index = 0
    while index < len(items):
        section, section_index, block_index, block = items[index]
        if (
            index + 1 < len(items)
            and block.table is None
            and block.kind == "text"
            and block.heading
            and not (isinstance(section.meta, dict) and section.meta.get("timeline"))
            and count_tokens(_block_prefix(block) + block.text) <= limit
        ):
            next_section, next_section_index, next_block_index, next_block = items[index + 1]
            is_nested_heading = (
                next_block.table is None
                and next_block.kind == "text"
                and next_block.heading.startswith(block.heading + " > ")
                and next_block.page == block.page
                and not (
                    isinstance(next_section.meta, dict)
                    and next_section.meta.get("timeline")
                )
            )
            if is_nested_heading and block.text.strip() and next_block.text.strip():
                combined = Block(
                    heading=next_block.heading,
                    text=block.text.strip() + "\n\n" + next_block.text.strip(),
                    page=next_block.page,
                    offset=next_block.offset,
                    table=None,
                    section=next_block.section,
                    meta=dict(next_block.meta),
                    kind=next_block.kind,
                    language=next_block.language,
                )
                merged.append((next_section, next_section_index, next_block_index, combined))
                index += 2
                continue
        merged.append((section, section_index, block_index, block))
        index += 1
    return merged


def _normalize_params(child_tokens: int, overlap_tokens: int) -> tuple[int, int]:
    child = max(48, int(child_tokens))
    overlap = max(0, min(int(overlap_tokens), child // 3))
    return child, overlap


# --------------------------------------------------------------------------- #
# public API
# --------------------------------------------------------------------------- #
def chunk_sections(
    sections: list[Section],
    child_tokens: int = 320,
    parent_tokens: int = 1400,
    overlap_tokens: int = 48,
    *,
    table_child_tokens: int | None = None,
    table_overlap_tokens: int | None = None,
    code_child_tokens: int | None = None,
    code_overlap_tokens: int | None = None,
    subtitle_child_tokens: int | None = None,
    subtitle_overlap_tokens: int | None = None,
) -> list[Chunk]:
    """Return parents and their children, parents first.

    Parents carry ``key``; children carry ``parent_key`` matching it.
    Per-type sizes default to the global values (table/code overlap defaults to
    0) and can be overridden independently.
    """
    default_child, default_overlap = _normalize_params(child_tokens, overlap_tokens)
    table_child, table_overlap = _normalize_params(
        table_child_tokens if table_child_tokens is not None else default_child,
        table_overlap_tokens if table_overlap_tokens is not None else 0,
    )
    code_child, code_overlap = _normalize_params(
        code_child_tokens if code_child_tokens is not None else default_child,
        code_overlap_tokens if code_overlap_tokens is not None else 0,
    )
    subtitle_child, subtitle_overlap = _normalize_params(
        subtitle_child_tokens if subtitle_child_tokens is not None else default_child,
        subtitle_overlap_tokens if subtitle_overlap_tokens is not None else default_overlap,
    )
    base_parent_tokens = max(default_child * 2, parent_tokens)

    chunks: list[Chunk] = []
    headings: list[str] = []
    items: list[tuple[Any, int, int, Block]] = []
    for section_index, section in enumerate(sections):
        for block_index, block in enumerate(_iter_blocks(section, headings, section_index)):
            items.append((section, section_index, block_index, block))
    items = _merge_tiny_heading_blocks(items, max(48, default_child // 4))

    for section, section_index, block_index, block in items:
        section_meta = section.meta if isinstance(section.meta, dict) else {}
        timeline = section_meta.get("timeline")
        is_subtitle = bool(timeline) or section_meta.get("kind") == "subtitle"

        is_table = block.table is not None
        is_code = block.kind == "code"
        if is_table:
            active_child, active_overlap = table_child, table_overlap
        elif is_code:
            active_child, active_overlap = code_child, code_overlap
        elif is_subtitle:
            active_child, active_overlap = subtitle_child, subtitle_overlap
        else:
            active_child, active_overlap = default_child, default_overlap
        active_parent = max(active_child * 2, base_parent_tokens)

        prefix = _block_prefix(block)
        prefix_tokens = count_tokens(prefix)
        fence_open = f"```{block.language}\n" if is_code else ""
        fence_close = "\n```" if is_code else ""
        if is_code:
            prefix_tokens += count_tokens(fence_open) + count_tokens(fence_close)
        parts_budget = max(32, active_child - prefix_tokens)
        if is_table:
            parts = _table_parts(block.table, parts_budget)
        elif is_code:
            parts = _code_parts(block.text, parts_budget, base_offset=block.offset)
        else:
            parts = _split_parts(block.text, parts_budget, base_offset=block.offset)
        if not parts:
            continue

        meta: dict[str, Any] = {"section": section_index}
        if block.heading:
            meta["heading"] = block.heading
        if is_table and block.table is not None:
            if block.table.title:
                meta["table"] = block.table.title
            meta["table_headers"] = list(block.table.headers)
            meta["table_id"] = f"{section_index}:{block_index}"
        if is_code:
            meta["code"] = (block.language.split()[0] if block.language else "text") or "text"

        parent_budget = max(active_child, active_parent - prefix_tokens)
        for group_index, group in enumerate(
            _pack_parts(parts, parent_budget, 0, is_table, is_code)
        ):
            key = f"{section_index}:{block_index}:{group_index}"
            parent_chunk = _build_chunk(
                block, prefix, fence_open, fence_close, meta, group,
                "parent", key, None, is_table, is_code,
            )
            _apply_timeline(parent_chunk, timeline)
            chunks.append(parent_chunk)

            child_budget = parts_budget
            for child_group in _pack_parts(
                group, child_budget, active_overlap, is_table, is_code
            ):
                child_chunk = _build_chunk(
                    block, prefix, fence_open, fence_close, meta, child_group,
                    "child", None, key, is_table, is_code,
                )
                _apply_timeline(child_chunk, timeline)
                chunks.append(child_chunk)

    return chunks


def _build_chunk(
    block: Block,
    prefix: str,
    fence_open: str,
    fence_close: str,
    meta: dict[str, Any],
    group: list[Part],
    level: str,
    key: str | None,
    parent_key: str | None,
    table: bool,
    code: bool,
) -> Chunk:
    bounds = _group_bounds(group)
    body = _group_text(group, table, code)
    if code:
        body = fence_open + body + fence_close
    chunk_meta = dict(meta)
    if table:
        rows = sorted({part.row for part in group if part.row is not None})
        if rows:
            chunk_meta["row_start"] = rows[0]
            chunk_meta["row_end"] = rows[-1]
            if level == "child" and block.table is not None:
                chunk_meta["table_rows"] = [
                    list(block.table.rows[row - 1])
                    for row in rows
                    if 1 <= row <= len(block.table.rows)
                ]
    return Chunk(
        text=prefix + body,
        page=block.page,
        meta=chunk_meta,
        level=level,
        key=key,
        parent_key=parent_key,
        start_offset=bounds[0] if bounds else None,
        end_offset=bounds[1] if bounds else None,
    )
