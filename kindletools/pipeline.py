"""End-to-end conversion pipeline: detect → extract → transform → package → validate → deliver."""
from __future__ import annotations
import os
import tempfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

from .config import settings
from .sources import detect, arxiv, pdf_fast, web
from .sources.marker import convert as marker_convert, MarkerUnavailable
from .transforms import footnotes, math, images, typography
from .packager import build_epub
from .validator import validate, ValidationError
from .delivery import send_to_kindle


@dataclass
class JobResult:
    epub_path: Path
    warnings: list[str] = field(default_factory=list)
    emailed_to: str | None = None


def run(
    url: str | None = None,
    pdf_path: Path | None = None,
    filename: str | None = None,
    workdir: Path | None = None,
    send_email: bool = True,
    force_marker: bool = False,
    on_progress: Callable[[str], None] | None = None,
) -> JobResult:
    def log(msg: str) -> None:
        if on_progress:
            on_progress(msg)

    if workdir is None:
        workdir = Path(tempfile.mkdtemp(prefix="kindletools_"))

    source_type, arxiv_id = detect.classify(
        url=url, filename=filename or (pdf_path.name if pdf_path else None)
    )
    log(f"source: {source_type}" + (f" ({arxiv_id})" if arxiv_id else ""))

    base_url: str | None = None
    soup = None
    meta: dict = {}

    if source_type == detect.Source.ARXIV:
        try:
            soup, meta = arxiv.fetch_html(arxiv_id)
            base_url = meta.pop("_base_url", None) or f"https://arxiv.org/html/{arxiv_id}/"
            log(f"arxiv: using HTML source ({base_url})")
        except arxiv.ArxivHtmlUnavailable as e:
            log(f"arxiv HTML not available ({e}); falling back to PDF")
            if pdf_path is None:
                pdf_bytes = arxiv.download_pdf(arxiv_id)
                pdf_path = workdir / f"{arxiv_id}.pdf"
                pdf_path.write_bytes(pdf_bytes)
                log(f"downloaded PDF ({len(pdf_bytes)//1024} KB)")
            soup, meta = _extract_pdf(pdf_path, workdir, log, force_marker)
            base_url = None
    elif source_type == detect.Source.WEB:
        assert url
        soup, meta = web.extract(url)
        base_url = url
        log(f"extracted article: {meta.get('title')}")
    elif source_type == detect.Source.PDF:
        assert pdf_path
        soup, meta = _extract_pdf(pdf_path, workdir, log, force_marker)
        base_url = None

    assert soup is not None

    soup = footnotes.transform(soup)
    log("footnotes transformed")

    soup = math.transform(soup)
    log("math rendered")

    assets_dir = meta.pop("_assets_dir", None) or workdir
    soup, assets = images.transform(soup, base_url, assets_dir)
    log(f"images: {len(assets)} processed")

    soup = typography.transform(soup)

    epub_path = build_epub(soup, meta, assets, settings.output_path)
    log(f"packaged: {epub_path.name}")

    warnings = validate(epub_path)
    if warnings:
        for w in warnings[:5]:
            log(f"  warn: {w}")
        if len(warnings) > 5:
            log(f"  ...and {len(warnings) - 5} more warnings")
    log("validation passed")

    emailed_to: str | None = None
    if send_email:
        try:
            emailed_to = send_to_kindle(epub_path)
            log(f"emailed to {emailed_to}")
        except Exception as e:
            log(f"email failed: {e}")

    return JobResult(epub_path=epub_path, warnings=warnings, emailed_to=emailed_to)


def _extract_pdf(pdf_path: Path, workdir: Path, log, force_marker: bool = False):
    """Choose the PDF extraction strategy. Default: PyMuPDF fast path for
    born-digital PDFs (seconds). Falls back to Marker's ML pipeline only for
    scanned PDFs, when the caller explicitly forces it, or when USE_MARKER=1
    is set in the environment."""
    if force_marker or os.environ.get("USE_MARKER"):
        reason = "USE_MARKER=1" if os.environ.get("USE_MARKER") else "scanned-PDF flag"
        log(f"pdf: forcing Marker ({reason})")
        return _run_marker(pdf_path, workdir, log)
    if pdf_fast.is_born_digital(pdf_path):
        log("pdf: using PyMuPDF fast path (born-digital)")
        return pdf_fast.convert(pdf_path, workdir, on_progress=log)
    log("pdf: scanned PDF detected (no embedded text), falling back to Marker")
    return _run_marker(pdf_path, workdir, log)


def _run_marker(pdf_path: Path, workdir: Path, log):
    if settings.anthropic_oauth_token:
        log("running Marker with Claude OAuth LLM augmentation (this can take minutes)")
    elif settings.anthropic_api_key:
        log("running Marker with Claude API key LLM augmentation (this can take minutes)")
    else:
        log("running Marker without LLM augmentation (this can take minutes)")
    try:
        return marker_convert(pdf_path, workdir, on_progress=log)
    except MarkerUnavailable as e:
        raise RuntimeError(str(e))
