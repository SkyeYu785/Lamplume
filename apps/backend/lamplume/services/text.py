"""Tokenisation helpers shared by the hashing embedder and BM25.

Chinese is indexed with character unigrams + bigrams (no external tokeniser such
as jieba required), latin text with words.
"""

from __future__ import annotations

import re
import unicodedata

LATIN_RE = re.compile(r"[a-z0-9]+(?:[._+#-][a-z0-9]+)*")
CJK_RE = re.compile(r"[\u3400-\u4dbf\u4e00-\u9fff]+")
SPACE_RE = re.compile(r"[ \t\u3000]+")
CONTROL_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")

# PDFs produced from Office fonts often map glyphs to Kangxi radicals
# (U+2F00-U+2FDF, handled by NFKC) or to the CJK Radicals Supplement
# (U+2E80-U+2EFF, which has no decomposition and needs an explicit table).
RADICAL_MAP = {
    "\u2ec5": "见",
    "\u2ec6": "角",
    "\u2ec9": "贝",
    "\u2eca": "足",
    "\u2ecb": "车",
    "\u2ed3": "长",
    "\u2ed4": "门",
    "\u2ed7": "雨",
    "\u2ed8": "青",
    "\u2ed9": "韦",
    "\u2eda": "页",
    "\u2edb": "风",
    "\u2edc": "飞",
    "\u2edd": "食",
    "\u2ee2": "马",
    "\u2ee5": "鱼",
    "\u2ee6": "鸟",
    "\u2ee9": "黄",
    "\u2eea": "黾",
    "\u2eec": "齐",
    "\u2eee": "齿",
    "\u2ef0": "龙",
    "\u2ef3": "龟",
}


def map_compat(text: str) -> str:
    """Map radical/compatibility code points back to normal ideographs."""
    if not any(
        0x2E80 <= ord(char) <= 0x2FFF or 0xF900 <= ord(char) <= 0xFAFF for char in text
    ):
        return text

    out: list[str] = []
    for char in text:
        code = ord(char)
        if 0x2E80 <= code <= 0x2FDF:
            out.append(RADICAL_MAP.get(char) or unicodedata.normalize("NFKC", char) or char)
        elif 0xF900 <= code <= 0xFAFF:
            out.append(unicodedata.normalize("NFKC", char) or char)
        else:
            out.append(char)
    return "".join(out)


def join_inline(left: str, right: str) -> str:
    """Separator between two inline fragments (CJK joins tight, latin spaced)."""
    if not left or not right:
        return ""
    left_ascii = left.isascii()
    right_ascii = right.isascii()
    if left_ascii and right_ascii:
        tail, head = left[-1], right[0]
        if tail.isalnum() and head.isalnum():
            return " "
        # Sentence/clause punctuation and closing brackets end a fragment; the
        # next ASCII fragment needs a space, otherwise ``together.`` + ``My``
        # becomes the single token ``together.my`` for BM25 and embeddings.
        if tail in ".,;:!?)]}\"'" and (head.isalnum() or head in "([{\"'"):
            return " "
        return ""
    if left_ascii or right_ascii:
        return " "
    return ""


def normalize(text: str) -> str:
    """Normalise whitespace, control characters and compatibility glyphs."""
    text = CONTROL_RE.sub(" ", text)
    text = map_compat(text)
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    text = text.replace("\u200b", "").replace("\ufeff", "")
    text = SPACE_RE.sub(" ", text)
    lines = [line.rstrip() for line in text.split("\n")]
    text = "\n".join(lines)
    return re.sub(r"\n{3,}", "\n\n", text).strip()


def tokenize(text: str) -> list[str]:
    lowered = text.lower()
    tokens: list[str] = LATIN_RE.findall(lowered)
    for run in CJK_RE.findall(lowered):
        if len(run) == 1:
            tokens.append(run)
            continue
        tokens.extend(run[i : i + 2] for i in range(len(run) - 1))
        tokens.extend(run)  # unigrams improve recall for single-character queries
    return tokens


_MD_LINK_RE = re.compile(r"\[((?:\\.|[^\]\\\n])+)\]\(https?://[^)\s]+\)")
_MD_ESCAPE_RE = re.compile(r"\\([\\\[\]])")


def snippet(text: str, limit: int = 240) -> str:
    text = _MD_LINK_RE.sub(
        lambda match: _MD_ESCAPE_RE.sub(r"\1", match.group(1)), text
    )
    text = normalize(text).replace("\n", " ")
    return text if len(text) <= limit else text[: limit - 1] + "…"
