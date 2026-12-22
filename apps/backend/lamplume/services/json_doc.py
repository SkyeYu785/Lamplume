"""JSON / JSONL / Jupyter notebook parsing.

Personal knowledge bases often contain exported data, API dumps and notebooks.
A list of flat objects becomes a real table (so each row is a retrievable,
self-describing chunk); nested JSON is flattened into ``path: value`` lines.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from .document import ParsedDocument, Section, Table
from .markdown_doc import parse_markdown_text
from .parser_core import ParseError, read_text
from .text import normalize

_MAX_BYTES = 20 * 1024 * 1024
_MAX_LINES = 5000
_MAX_DEPTH = 6
_MAX_COLUMNS = 60
_MAX_CELL = 300


def _scalar(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (dict, list)):
        try:
            text = json.dumps(value, ensure_ascii=False, separators=(",", ":"))
        except (TypeError, ValueError):
            text = str(value)
        return text[:_MAX_CELL] + ("…" if len(text) > _MAX_CELL else "")
    return str(value)


def _line(prefix: str, value: str) -> str:
    return f"{prefix}: {value}" if prefix else value


def _flatten(value: Any, prefix: str, out: list[str], depth: int = 0) -> None:
    if len(out) >= _MAX_LINES:
        return
    if depth > _MAX_DEPTH:
        out.append(_line(prefix, _scalar(value)))
        return
    if isinstance(value, dict):
        if not value:
            out.append(_line(prefix, "{}"))
            return
        for key, item in value.items():
            path = f"{prefix}.{key}" if prefix else str(key)
            _flatten(item, path, out, depth + 1)
        return
    if isinstance(value, list):
        if not value:
            out.append(_line(prefix, "[]"))
            return
        for index, item in enumerate(value):
            path = f"{prefix}[{index}]" if prefix else f"[{index}]"
            _flatten(item, path, out, depth + 1)
        return
    out.append(_line(prefix, _scalar(value)))


def _table_from_records(records: list[Any], title: str) -> Table | None:
    if not records or not all(isinstance(item, dict) for item in records):
        return None
    columns: list[str] = []
    for record in records:
        for key in record:
            if key not in columns:
                columns.append(str(key))
            if len(columns) >= _MAX_COLUMNS:
                break
        if len(columns) >= _MAX_COLUMNS:
            break
    if not columns:
        return None
    rows: list[list[str]] = []
    for record in records[:_MAX_LINES]:
        rows.append([_scalar(record.get(column)) for column in columns])
    return Table(headers=columns, rows=rows, title=title)


def _sections_from_value(value: Any, title: str) -> list[Section]:
    table = _table_from_records(value, title) if isinstance(value, list) else None
    if table is not None and table.rows:
        return [Section(table=table)]

    lines: list[str] = []
    _flatten(value, "", lines)
    text = normalize("\n".join(line for line in lines if line))
    if not text:
        raise ParseError("JSON 中没有可提取的内容")
    return [Section(text=text)]


def parse_json(path: Path) -> ParsedDocument:
    if path.stat().st_size > _MAX_BYTES:
        raise ParseError("JSON 文件超过 20MB，请拆分后再上传")
    try:
        value = json.loads(read_text(path))
    except json.JSONDecodeError as exc:
        raise ParseError(f"JSON 格式错误：第 {exc.lineno} 行第 {exc.colno} 列") from exc
    sections = _sections_from_value(value, path.stem)
    return ParsedDocument(sections=sections, meta={"engine": "json"})


def parse_jsonl(path: Path) -> ParsedDocument:
    if path.stat().st_size > _MAX_BYTES:
        raise ParseError("JSONL 文件超过 20MB，请拆分后再上传")
    records: list[Any] = []
    errors: list[str] = []
    for number, line in enumerate(read_text(path).splitlines(), start=1):
        stripped = line.strip()
        if not stripped:
            continue
        try:
            records.append(json.loads(stripped))
        except json.JSONDecodeError:
            errors.append(str(number))
        if len(records) >= _MAX_LINES:
            break
    if not records:
        detail = f"（第 {errors[0]} 行无法解析）" if errors else ""
        raise ParseError(f"JSONL 中没有可读取的记录{detail}")

    sections = _sections_from_value(records, path.stem)
    return ParsedDocument(
        sections=sections,
        meta={"engine": "jsonl", "records": len(records), "bad_lines": len(errors)},
    )


def _cell_source(cell: dict[str, Any]) -> str:
    source = cell.get("source") or ""
    if isinstance(source, list):
        return "".join(str(part) for part in source)
    return str(source)


def _cell_outputs(cell: dict[str, Any]) -> list[str]:
    texts: list[str] = []
    for output in cell.get("outputs") or []:
        if not isinstance(output, dict):
            continue
        data = output.get("data") or {}
        if isinstance(data, dict):
            for key in ("text/plain", "text/markdown"):
                value = data.get(key)
                if isinstance(value, list):
                    value = "".join(str(part) for part in value)
                if isinstance(value, str) and value.strip():
                    texts.append(normalize(value).strip()[:_MAX_CELL])
                    break
        text = output.get("text")
        if isinstance(text, list):
            text = "".join(str(part) for part in text)
        if isinstance(text, str) and text.strip():
            texts.append(normalize(text).strip()[:_MAX_CELL])
    return texts[:10]


def parse_ipynb(path: Path) -> ParsedDocument:
    if path.stat().st_size > _MAX_BYTES:
        raise ParseError("Notebook 文件超过 20MB，请拆分后再上传")
    try:
        notebook = json.loads(read_text(path))
    except json.JSONDecodeError as exc:
        raise ParseError(f"Notebook 格式错误：第 {exc.lineno} 行第 {exc.colno} 列") from exc
    if not isinstance(notebook, dict) or not isinstance(notebook.get("cells"), list):
        raise ParseError("不是有效的 Jupyter Notebook")

    sections: list[Section] = []
    for cell in notebook["cells"]:
        if not isinstance(cell, dict):
            continue
        source = _cell_source(cell).strip()
        if not source:
            continue
        cell_type = str(cell.get("cell_type") or "")
        if cell_type == "markdown":
            try:
                sections.extend(parse_markdown_text(source, stem=path.stem).sections)
            except ParseError:
                sections.append(Section(text=source))
        elif cell_type == "code":
            language = "python"
            sections.append(Section(text=f"```{language}\n{source}\n```"))
            outputs = _cell_outputs(cell)
            if outputs:
                sections.append(Section(text="输出：\n" + "\n".join(outputs)))
        elif cell_type == "raw":
            sections.append(Section(text=source))

    if not sections:
        raise ParseError("Notebook 中没有可提取的文本")
    title = ""
    for section in sections:
        if section.text.startswith("# "):
            title = section.text[2:].strip()
            break
    return ParsedDocument(
        sections=sections,
        meta={"engine": "ipynb", "cells": len(notebook["cells"]), "title": title or path.stem},
    )
