import pytest
from test_known_failures import EXIT, run

from devops_copilot import known_failures


@pytest.mark.parametrize(
    "text", ["--- PASS: TestPageNotFound (0.00s)", "--- FAIL: TestPageNotFound", "throws RouteNotFound error"]
)
def test_names_are_not_network_failures(text):
    got = run(text + EXIT)
    assert got["status"] == "not_enough_evidence" and got["known_failure"] != "network-failure"


@pytest.mark.parametrize("code", ["ENOTFOUND", "EAI_AGAIN", "ETIMEDOUT", "ECONNRESET"])
def test_whole_network_code(code):
    for token in [code.lower(), "Test" + code, code + "_handler"]:
        assert known_failures.find([f"read {token} server"]) is None
    assert run(f"Error: {code}" + EXIT)["known_failure"] == "network-failure"


@pytest.mark.parametrize(
    "text",
    ["npm error code ENOTFOUND", "curl: (6) Could not resolve host", "curl: (6) Could not resolve host: example.org"],
)
def test_terminal_network(text):
    got = run(text + EXIT.replace("code 1", "code 6" if text.startswith("curl") else "code 1"))
    assert got["status"] == "diagnosed" and got["known_failure"] == "network-failure"


@pytest.mark.parametrize(
    "token,template",
    [
        ("ENOSPC", "{}"),
        ("EADDRINUSE", "{} :8080"),
        ("ERR_OSSL_EVP_UNSUPPORTED", "{}"),
        ("ResolutionImpossible", "{}"),
        ("OOMKilled", "{}"),
        ("ImagePullBackOff", "{}"),
        ("ErrImagePull", "{}"),
        ("CrashLoopBackOff", "{}"),
        ("ERESOLVE", "npm error code {}"),
        ("ENEEDAUTH", "npm error code {}"),
        ("E401", "npm error code {}"),
        ("TS2322", "error {}: wrong type"),
        ("ACTIONS_ID_TOKEN_REQUEST_URL", "Unable to get {}"),
        ("ModuleNotFoundError", "{}: No module named 'a'"),
    ],
)
def test_other_machine_codes(token, template):
    assert known_failures.find([template.format(token)]) is not None
    for invalid in (token.lower(), "Other" + token, token + "Test"):
        assert known_failures.find([template.format(invalid)]) is None


@pytest.mark.parametrize("code,error", [(126, "./run: Permission denied"), (127, "sh: 1: bad: not found")])
def test_exit_code_must_be_complete(code, error):
    assert known_failures.find([error, f"exit code {code}"]) is not None
    assert known_failures.find([error, f"exit code {code}0"]) is None


@pytest.mark.parametrize(
    "text",
    [
        "Temporary failure in name resolution\n--- PASS: TestDNS\n--- FAIL: TestSum",
        "Error: read ECONNRESET\n\u2713 retries on reset\n\u2715 adds numbers\nTests: 1 failed, 1 passed",
        "E   assert 1 == 2\n--- Captured log call ---\nWARNING  Could not resolve host: metrics.local\nFAILED tests/a.py::test_x - assert 1 == 2",
        "error TS2322: wrong type\ntype check is advisory\n\u2716 1 problem (1 error, 0 warnings)",
        "src/a.ts(3,2): error TS2322: wrong type\n\u2716 2 problems (1 error, 1 warning)",
        "Error: read ECONNRESET\nTests: 1 failed, 2 passed",
        "npm error code ERESOLVE\nFAILED a.py::test_sum - assert 2 == 3",
        "Error: ENOSPC\n--- FAIL: TestSomethingElse",
        "Error: read ECONNRESET\nFound 3 errors.",
        "Error: read ECONNRESET\ntest math::add ... FAILED",
        "RangeError: bad port 70000\nTests: 1 failed",
    ],
)
def test_unrelated_before_summary(text):
    result = run(text + EXIT)
    assert result["status"] == "not_enough_evidence"
    assert result["known_failure"] in (None, "tests-failed")
    assert not result.get("error") or result["error"]["classification"] != "cause"
    assert all("resolve host" not in item["text"] for item in result["evidence"])


@pytest.mark.parametrize(
    "text",
    [
        "--- FAIL: TestAPI\n    api_test.go:4: read ECONNRESET",
        "FAIL api.test.js\n  \u25cf calls API\n    Error: read ECONNRESET\nTests: 1 failed",
        "\u2715 fetch data\nError: read ECONNRESET\nTests: 1 failed",
        "E   ConnectionError: read ECONNRESET\nFAILED tests/a.py::test_fetch - ConnectionError: read ECONNRESET",
        "FAILED tests/a.py::test_fetch - ConnectionError: read ECONNRESET",
    ],
)
def test_network_is_the_test_failure(text):
    result = run("Temporary failure in name resolution\n--- PASS: TestOld\n" + text + EXIT)
    assert result["known_failure"] == "network-failure" and result["status"] == "diagnosed"
    assert "ECONNRESET" in result["evidence"][0]["text"]


def test_ts_summary_keeps_compiler_error():
    assert (
        run("error TS2322: type mismatch\nFound 2 errors in file a.ts" + EXIT)["known_failure"] == "typescript-errors"
    )


def test_linter_evidence_kept_without_blame():
    text = "error TS2322: unrelated\nsrc/a.js\n  9:2   error  unused variable   no-unused-vars\n\u2716 1 problem (1 error, 0 warnings)"
    got = run(text + EXIT)
    assert got["status"] == "not_enough_evidence" and got["known_failure"] is None
    assert any("no-unused-vars" in e["text"] for e in got["evidence"])


def test_go_error_in_named_failure_before_summary():
    got = run("=== RUN   TestFetch\n    client_test.go:5: read ECONNRESET\n--- FAIL: TestFetch (0.01s)" + EXIT)
    assert got["known_failure"] == "network-failure" and got["evidence"][0]["line"] == 2


def test_ts_before_failing_suite_is_not_test_output():
    text = "error TS2322: advisory\nFAIL math.test.js\n  \u25cf math\nExpected: 4\nReceived: 2\nTests: 1 failed"
    assert run(text + EXIT)["known_failure"] == "tests-failed"


def test_captured_log_does_not_hide_next_test_error():
    text = "--- Captured log call ---\nWARNING ECONNRESET\n___ test_fetch ___\nE   ConnectionError: ETIMEDOUT\nFAILED a.py::test_fetch"
    assert run(text + EXIT)["evidence"][0]["line"] == 4


def test_advisory_batch_not_lint_evidence():
    text = "a.ts:1:2: error TS2322: mismatch\nb.ts:2:4: error TS2304: missing\ntype check is advisory\n\u2716 1 problem (1 error, 0 warnings)"
    assert run(text + EXIT)["status"] == "not_enough_evidence"


def test_passing_test_cannot_win_before_lint():
    text = "Error: ECONNRESET\n\u2713 handles reset\nsrc/check.py:4:3: F401 import unused\nFound 1 error."
    assert run(text + EXIT)["status"] == "not_enough_evidence"
