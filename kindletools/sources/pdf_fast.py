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
        running_headers = _detect_running_headers(doc)
        log(
            f"pdf_fast: {doc.page_count} pages, body font {body_size:.1f}pt, "
            f"{len(running_headers)} running header(s)/footer(s) detected"
        )

        assets_dir = workdir / "pdf_fast_assets"
        assets_dir.mkdir(parents=True, exist_ok=True)

        html_parts: list[str] = []
        for page in doc:
            html_parts.append(
                _render_page(page, body_size, assets_dir, running_headers)
            )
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


# ---------------------------------------------------------------- running headers


def _detect_running_headers(doc: fitz.Document) -> set[str]:
    """Find block texts that repeat at the top or bottom of multiple pages.
    These are running headers/footers (paper title, journal name, section
    name, etc.) that would otherwise bleed into the body flow once per page.
    Requires ≥ 3 occurrences so a section heading appearing near the top on
    two consecutive pages doesn't get dropped."""
    counts: Counter[str] = Counter()
    for page in doc:
        ph = page.rect.height
        for b in page.get_text("dict").get("blocks", []):
            if b.get("type") != 0:
                continue
            bbox = b.get("bbox", [0, 0, 0, 0])
            y0, y1 = bbox[1], bbox[3]
            is_top = y1 < ph * 0.10
            is_bot = y0 > ph * 0.90
            if not (is_top or is_bot):
                continue
            text = _running_header_key(b)
            if text:
                counts[text] += 1
    threshold = max(3, doc.page_count // 3) if doc.page_count >= 6 else 3
    return {t for t, c in counts.items() if c >= threshold and c >= 3}


def _running_header_key(block: dict) -> str:
    """Normalized signature for running-header repeat detection."""
    text = _block_plain_text(block).strip()
    text = " ".join(text.split())  # collapse internal whitespace
    if not text or len(text) > 200:
        return ""
    return text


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


def _render_page(
    page: fitz.Page,
    body_size: float,
    assets_dir: Path,
    running_headers: set[str] | None = None,
) -> str:
    page_rect = page.rect
    all_blocks = page.get_text("dict").get("blocks", [])
    running_headers = running_headers or set()

    figure_regions = _detect_figure_regions(page)

    body_blocks: list[dict] = []
    footnote_blocks: list[dict] = []

    # Stable identity so we can attach footnotes to a block even after sort
    # and hyphen-merge operations move it around.
    for i, block in enumerate(all_blocks):
        block["_key"] = (page.number, i)

    for block in all_blocks:
        btype = block.get("type", 0)
        if btype == 1:
            # Raster images are handled as part of figure regions below
            continue
        if not _is_horizontal_text(block):
            continue
        if _is_header_or_footer(block, page_rect):
            continue
        if _is_page_number(block, page_rect):
            continue
        if _running_header_key(block) in running_headers:
            continue
        if not _block_has_substantive_text(block):
            continue
        if _block_inside_any(block, figure_regions):
            # Text that falls inside a figure region (axis labels, legends,
            # captions co-located with the figure) is captured in the raster.
            continue
        if _is_footnote(block, page_rect, body_size):
            footnote_blocks.append(block)
        else:
            body_blocks.append(block)

    # Absorb nearby "Figure N:" / "Table N:" caption blocks into the region
    # so they rasterize together and don't get orphaned above or below it.
    extended_regions: list[fitz.Rect] = []
    for region in figure_regions:
        caption = _find_caption_block(region, body_blocks)
        if caption is not None:
            body_blocks.remove(caption)
            region = region | fitz.Rect(*caption["bbox"])
        extended_regions.append(region)

    # Turn figures into pseudo-blocks so reading-order sort can place them.
    for region in extended_regions:
        body_blocks.append(
            {
                "type": "figure",
                "bbox": (region.x0, region.y0, region.x1, region.y1),
                "_region": region,
            }
        )

    ordered_body = _sort_reading_order(body_blocks, page_rect.width)
    ordered_body = _merge_hyphen_split_blocks(ordered_body)
    ordered_notes = _sort_reading_order(footnote_blocks, page_rect.width)

    attached, unmatched_notes = _match_footnotes(
        ordered_body, ordered_notes, body_size
    )

    parts: list[str] = []
    for block in ordered_body:
        btype = block.get("type")
        if btype == "figure":
            rendered = _render_figure(page, block["_region"], assets_dir)
        else:
            rendered = _render_text_block(block, body_size)
        if rendered:
            parts.append(rendered)

        # Emit inline footnotes (hr + italic serif block + hr) right after
        # the paragraph that contained their reference marker.
        key = block.get("_key")
        if key is not None and key in attached:
            parts.append('<hr class="fn-rule" />')
            for fn in attached[key]:
                fn_html = _render_text_block(fn, body_size, force_footnote=True)
                if fn_html:
                    parts.append(fn_html)
            parts.append('<hr class="fn-rule" />')

    # Any footnote whose marker we couldn't match drops out at end-of-page —
    # better than silently losing it.
    if unmatched_notes:
        parts.append('<hr class="fn-rule" />')
        for fn in unmatched_notes:
            rendered = _render_text_block(fn, body_size, force_footnote=True)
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


_FOOTNOTE_HEAD = re.compile(r"^\d+(?:\s|[A-Za-z])")


def _is_footnote(block: dict, page_rect, body_size: float) -> bool:
    """Footnote heuristic: small font, anchored in the lower portion of the
    page, AND starts with the "<digit><space-or-letter>" pattern that every
    numbered footnote shares. The last check is what separates a real
    footnote from lookalikes that share the size+position profile:

      "3.1.2. INFRASTRUCTURE SERVICES" — subsection heading (digit + ".")
      "rτ = (Cτ, Mτ, Aτ), (3)"        — numbered equation (not digit-start)
      "1. Algorithm does ..."          — numbered list item (digit + ".")
    """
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
    if y0 <= page_rect.height * FOOTNOTE_POSITION_MIN:
        return False
    head = _block_plain_text(block).lstrip()[:32]
    return bool(_FOOTNOTE_HEAD.match(head))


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


_BULLET_CHARS = ("•", "▪", "●", "◦", "‣", "⁃")

# LaTeX math font prefixes. Papers typeset with LaTeX use Computer Modern
# (CM*) for equations; some use STIX, XITS, or OpenType math fonts. A block
# dominated by these prefixes is almost certainly a display equation.
_MATH_FONT_PREFIXES = (
    "CM", "MSAM", "MSBM", "STIX", "XITS",
    "LMMath", "MTMI", "MTSY", "TeX-cmr",
)

# Display-equation size bound. Short blocks (typical a few dozen chars) where
# most content is math-font are equations; long math-heavy blocks are usually
# algorithm pseudocode, where we want normal paragraph layout.
_EQUATION_MAX_CHARS = 120

_EQ_NUM_PATTERN = re.compile(r"\((\d+[a-z]?)\)\s*$")


def _render_text_block(
    block: dict,
    body_size: float,
    force_footnote: bool = False,
) -> str:
    lines = block.get("lines", [])
    if not lines:
        return ""

    # Bullet-list splitting. PyMuPDF returns a whole bulleted list as a single
    # block with each item's opening line starting with "•". Render those as a
    # <ul> with one <li> per item so they don't mash into one paragraph.
    if not force_footnote:
        bullet_starts = _find_bullet_starts(lines)
        if len(bullet_starts) >= 2:
            return _render_bullet_list(block, body_size, bullet_starts)

    is_equation, eq_num = (
        (False, None) if force_footnote else _is_display_equation(block)
    )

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
    elif is_equation:
        tag, cls = "p", "equation"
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

    # Pull the trailing "(N)" equation-number out into its own span so CSS
    # can right-float it like the original PDF layout.
    if is_equation and eq_num:
        escaped = html.escape(eq_num)
        idx = inner.rfind(escaped)
        if idx >= 0:
            inner = (
                inner[:idx].rstrip()
                + f'<span class="eq-num">{escaped}</span>'
                + inner[idx + len(escaped):]
            )

    attr = f' class="{cls}"' if cls else ""
    return f"<{tag}{attr}>{inner}</{tag}>"


def _is_display_equation(block: dict) -> tuple[bool, str | None]:
    """Detect a short block dominated by LaTeX math fonts — the fingerprint
    of a numbered display equation. Returns (True, "(N)") when we can also
    extract a trailing equation number like "(3)" or "(5a)"."""
    if block.get("type") != 0:
        return (False, None)
    math_chars = 0
    total_chars = 0
    for line in block.get("lines", []):
        for span in line.get("spans", []):
            text = span.get("text", "").strip()
            if not text:
                continue
            total_chars += len(text)
            font = span.get("font", "") or ""
            if any(font.startswith(p) for p in _MATH_FONT_PREFIXES):
                math_chars += len(text)
    if total_chars == 0 or total_chars > _EQUATION_MAX_CHARS:
        return (False, None)
    if math_chars / total_chars < 0.5:
        return (False, None)
    plain = _block_plain_text(block).rstrip()
    m = _EQ_NUM_PATTERN.search(plain)
    eq_num = f"({m.group(1)})" if m else None
    return (True, eq_num)


def _find_bullet_starts(lines: list[dict]) -> list[int]:
    """Return indices of lines whose first non-empty span starts with a bullet
    character. Used to split a PyMuPDF bullet-list block into <li> items."""
    out: list[int] = []
    for i, line in enumerate(lines):
        for span in line.get("spans", []):
            text = span.get("text", "").lstrip()
            if not text:
                continue
            if text[0] in _BULLET_CHARS:
                out.append(i)
            break
    return out


def _render_bullet_list(
    block: dict,
    body_size: float,
    bullet_starts: list[int],
) -> str:
    """Split a PyMuPDF bullet-list block into one sub-block per bullet item
    and render as <ul><li>…</li>…</ul>. The leading bullet glyph gets stripped
    from each sub-block so it doesn't appear twice (once from the bullet
    character itself, once from the <li>'s default list-style marker)."""
    lines = block["lines"]
    items_html: list[str] = []
    for k, start in enumerate(bullet_starts):
        end = bullet_starts[k + 1] if k + 1 < len(bullet_starts) else len(lines)
        item_lines = _strip_leading_bullet(lines[start:end])
        pseudo = {
            "type": 0,
            "bbox": block.get("bbox", (0, 0, 0, 0)),
            "lines": item_lines,
        }
        rendered = _render_text_block(pseudo, body_size)
        if not rendered:
            continue
        inner = _strip_wrapping_p(rendered)
        items_html.append(f"<li>{inner}</li>")
    if not items_html:
        return ""
    return f"<ul>{''.join(items_html)}</ul>"


def _strip_leading_bullet(item_lines: list[dict]) -> list[dict]:
    """Remove the bullet character (+ following whitespace) from the first
    non-empty span of the first line. Shallow-copies so callers' lines aren't
    mutated."""
    if not item_lines:
        return item_lines
    first_line = item_lines[0]
    spans = first_line.get("spans", [])
    if not spans:
        return item_lines
    new_spans: list[dict] = []
    stripped = False
    for span in spans:
        if stripped:
            new_spans.append(span)
            continue
        text = span.get("text", "")
        m = re.match(r"^[\s•▪●◦‣⁃]+", text)
        if m:
            new_text = text[m.end():]
            if new_text:
                new_spans.append({**span, "text": new_text})
            stripped = True
        elif text.strip():
            new_spans.append(span)
            stripped = True
        else:
            new_spans.append(span)
    new_first = {**first_line, "spans": new_spans}
    return [new_first] + list(item_lines[1:])


def _strip_wrapping_p(html_str: str) -> str:
    """Peel an outer <p>…</p> wrapper so the inner content can live inside
    a <li> without nested-paragraph noise. Headings (unlikely inside a list)
    pass through unchanged."""
    s = html_str.strip()
    if s.startswith("<p>") and s.endswith("</p>"):
        return s[3:-4]
    if s.startswith("<p ") and s.endswith("</p>"):
        close = s.index(">") + 1
        return s[close:-4]
    return html_str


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


# ---------------------------------------------------------------- footnotes


def _match_footnotes(
    ordered_body: list[dict],
    ordered_notes: list[dict],
    body_size: float,
) -> tuple[dict, list[dict]]:
    """Match each footnote block to the body block that contains its reference
    marker. Returns (attached, unmatched) where:
      - attached: {body_block_key: [footnote_block, ...]} (render order)
      - unmatched: list of footnote blocks with no resolvable marker

    Markers are scanned in reading order so that the Nth occurrence of "1"
    pairs with the Nth footnote starting with "1" — covers pages that reuse
    the same marker (e.g. separate author-affiliation and body-text notes).
    """
    marker_pool: list[tuple[tuple, str]] = []  # [(body_key, marker_num)]
    for block in ordered_body:
        if block.get("type") != 0:
            continue
        for m in _scan_marker_numbers(block, body_size):
            key = block.get("_key")
            if key is not None:
                marker_pool.append((key, m))

    attached: dict = {}
    unmatched: list[dict] = []
    for fn in ordered_notes:
        num = _footnote_leading_number(fn)
        if not num:
            unmatched.append(fn)
            continue
        matched = False
        for i, (key, m) in enumerate(marker_pool):
            if m == num:
                attached.setdefault(key, []).append(fn)
                marker_pool.pop(i)
                matched = True
                break
        if not matched:
            unmatched.append(fn)
    return attached, unmatched


def _scan_marker_numbers(block: dict, body_size: float) -> list[str]:
    """Digit spans that look like footnote reference markers: either marked
    with the superscript flag, or noticeably smaller than body text. Numbers
    like "2024" in a citation are excluded by the size/flag check."""
    out: list[str] = []
    for line in block.get("lines", []):
        for span in line.get("spans", []):
            text = span.get("text", "").strip()
            if not text.isdigit():
                continue
            flags = span.get("flags", 0)
            size = span.get("size", 0.0)
            is_super = bool(flags & FLAG_SUPERSCRIPT)
            is_small = size > 0 and size <= body_size * 0.75
            if is_super or is_small:
                out.append(text)
    return out


def _footnote_leading_number(block: dict) -> str | None:
    """Pull the leading digit sequence off a footnote block. Academic papers
    almost always format a footnote as "N<space>content" where N is the
    matching marker number."""
    for line in block.get("lines", []):
        for span in line.get("spans", []):
            text = span.get("text", "").strip()
            if not text:
                continue
            # The digit may be the whole first span, or the first few chars
            # of a combined span like "1Unless otherwise...".
            if text.isdigit():
                return text
            import re as _re
            m = _re.match(r"(\d+)\b", text)
            if m:
                return m.group(1)
            return None
    return None


# ---------------------------------------------------------------- figures


# Minimum half-dimension (in pt) for a drawing to be considered a figure
# candidate. Decorative section rules are long but very thin (1–2 pt); this
# filter drops them without losing real figure components.
MIN_DRAWING_DIM = 10
# Min final-cluster dimension (drops single-line residues)
MIN_REGION_DIM = 40
# Gap (pt) used to merge nearby figure fragments into one region
CLUSTER_GAP = 25
# Render resolution for figure rasters (DPI)
FIGURE_DPI = 150
# Max vertical gap (pt) between figure and candidate caption block
CAPTION_MAX_GAP = 25


def _detect_figure_regions(page: fitz.Page) -> list[fitz.Rect]:
    """Find figure regions on the page by clustering vector drawings and
    embedded raster images. Returns a list of bounding rects, each of which
    should be rasterized as a single figure image.

    Why drawings and not just `page.get_images()`: most academic-paper figures
    are vector (matplotlib SVG-like, TikZ output), not raster. Those don't
    appear in image blocks at all. A real figure typically produces dozens of
    drawing items in a tight cluster — many short lines, curves, filled
    shapes — that can be merged into one rectangle by simple proximity.
    """
    candidates: list[fitz.Rect] = []

    for drawing in page.get_drawings():
        r = drawing.get("rect")
        if r is None:
            continue
        if r.width < MIN_DRAWING_DIM or r.height < MIN_DRAWING_DIM:
            continue
        candidates.append(fitz.Rect(r))

    for block in page.get_text("dict").get("blocks", []):
        if block.get("type") != 1:
            continue
        bbox = block.get("bbox", (0, 0, 0, 0))
        w = bbox[2] - bbox[0]
        h = bbox[3] - bbox[1]
        if w < MIN_DRAWING_DIM or h < MIN_DRAWING_DIM:
            continue
        candidates.append(fitz.Rect(*bbox))

    if not candidates:
        return []
    regions = _cluster_rects(candidates, CLUSTER_GAP)
    return [r for r in regions if r.width >= MIN_REGION_DIM and r.height >= MIN_REGION_DIM]


def _cluster_rects(rects: list[fitz.Rect], max_gap: float) -> list[fitz.Rect]:
    """Iteratively merge rectangles whose bounding boxes lie within `max_gap`
    of each other in both axes, using bbox union."""
    merged = [fitz.Rect(r) for r in rects]
    changed = True
    while changed:
        changed = False
        for i in range(len(merged)):
            for j in range(i + 1, len(merged)):
                if _rects_close(merged[i], merged[j], max_gap):
                    merged[i] = merged[i] | merged[j]
                    merged.pop(j)
                    changed = True
                    break
            if changed:
                break
    return merged


def _rects_close(a: fitz.Rect, b: fitz.Rect, max_gap: float) -> bool:
    x_gap = max(0.0, max(a.x0, b.x0) - min(a.x1, b.x1))
    y_gap = max(0.0, max(a.y0, b.y0) - min(a.y1, b.y1))
    return x_gap <= max_gap and y_gap <= max_gap


def _block_inside_any(block: dict, regions: list[fitz.Rect]) -> bool:
    if not regions:
        return False
    bbox = fitz.Rect(*block.get("bbox", (0, 0, 0, 0)))
    for region in regions:
        if region.contains(bbox):
            return True
    return False


_CAPTION_PREFIX = re.compile(r"^(figure|fig\.?|table)\s*\d", re.IGNORECASE)


def _find_caption_block(region: fitz.Rect, body_blocks: list[dict]) -> dict | None:
    """Find a body block immediately below `region` that begins with
    'Figure N' / 'Table N' (common academic caption shape)."""
    best = None
    best_gap = CAPTION_MAX_GAP
    for block in body_blocks:
        if block.get("type") != 0:
            continue
        bbox = block.get("bbox", (0, 0, 0, 0))
        # Must overlap the region horizontally to be related
        if bbox[2] < region.x0 or bbox[0] > region.x1:
            continue
        gap = bbox[1] - region.y1
        if gap < 0 or gap > best_gap:
            continue
        head = _block_plain_text(block).lstrip()[:32]
        if _CAPTION_PREFIX.match(head):
            best = block
            best_gap = gap
    return best


def _render_figure(
    page: fitz.Page,
    region: fitz.Rect,
    assets_dir: Path,
) -> str:
    """Rasterize the region as a PNG and emit <figure><img/></figure>."""
    try:
        zoom = FIGURE_DPI / 72.0
        matrix = fitz.Matrix(zoom, zoom)
        pix = page.get_pixmap(matrix=matrix, clip=region, alpha=False)
    except Exception:
        return ""
    idx = len([p for p in assets_dir.iterdir() if p.suffix == ".png"]) + 1
    filename = f"pdf_fig_p{page.number + 1:03d}_{idx:03d}.png"
    pix.save(str(assets_dir / filename))
    return f'<figure><img src="{filename}" alt="" /></figure>'
