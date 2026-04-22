<p align="center">
  <img src="./nightstand.png" alt="Nightstand logo" width="260">
</p>

<h1 align="center">Nightstand</h1>

<p align="center"><strong>Web articles and PDFs → your e-reader. For the nightstand, not the
timeline.</strong></p>

Convert academic PDFs and web articles into clean, e-reader-friendly EPUB 3 files, then email them
to your device. A healthier reading diet before bed or on the road — no doomscrolling required.

## Why this exists

Reading PDFs on an e-reader is a terrible experience by default. Academic papers are typeset for
letter-sized paper in two columns, and when you drop that onto a 7 inch e-ink screen the options are
squinting at 5pt type or panning around a PDF viewer one quadrant at a time. Every DIY conversion
tool I tried either silently failed with Amazon's cryptic errors, stripped the math and figures, or
took an hour per paper on CPU. I built Nightstand because I wanted to stop reaching for my phone and
doomscrolling at bedtime. If the alternative was going to stick, the reading experience had to be
Actually Good: single-column reflow, real typography, preserved math and figures, in my Kindle
library within a minute. Nightly reading habits and mental health agre greatly improved.

Additional note: Great works of literature are also worth reading, now more than ever! Let me know
if you have any recommendations. I'm happy to share mine too.

---

## Features

- **Born-digital academic PDFs** convert in **2–5 seconds** via PyMuPDF — no OCR, no ML, no
    GPU. Two-column layouts flatten into reading order; figures are rasterized as full-width images;
    equations are recognized and centered with their `(N)` labels right-floated.
- **arXiv papers** are fetched via `arxiv.org/html/<id>` (LaTeXML source) when available, giving you
    real semantic MathML, native-resolution figures, and proper `<footnote>` structure — no
    extraction guesswork.
- **Scanned PDFs** fall back to [Marker](https://github.com/datalab-to/marker) with LLM augmentation
    (Claude API or OAuth token). Opt-in via `USE_MARKER=1` or a UI checkbox.
- **Web articles** extract via [Trafilatura](https://trafilatura.readthedocs.io/) with
    [Defuddle](https://github.com/kepano/defuddle) as an optional higher-quality frontend.
- **Footnotes** land inline, right after the paragraph that referenced them — sandwiched between
    horizontal rules in a distinct serif italic, *and* emitted as EPUB 3 `<aside
    epub:type="footnote">` so native popup-on-tap works.
- **Images** are resolved, downloaded, recompressed to grayscale JPEG, capped at 900 px wide, and
    wrapped in `<figure>` with any adjacent caption.
- **Math** is rendered to inline SVG via [MathJax](https://www.mathjax.org/) when `mjpage` is
    available; raw `$…$` / `\(…\)` TeX in blog posts is first converted to MathML via
    `latex2mathml`. SVG output has all case-sensitive attributes (`viewBox`, `xmlns:xlink`,
    `xlink:href`) preserved so e-reader SVG renderers actually draw the glyphs.
- **Every output is `epubcheck`-clean** before delivery — the E999 checklist is enforced in code:
    - `<dc:language>en</dc:language>`
    - unique `id`-bearing `<dc:creator>` per author
    - `<meta property="dcterms:modified">`
    - cover image (auto-generated if missing)
    - ASCII-safe filename
    - no external stylesheet refs, no `<script>`, no `javascript:` hrefs
    - no Type-1 fonts
- **Gmail SMTP delivery** to Amazon's `@kindle.com` address or any e-reader service with an email-in
    interface — the doc lands in your library automatically (after Amazon's one-click verify, which
    you'll get used to).

---

## Install

### Prerequisites

**Required:**

```bash
# Python 3.11+, standard venv
python3 -m venv .venv
source .venv/bin/activate
pip install -e .

# epubcheck — validates EPUB 3 output before delivery
brew install epubcheck         # macOS
# or on Linux: apt install epubcheck / download from https://github.com/w3c/epubcheck
```

**Optional enhancements** (pipeline degrades gracefully without these):

```bash
# MathJax-node-page — renders MathML to crisp SVG for arXiv/web math.
# Without it, MathML is passed through (fine on modern e-reader firmware).
npm install -g mathjax-node-page

# Defuddle — higher-fidelity web article extraction.
# Without it, the built-in Trafilatura fallback handles web URLs.
npm install -g defuddle-cli

# Marker — only needed for scanned PDFs (OCR). ~1.5 GB with PyTorch.
# Born-digital PDFs use the fast PyMuPDF path by default, no Marker required.
pip install -e .[marker]
```

### Configure

```bash
cp .env.example .env
# Edit .env with your credentials
```

`.env` fields:

| Variable | Purpose |
|---|---|
| `GMAIL_ADDRESS` | Gmail address that will SMTP-send docs to your e-reader's email-in address. Must be on Amazon's Approved Senders list if delivering to Kindle. |
| `GMAIL_APP_PASSWORD` | [Gmail app password](https://myaccount.google.com/apppasswords) (not your account password). |
| `KINDLE_EMAIL` | Your e-reader's Send-to-Kindle address (`name_abc123@kindle.com`) — see [Amazon Manage Your Content → Preferences](https://www.amazon.com/hz/mycd/myx#/home/settings/payment). |
| `OUTPUT_DIR` | Where EPUBs are written. Defaults to `./output`. |
| `ANTHROPIC_API_KEY` | Optional. Claude API key for Marker's `--use_llm` augmentation. |
| `ANTHROPIC_OAUTH_TOKEN` | Optional. Claude Pro/Teams OAuth token (`sk-ant-oat01-...` from `claude setup-token`). Takes precedence over the API key if both are set. |
| `MARKER_LLM_MODEL` | Claude model for Marker. Defaults to `claude-sonnet-4-5`. |

### Amazon setup (one-time, for Kindle delivery)

On [Manage Your Content and Devices → Preferences → Personal Document
Settings](https://www.amazon.com/hz/mycd/myx#/home/settings/payment):

1. **Enable Personal Document Archiving.** Without it, delivered docs go straight to one device
without a cloud copy and can't be seen from other devices or the web console.
2. **Add your `GMAIL_ADDRESS` to the Approved Personal Document E-mail List.** Amazon silently drops
emails from un-approved senders.
3. **Note which device `KINDLE_EMAIL` targets.** Each `@kindle.com` address is tied to a single
device. Auto-delivery only happens to that device; other devices require manual "Deliver to Device"
from the web console.

## Run

```bash
./.venv/bin/uvicorn nightstand.app:app --reload
```

Open http://127.0.0.1:8000. Drop in a PDF or paste a URL. Check "Scanned PDF" if the PDF has no
embedded text (OCR path via Marker). Click **Convert**. Watch the job log; when done, the EPUB
downloads and, if the email checkbox is on, lands in your e-reader library within a minute.

To force the heavyweight Marker pipeline for all PDFs regardless of the checkbox, start with:

```bash
USE_MARKER=1 ./.venv/bin/uvicorn nightstand.app:app --reload
```

---

## How it works

```
          ┌────────────┐
Input ──▶ │  detect    │ (arxiv id / URL / PDF)
          └─────┬──────┘
                │
     ┌──────────┼─────────────┬──────────────┐
     ▼          ▼             ▼              ▼
  arxiv      pdf_fast      marker          web
  (HTML)    (PyMuPDF)      (OCR)        (Defuddle/
     │        │ or ML        │           Trafilatura)
     └────────┴──────┬───────┴──────────────┘
                    ▼
            ┌──────────────┐
            │  transforms  │  footnotes → math → images → typography
            └──────┬───────┘
                   ▼
            ┌──────────────┐
            │  packager    │  ebooklib builds EPUB 3 with E999 checklist
            └──────┬───────┘
                   ▼
            ┌──────────────┐
            │  validator   │  epubcheck (hard fail on errors)
            └──────┬───────┘
                   ▼
            ┌──────────────┐
            │  delivery    │  SMTP → @kindle.com
            └──────────────┘
```

Extraction sources:

- [`sources/arxiv.py`](nightstand/sources/arxiv.py) — resolves latest version, fetches LaTeXML HTML,
  cleans author attribution.
- [`sources/pdf_fast.py`](nightstand/sources/pdf_fast.py) — pure PyMuPDF extraction for born-digital
  PDFs. Handles 2-column reading order, bullet-list splitting, inline footnote matching,
  display-equation detection, figure-region rasterization, running-header deduplication, span-gap
  space recovery, and hyphenation stitching (both within and across blocks).
- [`sources/marker.py`](nightstand/sources/marker.py) — Marker CLI wrapper with automatic MPS-→-CPU
  fallback on accelerator errors. OAuth-token support via our custom
  [`marker_services.OAuthClaudeService`](nightstand/marker_services.py).
- [`sources/web.py`](nightstand/sources/web.py) — Defuddle preferred, Trafilatura
  fallback. Normalizes Trafilatura's TEI-like tags to HTML5.

Transforms:

- [`transforms/footnotes.py`](nightstand/transforms/footnotes.py) — handles both arXiv LaTeXML
  `<cite class="ltx_note_footnote">` and Markdown-style `<sup id="fnref:N">` patterns. Emits
  hr-bracketed inline blocks AND `<aside epub:type="footnote">` for popup support.
- [`transforms/math.py`](nightstand/transforms/math.py) — detects `$…$`, `$$…$$`, `\(…\)`, `\[…\]`
  TeX delimiters and converts to MathML via `latex2mathml`, then shells out to `mjpage` to render
  MathML → SVG if present. Otherwise leaves MathML intact.
- [`transforms/images.py`](nightstand/transforms/images.py) — resolves relative/srcset/lazy-loaded
  src, downloads, recompresses to grayscale JPEG at 900 px max width.
- [`transforms/typography.py`](nightstand/transforms/typography.py) — strips scripts/iframes, adds
  MathML/SVG xmlns, splits phrasing-containers holding block children, prunes dangling fragment
  hrefs, promotes scheme-less URLs.

Packaging:

- [`packager.py`](nightstand/packager.py) — `ebooklib` builds EPUB 3 with the full E999 metadata
  checklist. Serialization via `html5lib` for correct XHTML foreign-content and void-element
  handling. Subclasses `EpubHtml` as `_RawEpubHtml` to bypass ebooklib's lossy content-reparse which
  would otherwise destroy case-sensitive SVG attributes.
- [`validator.py`](nightstand/validator.py) — `epubcheck` subprocess. Any error blocks delivery.
- [`delivery.py`](nightstand/delivery.py) — Gmail SMTP_SSL with app password.

## Testing

```bash
# End-to-end smoke tests (one arXiv URL, one local PDF via PyMuPDF fast path).
./.venv/bin/python tests/smoke_test.py

# Credentials check — does your ANTHROPIC_API_KEY / ANTHROPIC_OAUTH_TOKEN ping Claude?
./.venv/bin/python tests/check_claude_creds.py
```

Sample fixture PDF ([arXiv:2604.15034](https://arxiv.org/abs/2604.15034)) is in `tests/fixtures/`. The PDF fast path runs end-to-end in ~3 seconds on that 24-page paper.

---

## Send-to-Kindle gotchas

The Amazon side of Send-to-Kindle has real quirks. Documenting the ones that bit me, so they don't bite you:

### The E999 error

Comes from Amazon's EPUB→KFX converter. It's a silent `epubcheck` failure behind a generic message. Most common triggers:

- Missing `<dc:language>` metadata
- Missing `<dc:title>` / `<dc:creator>` / `<meta property="dcterms:modified">`
- Missing cover image
- Type-1 (PostScript) fonts (only TTF/OTF supported)
- Non-ASCII filename
- External resource refs (stylesheets, scripts, hotlinked images)
- Invalid XHTML (foreign content without correct `xmlns`, block elements inside phrasing contexts, etc.)

This project runs `epubcheck` before delivery and hard-fails on errors. If E999 still shows up
somehow, diff your EPUB against `epubcheck` output — one of the rules was missed.

### The verify-request email

Every send triggers a `"Verify your Send to Kindle document request"` email from Amazon. This is a
2FA-style check independent of the approved-sender list. **You can skip it for a while** by editing
your `@kindle.com` address prefix on the Amazon settings page — the new address is temporarily
trusted and verify is suppressed. When verify starts firing again (days to weeks), rotate again. See
Amazon's [Send-to-Kindle
help](https://www.amazon.com/gp/help/customer/display.html?nodeId=G7NECT4B4ZWHQ8WV).

### Delivery is per-device

Each `@kindle.com` address points to exactly one device. Sending to your e-reader's address
auto-delivers *only* to that device. Other devices (reader apps on phones, tablets, other e-readers
on the same account) don't auto-pull — they see the doc in the cloud library and require manual
"Deliver to Device". This is Amazon's design, not a bug.

### Archiving must be on

If "Personal Document Archiving" is disabled, deliveries vanish into the void — they go to one
device without a cloud copy, and don't show up in the Docs tab of Manage Your Content. Turn it on
first.

### Approved senders

The `From:` address in the outgoing email must match an entry on the "Approved Personal Document
E-mail List" on the same Amazon settings page. Your `GMAIL_ADDRESS` needs to be there — Amazon
silently drops emails from un-approved senders without any bounce notification.

---

## Troubleshooting

**"marker_single not found"** — you haven't run `pip install -e .[marker]`, but the pipeline is
  trying to invoke Marker. Either install it, or uncheck "Scanned PDF" in the UI / unset
  `USE_MARKER`.

**Marker running for hours on CPU** — on Apple Silicon, Marker defaults to MPS. If MPS crashes with
  an `index … out of bounds` error on certain pages, the wrapper auto-falls-back to CPU, which is
  10–30× slower. Consider using the born-digital fast path (uncheck "Scanned PDF") — it's always the
  right choice for PDFs with embedded text.

**`ValidationError: epubcheck reported errors`** — the EPUB would have been rejected. The error
  detail in the log pinpoints the XHTML line. Usually means an upstream extractor produced something
  unusual that the transforms didn't sanitize; file an issue with the source URL/PDF.

**No bounce, no library entry** — either your `GMAIL_ADDRESS` isn't on the approved-senders list, or
  archiving is off. See the gotchas above.

**`Download Error: You no longer have access to this content`** — stale library entry on Amazon's
  side. Go to [Manage Your Content →
  Docs](https://www.amazon.com/hz/mycd/digital-console/contentlist/pdocs/dateDsc/), find the ghost
  entry, **Delete** it, then re-upload with a slightly different filename.

**Math expressions render blank on device** — if you're on a significantly outdated firmware,
  MathML-only fallback may fail. Install `mjpage` to pre-render everything as SVG.

---

## License

MIT. See `LICENSE`.

## Acknowledgements

- [Marker](https://github.com/datalab-to/marker) for the ML OCR fallback
- [PyMuPDF](https://pymupdf.readthedocs.io/) for the fast PDF extraction
- [MathJax-node](https://github.com/mathjax/MathJax-node) and
  [latex2mathml](https://pypi.org/project/latex2mathml/) for math conversion and rendering
- [Trafilatura](https://trafilatura.readthedocs.io/) and
  [Defuddle](https://github.com/kepano/defuddle) for article extraction
- [ebooklib](https://github.com/aerkalov/ebooklib) and [epubcheck](https://github.com/w3c/epubcheck)
  for EPUB building and validation
