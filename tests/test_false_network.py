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
