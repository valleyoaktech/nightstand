"""
Transform footnotes to two targets so the e-reader has a good reading experience either way:

1. Inline visible block: `<hr/><p class="footnote">…</p><hr/>` immediately after the
   host paragraph. This is the user's custom visual spec.
2. EPUB 3 popup footnote: `<aside epub:type="footnote" id="fn-N">…</aside>` paired
   with a `<a epub:type="noteref" href="#fn-N">` reference so the e-reader renders a
   native tap-to-popup on the marker.

Input shapes handled:
- arXiv LaTeXML: wrapping `<span class="ltx_note ltx_note_footnote">` with inner
  `<span class="ltx_note_mark">N</span>` and `<span class="ltx_note_content">…</span>`.
- Markdown-style (Defuddle / readability / pandoc): inline `<sup id="fnref:N">`
  referencing a trailing `<ol class="footnotes"><li id="fn:N">…</li></ol>`.
- Marker: superscript refs and a trailing section of footnote paragraphs.
"""
from __future__ import annotations
from bs4 import BeautifulSoup, Tag


def transform(soup: BeautifulSoup) -> BeautifulSoup:
    _transform_latexml(soup)
    _transform_markdown_style(soup)
    return soup


# ---------- LaTeXML (arXiv HTML) ----------

def _transform_latexml(soup: BeautifulSoup) -> None:
    counter = _max_note_id(soup)
    for note in list(soup.find_all(class_="ltx_note_footnote")):
        content = note.find(class_="ltx_note_content")
        if not content:
            note.decompose()
            continue
        mark = note.find(class_="ltx_note_mark")
        mark_text = mark.get_text(strip=True) if mark else ""
        host = _find_host_block(note)
        counter += 1
        note_id = f"fn-{counter}"
        # Replace in-place with a superscript marker pointing at the aside
        ref = soup.new_tag("a", href=f"#{note_id}")
        ref["class"] = ["noteref"]
        ref["epub:type"] = "noteref"
        sup = soup.new_tag("sup")
        sup.string = mark_text or str(counter)
        ref.append(sup)
        note.replace_with(ref)
        # Clone content into both an inline block and an aside
        if host:
            _append_blocks(soup, host, content, note_id)


def _max_note_id(soup: BeautifulSoup) -> int:
    max_n = 0
    for aside in soup.find_all("aside"):
        note_id = aside.get("id", "")
        if note_id.startswith("fn-"):
            try:
                max_n = max(max_n, int(note_id[3:]))
            except ValueError:
                pass
    return max_n


# ---------- Markdown-style (`<sup id="fnref:N">`) ----------

def _transform_markdown_style(soup: BeautifulSoup) -> None:
    refs = soup.find_all("sup", id=lambda x: bool(x) and x.startswith("fnref:"))
    fn_lists = soup.find_all("ol", class_="footnotes")
    if not refs and not fn_lists:
        return

    fn_map: dict[str, Tag] = {}
    for ol in fn_lists:
        for li in ol.find_all("li", id=lambda x: bool(x) and x.startswith("fn:")):
            fn_map[li.get("id", "")] = li

    for ref in refs:
        a = ref.find("a", href=True)
        if not a:
            continue
        href = a["href"]
        if not href.startswith("#fn:"):
            continue
        target_id = href[1:]
        target_li = fn_map.get(target_id)
        if not target_li:
            continue
        host = _find_host_block(ref)
        note_id = target_id.replace(":", "-")
        # Re-label the inline ref so href points at our aside
        a["href"] = f"#{note_id}"
        a["epub:type"] = "noteref"
        # Strip any return-link ("↩") inside the li
        for back in target_li.find_all("a", href=lambda h: h and h.startswith("#fnref:")):
            back.decompose()
        if host:
            _append_blocks(soup, host, target_li, note_id)

    for ol in fn_lists:
        ol.decompose()


def _find_host_block(el: Tag) -> Tag | None:
    for parent in el.parents:
        if parent.name in ("p", "li", "blockquote", "div") and parent.name != "body":
            return parent
    return None


def _append_blocks(soup: BeautifulSoup, host: Tag, content: Tag, note_id: str) -> None:
    """Insert the hr/p/hr visual block AND the popup <aside> right after `host`."""
    # --- Visual block ---
    hr_top = soup.new_tag("hr")
    hr_top["class"] = ["fn-rule"]
    p = soup.new_tag("p")
    p["class"] = ["footnote"]
    p["id"] = f"{note_id}-inline"
    for child in list(content.children):
        p.append(_copy(child))
    hr_bot = soup.new_tag("hr")
    hr_bot["class"] = ["fn-rule"]
    # --- Popup aside ---
    aside = soup.new_tag("aside")
    aside["epub:type"] = "footnote"
    aside["id"] = note_id
    aside["hidden"] = ""
    for child in list(content.children):
        aside.append(_copy(child))

    # Append in order directly after host
    host.insert_after(aside)
    host.insert_after(hr_bot)
    host.insert_after(p)
    host.insert_after(hr_top)


def _copy(node):
    """Shallow copy used because BeautifulSoup reparents on append."""
    if isinstance(node, Tag):
        from copy import copy
        return copy(node)
    return str(node)
