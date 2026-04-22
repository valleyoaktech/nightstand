"""
Process images: resolve URLs, download remote, recompress for e-ink,
wrap in <figure> with inherited <figcaption>, cap width to e-reader-friendly size.
"""
from __future__ import annotations
import base64
import hashlib
import io
from pathlib import Path
from urllib.parse import urljoin
import httpx
from PIL import Image
from bs4 import BeautifulSoup, Tag

KINDLE_MAX_WIDTH = 900  # ample for 6-7" e-ink displays (1236 native) while keeping file size small
UA = {"User-Agent": "nightstand/0.1"}


def transform(
    soup: BeautifulSoup,
    base_url: str | None,
    assets_dir: Path | None,
) -> tuple[BeautifulSoup, dict[str, bytes]]:
    assets: dict[str, bytes] = {}

    for img in list(soup.find_all("img")):
        src = _pick_src(img, base_url)
        if not src:
            img.decompose()
            continue
        try:
            raw = _fetch(src, assets_dir)
            data, ext = _process(raw)
        except Exception:
            img.decompose()
            continue

        fname = f"img_{hashlib.sha1(src.encode()).hexdigest()[:12]}.{ext}"
        assets[fname] = data
        img["src"] = f"images/{fname}"

        for attr in ("srcset", "sizes", "data-src", "data-srcset", "data-original", "loading", "width", "height"):
            if img.has_attr(attr):
                del img[attr]

        existing_style = img.get("style", "")
        img["style"] = (existing_style + "; max-width: 100%; height: auto;").lstrip("; ")

        if not img.find_parent("figure"):
            fig = soup.new_tag("figure")
            img.insert_before(fig)
            fig.append(img.extract())

    return soup, assets


def _pick_src(img: Tag, base_url: str | None) -> str | None:
    srcset = img.get("srcset")
    if srcset:
        best = _best_srcset(srcset)
        if best:
            return _resolve(best, base_url)
    for attr in ("src", "data-src", "data-original"):
        val = img.get(attr)
        if val:
            return _resolve(val, base_url)
    return None


def _best_srcset(srcset: str) -> str | None:
    best_url, best_w = None, 0
    for candidate in srcset.split(","):
        parts = candidate.strip().split()
        if len(parts) < 2:
            continue
        url, desc = parts[0], parts[-1]
        if not desc.endswith("w"):
            continue
        try:
            w = int(desc[:-1])
        except ValueError:
            continue
        if w <= KINDLE_MAX_WIDTH and w > best_w:
            best_url, best_w = url, w
    if best_url:
        return best_url
    # Fallback: any url
    for candidate in srcset.split(","):
        parts = candidate.strip().split()
        if parts:
            return parts[0]
    return None


def _resolve(src: str, base_url: str | None) -> str:
    if src.startswith(("data:", "http://", "https://")):
        return src
    if base_url:
        return urljoin(base_url, src)
    return src


def _fetch(src: str, assets_dir: Path | None) -> bytes:
    if src.startswith("data:"):
        _, payload = src.split(",", 1)
        if ";base64" in src.split(",", 1)[0]:
            return base64.b64decode(payload)
        return payload.encode()
    if src.startswith(("http://", "https://")):
        resp = httpx.get(src, follow_redirects=True, timeout=45, headers=UA)
        resp.raise_for_status()
        return resp.content
    # Treat as local path (Marker writes relative paths)
    p = Path(src)
    if not p.is_absolute() and assets_dir:
        p = assets_dir / src
    return p.read_bytes()


def _process(raw: bytes) -> tuple[bytes, str]:
    im = Image.open(io.BytesIO(raw))
    im.load()

    transparent = im.mode in ("RGBA", "LA") or (im.mode == "P" and "transparency" in im.info)
    if transparent:
        bg = Image.new("RGB", im.size, (255, 255, 255))
        if im.mode == "P":
            im = im.convert("RGBA")
        alpha = im.split()[-1] if im.mode in ("RGBA", "LA") else None
        bg.paste(im, mask=alpha)
        im = bg
    elif im.mode != "RGB":
        im = im.convert("RGB")

    if im.width > KINDLE_MAX_WIDTH:
        ratio = KINDLE_MAX_WIDTH / im.width
        im = im.resize((KINDLE_MAX_WIDTH, int(im.height * ratio)), Image.LANCZOS)

    buf = io.BytesIO()
    im.save(buf, format="JPEG", quality=82, optimize=True, progressive=True)
    return buf.getvalue(), "jpg"
