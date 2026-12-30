"""Parser registry, format sniffing and shared parsing helpers.

Parsers are pluggable: a :class:`ParserSpec` is registered for one or more
extensions and becomes available to :func:`parse_file` and the upload
validator automatically.  Format detection prefers the real file content over
the filename suffix, so a PDF renamed to ``.txt`` (or a file without an
extension) still lands in the right parser.
"""

from __future__ import annotations

import io
import json
import re
import zipfile
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

from .document import ParsedDocument, Table
from .text import normalize


# Bump whenever parsing behaviour changes so stored documents can be flagged
# as outdated and re-parsed after an upgrade.
PARSER_VERSION = "2026.12.30"

# Safety ceiling for very large spreadsheets. Hitting it is always reported in
# the parse quality report so data is never dropped silently.
MAX_TABLE_ROWS = 200_000


class ParseError(Exception):
    """Raised when a file cannot be turned into text."""


@dataclass(frozen=True)
class ParserSpec:
    name: str
    extensions: tuple[str, ...]
    parse: Callable[[Path], ParsedDocument]
    description: str = ""
    sniff: Callable[[bytes], bool] | None = None


_REGISTRY: list[ParserSpec] = []
_EXT_TO_SPEC: dict[str, ParserSpec] = {}


def register_parser(spec: ParserSpec) -> ParserSpec:
    """Register a parser. Later registrations win for overlapping extensions."""
    _REGISTRY.insert(0, spec)
    _EXT_TO_SPEC.update({extension: spec for extension in spec.extensions})
    return spec


def parser_specs() -> list[ParserSpec]:
    """Registered parsers in registration order."""
    return list(reversed(_REGISTRY))


def parser_for_extension(ext: str) -> ParserSpec | None:
    return _EXT_TO_SPEC.get((ext or "").lower())


def supported_extensions() -> frozenset[str]:
    return frozenset(_EXT_TO_SPEC)


def format_catalog() -> list[dict[str, object]]:
    """Human-readable format list for the health endpoint and the web UI."""
    return [
        {
            "name": spec.name,
            "extensions": list(spec.extensions),
            "description": spec.description or spec.name,
        }
        for spec in parser_specs()
    ]


# --------------------------------------------------------------------------- #
# format sniffing
# --------------------------------------------------------------------------- #
_ZIP_EXTENSIONS = {
    "application/epub+zip": ".epub",
    "application/vnd.oasis.opendocument.text": ".odt",
    "application/vnd.oasis.opendocument.text-template": ".odt",
    "application/vnd.oasis.opendocument.spreadsheet": ".ods",
    "application/vnd.oasis.opendocument.spreadsheet-template": ".ods",
    "application/vnd.oasis.opendocument.presentation": ".odp",
    "application/vnd.oasis.opendocument.presentation-template": ".odp",
}

_EMAIL_HEADERS = re.compile(
    rb"^(Return-Path|Received|MIME-Version|From|To|Subject|Date|Content-Type):",
    re.IGNORECASE | re.MULTILINE,
)
_SUBTITLE_TIME = re.compile(
    rb"^\s*(?:\d+\s*\n)?\s*\d{1,2}:\d{2}:\d{2}[,.]\d{1,3}\s*-->\s*\d{1,2}:\d{2}:\d{2}",
    re.MULTILINE,
)


def _zip_format(names: list[str], mimetype: bytes = b"") -> str:
    media = mimetype.decode("ascii", errors="ignore").strip().lower()
    if media in _ZIP_EXTENSIONS:
        return _ZIP_EXTENSIONS[media]

    if any(name.startswith("word/") for name in names):
        return ".docx"
    if any(name.startswith("xl/") for name in names):
        return ".xlsx"
    if any(name.startswith("ppt/") for name in names):
        return ".pptx"
    if "META-INF/container.xml" in names and any(name.endswith(".opf") for name in names):
        return ".epub"
    return ""


def _zip_from_bytes(data: bytes) -> tuple[list[str], bytes]:
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            names = archive.namelist()
            try:
                mimetype = archive.read("mimetype")
            except KeyError:
                mimetype = b""
    except (zipfile.BadZipFile, OSError):
        return [], b""
    return names, mimetype


def _zip_from_path(path: Path) -> tuple[list[str], bytes]:
    try:
        with zipfile.ZipFile(path) as archive:
            names = archive.namelist()
            try:
                mimetype = archive.read("mimetype")
            except KeyError:
                mimetype = b""
    except (zipfile.BadZipFile, OSError):
        return [], b""
    return names, mimetype


def _looks_like_html(head: bytes) -> bool:
    stripped = head.lstrip().lower()
    return stripped.startswith((b"<!doctype html", b"<html", b"<head", b"<body"))


def _image_extension(head: bytes) -> str:
    if head.startswith(b"\x89PNG\r\n\x1a\n"):
        return ".png"
    if head.startswith(b"\xff\xd8\xff"):
        return ".jpg"
    if head.startswith((b"GIF87a", b"GIF89a")):
        return ".gif"
    if head.startswith(b"BM"):
        return ".bmp"
    if head.startswith((b"II*\x00", b"MM\x00*")):
        return ".tif"
    if head.startswith(b"RIFF") and head[8:12] == b"WEBP":
        return ".webp"
    if len(head) >= 12 and head[4:8] == b"ftyp":
        brand = head[8:12].lower()
        if brand in {b"heic", b"heix", b"hevc", b"hevx", b"mif1", b"msf1"}:
            return ".heic"
        if brand in {b"avif", b"avis"}:
            return ".avif"
    return ""


def _looks_like_svg(head: bytes) -> bool:
    sample = head.lstrip().lower()
    return sample.startswith((b"<svg", b"<?xml")) and b"<svg" in sample[:4096]


def _looks_like_email(head: bytes) -> bool:
    matches = {match.group(1).lower() for match in _EMAIL_HEADERS.finditer(head[:8192])}
    if matches & {"mime-version", "received", "return-path"}:
        return True
    return {"from", "to", "subject"} <= matches


def _looks_like_subtitle(head: bytes) -> str:
    stripped = head.lstrip()
    if stripped.upper().startswith(b"WEBVTT"):
        return ".vtt"
    if _SUBTITLE_TIME.search(head[:8192]):
        return ".srt"
    return ""


def _sniff_json(head: bytes) -> str:
    stripped = head.lstrip()
    if not stripped.startswith((b"{", b"[")):
        return ""
    sample = stripped[:65536]
    # Notebooks are JSON, but deserve their own parser.
    if b'"nbformat"' in sample and b'"cells"' in sample:
        return ".ipynb"
    try:
        json.loads(sample.decode("utf-8", errors="ignore"))
    except (ValueError, UnicodeError):
        # A truncated sample of a big JSON file is still useful to identify it.
        if b'"nbformat"' in sample:
            return ".ipynb"
        lines = [line for line in sample.decode("utf-8", errors="ignore").splitlines() if line.strip()]
        if len(lines) >= 2:
            try:
                for line in lines[:5]:
                    json.loads(line)
                return ".jsonl"
            except ValueError:
                pass
        if stripped.startswith(b"{") and re.search(rb'"[\w .-]+"\s*:', sample):
            return ".json"
        if stripped.startswith(b"[") and re.search(rb'"[\w .-]+"\s*:', sample):
            return ".json"
        return ""
    return ".json"


_GENERIC_TEXT_SUFFIXES = {"", ".txt", ".log", ".text", ".bin", ".dat", ".tmp"}


def _sniff_text_spec(head: bytes, suffix: str) -> str:
    for spec in parser_specs():
        if spec.sniff is not None and spec.sniff(head):
            return spec.extensions[0]
    subtitle = _looks_like_subtitle(head)
    if subtitle:
        return subtitle
    if _looks_like_svg(head):
        return ".svg"
    if _looks_like_html(head):
        return ".html"
    if _looks_like_email(head):
        return ".eml"
    if suffix != ".jsonl":
        detected = _sniff_json(head)
        if detected:
            return detected
    return suffix


def sniff_extension(data: bytes, suffix: str = "") -> str:
    """Return the extension of ``data``, preferring content over ``suffix``."""
    suffix = (suffix or "").lower()
    head = data[:8192]
    stripped = head.lstrip()

    if stripped.startswith(b"%PDF"):
        return ".pdf"
    if stripped.startswith(b"{\\rtf"):
        return ".rtf"
    image = _image_extension(head)
    if image:
        return image
    if head.startswith(b"PK\x03\x04"):
        names, mimetype = _zip_from_bytes(data)
        detected = _zip_format(names, mimetype)
        if detected:
            return detected
        return suffix

    if suffix == ".eml":
        return ".eml"

    # Generic text suffixes do not carry structure, so sniff HTML / email /
    # subtitles / JSON even when the file is named .txt or .log.
    if suffix in _GENERIC_TEXT_SUFFIXES:
        return _sniff_text_spec(head, suffix)
    if suffix in _EXT_TO_SPEC:
        return suffix
    return _sniff_text_spec(head, suffix)


def detect_extension(path: Path) -> str:
    """Sniff the real format from file content, falling back to the suffix."""
    path = Path(path)
    suffix = path.suffix.lower()
    try:
        with path.open("rb") as handle:
            head = handle.read(8192)
    except OSError:
        return suffix

    stripped = head.lstrip()
    if stripped.startswith(b"%PDF"):
        return ".pdf"
    if stripped.startswith(b"{\\rtf"):
        return ".rtf"
    image = _image_extension(head)
    if image:
        return image
    if head.startswith(b"PK\x03\x04"):
        names, mimetype = _zip_from_path(path)
        detected = _zip_format(names, mimetype)
        return detected or suffix

    if suffix == ".eml":
        return ".eml"

    if suffix in _GENERIC_TEXT_SUFFIXES:
        return _sniff_text_spec(head, suffix)
    if suffix in _EXT_TO_SPEC:
        return suffix
    return _sniff_text_spec(head, suffix)


def detect_extension_from_bytes(name: str, data: bytes) -> str:
    """Like :func:`detect_extension` but for an upload that is still in memory."""
    return sniff_extension(data, Path(name).suffix.lower())


def parse_file(path: Path, ext: str | None = None) -> ParsedDocument:
    path = Path(path)
    suffix = detect_extension(path)
    spec = _EXT_TO_SPEC.get(suffix)
    if spec is None and ext:
        spec = _EXT_TO_SPEC.get(ext.lower())
    if spec is None:
        raise ParseError(f"不支持的文件类型: {suffix or '未知'}")
    parsed = spec.parse(path)
    parsed.meta.setdefault("parser_version", PARSER_VERSION)
    parsed.meta.setdefault("parser_engine", spec.name)
    return parsed


# --------------------------------------------------------------------------- #
# text helpers
# --------------------------------------------------------------------------- #
_BOMS = (
    (b"\xef\xbb\xbf", "utf-8-sig"),
    (b"\xff\xfe\x00\x00", "utf-32"),
    (b"\x00\x00\xfe\xff", "utf-32"),
    (b"\xff\xfe", "utf-16"),
    (b"\xfe\xff", "utf-16"),
)


def decode_text(data: bytes) -> str:
    """Decode text with BOM detection and a Chinese-friendly fallback chain."""
    for bom, encoding in _BOMS:
        if data.startswith(bom):
            try:
                return data.decode(encoding)
            except (UnicodeDecodeError, UnicodeError):
                break

    try:
        return data.decode("utf-8")
    except UnicodeDecodeError:
        pass

    try:  # optional; charset-normalizer ships with requests/httpx
        from charset_normalizer import from_bytes

        best = from_bytes(data).best()
        if best is not None and best.encoding and best.encoding.lower() not in {
            "ascii",
            "utf-8",
        }:
            if (best.coherence or 0) >= 0.2:
                return str(best)
    except Exception:  # noqa: BLE001 - optional dependency
        pass

    for encoding in ("gb18030", "big5", "utf-16"):
        try:
            return data.decode(encoding)
        except (UnicodeDecodeError, UnicodeError):
            continue
    return data.decode("utf-8", errors="ignore")


def read_text(path: Path) -> str:
    return decode_text(Path(path).read_bytes())


_META_CHARSET_RE = re.compile(
    rb"""<meta[^>]+charset\s*=\s*["']?\s*([A-Za-z0-9_\-]+)""", re.IGNORECASE
)


def decode_html_bytes(data: bytes) -> str:
    """Decode HTML bytes, honouring <meta charset> before the generic fallback."""
    for bom, encoding in _BOMS:
        if data.startswith(bom):
            try:
                return data.decode(encoding)
            except (UnicodeDecodeError, UnicodeError):
                break
    match = _META_CHARSET_RE.search(data[:4096])
    if match:
        declared = match.group(1).decode("ascii", errors="ignore").strip().lower()
        aliases = {"gb2312": "gb18030", "gbk": "gb18030"}
        declared = aliases.get(declared, declared)
        if declared and declared not in {"utf-8", "utf8"}:
            try:
                return data.decode(declared)
            except (LookupError, UnicodeDecodeError):
                pass
    return decode_text(data)


def split_header(rows: list[list[str]], prefix: str = "列") -> Table | None:
    """Treat the first non-empty row as the header row."""
    cleaned = []
    for row in rows:
        cells = [" ".join(str(cell).split()) for cell in row]
        if any(cells):
            cleaned.append(cells)
    if not cleaned:
        return None

    headers = cleaned[0]
    width = len(headers)
    for index, cell in enumerate(headers):
        if not cell:
            headers[index] = f"{prefix}{index + 1}"

    data = []
    for row in cleaned[1:]:
        if len(row) < width:
            row = row + [""] * (width - len(row))
        data.append(row[:width] if width else row)
    return Table(headers=headers, rows=data)


def text_from_html_fragment(html: str) -> str:
    """Small helper for snippets: strip tags and normalise whitespace."""
    from .html_doc import html_to_text

    return normalize(html_to_text(html))
