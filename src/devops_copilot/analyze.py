"""Workflow analysis: YAML parse, actionlint (errors), zizmor (security), WorkflowTrim (waste, with a repair diff) and an
LLM explanation. A tool that is not installed is reported as such; the others still run."""

import difflib
import json
import logging
import os
import re
import shutil
import subprocess
import sys
import textwrap
from collections import Counter
from collections.abc import Callable, Iterator
from pathlib import Path

import yaml

from devops_copilot import chat, gemini, prompts, providers, redact, retrieval
from devops_copilot import workflowtrim_adapter as workflowtrim

EXPLAIN_PROMPT = prompts.WORKFLOW_EXPLAIN
log = logging.getLogger("devops_copilot")

NO_FINDINGS = "actionlint, zizmor and WorkflowTrim found no issues in this workflow."
NO_SAFE_FIX = "no safe automatic fix"
NOT_CHECKED = "not available"
TOOL_TIMEOUT_SECONDS = 30
TOOL_ERRORS = (OSError, RuntimeError, ValueError, KeyError, subprocess.TimeoutExpired)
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


def _run_tool(name: str, *args: str, text: str) -> subprocess.CompletedProcess[str]:
    """Run a linter on stdin. It is looked up next to this Python too, for a virtual environment that is not activated.
    It gets no tokens from our environment: the workflow text is untrusted and the check is offline."""
    path = shutil.which(name) or shutil.which(name, path=str(Path(sys.executable).parent))
    if path is None:
        raise FileNotFoundError(f"{name} is not installed")
    env = {k: v for k, v in os.environ.items() if not re.search(r"TOKEN|KEY|SECRET|PASSWORD", k, re.IGNORECASE)}
    return subprocess.run(
        [path, *args],
        input=text,
        capture_output=True,
        encoding="utf-8",
        errors="replace",
        check=False,
        timeout=TOOL_TIMEOUT_SECONDS,
        env=env,
    )


def run_actionlint(text: str) -> list[dict]:
    proc = _run_tool("actionlint", "-no-color", "-format", "{{json .}}", "-", text=text)
    if proc.returncode not in (0, 1):  # 0 = clean, 1 = issues found
        raise RuntimeError(f"actionlint failed (exit {proc.returncode}): {proc.stderr.strip()}")
    return [{"tool": "actionlint", "line": i["line"], "message": i["message"]} for i in json.loads(proc.stdout)]


def run_zizmor(text: str) -> list[dict]:
    """Security findings, offline. Findings that the workflow ignores with a zizmor comment are left out."""
    args = ("--offline", "--no-config", "--quiet", "--no-progress", "--no-exit-codes", "--format", "json-v1", "-")
    proc = _run_tool("zizmor", *args, text=text)
    if proc.returncode != 0:
        raise RuntimeError(f"zizmor failed (exit {proc.returncode})")
    findings: dict[tuple[str, int], dict] = {}
    for item in json.loads(proc.stdout or "[]"):
        if item.get("ignored"):
            continue
        primary = next(
            (x for x in item["locations"] if x["symbolic"]["kind"] == "Primary"), item["locations"][0]
        )  # fmt: skip
        where = primary["concrete"]["location"]
        line = where["start_point"]["row"] + 1
        finding = {
            "tool": "zizmor",
            "rule": item["ident"],
            "line": line,
            "end_line": max(where["end_point"]["row"] + 1, line),
            "severity": str(item["determinations"]["severity"]).lower(),
            "message": f"{item['desc']}: {primary['symbolic']['annotation']}",
            "url": item["url"],
        }
        findings.setdefault((item["ident"], line), finding)
    order = {"high": 0, "medium": 1, "low": 2}
    return sorted(findings.values(), key=lambda f: (order.get(f["severity"], 3), f["line"]))


def without_duplicates(issues: list[dict], security: list[dict]) -> list[dict]:
    """actionlint also warns about untrusted input in scripts. zizmor reports the same spot with a severity and a link, so
    keep that one."""
    injections = [(f["line"], f["end_line"]) for f in security if f["rule"] == "template-injection"]
    kept, seen = [], set()
    for issue in issues:
        key = (issue["line"], issue["message"])
        same = "potentially untrusted" in issue["message"] and any(
            a - 1 <= issue["line"] <= b + 1 for a, b in injections
        )
        if not same and key not in seen:
            kept.append(issue)
        seen.add(key)
    return kept


def _attempt(name: str, call: Callable[[], list[dict]], tools: dict[str, str]) -> list[dict]:
    try:
        found = call()
    except TOOL_ERRORS as e:
        log.warning("%s did not run (%s)", name, type(e).__name__)
        tools[name] = NOT_CHECKED
        return []
    tools[name] = "ok"
    return found


def lint(text: str) -> dict:
    """All findings, grouped: issues (errors), security, smells (waste). `tools` says which tools ran."""
    tools: dict[str, str] = {}
    security = _attempt("zizmor", lambda: run_zizmor(text), tools)
    issues = _attempt("actionlint", lambda: run_actionlint(text), tools)
    smells = _attempt("workflowtrim", lambda: workflowtrim.detect(text), tools)
    return {"issues": without_duplicates(issues, security), "security": security, "smells": smells, "tools": tools}


def new_findings(before: dict, after: dict) -> list[dict]:
    """Findings that a change introduced. Line numbers move, so findings are compared by text and count."""

    def key(f: dict) -> tuple:
        return f["tool"], f.get("rule") or f.get("smell_id"), f["message"]

    known = Counter(key(f) for group in ("issues", "security", "smells") for f in before[group])
    new = []
    for group in ("issues", "security", "smells"):
        for finding in after[group]:
            known[key(finding)] -= 1
            if known[key(finding)] < 0:
                new.append(finding)
    return new


def unified_diff(before: str, after: str, label: str = "repaired") -> str:
    lines = difflib.unified_diff(
        before.splitlines(keepends=True), after.splitlines(keepends=True), "workflow.yml", f"workflow.yml ({label})"
    )
    return "".join(lines)


def analyze(text: str) -> dict:
    """Tool output only. Raises ValueError for invalid YAML. Secrets are removed first, so no finding can quote one."""
    text, removed = redact.redact(text, yaml=True)
    parse_yaml(text)
    found = lint(text)
    try:
        repaired = workflowtrim.repair(text)
    except TOOL_ERRORS as e:  # the repair checks itself with actionlint, so it needs that tool
        log.warning("no automatic repair (%s)", type(e).__name__)
        repaired = None
    return {
        **found,
        "repaired_yaml": repaired,
        "diff": unified_diff(text, repaired) if repaired else "",
        "repair_note": None if repaired else NO_SAFE_FIX,
        "redacted": sum(removed.values()),
    }


def explain(result: dict, message: str, retriever: retrieval.Retriever, stats: dict) -> Iterator[dict]:
    """Yield delta events with the LLM's explanation, then a done event with sources."""
    findings = result["issues"] + result.get("security", []) + result["smells"]
    if not findings and not result["repaired_yaml"]:
        stats.update({"chunks_retrieved": 0, "citation_ok": True})
        missing = [name for name, state in result.get("tools", {}).items() if state != "ok"]
        text = f"No findings, but these checks did not run: {', '.join(missing)}." if missing else NO_FINDINGS
        yield {"event": "delta", "text": text}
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
