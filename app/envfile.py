"""Load allow-listed settings from the project's .env without overriding real environment variables.
Never prints or returns values. Looks in <project>/.env then <project>/app/.env."""
from __future__ import annotations

import os
from pathlib import Path

ALLOWED = ("GROQ_API_KEY", "GROQ_MODEL", "DEEPGRAM_API_KEY", "DEEPGRAM_MODEL", "DEEPGRAM_LANGUAGE", "ENABLE_DEEPGRAM", "CLOUD_ONLY",
           "SCORER", "ANTHROPIC_API_KEY", "ANTHROPIC_MODEL", "ANTHROPIC_MAX_OUTPUT_TOKENS", "ANTHROPIC_EFFORT")


def load_env_file(path: str | None = None) -> None:
    root = Path(__file__).resolve().parents[1]
    candidates = [Path(path)] if path else [root / ".env", root / "app" / ".env"]
    lines: list[str] = []
    for f in candidates:
        try:
            lines = f.read_text().splitlines()
            break
        except OSError:
            continue
    for line in lines:
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        k = k.removeprefix("export ").strip()
        v = v.strip().strip("\"'")
        if k in ALLOWED and v and k not in os.environ:
            os.environ[k] = v
