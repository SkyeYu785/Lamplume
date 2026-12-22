"""Subtitle / transcript parsing (SRT and WebVTT).

Timestamps and cue numbers are noise for retrieval, so they are dropped; the
spoken text is kept in order.  HTML-ish cue tags (``<i>``, ``<font>``) and ASS
override blocks (``{\\an8}``) are removed.
"""

from __future__ import annotations

import re
from pathlib import Path

from .document import ParsedDocument, Section
from .parser_core import ParseError, read_text
from .text import normalize

_TIME = re.compile(
    r"^\s*(?:\d{1,2}:)?\d{1,2}:\d{2}[,.]\d{1,3}\s*-->\s*(?:\d{1,2}:)?\d{1,2}:\d{2}[,.]\d{1,3}"
)
_TAG = re.compile(r"<[^>]+>|\{\\[^}]*\}")


def _clean_cue(text: str) -> str:
    text = _TAG.sub("", text)
    text = text.replace("&nbsp;", " ").replace("&amp;", "&").replace("&lt;", "<").replace("&gt;", ">")
    return normalize(text).strip()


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


def _cues(blocks: list[list[str]], vtt: bool) -> list[str]:
    cues: list[str] = []
    for block in blocks:
        lines = list(block)
        if not lines:
            continue
        if vtt and lines[0].strip().upper().startswith("WEBVTT"):
            lines = lines[1:]
        if not lines:
            continue
        if not _TIME.match(lines[0]):
            if len(lines) > 1 and _TIME.match(lines[1]):
                lines = lines[1:]  # optional cue identifier
            elif vtt:
                continue
        if _TIME.match(lines[0]):
            lines = lines[1:]
        text = _clean_cue("\n".join(lines))
        if text:
            cues.append(text)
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
        cues = [body]
    body = "\n".join(cues)
    return ParsedDocument(
        sections=[Section(text=body)],
        meta={"engine": "vtt" if vtt else "srt", "cues": len(cues)},
    )
