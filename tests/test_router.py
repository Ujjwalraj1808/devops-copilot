import pytest

from devops_copilot import router


@pytest.mark.parametrize(
    ("message", "name", "fallback"),
    [
        ("How do I set timeout-minutes in GitHub Actions?", "docs", "web"),
        ("Dockerfile for a Flask app", "docs", "web"),
        ("How do I configure a Kubernetes HPA?", "docs", "web"),  # DevOps topic outside the index -> web fallback
        ("What does the official documentation say about docker build secrets?", "docs", None),
        ("What is the latest version of Docker?", "web", None),
        ("What is the weather in Delhi today?", "web", None),
        ("Why do I get TypeError: unsupported operand type(s)?", "code", None),
        ("Write a Python function to reverse a linked list", "code", None),
        ("Here is my code:\n```js\nconsole.log(x)\n```\nwhy is x undefined?", "code", None),
        ("hello", "general", None),
        ("Translate this sentence into French", "general", None),
        ("Explain photosynthesis", "docs", "general"),  # no signal: docs index decides, then general
        ("timeout-minutes", "docs", "general"),  # a bare term is still a docs lookup
        ("let me know what you think about my plan", "docs", "general"),  # "let" is not code
    ],
)
def test_auto_routing(message, name, fallback):
    decision = router.route(message)
    assert (decision.name, decision.fallback) == (name, fallback)
    assert decision.reason


def test_explicit_mode_always_wins():
    assert router.route("hello", mode="web").name == "web"
    assert router.route("What is the latest Docker version?", mode="docs").fallback is None
    assert router.route("write a python script", mode="general").name == "general"


def test_attachments_route_to_files_in_auto_mode_only():
    assert router.route("Summarize this", has_files=True).name == "files"
    assert router.route("Summarize this", mode="code", has_files=True).name == "code"


def test_unknown_mode_is_rejected():
    with pytest.raises(ValueError, match="unknown mode"):
        router.route("hi", mode="telepathy")
