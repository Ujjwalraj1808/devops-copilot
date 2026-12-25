import io
import json
import sys

import pytest
from test_chat import FakeGemini

from devops_copilot import cli, config


@pytest.fixture
def repo(tmp_path, monkeypatch):
    root = tmp_path / "checkout"
    root.mkdir()
    (root / ".git").mkdir()
    monkeypatch.chdir(root)
    monkeypatch.setattr(config, "CHROMA_DIR", tmp_path / "absent")
    return root


def invoke(capsys, monkeypatch, file="app.py", *flags):
    text = f"  File \"{file}\", line 20, in main\nNameError: name 'missing' is not defined\n"
    monkeypatch.setattr(sys, "stdin", io.TextIOWrapper(io.BytesIO(text.encode())))
    assert cli.main(["diagnose", "-", "--no-llm", *flags]) == 0
    return capsys.readouterr().out


def test_window(repo, capsys, monkeypatch):
    fake = FakeGemini(monkeypatch)
    content = [f"row{i}" for i in range(1, 51)]
    content[19] = 'password = "fake_value_for_test"'
    (repo / "app.py").write_text("\n".join(content))
    output = invoke(capsys, monkeypatch, "app.py", "--json")
    context = json.loads(output)["source_context"]
    assert len(context["lines"]) == 30 and context["line"] == 20
    assert context["lines"][0]["line"] == 5 and context["lines"][-1]["line"] == 34
    assert "fake_value" not in output and "row19" in output
    human = invoke(capsys, monkeypatch)
    assert "row19" in human and "fake_value" not in human and "app.py:20" in human
    assert "row19" not in invoke(capsys, monkeypatch, "app.py", "--no-source")
    assert not fake.calls


@pytest.mark.parametrize(
    "file",
    [
        "../outside.py",
        "/outside.py",
        "C:\\outside.py",
        r"..\outside.py",
        ".env",
        ".env.py",
        "config.env.py",
        "secret.py",
        "my_keys.py",
        "id_rsa.py",
        "key.pem",
        "tokens.py",
        "credentials/app.py",
        ".git/app.py",
        "a.py:other.py",
        "notes.txt",
    ],
)
def test_blocked(repo, file):
    from devops_copilot.source_context import read

    if not file.startswith(("/", "C:", "..\\")) and ":" not in file:
        path = repo / file
        path.parent.mkdir(exist_ok=True)
        path.write_text("blocked\n" * 40)
    assert read(repo, file, 20) is None


def test_symlink(repo, monkeypatch):
    from pathlib import Path

    from devops_copilot.source_context import read

    target = repo / "app.py"
    if sys.platform != "win32":
        outside = repo.parent / "external.py"
        outside.write_text("blocked")
        target.symlink_to(outside)
        assert read(repo, "app.py", 1) is None
        return
    target.write_text("blocked")
    original = Path.is_symlink
    monkeypatch.setattr(Path, "is_symlink", lambda p: p == target or original(p))
    assert read(repo, "app.py", 1) is None


def test_location_before_exit(repo, capsys, monkeypatch):
    (repo / "app.py").write_text("selected_line\n")
    monkeypatch.setattr(
        sys, "stdin", io.TextIOWrapper(io.BytesIO(b"app.py:1:10\n##[error]Process completed with exit code 1.\n"))
    )
    assert cli.main(["diagnose", "-", "--no-llm"]) == 1
    assert "selected_line" in capsys.readouterr().out


def test_location_without_parser(repo, capsys, monkeypatch):
    (repo / "app.py").write_text("source_sample\n")
    monkeypatch.setattr(sys, "stdin", io.TextIOWrapper(io.BytesIO(b"app.py:1: error: build failed\n")))
    assert cli.main(["diagnose", "-", "--no-llm"]) == 1
    assert "source_sample" in capsys.readouterr().out
