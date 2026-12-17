"""PDF text cleanup and CJK paragraph reflow.

PDF extractors emit one newline per *rendered* line, so a wrapped Chinese
paragraph arrives as a pile of short lines. Another common artefact is glyph
remapping: spaces come out as control characters (``\\x01``) and Chinese
characters as Kangxi radicals (``⽂档``), which break keyword matching.

Both are repaired here, before chunking.
"""

from __future__ import annotations

import re
from collections import Counter

from .text import CONTROL_RE, map_compat

_SENTENCE_END = "。！？!?；;."
_HEADING_RE = re.compile(
    r"^(\d+(\.\d+){0,3}[\s、.]|第[一二三四五六七八九十百0-9]+[章节条]"
    r"|[一二三四五六七八九十]+、|[（(][一二三四五六七八九十0-9]+[）)])"
)
_LIST_START_RE = re.compile(
    r"^(\d+(\.\d+)*[\.、)]|#|[-•·*●○▪◦]|第[一二三四五六七八九十百0-9]+[章节条]"
    r"|[（(]\d+[)）]|[①-⑳])"
)
_HEADING_MAX_LEN = 40

_NUMBERED_HEADING_RE = re.compile(
    r"^([一二三四五六七八九十百]+、|第[一二三四五六七八九十百0-9]+[章节]|\d+(?:\.\d+)*[\s、.])"
)
_CAPTION_END = ("。", "！", "？", "；", "!", "?", ";", "，", ",")


def clean_text(text: str) -> str:
    """Map control characters to spaces and repair compatibility glyphs."""
    text = CONTROL_RE.sub(" ", text)
    text = map_compat(text)
    return text.replace("\u00ad", "").replace("\u200b", "").replace("\ufeff", "")


def _join_lines(previous: str, line: str) -> str:
    if previous.endswith("-") and line[:1].isascii() and line[:1].islower():
        return previous[:-1] + line
    if previous[-1:] in "([{/" or line[:1] in ".,;:!?)]}%/":
        return previous + line
    if previous[-1:].isascii() or line[:1].isascii():
        return previous + " " + line
    return previous + line


def _ends_paragraph(previous: str) -> bool:
    if previous.endswith(tuple(_SENTENCE_END)):
        return True
    return bool(_HEADING_RE.match(previous)) and len(previous) <= _HEADING_MAX_LEN


def reflow(text: str, headings: dict[str, int] | None = None) -> str:
    """Join soft line breaks back into paragraphs.

    A trailing space before the newline marks a real paragraph / table-row
    break (it survives from the PDF's word spacing), so those are kept. Lines
    present in ``headings`` (font-size detection) always stay on their own line.
    """
    lines: list[str] = []
    last_hard = True  # trailing space of the previous line marks a paragraph end
    last_heading_level = 0

    for raw_line in text.split("\n"):
        hard = raw_line != raw_line.rstrip()
        line = raw_line.strip()
        if not line:
            if lines and lines[-1]:
                lines.append("")
            last_hard = True
            last_heading_level = 0
            continue

        level = 0
        if headings:
            level = headings.get(heading_key(line), 0)
        if level:
            if (
                last_heading_level == level
                and lines
                and lines[-1]
                and len(line) <= 8
                and len(lines[-1]) <= 30
            ):
                lines[-1] += line  # title split across visual lines
            else:
                if lines and lines[-1]:
                    lines.append("")
                lines.append(line)
            last_hard = True
            last_heading_level = level
            continue

        if last_heading_level and len(line) <= 6 and line[-1] in "）)】]》」" and lines and lines[-1]:
            lines[-1] += line  # e.g. the "版）" tail of a wrapped title
            last_hard = True
            continue

        last_heading_level = 0
        if (
            lines
            and lines[-1]
            and not last_hard
            and not _LIST_START_RE.match(line)
            and not _ends_paragraph(lines[-1])
        ):
            lines[-1] = _join_lines(lines[-1], line)
            last_hard = hard
            continue

        lines.append(line)
        last_hard = hard

    return "\n".join(lines).strip()


# --------------------------------------------------------------------------- #
# boilerplate (running headers, footers, watermarks, page numbers)
# --------------------------------------------------------------------------- #
_PAGE_NUMBER_RE = re.compile(
    r"^("
    r"第\s*\d{1,4}\s*页(\s*[/／]\s*共?\s*\d{1,4}\s*页)?"
    r"|\d{1,4}\s*[/／]\s*\d{1,4}"
    r"|page\s*\d{1,4}(\s*(of|/)\s*\d{1,4})?"
    r"|[-—–]?\s*\d{1,4}\s*[-—–]?"
    r")$",
    re.IGNORECASE,
)


def is_page_number(line: str) -> bool:
    return bool(_PAGE_NUMBER_RE.match(line.strip()))


def detect_boilerplate(
    texts: list[str],
    page_count: int,
    *,
    min_ratio: float = 0.6,
    min_pages: int = 3,
    max_length: int = 80,
) -> set[str]:
    """Find short lines that repeat on most pages (headers, footers, watermarks)."""
    if page_count < min_pages or not texts:
        return set()

    counter: Counter[str] = Counter()
    for text in texts:
        seen: set[str] = set()
        for line in text.split("\n"):
            key = line.strip()
            if 0 < len(key) <= max_length and key not in seen:
                counter[key] += 1
                seen.add(key)

    threshold = max(min_pages, int(page_count * min_ratio))
    return {line for line, count in counter.items() if count >= threshold}


def strip_boilerplate(text: str, boilerplate: set[str]) -> tuple[str, int]:
    """Remove running headers/footers and page-number-only lines."""
    removed = 0
    kept: list[str] = []
    for line in text.split("\n"):
        key = line.strip()
        if not key:
            kept.append("")
            continue
        if key in boilerplate or is_page_number(key):
            removed += 1
            continue
        kept.append(line)
    return "\n".join(kept).strip(), removed


def mark_headings(text: str, headings: dict[str, int] | None = None) -> str:
    """Prefix heading lines with ``#`` so the chunker can use them as boundaries.

    Two sources: font-size detection done by the PDF parser (``headings`` maps a
    normalized line to a level) and explicit numbering like ``一、`` / ``1.2``.
    """
    out: list[str] = []
    for line in text.split("\n"):
        stripped = line.strip()
        if not stripped:
            out.append("")
            continue

        level = 0
        match = None
        if len(stripped) <= 40 and not stripped.endswith(_CAPTION_END):
            match = _NUMBERED_HEADING_RE.match(stripped)
        if match:
            level = 1 + stripped[: len(match.group(1))].count(".")
        elif headings:
            level = headings.get(heading_key(stripped), 0)

        if level:
            out.append("#" * min(level, 6) + " " + stripped)
        else:
            out.append(line)
    return "\n".join(out)


_NUMBERING_PREFIX = re.compile(
    r"^(\(?\d+(?:\.\d+)*[\.、\)]?|[一二三四五六七八九十百]+、|第[0-9一二三四五六七八九十百]+[章节])"
)


def heading_key(text: str) -> str:
    """Normalize a heading line for matching (drop spaces and list numbering)."""
    compact = "".join(text.split())
    return _NUMBERING_PREFIX.sub("", compact, count=1)
