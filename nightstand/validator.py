"""Validate EPUB 3 output with epubcheck. Run before delivery to catch E999
triggers locally."""
from __future__ import annotations
import shutil
import subprocess
from pathlib import Path


class ValidationError(Exception):
    pass


def validate(epub_path: Path) -> list[str]:
    """Return the list of warning messages. Raise ValidationError on any error."""
    if not shutil.which("epubcheck"):
        return ["epubcheck not installed - skipping validation (install: brew install epubcheck)"]

    result = subprocess.run(
        ["epubcheck", str(epub_path)],
        capture_output=True,
        text=True,
        timeout=90,
    )
    output = (result.stdout or "") + "\n" + (result.stderr or "")

    errors: list[str] = []
    warnings: list[str] = []
    for line in output.splitlines():
        line = line.strip()
        if not line:
            continue
        lower = line.lower()
        if lower.startswith("error") or "error(" in lower:
            errors.append(line)
        elif lower.startswith("warning") or "warning(" in lower:
            warnings.append(line)

    if errors:
        raise ValidationError(
            "epubcheck reported errors (these will cause E999):\n" + "\n".join(errors)
        )
    return warnings
