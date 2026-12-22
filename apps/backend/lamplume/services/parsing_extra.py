"""Additional parsers for personal knowledge bases.

These formats complement the office/PDF core: EPUB ebooks, RTF documents,
LibreOffice OpenDocument files, JSON/JSONL exports, Jupyter notebooks,
subtitles/transcripts and images (through optional OCR).
"""

from __future__ import annotations

import html
import re
import zipfile
from pathlib import Path
from urllib.parse import unquote
from xml.etree import ElementTree as ET

from .document import ParsedDocument, Section
from .html_doc import parse_html_text
from .json_doc import parse_ipynb, parse_json, parse_jsonl
from .ocr import parse_image
from .odf_doc import parse_odf
from .parser_core import ParseError, ParserSpec, read_text, register_parser
from .rtf_doc import parse_rtf
from .subtitle_doc import parse_subtitle
from .text import normalize

_MEDIA_TYPES = {
    "application/xhtml+xml",
    "text/html",
    "application/xml",
    "text/xml",
}


def _local(tag: str) -> str:
    return tag.rsplit("}", 1)[-1]


def _decode_xml(data: bytes) -> str:
    for encoding in ("utf-8-sig", "utf-8", "utf-16"):
        try:
            return data.decode(encoding)
        except (UnicodeDecodeError, UnicodeError):
            continue
    return data.decode("utf-8", errors="ignore")


def _opf_path(archive: zipfile.ZipFile) -> str:
    try:
        container = ET.fromstring(archive.read("META-INF/container.xml"))
    except (KeyError, ET.ParseError):
        return ""
    for element in container.iter():
        if _local(element.tag) == "rootfile":
            path = element.attrib.get("full-path") or element.attrib.get("fullpath")
            if path:
                return path
    return ""


def _epub_title(opf: ET.Element) -> str:
    for element in opf.iter():
        if _local(element.tag) == "title" and element.text and element.text.strip():
            return normalize(element.text).strip()
    return ""


def _read_epub_chapters(archive: zipfile.ZipFile, opf_path: str) -> tuple[list[tuple[str, str]], str]:
    try:
        opf = ET.fromstring(archive.read(opf_path))
    except (KeyError, ET.ParseError) as exc:
        raise ParseError("EPUB 的 OPF 清单损坏") from exc

    base = opf_path.rsplit("/", 1)[0] if "/" in opf_path else ""
    manifest: dict[str, tuple[str, str, str]] = {}
    for element in opf.iter():
        if _local(element.tag) != "item":
            continue
        item_id = element.attrib.get("id") or ""
        href = element.attrib.get("href") or ""
        media = (element.attrib.get("media-type") or "").lower()
        properties = (element.attrib.get("properties") or "").lower()
        if item_id and href:
            manifest[item_id] = (unquote(href), media, properties)

    spine: list[str] = []
    for element in opf.iter():
        if _local(element.tag) != "itemref":
            continue
        idref = element.attrib.get("idref") or ""
        if idref in manifest:
            spine.append(idref)

    chapters: list[tuple[str, str]] = []
    used: set[str] = set()
    for idref in spine:
        href, media, properties = manifest[idref]
        if "nav" in properties or (media and media not in _MEDIA_TYPES):
            continue
        path = f"{base}/{href}" if base else href
        path = path.replace("//", "/")
        if path in used or path not in archive.namelist():
            continue
        used.add(path)
        try:
            data = archive.read(path)
        except KeyError:
            continue
        chapters.append((path, _decode_xml(data)))

    if not chapters:  # malformed spine: fall back to reading order in the archive
        for name in sorted(archive.namelist()):
            if name.lower().endswith((".xhtml", ".html", ".htm")):
                try:
                    chapters.append((name, _decode_xml(archive.read(name))))
                except KeyError:
                    continue

    return chapters, _epub_title(opf)


def parse_epub(path: Path) -> ParsedDocument:
    try:
        with zipfile.ZipFile(path) as archive:
            opf_path = _opf_path(archive)
            if not opf_path:
                raise ParseError("EPUB 缺少 OPF 清单")
            chapters, title = _read_epub_chapters(archive, opf_path)
    except zipfile.BadZipFile as exc:
        raise ParseError("EPUB 文件已损坏") from exc

    if not chapters:
        raise ParseError("EPUB 中没有可读取的章节")

    chapter_sections: list[Section] = []
    for index, (name, markup) in enumerate(chapters, start=1):
        chapter_title = ""
        match = re.search(r"<title[^>]*>(.*?)</title>", markup, re.I | re.S)
        if match:
            chapter_title = normalize(html.unescape(re.sub(r"<[^>]+>", "", match.group(1)))).strip()
        try:
            parsed = parse_html_text(markup, engine="epub", source=name)
        except ParseError:
            continue
        has_heading = any(
            section.text.lstrip().startswith("#") for section in parsed.sections if section.text
        )
        if not has_heading:
            label = chapter_title or Path(name).stem or f"第 {index} 章"
            chapter_sections.append(Section(text=f"# {label}"))
        chapter_sections.extend(parsed.sections)

    if not chapter_sections:
        raise ParseError("EPUB 中没有可提取的文本")
    sections: list[Section] = [Section(text="# " + title)] if title else []
    sections.extend(chapter_sections)
    return ParsedDocument(
        sections=sections,
        meta={"engine": "epub", "title": title, "chapters": len(chapters)},
    )


def parse_plain_rtf(path: Path) -> ParsedDocument:
    return parse_rtf(path)


def parse_odt(path: Path) -> ParsedDocument:
    return parse_odf(path, "odt")


def parse_ods(path: Path) -> ParsedDocument:
    return parse_odf(path, "ods")


def parse_odp(path: Path) -> ParsedDocument:
    return parse_odf(path, "odp")


def parse_srt(path: Path) -> ParsedDocument:
    return parse_subtitle(path, "srt")


def parse_vtt(path: Path) -> ParsedDocument:
    return parse_subtitle(path, "vtt")


# --------------------------------------------------------------------------- #
# registry
# --------------------------------------------------------------------------- #
def register_all() -> None:
    register_parser(ParserSpec("epub", (".epub",), parse_epub, "EPUB 电子书"))
    register_parser(ParserSpec("rtf", (".rtf",), parse_plain_rtf, "RTF 文档"))
    register_parser(ParserSpec("odt", (".odt",), parse_odt, "OpenDocument 文字"))
    register_parser(ParserSpec("ods", (".ods",), parse_ods, "OpenDocument 表格"))
    register_parser(ParserSpec("odp", (".odp",), parse_odp, "OpenDocument 演示文稿"))
    register_parser(ParserSpec("json", (".json",), parse_json, "JSON 数据"))
    register_parser(ParserSpec("jsonl", (".jsonl", ".ndjson"), parse_jsonl, "JSON Lines"))
    register_parser(ParserSpec("ipynb", (".ipynb",), parse_ipynb, "Jupyter Notebook"))
    register_parser(ParserSpec("srt", (".srt",), parse_srt, "SRT 字幕 / 转写"))
    register_parser(ParserSpec("vtt", (".vtt",), parse_vtt, "WebVTT 字幕 / 转写"))
    register_parser(
        ParserSpec(
            "image",
            (".png", ".jpg", ".jpeg", ".webp", ".bmp", ".gif", ".tif", ".tiff"),
            parse_image,
            "图片（OCR）",
        )
    )
