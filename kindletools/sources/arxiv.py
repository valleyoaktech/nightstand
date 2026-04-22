"""Fetch arXiv papers as HTML (LaTeXML output) when available."""
from __future__ import annotations
import re
import httpx
from bs4 import BeautifulSoup

ARXIV_HTML = "https://arxiv.org/html/{id}"
ARXIV_ABS = "https://arxiv.org/abs/{id}"
ARXIV_PDF = "https://arxiv.org/pdf/{id}.pdf"

UA = {"User-Agent": "kindletools/0.1 (personal reading tool)"}

_VERSIONED_ID = re.compile(r"^(\d{4}\.\d{4,5})(v\d+)$")


class ArxivHtmlUnavailable(Exception):
    pass


def fetch_html(arxiv_id: str) -> tuple[BeautifulSoup, dict]:
    # arXiv's /html/<id> endpoint requires a version suffix; without one it 404s.
    candidates = _candidates(arxiv_id)
    last_err: Exception | None = None
    for candidate in candidates:
        url = ARXIV_HTML.format(id=candidate)
        try:
            resp = httpx.get(url, follow_redirects=True, timeout=30, headers=UA)
        except httpx.HTTPError as e:
            last_err = e
            continue
        if resp.status_code == 404:
            last_err = ArxivHtmlUnavailable(f"404 for {url}")
            continue
        resp.raise_for_status()
        body = resp.text
        if "HTML is not available for the source" in body or "No HTML for" in body:
            last_err = ArxivHtmlUnavailable(f"arXiv reports no HTML for {candidate}")
            continue
        soup = BeautifulSoup(body, "lxml")
        meta = extract_metadata(soup, candidate)
        meta["_base_url"] = f"https://arxiv.org/html/{candidate}/"
        return soup, meta
    raise ArxivHtmlUnavailable(f"No HTML source for {arxiv_id} ({last_err})")


def _candidates(arxiv_id: str) -> list[str]:
    """Enumerate candidate versioned IDs to try (latest first)."""
    if _VERSIONED_ID.match(arxiv_id):
        return [arxiv_id]
    # arXiv doesn't host HTML for every version — walk from latest down.
    latest = _latest_version(arxiv_id) or 1
    seen: list[str] = []
    for v in list(range(latest, 0, -1)) + list(range(latest + 1, 6)):
        cand = f"{arxiv_id}v{v}"
        if cand not in seen:
            seen.append(cand)
    return seen


def _latest_version(arxiv_id: str) -> int | None:
    try:
        resp = httpx.get(
            ARXIV_ABS.format(id=arxiv_id), follow_redirects=True, timeout=20, headers=UA
        )
        if resp.status_code != 200:
            return None
        m = re.search(rf"{re.escape(arxiv_id)}v(\d+)", resp.text)
        if m:
            return int(m.group(1))
    except httpx.HTTPError:
        return None
    return None


def extract_metadata(soup: BeautifulSoup, arxiv_id: str) -> dict:
    title_el = (
        soup.find("h1", class_="ltx_title_document")
        or soup.find("h1", class_="ltx_title")
    )
    title = _clean_text(title_el) if title_el else f"arXiv {arxiv_id}"

    authors: list[str] = []
    for a in soup.select(".ltx_personname"):
        name = _clean_author(a)
        if name and name not in authors:
            authors.append(name)
    if not authors:
        for a in soup.select(".ltx_author"):
            name = _clean_author(a)
            if name and name not in authors:
                authors.append(name)

    abstract_el = soup.find("div", class_="ltx_abstract") or soup.find("p", class_="ltx_abstract")
    description = abstract_el.get_text(" ", strip=True) if abstract_el else ""

    return {
        "title": title,
        "authors": authors,
        "identifier": f"arxiv:{arxiv_id}",
        "source_url": ARXIV_ABS.format(id=arxiv_id),
        "description": description[:300],
    }


def _clean_text(el) -> str:
    """Strip LaTeXML math noise from a cloned element before extracting text."""
    from copy import copy
    c = copy(el)
    for m in c.find_all(["math", "sup", "sub"]):
        m.decompose()
    for cls in ("ltx_note", "ltx_ERROR"):
        for n in c.find_all(class_=cls):
            n.decompose()
    return " ".join(c.get_text(" ", strip=True).split())


def _clean_author(el) -> str:
    """Extract author name, dropping affiliation/footnote superscripts."""
    text = _clean_text(el)
    # Trim trailing punctuation
    return text.rstrip(" ,;*")


def download_pdf(arxiv_id: str) -> bytes:
    resp = httpx.get(
        ARXIV_PDF.format(id=arxiv_id), follow_redirects=True, timeout=60, headers=UA
    )
    resp.raise_for_status()
    return resp.content
