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
    assert got["method"] == "rules"
    if failure_id == "tests-failed":
        assert got["status"] == "not_enough_evidence" and got["test_failure"]["name"] == "test_total"
    else:
        assert got["status"] == "diagnosed"


def test_values_from_the_log_cannot_inject_commands():
    log = "##[group]Run x\n##[endgroup]\nsh: 1: foo;curl$(evil)`x`: not found\n##[error]Process completed with exit code 127."
    got = run(log)
    assert "$(" not in got["fix"] and "`x`" not in got["fix"]


def test_the_failing_step_wins_over_an_earlier_tolerated_error():
    log = "##[group]Run npm audit\n##[endgroup]\ncurl: (6) Could not resolve host: audit.example\n##[group]Run ./x.sh\n##[endgroup]\na.sh: line 1: ./x.sh: Permission denied\n##[error]Process completed with exit code 126."
    assert run(log)["known_failure"] == "script-permission-denied"


def test_recovered_error_is_not_root_cause():
    text = (LOGS.parent / "regressions" / "10-node.log").read_text(encoding="utf-8")
    got = run(text)
    assert got["status"] == "diagnosed" and got["known_failure"] is None
    assert "70000" in got["root_cause"] and got["error"]["symbol"] == "port"
    assert got["failing_step"] == "Run node scripts/check.mjs"
    assert got["first_error"]["line"] == 19 and got["evidence"] == [got["first_error"]]
    assert all(line["line"] >= 15 for line in got["excerpt"])


def test_related_lines_and_prerequisites_stay_inside_step():
    assert known_failures.find(["exit code 126", "./build: Permission denied"], range(1, 2)) is None
    lines = ["npm ERR! Found: old", "npm ERR! code ERESOLVE", "npm ERR! Found: current", "npm ERR! Found: later"]
    match = known_failures.find(lines, range(1, 3))
    assert match and match.related == (2,)
    assert known_failures.find(lines).failure.id == "npm-eresolve"


def test_earlier_error_does_not_fill_an_empty_api_step():
    text = "##[group]Run setup\n##[endgroup]\nnpm error ERESOLVE\n##[group]Run build\n##[endgroup]\nwaiting"
    got = run(text, step="Run build")
    assert got["first_error"] is None and not got["evidence"] and not got["known_failure"]


def test_repeated_step_names_do_not_merge_attempts():
    text = "##[group]Run build\n##[endgroup]\nnpm error ERESOLVE\n##[group]Run build\n##[endgroup]\n"
    text += "RangeError: invalid port\n##[error]Process completed with exit code 1."
    for kwargs in ({}, {"step": "Run build"}):
        got = run(text, **kwargs)
        assert got["known_failure"] is None and got["first_error"]["line"] == 6


@pytest.mark.parametrize("rule", ["job-timeout", "runner-lost", "service-container"])
def test_job_annotation_can_follow_the_failed_step(rule):
    annotation = (LOGS / f"{rule}.log").read_text(encoding="utf-8").split("##[error]", 1)[1].splitlines()[0]
    text = "##[group]Run build\n##[endgroup]\nwaiting\nPost job cleanup.\n##[error]" + annotation
    got = run(text, step="Run build")
    assert got["known_failure"] == rule and got["evidence"][0]["line"] == 5


def test_job_scope_is_explicit_and_action_timeout_is_local():
    assert {f.id for f in known_failures.load() if f.scope == "job"} == {
        "runner-lost",
        "service-container",
        "job-timeout",
    }
    lines = ["The action cache has timed out after 5 minutes.", "unknown failure"]
    assert known_failures.find(lines, range(1, 2)) is None
    assert known_failures.find(lines, range(1)) is not None


def test_other_jobs_cannot_supply_job_annotations():
    text = "other\tSetup\t2026-01-01T00:00:00Z The job running on runner x has exceeded the maximum execution time of 5 minutes.\n"
    text += "build\tTest\t2026-01-01T00:00:01Z ##[error]Process completed with exit code 1."
    assert run(text)["known_failure"] is None


@pytest.mark.parametrize(
    ("body", "expected"),
    [
        (
            "FAILED tests/test_cart.py::test_total - assert 3 == 4",
            {"file": "tests/test_cart.py", "name": "test_total", "actual": "3", "expected": "4"},
        ),
        (
            "FAIL src/cart.test.ts\n  ● Cart › total\n\n    Expected: 4\n    Received: 3\nTests: 1 failed, 2 passed",
            {"file": "src/cart.test.ts", "name": "Cart › total", "actual": "3", "expected": "4"},
        ),
        (
            "FAILED tests/test_cart.py::test_empty - KeyError: 'foo'",
            {"file": "tests/test_cart.py", "name": "test_empty"},
        ),
        ("Tests: 1 failed, 2 passed", {}),
        ("--- FAIL: TestTotal", {}),
    ],
)
def test_test_failure_is_a_symptom(body, expected):
    result = run(f"##[group]Run tests\n##[endgroup]\n{body}\n##[error]Process completed with exit code 1.")
    assert result["status"] == "not_enough_evidence"
    assert result["title"] == "Symptom: Tests failed"
    assert result["root_cause"] == diagnose.NOT_ENOUGH and result["confidence"] == "low"
    assert result["test_failure"] == expected
    markdown = diagnose.to_markdown(result)
    assert all(value in markdown for value in expected.values())
    assert "Symptom" in markdown and "not enough evidence" in markdown


def test_jest_does_not_mix_failures():
    result = run("FAIL a.test.js\n  ● first\nExpected: 4\n  ● second\nReceived: 2\nTests: 2 failed")
    assert result["test_failure"] == {"file": "a.test.js", "name": "first", "expected": "4"}


CURL = "##[group]Run ./check.sh\n##[endgroup]\ncurl: (6) Could not resolve host: mirror.example.org\n"
EXIT = "\n##[error]Process completed with exit code 1."


@pytest.mark.parametrize(
    "success", ["Retry succeeded", "Warning: Will retry in 1 second\nHTTP 200", "Retry successful"]
)
def test_recovered_dns_in_same_step(success):
    result = run(CURL + success + "\nRangeError: bad port 70000" + EXIT)
    assert result["known_failure"] is None and result["status"] == "diagnosed"
    assert "70000" in result["root_cause"] and result["error"]["symbol"] == "port"
    assert result["first_error"]["text"] == "RangeError: bad port 70000"
    assert result["evidence"] == [result["first_error"]]


@pytest.mark.parametrize("tail", ["", "Will retry in 1 second\nRetries exhausted", "HTTP 200 from another endpoint"])
def test_unrecovered_dns_is_still_the_cause(tail):
    result = run(CURL + tail + EXIT)
    assert result["known_failure"] == "network-failure" and result["status"] == "diagnosed"
    assert result["evidence"][0]["line"] == 3


def test_new_dns_failure_after_successful_retry():
    result = run(CURL + "Retry succeeded\ncurl: (6) Could not resolve host: registry.example.org" + EXIT)
    assert result["known_failure"] == "network-failure" and result["evidence"][0]["line"] == 5


def test_success_for_another_host_does_not_erase_dns_failure():
    result = run(CURL + "curl: (6) Could not resolve host: other.example.org\nRetry 1 succeeded" + EXIT)
    assert result["known_failure"] == "network-failure" and result["evidence"][0]["line"] == 3


RETRY = "Warning: Problem : timeout. Will retry in 1 seconds. 2 retries left.\n"
NPM_DNS = "##[group]Run npm ci && npm test\n##[endgroup]\nnpm WARN network getaddrinfo ENOTFOUND registry.example.org\n"


@pytest.mark.parametrize(
    "command", ["+ node scripts/check.mjs", "[command]/usr/bin/node app.js", "node app.js", "$ npm test"]
)
def test_curl_retry_reaches_next_command(command):
    result = run(CURL + RETRY + command + "\nRangeError: bad port 70000" + EXIT)
    assert result["known_failure"] is None and result["status"] == "diagnosed"
    assert "70000" in result["root_cause"] and result["error"]["symbol"] == "port"
    assert result["first_error"] == {"line": 6, "text": "RangeError: bad port 70000"}
    assert result["evidence"] == [result["first_error"]]


@pytest.mark.parametrize("added", ["added 42 packages, and audited 43 packages in 2s", "added 1 package in 1s"])
def test_npm_install_recovers_after_warning(added):
    result = run(NPM_DNS + added + "\nRangeError: bad port 70000" + EXIT)
    assert result["known_failure"] is None and result["status"] == "diagnosed"
    assert "70000" in result["root_cause"] and result["error"]["symbol"] == "port"
    assert result["first_error"]["line"] == 5 and result["evidence"] == [result["first_error"]]


@pytest.mark.parametrize(
    "text",
    [
        CURL + RETRY,
        CURL + RETRY + "curl: (6) Could not resolve host: mirror.example.org\n+ node cleanup.js",
        NPM_DNS + "npm ERR! code ENOTFOUND",
        NPM_DNS + "npm ERR! network request failed\nadded 42 packages",
        NPM_DNS + "npm WARN deprecated a package",
    ],
)
def test_network_failure_without_recovery(text):
    result = run(text + EXIT)
    assert result["known_failure"] == "network-failure" and result["status"] == "diagnosed"


def test_npm_later_dns_error_remains():
    result = run(NPM_DNS + "added 25 packages\nnpm ERR! getaddrinfo ENOTFOUND other.example.org" + EXIT)
    assert result["known_failure"] == "network-failure" and result["evidence"][0]["line"] == 5


@pytest.mark.parametrize(
    "error",
    [
        "RangeError: bad port 70000",
        "./app.go:8:2: undefined: processOrder",
        "TypeError: Cannot read properties of null",
    ],
)
def test_clear_failure_after_retry(error):
    got = run(CURL + RETRY + error + EXIT)
    assert got["known_failure"] is None and got["first_error"] == {"line": 5, "text": error}
    assert got["status"] == ("not_enough_evidence" if error.startswith("TypeError") else "diagnosed")


@pytest.mark.parametrize(
    "tail",
    [
        "Retries exhausted\nRangeError: bad port 70000",
        "curl: (6) Could not resolve host: mirror.example.org",
        "Error: Process completed with exit code 1.",
    ],
)
def test_dns_still_final(tail):
    assert run(CURL + RETRY + tail + EXIT)["known_failure"] == "network-failure"


def test_curl_dns_exit_code_survives_cleanup():
    result = run(CURL + RETRY + "+ echo cleanup" + EXIT.replace("code 1", "code 6"))
    assert result["known_failure"] == "network-failure" and result["evidence"][0]["line"] == 3
