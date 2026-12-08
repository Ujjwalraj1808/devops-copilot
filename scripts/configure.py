"""One-command setup: asks for the API keys, checks each one live, and writes .env.

    python scripts/configure.py          (Windows: py scripts\\configure.py)

Standard library only, so it runs before `uv sync` or Docker. Keys are typed hidden (getpass), sent only to their own
provider's API in a header (never in a URL), never printed, and written only to the local, git-ignored .env file.
Re-run it any time to change a key: press Enter to keep what is already set.
"""

from __future__ import annotations

import getpass
import json
import os
import re
import socket
import sys
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
ENV_FILE = ROOT / ".env"
EXAMPLE_FILE = ROOT / ".env.example"
GEMINI_MODELS_URL = "https://generativelanguage.googleapis.com/v1beta/models"
GROQ_MODELS_URL = "https://api.groq.com/openai/v1/models"
OLLAMA_TAGS_URL = "http://localhost:11434/api/tags"
DEFAULT_GROQ_MODEL = "qwen/qwen3.8-27b"
DEFAULT_OLLAMA_MODEL = "llama3.2:3b"
LINE_RE = re.compile(r"^\s*([A-Za-z_][A-Za-z0-9_]*)\s*=(.*)$")


# --- .env handling (pure functions, unit-tested) ---


def parse_env(text: str) -> dict[str, str]:
    values = {}
    for line in text.splitlines():
        m = LINE_RE.match(line)
        if m:
            value = re.split(r"\s+#", m.group(2), maxsplit=1)[0]  # drop an inline "  # comment"
            values[m.group(1)] = value.strip().strip('"').strip("'")
    return values


def set_env_values(text: str, updates: dict[str, str]) -> str:
    """Set KEY=value for each update: replace the existing `KEY=` line, else fill a commented `# KEY=` placeholder,
    else append. Comments and every other line are kept; no key is ever written twice."""
    lines = text.splitlines()
    pending = dict(updates)
    for commented in (False, True):  # real assignments first, then placeholders
        for i, line in enumerate(lines):
            is_comment = line.lstrip().startswith("#")
            if is_comment != commented:
                continue
            m = LINE_RE.match(line.lstrip().lstrip("#").lstrip()) if commented else LINE_RE.match(line)
            if m and m.group(1) in pending:
                lines[i] = f"{m.group(1)}={pending.pop(m.group(1))}"
    lines += [f"{key}={value}" for key, value in pending.items()]
    return "\n".join(lines) + "\n"


def port_is_free(port: int, host: str = "127.0.0.1") -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        try:
            s.bind((host, port))
        except OSError:
            return False
    return True


def pick_port(preferred: int = 8000, candidates: range = range(8010, 8100), is_free=port_is_free) -> int:
    if is_free(preferred):
        return preferred
    return next((p for p in candidates if is_free(p)), preferred)


# --- live checks (network) ---


USER_AGENT = "devops-copilot-setup/1.0"  # Groq's firewall rejects urllib's default agent (Cloudflare error 1010)


def http_get(url: str, headers: dict[str, str], timeout: float = 15) -> tuple[int, dict | None]:
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, **headers})
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return response.status, json.loads(response.read() or b"null")
    except urllib.error.HTTPError as e:
        return e.code, None
    except (urllib.error.URLError, TimeoutError, OSError):
        return 0, None


def check_gemini(key: str) -> str:
    status, _ = http_get(GEMINI_MODELS_URL, {"x-goog-api-key": key})
    if status == 200:
        return "ok"
    if status in (400, 401, 403):
        return "invalid key"
    if status == 429:
        return "valid, but rate-limited right now"
    return "could not check (no internet?)" if status == 0 else f"unexpected HTTP {status}"


def check_groq(key: str, model: str) -> str:
    status, body = http_get(GROQ_MODELS_URL, {"Authorization": f"Bearer {key}"})
    if status == 200:
        models = sorted(m.get("id", "") for m in (body or {}).get("data", []))
        if model in models:
            return "ok"
        return f"key ok, but model {model!r} is not offered; set GROQ_MODEL to one of: {', '.join(models[:6])}"
    if status == 401:
        return "invalid key"
    if status == 403:
        return "request blocked by Groq (HTTP 403: network or region); the key itself was not checked"
    return "could not check (no internet?)" if status == 0 else f"unexpected HTTP {status}"


def check_ollama(model: str) -> str:
    status, body = http_get(OLLAMA_TAGS_URL, {}, timeout=3)
    if status != 200:
        return "not running (optional: install from https://ollama.com)"
    names = {m.get("name", "") for m in (body or {}).get("models", [])}
    if model in names:
        return "ok"
    return f"running, but model not downloaded: run `ollama pull {model}`"


# --- interactive flow ---


def ask_key(label: str, current: str, env_value: str, required: bool) -> str:
    """Return the key to store ('' = none). Never echoes or prints a key."""
    if current:
        print(f"  {label}: already set in .env. Press Enter to keep it, or paste a new one.")
    elif env_value:
        answer = input(f"  {label} found in your system environment. Use it? [Y/n] ").strip().lower()
        if answer in ("", "y", "yes"):
            return env_value
    else:
        hint = "required for docs search" if required else "optional, press Enter to skip"
        print(f"  {label} ({hint}):")
    typed = getpass.getpass("  paste key (hidden): ").strip()
    return typed or current


def main() -> int:
    print("DevOps Copilot setup: keys are hidden while you type and are saved only to .env on this computer.\n")
    if ENV_FILE.exists():
        text = ENV_FILE.read_text(encoding="utf-8")
    else:
        text = EXAMPLE_FILE.read_text(encoding="utf-8") if EXAMPLE_FILE.exists() else ""
    current = parse_env(text)
    updates: dict[str, str] = {}

    print("1) Gemini (free key: https://aistudio.google.com/apikey)")
    gemini = ask_key("GEMINI_API_KEY", current.get("GEMINI_API_KEY", ""), os.environ.get("GEMINI_API_KEY", ""), True)
    if gemini:
        updates["GEMINI_API_KEY"] = gemini
        print(f"  check: {check_gemini(gemini)}\n")
    else:
        print("  skipped: docs answers will fall back to general chat\n")

    print("2) Groq, backup when Gemini is busy or out of quota (free key: https://console.groq.com)")
    groq_model = current.get("GROQ_MODEL") or DEFAULT_GROQ_MODEL
    groq = ask_key("GROQ_API_KEY", current.get("GROQ_API_KEY", ""), os.environ.get("GROQ_API_KEY", ""), False)
    if groq:
        updates["GROQ_API_KEY"] = groq
        print(f"  check: {check_groq(groq, groq_model)}\n")
    else:
        print("  skipped\n")

    ollama_model = current.get("OLLAMA_MODEL") or DEFAULT_OLLAMA_MODEL
    print(f"3) Ollama, local backup with no key or quota: {check_ollama(ollama_model)}\n")

    port = int(current["PORT"]) if current.get("PORT", "").isdigit() else pick_port()
    updates["PORT"] = str(port)
    note = "" if port == 8000 else " (8000 is in use on this computer)"
    print(f"4) Port: {port}{note}\n")

    ENV_FILE.write_text(set_env_values(text, updates), encoding="utf-8")
    print(
        f"Saved {ENV_FILE.name}. Start the app with:\n\n    docker compose up --build\n\nthen open http://127.0.0.1:{port}"
    )
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (KeyboardInterrupt, EOFError):
        print("\nCancelled; .env was not changed.")
        sys.exit(1)
