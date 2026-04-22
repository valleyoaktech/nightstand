"""Wrap `marker_single` CLI to convert a PDF to HTML with images."""
from __future__ import annotations
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path
from bs4 import BeautifulSoup

from ..config import settings


class MarkerUnavailable(Exception):
    pass


def _marker_bin() -> str:
    """Find marker_single — prefer the one in our venv (same directory as the
    running Python) so it works whether or not the venv is activated."""
    venv_candidate = Path(sys.executable).parent / "marker_single"
    if venv_candidate.exists():
        return str(venv_candidate)
    found = shutil.which("marker_single")
    if found:
        return found
    raise MarkerUnavailable(
        "marker_single not found; run `pip install marker-pdf` in this venv"
    )


def convert(
    pdf_path: Path,
    workdir: Path,
    on_progress=None,
) -> tuple[BeautifulSoup, dict]:
    def log(msg: str) -> None:
        if on_progress:
            on_progress(msg)

    marker = _marker_bin()
    out_dir = workdir / "marker_out"
    out_dir.mkdir(parents=True, exist_ok=True)

    cmd = [
        marker,
        str(pdf_path),
        "--output_dir", str(out_dir),
        "--output_format", "html",
    ]
    page_range = os.environ.get("KINDLETOOLS_PAGE_RANGE")
    if page_range:
        cmd += ["--page_range", page_range]
    if settings.anthropic_oauth_token:
        # Claude Pro/Teams OAuth token — use our custom service class.
        # Marker's CLI only auto-registers flags for classes inside the marker
        # package, so we pass our class-specific attrs via --config_json.
        config_file = workdir / "marker_config.json"
        config_file.write_text(
            json.dumps(
                {
                    "claude_oauth_token": settings.anthropic_oauth_token,
                    "claude_model_name": settings.marker_llm_model,
                }
            )
        )
        cmd += [
            "--use_llm",
            "--llm_service", "kindletools.marker_services.OAuthClaudeService",
            "--config_json", str(config_file),
            "--redo_inline_math",
        ]
    elif settings.anthropic_api_key:
        cmd += [
            "--use_llm",
            "--llm_service", "marker.services.claude.ClaudeService",
            "--claude_api_key", settings.anthropic_api_key,
            "--claude_model_name", settings.marker_llm_model,
            "--redo_inline_math",
        ]

    # Default to whatever accelerator Marker auto-detects (MPS on Apple
    # Silicon, CUDA on nvidia, else CPU). If that crashes mid-run we retry
    # once with TORCH_DEVICE=cpu because Surya has a known MPS kernel bug
    # that fires on certain page sizes. A user-supplied TORCH_DEVICE is
    # always honoured — no second attempt if it was explicit.
    env = os.environ.copy()
    venv_bin = str(Path(sys.executable).parent)
    env["PATH"] = venv_bin + os.pathsep + env.get("PATH", "")
    user_set_device = "TORCH_DEVICE" in os.environ

    try:
        subprocess.run(cmd, check=True, env=env)
    except subprocess.CalledProcessError as e:
        if user_set_device:
            raise
        log(
            f"Marker failed on default accelerator (exit {e.returncode}); "
            "retrying with TORCH_DEVICE=cpu"
        )
        shutil.rmtree(out_dir, ignore_errors=True)
        out_dir.mkdir(parents=True, exist_ok=True)
        env["TORCH_DEVICE"] = "cpu"
        subprocess.run(cmd, check=True, env=env)

    stem = pdf_path.stem
    paper_dir = out_dir / stem
    html_file = paper_dir / f"{stem}.html"
    if not html_file.exists():
        candidates = list(paper_dir.glob("*.html"))
        if candidates:
            html_file = candidates[0]
        else:
            raise RuntimeError(f"Marker produced no HTML in {paper_dir}")

    soup = BeautifulSoup(html_file.read_text(encoding="utf-8"), "lxml")

    title = pdf_path.stem
    authors: list[str] = []
    meta_file = paper_dir / f"{stem}_meta.json"
    if meta_file.exists():
        try:
            data = json.loads(meta_file.read_text())
            toc = data.get("table_of_contents") or []
            if toc:
                title = toc[0].get("title") or title
        except Exception:
            pass
    # Fall back to first <h1>
    h1 = soup.find("h1")
    if h1:
        title = h1.get_text(" ", strip=True) or title

    return soup, {
        "title": title,
        "authors": authors,
        "identifier": f"pdf:{pdf_path.name}",
        "source_url": None,
        "_assets_dir": paper_dir,
    }
