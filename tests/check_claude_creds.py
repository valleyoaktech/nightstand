"""Quick check that your configured Claude credentials work.
Tries OAuth token first (if set), else API key.

    source .venv/bin/activate
    python tests/check_claude_creds.py
"""
from __future__ import annotations
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import anthropic  # noqa: E402

from kindletools.config import settings  # noqa: E402
from kindletools.marker_services import CLAUDE_CODE_PREAMBLE, OAUTH_BETA  # noqa: E402


def main() -> int:
    if settings.anthropic_oauth_token:
        print("→ Testing Claude OAuth token (Pro/Teams plan)")
        client = anthropic.Anthropic(
            auth_token=settings.anthropic_oauth_token,
            default_headers={"anthropic-beta": OAUTH_BETA},
        )
        system = f"{CLAUDE_CODE_PREAMBLE}\n\nReply with 'OK' only."
    elif settings.anthropic_api_key:
        print("→ Testing Claude API key")
        client = anthropic.Anthropic(api_key=settings.anthropic_api_key)
        system = "Reply with 'OK' only."
    else:
        print("No credentials set. Put ANTHROPIC_OAUTH_TOKEN or ANTHROPIC_API_KEY in .env.")
        return 1

    print(f"  model: {settings.marker_llm_model}")
    try:
        resp = client.messages.create(
            model=settings.marker_llm_model,
            max_tokens=16,
            system=system,
            messages=[{"role": "user", "content": "ping"}],
        )
        text = resp.content[0].text.strip()
        print(f"  response: {text!r}")
        print("✓ credentials work")
        return 0
    except anthropic.APIError as e:
        print(f"✗ API error: {type(e).__name__}: {e}")
        return 2


if __name__ == "__main__":
    sys.exit(main())
