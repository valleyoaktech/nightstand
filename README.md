# Kindle Tools

A local web app that converts web articles and academic PDFs into Kindle-friendly EPUB 3 files, then emails them to your Send-to-Kindle address.

Purpose-built to avoid `E999 - Send to Kindle Internal Error` by producing strictly-valid EPUB 3 with all metadata Amazon's converter requires.

## Features

- **arXiv papers** → fetches `arxiv.org/html/<id>` (LaTeXML HTML) for semantic math, native-resolution figures, and unambiguous footnotes.
- **Other PDFs** → runs [Marker](https://github.com/datalab-to/marker) with Claude as the LLM backend for high-quality two-column → single-column conversion.
- **Web articles** → extracts article body via [Defuddle](https://github.com/kepano/defuddle), falling back to [Trafilatura](https://trafilatura.readthedocs.io/).
- **Math** → display equations pre-rendered as SVG (via MathJax) so they display reliably on Kindle e-ink.
- **Footnotes** → placed between horizontal rules immediately after their host paragraph, in a distinguishable serif italic, *and* emitted as EPUB 3 popup footnotes.
- **Images** → single column, full width, grayscale JPEG, in document order.
- **Delivery** → validates with `epubcheck`, then emails to `@kindle.com` via Gmail SMTP.

## Prerequisites

```bash
# Python deps
python3 -m venv .venv
source .venv/bin/activate
pip install -e .

# External binaries
brew install pandoc epubcheck
npm i -g mathjax-node-page defuddle-cli

# (Optional) Kindle Previewer 3 for extra validation on macOS:
#   https://kdp.amazon.com/en_US/help/topic/G202131170
```

## Configure

```bash
cp .env.example .env
# edit .env: credentials + Kindle address
```

**Claude credentials** (for Marker's LLM-assisted PDF conversion):
- Regular API key (Anthropic Console) → set `ANTHROPIC_API_KEY`.
- Claude Pro/Teams OAuth token → install Claude Code (`npm i -g @anthropic-ai/claude-code`), run `claude setup-token`, paste the resulting `sk-ant-oat01-...` into `ANTHROPIC_OAUTH_TOKEN`. The OAuth token wins if both are set.

**Gmail app password:** https://myaccount.google.com/apppasswords
**Your Send-to-Kindle email:** https://www.amazon.com/sendtokindle → Personal Document Settings.

## Verify credentials (optional)

```bash
python tests/check_claude_creds.py   # pings Claude with your configured key/token
```

## Run

```bash
uvicorn kindletools.app:app --reload
# open http://127.0.0.1:8000
```

## Pipeline

```
input (URL or PDF)
  → source detector (arxiv / web / generic PDF)
  → extractor (arxiv HTML / Marker+Claude / Defuddle)
  → transforms (footnotes → math → images → typography)
  → packager (ebooklib → EPUB 3 with E999 checklist)
  → validator (epubcheck, hard fail on errors)
  → delivery (Gmail SMTP to @kindle.com, always saves locally)
```
