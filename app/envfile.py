"""Load allow-listed settings without overriding real environment variables. Never prints or returns values.

Sources, in order (a source only fills what is still missing):
  1. real runtime environment variables (a NON-EMPTY value always wins);
  2. optional Render Secret File /etc/secrets/.env: ONLY ANTHROPIC_API_KEY and DEEPGRAM_API_KEY, and it also
     replaces a variable that is defined but empty;
  3. <project>/.env then <project>/app/.env (local development; unchanged behaviour).
Diagnostics about the Secret File are names and booleans only, never values or file contents."""
from __future__ import annotations

import os
from pathlib import Path

ALLOWED = ("GROQ_API_KEY", "GROQ_MODEL", "GROQ_REASONING_EFFORT", "GROQ_MAX_COMPLETION_TOKENS", "DEEPGRAM_API_KEY", "DEEPGRAM_MODEL", "DEEPGRAM_LANGUAGE", "ENABLE_DEEPGRAM", "CLOUD_ONLY",
           "SCORER", "CORS_ORIGINS", "ANTHROPIC_API_KEY", "ANTHROPIC_MODEL", "ANTHROPIC_MAX_OUTPUT_TOKENS", "ANTHROPIC_EFFORT")


SECRET_FILE_PATH = "/etc/secrets/.env"
SECRET_FILE_KEYS = ("ANTHROPIC_API_KEY", "DEEPGRAM_API_KEY")
_secret_status: dict = {"present": False, "readable": False, "error": None, "keys_found": [], "used": []}
# PRIVATE diagnostic (server log only, never in /api/health): where the Anthropic key came from. No values, lengths or hashes.
_anthropic_diag: dict = {"source": "runtime_env", "secret_file_entries": 0, "selected_line": None}


def anthropic_key_diag() -> dict:
    """source: runtime_env | secret_file | local_env_file; entries = ANTHROPIC_API_KEY lines in the Secret File;
    selected_line = 1-based line number the key was read from (Secret File only)."""
    return dict(_anthropic_diag)


def _parse_env_lines(lines: list[str]):
    """Yield (name, value) for KEY=VALUE lines; ignores blanks, comments and anything without '='."""
    for line in lines:
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        yield k.removeprefix("export ").strip(), v.strip().strip("\"'")


def secret_file_status() -> dict:
    """Names and booleans only: was the Secret File there and readable, which key NAMES had a non-empty value in it,
    and which this process has used from it (because the runtime environment value was missing or empty)."""
    return {k: (list(v) if isinstance(v, list) else v) for k, v in _secret_status.items()}


def load_secret_file(path: str | None = None) -> dict:
    """Optional fallback for Render Secret Files. Loads ONLY the two API keys, and only where the runtime value is
    missing or empty. Never raises, never prints, and never records a value."""
    p = Path(path or SECRET_FILE_PATH)
    st = {"present": False, "readable": False, "error": None, "keys_found": [], "used": []}
    try:
        text = p.read_text()
        st["present"] = st["readable"] = True
    except FileNotFoundError:
        pass                                           # no Secret File: the normal case outside Render
    except OSError as e:                               # e.g. PermissionError: the file exists but cannot be read
        st["present"], st["error"] = True, type(e).__name__
    else:
        entries = 0
        for lineno, raw in enumerate(text.splitlines(), start=1):
            for k, v in _parse_env_lines([raw]):
                if k == "ANTHROPIC_API_KEY" and v:
                    entries += 1
                if k in SECRET_FILE_KEYS and v:
                    if k not in st["keys_found"]:
                        st["keys_found"].append(k)
                    if not os.environ.get(k):          # a non-empty runtime value always wins; empty is replaced
                        os.environ[k] = v
                        st["used"].append(k)
                        if k == "ANTHROPIC_API_KEY":
                            _anthropic_diag.update(source="secret_file", selected_line=lineno)
        _anthropic_diag["secret_file_entries"] = entries
    # "used" is cumulative for this process: the loader runs several times per request, and a later run finds the
    # variable already set, which must not erase the fact that the Secret File supplied it.
    st["used"] = sorted(set(_secret_status.get("used", [])) | set(st["used"]))
    _secret_status.update(st)
    return secret_file_status()


def load_env_file(path: str | None = None) -> None:
    if path is None:
        load_secret_file()                             # optional Render Secret File (the two API keys only)
    root = Path(__file__).resolve().parents[1]
    candidates = [Path(path)] if path else [root / ".env", root / "app" / ".env"]
    lines: list[str] = []
    for f in candidates:
        try:
            lines = f.read_text().splitlines()
            break
        except OSError:
            continue
    for k, v in _parse_env_lines(lines):
        if k in ALLOWED and v and k not in os.environ:
            os.environ[k] = v
            if k == "ANTHROPIC_API_KEY":
                _anthropic_diag.update(source="local_env_file")
