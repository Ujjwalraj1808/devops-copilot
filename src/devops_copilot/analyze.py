"""Workflow analysis: YAML parse, actionlint, WorkflowTrim detect + repair, diff, LLM explanation."""

import difflib
import json
import re
import subprocess
import textwrap
from collections.abc import Iterator

import yaml

from devops_copilot import chat, gemini, prompts, providers, retrieval
from devops_copilot import workflowtrim_adapter as workflowtrim

EXPLAIN_PROMPT = prompts.WORKFLOW_EXPLAIN
NO_FINDINGS = "actionlint and WorkflowTrim found no issues in this workflow."
NO_SAFE_FIX = "no safe automatic fix"
ACTIONLINT_TIMEOUT_SECONDS = 30
FENCE_RE = re.compile(r"^[ \t]*```[^\n`]*\n(.*?)^[ \t]*```", re.DOTALL | re.MULTILINE)
# YAML 1.1 reads a bare `on` as true, so many people quote it: "on": and 'on': are the same key.
WORKFLOW_KEYS_RE = tuple(re.compile(rf"^(?:{key}|\"{key}\"|'{key}')[ \t]*:", re.MULTILINE) for key in ("on", "jobs"))


def extract_yaml(message: str) -> str | None:
    """The first fenced block (or, without fences, the whole message) that has top-level `on:` and `jobs:` keys."""
    message = message.replace("\r\n", "\n")
    blocks = [textwrap.dedent(block) for block in FENCE_RE.findall(message)] or [message]
    return next((block for block in blocks if all(key.search(block) for key in WORKFLOW_KEYS_RE)), None)


def parse_yaml(text: str) -> dict:
    try:
        parsed = yaml.safe_load(text)
    except yaml.YAMLError as e:
        raise ValueError(f"Invalid YAML: {e}") from e
    if not isinstance(parsed, dict):
        raise ValueError("Invalid YAML: a workflow must be a mapping with `on:` and `jobs:` keys")  # noqa: TRY004
    return parsed


def run_actionlint(text: str) -> list[dict]:
    proc = subprocess.run(
        ["actionlint", "-no-color", "-format", "{{json .}}", "-"],
        input=text,
        capture_output=True,
        text=True,
        check=False,
        timeout=ACTIONLINT_TIMEOUT_SECONDS,
    )
    if proc.returncode not in (0, 1):  # 0 = clean, 1 = issues found
        raise RuntimeError(f"actionlint failed (exit {proc.returncode}): {proc.stderr.strip()}")
    return [{"tool": "actionlint", "line": i["line"], "message": i["message"]} for i in json.loads(proc.stdout)]


def unified_diff(before: str, after: str) -> str:
    lines = difflib.unified_diff(
        before.splitlines(keepends=True), after.splitlines(keepends=True), "workflow.yml", "workflow.yml (repaired)"
    )
    return "".join(lines)


def analyze(text: str) -> dict:
    """Tool output only. Raises ValueError for invalid YAML."""
    parse_yaml(text)
    issues = run_actionlint(text)
    smells = workflowtrim.detect(text)
    repaired = workflowtrim.repair(text)
    return {
        "issues": issues,
        "smells": smells,
        "repaired_yaml": repaired,
        "diff": unified_diff(text, repaired) if repaired else "",
        "repair_note": None if repaired else NO_SAFE_FIX,
    }


def explain(result: dict, message: str, retriever: retrieval.Retriever, stats: dict) -> Iterator[dict]:
    """Yield delta events with the LLM's explanation, then a done event with sources."""
    findings = result["issues"] + result["smells"]
    if not findings and not result["repaired_yaml"]:
        stats.update({"chunks_retrieved": 0, "citation_ok": True})
        yield {"event": "delta", "text": NO_FINDINGS}
        yield {"event": "done", "sources": [], "citation_ok": True}
        return

    query = " ".join(f["message"] for f in findings)[:500] or "GitHub Actions workflow repair"
    try:
        chunks = retriever.search(query, gemini.embed_query)
    except providers.FAILOVER_ERRORS:  # no Gemini embedding: explain the tool output without doc citations
        stats["docs_search_error"] = "unavailable"
        chunks = []
    stats["chunks_retrieved"] = len(chunks)
    tool_output = json.dumps({k: v for k, v in result.items() if k != "repaired_yaml"}, indent=1)
    prompt = f"CONTEXT:\n{chat.build_context(chunks)}\n\nTOOL OUTPUT:\n{tool_output}\n\nUSER MESSAGE: {message}"
    usage: dict = {}
    parts = []
    for delta in providers.stream(EXPLAIN_PROMPT, [], prompt, usage):
        parts.append(delta)
        yield {"event": "delta", "text": delta}
    citation_ok = chat.check_citations("".join(parts), len(chunks)) if chunks else True
    stats.update(usage)
    stats["citation_ok"] = citation_ok
    sources = [{"n": n, "title": c["title"], "url": c["url"]} for n, c in enumerate(chunks, 1)]
    yield {"event": "done", "sources": sources, "citation_ok": citation_ok}
