"""Package transformed HTML into an EPUB 3 file, satisfying all metadata the
Send-to-Kindle pipeline needs to avoid the E999 error."""
from __future__ import annotations
import datetime as dt
import io
import re
import uuid
from pathlib import Path
import html5lib
from html5lib import serializer, treewalkers
from bs4 import BeautifulSoup, Tag
from ebooklib import epub


class _RawEpubHtml(epub.EpubHtml):
    """EpubHtml subclass that writes our bytes unmodified.

    ebooklib's default `get_content` parses the stored content with lxml's
    HTMLParser (which lowercases every attribute name) and re-serializes. That
    destroys case-sensitive SVG attributes like `viewBox`, which e-reader SVG
    renderers then refuse to draw — math expressions come out blank. We've
    already built valid XHTML 5; we just need it written as-is.
    """

    def get_content(self, default=None):
        if isinstance(self.content, bytes):
            return self.content
        return (self.content or "").encode("utf-8")
from PIL import Image, ImageDraw, ImageFont

from .config import settings
from .transforms.typography import slugify

STATIC_DIR = Path(__file__).parent / "static"
CSS_PATH = STATIC_DIR / "kindle.css"


def build_epub(
    soup: BeautifulSoup,
    metadata: dict,
    image_assets: dict[str, bytes],
    output_dir: Path | None = None,
) -> Path:
    output_dir = output_dir or settings.output_path

    book = epub.EpubBook()
    # ebooklib writes EPUB 3 by default; make it explicit for clarity
    book.version = "3.0"

    identifier = metadata.get("identifier") or f"urn:uuid:{uuid.uuid4()}"
    book.set_identifier(identifier)

    # --- Language: missing this is the #1 cause of E999 ---
    book.set_language("en")

    title = (metadata.get("title") or "Untitled").strip() or "Untitled"
    book.set_title(title)

    authors = [a for a in (metadata.get("authors") or []) if a]
    if not authors:
        authors = ["Unknown"]
    for i, author in enumerate(authors):
        book.add_author(author, uid=f"creator_{i}")

    # dcterms:modified is required by EPUB 3 and by Amazon's converter
    modified = dt.datetime.now(dt.UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    book.add_metadata("OPF", "meta", modified, {"property": "dcterms:modified"})

    if metadata.get("source_url"):
        book.add_metadata("DC", "source", metadata["source_url"])
    if metadata.get("description"):
        book.add_metadata("DC", "description", metadata["description"])

    css_bytes = CSS_PATH.read_bytes()
    css_item = epub.EpubItem(
        uid="kindle-css",
        file_name="style/kindle.css",
        media_type="text/css",
        content=css_bytes,
    )
    book.add_item(css_item)

    cover_bytes = _generate_cover(title, authors[0] if authors else "")
    book.set_cover("images/cover.jpg", cover_bytes)

    for fname, data in image_assets.items():
        book.add_item(
            epub.EpubItem(
                uid=f"img-{fname}",
                file_name=f"images/{fname}",
                media_type=_media_type(fname),
                content=data,
            )
        )

    xhtml = _render_xhtml(title, soup)
    content = _RawEpubHtml(
        uid="content",
        title=title,
        file_name="content.xhtml",
        lang="en",
        # store as bytes so lxml can parse the XML declaration internally
        content=xhtml.encode("utf-8"),
    )
    content.add_item(css_item)
    # Declare the properties epubcheck requires when foreign content is present
    props: list[str] = []
    if "<math" in xhtml:
        props.append("mathml")
    if "<svg" in xhtml:
        props.append("svg")
    if props:
        content.properties = props
    book.add_item(content)

    book.toc = (epub.Link("content.xhtml", title, "content"),)
    book.add_item(epub.EpubNcx())
    book.add_item(epub.EpubNav())
    book.spine = ["nav", content]

    output_dir.mkdir(parents=True, exist_ok=True)
    slug = slugify(title)
    date = dt.date.today().strftime("%Y%m%d")
    out_path = output_dir / f"{slug}-{date}.epub"
    epub.write_epub(str(out_path), book, {})
    return out_path


def _render_xhtml(title: str, soup: BeautifulSoup) -> str:
    body = soup.find("body")
    body_inner = _serialize_body(body if body else soup)

    safe_title = (
        title.replace("&", "&amp;")
        .replace("<", "&lt;")
        .replace(">", "&gt;")
    )
    return (
        '<?xml version="1.0" encoding="utf-8"?>\n'
        '<!DOCTYPE html>\n'
        '<html xmlns="http://www.w3.org/1999/xhtml" '
        'xmlns:epub="http://www.idpf.org/2007/ops" '
        'lang="en" xml:lang="en">\n'
        f'<head>\n  <title>{safe_title}</title>\n'
        '  <meta charset="utf-8"/>\n'
        '  <link rel="stylesheet" type="text/css" href="style/kindle.css"/>\n'
        '</head>\n'
        f'<body>\n{body_inner}\n</body>\n</html>'
    )


_SERIALIZER = serializer.HTMLSerializer(
    quote_attr_values="always",
    use_trailing_solidus=True,
    space_before_trailing_solidus=True,
    minimize_boolean_attributes=False,
    use_best_quote_char=False,
    omit_optional_tags=False,
    escape_lt_in_attrs=True,
    escape_rcdata=True,
)


def _serialize_body(body: Tag) -> str:
    """Render body contents as XHTML suitable for EPUB 3. We re-parse through
    html5lib because it handles MathML/SVG foreign content and void-element
    self-closing the way XHTML 5 requires — unlike lxml's HTML mode."""
    inner_html = (
        "".join(str(c) for c in body.children) if body.name == "body" else str(body)
    )
    tree = html5lib.parseFragment(
        inner_html, treebuilder="etree", namespaceHTMLElements=True
    )
    walker = treewalkers.getTreeWalker("etree")
    out = _SERIALIZER.render(walker(tree))
    return _restore_svg_xlink(out)


# html5lib's etree serializer emits SVG `xmlns:xlink` as a bare `xlink`
# attribute and strips the `xlink:` prefix from `<use xlink:href>`, leaving
# `<use href>`. That's technically valid SVG2 but many e-reader SVG renderers
# are SVG 1.1-era and draw nothing when `xlink:href` is missing — math
# expressions come out as blank spaces. Undo the damage with two regexes.
_SVG_XLINK_ATTR = re.compile(
    r'(<svg\b[^>]*?)\s+xlink="http://www\.w3\.org/1999/xlink"'
)
_USE_BARE_HREF = re.compile(r'(<use\b[^>]*?)\shref="')


def _restore_svg_xlink(xhtml: str) -> str:
    xhtml = _SVG_XLINK_ATTR.sub(
        r'\1 xmlns:xlink="http://www.w3.org/1999/xlink"', xhtml
    )
    xhtml = _USE_BARE_HREF.sub(r'\1 xlink:href="', xhtml)
    return xhtml


def _media_type(fname: str) -> str:
    ext = fname.lower().rsplit(".", 1)[-1]
    return {
        "jpg": "image/jpeg", "jpeg": "image/jpeg",
        "png": "image/png", "gif": "image/gif",
        "svg": "image/svg+xml", "webp": "image/webp",
    }.get(ext, "image/jpeg")


def _generate_cover(title: str, author: str) -> bytes:
    W, H = 600, 800
    im = Image.new("RGB", (W, H), (245, 242, 236))
    draw = ImageDraw.Draw(im)
    # Subtle border
    draw.rectangle((20, 20, W - 20, H - 20), outline=(180, 175, 165), width=2)

    try:
        title_font = ImageFont.truetype(
            "/System/Library/Fonts/Supplemental/Georgia Bold.ttf", 40
        )
    except OSError:
        try:
            title_font = ImageFont.truetype(
                "/System/Library/Fonts/Supplemental/Georgia.ttf", 40
            )
        except OSError:
            title_font = ImageFont.load_default()

    try:
        author_font = ImageFont.truetype(
            "/System/Library/Fonts/Supplemental/Georgia.ttf", 22
        )
    except OSError:
        author_font = ImageFont.load_default()

    _draw_wrapped(draw, title, title_font, (60, 220), W - 120, (30, 30, 30))
    if author:
        _draw_wrapped(draw, author, author_font, (60, H - 140), W - 120, (90, 85, 75))

    buf = io.BytesIO()
    im.save(buf, format="JPEG", quality=88, optimize=True)
    return buf.getvalue()


def _draw_wrapped(draw, text, font, pos, max_width, fill):
    words = text.split()
    lines: list[str] = []
    current: list[str] = []
    for word in words:
        trial = " ".join(current + [word])
        if draw.textlength(trial, font=font) <= max_width:
            current.append(word)
        else:
            if current:
                lines.append(" ".join(current))
            current = [word]
    if current:
        lines.append(" ".join(current))
    x, y = pos
    size = getattr(font, "size", 30)
    for line in lines[:8]:
        draw.text((x, y), line, font=font, fill=fill)
        y += size + 10
