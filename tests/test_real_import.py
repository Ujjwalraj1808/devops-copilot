import json
import subprocess
import sys
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "import_real_log.py"


def invoke(tmp_path, case, path):
    return subprocess.run(
        [sys.executable, str(SCRIPT), str(path), case, "--output", str(tmp_path / "real")],
        check=False,
        capture_output=True,
        text=True,
        timeout=30,
    )


def test_import_only_redacted(tmp_path):
    path = tmp_path / "input.log"
    value = "fake_" + "z" * 23
    path.write_text(f"one\n\x1b[31mAuthorization: Bearer {value}\x1b[0m\nthree\n")
    result = invoke(tmp_path, "public-1", path)
    assert result.returncode == 0 and value not in result.stderr + result.stdout
    saved = tmp_path / "real" / "public-1.json"
    data = json.loads(saved.read_text(encoding="utf8"))
    assert data["expected_cause"] == "" and data["id"] == "public-1"
    assert data["log"].splitlines()[2] == "three" and value not in saved.read_text()
    assert list(saved.parent.iterdir()) == [saved]
    saved.write_text("labelled")
    assert invoke(tmp_path, "public-1", path).returncode != 0 and saved.read_text() == "labelled"


@pytest.mark.parametrize(
    "name,ext,body",
    [("../outside", ".log", "input"), ("valid", ".env", "input"), ("valid", ".log", ""), ("valid", ".log", "a\0b")],
)
def test_reject_bad_input(tmp_path, name, ext, body):
    path = tmp_path / ("input" + ext)
    path.write_text(body)
    result = invoke(tmp_path, name, path)
    assert result.returncode == 2 and "error: " in result.stderr
    assert not list(tmp_path.rglob("*.json"))
