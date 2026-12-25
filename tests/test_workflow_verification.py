"""Both repair paths must validate the exact candidate against the same baseline."""

from pathlib import Path

import pytest
from test_analyze import WITH_ARTIFACT

from devops_copilot import analyze, diagnose, workflowtrim_adapter

ORIGINAL = WITH_ARTIFACT
CANDIDATE = ORIGINAL + "          retention-days: 7\n"


def test_automatic_repair_lints_each_version_once(monkeypatch):
    calls = {"actionlint": [], "zizmor": []}
    real = analyze.subprocess.run
    workflowtrim_adapter.workflowtrim_repair.actionlint_errors.cache_clear()

    def record(args, **kwargs):
        tool = Path(args[0]).stem
        if tool in calls:
            calls[tool].append(kwargs["input"])
        return real(args, **kwargs)

    monkeypatch.setattr(analyze.subprocess, "run", record)
    result = analyze.analyze(ORIGINAL)
    assert result["repaired_yaml"] == CANDIDATE
    assert calls == {"actionlint": [ORIGINAL, CANDIDATE], "zizmor": [ORIGINAL, CANDIDATE]}


@pytest.mark.parametrize("tool", ["actionlint", "zizmor"])
@pytest.mark.parametrize("problem", ["missing_before", "missing_after", "new_issue", "duplicate"])
def test_both_paths_block_incomplete_or_worse_checks(monkeypatch, tool, problem):
    def check(text):
        if (problem == "missing_before" and text == ORIGINAL) or (problem == "missing_after" and text == CANDIDATE):
            raise FileNotFoundError(tool)
        count = int(problem == "duplicate") + int(text == CANDIDATE and problem in {"new_issue", "duplicate"})
        return [{"tool": tool, "rule": "sample", "message": "problem", "line": 2 + i} for i in range(count)]

    monkeypatch.setattr(analyze, "run_actionlint", lambda _: [])
    monkeypatch.setattr(analyze, "run_zizmor", lambda _: [])
    monkeypatch.setattr(analyze, f"run_{tool}", check)
    monkeypatch.setattr(workflowtrim_adapter, "repair", lambda _: CANDIDATE)
    result = analyze.analyze(ORIGINAL)
    assert result["repaired_yaml"] is None and result["diff"] == "" and result["repair_note"]
    patch = diagnose.check_patch(ORIGINAL, CANDIDATE)
    assert not patch["verified"]
    if problem.startswith("missing"):
        assert patch["checks"][tool] is None
    else:
        assert patch["checks"][tool] is False and len(patch["checks"]["new_issues"]) == 1


def test_both_paths_allow_unchanged_findings_on_shifted_lines(monkeypatch):
    def shifted(text):
        return [{"tool": "actionlint", "message": "same", "line": 3 if text == ORIGINAL else 4}]

    monkeypatch.setattr(analyze, "run_actionlint", shifted)
    monkeypatch.setattr(analyze, "run_zizmor", lambda _: [])
    monkeypatch.setattr(workflowtrim_adapter, "repair", lambda _: CANDIDATE)
    assert analyze.analyze(ORIGINAL)["repaired_yaml"] == CANDIDATE
    assert diagnose.check_patch(ORIGINAL, "# shifted line\n" + ORIGINAL)["verified"]
    assert diagnose.check_patch(ORIGINAL, CANDIDATE)["verification_status"] == "manual_review"


def test_broken_candidate_is_not_published(monkeypatch):
    monkeypatch.setattr(workflowtrim_adapter, "repair", lambda _: "jobs: [")
    result = analyze.analyze(ORIGINAL)
    assert result["repaired_yaml"] is None and not result["diff"]
    assert not diagnose.check_patch(ORIGINAL, "jobs: [")["verified"]
