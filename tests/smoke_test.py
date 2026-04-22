"""Smoke test: exercise both the arXiv HTML path and the Marker PDF path.
Runs `epubcheck` on both outputs; exits non-zero on any ValidationError.

Usage:
    source .venv/bin/activate
    python tests/smoke_test.py

To keep it fast, the Marker run is capped at 3 pages via KINDLETOOLS_PAGE_RANGE.
"""
from __future__ import annotations
import os
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from kindletools.pipeline import run  # noqa: E402


def _log(t0):
    return lambda m: print(f"  [{time.time() - t0:5.1f}s] {m}")


def run_arxiv_case():
    print("\n=== arXiv HTML path (DeepSeek-Coder, has math + figures) ===")
    t0 = time.time()
    workdir = Path(tempfile.mkdtemp(prefix="smoke_arxiv_"))
    result = run(
        url="https://arxiv.org/abs/2401.14196",
        workdir=workdir,
        send_email=False,
        on_progress=_log(t0),
    )
    print(f"  EPUB: {result.epub_path.name}  ({result.epub_path.stat().st_size // 1024} KB)")
    assert result.epub_path.exists(), "expected EPUB output"
    return result


def run_marker_case():
    print("\n=== Marker PDF path (2604.15034, first 3 pages) ===")
    os.environ["KINDLETOOLS_PAGE_RANGE"] = "0-2"
    t0 = time.time()
    workdir = Path(tempfile.mkdtemp(prefix="smoke_marker_"))
    pdf = Path(__file__).parent / "fixtures" / "2604.15034v1.pdf"
    if not pdf.exists():
        print(f"  skipped: {pdf} not present")
        return None
    result = run(
        pdf_path=pdf,
        filename="autogenesis-paper.pdf",  # avoid arXiv autodetect for this case
        workdir=workdir,
        send_email=False,
        on_progress=_log(t0),
    )
    print(f"  EPUB: {result.epub_path.name}  ({result.epub_path.stat().st_size // 1024} KB)")
    assert result.epub_path.exists(), "expected EPUB output"
    return result


if __name__ == "__main__":
    os.environ.setdefault("OUTPUT_DIR", "./output")
    run_arxiv_case()
    run_marker_case()
    print("\nSmoke tests passed.")
