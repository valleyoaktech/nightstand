# CLAUDE.md — guidance for future Claude Code sessions on Nightstand

This file captures context that isn't obvious from the code and invariants
that shouldn't be regressed. Read [README.md](README.md) first for the
user-facing overview; this document covers engineering decisions and
subtle bugs that were non-trivial to fix.

## What this project is

Nightstand converts web articles and born-digital / scanned PDFs into
Kindle-friendly EPUB 3, then emails them via Gmail SMTP to a Send-to-Kindle
address. Primary user: the repo author, who uses it to replace bedtime
doomscrolling with reading.

**Output quality is the point, not feature breadth.** When adding features,
the bar is whether they improve the on-device reading experience for
academic papers or longform articles — not whether they check a box.

## Branding convention

- **UI strings, user-facing docs, README**: use "e-reader" (generic).
- **Source code identifiers and API references**: `@kindle.com`, `KINDLE_EMAIL`,
  `send_to_kindle()`, `Send-to-Kindle`, Amazon help URLs all stay verbatim —
  they refer to specific Amazon services/endpoints.
- Package name is `nightstand` (formerly `kindletools`). Don't mix.

## Architecture (high level)

```
detect → extract (arxiv | pdf_fast | marker | web) → transforms → packager → validator → delivery
```

Key files:

- [`nightstand/sources/pdf_fast.py`](nightstand/sources/pdf_fast.py) — pure PyMuPDF extraction for born-digital PDFs. **This is the default and right choice for nearly all PDFs.** Handles 2-column reading order, bullet-list splitting, inline footnote matching, display-equation detection, figure-region rasterization, running-header deduplication, gap-based space recovery, hyphenation stitching.
- [`nightstand/sources/marker.py`](nightstand/sources/marker.py) — Marker ML pipeline. **Opt-in only** (via UI checkbox or `USE_MARKER=1`). Heavy (~1.5 GB PyTorch), slow on CPU, only needed for scanned PDFs. Auto-falls-back to CPU if MPS kernel bug fires.
- [`nightstand/sources/arxiv.py`](nightstand/sources/arxiv.py) — preferred for arXiv URLs. Tries `arxiv.org/html/<id>` (LaTeXML) across versions.
- [`nightstand/sources/web.py`](nightstand/sources/web.py) — Defuddle if installed, else Trafilatura. Trafilatura emits its own TEI-like XML (`<graphic>`, `<head>` for headings, `<list>`, `<item>`, etc.) — `_normalize_trafilatura_soup()` remaps these to HTML5.
- [`nightstand/transforms/footnotes.py`](nightstand/transforms/footnotes.py) — emits hr/p/hr inline block AND `<aside epub:type="footnote">` for native popups.
- [`nightstand/transforms/math.py`](nightstand/transforms/math.py) — two-stage: TeX delimiter pre-pass (`latex2mathml` → `<math>`) + mjpage MathML → SVG. Gracefully degrades without mjpage.
- [`nightstand/transforms/images.py`](nightstand/transforms/images.py) — resolves srcset/lazy, downloads, recompresses, caps at 900px.
- [`nightstand/transforms/typography.py`](nightstand/transforms/typography.py) — the "sanitize for EPUB" stage. Strips scripts, adds xmlns on foreign content, unwraps phrasing elements holding blocks, prunes dead fragment hrefs, promotes scheme-less URLs.
- [`nightstand/packager.py`](nightstand/packager.py) — `ebooklib` + the E999 checklist. **Contains `_RawEpubHtml` — don't remove** (see invariants below).
- [`nightstand/validator.py`](nightstand/validator.py) — `epubcheck` subprocess, hard-fails on errors.

## Invariants / non-obvious bugs already fixed

These are footguns that took real debugging. Don't revert them.

### 1. `_RawEpubHtml` bypasses ebooklib's content reparse

ebooklib's `EpubHtml.get_content()` parses stored content with
`lxml.html.HTMLParser` (which lowercases every attribute name) and
re-serializes. That destroys case-sensitive SVG attrs (`viewBox`,
`preserveAspectRatio`, etc.) — math expressions then render as blank boxes
on Kindle. We subclass `EpubHtml` to write our bytes verbatim. **If you
switch EPUB libraries or remove this subclass, SVG math will silently
break.** Verification: convert any arXiv paper and confirm `viewBox` (not
`viewbox`) in the zipped content.xhtml.

### 2. `xmlns:xlink` / `xlink:href` regex post-fix in packager

html5lib's etree serializer drops the `xmlns:` prefix from xlink
declarations and strips `xlink:` from `<use xlink:href>`. SVG 1.1-era
renderers (including Kindle) then draw nothing. `_restore_svg_xlink()`
reapplies both. Don't remove.

### 3. html5lib (not lxml) for parsing mjpage output

lxml lowercases all attributes. Must use `BeautifulSoup(..., "html5lib")`
to parse mjpage's SVG-containing HTML, or you'll corrupt `viewBox` etc.
See `transforms/math.py`.

### 4. Hyphenation stitching rule: continuation must be multi-char

In `pdf_fast.py`: a hyphenated line wrap like `"PRO-"` / `"TOCOL"` should
be stitched to `"PROTOCOL"`. A real hyphen in a small-caps word like
`"AUTOGENESIS-"` / `"A"` / `"GENT"` should be preserved as
`"AUTOGENESIS-AGENT"`. The differentiator that works: **stitch only when
the span after the hyphen is multi-character**. Single-char continuation
indicates small-caps / intentional hyphen. This handles both within-block
and across-block merges (`_merge_line_specs` and
`_merge_hyphen_split_blocks`).

### 5. Footnote classifier must require leading digit-then-space/letter

Size + position alone flags too many things (subsection headings like
`"3.1.2. INFRASTRUCTURE SERVICES"` in small-caps, numbered equations
`"rτ = (…), (3)"`). The regex `^\d+(?:\s|[A-Za-z])` in `_is_footnote`
excludes those.

### 6. Running-header detection is repeat-based, not position-based

A section heading may sit at 6% from top on some pages; a running header
sits at 6% from top on **every** page with identical text. The detector
in `pdf_fast.py` requires ≥ 3 pages with the same top-region text before
dropping. Don't raise the position threshold alone — it kills section
titles that happened to land near page tops.

### 7. Display-equation detection is font-based, not content-based

`_is_display_equation` requires >50% of chars in CM*/math fonts AND total
length < 120 chars. Long math-heavy blocks (algorithm pseudocode) stay
as regular paragraphs. Don't relax the length cap.

### 8. Marker subprocess must find binaries via sys.executable

User runs the server without activating the venv. `_marker_bin()` looks
for `marker_single` next to `sys.executable` first, then PATH. Any new
subprocess calls should follow the same pattern — also copy the venv
`bin/` directory into `env["PATH"]` if the subprocess spawns children.

### 9. MPS → CPU fallback in Marker wrapper

Surya's layout model crashes on MPS with some page sizes (`index … out
of bounds`). The marker wrapper runs once without `TORCH_DEVICE` set;
on failure, retries with `TORCH_DEVICE=cpu`. If the user explicitly sets
`TORCH_DEVICE`, we honour it with no retry.

## Testing

```bash
# Full smoke suite — arXiv URL + local PDF via fast path + epubcheck.
./.venv/bin/python tests/smoke_test.py

# Claude credential check (works with both API key and OAuth token).
./.venv/bin/python tests/check_claude_creds.py
```

`tests/fixtures/2604.15034v1.pdf` is the canonical academic-paper fixture
(born-digital, 24 pages, two columns, math, tables, figures).

## Run

```bash
./.venv/bin/uvicorn nightstand.app:app --reload
# http://127.0.0.1:8000
```

User runs without activating the venv. Don't assume PATH. Any log
messages surface in the browser via the SSE job stream.

## Amazon / Send-to-Kindle gotchas (known, don't re-discover)

- **E999** = silent `epubcheck` failure on Amazon's converter. Our
  packager + validator pipeline catches these pre-delivery.
- **Verify step** fires on every send, 2FA-style. Can be suppressed
  temporarily by editing the `@kindle.com` address prefix. Rotates.
- **Archiving must be on** at Amazon settings or docs vanish.
- **Per-device delivery**: each `@kindle.com` address targets one
  device. Other devices require manual "Deliver to Device".
- **Approved senders**: `GMAIL_ADDRESS` must be on Amazon's approved list
  or the email is silently dropped.

## Things not yet built (candidate roadmap)

- Numbered-list (`1. / 2. / 3.`) splitting in `pdf_fast.py` — currently
  only bullet lists are split. Same pattern, different marker.
- Table rasterization as a fallback for tables wider than N columns —
  currently tables render as reflowing text.
- Multi-device delivery (email to several `@kindle.com` addresses at once).
- CLI entry point (`nightstand convert <url>`) — pyproject previously had
  a stub; removed because it pointed to a nonexistent `cli.py`. Worth
  adding if the user asks.
- Automatic `@kindle.com` address rotation to keep verify suppressed.

## Work preferences

Brandon (repo author) wants concise, diagnostic answers. When something
breaks, first hypothesis should be backed by evidence (run a small
script, grep the code, read the actual output), not speculation. He'll
push back hard on hand-wavy "it could be X or Y" responses.
