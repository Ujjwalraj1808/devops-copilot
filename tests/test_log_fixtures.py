"""Review regressions are separate from the scored corpus."""

import json
import re
from pathlib import Path

import pytest
from test_diagnose import run

ROOT = Path(__file__).resolve().parents[1]
REVIEW = ROOT / "tests/fixtures/review"
CASES = [json.loads(line) for line in (ROOT / "eval/failures/cases.jsonl").read_text(encoding="utf-8").splitlines()]


def test_all_scored_timestamps():
    assert len({case["log"] for case in CASES}) == 58
    for case in CASES:
        lines = (ROOT / case["log"]).read_text(encoding="utf-8").splitlines()
        assert lines and all(re.match(r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d\.\d{7}Z ", line) for line in lines)


@pytest.mark.parametrize(
    ("name", "step", "rule"),
    [
        ("01-npm", "npm ci", "npm-lockfile-out-of-sync"),
        ("02-pip", "python -m pip install -r requirements.txt", "pip-conflict"),
        ("03-docker", "docker build -t api .", "docker-copy-not-found"),
        ("04-tests", "pytest -q", "tests-failed"),
        ("05-permission", "gh pr comment 42 --body summary", "actions-token-permission"),
        ("06-timeout", "./ci/integration.sh", "job-timeout"),
        ("07-postgres", "alembic upgrade head", None),
        ("08-rust", "cargo build --locked", None),
        ("09-helm", "helm upgrade api ./chart", None),
        ("10-node", "node scripts/check.mjs", None),
    ],
)
def test_review_regression(name, step, rule):
    path = REVIEW / f"{name}.log"
    assert path not in {ROOT / case["log"] for case in CASES}
    result, _ = run(path.read_text(encoding="utf-8"), use_llm=False)
    assert result["failing_step"] == f"Run {step}"
    assert result["known_failure"] == rule
    if name == "10-node":
        assert result["status"] == "diagnosed" and "70000" in result["root_cause"]
        assert result["evidence"][0]["line"] == 19
    elif name == "08-rust":
        assert result["status"] == "diagnosed" and "-lpq" in result["root_cause"]
        assert result["evidence"][0]["line"] == 13 and result["error"]["symbol"] == "pq"
    elif rule is None:
        assert result["status"] == "not_enough_evidence"
