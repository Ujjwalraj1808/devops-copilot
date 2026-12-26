import pytest

from devops_copilot.redact import redact


@pytest.mark.parametrize(
    "line",
    [
        "unexpected token: X",
        "Unexpected token: punc",
        "SyntaxError: Unexpected token: identifier",
        "cookie: disabled",
        "tokenizer: bert-base",
    ],
)
def test_diagnostic_is_preserved(line):
    assert redact(line) == (line, {})


@pytest.mark.parametrize(
    ("line", "value"),
    [
        ("token: SECRET", "SECRET"),
        ("TOKEN: X", "X"),
        ("token: punc", "punc"),
        ("Unexpected token: FAKETOKENVALUE", "FAKETOKENVALUE"),
        ("cookie: disabled; session=fake-session", "fake-session"),
        ("tokenizer_token: fake-value", "fake-value"),
        ("tokenizer: ghp_" + "x" * 36, "ghp_" + "x" * 36),
        ("Cookie: session=fake-cookie", "fake-cookie"),
        ("Unexpected token: ghp_" + "y" * 36, "ghp_" + "y" * 36),
    ],
)
def test_lookalike_stays_redacted(line, value):
    output, found = redact(line)
    assert found and value not in output
