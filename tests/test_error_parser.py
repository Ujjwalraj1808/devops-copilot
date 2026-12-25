import pytest
from test_known_failures import EXIT, run


@pytest.mark.parametrize(
    "text,kind,file,line,symbol,proof",
    [
        (
            'Traceback (most recent call last):\n  File "a.py", line 2, in main\n  File "b.py", line 8, in load\nModuleNotFoundError: No module named \'foo\'',
            "ModuleNotFoundError",
            "b.py",
            8,
            "foo",
            4,
        ),
        (
            "  File \"a.py\", line 4, in go\nNameError: name 'unknown' is not defined",
            "NameError",
            "a.py",
            4,
            "unknown",
            2,
        ),
        ("Error: Cannot find module 'lib-x'\n    at load (src/main.js:4:3)", "Error", "src/main.js", 4, "lib-x", 1),
        ("RangeError: bad port 70000\n at listen (server.js:7:4)", "RangeError", "server.js", 7, "port", 1),
        (
            "src/a.ts(8,3): error TS2322: Type 'number' is not assignable to type 'string'.",
            "TS2322",
            "src/a.ts",
            8,
            None,
            1,
        ),
        ("./app.go:8:3: undefined: missing", "Go compile", "./app.go", 8, "missing", 1),
        (
            "panic: runtime error: index out of range [2] with length 2\n\ngoroutine 1 [running]:\nmain.read()\n    /src/app.go:17 +0x22",
            "panic",
            "/src/app.go",
            17,
            "main.read",
            1,
        ),
        (
            "WARNING: DATA RACE\nRead at 0x00 by goroutine 8:\n  main.run()\n      app.go:13 +0x22\n--- FAIL: TestRace",
            "data race",
            "app.go",
            13,
            "main.run",
            1,
        ),
        ("error[E0308]: mismatched types\n --> src/main.rs:9:3", "E0308", "src/main.rs", 9, None, 1),
        (
            "error[E0425]: cannot find value \x60foo\x60 in this scope\n --> src/lib.rs:3:1",
            "E0425",
            "src/lib.rs",
            3,
            "foo",
            1,
        ),
        ("/usr/bin/ld: cannot find -lssl: No such file or directory", "linker", None, None, "ssl", 1),
        ("ld.lld: error: undefined symbol: foo", "linker", None, None, "foo", 1),
        (
            "[ERROR] src/App.java:[12,7] cannot find symbol\n[ERROR] symbol:   variable xyz",
            "javac",
            "src/App.java",
            12,
            "xyz",
            1,
        ),
        (
            "src/App.java:6: error: incompatible types: String cannot be converted to int",
            "javac",
            "src/App.java",
            6,
            None,
            1,
        ),
        (
            "Execution failed for task ':compileJava'.\n> Could not find org.foo:bar:1.0.",
            "Gradle",
            None,
            None,
            "org.foo:bar:1.0",
            2,
        ),
        (
            'Exception in thread "main" java.lang.ClassNotFoundException: org.foo.App\n at org.foo.Main.run(Main.java:11)',
            "ClassNotFoundException",
            "Main.java",
            11,
            "org.foo.App",
            1,
        ),
    ],
)
def test_direct_error(text, kind, file, line, symbol, proof):
    result = run(text + EXIT)
    error = result["error"]
    assert (error["type"], error["file"], error["line"], error["symbol"]) == (kind, file, line, symbol)
    assert result["status"] == "diagnosed" and error["message"] in text
    assert {"line": proof, "text": text.splitlines()[proof - 1]} in result["evidence"]
    assert error["classification"] == "cause"


@pytest.mark.parametrize(
    "text",
    [
        "AssertionError: 1 != 2",
        "panic: failed",
        "Error: failed",
        "java.lang.AssertionError: missing",
        "TypeError: unexpected",
    ],
)
def test_symptoms(text):
    result = run(text + EXIT)
    assert result["status"] == "not_enough_evidence" and result["error"]["classification"] == "symptom"


@pytest.mark.parametrize(
    "before",
    [
        "##[group]Run first\n##[endgroup]\n./old.go:2:1: undefined: stale\n##[group]Run last\n##[endgroup]",
        "ModuleNotFoundError: No module named 'old'\nRetry succeeded",
        "./old.go:2:1: undefined: stale\nRetry successful",
    ],
)
def test_no_stale_cause(before):
    result = run(before + "\nAssertionError: failure" + EXIT)
    assert result["status"] == "not_enough_evidence" and result["error"]["type"] == "AssertionError"


def test_exit_only():
    assert run(EXIT)["status"] == "not_enough_evidence"
