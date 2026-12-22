"""Every known failure is recognised in its fixture log, with the right step and an existing evidence line."""

import json
from pathlib import Path

import pytest

from devops_copilot import diagnose, known_failures

LOGS = Path(__file__).parent / "fixtures" / "logs"
EXPECTED = json.loads((LOGS / "expected.json").read_text(encoding="utf-8"))


class NoDocs:
    def keyword_search(self, query, n):
        return []


def run(text, **kwargs):
    return diagnose.diagnose(diagnose.Request(text, **kwargs), NoDocs(), False, {})


def test_every_entry_has_a_fixture_and_unique_id():
    ids = [f.id for f in known_failures.load()]
    assert len(ids) == len(set(ids)) >= 25
    assert set(ids) == set(EXPECTED) == {p.stem for p in LOGS.glob("*.log")}


@pytest.mark.parametrize("failure_id", sorted(EXPECTED))
def test_fixture(failure_id):
    text = (LOGS / f"{failure_id}.log").read_text(encoding="utf-8")
    want, got = EXPECTED[failure_id], run(text)
    assert got["known_failure"] == failure_id
    assert got["failing_step"] == want["step"] and got["exit_code"] == want["exit_code"]
    assert any(want["evidence"] in e["text"] for e in got["evidence"])
    original = text.split("\n")
    for item in [*got["evidence"], got["first_error"]]:
        assert item["text"].rstrip("…") in original[item["line"] - 1]  # the numbers are those of the original log
    for key in ("root_cause", "fix", "verify"):
        assert got[key] and not known_failures.PLACEHOLDER_RE.search(got[key].replace("{{", ""))
    assert got["status"] == "diagnosed" and got["method"] == "rules"


def test_values_from_the_log_cannot_inject_commands():
    log = "##[group]Run x\n##[endgroup]\nsh: 1: foo;curl$(evil)`x`: not found\n##[error]Process completed with exit code 127."
    got = run(log)
    assert "$(" not in got["fix"] and "`x`" not in got["fix"]


def test_the_failing_step_wins_over_an_earlier_tolerated_error():
    log = "##[group]Run npm audit\n##[endgroup]\ncurl: (6) Could not resolve host: audit.example\n##[group]Run ./x.sh\n##[endgroup]\na.sh: line 1: ./x.sh: Permission denied\n##[error]Process completed with exit code 126."
    assert run(log)["known_failure"] == "script-permission-denied"
