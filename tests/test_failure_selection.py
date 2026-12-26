import pytest
from test_known_failures import EXIT, run

PANIC = "panic: runtime error: index out of range"
RUST = "error[E0308]: mismatched types"
NODE = "Error: Cannot find module 'fsevents'"
PYTHON = "ModuleNotFoundError: No module named 'orjson'"


@pytest.mark.parametrize(
    "diagnostic,tail",
    [
        (PANIC, "--- PASS: TestRecover\n--- FAIL: TestSum"),
        (RUST, "test ui::expected_error ... ok\ntest math::adds ... FAILED"),
        (NODE, "continuing without fsevents\n3 problems (3 errors)"),
        (PYTHON, "falling back to json\nFAILED tests/a.py::test_x - assert 5 == 0"),
        ("ModuleNotFoundError: orjson", "falling back to json\nFAILED tests/a.py::test_x - assert 5 == 0"),
        (PANIC, "--- FAIL: TestSum"),
        (NODE, "3 problems (3 errors)"),
        (RUST, "progress\n" * 50 + "finishing"),
    ],
)
def test_handled_diagnostic(diagnostic, tail):
    result = run(diagnostic + "\n" + tail + EXIT)
    assert result["status"] == "not_enough_evidence"
    assert diagnostic not in result["root_cause"]
    assert not result.get("error") or result["error"]["classification"] == "symptom"
    assert result["first_error"] is None or result["first_error"]["line"] != 1


@pytest.mark.parametrize(
    "diagnostic,tail",
    [
        (PANIC, "\ngoroutine 1 [running]:\nmain.run()\n\tapp.go:14 +0x1"),
        (RUST, "\n" + "context\n" * 45 + "error: could not compile project due to 1 previous error"),
        (NODE, "\n    at run (app.js:5:2)"),
        (PYTHON, ""),
        ("ModuleNotFoundError: orjson", ""),
    ],
)
def test_terminal_diagnostic(diagnostic, tail):
    result = run(diagnostic + tail + EXIT)
    assert result["status"] == "diagnosed"
    assert result["evidence"][0] == {"line": 1, "text": diagnostic}


def test_later_failure_supersedes_even_known_rule():
    result = run(PYTHON + "\nRangeError: bad port 70000" + EXIT)
    assert result["status"] == "diagnosed" and "70000" in result["root_cause"]
    assert result["first_error"]["line"] == 2
