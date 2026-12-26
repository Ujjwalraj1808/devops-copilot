import io
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
import yaml
from test_analyze import CLEAN, HARDENED, INVALID, WITH_ARTIFACT
from test_chat import CHUNKS, FakeGemini, FakeRetriever

from devops_copilot import analyze, cli, config, ghlogs, providers

ROOT = Path(__file__).parent.parent
LOG = ROOT / "tests/fixtures/logs/actions-token-permission.log"


@pytest.fixture(autouse=True)
def no_index(monkeypatch, tmp_path):
    monkeypatch.setattr(config, "CHROMA_DIR", tmp_path / "none")


def stdin(monkeypatch, data: bytes):
    monkeypatch.setattr(sys, "stdin", io.TextIOWrapper(io.BytesIO(data)))


def test_diagnose_a_file_without_llm(capsys, monkeypatch, tmp_path):
    fake = FakeGemini(monkeypatch)
    monkeypatch.chdir(tmp_path)
    assert cli.main(["diagnose", str(LOG), "--no-llm"]) == 0
    out = capsys.readouterr().out
    assert out.startswith("### CI failure:") and "**Evidence**" in out
    assert fake.calls == [] and list(tmp_path.iterdir()) == []  # no AI call, no data folder left behind


def test_diagnose_stdin_as_json_and_utf16(capsys, monkeypatch):
    stdin(monkeypatch, LOG.read_text(encoding="utf-8").encode("utf-16"))
    assert cli.main(["diagnose", "-", "--no-llm", "--json"]) == 0
    result = json.loads(capsys.readouterr().out)
    assert result["status"] == "diagnosed" and result["source"] == {"kind": "file", "name": "stdin"}


@pytest.mark.parametrize("source", ["file", "stdin"])
def test_recovered_failure_reports_port(capsys, monkeypatch, source):
    path = ROOT / "tests/fixtures/regressions/10-node.log"
    stdin(monkeypatch, path.read_bytes())
    assert cli.main(["diagnose", str(path) if source == "file" else "-", "--no-llm", "--json"]) == 0
    result = json.loads(capsys.readouterr().out)
    assert result["status"] == "diagnosed" and result["first_error"]["line"] == 19
    assert "70000" in result["root_cause"] and result["error"]["symbol"] == "port"


def test_diagnose_exit_codes(capsys, monkeypatch, tmp_path):
    stdin(monkeypatch, b"all good\n")
    assert cli.main(["diagnose", "-", "--no-llm"]) == 1
    assert cli.main(["diagnose", str(tmp_path / "missing.log")]) == 2
    (tmp_path / "empty.log").write_text(" \n")
    assert cli.main(["diagnose", str(tmp_path / "empty.log")]) == 2
    assert cli.main(["diagnose", "https://evil.example/actions/runs/1"]) == 2
    monkeypatch.setattr(config, "MAX_REMOTE_LOG_BYTES", 1024)
    (tmp_path / "big.log").write_text("x" * 2000)
    assert cli.main(["diagnose", str(tmp_path / "big.log")]) == 2
    err = capsys.readouterr().err
    assert "cannot read" in err and "is empty" in err and "not a GitHub Actions run URL" in err and "larger than" in err


def test_diagnose_url_uses_the_shared_fetcher(capsys, monkeypatch):
    seen = []

    def fetch(ref):
        seen.append(ref)
        return ghlogs.FetchedLog(
            LOG.read_text(encoding="utf-8"), "o/r", "https://github.com/o/r", "build", None, None, None
        )

    monkeypatch.setattr(ghlogs, "fetch", fetch)
    assert cli.main(["diagnose", "https://github.com/o/r/actions/runs/7/attempts/2", "--no-llm"]) == 0
    assert seen == [ghlogs.RunRef("o", "r", 7, None, 2)]


def test_analyze_a_repository(capsys, tmp_path):
    folder = tmp_path / ".github" / "workflows"
    folder.mkdir(parents=True)
    (folder / "a.yml").write_text(HARDENED)
    (tmp_path / "other.yml").write_text("a: 1\n")
    assert cli.main(["analyze", str(tmp_path), "--no-llm", "--json"]) == 0
    (result,) = json.loads(capsys.readouterr().out)
    assert result["file"].endswith("/a.yml") and result["security"] == []
    (folder / "b.yaml").write_text(INVALID)
    (folder / "c.yml").write_text(WITH_ARTIFACT)
    assert cli.main(["analyze", str(tmp_path), "--no-llm"]) == 1
    out = capsys.readouterr().out
    assert "Invalid YAML" in out and "Security:" in out and "Waste:" in out and "+          retention-days: 7" in out
    assert "S1" in out and "+    timeout-minutes:" not in out


def test_analyze_problems_exit_2(capsys, monkeypatch, tmp_path):
    assert cli.main(["analyze", str(tmp_path)]) == 2
    assert cli.main(["analyze", str(tmp_path / "missing")]) == 2

    def missing(text):
        raise FileNotFoundError

    monkeypatch.setattr(analyze, "run_zizmor", missing)
    stdin(monkeypatch, HARDENED.encode())
    assert cli.main(["analyze", "-", "--no-llm"]) == 2
    assert "not checked, tool not available: zizmor" in capsys.readouterr().err


def test_analyze_explains_with_the_llm_and_survives_without(capsys, monkeypatch):
    FakeGemini(monkeypatch, answer="Pin the action.")
    monkeypatch.setattr(cli, "open_docs", lambda: FakeRetriever(CHUNKS))
    stdin(monkeypatch, CLEAN.encode())
    assert cli.main(["analyze", "-"]) == 1
    assert "AI explanation:\nPin the action." in capsys.readouterr().out

    def down(*a):
        raise providers.ProviderError("gemini", "HTTP 503", 503)
        yield

    monkeypatch.setattr(providers, "stream", down)
    stdin(monkeypatch, CLEAN.encode())
    assert cli.main(["analyze", "-"]) == 1
    captured = capsys.readouterr()
    assert "Security:" in captured.out and "no AI explanation" in captured.err


# --- the GitHub Action ---


def test_action_is_pinned_and_free_of_template_injection():
    action = yaml.safe_load((ROOT / "action.yml").read_text(encoding="utf-8"))
    for step in action["runs"]["steps"]:
        assert "${{" not in step.get("run", "")
        if "uses" in step:
            assert len(step["uses"].split("@")[1]) == 40
    assert action["inputs"]["comment"]["default"] == "false"


def bash() -> str | None:
    found = shutil.which("bash")
    if os.name != "nt":
        return found
    git = shutil.which("git")  # Git Bash, not the WSL launcher in System32
    candidates = [p / "bin" / "bash.exe" for p in Path(git).parents[1:3]] if git else []
    return next((str(p) for p in candidates if p.is_file()), None)


@pytest.mark.skipif(bash() is None, reason="bash is not installed")
@pytest.mark.parametrize(
    ("code", "key", "comment", "existing"),
    [(0, "", "false", ""), (1, "k", "true", ""), (0, "", "true", "42"), (2, "", "true", "")],
)
def test_action_script(tmp_path, code, key, comment, existing):
    """The real script with stand-ins for uv and gh that record their arguments."""
    stubs = tmp_path / "bin"
    stubs.mkdir()
    (stubs / "uv").write_text(
        f'#!/bin/bash\necho "uv $*" >>"$CALLS"\necho "::error::DIAGNOSIS"\nexit {code}\n', newline="\n"
    )
    (stubs / "gh").write_text(
        f'#!/bin/bash\necho "gh $*" >>"$CALLS"\n[[ "$*" == *--paginate* ]] && echo "{existing}"\nexit 0\n', newline="\n"
    )
    for stub in stubs.iterdir():
        stub.chmod(0o755)
    calls, summary = tmp_path / "calls", tmp_path / "summary"
    env = {
        **os.environ,
        "CALLS": calls.as_posix(),
        "GITHUB_STEP_SUMMARY": summary.as_posix(),
        "GITHUB_ACTION_PATH": ROOT.as_posix(),
        "RUNNER_TEMP": tmp_path.as_posix(),
        "GITHUB_SERVER_URL": "https://github.com",
        "GITHUB_REPOSITORY": "o/r",
        "GITHUB_RUN_ID": "7",
        "GITHUB_RUN_ATTEMPT": "2",
        "GITHUB_TOKEN": "t",
        "GEMINI_API_KEY": key,
        "GROQ_API_KEY": "",
        "LOG_FILE": "",
        "WORKFLOW_FILE": "",
        "COMMENT": comment,
        "PR_NUMBER": "5",
        "STUBS": stubs.as_posix(),
    }
    script = 'PATH="$(cd "$STUBS" && pwd):$PATH"; . scripts/action.sh'
    proc = subprocess.run([bash(), "-c", script], cwd=ROOT, env=env, capture_output=True, text=True, check=False)
    assert proc.returncode == 0, proc.stderr
    assert "DIAGNOSIS" not in proc.stdout  # log text on stdout could be read as a workflow command
    lines = calls.read_text().splitlines()
    assert lines[0].endswith("-- https://github.com/o/r/actions/runs/7/attempts/2")
    assert ("--no-llm" in lines[0]) is (not key)
    if code == 2:
        assert len(lines) == 1 and "::warning::" in proc.stdout and not summary.exists()
        return
    assert summary.read_text().startswith("<!-- devops-copilot -->\n::error::DIAGNOSIS")
    if comment == "false":
        assert len(lines) == 1
    else:
        assert lines[2].startswith(
            "gh api --silent -X PATCH repos/o/r/issues/comments/42"
            if existing
            else "gh api --silent repos/o/r/issues/5/comments"
        )


def test_powershell_redirect_files_are_text():
    from devops_copilot import files

    assert files.extract("a.log", "Error: boom".encode("utf-16")).text.strip() == "Error: boom"
