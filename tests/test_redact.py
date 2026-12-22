"""Secrets never survive redaction; ordinary log text does. Tokens are assembled here so no scanner flags this file."""

import time

import pytest

from devops_copilot import redact

A = "Ab3" * 30
SECRETS = {
    "github-token": "gh" + "p_" + A[:36],
    "github-pat": "github" + "_pat_" + A[:70],
    "aws": "AK" + "IA" + "ABCDEFGH12345678",
    "google": "AI" + "za" + A[:35],
    "slack": "xo" + "xb-" + "123456789012-abcdefABCDEF",
    "stripe": "sk" + "_live_" + A[:24],
    "npm": "np" + "m_" + A[:36],
    "groq": "gs" + "k_" + A[:40],
    "openai": "s" + "k-proj-" + A[:40],
    "jwt": "ey" + "JhbGciOiJIUzI1NiJ9." + "ey" + "JzdWIiOiIxMjM0In0." + A[:30],
}


@pytest.mark.parametrize("name", SECRETS)
def test_known_token_formats(name):
    secret = SECRETS[name]
    text, found = redact.redact(f"2026-12-01T10:00:00Z using {secret} now")
    assert secret not in text and text.endswith(" now") and sum(found.values()) == 1


@pytest.mark.parametrize(
    ("line", "secret"),
    [
        ("DB_PASSWORD=hunter2secret", "hunter2secret"),
        ("export API_KEY='abc def ghi'", "abc def ghi"),
        ('{"client_secret": "s3cr3t-value", "a": 1}', "s3cr3t-value"),
        ("password: correcthorse", "correcthorse"),
        ("aws_secret_access_key = wJalrXUtnFEMI/K7MDENG+bPxRfiCY", "wJalrXUtnFEMI"),
        ("//registry.npmjs.org/:_authToken=0123-4567-89ab", "0123-4567"),
        ("Authorization: Basic dXNlcjpwYXNz", "dXNlcjpwYXNz"),
        ("curl -H 'Authorization: Bearer abcdef0123456789abcdef' https://x", "abcdef0123456789"),
        ("mysql --password hunter2secret -u root", "hunter2secret"),
        ("postgres://app:p4ssw0rd@db:5432/app", "p4ssw0rd"),
        ("https://user:t0ken@github.com/a/b.git", "t0ken"),
        ("Cookie: session=abcdef123456", "abcdef123456"),
        ("AccountKey=abcd1234efgh5678==;EndpointSuffix=core", "abcd1234efgh"),
    ],
)
def test_named_values(line, secret):
    text, found = redact.redact(line)
    assert secret not in text and found


@pytest.mark.parametrize(
    "line",
    [
        "  id-token: write",
        "GITHUB_TOKEN Permissions",
        "##[error]Input required and not supplied: token",
        "password: ***",
        "NODE_AUTH_TOKEN: ${{ secrets.NPM_TOKEN }}",
        "token: $TOKEN",
        "Error: Bad credentials",
        "fatal: Authentication failed for 'https://github.com/acme/app/'",
        "npm error 401 Unauthorized - GET https://npm.pkg.github.com/@acme%2fui - authentication token not provided",
        "secret not found: token is missing",
        "HEAD is now at 1f3c9ab4d5e6f708192a3b4c5d6e7f8091a2b3c4",
        "http://localhost:3000/@scope/pkg",
    ],
)
def test_ordinary_lines_are_unchanged(line):
    assert redact.redact(line) == (line, {})


def test_private_key_is_removed_and_line_numbers_stay():
    key = "-----BEGIN RSA PRIVATE " + "KEY-----\nMIIabc\nMIIdef\n-----END RSA PRIVATE " + "KEY-----"
    text, found = redact.redact(f"a\n{key}\nlast")
    assert "MII" not in text and found == {"private-key": 1}
    assert text.split("\n")[5] == "last"
    cut_off, _ = redact.redact("-----BEGIN PRIVATE " + "KEY-----\nMIIabc")
    assert "MII" not in cut_off


def test_redaction_is_stable_and_fast():
    secret = f"token={SECRETS['github-token']}"
    once, _ = redact.redact(secret)
    assert redact.redact(once)[0] == once
    started = time.perf_counter()
    for text in (
        "a" * 500_000,
        "token" * 100_000,
        "password=" * 50_000,
        "://" * 100_000,
        "x-" * 200_000 + "token",
        "=:" * 200_000,
    ):
        redact.redact(text)
    assert time.perf_counter() - started < 10
