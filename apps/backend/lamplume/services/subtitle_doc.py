"""Subtitle / transcript parsing (SRT and WebVTT).

Timestamps and cue numbers are noise for retrieval, so they are dropped from
the chunk text; the spoken text is kept in order.  HTML-ish cue tags
(``<i>``, ``<font>``) and ASS override blocks (``{\\an8}``) are removed.

Each cue's time range is kept in ``Section.meta["timeline"]`` together with its
character offsets in the section text, so the chunker can attach
``start_time`` / ``end_time`` to every chunk that covers those cues.
"""

from __future__ import annotations

import re
from pathlib import Path

from .document import ParsedDocument, Section
from .parser_core import ParseError, read_text
from .text import normalize

_TIME = re.compile(
    r"^\s*((?:\d{1,2}:)?\d{1,2}:\d{2}[,.]\d{1,3})\s*-->\s*((?:\d{1,2}:)?\d{1,2}:\d{2}[,.]\d{1,3})"
)
_TAG = re.compile(r"<[^>]+>|\{\\[^}]*\}")


def _clean_cue(text: str) -> str:
    text = _TAG.sub("", text)
    text = text.replace("&nbsp;", " ").replace("&amp;", "&").replace("&lt;", "<").replace("&gt;", ">")
    return normalize(text).strip()


def _parse_time(raw: str) -> float:
    normalized = raw.strip().replace(",", ".")
    parts = normalized.split(":")
    try:
        if len(parts) == 3:
            hours, minutes, seconds = parts
        else:
            hours, (minutes, seconds) = "0", parts
        return int(hours) * 3600 + int(minutes) * 60 + float(seconds)
    except (TypeError, ValueError):
        return 0.0


def _format_time(seconds: float) -> str:
    milliseconds = max(0, int(round(seconds * 1000)))
    hours, remainder = divmod(milliseconds, 3_600_000)
    minutes, remainder = divmod(remainder, 60_000)
    secs, millis = divmod(remainder, 1000)
    return f"{hours:02d}:{minutes:02d}:{secs:02d}.{millis:03d}"


def _blocks(text: str) -> list[list[str]]:
    blocks: list[list[str]] = []
    current: list[str] = []
    for line in normalize(text).split("\n"):
        if line.strip():
            current.append(line)
        elif current:
            blocks.append(current)
            current = []
    if current:
        blocks.append(current)
    return blocks


def _cues(blocks: list[list[str]], vtt: bool) -> list[tuple[str, float, float]]:
    cues: list[tuple[str, float, float]] = []
    for block in blocks:
        lines = list(block)
        if not lines:
            continue
        if vtt and lines[0].strip().upper().startswith("WEBVTT"):
            lines = lines[1:]
        if not lines:
            continue
        match = _TIME.match(lines[0])
        if not match:
            if len(lines) > 1:
                match = _TIME.match(lines[1])
                if match:
                    lines = lines[1:]  # optional cue identifier
            elif vtt:
                continue
        if match:
            start, end = _parse_time(match.group(1)), _parse_time(match.group(2))
            lines = lines[1:]
        else:
            start, end = 0.0, 0.0
        text = _clean_cue("\n".join(lines))
        if text:
            cues.append((text, start, end))
    return cues


def parse_subtitle(path: Path, engine: str = "") -> ParsedDocument:
    text = read_text(path)
    vtt = engine == "vtt" or text.lstrip().upper().startswith("WEBVTT")
    cues = _cues(_blocks(text), vtt)
    if not cues:
        # Not a cue-structured file: keep it as plain transcript text.
        body = normalize(text)
        if not body:
            raise ParseError("字幕文件中没有可提取的文本")
        cues = [(body, 0.0, 0.0)]

    pieces: list[str] = []
    timeline: list[dict[str, object]] = []
    cursor = 0
    for cue_text, start, end in cues:
        if pieces:
            cursor += 1  # newline separator
        timeline.append(
            {
                "start": cursor,
                "end": cursor + len(cue_text),
                "start_time": _format_time(start),
                "end_time": _format_time(end),
                "start_seconds": round(start, 3),
                "end_seconds": round(end, 3),
            }
        )
        pieces.append(cue_text)
        cursor += len(cue_text)
    body = "\n".join(pieces)
    has_timing = any(
        item["start_time"] != "00:00:00.000" or item["end_time"] != "00:00:00.000"
        for item in timeline
    )
    meta = {"kind": "subtitle", "timeline": timeline} if has_timing else {"kind": "subtitle"}
    return ParsedDocument(
        sections=[Section(text=body, meta=meta)],
        meta={
            "engine": "vtt" if vtt else "srt",
            "cues": len(cues),
            "start_time": timeline[0]["start_time"] if has_timing else None,
            "end_time": timeline[-1]["end_time"] if has_timing else None,
        },
    )
