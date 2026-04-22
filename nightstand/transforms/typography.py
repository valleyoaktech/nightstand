"""Final cleanups before packaging: strip risky tags, generate safe filenames."""
from __future__ import annotations
import re
from bs4 import BeautifulSoup


_BLOCK_TAGS = {"table", "figure", "div", "p", "ul", "ol", "section", "article", "pre", "blockquote", "details", "summary", "aside", "header", "footer", "nav", "hr"}


def transform(soup: BeautifulSoup) -> BeautifulSoup:
    # Remove things that fail epubcheck or don't render on e-readers
    for tag in soup.find_all(["script", "noscript", "iframe", "object", "embed", "audio", "video"]):
        tag.decompose()
    # Unwrap any <span>/<a>/<em>/<b>/<i> that contains a block element — LaTeXML emits
    # `<span class="ltx_inline-block"><table>…</table></span>` which epubcheck rejects
    # because span/a/etc are phrasing-only. Repeat until no more violations.
    _unwrap_phrasing_with_blocks(soup)
    # Remove external stylesheet/link refs (e-readers reject external resources)
    for link in soup.find_all("link"):
        href = link.get("href", "")
        if href.startswith(("http://", "https://")):
            link.decompose()
    # Strip attributes that epubcheck rejects: event handlers, typo'd aria-*,
    # Marker-specific debug attrs (block-type, etc).
    _DROP_ATTRS = {"block-type", "block-id", "role-assigned"}
    for el in soup.find_all(True):
        for attr in list(el.attrs):
            if (
                (attr.startswith("on") and attr != "on")
                or attr.startswith("arial-")
                or attr in _DROP_ATTRS
            ):
                del el.attrs[attr]
    # Foreign content (MathML, SVG) needs explicit xmlns so XHTML5 validates.
    for m in soup.find_all("math"):
        m["xmlns"] = "http://www.w3.org/1998/Math/MathML"
    for s in soup.find_all("svg"):
        s["xmlns"] = "http://www.w3.org/2000/svg"
    # Strip internal anchor links whose target isn't in the document — epubcheck
    # raises RSC-012 on dangling fragment hrefs. Marker emits these for
    # bibliography/cross-refs that land on pages outside the extracted range.
    _prune_dangling_fragments(soup)
    # Promote schemeless URL refs (e.g. href="psychclassics.yorku.ca/...") to
    # absolute http:// so epubcheck doesn't try to resolve them as
    # EPUB-internal resource paths (RSC-007).
    _fix_schemeless_links(soup)
    # <p> in HTML can only contain phrasing content. If the source HTML has a
    # block element (pre/table/figure/etc.) inside a <p>, unwrap the <p> so
    # the block can live at flow level. We only hit this with messy web HTML;
    # the PDF path doesn't produce this pattern.
    _unwrap_p_with_blocks(soup)
    return soup


def _fix_schemeless_links(soup: BeautifulSoup) -> None:
    for a in soup.find_all("a", href=True):
        href = a["href"].strip()
        if not href:
            continue
        if href.startswith(
            ("http://", "https://", "mailto:", "tel:", "ftp://", "#", "/")
        ):
            continue
        # Schemeless link shape: has a dot (domain-like) and a slash → http://.
        # Everything else (single word, bare #fragment that lost its hash) gets
        # unwrapped because epubcheck will reject it as a missing resource.
        if "." in href.split("/")[0] and "/" in href:
            a["href"] = "http://" + href
        else:
            a.unwrap()


def _unwrap_p_with_blocks(soup: BeautifulSoup) -> None:
    for p in list(soup.find_all("p")):
        if any(
            child.name in _BLOCK_TAGS
            for child in p.find_all(True, recursive=False)
        ):
            p.unwrap()


def _prune_dangling_fragments(soup: BeautifulSoup) -> None:
    ids = {el.get("id") for el in soup.find_all(id=True) if el.get("id")}
    for a in soup.find_all("a", href=True):
        href = a["href"]
        if href.startswith("#"):
            target = href[1:]
            if target and target not in ids:
                # Unwrap the link but keep the text — avoids dead hyperlinks
                a.unwrap()


def _unwrap_phrasing_with_blocks(soup: BeautifulSoup) -> None:
    phrasing = {"span", "a", "em", "strong", "b", "i", "small", "sub", "sup", "cite", "code", "q", "mark", "kbd", "samp", "u"}
    changed = True
    # Repeat so nested offenders surface after an outer unwrap
    for _ in range(5):
        changed = False
        for el in list(soup.find_all(phrasing)):
            if any(child.name in _BLOCK_TAGS for child in el.find_all(True, recursive=False)) or el.find(_BLOCK_TAGS):
                el.unwrap()
                changed = True
        if not changed:
            break


def slugify(title: str) -> str:
    s = re.sub(r"[^\w\s-]", "", title.lower(), flags=re.UNICODE)
    s = re.sub(r"[\s_-]+", "-", s)
    s = s.encode("ascii", "ignore").decode("ascii")
    s = s[:80].strip("-")
    return s or "document"
