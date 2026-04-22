"""Detect input type: arXiv paper, generic web article, or generic PDF."""
from __future__ import annotations
import re

ARXIV_URL_RE = re.compile(
    r"arxiv\.org/(?:abs|pdf|html)/(\d{4}\.\d{4,5})(v\d+)?", re.IGNORECASE
)
ARXIV_BARE_ID = re.compile(r"^(\d{4}\.\d{4,5})(v\d+)?$")
ARXIV_FILENAME = re.compile(r"(\d{4}\.\d{4,5})(v\d+)?")


class Source:
    ARXIV = "arxiv"
    WEB = "web"
    PDF = "pdf"


def detect_arxiv_id(text: str) -> str | None:
    text = text.strip()
    m = ARXIV_URL_RE.search(text)
    if m:
        return m.group(1) + (m.group(2) or "")
    m = ARXIV_BARE_ID.match(text)
    if m:
        return m.group(1) + (m.group(2) or "")
    return None


def detect_arxiv_id_from_filename(name: str) -> str | None:
    stem = name.rsplit("/", 1)[-1]
    if stem.lower().endswith(".pdf"):
        stem = stem[:-4]
    m = ARXIV_FILENAME.match(stem)
    if m:
        return m.group(1) + (m.group(2) or "")
    return None


def classify(
    url: str | None, filename: str | None
) -> tuple[str, str | None]:
    """Returns (source_type, arxiv_id_or_none)."""
    if url:
        arxiv = detect_arxiv_id(url)
        if arxiv:
            return Source.ARXIV, arxiv
        return Source.WEB, None
    if filename:
        arxiv = detect_arxiv_id_from_filename(filename)
        if arxiv:
            return Source.ARXIV, arxiv
        return Source.PDF, None
    raise ValueError("Need either url or filename")
