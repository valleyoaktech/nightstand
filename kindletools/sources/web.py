"""Extract web articles using Defuddle (preferred) with Trafilatura fallback."""
from __future__ import annotations
import json
import shutil
import subprocess
import httpx
import trafilatura
from bs4 import BeautifulSoup

UA = {"User-Agent": "Mozilla/5.0 (kindletools/0.1)"}


def extract(url: str) -> tuple[BeautifulSoup, dict]:
    if shutil.which("defuddle"):
        try:
            return _extract_defuddle(url)
        except Exception:
            pass
    return _extract_trafilatura(url)


def _extract_defuddle(url: str) -> tuple[BeautifulSoup, dict]:
    proc = subprocess.run(
        ["defuddle", "parse", url, "--json"],
        capture_output=True,
        text=True,
        timeout=60,
        check=True,
    )
    data = json.loads(proc.stdout)
    content_html = data.get("content", "") or ""
    soup = BeautifulSoup(content_html, "lxml")
    author = data.get("author")
    meta = {
        "title": data.get("title") or url,
        "authors": [author] if author else [],
        "identifier": data.get("url") or url,
        "source_url": data.get("url") or url,
        "description": (data.get("description") or "")[:300],
    }
    return soup, meta


def _extract_trafilatura(url: str) -> tuple[BeautifulSoup, dict]:
    resp = httpx.get(url, follow_redirects=True, timeout=30, headers=UA)
    resp.raise_for_status()
    html = trafilatura.extract(
        resp.text,
        output_format="html",
        include_images=True,
        include_formatting=True,
        include_links=True,
        include_tables=True,
        with_metadata=False,
        favor_precision=False,
    )
    if not html:
        raise RuntimeError(f"trafilatura could not extract content from {url}")
    soup = BeautifulSoup(html, "lxml")

    title = url
    authors: list[str] = []
    description = ""
    try:
        meta_obj = trafilatura.extract_metadata(resp.text)
        if meta_obj:
            title = meta_obj.title or title
            if meta_obj.author:
                authors = [meta_obj.author]
            description = (meta_obj.description or "")[:300]
    except Exception:
        pass

    return soup, {
        "title": title,
        "authors": authors,
        "identifier": url,
        "source_url": url,
        "description": description,
    }
