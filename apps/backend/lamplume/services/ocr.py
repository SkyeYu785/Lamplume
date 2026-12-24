"""Optional OCR support for images and scanned PDF pages.

OCR engines are optional so a normal install stays small.  We use RapidOCR
(ONNX, CPU) when available and fall back to Tesseract via ``pytesseract``.
Install one of them to enable image uploads and scanned-PDF fallback::

    pip install "lamplume[ocr]"          # RapidOCR
    # or install Tesseract and pip install pytesseract
"""

from __future__ import annotations

import difflib
import logging
import re
from functools import lru_cache
from pathlib import Path
from typing import Any

from .document import ParsedDocument, Section
from .parser_core import ParseError
from .pdf_text import reflow_ocr_lines, reflow_ocr_text
from .text import normalize

logger = logging.getLogger(__name__)

_INSTALL_HINT = (
    "未安装 OCR 引擎。可执行 pip install \"lamplume[ocr]\" 启用 RapidOCR，"
    "或安装 Tesseract 并 pip install pytesseract。"
)


@lru_cache(maxsize=1)
def ocr_status() -> dict[str, Any]:
    """Return ``{available, engine, hint}`` without importing heavy modules twice."""
    try:
        import rapidocr_onnxruntime  # noqa: F401

        return {"available": True, "engine": "rapidocr", "hint": ""}
    except Exception:  # noqa: BLE001 - optional dependency
        pass

    try:
        import pytesseract

        pytesseract.get_tesseract_version()
        return {"available": True, "engine": "tesseract", "hint": ""}
    except Exception:  # noqa: BLE001 - optional dependency / binary missing
        return {"available": False, "engine": "", "hint": _INSTALL_HINT}


def ocr_available() -> bool:
    return bool(ocr_status().get("available"))


_RAPIDOCR_MAX_SIDE = 2000  # RapidOCR downscales any image whose longest side exceeds this
_LONG_IMAGE_RATIO = 1.5


@lru_cache(maxsize=1)
def _rapidocr_engine():
    from rapidocr_onnxruntime import RapidOCR

    return RapidOCR()


def _rapidocr(image) -> list[tuple[str, tuple[float, float, float, float] | None]]:
    import numpy as np

    engine = _rapidocr_engine()
    result = engine(np.array(image))
    if isinstance(result, tuple):
        result = result[0]
    if not result:
        return []

    lines: list[tuple[str, tuple[float, float, float, float] | None]] = []
    for item in result:
        if isinstance(item, (list, tuple)) and len(item) >= 2:
            text = str(item[1]).strip()
            if not text:
                continue
            box = None
            points = item[0]
            try:
                xs = [float(point[0]) for point in points]
                ys = [float(point[1]) for point in points]
            except (TypeError, ValueError, IndexError):
                pass
            else:
                if xs and ys:
                    box = (min(xs), min(ys), max(xs), max(ys))
            lines.append((text, box))
    return lines


def _tile_ranges(length: int, tile_len: int, overlap: int) -> list[tuple[int, int]]:
    if length <= tile_len:
        return [(0, length)]
    step = max(1, tile_len - overlap)
    ranges: list[tuple[int, int]] = []
    start = 0
    while start < length:
        end = min(start + tile_len, length)
        if ranges and end <= ranges[-1][1]:
            break
        ranges.append((start, end))
        if end >= length:
            break
        start = end - overlap
    return ranges


def _boxes_same_line(
    left: tuple[float, float, float, float],
    right: tuple[float, float, float, float],
) -> bool:
    lx0, ly0, lx1, ly1 = left
    rx0, ry0, rx1, ry1 = right
    inter_y = min(ly1, ry1) - max(ly0, ry0)
    if inter_y <= 0 or inter_y < min(ly1 - ly0, ry1 - ry0) * 0.5:
        return False
    inter_x = min(lx1, rx1) - max(lx0, rx0)
    if inter_x <= 0 or inter_x < min(lx1 - lx0, rx1 - rx0) * 0.5:
        return False
    return True


def _similar_ocr_text(left: str, right: str) -> bool:
    a = re.sub(r"\s+", "", left)
    b = re.sub(r"\s+", "", right)
    if not a or not b:
        return False
    if a == b or a in b or b in a:
        return True
    longest = max(len(a), len(b))
    if abs(len(a) - len(b)) > longest * 0.35:
        return False
    return difflib.SequenceMatcher(None, a, b).ratio() >= 0.75


def _dedupe_ocr_lines(
    lines: list[tuple[str, tuple[float, float, float, float] | None]],
) -> list[tuple[str, tuple[float, float, float, float] | None]]:
    """Drop duplicate lines produced by overlapping OCR tiles."""
    kept: list[tuple[str, tuple[float, float, float, float] | None]] = []
    for text, box in lines:
        duplicate = None
        if box is not None:
            for index in range(len(kept) - 1, max(-1, len(kept) - 16), -1):
                old_text, old_box = kept[index]
                if old_box is None:
                    continue
                if _boxes_same_line(box, old_box) and _similar_ocr_text(text, old_text):
                    duplicate = index
                    break
        if duplicate is None:
            kept.append((text, box))
            continue
        old_text, old_box = kept[duplicate]
        if old_box is not None and (len(text), box[3] - box[1]) > (
            len(old_text),
            old_box[3] - old_box[1],
        ):
            kept[duplicate] = (text, box)
    return kept


def _rapidocr_tiled(image):
    """OCR a very tall screenshot in overlapping tiles.

    RapidOCR resizes the whole image so its longest side is at most 2000px.  A
    long screenshot (e.g. 1080x8000) would be squeezed to 270x2000 and most text
    becomes unreadable.  Slicing it into short tiles keeps the original glyph
    size while overlapping bands and matching boxes reassemble lines in order.
    """
    width, height = image.size
    tile_len = max(640, min(_RAPIDOCR_MAX_SIDE, int(width * 1.5)))
    overlap = max(64, min(200, tile_len // 8))
    lines: list[tuple[str, tuple[float, float, float, float] | None]] = []
    for start, end in _tile_ranges(height, tile_len, overlap):
        tile = image.crop((0, start, width, end))
        tile_height = end - start
        for text, box in _rapidocr(tile):
            if box is not None:
                x0, y0, x1, y1 = box
                # A box touching an internal cut is partial; the overlapping
                # neighbour contains the full line.
                if start > 0 and y0 <= 4:
                    continue
                if end < height and y1 >= tile_height - 4:
                    continue
                box = (x0, y0 + start, x1, y1 + start)
            lines.append((text, box))
    lines.sort(key=lambda item: (item[1][1] if item[1] else 0.0, item[1][0] if item[1] else 0.0))
    return _dedupe_ocr_lines(lines)


def _rapidocr_lines(image):
    width, height = image.size
    if height > _RAPIDOCR_MAX_SIDE and height >= width * _LONG_IMAGE_RATIO:
        return _rapidocr_tiled(image)
    return _rapidocr(image)


def _tesseract(image, lang: str) -> str:
    import pytesseract

    try:
        return pytesseract.image_to_string(image, lang=lang or "chi_sim+eng")
    except Exception:  # noqa: BLE001 - missing language pack
        return pytesseract.image_to_string(image, lang="eng")


def ocr_image(image, *, lang: str = "") -> str:
    """Run OCR on a PIL image and return normalised text."""
    status = ocr_status()
    if not status.get("available"):
        raise ParseError(_INSTALL_HINT)
    if image.mode not in {"RGB", "L"}:
        image = image.convert("RGB")
    try:
        if status.get("engine") == "rapidocr":
            text = reflow_ocr_lines(_rapidocr_lines(image))
        else:
            text = reflow_ocr_text(_tesseract(image, lang))
    except ParseError:
        raise
    except Exception as exc:  # noqa: BLE001 - reported through the document error
        raise ParseError(f"OCR 识别失败：{exc}") from exc
    return normalize(text).strip()


def parse_image(path: Path) -> ParsedDocument:
    try:
        from PIL import Image
    except ImportError as exc:  # pragma: no cover - pillow is a hard dependency
        raise ParseError("缺少 Pillow 依赖，无法读取图片") from exc

    status = ocr_status()
    if not status.get("available"):
        raise ParseError(f"图片需要 OCR 才能提取文字。{_INSTALL_HINT}")

    if path.suffix.lower() in {".heic", ".heif", ".avif"}:
        try:
            import pillow_heif

            pillow_heif.register_heif_opener()
        except ImportError as exc:
            raise ParseError(
                "解析 HEIC/AVIF 图片需要安装 pillow-heif：pip install pillow-heif"
            ) from exc

    try:
        with Image.open(path) as image:
            width, height = image.size
            text = ocr_image(image)
    except ParseError:
        raise
    except Exception as exc:  # noqa: BLE001 - bad/corrupt image
        raise ParseError(f"无法读取图片：{exc}") from exc

    if not text:
        raise ParseError("图片中没有识别到文字")
    return ParsedDocument(
        sections=[Section(text=text)],
        meta={
            "engine": "image-ocr",
            "format": "image",
            "ocr_engine": status.get("engine", ""),
            "width": width,
            "height": height,
            "pages": 1,
        },
    )
