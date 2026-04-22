"""Extract web articles using Defuddle (preferred) with Trafilatura fallback."""
from __future__ import annotations
import json
import shutil
import subprocess
import httpx
import trafilatura
from bs4 import BeautifulSoup, Tag

UA = {"User-Agent": "Mozilla/5.0 (kindletools/0.1)"}


# Trafilatura's `output_format="html"` is misnamed — it emits a simplified
# TEI-like XML with elements that aren't part of HTML5. epubcheck rejects
# them. Remap the common ones to their HTML equivalents so the downstream
# transforms produce valid output.
_TRAFILATURA_TAG_RENAMES = {
    "list": "ul",
    "item": "li",
    "cell": "td",
    "row": "tr",
}


def _normalize_trafilatura_soup(soup: BeautifulSoup) -> None:
    # <graphic src="..."/> → <img src="..."/>
    for g in list(soup.find_all("graphic")):
        img = soup.new_tag("img")
        src = g.get("src") or g.get("url") or ""
        if src:
            img["src"] = src
        if g.get("alt"):
            img["alt"] = g["alt"]
        g.replace_with(img)
    # Trafilatura uses <head> inside <body> for section headings. The real
    # <html><head> doesn't exist in its output.
    for h in list(soup.find_all("head")):
        parent = h.parent
        if parent is not None and parent.name == "html":
            continue
        h.name = "h2"
    # Simple rename passes
    for src, dst in _TRAFILATURA_TAG_RENAMES.items():
        for el in list(soup.find_all(src)):
            el.name = dst
    # <hi rend="italic|bold"> → <em>/<strong>
    for hi in list(soup.find_all("hi")):
        rend = (hi.get("rend") or "").lower()
        hi.name = "strong" if "bold" in rend else "em"
        if hi.has_attr("rend"):
            del hi["rend"]
    # Trafilatura quirks around <pre>:
    # (1) it sometimes emits nested <pre><pre>...</pre></pre>; unwrap the outer.
    # (2) it uses <pre> for inline code (e.g. "wrapped in <pre>{{x}}</pre> are
    #     user inputs:"), which is block-level per HTML and fails validation
    #     when the implicit <p> html5lib inserts wraps it. Convert any short
    #     single-line <pre> to <code>.
    for pre in list(soup.find_all("pre")):
        children = [
            c for c in pre.children
            if not (isinstance(c, str) and not c.strip())
        ]
        if (
            len(children) == 1
            and isinstance(children[0], Tag)
            and children[0].name == "pre"
        ):
            pre.unwrap()
    for pre in list(soup.find_all("pre")):
        text = pre.get_text("")
        if "\n" not in text and len(text) < 80:
            pre.name = "code"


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
    _normalize_trafilatura_soup(soup)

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
