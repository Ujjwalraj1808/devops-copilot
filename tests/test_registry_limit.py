import pytest
from test_known_failures import EXIT, run


@pytest.mark.parametrize(
    "text",
    [
        "--- FAIL: TestTooManyRequests",
        "FAILED api.py::TooManyRequests",
        "TooManyRequests: retry later",
        "HTTP 429 TooManyRequests",
    ],
)
def test_not_pull(text):
    assert run(text + EXIT)["known_failure"] != "docker-rate-limit"


@pytest.mark.parametrize(
    "text",
    [
        "Error response from daemon: toomanyrequests: pull rate limit exceeded",
        "failed to pull image registry.example/api: toomanyrequests: slow down",
        "toomanyrequests: You have reached your unauthenticated pull rate limit.",
    ],
)
def test_pull_limit(text):
    assert run(text + EXIT)["known_failure"] == "docker-rate-limit"
