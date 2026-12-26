"""Secrets never survive redaction; ordinary log text does. Tokens are assembled here so no scanner flags this file."""

import sys
import time
from math import log2
from statistics import linear_regression, median

import pytest

from devops_copilot import analyze, redact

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
    assert SECRETS["github-token"] not in once


# Wall time includes preemption. Batch through several 15.625 ms Windows CPU ticks
# so even small inputs have measurable costs, then normalize by invocation count.
clock_ns = time.thread_time_ns
MIN_SAMPLE_NS = 78_125_000 if sys.platform == "win32" else 1


def check_growth(text, operation=redact.redact):
    """Fit cost per doubling over four sizes so one noisy pair cannot dominate the estimate."""
    inputs = [text[-(len(text) // divisor) :] for divisor in (8, 4, 2, 1)]
    samples: list[list[float]] = [[], [], [], []]
    for order in ((0, 1, 2, 3), (3, 2, 1, 0), (1, 3, 0, 2)):
        for i in order:
            start = clock_ns()
            count = 0
            while True:
                operation(inputs[i])
                count += 1
                elapsed = clock_ns() - start
                if elapsed >= MIN_SAMPLE_NS:
                    break
            samples[i].append(elapsed / count)
    costs = [median(group) for group in samples]
    slope, _ = linear_regression(range(len(inputs)), [log2(cost) for cost in costs])
    ratio = 2**slope
    assert ratio < 3, f"Doubling input cost {ratio:.2f}x, medians (ns) {costs}"


@pytest.mark.speed
@pytest.mark.parametrize(
    "text",
    ["a" * 200_000, "token" * 40_000, "password=" * 22_222, "://" * 66_666, "x-" * 99_998 + "token", "=:" * 100_000],
    ids=["letters", "token", "password", "scheme", "token-suffix", "separators"],
)
def test_redaction_adversarial_growth(text):
    check_growth(text)


# --- a value is harmless only as a whole ---


@pytest.mark.parametrize(
    ("line", "secret"),
    [
        ("password=not-so-obvious-91x", "not-so-obvious-91x"),
        ("password: error-9f8e7d6c5b", "error-9f8e7d6c5b"),
        ("API_TOKEN=true.false.8812", "8812"),
        ("password=$ecretP4ss99", "ecretP4ss99"),
        ("password='$ecretP4ss99'", "ecretP4ss99"),
        ("mysql --password $ecretP4ss99", "ecretP4ss99"),
        ("password=<b1tter>sweet99", "sweet99"),
        ("password=${PREFIX}hunter2secret", "hunter2secret"),
        ("password=${DB_PASS:-hunter2secret}", "hunter2secret"),
        ("password: ${{ secrets.PREFIX }}hunter2secret", "hunter2secret"),
        ("--password 'two words 99'", "words"),
        ('dbPassword := "hunter2secret"', "hunter2secret"),
        ('password="hunter2secret', "hunter2secret"),
        ("https://user:p@ss99@example.com/x", "ss99"),
        ("https://user:$ecretP4ss99@example.com/x", "ecretP4ss99"),
    ],
)
def test_a_harmless_start_does_not_hide_a_secret(line, secret):
    text, found = redact.redact(line)
    assert secret not in text and found


@pytest.mark.parametrize(
    "line",
    [
        "password: $VAR",
        "password=${VAR}",
        'password="$DB_PASSWORD"',
        "password=$db_password",
        "token = $env:API_TOKEN",
        "set PASSWORD=%DB_PASSWORD%",
        "token=$(cat /run/secrets/token)",
        "password: ${{ secrets.DB_PASSWORD }}",
        "url: https://x-access-token:${{ secrets.GH_TOKEN }}@github.com/a/b.git",
        "Authorization: Bearer ${{ secrets.API_TOKEN }}",
        "password: <your password>",
        "Error: token: expired.",
        "password: null",
        "secrets: inherit",
        "Set `id-token: write` in the job.",
        "max_tokens = 4096",
        'token = os.environ["API_TOKEN"]',
        "const token = await getToken()",
        "connect(user=user, password=password)",
        "docker build --secret id=npmrc,src=.npmrc .",
        "docker login --username bob --password-stdin ghcr.io",
    ],
)
def test_references_and_words_are_kept(line):
    assert redact.redact(line) == (line, {})


# --- secrets in commands and URLs ---


@pytest.mark.parametrize(
    "line",
    [
        "docker login -u bob -p {} ghcr.io",
        "docker login -u bob -p{}",
        "docker login -p '{}' -u bob",
        "docker login \\\n  -u bob \\\n  -p {}",
        "echo hi && sudo docker login ghcr.io -u bob -p {} && docker push x",
        "helm registry login -u bob -p {} ghcr.io",
        "curl -u bob:{} https://example.com",
        "curl -ubob:{} https://example.com",
        "curl -fsSLu 'bob:{}' https://example.com",
        "curl --user bob:{} https://example.com",
        "curl --proxy-user=bob:{} https://example.com",
        "curl https://example.com -u :{}",
        "mysql -uroot -p{} app",
        "/usr/bin/mysqldump -h db -u root -p'{}' app",
        "sshpass -p {} ssh host",
        "redis-cli -h cache -a {} ping",
        "git clone https://{}@github.com/a/b.git",
        "http://{}@proxy.example:8080",
    ],
)
@pytest.mark.parametrize("secret", ["hunter2secret", "$ecretP4ss99", "not-so-obvious-91x"])
def test_secrets_in_commands(line, secret):
    line = line.format(secret)
    text, found = redact.redact(line)
    assert secret not in text and sum(found.values()) == 1
    assert text.count("\n") == line.count("\n") and text[:4] == line[:4]
    assert redact.redact(text) == (text, {})


@pytest.mark.parametrize(
    "line",
    [
        "mkdir -p build/output",
        "docker run -p 8080:80 nginx",
        "docker run -d --name mysql -p3306:3306 mysql:8",
        "docker run --name mysql -p 3306:3306 mysql:8",
        "docker login ghcr.io && mkdir -p build/output && docker run -p 8080:80 nginx",
        "docker login -u $USER -p $TOKEN",
        "docker login -u ${{ github.actor }} -p ${{ secrets.GITHUB_TOKEN }} ghcr.io",
        "curl -u $USER:$PASS https://example.com",
        'curl -u "${USER}:${PASS}" https://example.com',
        "curl -o out:put -T file https://example.com",
        "mysql -u root -p app",
        "mysql -h db -P 3306 -uroot",
        "git push -u origin feature:main",
        "cp -p a b; ssh -p 2222 host; ps -p 1234",
        "https://git@github.com/a/b.git",
        "ssh://git@github.com/a/b.git",
        "https://${TOKEN}@github.com/a/b.git",
        "https://example.com?mail=a@b.example",
    ],
)
def test_ordinary_flags_and_urls_are_unchanged(line):
    assert redact.redact(line) == (line, {})


def test_text_around_a_secret_stays():
    assert redact.redact("Use `token: abc12345` here")[0] == "Use `token: [REDACTED:named-secret]` here"
    assert redact.redact("{token: abc12345}")[0] == "{token: [REDACTED:named-secret]}"
    assert redact.redact("curl -u abcdef1234567890abcd: https://x.example")[0].endswith(
        ":command-password]: https://x.example"
    )
    assert redact.redact("https://x.example:443?mail=a@b.example")[1] == {}


# --- private keys ---

BEGIN, END = "-----BEGIN PRIVATE " + "KEY-----", "-----END PRIVATE " + "KEY-----"
BODY = "MIIEvQIBADANBgkqhkiG9w0BAQEFAASCBKcwggSjAgEAAoIBAQC7VJTUt9Us8cKj"


@pytest.mark.parametrize("prefix", ["", "    ", "2026-12-01T10:00:00.1234567Z "])
@pytest.mark.parametrize("end", [True, False])
def test_long_key_is_removed_with_or_without_its_end(prefix, end):
    key = [BEGIN, *[BODY] * 400, "MIIshort==", *([END] if end else [])]  # more than 20,000 characters
    lines = ["before", *[prefix + k for k in key], "npm error code ERESOLVE", "after the key"]
    text, found = redact.redact("\n".join(lines))
    out = text.split("\n")
    assert "MII" not in text and found == {"private-key": 1}
    assert len(out) == len(lines) and out[-2:] == lines[-2:] and out[0] == "before"
    assert all(line.startswith(prefix) for line in out[1:-2])  # indentation (YAML) and timestamps stay
    assert redact.redact(text) == (text, {})


def test_cut_off_key_with_other_output_between_its_lines():
    text, _ = redact.redact(f"{BEGIN}\n{BODY}\n##[warning]slow disk\n{BODY}\n{BODY}\nDone in 3 s")
    assert text.split("\n")[2] == "##[warning]slow disk" and text.endswith("\nDone in 3 s") and "MII" not in text


def test_key_on_one_line_with_escaped_newlines():
    for tail in (f"\\n{END}\\n", ""):
        text, _ = redact.redact(f'{{"key": "{BEGIN}\\n{BODY}\\n{BODY}{tail}", "id": 7}}')
        assert "MII" not in text and text.endswith('", "id": 7}')


def test_key_headers_without_a_key_are_kept():
    line = f"error: expected {BEGIN} in the file"
    assert redact.redact(line) == (line, {})


@pytest.mark.speed
def test_repeated_key_header_takes_linear_time():
    for header in (BEGIN, BEGIN + "\n"):
        check_growth((header * 8_000)[:200_000])


# Real log lines, and input built to make each pattern scan the same text again and again.
SPEED = {
    "log": "2026-12-01T10:00:00.1234567Z npm http fetch GET 200 https://registry.npmjs.org/react 41ms (cache hit)\n",
    "secrets": "DB_PASSWORD=hunter2secret curl -u bob:hunter2 https://t0ken@example.com/a\n",
    "key headers": BEGIN,
    "key ends": END,
    "jwt starts": "-ey" + "J",
    "sendgrid starts": "-SG" + ".",
    "commands": "docker login ",
    "command options": "curl -u ",
    "expressions": "password=${{",
    "quotes": 'password="',
    "urls": "https://a:",
    "names": "token-",
}


@pytest.mark.speed
@pytest.mark.parametrize("name", SPEED)
def test_redaction_growth(name):
    text = (SPEED[name] * (200_000 // len(SPEED[name]) + 1))[:200_000]
    check_growth(text)


@pytest.mark.speed
@pytest.mark.parametrize("name", ["log", "key headers"])
def test_ten_megabytes_are_preserved(name):
    text = (SPEED[name] * (10_000_000 // len(SPEED[name]) + 1))[:10_000_000]
    assert redact.redact(text) == (text, {})


# --- workflows ---

WORKFLOW = f"""on: push
jobs:
  a:
    runs-on: ubuntu-latest
    env: {{API_TOKEN: hunter2secret}}
    steps:
      - uses: actions/checkout@v4
        with:
          token: ${{{{ secrets.GH_TOKEN }}}}
      - run: docker login -u bob -p hunter2secret
        env:
          DB_PASSWORD: hunter2secret
          KEY: |
            {BEGIN}
            {BODY}
            {END}
      - uses: actions/upload-artifact@cf430e030ddbb5b0abf93d22962f4752f3646cd9
        with:
          path: dist/
"""


def test_a_redacted_workflow_is_still_the_same_yaml():
    text, found = redact.redact(WORKFLOW, yaml=True)
    assert "hunter2secret" not in text and "MII" not in text and sum(found.values()) == 4
    before, after = analyze.parse_yaml(WORKFLOW)["jobs"]["a"], analyze.parse_yaml(text)["jobs"]["a"]
    assert after["steps"][0] == before["steps"][0]  # the expression is untouched
    assert isinstance(after["env"]["API_TOKEN"], str) and isinstance(after["steps"][1]["env"]["DB_PASSWORD"], str)
    assert text.count("\n") == WORKFLOW.count("\n")
    assert redact.redact(text, yaml=True) == (text, {})


def test_analysis_never_shows_a_secret_and_still_repairs():
    result = analyze.analyze(WORKFLOW)
    shown = str(result)
    assert "hunter2secret" not in shown and "MII" not in shown and result["redacted"] == 4
    assert result["repaired_yaml"] and "${{ secrets.GH_TOKEN }}" in result["repaired_yaml"] and result["diff"]
    assert not [i for i in result["issues"] if "REDACTED" in i["message"]]
