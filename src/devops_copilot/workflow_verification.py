"""Shared before/after checks for WorkflowTrim repairs and model suggestions."""

import re
from collections import Counter
from collections.abc import Callable
from typing import Any

import yaml


def parse_yaml(text: str) -> dict:
    try:
        parsed = yaml.safe_load(text)
    except yaml.YAMLError as e:
        raise ValueError(f"Invalid YAML: {e}") from e
    if not isinstance(parsed, dict):
        raise ValueError("Invalid YAML: a workflow must be a mapping with `on:` and `jobs:` keys")  # noqa: TRY004
    return parsed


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


def _job_steps(workflow: dict) -> dict[str, int]:
    jobs = workflow.get("jobs")
    if not isinstance(jobs, dict):
        return {}
    return {str(name): len(job.get("steps") or []) if isinstance(job, dict) else 0 for name, job in jobs.items()}


USES_RE = re.compile(r"^\s*-?\s*uses:\s*[\"']?([^\s\"'@#]+)", re.MULTILINE)
SECRET_RE = re.compile(r"secrets(?:\.|\[['\"])([\w-]+)")
LINK_RE = re.compile(r"https?://[^\s\"'`)]+")
GRANT_RE = re.compile(r"^\s*([\w-]+):\s*(write(?:-all)?)\s*(?:#.*)?$|^\s*(permissions):\s*(write-all)", re.MULTILINE)


def verify_workflow_change(
    original: str, patched: str, *, lint: Callable[[str], dict], original_findings: dict | None = None
) -> dict:
    """A comparison needs both tool runs. Unknown does not count as a successful check."""
    checks: dict[str, Any] = {"yaml": False, "actionlint": None, "zizmor": None, "workflowtrim": None, "new_issues": []}
    warnings: list[str] = []
    result = {"checks": checks, "warnings": warnings, "verified": False}
    try:
        after = parse_yaml(patched)
    except ValueError as e:
        checks["new_issues"].append({"tool": "yaml", "line": 1, "message": str(e)[:300]})
        return result
    checks["yaml"] = True
    baseline = original_findings if original_findings is not None else lint(original)
    linted = lint(patched)
    checks["new_issues"] = new_findings(baseline, linted)
    bad = {issue["tool"] for issue in checks["new_issues"]}
    for tool in ("actionlint", "zizmor", "workflowtrim"):
        if baseline["tools"][tool] == linted["tools"][tool] == "ok":
            checks[tool] = tool not in bad
    try:
        before_steps, after_steps = _job_steps(parse_yaml(original)), _job_steps(after)
        for name, count in before_steps.items():
            if after_steps.get(name, -1) < count:
                warnings.append(f"removes steps from job {name}" if name in after_steps else f"removes job {name}")
    except ValueError:
        pass  # the original was not valid YAML, which may be the very failure
    for pattern, what in ((USES_RE, "action"), (SECRET_RE, "secret"), (LINK_RE, "link")):
        new = sorted(set(pattern.findall(patched)) - set(pattern.findall(original)))
        warnings += [f"adds {what} {item}" for item in new]
    grants = {next(filter(None, g)) for g in GRANT_RE.findall(patched)} - {
        next(filter(None, g)) for g in GRANT_RE.findall(original)
    }
    warnings += [f"grants write access: {g}" for g in sorted(grants)]
    result["verified"] = bool(checks["yaml"] and checks["actionlint"] and checks["zizmor"])
    return result
