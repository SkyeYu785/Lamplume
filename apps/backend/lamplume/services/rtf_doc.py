"""Minimal RTF text extraction (no external dependency).

RTF is a plain-text control language.  We keep visible text, honour paragraph
and line breaks, decode ``\\uN`` unicode escapes and code-page ``\\'hh`` bytes,
and drop formatting destinations such as font tables, stylesheets and images.
"""

from __future__ import annotations

import re
from pathlib import Path

from .document import ParsedDocument, Section
from .parser_core import ParseError
from .text import normalize

_SKIP_DESTINATIONS = {
    "fonttbl",
    "colortbl",
    "stylesheet",
    "info",
    "pict",
    "object",
    "header",
    "headerl",
    "headerr",
    "footer",
    "footerl",
    "footerr",
    "fldinst",
    "listtable",
    "listoverridetable",
    "rsidtbl",
    "generator",
    "themedata",
    "colorschememapping",
    "datastore",
    "latentstyles",
    "xmlnstbl",
    "mmathpr",
    "filetbl",
    "revtbl",
    "pn",
    "pntext",
}
_SYMBOLS = {
    "emdash": "—",
    "endash": "–",
    "bullet": "•",
    "lquote": "‘",
    "rquote": "’",
    "ldblquote": "“",
    "rdblquote": "”",
    "emspace": " ",
    "enspace": " ",
    "qmspace": " ",
}
_CODEPAGE = re.compile(r"\\ansicpg(\d+)")


def _codec_for(codepage: int) -> str:
    if codepage in {936, 54936}:
        return "gb18030"
    if codepage == 950:
        return "big5"
    if codepage == 65001:
        return "utf-8"
    if codepage == 1200:
        return "utf-16-le"
    return f"cp{codepage}"


def _decode_hex_run(raw: str, start: int, codec: str) -> tuple[str, int]:
    """Decode consecutive ``\\'hh`` escapes starting at ``start``."""
    data = bytearray()
    index = start
    while index + 3 < len(raw) and raw[index] == "\\" and raw[index + 1] == "'":
        try:
            data.append(int(raw[index + 2 : index + 4], 16))
        except ValueError:
            break
        index += 4
    if not data:
        return "", start
    try:
        return data.decode(codec, errors="replace"), index
    except LookupError:
        return data.decode("latin-1", errors="replace"), index


def rtf_to_text(raw: str) -> str:
    codepage = 1252
    match = _CODEPAGE.search(raw)
    if match:
        codepage = int(match.group(1))
    codec = _codec_for(codepage)

    out: list[str] = []
    skip_stack: list[bool] = [False]
    skip = False
    star_next = False
    uc_skip = 1
    fallback_remaining = 0
    pending_high: int | None = None
    index = 0
    length = len(raw)

    def append(text: str) -> None:
        if text and not skip:
            out.append(text)

    while index < length:
        char = raw[index]

        if char == "{":
            skip_stack.append(skip)
            index += 1
            continue
        if char == "}":
            if len(skip_stack) > 1:
                skip = skip_stack.pop()
            index += 1
            continue

        if char != "\\":
            if fallback_remaining > 0:
                fallback_remaining -= 1
                index += 1
                continue
            if char not in "\r\n":
                append(char)
            index += 1
            continue

        index += 1
        if index >= length:
            break
        control = raw[index]

        if control in "\\{}":
            append(control)
            index += 1
            continue
        if control == "'":
            text, index = _decode_hex_run(raw, index - 1, codec)
            if fallback_remaining > 0:
                fallback_remaining -= 1
            else:
                append(text)
            continue
        if control == "*":
            star_next = True
            index += 1
            continue
        if control in "~-_":
            if control == "~":
                append(" ")
            elif control == "_":
                append("-")
            index += 1
            continue
        if control == ":":
            index += 1
            continue
        if not control.isalpha():
            index += 1
            continue

        start = index
        while index < length and raw[index].isalpha():
            index += 1
        word = raw[start:index].lower()

        parameter: int | None = None
        sign = 1
        if index < length and raw[index] == "-":
            sign = -1
            index += 1
        digits_start = index
        while index < length and raw[index].isdigit():
            index += 1
        if index > digits_start:
            parameter = sign * int(raw[digits_start:index])
        if index < length and raw[index] == " ":
            index += 1

        if star_next:
            star_next = False
            if word in _SKIP_DESTINATIONS or word not in {"shppict"}:
                skip = True
            continue

        if word == "ansicpg" and parameter is not None:
            codec = _codec_for(parameter)
            continue
        if word in _SKIP_DESTINATIONS:
            skip = True
            continue
        if word == "uc" and parameter is not None:
            uc_skip = max(0, min(parameter, 4))
            continue
        if word == "u" and parameter is not None:
            value = parameter + 65536 if parameter < 0 else parameter
            if 0xD800 <= value <= 0xDBFF:
                pending_high = value
            elif 0xDC00 <= value <= 0xDFFF and pending_high is not None:
                combined = 0x10000 + ((pending_high - 0xD800) << 10) + (value - 0xDC00)
                append(chr(combined))
                pending_high = None
            else:
                pending_high = None
                append(chr(value))
            fallback_remaining = uc_skip
            continue
        if word in {"par", "sect", "page"}:
            append("\n\n")
            continue
        if word in {"line"}:
            append("\n")
            continue
        if word in {"tab", "cell"}:
            append("\t" if word == "tab" else " ")
            continue
        if word in _SYMBOLS:
            append(_SYMBOLS[word])
            continue
        if word == "chdate" or word == "chtime":
            continue
        if word == "bin" and parameter is not None:
            index += max(0, parameter)
            continue
        # Unknown control words are formatting only.
        fallback_remaining = 0

    text = normalize("".join(out))
    text = re.sub(r"[ \t]+\n", "\n", text)
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip()


def parse_rtf(path: Path) -> ParsedDocument:
    raw = path.read_bytes().decode("latin-1", errors="ignore")
    text = rtf_to_text(raw)
    if not text:
        raise ParseError("RTF 中没有可提取的文本")
    return ParsedDocument(sections=[Section(text=text)], meta={"engine": "rtf"})
