"""Unified document model shared by parsers, chunking and quality checks.

Parsers still produce :class:`Section` objects (a flat, order-preserving view),
but every parsed document is also available as a list of typed
:class:`Block` objects grouped into :class:`Page` objects. Downstream code can
use sections for chunking and blocks for structure, citations and quality
reporting.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

_HEADING_RE = re.compile(r"^(#{1,6})\s+(.+?)\s*$")


@dataclass
class Table:
    headers: list[str]
    rows: list[list[str]]
    title: str = ""

    def header_line(self) -> str:
        return " | ".join(header for header in self.headers if header)


@dataclass
class Section:
    text: str = ""
    page: int | None = None
    table: Table | None = None
    bbox: tuple[float, float, float, float] | None = None
    meta: dict[str, Any] = field(default_factory=dict)


@dataclass
class Block:
    type: str  # heading | paragraph | list | table | note | meta
    text: str = ""
    page: int | None = None
    level: int = 0
    bbox: tuple[float, float, float, float] | None = None
    table: Table | None = None
    meta: dict[str, Any] = field(default_factory=dict)


@dataclass
class Page:
    number: int | None
    blocks: list[Block] = field(default_factory=list)


def _flush(buffer: list[str], page: int | None, bbox, blocks: list[Block]) -> None:
    text = "\n".join(buffer).strip()
    if text:
        blocks.append(Block(type="paragraph", text=text, page=page, bbox=bbox))
    buffer.clear()


def blocks_from_sections(sections: list[Section]) -> list[Block]:
    """Derive typed blocks from the flat section stream."""
    blocks: list[Block] = []

    for section in sections:
        if section.table is not None:
            blocks.append(
                Block(
                    type="table",
                    page=section.page,
                    bbox=section.bbox,
                    table=section.table,
                    meta={"title": section.table.title},
                )
            )
            continue

        buffer: list[str] = []
        for line in section.text.split("\n"):
            match = _HEADING_RE.match(line.strip())
            if match:
                _flush(buffer, section.page, section.bbox, blocks)
                blocks.append(
                    Block(
                        type="heading",
                        text=match.group(2).strip(),
                        page=section.page,
                        level=len(match.group(1)),
                        bbox=section.bbox,
                    )
                )
                continue
            if not line.strip():
                _flush(buffer, section.page, section.bbox, blocks)
                continue
            buffer.append(line.rstrip())
        _flush(buffer, section.page, section.bbox, blocks)

    return blocks


@dataclass
class ParsedDocument:
    sections: list[Section]
    meta: dict[str, Any] = field(default_factory=dict)
    blocks: list[Block] = field(default_factory=list)

    def __post_init__(self) -> None:
        if not self.blocks and self.sections:
            self.blocks = blocks_from_sections(self.sections)

    def to_pages(self) -> list[Page]:
        grouped: dict[int | None, list[Block]] = {}
        for block in self.blocks:
            grouped.setdefault(block.page, []).append(block)
        return [Page(number=number, blocks=items) for number, items in grouped.items()]
