"""Fast PDF extractor for born-digital PDFs.

For a text-native academic PDF (arXiv, ACM, IEEE, NeurIPS, …) the text is
already sitting in the PDF object graph as embedded glyphs with exact font
metrics and bounding boxes. We don't need ML-based OCR — we just read the
text out via PyMuPDF, sort it into single-column reading order, and emit
HTML. ~3–10 seconds for a normal paper vs. ~hours for Marker on CPU.

Trade-offs vs. Marker:
- Math: stays as whatever Unicode/glyphs the PDF embedded. Simple inline
  formulas render fine; complex stacked equations look rough on Kindle.
- Tables: extracted as text rows, no structure. Readable but not pretty.
- Figures: extracted at embedded resolution with their captions (if
  physically adjacent on the page).

For scanned/image-only PDFs this returns an empty document; callers should
check `is_born_digital()` first and fall back to Marker.
"""
from __future__ import annotations
import html
import io
import statistics
from collections import Counter
from pathlib import Path
from typing import Callable

import fitz  # PyMuPDF
from bs4 import BeautifulSoup


# PyMuPDF span flag bits
FLAG_ITALIC = 1 << 1
FLAG_SERIF = 1 << 2
FLAG_MONOSPACE = 1 << 3
FLAG_BOLD = 1 << 4

# Heuristic ratios (multipliers of body font size)
H1_RATIO = 1.5
H2_RATIO = 1.25
H3_RATIO = 1.12


def is_born_digital(pdf_path: Path) -> bool:
    """True if the PDF has a meaningful amount of embedded text."""
    with fitz.open(str(pdf_path)) as doc:
        total = 0
        for page in doc:
            total += len(page.get_text("text"))
            if total > 500:
                return True
    return False


def convert(
    pdf_path: Path,
    workdir: Path,
    on_progress: Callable[[str], None] | None = None,
) -> tuple[BeautifulSoup, dict]:
    def log(msg: str) -> None:
        if on_progress:
            on_progress(msg)

    with fitz.open(str(pdf_path)) as doc:
        meta = _extract_metadata(doc, pdf_path)
        body_size = _detect_body_font_size(doc)
        log(f"pdf_fast: {doc.page_count} pages, body font {body_size:.1f}pt")

        assets_dir = workdir / "pdf_fast_assets"
        assets_dir.mkdir(parents=True, exist_ok=True)

        html_pages: list[str] = []
        for page_num, page in enumerate(doc):
            html_pages.append(_render_page(page, body_size, assets_dir))

        body_inner = "\n".join(html_pages)

    soup = BeautifulSoup(f"<html><body>{body_inner}</body></html>", "lxml")
    meta["_assets_dir"] = assets_dir
    return soup, meta


# ----- Metadata -----

def _extract_metadata(doc: fitz.Document, pdf_path: Path) -> dict:
    md = doc.metadata or {}
    title = (md.get("title") or "").strip() or _guess_title_from_page(doc)
    if not title:
        title = pdf_path.stem
    author_raw = (md.get("author") or "").strip()
    authors: list[str] = []
    if author_raw:
        for part in author_raw.replace(" and ", ",").split(","):
            name = part.strip()
            if name:
                authors.append(name)
    return {
        "title": title,
        "authors": authors,
        "identifier": f"pdf:{pdf_path.name}",
        "source_url": None,
        "description": (md.get("subject") or "").strip()[:300],
    }


def _guess_title_from_page(doc: fitz.Document) -> str:
    """If metadata title is empty, pull the largest-font text from page 1."""
    if doc.page_count == 0:
        return ""
    page = doc[0]
    blocks = page.get_text("dict").get("blocks", [])
    best_size = 0.0
    best_text = ""
    for block in blocks:
        if block.get("type") != 0:
            continue
        for line in block.get("lines", []):
            line_text, line_size = _line_text_and_size(line)
            if line_text and line_size > best_size:
                best_size, best_text = line_size, line_text
    return best_text.strip()


# ----- Font size stats -----

def _detect_body_font_size(doc: fitz.Document) -> float:
    sizes: list[float] = []
    for page in doc:
        for block in page.get_text("dict").get("blocks", []):
            if block.get("type") != 0:
                continue
            for line in block.get("lines", []):
                for span in line.get("spans", []):
                    text = span.get("text", "").strip()
                    if text:
                        sizes.append(round(span["size"], 1))
    if not sizes:
        return 10.0
    # Mode is a better "body text" signal than mean/median for academic PDFs
    return Counter(sizes).most_common(1)[0][0]


# ----- Page rendering -----

def _render_page(page: fitz.Page, body_size: float, assets_dir: Path) -> str:
    page_width = page.rect.width
    raw_blocks = page.get_text("dict").get("blocks", [])
    # Drop ultra-short / noisy blocks (page numbers, repeated headers)
    blocks = [b for b in raw_blocks if _block_is_substantive(b)]
    blocks = _sort_reading_order(blocks, page_width)

    parts: list[str] = []
    for block in blocks:
        btype = block.get("type", 0)
        if btype == 0:
            rendered = _render_text_block(block, body_size)
            if rendered:
                parts.append(rendered)
        elif btype == 1:
            img_html = _render_image_block(block, assets_dir, page.number)
            if img_html:
                parts.append(img_html)
    return "\n".join(parts)


def _block_is_substantive(block: dict) -> bool:
    if block.get("type") != 0:
        return True  # keep images
    total = 0
    for line in block.get("lines", []):
        for span in line.get("spans", []):
            total += len(span.get("text", "").strip())
    return total >= 2  # drop empty/one-char blocks


def _sort_reading_order(blocks: list[dict], page_width: float) -> list[dict]:
    """Two-column aware ordering.

    Blocks wider than 60% of the page are treated as full-width (headers,
    titles, figure spans). They stay in page-order and break column grouping.
    Narrow blocks are split left/right by midline and sorted top-to-bottom
    within each column; left column feeds before right column between any two
    consecutive full-width blocks.
    """
    if not blocks:
        return []
    midline = page_width / 2
    full_width_thresh = page_width * 0.6
    # Partition into sequences: [col_blocks_before_first_fw, fw, col_blocks, fw, ...]
    segments: list[tuple[str, list[dict]]] = []
    current: list[dict] = []
    for block in sorted(blocks, key=lambda b: b["bbox"][1]):
        x0, _, x1, _ = block["bbox"]
        width = x1 - x0
        if width > full_width_thresh:
            if current:
                segments.append(("col", current))
                current = []
            segments.append(("fw", [block]))
        else:
            current.append(block)
    if current:
        segments.append(("col", current))

    out: list[dict] = []
    for kind, segment in segments:
        if kind == "fw":
            out.extend(segment)
            continue
        left, right = [], []
        for block in segment:
            x0, _, x1, _ = block["bbox"]
            center_x = (x0 + x1) / 2
            (left if center_x < midline else right).append(block)
        left.sort(key=lambda b: b["bbox"][1])
        right.sort(key=lambda b: b["bbox"][1])
        out.extend(left)
        out.extend(right)
    return out


def _render_text_block(block: dict, body_size: float) -> str:
    lines = block.get("lines", [])
    if not lines:
        return ""

    line_texts: list[str] = []
    span_sizes: list[float] = []
    any_bold = False
    any_italic = False
    all_bold = True
    all_italic = True
    any_text = False

    for line in lines:
        parts: list[str] = []
        for span in line.get("spans", []):
            text = span.get("text", "")
            if not text.strip():
                continue
            any_text = True
            span_sizes.append(span["size"])
            flags = span.get("flags", 0)
            bold = bool(flags & FLAG_BOLD)
            italic = bool(flags & FLAG_ITALIC)
            if bold:
                any_bold = True
            else:
                all_bold = False
            if italic:
                any_italic = True
            else:
                all_italic = False
            parts.append(text)
        if parts:
            line_texts.append(_reflow("".join(parts)))

    if not any_text or not line_texts:
        return ""

    text = _merge_lines(line_texts)
    if not text.strip():
        return ""

    avg_size = statistics.mean(span_sizes)
    ratio = avg_size / body_size

    if ratio >= H1_RATIO:
        tag = "h1"
    elif ratio >= H2_RATIO:
        tag = "h2"
    elif ratio >= H3_RATIO and any_bold:
        tag = "h3"
    else:
        tag = "p"

    inner = html.escape(text)
    if tag == "p":
        if all_italic and any_italic:
            inner = f"<em>{inner}</em>"
        elif all_bold and any_bold:
            inner = f"<strong>{inner}</strong>"
    return f"<{tag}>{inner}</{tag}>"


def _reflow(line: str) -> str:
    # Collapse in-line whitespace runs
    return " ".join(line.split())


def _merge_lines(lines: list[str]) -> str:
    """Join lines into a paragraph, handling hard-wrapped hyphenation."""
    if not lines:
        return ""
    out = lines[0]
    for ln in lines[1:]:
        if out.endswith("-") and ln and ln[0].islower():
            # Soft hyphen at line break — stitch
            out = out[:-1] + ln
        else:
            out = out + " " + ln
    return out


def _render_image_block(block: dict, assets_dir: Path, page_num: int) -> str:
    img_bytes = block.get("image")
    if not img_bytes:
        return ""
    ext = block.get("ext") or "png"
    idx = len(list(assets_dir.iterdir())) + 1
    filename = f"pdf_p{page_num + 1:03d}_{idx:03d}.{ext}"
    (assets_dir / filename).write_bytes(img_bytes)
    return f'<figure><img src="{filename}" alt="" /></figure>'


def _line_text_and_size(line: dict) -> tuple[str, float]:
    texts: list[str] = []
    sizes: list[float] = []
    for span in line.get("spans", []):
        t = span.get("text", "")
        if t.strip():
            texts.append(t)
            sizes.append(span["size"])
    size = max(sizes) if sizes else 0.0
    return " ".join(texts), size
