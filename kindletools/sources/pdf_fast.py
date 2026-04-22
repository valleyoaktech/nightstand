"""Fast PDF extractor for born-digital PDFs.

Reads embedded text, font metrics, and bounding boxes directly from the PDF
object graph via PyMuPDF — no ML, no OCR. Emits clean semantic HTML that
downstream transforms (footnotes, images, typography) can process.

Design notes after the v1 attempt produced unreadable output:

- **Per-span styling.** Bold/italic runs inside a paragraph have to be marked
  individually; wrapping a whole block in `<strong>` only when every span is
  bold drops all the inline emphasis in normal academic prose. PyMuPDF's
  `span["flags"]` bit for bold is unreliable when fonts are subsetted, so we
  also check the font name.
- **Gap-based space recovery.** When spans change font mid-line the
  separating whitespace is sometimes rendered as glyph positioning rather
  than a literal ' '. We compare each span's left edge against the previous
  span's right edge and insert a space if the gap exceeds ~25% of the font
  size. Without this the output reads like "proposingassessingandcommitting".
- **Drop rotated text.** The arXiv identifier printed down the left margin
  would otherwise barge into the reading flow as a giant heading.
- **Separate footnotes from body flow.** Bottom-of-page small-font blocks are
  collected and emitted after the page's body content, wrapped in horizontal
  rules and flagged as `<p class="footnote">` so the typography transform
  styles them distinctly.

For scanned / image-only PDFs this still returns essentially nothing useful;
callers should check `is_born_digital()` first and fall back to Marker.
"""
from __future__ import annotations
import html
import re
import statistics
from collections import Counter
from pathlib import Path
from typing import Callable

import fitz  # PyMuPDF
from bs4 import BeautifulSoup


# PyMuPDF span flag bits
FLAG_SUPERSCRIPT = 1 << 0
FLAG_ITALIC = 1 << 1
FLAG_SERIF = 1 << 2
FLAG_MONOSPACE = 1 << 3
FLAG_BOLD = 1 << 4

# Heading detection: tag by font-size ratio vs body.
# Tuned for academic papers where body is 10–11 pt, section headings are
# 12 pt bold, and the title is 14 pt. A typical title is ~1.4× body; older
# 1.5× cutoff missed it.
H1_RATIO = 1.35
H2_RATIO = 1.15
H3_RATIO = 1.05

# Footnote detection
FOOTNOTE_SIZE_MAX = 0.92          # span size relative to body size
FOOTNOTE_POSITION_MIN = 0.70      # block top y relative to page height

# Header/footer exclusion margins (fraction of page height)
HEADER_MARGIN = 0.05
FOOTER_MARGIN = 0.05

# Max text length for page-number detection
PAGE_NUMBER_MAX_LEN = 8

# Minimum chars in a block to keep it
MIN_BLOCK_CHARS = 2

# Gap threshold to insert a missing space between spans (x font size)
SPACE_GAP_RATIO = 0.25


# ---------------------------------------------------------------- API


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

        html_parts: list[str] = []
        for page in doc:
            html_parts.append(_render_page(page, body_size, assets_dir))
        body_inner = "\n".join(p for p in html_parts if p)

    soup = BeautifulSoup(f"<html><body>{body_inner}</body></html>", "lxml")
    meta["_assets_dir"] = assets_dir
    return soup, meta


# ---------------------------------------------------------------- metadata


def _extract_metadata(doc: fitz.Document, pdf_path: Path) -> dict:
    md = doc.metadata or {}
    title = (md.get("title") or "").strip() or _guess_title_from_page(doc)
    if not title:
        title = pdf_path.stem

    author_raw = (md.get("author") or "").strip()
    authors: list[str] = []
    if author_raw:
        for part in re.split(r",| and ", author_raw):
            name = part.strip()
            if name:
                authors.append(name)
    if not authors:
        authors = _guess_authors_from_page(doc)

    return {
        "title": title,
        "authors": authors,
        "identifier": f"pdf:{pdf_path.name}",
        "source_url": None,
        "description": (md.get("subject") or "").strip()[:300],
    }


def _guess_title_from_page(doc: fitz.Document) -> str:
    if doc.page_count == 0:
        return ""
    best_size, best_text = 0.0, ""
    for block in _horizontal_text_blocks(doc[0]):
        for line in block.get("lines", []):
            texts, sizes = [], []
            for span in line.get("spans", []):
                t = span.get("text", "").strip()
                if t:
                    texts.append(t)
                    sizes.append(span["size"])
            if texts and sizes and max(sizes) > best_size:
                best_size = max(sizes)
                best_text = " ".join(texts)
    return best_text.strip()


def _guess_authors_from_page(doc: fitz.Document) -> list[str]:
    """Authors usually sit between the title (largest font) and the abstract.
    Not critical to get exactly right — the title screen and filename remain
    useful even when author extraction misses."""
    return []


# ---------------------------------------------------------------- font stats


def _detect_body_font_size(doc: fitz.Document) -> float:
    sizes: list[float] = []
    for page in doc:
        for block in _horizontal_text_blocks(page):
            for line in block.get("lines", []):
                for span in line.get("spans", []):
                    if span.get("text", "").strip():
                        sizes.append(round(span["size"], 1))
    if not sizes:
        return 10.0
    return Counter(sizes).most_common(1)[0][0]


# ---------------------------------------------------------------- page render


def _render_page(page: fitz.Page, body_size: float, assets_dir: Path) -> str:
    page_rect = page.rect
    all_blocks = page.get_text("dict").get("blocks", [])

    body_blocks: list[dict] = []
    footnote_blocks: list[dict] = []
    image_blocks: list[dict] = []

    for block in all_blocks:
        btype = block.get("type", 0)
        if btype == 1:
            image_blocks.append(block)
            continue
        if not _is_horizontal_text(block):
            continue
        if _is_header_or_footer(block, page_rect):
            continue
        if _is_page_number(block, page_rect):
            continue
        if not _block_has_substantive_text(block):
            continue
        if _is_footnote(block, page_rect, body_size):
            footnote_blocks.append(block)
        else:
            body_blocks.append(block)

    # Interleave image blocks into the body flow by vertical position.
    for img in image_blocks:
        body_blocks.append(img)

    ordered_body = _sort_reading_order(body_blocks, page_rect.width)
    ordered_notes = _sort_reading_order(footnote_blocks, page_rect.width)
    ordered_body = _merge_hyphen_split_blocks(ordered_body)

    parts: list[str] = []
    for block in ordered_body:
        if block.get("type") == 1:
            rendered = _render_image_block(block, assets_dir, page.number)
        else:
            rendered = _render_text_block(block, body_size)
        if rendered:
            parts.append(rendered)

    if ordered_notes:
        parts.append('<hr class="fn-rule" />')
        for block in ordered_notes:
            rendered = _render_text_block(block, body_size, force_footnote=True)
            if rendered:
                parts.append(rendered)
        parts.append('<hr class="fn-rule" />')

    return "\n".join(parts)


# ---------------------------------------------------------------- classifiers


def _horizontal_text_blocks(page: fitz.Page):
    for block in page.get_text("dict").get("blocks", []):
        if block.get("type") == 0 and _is_horizontal_text(block):
            yield block


def _is_horizontal_text(block: dict) -> bool:
    if block.get("type") != 0:
        return True
    for line in block.get("lines", []):
        d = line.get("dir", (1.0, 0.0))
        if abs(d[0] - 1.0) > 0.1 or abs(d[1]) > 0.1:
            return False
    return True


def _is_header_or_footer(block: dict, page_rect) -> bool:
    if block.get("type") != 0:
        return False
    bbox = block.get("bbox", [0, 0, 0, 0])
    y0, y1 = bbox[1], bbox[3]
    h = page_rect.height
    block_h = y1 - y0
    if block_h > h * 0.08:
        return False  # too tall to be a running header/footer
    if y1 < h * HEADER_MARGIN:
        return True
    if y0 > h * (1 - FOOTER_MARGIN):
        return True
    return False


def _is_page_number(block: dict, page_rect) -> bool:
    if block.get("type") != 0:
        return False
    text = _block_plain_text(block).strip()
    if not text or len(text) > PAGE_NUMBER_MAX_LEN:
        return False
    if not all(c.isdigit() or c in " .-/" for c in text):
        return False
    y0 = block.get("bbox", [0, 0, 0, 0])[1]
    return y0 > page_rect.height * 0.88


def _block_has_substantive_text(block: dict) -> bool:
    total = 0
    for line in block.get("lines", []):
        for span in line.get("spans", []):
            total += len(span.get("text", "").strip())
            if total >= MIN_BLOCK_CHARS:
                return True
    return False


def _block_plain_text(block: dict) -> str:
    parts: list[str] = []
    for line in block.get("lines", []):
        for span in line.get("spans", []):
            parts.append(span.get("text", ""))
    return " ".join(parts)


def _is_footnote(block: dict, page_rect, body_size: float) -> bool:
    """Footnote heuristic: small font AND anchored in the lower portion of the
    page. Requires both to avoid misclassifying image captions (small font,
    anywhere) or regular prose that happens to sit low on a short page."""
    if block.get("type") != 0:
        return False
    sizes = []
    for line in block.get("lines", []):
        for span in line.get("spans", []):
            if span.get("text", "").strip():
                sizes.append(span["size"])
    if not sizes:
        return False
    avg_size = statistics.mean(sizes)
    if avg_size > body_size * FOOTNOTE_SIZE_MAX:
        return False
    y0 = block.get("bbox", [0, 0, 0, 0])[1]
    return y0 > page_rect.height * FOOTNOTE_POSITION_MIN


# ---------------------------------------------------------------- reading order


def _merge_hyphen_split_blocks(blocks: list[dict]) -> list[dict]:
    """Stitch PyMuPDF blocks split by line-break hyphenation.

    PyMuPDF occasionally splits one paragraph into two blocks when the
    paragraph has mixed weights (e.g. SMALL-CAPS bold runs inside a regular
    paragraph — common in academic prose like "AUTOGENESIS PROTOCOL").
    If block N's final text ends with "-" and block N+1 starts with a letter
    continuing a word, merge N+1's content onto N."""
    out: list[dict] = []
    for block in blocks:
        if block.get("type") != 0 or not out or out[-1].get("type") != 0:
            out.append(block)
            continue
        prev = out[-1]
        if _block_trailing_hyphen(prev) and _block_leading_letter(block):
            # Strip the hyphen off the last span of prev's last line, then
            # fuse `block`'s first line into that same line (no line break →
            # no space added later). Remaining block lines append normally.
            prev_last_line = prev["lines"][-1]
            prev_last_span = prev_last_line["spans"][-1]
            prev_last_span["text"] = prev_last_span["text"].rstrip()[:-1]
            block_lines = block.get("lines", [])
            if block_lines:
                prev_last_line["spans"].extend(block_lines[0].get("spans", []))
                prev["lines"].extend(block_lines[1:])
            bx = list(prev["bbox"])
            bx[2] = max(bx[2], block["bbox"][2])
            bx[3] = max(bx[3], block["bbox"][3])
            prev["bbox"] = tuple(bx)
        else:
            out.append(block)
    return out


def _block_trailing_hyphen(block: dict) -> bool:
    lines = block.get("lines", [])
    if not lines:
        return False
    spans = lines[-1].get("spans", [])
    if not spans:
        return False
    last_text = spans[-1].get("text", "").rstrip()
    return last_text.endswith("-")


def _block_leading_letter(block: dict) -> bool:
    """True when the block's first span is a multi-character word fragment
    starting with a letter — the soft-hyphen continuation shape. A single
    leading letter implies an intentional typographic pattern (small-caps
    proper nouns etc.) and should NOT merge into the previous block."""
    lines = block.get("lines", [])
    if not lines:
        return False
    spans = lines[0].get("spans", [])
    if not spans:
        return False
    first_text = spans[0].get("text", "").lstrip()
    return len(first_text) > 1 and first_text[0].isalpha()


def _sort_reading_order(blocks: list[dict], page_width: float) -> list[dict]:
    if not blocks:
        return []
    midline = page_width / 2
    full_width_thresh = page_width * 0.6

    segments: list[tuple[str, list[dict]]] = []
    current: list[dict] = []
    for block in sorted(blocks, key=lambda b: b["bbox"][1]):
        x0, _, x1, _ = block["bbox"]
        if (x1 - x0) > full_width_thresh:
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
        left: list[dict] = []
        right: list[dict] = []
        for block in segment:
            x0, _, x1, _ = block["bbox"]
            ((left if (x0 + x1) / 2 < midline else right)).append(block)
        left.sort(key=lambda b: b["bbox"][1])
        right.sort(key=lambda b: b["bbox"][1])
        out.extend(left)
        out.extend(right)
    return out


# ---------------------------------------------------------------- text render


def _render_text_block(
    block: dict,
    body_size: float,
    force_footnote: bool = False,
) -> str:
    lines = block.get("lines", [])
    if not lines:
        return ""

    # 1. Gather per-line span lists with gap-based space fixing.
    line_specs: list[list[dict]] = []
    for line in lines:
        specs: list[dict] = []
        prev_x1: float | None = None
        prev_size: float | None = None
        for span in line.get("spans", []):
            text = span.get("text", "")
            if not text:
                continue
            bbox = span.get("bbox", [0.0, 0.0, 0.0, 0.0])
            x0, _, x1, _ = bbox
            size = span.get("size", 0.0) or 0.0
            flags = span.get("flags", 0)
            font_name = span.get("font", "") or ""

            # Insert a missing inter-span space if glyph positioning "ate" it.
            if prev_x1 is not None and prev_size:
                gap = x0 - prev_x1
                if gap > prev_size * SPACE_GAP_RATIO and specs:
                    last_text = specs[-1]["text"]
                    if last_text and not last_text[-1].isspace():
                        first = text[:1]
                        if first and not first.isspace() and first not in ",.;:)]}":
                            specs[-1]["text"] = last_text + " "
            prev_x1 = x1
            prev_size = size if size > 0 else prev_size

            specs.append(
                {
                    "text": text,
                    "size": size,
                    "bold": _looks_bold(flags, font_name),
                    "italic": _looks_italic(flags, font_name),
                    "super": bool(flags & FLAG_SUPERSCRIPT),
                    "mono": bool(flags & FLAG_MONOSPACE),
                }
            )
        if specs:
            line_specs.append(specs)

    if not line_specs:
        return ""

    # 2. Merge lines into a paragraph of spans, handling hard-wrap hyphenation.
    merged = _merge_line_specs(line_specs)
    if not merged:
        return ""

    # 3. Decide block tag.
    span_sizes = [s["size"] for s in merged if s["size"] > 0]
    avg_size = statistics.mean(span_sizes) if span_sizes else body_size
    ratio = avg_size / body_size if body_size > 0 else 1.0
    mostly_bold = _mostly_bold(merged)

    if force_footnote:
        tag, cls = "p", "footnote"
    elif ratio >= H1_RATIO:
        tag, cls = "h1", ""
    elif ratio >= H2_RATIO:
        tag, cls = "h2", ""
    elif ratio >= H3_RATIO and mostly_bold:
        tag, cls = "h3", ""
    elif ratio >= H3_RATIO and not _has_sentence_terminator(merged):
        # Slightly-enlarged short run with no sentence-ending punctuation →
        # likely a sub-heading (section title) even if not bold.
        tag, cls = "h3", ""
    else:
        tag, cls = "p", ""

    # 4. Render spans into HTML, coalescing consecutive same-style runs.
    inner = _spans_to_html(merged)
    attr = f' class="{cls}"' if cls else ""
    return f"<{tag}{attr}>{inner}</{tag}>"


def _merge_line_specs(line_specs: list[list[dict]]) -> list[dict]:
    """Flatten lines into a single span list, stitching hyphenation at wraps."""
    if not line_specs:
        return []
    out = list(line_specs[0])
    for specs in line_specs[1:]:
        # Figure out the concatenated last text of `out` so we can detect a
        # hyphenation break with a broken word like "compo-" -> "sition".
        if out:
            last = out[-1]
            trailing = last["text"].rstrip()
            # Stitch hyphenated line-wraps. A soft hyphen added for line
            # justification always continues with a multi-character fragment
            # ("compo-" → "sition", "PRO-" → "TOCOL"). A single-letter span
            # after a hyphen is almost always an intentional typographic
            # pattern ("AUTOGENESIS-A" + "GENT" = small-caps proper noun),
            # so we leave that hyphen intact.
            next_first_span = specs[0]["text"].lstrip() if specs else ""
            if (
                trailing.endswith("-")
                and len(next_first_span) > 1
                and next_first_span[0].isalpha()
            ):
                last["text"] = last["text"].rstrip()[:-1]
                out.extend(specs)
                continue
            if not last["text"].endswith(" "):
                last["text"] = last["text"] + " "
        out.extend(specs)
    return out


def _mostly_bold(specs: list[dict]) -> bool:
    total_chars = 0
    bold_chars = 0
    for s in specs:
        n = len(s["text"])
        total_chars += n
        if s["bold"]:
            bold_chars += n
    if not total_chars:
        return False
    return bold_chars / total_chars >= 0.6


def _has_sentence_terminator(specs: list[dict]) -> bool:
    joined = "".join(s["text"] for s in specs).rstrip()
    return joined.endswith((".", "!", "?", ":"))


def _spans_to_html(specs: list[dict]) -> str:
    """Coalesce consecutive spans with identical styling to keep tag noise down."""
    # Collapse runs of identical styling.
    runs: list[tuple[dict, str]] = []
    current_style: dict | None = None
    buffer: list[str] = []
    for s in specs:
        style = {
            "bold": s["bold"],
            "italic": s["italic"],
            "super": s["super"],
            "mono": s["mono"],
        }
        if style == current_style:
            buffer.append(s["text"])
        else:
            if current_style is not None:
                runs.append((current_style, "".join(buffer)))
            current_style = style
            buffer = [s["text"]]
    if current_style is not None:
        runs.append((current_style, "".join(buffer)))

    parts: list[str] = []
    for style, text in runs:
        escaped = html.escape(text)
        if style["super"]:
            escaped = f"<sup>{escaped}</sup>"
        if style["mono"]:
            escaped = f"<code>{escaped}</code>"
        if style["italic"]:
            escaped = f"<em>{escaped}</em>"
        if style["bold"]:
            escaped = f"<strong>{escaped}</strong>"
        parts.append(escaped)
    return "".join(parts)


# ---------------------------------------------------------------- font helpers


_BOLD_NAME = re.compile(r"(bold|black|heavy|semibold|demibold)", re.IGNORECASE)
_ITALIC_NAME = re.compile(r"(italic|oblique)", re.IGNORECASE)


def _looks_bold(flags: int, font_name: str) -> bool:
    if flags & FLAG_BOLD:
        return True
    return bool(_BOLD_NAME.search(font_name or ""))


def _looks_italic(flags: int, font_name: str) -> bool:
    if flags & FLAG_ITALIC:
        return True
    return bool(_ITALIC_NAME.search(font_name or ""))


# ---------------------------------------------------------------- image render


def _render_image_block(block: dict, assets_dir: Path, page_num: int) -> str:
    img_bytes = block.get("image")
    if not img_bytes:
        return ""
    ext = block.get("ext") or "png"
    idx = len(list(assets_dir.iterdir())) + 1
    filename = f"pdf_p{page_num + 1:03d}_{idx:03d}.{ext}"
    (assets_dir / filename).write_bytes(img_bytes)
    return f'<figure><img src="{filename}" alt="" /></figure>'
