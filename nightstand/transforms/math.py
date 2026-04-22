"""
Pre-render math to SVG via mjpage (mathjax-node-page).

Why: MathML support on side-loaded EPUBs is inconsistent across e-readers,
while SVG renders reliably on e-ink. We take whatever math markup the source
gave us (MathML from LaTeXML/KaTeX, or `$…$` TeX from Marker / blog posts)
and return SVG when possible — else leave MathML in place.

Two-stage pipeline:
1. Scan text nodes for LaTeX delimiters ($…$, $$…$$, \\(…\\), \\[…\\]) and
   convert each match to an inline <math>…</math> element via
   `latex2mathml`. This handles blog posts whose source HTML contains raw
   TeX that would otherwise render on-device as literal dollar signs.
2. If `mjpage` is installed, pipe the whole document through it to turn all
   MathML into rendered SVG. Otherwise the MathML passes through untouched.
"""
from __future__ import annotations
import re
import shutil
import subprocess
from bs4 import BeautifulSoup, NavigableString, Tag
from latex2mathml.converter import convert as latex_to_mathml


# Skip these parents when scanning text nodes for LaTeX delimiters —
# dollar signs in shell examples or code listings aren't math.
_NON_MATH_PARENTS = {"code", "pre", "script", "style", "kbd", "samp"}

# Compiled patterns — order matters because `$$…$$` must be tried before `$…$`.
_TEX_PATTERNS = [
    # (regex, display-mode)
    (re.compile(r"\$\$([^$\n]{1,500}?)\$\$"), "block"),
    (re.compile(r"\\\[([^\n]{1,500}?)\\\]"), "block"),
    (re.compile(r"\\\(([^\n]{1,500}?)\\\)"), "inline"),
    # Single-dollar inline: require non-whitespace on both inner edges.
    # False positives ("$5 and $10") filtered via _looks_like_tex_math below.
    (re.compile(r"\$(?=\S)([^$\n]{1,200}?)(?<=\S)\$"), "inline"),
]

_MATH_INDICATORS = re.compile(r"[\\_^{}=+\-*/()<>\[\]]|\d")


def transform(soup: BeautifulSoup) -> BeautifulSoup:
    _convert_tex_delimiters(soup)

    has_mathml = soup.find("math") is not None
    if not has_mathml:
        return soup
    if not shutil.which("mjpage"):
        return soup  # MathML stays; modern e-readers render it

    html_in = str(soup)
    try:
        result = subprocess.run(
            ["mjpage", "--output", "SVG", "--noGlobalSVG"],
            input=html_in,
            capture_output=True,
            text=True,
            timeout=180,
            check=True,
        )
    except (subprocess.CalledProcessError, subprocess.TimeoutExpired):
        return soup

    # Parse mjpage's output with html5lib (not lxml). lxml lowercases all
    # attribute names, which destroys SVG-critical casing like `viewBox`
    # and `xmlns:xlink` — e-reader SVG renderers then refuse to draw the
    # glyph paths and math expressions render as blank space.
    rendered = BeautifulSoup(result.stdout, "html5lib")
    for container in rendered.find_all("mjx-container"):
        svg = container.find("svg")
        if svg:
            container.replace_with(svg)
    return rendered


# ---------------------------------------------------------------- TeX → MathML


def _convert_tex_delimiters(soup: BeautifulSoup) -> None:
    """Walk text nodes, replace TeX-delimited runs with <math> elements.
    No-op on text inside code/pre/script/style."""
    for text_node in list(soup.find_all(string=True)):
        if _in_non_math_context(text_node):
            continue
        original = str(text_node)
        if not _text_likely_has_tex(original):
            continue
        _replace_tex_in_text_node(text_node)


def _in_non_math_context(text_node: NavigableString) -> bool:
    parent = text_node.parent
    while parent is not None:
        if parent.name in _NON_MATH_PARENTS:
            return True
        parent = parent.parent
    return False


def _text_likely_has_tex(text: str) -> bool:
    # Fast reject: no delimiter characters means no math
    return any(d in text for d in ("$", "\\(", "\\["))


def _replace_tex_in_text_node(text_node: NavigableString) -> None:
    original = str(text_node)
    fragments: list[tuple[str, str | None]] = []  # (text, mathml_or_None)
    i = 0
    while i < len(original):
        match = _next_tex_match(original, i)
        if match is None:
            fragments.append((original[i:], None))
            break
        m, _display = match
        # Text before the match
        if m.start() > i:
            fragments.append((original[i:m.start()], None))
        # Convert the inner LaTeX
        tex_source = m.group(1).strip()
        if not _looks_like_tex_math(tex_source):
            # Looks like a non-math pair of dollar signs ("$5 and $10").
            fragments.append((original[m.start():m.end()], None))
            i = m.end()
            continue
        mathml = _safe_convert(tex_source)
        if mathml is None:
            fragments.append((original[m.start():m.end()], None))
        else:
            fragments.append(("", mathml))
        i = m.end()

    # No replacements happened?
    if all(ml is None for _, ml in fragments):
        return

    # Rebuild: emit a sequence of text and <math> elements
    new_nodes: list = []
    for text, mathml in fragments:
        if mathml is not None:
            math_soup = BeautifulSoup(mathml, "lxml")
            math_el = math_soup.find("math")
            if math_el is not None:
                new_nodes.append(math_el)
            elif text:
                new_nodes.append(NavigableString(text))
        elif text:
            new_nodes.append(NavigableString(text))

    # Replace in the original parent
    parent = text_node.parent
    if parent is None:
        return
    for node in new_nodes:
        text_node.insert_before(node)
    text_node.extract()


def _next_tex_match(text: str, start: int):
    """Find the earliest TeX-delimited match after `start`, across all
    configured patterns. Returns (Match, display_mode) or None."""
    best = None
    best_display = None
    for pattern, display in _TEX_PATTERNS:
        m = pattern.search(text, start)
        if m is None:
            continue
        if best is None or m.start() < best.start():
            best = m
            best_display = display
    if best is None:
        return None
    return best, best_display


def _looks_like_tex_math(tex: str) -> bool:
    """Filter inline `$…$` matches to exclude accidental dollar-pair runs in
    prose. Accepts strings that either contain a typical math indicator
    (backslash, caret, underscore, braces, digits, operators) or are a
    single bare variable."""
    if not tex:
        return False
    if len(tex) == 1 and tex.isalpha():
        return True
    return _MATH_INDICATORS.search(tex) is not None


def _safe_convert(tex: str) -> str | None:
    if not tex:
        return None
    try:
        return latex_to_mathml(tex)
    except Exception:
        return None
