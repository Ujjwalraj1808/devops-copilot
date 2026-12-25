"""Local-only source preview. Treat every path from a log as untrusted."""

import re
import stat
from pathlib import Path

from devops_copilot import diagnose, redact

SOURCE = r"(?:py|[cm]?[jt]sx?|go|rs|java|kt|scala|c|cc|cpp|h|hpp|sh|rb|php|cs|swift|gradle)"
LOCATION = re.compile(rf"(?<![\w./:\\-])([\w./\\-]+\.{SOURCE}):(\d{{1,8}})\b")
SENSITIVE = re.compile(
    r"key|secret|token|password|passwd|credential|private|id_rsa|id_ed|auth|\.env|keystore|cert|session", re.IGNORECASE
)
LIMIT = 512 * 1024


def read(root: Path, file: str, line: int) -> dict | None:
    """Allow only bounded, ordinary source files below the checkout."""
    if not line or not re.fullmatch(rf"[\w./-]+\.{SOURCE}", file) or SENSITIVE.search(file):
        return None
    parts = file.removeprefix("./").split("/")
    if any(not part or part.startswith(".") or part.endswith(".") for part in parts):
        return None
    try:
        root = root.resolve(strict=True)
        path = root
        for part in parts:
            path = path / part
            if path.is_symlink() or path.is_junction() or path.is_reserved():
                return None
        if not path.resolve(strict=True).is_relative_to(root):
            return None
        info = path.stat()
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_size > LIMIT:
            return None
        with path.open("rb") as stream:
            raw = stream.read(LIMIT + 1)
        if len(raw) > LIMIT or b"\0" in raw:
            return None
        # Redact the full file before slicing, including multiline keys that start outside the window.
        safe, _ = redact.redact(diagnose.normalize(raw.decode("utf-8")))
    except (OSError, UnicodeError, RuntimeError, ValueError):
        return None
    rows = safe.split("\n")
    if rows and not rows[-1]:
        rows.pop()
    if not 1 <= line <= len(rows):
        return None
    start = max(0, min(line - 16, len(rows) - 30))
    return {
        "file": file,
        "line": line,
        "lines": [{"line": i + 1, "text": rows[i][:400]} for i in range(start, min(start + 30, len(rows)))],
    }


def preview(result: dict) -> dict | None:
    here = Path.cwd()
    root = next((p for p in (here, *here.parents) if (p / ".git").exists()), None)
    if root is None:
        return None
    error = result.get("error", {})
    if error.get("file") and error.get("line"):
        return read(root, error["file"], error["line"])
    for row in result["evidence"] + result["excerpt"]:
        if found := LOCATION.search(row["text"]):
            return read(root, found[1], int(found[2]))
    return None
