import pytest
from test_known_failures import EXIT, run


@pytest.mark.parametrize(
    "positive,negative,reason",
    [
        ("E   SyntaxError: expected ':'", "E   AssertionError: bad result", "SyntaxError"),
        ("error: unused variable: item\n  --> src/bin.rs:5:8", "error: previous build failed", "unused variable"),
        ("  dep-a@1.2 requires rustc 1.95", "note: dep-a requires rustc 1.95 if enabled", "1.95"),
        (
            '##[error]cmd/app.go:3:8: could not import x\n##[error]./lib.go:9:2: "os" imported and not used (typecheck)\n##[error]issues found',
            'note: "os" imported and not used',
            "not used",
        ),
        ("src/a.go:5:2: unused parameter name (revive)", "src/a.go:5:2: processed", "unused parameter"),
        (
            "[WARNING] A.java:[4,9] [DeadException] discarded exception\n[ERROR] warnings found and -Werror specified\n[INFO] BUILD FAILURE",
            "[WARNING] A.java:[4,9] [DeadException] discarded exception",
            "DeadException",
        ),
        (
            "* What went wrong:\nExecution failed for task ':build'.\n > Could not resolve module\n    > Received status code 502 from server: Bad Gateway\n* Try:\n> Run with --info",
            "* What went wrong:\nExecution failed for task ':build'.\n* Try:\n> Run with --info",
            "502",
        ),
        (
            "check yaml........Failed\n- hook id: check-yaml\n- exit code: 1",
            "check yaml........Passed\n- hook id: check-yaml",
            "check-yaml",
        ),
        ("1 file would be reformatted.", "1 file left unchanged.", "reformatted"),
        (
            "codespell........Failed\n- hook id: codespell\nsrc/a.md:4: defalt ==> default",
            "src/a.md:4: defalt ==> default",
            "codespell",
        ),
        ("curl: (28) Operation timed out", "curl: (3) URL rejected", "timed out"),
        (
            "failed to copy: httpReadSeeker: failed open: unexpected EOF\nDocker image pull failed",
            "failed to copy: httpReadSeeker: failed open: unexpected EOF",
            "image",
        ),
        (
            "E   Failed: Timeout (>3.0s) from pytest-timeout.\nFAILED check.py::test_bus - Failed: Timeout (>3.0s) from pytest-timeout.",
            "plugins: pytest-timeout-2.0",
            "Timeout",
        ),
        ("Please add a release note to NEWS.md", "echo 'Please add a release note to NEWS.md'", "NEWS.md"),
        (
            "AssertionError [ERR_ASSERTION]: A fatal parsing error occurred: Parsing error: invalid assignment",
            "AssertionError: values differ",
            "invalid assignment",
        ),
    ],
)
def test_tool_formats(positive, negative, reason):
    got = run(positive + EXIT)
    assert got["status"] == "diagnosed" and reason.lower() in got["root_cause"].lower()
    assert got["evidence"] and all(e["text"] in positive for e in got["evidence"])
    assert run(negative + EXIT)["status"] == "not_enough_evidence"


@pytest.mark.parametrize(
    "noise",
    [
        "DeprecationWarning: error is deprecated",
        "warning: error in optional config",
        "Compiling error-stack v1.0",
        "plugins: pytest-error-1.2",
        "[WARNING] Error Prone is enabled",
    ],
)
def test_not_an_error(noise):
    got = run(noise + "\nAssertionError: mismatch" + EXIT)
    assert got["first_error"]["line"] == 2 and got["status"] == "not_enough_evidence"


@pytest.mark.parametrize("code", [5, 7, 18, 28, 35, 52, 56, 60])
def test_curl_exit(code):
    assert (
        run(f"curl: ({code}) connection interrupted" + EXIT.replace("code 1", f"code {code}"))["status"] == "diagnosed"
    )
    assert (
        run(f"curl: ({code}) connection interrupted\nRetry succeeded\nAssertionError: bad" + EXIT)["status"]
        == "not_enough_evidence"
    )


def test_fatal_warning_requires_both_lines():
    got = run(
        "[WARNING] A.java:[4,8] [Check] invalid argument\n[ERROR] warnings found and -Werror specified\n[INFO] BUILD FAILURE\n"
        + "details\n" * 40
        + EXIT
    )
    assert got["status"] == "diagnosed" and got["first_error"]["line"] == 2
    assert {e["line"] for e in got["evidence"]} == {1, 2}


def test_script_specific_error():
    assert run("ERROR: Missing required variable BUILD_ID" + EXIT)["status"] == "diagnosed"
    assert run("Error: something happened" + EXIT)["status"] == "not_enough_evidence"


def test_noise_never_first_without_diagnostic():
    result = run("plugins: error-1\nCompiling errors v3\n[WARNING] error\nDeprecationWarning: error" + EXIT)
    assert result["first_error"]["line"] == 5


def test_codespell_proof_stops_at_next_hook():
    text = "Spell check........Failed\n- hook id: codespell\n- exit code: 65\n\nnotes.md:7: doen ==> done\nlint........Passed"
    got = run(text + EXIT)
    assert "doen ==> done" in got["root_cause"]
    assert {e["line"] for e in got["evidence"]} == {1, 2, 5}
    assert (
        "doen"
        not in run(
            "Spell check........Failed\n- hook id: codespell\nlint........Passed\nnotes.md:7: doen ==> done" + EXIT
        )["root_cause"]
    )


def test_gradle_does_not_promote_generic_failure():
    assert run("* What went wrong:\n> Build failed\n* Try:" + EXIT)["status"] == "not_enough_evidence"


def test_compiler_summary_is_not_a_diagnostic():
    assert run("error: aborted due to previous error\n  --> file.rs:7:2" + EXIT)["status"] == "not_enough_evidence"


@pytest.mark.parametrize(
    "line",
    [
        "Invalid build",
        "Unsupported operation",
        "No matching variant",
        "A dependency was not found in this task",
        "The task requires additional configuration",
    ],
)
def test_gradle_generic_reason_is_not_conclusive(line):
    assert run("* What went wrong:\n> " + line + "\n* Try:" + EXIT)["status"] == "not_enough_evidence"


@pytest.mark.parametrize(
    "leaf",
    [
        "Connection refused",
        "Permission denied",
        "Could not GET 'https://example.org/file'. Read timed out",
        "java.net.UnknownHostException: repo.example",
    ],
)
def test_gradle_innermost_cause(leaf):
    got = run("* What went wrong:\n> Could not resolve module\n    > " + leaf + "\n* Try:" + EXIT)
    assert got["status"] == "diagnosed" and leaf in got["root_cause"]


def test_gradle_preserves_operation_with_nested_failure():
    got = run(
        "* What went wrong:\n> Could not resolve group:lib:1.0\n   > Could not GET 'https://repo.example/file'\n      > Received status code 403 from server: Forbidden\n* Try:"
        + EXIT
    )
    assert "group:lib:1.0" in got["root_cause"] and "403" in got["root_cause"]
    assert got["first_error"]["line"] == 4
    assert {e["line"] for e in got["evidence"]} == {2, 3, 4}


def test_gradle_unrelated_output_without_operation():
    got = run("* What went wrong:\n> Connection refused\n* Try:" + EXIT)
    assert got["status"] == "not_enough_evidence"
