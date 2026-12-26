import httpx
import pytest
from test_ghlogs import RUN, SHA, GitHub

from devops_copilot import cli, diagnose, ghlogs

OLD = "b" * 40


class History(GitHub):
    def __init__(self):
        super().__init__()
        self.run.update(
            id=123,
            workflow_id=7,
            head_branch="topic",
            event="push",
            created_at="2026-01-03T00:00:00Z",
            head_repository={"id": 1},
        )
        self.run["repository"].update(default_branch="main", id=1)
        self.good = dict(self.run, id=99, conclusion="success", head_sha=OLD, created_at="2026-01-01T00:00:00Z")
        self.runs = [self.good]
        self.diff = {"status": "ahead", "total_commits": 2, "files": []}
        self.problem = None
        self.prior = None
        self.old_log = ""
        self.old_yaml = "on: push"

    def __call__(self, request):
        path = request.url.path
        ref = ghlogs.parse_url(RUN)
        if path == f"/repos/{ref.owner}/{ref.repo}":
            self.requests.append(request)
            return httpx.Response(200, json={"id": 1, "default_branch": "main", "private": False})
        if path.endswith("/attempts/2"):
            self.requests.append(request)
            return httpx.Response(200, json=dict(self.run, run_attempt=2, conclusion="failure"))
        if "/workflows/7/runs" in path:
            self.requests.append(request)
            if self.problem:
                return self.problem(request)
            params = request.url.params
            rows = [r for r in self.runs if r["event"] == params["event"] and r["head_branch"] == params["branch"]]
            return httpx.Response(200, json={"workflow_runs": rows})
        if "/compare/" in path:
            self.requests.append(request)
            return httpx.Response(200, json=self.diff)
        if path.endswith("/attempts/1"):
            self.requests.append(request)
            return httpx.Response(200, json=self.prior)
        if path.endswith("/99/jobs"):
            self.requests.append(request)
            return httpx.Response(200, json={"jobs": [{"id": 44, "name": "build", "conclusion": "success"}]})
        if path.endswith("/44/logs"):
            self.requests.append(request)
            return httpx.Response(302, headers={"location": "https://logs.blob.core.windows.net/previous"})
        if path.endswith("/previous"):
            self.requests.append(request)
            return httpx.Response(200, text=self.old_log)
        if request.url.params.get("ref") == OLD:
            self.requests.append(request)
            return httpx.Response(200, text=self.old_yaml)
        return super().__call__(request)


def test_newest_before_failure_same_identity():
    h = History()
    h.runs.extend(
        [
            dict(h.good, **change)
            for change in (
                {"id": 100, "created_at": "2026-01-02T00:00:00Z"},
                {"event": "schedule"},
                {"workflow_id": 2},
                {"created_at": "2026-01-04T00:00:00Z"},
                {"conclusion": "failure"},
            )
        ]
    )
    assert h.fetch().comparison["run_id"] == 100
    assert "status=success" in str(h.requests[5].url)


def test_fork_same_branch_name_and_deleted_branch_fallback():
    h = History()
    h.run.update(event="pull_request", head_repository={"id": 9})
    h.runs = [dict(h.good, event="pull_request"), dict(h.good, event="push", head_branch="main", id=88)]
    for branch in ("topic", None):
        h.run["head_branch"] = branch
        result = h.fetch().comparison
        assert result["fallback"] and result["branch"] == "main" and result["run_id"] == 88


def test_rerun_prior_attempt():
    h = History()
    h.run["run_attempt"] = 2
    h.prior = dict(h.run, run_attempt=1, conclusion="success")
    assert h.fetch(RUN + "/attempts/2").comparison["run_url"].endswith("/123/attempts/1")


def test_first_run():
    h = History()
    h.runs = []
    assert "No earlier" in h.fetch().comparison["notice"]


def test_diff_workflow_and_image():
    h = History()
    h.diff["files"] = [
        {"filename": x} for x in [".github/workflows/ci.yml", "yarn.lock", "docker/Dockerfile", "Makefile", "src/a.py"]
    ]
    h.old_yaml = "jobs: {build: {runs-on: ubuntu-22.04, steps: [{uses: actions/checkout@v3}]}}"
    h.workflow = httpx.Response(200, text=h.old_yaml.replace("22.04", "24.04").replace("v3", "v4"))
    h.old_log = "##[group]Runner Image\nImage: ubuntu\nVersion: 20250101.1.0\n##[endgroup]"
    h.stored = httpx.Response(200, text=h.old_log.replace("2025", "2026"))
    c = h.fetch().comparison
    assert c["commits"] == 2 and c["compare_url"].endswith(OLD + "..." + SHA)
    assert set(c["files"]) == {"workflow", "dependencies", "Dockerfile", "build", "other"}
    assert c["files"]["other"] == ["src/a.py"]
    assert "ubuntu-22.04 -> ubuntu-24.04" in str(c["workflow_changes"])
    assert "v3 -> v4" in str(c["workflow_changes"])
    assert c["runner_image"] == "20250101.1.0 -> 20260101.1.0"
    assert "authorization" not in h.requests[-1].headers
    assert len(h.requests) <= 15


def test_force_push():
    h = History()
    h.diff["status"] = "diverged"
    assert "diverged" in h.fetch().comparison["notice"]


def test_same_sha():
    h = History()
    h.good["head_sha"] = SHA
    c = h.fetch().comparison
    assert "flaky" in c["notice"] and c["commits"] == 0
    assert not any("/compare/" in r.url.path for r in h.requests)


def test_skip_provisioner():
    from devops_copilot.changes import _image

    assert (
        _image("##[group]Runner Image Provisioner\nVersion: 123\n##[endgroup]\n##[group]Runner Image\nVersion: 456")
        == "456"
    )


@pytest.mark.parametrize(
    ("line", "path"),
    [
        ("src/a.py:12: error: bad value", "src/a.py"),
        ("Error: Cannot find module 'foo'", "yarn.lock"),
        ("Docker build failed: exit code 1", "Dockerfile"),
        ("unknown error", None),
    ],
)
def test_possible_only(line, path):
    files = {
        "dependencies": ["yarn.lock", "uv.lock", "package.json"],
        "Dockerfile": ["Dockerfile"],
        "other": ["src/a.py"],
    }
    control = diagnose.diagnose(diagnose.Request(line), cli.NoDocs(), False, {})
    result = diagnose.diagnose(diagnose.Request(line, comparison={"files": files}), cli.NoDocs(), False, {})
    possible = result.pop("comparison")["suspects"]
    assert result == control
    if path:
        assert 1 <= len(possible) <= 3 and path in possible[0] and "Possible" in possible[0]
    else:
        assert possible == []


@pytest.mark.parametrize(
    ("code", "reason"), [(401, "permission"), (403, "permission"), (404, "404"), (429, "rate limit"), (0, "timed out")]
)
def test_optional_failure(code, reason):
    h = History()

    def fail(req):
        if not code:
            raise httpx.ReadTimeout("secret")
        return httpx.Response(code)

    h.problem = fail
    fetched = h.fetch()
    assert "boom" in fetched.text
    assert reason in fetched.comparison["notice"].lower()


def test_untrusted_and_prompt(monkeypatch):
    from devops_copilot import providers

    h = History()
    secret = "ghp_" + "x" * 36
    nasty = "canary/" + secret + "/<img>@team[link](url)\n" + "z" * 400
    h.run["head_branch"] = h.good["head_branch"] = nasty
    h.diff.update(files=[{"filename": nasty, "patch": "diff-marker"}], commits=[{"message": "commit-marker"}])
    c = h.fetch().comparison
    for value in (c["branch"], c["files"]["other"][0]):
        assert len(value) <= 160 and "canary" in value
        assert all(x not in value for x in (secret, "<", "@", "[link]", "\n"))
    assert "marker" not in str(c)
    seen = []

    def fake(*args):
        seen.append(str(args))
        return iter([])

    monkeypatch.setattr(providers, "stream", fake)
    result = diagnose.diagnose(diagnose.Request("Error: boom", comparison=c), cli.NoDocs(), True, {})
    assert seen and "canary" not in str(seen)
    assert "canary" not in next(diagnose.events(result))["text"]


def test_budget_is_hard(monkeypatch):
    from devops_copilot import changes

    monkeypatch.setattr(changes, "BUDGET", 1)
    h = History()
    assert "notice" in h.fetch().comparison and len(h.requests) == 6


def test_surfaces(monkeypatch, capsys):
    import json

    from devops_copilot import mcp_server

    h = History()
    h.diff["files"] = [{"filename": "yarn.lock"}]
    original = ghlogs.fetch
    monkeypatch.setattr(ghlogs, "fetch", lambda ref, **kw: original(ref, httpx.MockTransport(h), **kw))
    monkeypatch.setattr(cli, "open_docs", cli.NoDocs)
    monkeypatch.setattr(mcp_server, "docs", cli.NoDocs)
    args = ["diagnose", RUN, "--no-source", "--no-llm"]
    cli.main(args + ["--json"])
    expected = json.loads(capsys.readouterr().out)["comparison"]
    assert expected["files"]["dependencies"] == ["yarn.lock"]
    assert mcp_server.diagnose_log(run_url=RUN)["comparison"] == expected
    result = diagnose.diagnose(diagnose.from_message(RUN), cli.NoDocs(), False, {})
    done = list(diagnose.events(result))[-1]["diagnosis"]
    assert done["comparison"] == expected and "yarn.lock" in done["comment"]
    cli.main(args)
    assert "What changed" in capsys.readouterr().out
    h.requests.clear()
    cli.main(args + ["--no-compare", "--json"])
    assert "comparison" not in json.loads(capsys.readouterr().out) and len(h.requests) == 5
    assert "comparison" not in mcp_server.diagnose_log(log="Error: boom")


def test_action_and_web():
    from pathlib import Path

    assert "--no-compare" in Path("scripts/action.sh").read_text(encoding="utf8")
    assert "contents: read" in Path("action.yml").read_text(encoding="utf8")
    assert "d.comparison" in Path("src/devops_copilot/static/index.html").read_text(encoding="utf8")


def test_third_attempt_looks_past_failed_retry():
    h = History()
    h.run["run_attempt"] = 3
    h.prior = dict(h.run, run_attempt=1, conclusion="success")
    assert h.fetch().comparison["run_url"].endswith("/123/attempts/1")


def test_strong_links_only():
    from devops_copilot import changes

    files = {"dependencies": ["yarn.lock", "requirements.txt"], "Dockerfile": ["Dockerfile"]}
    assert not changes.suspects({"files": files}, {"evidence": [{"text": "Error: Cannot find module './local'"}]})
    result = changes.suspects({"files": files}, {"evidence": [{"text": "ModuleNotFoundError: No module named 'foo'"}]})
    assert len(result) == 1 and "requirements.txt" in result[0]


@pytest.mark.parametrize("event", ["pull_request", "pull_request_target", "schedule", "workflow_dispatch", "push"])
@pytest.mark.parametrize("same", [False, True])
def test_branch_event_priority(event, same):
    h = History()
    h.run.update(event=event)
    h.runs = [dict(h.good, head_branch="main", id=80, created_at="2026-01-02T00:00:00Z")]
    if same:
        h.runs.append(dict(h.good, event=event))
    c = h.fetch().comparison
    prefer_same = same and not event.startswith("pull_request")
    assert c["run_id"] == (99 if prefer_same else 80)
    assert c["event"] == (event if prefer_same else "push")
    from devops_copilot import changes

    assert ("2 days" if prefer_same else "1 day") in changes.markdown({**c, "suspects": []})


@pytest.mark.parametrize("newer", [True, False])
def test_fork_named_main(newer):
    h = History()
    h.run.update(head_branch="main", head_repository={"id": 8}, event="pull_request")
    h.runs = [
        dict(h.good, head_branch="main"),
        dict(
            h.good,
            head_branch="main",
            head_repository={"id": 8},
            event="pull_request",
            id=98,
            created_at="2026-01-02T00:00:00Z" if newer else "2025-01-01T00:00:00Z",
        ),
    ]
    assert h.fetch().comparison["run_id"] == (98 if newer else 99)
    assert [r.url.params["event"] for r in h.requests if r.url.path.endswith("/runs")] == ["pull_request", "push"]


def links(log, paths):
    c = {"files": {"other": paths}}
    return diagnose.diagnose(diagnose.Request(log, comparison=c), cli.NoDocs(), False, {})["comparison"]["suspects"]


@pytest.mark.parametrize(
    ("text", "path"),
    [
        ("/home/runner/work/app/app/src/a.py:3: error", "src/a.py"),
        ('File "/home/runner/work/app/app/src/a.py", line 3', "src/a.py"),
        (r"D:\a\app\app\src\a.py:3: error", "src/a.py"),
        ("/Users/runner/work/app/app/src/a.py:3: error", "src/a.py"),
        ("/__w/app/app/src/a.py:3: error", "src/a.py"),
        ("[ERROR] /abs/A.java:[10,5] incompatible types", "A.java"),
        ("src/x.rs:3: error", "crate/src/x.rs"),
        ("sum_test.go:9: error", "pkg/sum_test.go"),
    ],
)
def test_locations(text, path):
    assert path in links(text, [path])[0]


@pytest.mark.parametrize(
    ("text", "paths"),
    [
        ("src/x.rs:3: error", ["crate/src/x.rs", "lib/src/x.rs"]),
        ("src/x.rs:3: error", ["crate/notsrc/x.rs"]),
        ("sum_test.go:9: error", ["a/sum_test.go", "b/sum_test.go"]),
        ("node_modules/x/a.js:9: error", ["node_modules/x/a.js"]),
        ("site-packages/x/a.py:2: error", ["site-packages/x/a.py"]),
        (".venv/pkg/a.py:2: error", [".venv/pkg/a.py"]),
        ("a.py:2: error", [".venv/pkg/a.py"]),
    ],
)
def test_ambiguous_or_vendor(text, paths):
    assert not links(text, paths)


def test_nearby_frame_and_eslint():
    log = 'heading\nE  File "/home/runner/work/app/app/tests/test_x.py", line 18\nE     value=]\nE           ^\nE\nE   SyntaxError: invalid syntax'
    assert "log line 2" in links(log, ["tests/test_x.py"])[0]
    lint = "lint\n/home/runner/work/app/app/src/a.js\n   3:4  error  bad  x\n✖ 1 problem (1 error, 0 warnings)"
    assert "log line 2" in links(lint, ["src/a.js"])[0]


@pytest.mark.parametrize(
    "middle",
    [
        "--- PASS: TestX",
        "✓ ok",
        "PASSED tests/test_x.py::test_x",
        "##[group]Run build\n##[endgroup]",
        "x\n" * 6,
        "___ test_other ___",
    ],
)
def test_context_boundaries(middle):
    log = f'File "src/a.py", line 1\n{middle}\nE   SyntaxError: invalid syntax'
    assert not links(log, ["src/a.py"])


def test_captured_frame():
    log = 'E   assert 1 == 2\n---- Captured log call ----\nFile "src/a.py", line 1\nFAILED tests/a.py::test_a'
    assert not links(log, ["src/a.py"])


@pytest.mark.parametrize(
    ("text", "path"),
    [
        ("npm error code ERESOLVE", "package.json"),
        ("npm ERR! peer dependency conflict", "pnpm-lock.yaml"),
        ("error: library requires rustc 1.86", "Cargo.toml"),
        ("error: library requires rustc 1.86", "Cargo.lock"),
        ("error: library requires rustc 1.86", "rust-toolchain.toml"),
        ("error: library requires rustc 1.86", "rust-toolchain"),
    ],
)
def test_dependency_signal(text, path):
    h = History()
    h.diff["files"] = [{"filename": p} for p in (path, "poetry.lock")]
    c = h.fetch().comparison
    control = diagnose.diagnose(diagnose.Request(text), cli.NoDocs(), False, {})
    result = diagnose.diagnose(diagnose.Request(text, comparison=c), cli.NoDocs(), False, {})
    suspects = result.pop("comparison")["suspects"]
    assert result == control
    assert len(suspects) == 1 and path in suspects[0]


@pytest.mark.parametrize(
    ("job", "step", "count"), [("build", "Build", 2), ("build", "Publish", 1), ("other", "Build", 0)]
)
def test_workflow_signal(job, step, count):
    h = History()
    h.diff["files"] = [{"filename": ".github/workflows/ci.yml"}]
    h.old_yaml = (
        "jobs: {ci: {name: "
        + job
        + ", runs-on: ubuntu-22.04, steps: [{name: "
        + step
        + ", uses: actions/checkout@v3}]}}"
    )
    h.workflow = httpx.Response(200, text=h.old_yaml.replace("22.04", "24.04").replace("v3", "v4"))
    c = h.fetch().comparison
    result = diagnose.diagnose(diagnose.Request("unknown", comparison=c), cli.NoDocs(), False, {})
    suspects = result["comparison"]["suspects"]
    assert len(suspects) == count
    assert result["status"] == "not_enough_evidence"
    if count:
        assert "runs-on" in str(suspects)
    if count == 2:
        assert "actions/checkout" in str(suspects)


def test_compact_display_keeps_all_json_files():
    h = History()
    h.diff["files"] = [{"filename": f"src/file{i}.py"} for i in range(280)] + [
        {"filename": f"pkg{i}/package.json"} for i in range(20)
    ]
    c = h.fetch().comparison
    result = diagnose.diagnose(diagnose.Request("src/file279.py:2: error", comparison=c), cli.NoDocs(), False, {})
    data = result["comparison"]
    report = data["markdown"]
    assert len(data["files"]["other"]) == 280 and len(data["files"]["dependencies"]) == 20
    assert report.index("Possible:") < report.index("Compared with")
    assert "file279.py" in report and "file10.py" not in report and "pkg10/" not in report
    assert "+270 more" in report and "+10 more" in report and c["compare_url"] in report
    assert len(report) < 2000


def test_pr_metadata_full_budget():
    h = History()
    del h.run["repository"]["default_branch"]
    h.run.update(event="pull_request", head_branch="main", head_repository={"id": 8}, run_attempt=3)
    h.prior = dict(h.run, run_attempt=1, conclusion="failure")
    h.runs = [
        dict(
            h.good,
            event="pull_request",
            head_branch="main",
            head_repository={"id": 8},
            id=90,
            created_at="2025-07-01T00:00:00Z",
        ),
        dict(h.good, event="push", head_branch="main", updated_at="2026-01-01T01:00:00Z", run_attempt=1),
    ]
    h.diff["files"] = [{"filename": ".github/workflows/ci.yml"}]
    h.old_log = "##[group]Runner Image\nVersion: 123\n##[endgroup]"
    h.stored = httpx.Response(200, text=h.old_log.replace("123", "456"))
    c = h.fetch(RUN + "/attempts/3").comparison
    assert c["run_id"] == 99 and c["event"] == "push" and c["age_seconds"] == 172800
    assert c["runner_image"] == "123 -> 456"
    assert len(h.requests[5:]) == 10
    assert sum(r.url.host == "api.github.com" for r in h.requests[5:]) == 9


def test_vendor_manifests_never_suspected():
    from devops_copilot import changes

    assert not changes.suspects(
        {"files": {"dependencies": ["node_modules/lib/package.json"]}},
        {"evidence": [{"text": "npm error code ERESOLVE", "line": 1}]},
    )


def test_compiler_frame_follows_diagnostic():
    assert "log line 2" in links("error[E0308]: mismatched types\n --> src/x.rs:3:12", ["crate/src/x.rs"])[0]


def test_go_failure_with_detail():
    assert (
        "log line 2"
        in links("--- FAIL: TestSum (0.00s)\n    sum_test.go:9: got 3, want 4\nFAIL", ["pkg/sum_test.go"])[0]
    )


def test_captured_compiler_frame_is_not_evidence():
    assert not links("E   SyntaxError: invalid syntax\n--- Captured stdout call ---\n --> src/x.rs:3:12", ["src/x.rs"])


@pytest.mark.parametrize(
    ("text", "path", "number"),
    [
        ("src/a.ts(3,5): error TS2322: Type 'string' is not assignable to type 'number'.", "src/a.ts", 1),
        ("src/A.cs(3,5): error CS0103: The name 'x' does not exist", "src/A.cs", 1),
        (
            "would reformat /home/runner/work/app/app/src/a.py\nOh no! 💥 💔 💥\n1 file would be reformatted.",
            "src/a.py",
            1,
        ),
        (
            "FAIL src/sum.test.js\n  ✕ adds\n  ● adds\n    Expected: 3\n    Received: 4\n    at Object.<anonymous> (src/sum.test.js:5:10)\nTests: 1 failed, 1 total",
            "src/sum.test.js",
            6,
        ),
        ("=== RUN   TestSum\n    sum_test.go:9: got 3 want 4\n--- FAIL: TestSum (0.01s)\nFAIL", "pkg/sum_test.go", 2),
    ],
)
def test_more_locations(text, path, number):
    assert f"{path} changed and log line {number}" in links(text, [path])[0]


@pytest.mark.parametrize(
    ("text", "paths"),
    [
        ("=== RUN   TestSum\n sum_test.go:9: got 3 want 4\n--- PASS: TestSum\n--- FAIL: TestOther", ["sum_test.go"]),
        ("FAIL foo\n at Object.<anonymous> (src/x.js:5:10)\n✓ handled\n✕ unrelated\nTests: 1 failed", ["src/x.js"]),
        ("E   assert 1 == 2\nCaptured log call\nwould reformat src/a.py\nFAILED tests/a.py::test", ["src/a.py"]),
        ("src/a.ts(3,5): error TS2322: mismatch", ["a/src/a.ts", "b/src/a.ts"]),
        ("node_modules/src/a.ts(3,5): error TS2322: mismatch", ["src/a.ts"]),
        ("PASS foo\n at Object.<anonymous> (src/x.js:5:10)\nFAIL other\nTests: 1 failed", ["src/x.js"]),
    ],
)
def test_more_location_guards(text, paths):
    assert not links(text, paths)


@pytest.mark.parametrize("count,label", [(1, "1 commit"), (2, "2 commits")])
def test_commit_count_is_singular_or_plural(count, label):
    from devops_copilot import changes

    data = {"run_id": 1, "run_url": "u", "branch": "b", "event": "push", "fallback": False, "age_seconds": 60}
    text = changes.markdown({**data, "commits": count, "compare_url": "https://x", "suspects": []})
    assert f"[Compare {label}](https://x)" in text
