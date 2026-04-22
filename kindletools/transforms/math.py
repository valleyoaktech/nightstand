"""
Pre-render math to SVG via mjpage (mathjax-node-page).

Why: Kindle's MathML support on side-loaded EPUBs is unreliable, while SVG
renders consistently on e-ink. We take whatever math markup the source gave us
(MathML from LaTeXML/KaTeX, or `$…$` TeX from Marker) and return SVG.
"""
from __future__ import annotations
import shutil
import subprocess
from bs4 import BeautifulSoup


def transform(soup: BeautifulSoup) -> BeautifulSoup:
    has_mathml = soup.find("math") is not None
    if not has_mathml:
        return soup
    if not shutil.which("mjpage"):
        # mjpage missing: leave MathML intact as a fallback; Kindle may render poorly
        # but it's better than silently dropping equations.
        return soup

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

    rendered = BeautifulSoup(result.stdout, "lxml")
    # mjpage wraps math with <mjx-container> which includes an inline <svg>.
    # Keep the SVG; strip interactive wrappers.
    for container in rendered.find_all("mjx-container"):
        svg = container.find("svg")
        if svg:
            container.replace_with(svg)
    return rendered
