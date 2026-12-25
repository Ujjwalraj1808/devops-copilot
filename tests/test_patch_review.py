"""Workflow changes need explicit review even when both linters are quiet."""

import pytest

from devops_copilot import diagnose

BASE = """on: push
permissions:
  contents: read
jobs:
  build:
    runs-on: ubuntu-latest
    steps:
      - run: npm ci
      - run: npm test
"""


def test_npm_test_or_true_requires_review():
    patch = diagnose.check_patch(BASE, BASE.replace("npm test", "npm test || true"))
    assert not patch["verified"], (patch["verified"], patch["warnings"])
    assert patch["verification_status"] == "manual_review" and patch["warnings"]
    assert patch["checks"]["actionlint"] and patch["checks"]["zizmor"]


@pytest.mark.parametrize(
    ("change", "warning"),
    [
        pytest.param("npm test; exit 0", "command", id="exit-zero"),
        pytest.param("|\n          set +e\n          npm test", "command", id="set-plus-e"),
        pytest.param("echo tests", "command", id="replaced-test"),
        pytest.param("npm test\n        continue-on-error: true", "continue-on-error", id="step-continue"),
        pytest.param("npm test\n        if: ${{ false }}", "if", id="disabled-step"),
        pytest.param(
            "npm test\n        env:\n          KEY: ${{ secrets.TEST_ONLY }}", "adds secret TEST_ONLY", id="new-secret"
        ),
        pytest.param("npm test\n      - uses: actions/checkout@v4", "adds action actions/checkout", id="new-action"),
    ],
)
def test_step_changes_require_review(change, warning):
    patch = diagnose.check_patch(BASE, BASE.replace("npm test", change))
    assert not patch["verified"] and patch["verification_status"] == "manual_review"
    assert any(warning in message for message in patch["warnings"])


@pytest.mark.parametrize(
    ("change", "warning"),
    [
        pytest.param("if: ${{ false }}", "if", id="disabled-job"),
        pytest.param("continue-on-error: true", "continue-on-error", id="job-continue"),
        pytest.param("permissions: {contents: write}", "permissions", id="job-write"),
        pytest.param("permissions: {contents: read, issues: read}", "permissions", id="added-read"),
    ],
)
def test_job_changes_require_review(change, warning):
    patched = BASE.replace("    runs-on:", f"    {change}\n    runs-on:")
    patch = diagnose.check_patch(BASE, patched)
    assert not patch["verified"] and patch["verification_status"] == "manual_review"
    assert any(warning in message for message in patch["warnings"])


@pytest.mark.parametrize(
    ("before", "after", "warning"),
    [
        pytest.param(BASE, BASE.replace("contents: read", "contents: write"), "permissions", id="workflow-write"),
        pytest.param(BASE, BASE.replace("      - run: npm test\n", ""), "removes steps", id="removed-test"),
        pytest.param(
            BASE + "  unit:\n    runs-on: ubuntu-latest\n    steps:\n      - run: npm test\n",
            BASE,
            "removes job unit",
            id="removed-job",
        ),
        pytest.param(
            BASE.replace("    runs-on:", "    needs: unit\n    runs-on:")
            + "  unit:\n    runs-on: ubuntu-latest\n    steps:\n      - run: npm test\n",
            BASE + "  unit:\n    runs-on: ubuntu-latest\n    steps:\n      - run: npm test\n",
            "needs",
            id="removed-needs",
        ),
        pytest.param(
            BASE.replace("npm test", "npm test\n        id: test"),
            BASE.replace("npm test", "npm test\n        id: other"),
            "id",
            id="changed-id",
        ),
    ],
)
def test_structural_change_requires_review(before, after, warning):
    patch = diagnose.check_patch(before, after)
    assert not patch["verified"] and patch["verification_status"] == "manual_review"
    assert any(warning in message for message in patch["warnings"])


def test_clean_repair_and_failed_checks_are_distinct(monkeypatch):
    before = BASE.replace("npm test", "./test.sh")
    after = before.replace("./test.sh", "bash ./test.sh")
    checked = diagnose.check_patch(before, after)
    assert checked["verification_status"] == "checked" and checked["verified"]
    assert diagnose.check_patch(before, "jobs: [")["verification_status"] == "failed"
    invalid = diagnose.check_patch(BASE, BASE.replace("ubuntu-latest", "wrong-runner"))
    assert invalid["verification_status"] == "manual_review" and not invalid["verified"]
    assert invalid["checks"]["actionlint"] is False and invalid["checks"]["new_issues"]

    def missing(text):
        raise FileNotFoundError

    monkeypatch.setattr(diagnose.analyze, "run_actionlint", missing)
    assert diagnose.check_patch(before, after)["verification_status"] == "failed"


def test_read_only_reduction_and_unchanged_settings_are_allowed():
    before = BASE.replace("contents: read", "contents: write").replace("npm test", "npm test\n        if: success()")
    patch = diagnose.check_patch(before, before.replace("contents: write", "contents: read"))
    assert patch["verification_status"] == "checked" and not patch["warnings"]


def test_manual_review_reaches_markdown_and_sse():
    from test_diagnose import run

    result = run(use_llm=False)[0]
    result["patch"] = diagnose.check_patch(BASE, BASE.replace("npm test", "npm test || true"))
    markdown = diagnose.to_markdown(result)
    assert "Manual review required" in markdown and "command" in markdown
    done = list(diagnose.events(result))[-1]["diagnosis"]
    assert done["comment"] == markdown and done["patch"]["verification_status"] == "manual_review"


def test_automatic_repair_with_a_command_change_is_withheld(monkeypatch):
    from devops_copilot import workflowtrim_adapter

    monkeypatch.setattr(workflowtrim_adapter, "repair", lambda text: text.replace("npm test", "npm test || true"))
    got = diagnose.analyze.analyze(BASE)
    assert not got["diff"] and got["repaired_yaml"] is None and "review" in got["repair_note"].lower()


FULL = """on:
  push:
  pull_request:
permissions:
  contents: read
jobs:
  test:
    runs-on: ubuntu-latest
    timeout-minutes: 20
    strategy:
      matrix:
        node: [18, 20]
    steps:
      - uses: actions/checkout@11bd71901bbe5b1630ceea73d27597364c9af683
        with:
          ref: main
      - run: npm test
        env:
          MODE: test
"""


@pytest.mark.parametrize(
    ("old", "new", "path"),
    [
        ("  pull_request:\n", "", "on.pull_request"),
        ("  push:", "  push:\n    paths-ignore: ['**']", "on.push.paths-ignore"),
        ("[18, 20]", "[20]", "jobs.test.strategy.matrix.node"),
        ("MODE: test", "MODE: skip", "jobs.test.steps[1].env.MODE"),
        ("jobs:", "env: {SKIP_TESTS: '1'}\njobs:", "env.SKIP_TESTS"),
        ("timeout-minutes: 20", "timeout-minutes: 1", "jobs.test.timeout-minutes"),
        ("ubuntu-latest", "self-hosted", "jobs.test.runs-on"),
        ("jobs:", "defaults:\n  run:\n    working-directory: sub\njobs:", "defaults.run.working-directory"),
        ("ref: main", "ref: other", "jobs.test.steps[0].with.ref"),
        ("on:\n  push:\n  pull_request:", "'on': push", "on"),
        ("MODE: test", "MODE: test\n          OTHER: 1", "jobs.test.steps[1].env.OTHER"),
    ],
)
def test_whole_workflow_requires_review(old, new, path):
    patch = diagnose.check_patch(FULL, FULL.replace(old, new))
    assert (patch["verification_status"], patch["verified"]) == ("manual_review", False), patch["warnings"]
    assert any(f"changes {path}" in w for w in patch["warnings"]), patch["warnings"]


def test_safe_format_and_quoted_on():
    patch = diagnose.check_patch(FULL, "# comment\n" + FULL.replace("on:\n", "'on':\n").replace("[18, 20]", "[18,20]"))
    assert patch["verified"] and not patch["warnings"]


def test_strict_suggestion():
    from test_workflow_verification import CANDIDATE, ORIGINAL

    patch = diagnose.check_patch(ORIGINAL, CANDIDATE)
    assert patch["verification_status"] == "manual_review" and not patch["verified"]
    assert any("with.retention-days" in w for w in patch["warnings"])


def test_lint_summary_for_manual_review():
    from test_diagnose import run

    result = run(use_llm=False)[0]
    result["patch"] = diagnose.check_patch(BASE, BASE.replace("npm test", "npm test || true"))
    text = diagnose.to_markdown(result)
    assert "Manual review required" in text and "actionlint: pass" in text and "zizmor: pass" in text
