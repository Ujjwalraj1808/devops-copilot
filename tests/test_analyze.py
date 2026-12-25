import pytest
from fastapi.testclient import TestClient
from test_chat import CHUNKS, FakeGemini, FakeRetriever, parse_sse

from devops_copilot import analyze, workflowtrim_adapter
from devops_copilot import app as app_module

CLEAN = """name: CI
on: push
jobs:
  test:
    runs-on: ubuntu-latest
    timeout-minutes: 10
    steps:
      - uses: actions/checkout@v4
      - run: echo hi
"""
NO_TIMEOUT = CLEAN.replace("    timeout-minutes: 10\n", "")
WITH_ARTIFACT = (
    NO_TIMEOUT
    + """      - uses: actions/upload-artifact@cf430e030ddbb5b0abf93d22962f4752f3646cd9
        with:
          path: dist/
"""
)
BAD_EXPRESSION = CLEAN.replace("echo hi", "echo ${{ github.event_name = 'push' }}")
HARDENED = CLEAN.replace("on: push\n", "on: push\npermissions: {}\n").replace(
    "actions/checkout@v4\n",
    "actions/checkout@3d3c42e5aac5ba805825da76410c181273ba90b1 # v7.0.1\n        with:\n          persist-credentials: false\n",
)
INVALID = "on: push\njobs:\n  test:\n    runs-on: [ubuntu-latest\n"


class FakeWorkflowTrim:
    """Report missing timeouts but only repair the artifact fixture."""

    def __init__(self, monkeypatch, repair_ok=True):
        self.repair_ok = repair_ok
        monkeypatch.setattr(workflowtrim_adapter, "detect", self.detect)
        monkeypatch.setattr(workflowtrim_adapter, "repair", self.repair)

    def detect(self, text):
        if "timeout-minutes" in text:
            return []
        return [{"tool": "workflowtrim", "smell_id": "missing-timeout", "line": 4, "message": "job has no timeout"}]

    def repair(self, text):
        if "path: dist/" not in text or "retention-days" in text or not self.repair_ok:
            return None
        return text + "          retention-days: 7\n"


@pytest.mark.parametrize(
    ("message", "expected"),
    [
        ("```yaml\n" + CLEAN + "```", CLEAN),
        (CLEAN, CLEAN),
        ("please check this:\n```\n" + CLEAN + "```\nthanks", CLEAN),
        ("how do I set timeout-minutes?", None),
        ("```yaml\non: push\n```", None),
        ("jobs: and on: in one line", None),
    ],
)
def test_extract_yaml(message, expected):
    assert analyze.extract_yaml(message) == expected


def test_parse_yaml_errors_are_clear():
    with pytest.raises(ValueError, match="Invalid YAML"):
        analyze.parse_yaml(INVALID)
    with pytest.raises(ValueError, match="mapping"):
        analyze.parse_yaml("- just\n- a list\n")
    assert analyze.parse_yaml(CLEAN)["jobs"]["test"]["timeout-minutes"] == 10


def test_run_actionlint_real_binary():
    assert analyze.run_actionlint(CLEAN) == []
    issues = analyze.run_actionlint(BAD_EXPRESSION)
    assert issues and issues[0]["tool"] == "actionlint" and issues[0]["line"] == 9
    assert "=" in issues[0]["message"]


def test_analyze_clean_workflow(monkeypatch):
    FakeWorkflowTrim(monkeypatch)
    result = analyze.analyze(HARDENED)
    assert result == {
        "issues": [],
        "security": [],
        "smells": [],
        "tools": {"zizmor": "ok", "actionlint": "ok", "workflowtrim": "ok"},
        "repaired_yaml": None,
        "diff": "",
        "repair_note": "no safe automatic fix",
        "redacted": 0,
    }


def test_analyze_missing_timeout_diff_only_repairs_artifact(monkeypatch):
    FakeWorkflowTrim(monkeypatch)
    result = analyze.analyze(WITH_ARTIFACT)
    assert result["smells"][0]["smell_id"] == "missing-timeout"
    assert "+          retention-days: 7\n" in result["diff"] and "timeout-minutes:" not in result["diff"]
    assert result["diff"].startswith("--- workflow.yml\n+++ workflow.yml (repaired)\n")
    assert result["repaired_yaml"] == WITH_ARTIFACT + "          retention-days: 7\n" and result["repair_note"] is None


def test_analyze_no_safe_fix(monkeypatch):
    FakeWorkflowTrim(monkeypatch, repair_ok=False)
    result = analyze.analyze(WITH_ARTIFACT)
    assert result["repaired_yaml"] is None and result["diff"] == "" and result["repair_note"] == "no safe automatic fix"


def test_analyze_invalid_yaml_raises_without_running_tools(monkeypatch):
    FakeWorkflowTrim(monkeypatch)
    with pytest.raises(ValueError, match="Invalid YAML"):
        analyze.analyze(INVALID)


def test_vendored_workflowtrim_detects_missing_timeout_and_repairs_only_artifact():
    findings = workflowtrim_adapter.detect(NO_TIMEOUT)
    assert any(f["smell_id"] == "S1" and f["line"] == 4 for f in findings)
    assert workflowtrim_adapter.repair(NO_TIMEOUT) is None
    repaired = workflowtrim_adapter.repair(WITH_ARTIFACT)
    assert repaired and "retention-days: 7" in repaired and "timeout-minutes:" not in repaired
    assert workflowtrim_adapter.repair(CLEAN) is None


def test_long_running_job_has_a_recommendation_without_a_timeout_patch():
    result = analyze.analyze(NO_TIMEOUT.replace("echo hi", "sleep 720"))
    assert not result["diff"] and result["repaired_yaml"] is None
    assert any(f["smell_id"] == "S1" and "successful" in f["message"] for f in result["smells"])


@pytest.mark.parametrize("minutes", [5, 30, 120])
def test_artifact_repair_preserves_explicit_timeout(minutes):
    original = WITH_ARTIFACT.replace("    steps:", f"    timeout-minutes: {minutes}\n    steps:")
    repaired = workflowtrim_adapter.repair(original)
    assert repaired and "retention-days: 7" in repaired
    assert analyze.parse_yaml(repaired)["jobs"]["test"]["timeout-minutes"] == minutes


def test_explain_without_findings_skips_llm(monkeypatch):
    fake = FakeGemini(monkeypatch)
    result = {"issues": [], "smells": [], "repaired_yaml": None, "diff": "", "repair_note": "no safe automatic fix"}
    stats = {}
    events = list(analyze.explain(result, "check", FakeRetriever(CHUNKS), stats))
    assert fake.calls == []
    assert events[0]["text"] == analyze.NO_FINDINGS and events[-1]["sources"] == []
    assert stats == {"chunks_retrieved": 0, "citation_ok": True}


def test_explain_streams_tool_output_and_cites_docs(monkeypatch):
    fake = FakeGemini(monkeypatch, answer="actionlint found a bad expression [1].")
    FakeWorkflowTrim(monkeypatch)
    result = analyze.analyze(BAD_EXPRESSION)
    retriever = FakeRetriever(CHUNKS)
    stats = {}
    events = list(analyze.explain(result, "check this", retriever, stats))
    _, system, history, prompt = next(c for c in fake.calls if c[0] == "stream")
    assert system == analyze.EXPLAIN_PROMPT and history == []
    assert "TOOL OUTPUT:" in prompt and '"tool": "actionlint"' in prompt and "repaired_yaml" not in prompt
    assert "[1] Workflow syntax" in prompt and prompt.endswith("USER MESSAGE: check this")
    assert retriever.queries[0].startswith("got unexpected character")
    assert events[-1]["citation_ok"] is True and len(events[-1]["sources"]) == 2
    assert stats["chunks_retrieved"] == 2 and stats["prompt_tokens"] == 10


@pytest.fixture
def client(monkeypatch):
    monkeypatch.setattr(app_module.retrieval, "Retriever", lambda *a: FakeRetriever(CHUNKS))
    with TestClient(app_module.app) as c:
        yield c


def test_post_analyze_returns_tools_explanation_and_sources(client, monkeypatch):
    FakeGemini(monkeypatch, answer="The job has no timeout [1].")
    FakeWorkflowTrim(monkeypatch)
    r = client.post("/analyze", json={"yaml_text": WITH_ARTIFACT})
    assert r.status_code == 200
    body = r.json()
    assert body["smells"][0]["smell_id"] == "missing-timeout" and "+          retention-days: 7" in body["diff"]
    assert "timeout-minutes:" not in body["diff"]
    assert body["explanation"] == "The job has no timeout [1]." and body["citation_ok"] is True
    assert body["sources"][0]["n"] == 1


def test_post_analyze_invalid_yaml_is_400(client, monkeypatch):
    FakeWorkflowTrim(monkeypatch)
    r = client.post("/analyze", json={"yaml_text": INVALID})
    assert r.status_code == 400 and r.json()["detail"].startswith("Invalid YAML")
    assert client.post("/analyze", json={"yaml_text": " "}).status_code == 422


def test_post_analyze_workflowtrim_is_wired(client, monkeypatch):
    FakeGemini(monkeypatch, answer="No repair needed [1].")
    r = client.post("/analyze", json={"yaml_text": WITH_ARTIFACT})
    assert r.status_code == 200
    assert any(f["smell_id"] == "S1" for f in r.json()["smells"])
    assert "+          retention-days: 7" in r.json()["diff"] and "timeout-minutes:" not in r.json()["diff"]


def test_chat_routes_workflow_to_analysis(client, monkeypatch):
    fake = FakeGemini(monkeypatch, answer="Explained [1].")
    FakeWorkflowTrim(monkeypatch)
    r = client.post("/chat", json={"session_id": "s", "message": "fix this\n```yaml\n" + NO_TIMEOUT + "```"})
    events = parse_sse(r.text)
    assert "generate" not in fake.names()  # no standalone rewrite on the analysis path
    assert events[-1]["analysis"]["smells"][0]["smell_id"] == "missing-timeout"
    assert events[-1]["sources"] and events[-1]["citation_ok"] is True


def test_chat_routes_invalid_workflow_yaml_to_400(client, monkeypatch):
    FakeWorkflowTrim(monkeypatch)
    r = client.post("/chat", json={"session_id": "s", "message": "```yaml\n" + INVALID + "```"})
    assert r.status_code == 400 and "Invalid YAML" in r.json()["detail"]


WORKFLOW_BODY = "jobs:\n  a:\n    runs-on: ubuntu-latest\n    steps:\n      - run: echo hi\n"


@pytest.mark.parametrize("on", ['"on": push', "'on': push", "on: push", "on : push", '"on":\n  push:'])
def test_extract_yaml_accepts_quoted_on(on):
    text = f"{on}\n{WORKFLOW_BODY}"
    assert analyze.extract_yaml(text) == text
    assert analyze.extract_yaml(f"check this\n```yaml\n{text}```") == text


def test_extract_yaml_finds_the_workflow_among_several_fences():
    text = f"on: push\n{WORKFLOW_BODY}"
    message = f"I ran\n```bash\nnpm ci\n```\nwith\n```yaml title=ci.yml\n{text}```\nand\n```\nok\n```"
    assert analyze.extract_yaml(message) == text
    assert analyze.extract_yaml(message.replace("\n", "\r\n")) == text
    assert (
        analyze.extract_yaml("- item\n  ```yaml\n" + "".join(f"  {x}\n" for x in text.splitlines()) + "  ```") == text
    )


def test_extract_yaml_ignores_messages_without_a_workflow():
    assert analyze.extract_yaml("```yaml\nservices:\n  a: 1\n```\n```\non: x\n```") is None


INJECTION = """on: issues
permissions: {}
jobs:
  a:
    runs-on: ubuntu-latest
    timeout-minutes: 5
    steps:
      - run: echo "${{ github.event.issue.title }}"
"""


def test_security_findings_are_grouped_and_not_repeated():
    result = analyze.analyze(INJECTION)
    assert [(f["rule"], f["severity"], f["line"]) for f in result["security"]] == [("template-injection", "high", 8)]
    assert result["security"][0]["url"].startswith("https://docs.zizmor.sh/")
    assert any("potentially untrusted" in i["message"] for i in analyze.run_actionlint(INJECTION))
    assert result["issues"] == []  # actionlint's version of the same finding is dropped


def test_linters_get_no_tokens(monkeypatch):
    seen = {}
    monkeypatch.setenv("GITHUB_TOKEN", "x")
    monkeypatch.setenv("GEMINI_API_KEY", "x")

    def fake_run(args, **kwargs):
        seen.update(kwargs["env"])
        return analyze.subprocess.CompletedProcess(args, 0, "[]", "")

    monkeypatch.setattr(analyze.subprocess, "run", fake_run)
    analyze.run_zizmor(CLEAN)
    assert seen and not {"GITHUB_TOKEN", "GEMINI_API_KEY"} & set(seen)


def test_missing_tools_are_reported_and_the_rest_still_runs(client, monkeypatch):
    FakeGemini(monkeypatch)

    def missing(text):
        raise FileNotFoundError("not installed")

    monkeypatch.setattr(analyze, "run_zizmor", missing)
    monkeypatch.setattr(analyze, "run_actionlint", missing)
    body = client.post("/analyze", json={"yaml_text": NO_TIMEOUT}).json()
    assert body["tools"] == {"zizmor": "not available", "actionlint": "not available", "workflowtrim": "ok"}
    assert any(f["smell_id"] == "S1" for f in body["smells"])
    FakeWorkflowTrim(monkeypatch, repair_ok=False)
    text = client.post("/analyze", json={"yaml_text": HARDENED}).json()["explanation"]
    assert text == "No findings, but these checks did not run: zizmor, actionlint."


@pytest.mark.parametrize(
    ("cache", "found"), [("true", False), ("auto", False), ('"true"', False), ("false", True), (None, True)]
)
def test_setup_uv_cache_is_not_reported_as_missing(cache, found):
    with_ = f"        with:\n          enable-cache: {cache}\n" if cache else ""
    text = f"""on: push
jobs:
  a:
    runs-on: ubuntu-latest
    timeout-minutes: 5
    steps:
      - uses: astral-sh/setup-uv@v10
{with_}      - run: uv pip install -r requirements.txt
"""
    assert any(f["smell_id"] == "S3" for f in workflowtrim_adapter.detect(text)) is found
