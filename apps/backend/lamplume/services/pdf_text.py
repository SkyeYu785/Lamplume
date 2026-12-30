"""PDF text cleanup and CJK paragraph reflow.

PDF extractors emit one newline per *rendered* line, so a wrapped Chinese
paragraph arrives as a pile of short lines. Another common artefact is glyph
remapping: spaces come out as control characters (``\\x01``) and Chinese
characters as Kangxi radicals (``⽂档``), which break keyword matching.

Both are repaired here, before chunking.
"""

from __future__ import annotations

import re
import statistics
from collections import Counter

from .text import CJK_RE, CONTROL_RE, map_compat

_SENTENCE_END = "。！？!?；;."
_HEADING_RE = re.compile(
    r"^(\d+(\.\d+){0,3}[\s、.]|第[一二三四五六七八九十百0-9]+[章节条]"
    r"|[一二三四五六七八九十]+、|[（(][一二三四五六七八九十0-9]+[）)])"
)
_LIST_START_RE = re.compile(
    r"^(?:\d+[.、)](?!\d)|\d+\)|\d+(?:\.\d+)+[\s、)）]|#|[-•·*●○▪◦]"
    r"|第[一二三四五六七八九十百0-9]+[章节条]|[（(]\d+[)）]|[①-⑳])"
)
_HEADING_MAX_LEN = 40
# Metadata rows such as ``文档编号：FIN-...`` / ``密级：...`` are separate
# visual lines, not wrapped prose. Two adjacent rows must not be reflowed into
# one paragraph.
_FIELD_LINE_RE = re.compile(
    r"^[A-Za-z\u3400-\u9fff][A-Za-z0-9\u3400-\u9fff·_ /&().-]{0,15}\s*[：:]\s*\S"
)

_NUMBERED_HEADING_RE = re.compile(
    r"^([一二三四五六七八九十百]+、|第[一二三四五六七八九十百0-9]+[章节]|\d+(?:\.\d+)*[\s、.])"
)
_CAPTION_END = ("。", "！", "？", "；", "!", "?", ";", "，", ",")
_MD_LINK_RE = re.compile(r"\[((?:\\.|[^\]\\\n])+)\]\([^)\s]+\)")
_MD_ESCAPE_RE = re.compile(r"\\([\\\[\]])")
_FENCE_LINE_RE = re.compile(r"^(```+|~~~+)")
_CODE_START_RE = re.compile(
    r"^(?:if|for|while|switch|return|else|using|var|int|char|void|bool|float|double|"
    r"long|short|unsigned|struct|class|public|private|protected|static|const|sizeof|"
    r"new|delete|case|break|continue|namespace|enum|TCHAR|HANDLE|HMODULE|BOOL|DWORD)\b"
)


def _plain_line(text: str) -> str:
    """Return a line with Markdown link syntax reduced to its visible label."""
    return _MD_ESCAPE_RE.sub(
        r"\1", _MD_LINK_RE.sub(lambda match: match.group(1), text)
    )


def _numbered_heading_level(stripped: str) -> int:
    """Level for an explicit numbering heading, ignoring code-like lines."""
    if len(stripped) > 40 or stripped.endswith(_CAPTION_END):
        return 0
    match = _NUMBERED_HEADING_RE.match(stripped)
    if not match:
        return 0
    rest = stripped[match.end() :].strip()
    if not rest or not re.search(r"[A-Za-z\u3400-\u9fff]", rest):
        return 0
    if re.search(r"[{};=<>\[\]]|//|->|::", rest):
        return 0
    if _CODE_START_RE.match(rest):
        return 0
    if re.match(r"^[A-Za-z_][\w:]*\s*\(", rest):
        return 0
    return 1 + stripped[: len(match.group(1))].count(".")


def clean_text(text: str) -> str:
    """Map control characters to spaces and repair compatibility glyphs."""
    text = CONTROL_RE.sub(" ", text)
    text = map_compat(text)
    return text.replace("\u00ad", "").replace("\u200b", "").replace("\ufeff", "")


def join_wrapped(previous: str, line: str) -> str:
    """Join two visual lines that belong to the same paragraph."""
    if previous.endswith("-") and line[:1].isascii() and line[:1].islower():
        return previous[:-1] + line
    if previous[-1:] in "([{/" or line[:1] in ".,;:!?)]}%/":
        return previous + line
    # Keep numbers attached to CJK text when a wrap split them apart
    # (``速动比率`` + ``2.1。`` / ``2024年1`` + ``月1日``).
    if previous[-1:].isdigit() and not line[:1].isascii():
        return previous + line
    if not previous[-1:].isascii() and line[:1].isdigit():
        return previous + line
    if previous[-1:].isascii() or line[:1].isascii():
        return previous + " " + line
    return previous + line


def _ends_paragraph(previous: str) -> bool:
    if previous.endswith(tuple(_SENTENCE_END)):
        return True
    if previous.lstrip().startswith("#"):
        return True
    return bool(_HEADING_RE.match(previous)) and len(previous) <= _HEADING_MAX_LEN


def _is_field_line(line: str) -> bool:
    """True for a short ``键：值`` metadata row."""
    return bool(_FIELD_LINE_RE.match(line.strip()))


def reflow(text: str, headings: dict[str, int] | None = None) -> str:
    """Join soft line breaks back into paragraphs.

    A trailing space before the newline marks a real paragraph / table-row
    break (it survives from the PDF's word spacing), so those are kept. Lines
    present in ``headings`` (font-size detection) always stay on their own line.
    """
    lines: list[str] = []
    last_hard = True  # trailing space of the previous line marks a paragraph end
    last_heading_level = 0
    fence_marker = ""
    field_run = 0  # consecutive metadata rows at the end of ``lines``

    for raw_line in text.split("\n"):
        hard = raw_line != raw_line.rstrip()
        line = raw_line.strip()
        if fence_marker:
            lines.append(raw_line.rstrip())
            stripped = line.strip()
            if stripped.startswith(fence_marker):
                fence_marker = ""
                lines.append("")
            last_hard = True
            last_heading_level = 0
            field_run = 0
            continue
        if _FENCE_LINE_RE.match(line):
            if lines and lines[-1]:
                lines.append("")
            lines.append(line)
            fence_marker = _FENCE_LINE_RE.match(line).group(1)
            last_hard = True
            last_heading_level = 0
            field_run = 0
            continue

        if not line:
            if lines and lines[-1]:
                lines.append("")
            last_hard = True
            last_heading_level = 0
            field_run = 0
            continue

        markdown_heading = re.match(r"^(#{1,6})\s+", line)
        if markdown_heading:
            level = len(markdown_heading.group(1))
            if lines and lines[-1]:
                lines.append("")
            lines.append(line)
            last_hard = True
            last_heading_level = level
            field_run = 0
            continue

        level = 0
        if headings:
            level = headings.get(heading_key(_plain_line(line)), 0)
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
            field_run = 0
            continue

        if last_heading_level and len(line) <= 6 and line[-1] in "）)】]》」" and lines and lines[-1]:
            lines[-1] += line  # e.g. the "版）" tail of a wrapped title
            last_hard = True
            field_run = 0
            continue

        last_heading_level = 0
        is_field = _is_field_line(line)
        if (
            lines
            and lines[-1]
            and not last_hard
            and not _LIST_START_RE.match(line)
            and not _ends_paragraph(lines[-1])
            and not is_field
            and not (_is_field_line(lines[-1]) and field_run >= 2)
        ):
            lines[-1] = join_wrapped(lines[-1], line)
            last_hard = hard
            field_run = 0
            continue

        lines.append(line)
        last_hard = hard
        field_run = field_run + 1 if is_field else 0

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


_BOILERPLATE_PAGE_SUFFIX_RE = re.compile(
    r"\s+(?:page\s*)?\d{1,4}\s*(?:/|of)\s*\d{1,4}\s*$", re.IGNORECASE
)
_BOILERPLATE_DATETIME_PREFIX_RE = re.compile(
    r"^\d{4}[/-]\d{1,2}[/-]\d{1,2}(?:\s+\d{1,2}:\d{2}(?::\d{2})?)?\s+"
)


def is_page_number(line: str) -> bool:
    key = _plain_line(line.strip())
    return bool(_PAGE_NUMBER_RE.match(key))


def _boilerplate_key(line: str) -> str:
    """Normalize a line so headers/footers with varying page/date match."""
    key = _plain_line(line.strip())
    key = _BOILERPLATE_DATETIME_PREFIX_RE.sub("", key)
    key = _BOILERPLATE_PAGE_SUFFIX_RE.sub("", key)
    return " ".join(key.split()).strip()


def detect_boilerplate(
    texts: list[str],
    page_count: int,
    *,
    min_ratio: float = 0.6,
    min_pages: int = 3,
    max_length: int = 240,
) -> set[str]:
    """Find short lines that repeat on most pages (headers, footers, watermarks)."""
    if page_count < min_pages or not texts:
        return set()

    counter: Counter[str] = Counter()
    for text in texts:
        seen: set[str] = set()
        fence_marker = ""
        for line in text.split("\n"):
            stripped = line.strip()
            if fence_marker:
                if stripped.startswith(fence_marker):
                    fence_marker = ""
                continue
            if _FENCE_LINE_RE.match(stripped):
                fence_marker = _FENCE_LINE_RE.match(stripped).group(1)
                continue
            key = _boilerplate_key(line)
            if (
                0 < len(key) <= max_length
                and not is_page_number(key)
                and key not in seen
            ):
                counter[key] += 1
                seen.add(key)

    threshold = max(min_pages, int(page_count * min_ratio))
    return {line for line, count in counter.items() if count >= threshold}


def strip_boilerplate(text: str, boilerplate: set[str]) -> tuple[str, int]:
    """Remove running headers/footers and page-number-only lines."""
    removed = 0
    kept: list[str] = []
    fence_marker = ""
    for line in text.split("\n"):
        key = line.strip()
        if fence_marker:
            kept.append(line)
            if key.startswith(fence_marker):
                fence_marker = ""
            continue
        if _FENCE_LINE_RE.match(key):
            # Never treat fenced code (or its delimiters) as boilerplate: it can
            # repeat across pages and stripping one fence corrupts the block.
            kept.append(line)
            fence_marker = _FENCE_LINE_RE.match(key).group(1)
            continue
        if not key:
            kept.append("")
            continue
        normalized = _boilerplate_key(key)
        if is_page_number(key) or normalized in boilerplate or key in boilerplate:
            removed += 1
            continue
        kept.append(line)
    return "\n".join(kept).strip(), removed


def guess_text_headings(text: str) -> dict[str, int]:
    """Best-effort heading detection when font sizes are unavailable.

    Used by the pypdf fallback path: a short standalone line without sentence
    punctuation followed by a noticeably longer paragraph is treated as a
    level-1 heading. Numbered headings are handled separately by
    :func:`mark_headings`.
    """
    lines = [line.strip() for line in text.split("\n")]
    headings: dict[str, int] = {}
    for index, line in enumerate(lines):
        if not (2 <= len(line) <= 30):
            continue
        if line.endswith(tuple(_SENTENCE_END) + ("，", ",", "、", "：", ":", "；", ";")):
            continue
        if _LIST_START_RE.match(line) or _HEADING_RE.match(line):
            continue
        if line.count(" ") > 6 or "\t" in line:
            continue
        next_line = next((later for later in lines[index + 1 :] if later), "")
        if not next_line or len(next_line) <= len(line) + 4:
            continue
        headings[heading_key(line)] = 1
    return headings


def mark_headings(text: str, headings: dict[str, int] | None = None) -> str:
    """Prefix heading lines with ``#`` so the chunker can use them as boundaries.

    Two sources: font-size detection done by the PDF parser (``headings`` maps a
    normalized line to a level) and explicit numbering like ``一、`` / ``1.2``.
    """
    out: list[str] = []
    fence_marker = ""
    for line in text.split("\n"):
        stripped = line.strip()
        if fence_marker:
            out.append(line)
            if stripped.startswith(fence_marker):
                fence_marker = ""
            continue
        if _FENCE_LINE_RE.match(stripped):
            out.append(line)
            fence_marker = _FENCE_LINE_RE.match(stripped).group(1)
            continue
        if not stripped:
            out.append("")
            continue
        if stripped.startswith("#"):
            out.append(line)
            continue

        level = _numbered_heading_level(stripped)
        if not level and headings:
            level = headings.get(heading_key(_plain_line(stripped)), 0)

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


# --------------------------------------------------------------------------- #
# OCR reflow
# --------------------------------------------------------------------------- #
# OCR engines return one box per *visual* line, not per paragraph, so a wrapped
# sentence arrives as several short lines.  Without reflow the chunker treats
# every visual line as a hard break and retrieval units start mid-sentence.
_OCR_BULLET_RE = re.compile(
    r"^(?:[•·●○▪◦◆◇■□▶►※]|[-–—*]\s+|\d{1,2}[.)、]\s*|[（(]\d{1,2}[）)]\s*|[①-⑳])"
)
_OCR_HEADING_MAX_LEN = 32
_OCR_SENTENCE_TAIL = tuple(_SENTENCE_END) + ("，", ",", "、", "：", ":")
_TRAILING_BADGE_RE = re.compile(
    r"[。！？；;!?][”’\"'」』）)]?\s*"
    r"(?P<badge>"
    r"(?:[A-Za-z0-9-]+\.)+[A-Za-z]{1,4}\.{0,3}"
    r"|[A-Za-z][A-Za-z0-9._-]{0,23}"
    r")\s*$"
)


def _strip_trailing_badge(text: str) -> str:
    """Remove a source badge glued to the end of a line by OCR.

    Some renderers draw citation labels (``arXiv``, ``PaddleOCR``,
    ``rapidai.gi...``) inside the same detected text box as the body line.  A
    short latin label right after sentence punctuation on a mostly-Chinese line
    is such a badge, not prose, so it is dropped.  Domains (``foo.bar``) are
    unambiguous enough to drop in any language.
    """
    match = _TRAILING_BADGE_RE.search(text)
    if not match:
        return text
    badge = match.group("badge")
    if "." not in badge:
        prefix = text[: match.start("badge")]
        cjk_chars = sum(len(run) for run in CJK_RE.findall(prefix))
        if cjk_chars < 2:
            return text
    return text[: match.start("badge")].rstrip()


def _is_ocr_badge(
    text: str,
    box: tuple[float, float, float, float] | None,
    median_height: float,
    left_margin: float | None,
) -> bool:
    """Detect a small, right-aligned source label returned as its own box."""
    if box is None or not median_height or left_margin is None:
        return False
    stripped = text.strip()
    if not stripped or len(stripped) > 24 or not stripped.isascii():
        return False
    if not any(char.isalnum() for char in stripped):
        return False
    height = box[3] - box[1]
    if height > median_height * 1.1:
        return False
    return box[0] > left_margin + max(median_height * 4.0, 120.0)


def _ocr_heading(
    text: str,
    height: float,
    median_height: float,
    next_text: str,
    *,
    x0: float | None = None,
    left_margin: float | None = None,
) -> bool:
    """Guess whether an OCR line is a heading.

    Size is the strongest signal, but many screenshots use bold text at the same
    height.  In that case a short line without sentence punctuation followed by
    a clearly longer line is treated as a heading.  Small right-aligned labels
    (citations, source badges) are rejected: they are shorter than body text and
    do not start at the left margin.
    """
    stripped = text.strip()
    if not stripped or len(stripped) > _OCR_HEADING_MAX_LEN:
        return False
    if stripped.endswith(_OCR_SENTENCE_TAIL):
        return False
    if _OCR_BULLET_RE.match(stripped):
        return False
    if median_height:
        if height < median_height * 0.9:
            return False
        if x0 is not None and left_margin is not None:
            if x0 > left_margin + max(median_height * 2.5, 40.0):
                return False
        if height >= median_height * 1.12:
            return True
    return (
        len(stripped) <= 24
        and bool(next_text)
        and len(next_text.strip()) > len(stripped) + 6
    )


def _ocr_box(box) -> tuple[float, float, float, float] | None:
    if box is None:
        return None
    try:
        first = float(box[0])
    except (TypeError, ValueError, IndexError):
        try:
            points = [(float(point[0]), float(point[1])) for point in box]
        except (TypeError, ValueError, IndexError):
            return None
        if not points:
            return None
        xs = [point[0] for point in points]
        ys = [point[1] for point in points]
        return (min(xs), min(ys), max(xs), max(ys))
    try:
        if len(box) != 4:
            return None
        x0, y0, x1, y1 = (float(value) for value in box)
    except (TypeError, ValueError, IndexError):
        return None
    return (min(x0, x1), min(y0, y1), max(x0, x1), max(y0, y1))


def reflow_ocr_lines(
    lines: list[tuple[str, tuple[float, float, float, float] | None]],
) -> str:
    """Turn OCR line boxes into paragraphs, marking headings with ``#``.

    ``lines`` is ``[(text, (x0, y0, x1, y1) | None), ...]``.  Boxes are used for
    reading order, paragraph gaps and heading size; engines that only return
    text still get sentence/heading heuristics through :func:`reflow_ocr_text`.
    """
    items: list[tuple[str, tuple[float, float, float, float] | None]] = []
    for text, box in lines:
        cleaned = _strip_trailing_badge(clean_text(str(text)).strip())
        if not cleaned:
            items.append(("", None))
            continue
        items.append((cleaned, _ocr_box(box)))

    if not items:
        return ""

    boxes = [box for text, box in items if text and box is not None]
    median_height = (
        statistics.median([box[3] - box[1] for box in boxes]) if boxes else 0.0
    )
    left_margin = min(box[0] for box in boxes) if boxes else None
    if boxes:
        if all(text and box is not None for text, box in items):
            items.sort(key=lambda item: (round(item[1][1], 1), item[1][0]))
        items = [
            (text, box)
            for text, box in items
            if not (text and _is_ocr_badge(text, box, median_height, left_margin))
        ]

    paragraphs: list[str] = []
    current = ""
    previous_box: tuple[float, float, float, float] | None = None
    previous_blank = True

    for index, (text, box) in enumerate(items):
        if not text:
            if current:
                paragraphs.append(current)
                current = ""
            previous_box = None
            previous_blank = True
            continue

        next_text = next(
            (later for later, _ in items[index + 1 :] if later), ""
        )
        height = box[3] - box[1] if box is not None else 0.0
        heading = _ocr_heading(
            text,
            height,
            median_height,
            next_text,
            x0=box[0] if box is not None else None,
            left_margin=left_margin,
        )
        bullet = bool(_OCR_BULLET_RE.match(text))
        gap = False
        if box is not None and previous_box is not None and median_height:
            gap = (box[1] - previous_box[3]) > median_height * 0.7

        if heading:
            if current:
                paragraphs.append(current)
                current = ""
            paragraphs.append("# " + text)
        elif not current or bullet or gap or previous_blank:
            if current:
                paragraphs.append(current)
            current = text
        else:
            current = _strip_trailing_badge(join_wrapped(current, text))

        previous_box = box
        previous_blank = False

    if current:
        paragraphs.append(current)
    return "\n".join(paragraphs)


def reflow_ocr_text(text: str) -> str:
    """Reflow OCR output that has no bounding boxes (for example Tesseract)."""
    lines = [(line.strip(), None) for line in clean_text(text).split("\n")]
    return reflow_ocr_lines(lines)

