"""Shared before/after checks for WorkflowTrim repairs and model suggestions."""

import re
from collections import Counter
from collections.abc import Callable
from typing import Any

import yaml


class _WorkflowLoader(yaml.SafeLoader):
    """Keep on/off and yes/no as strings, as in GitHub Actions YAML."""


def _boolean(loader: yaml.SafeLoader, node: yaml.ScalarNode) -> bool | str:
    if node.value.lower() in ("true", "false"):
        return loader.construct_yaml_bool(node)
    return node.value


_WorkflowLoader.add_constructor("tag:yaml.org,2002:bool", _boolean)


def parse_yaml(text: str) -> dict:
    try:
        parsed = yaml.load(text, Loader=_WorkflowLoader)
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


SECRET_RE = re.compile(r"""\bsecrets\s*(?:\.\s*|\[\s*['"])([\w-]+)""", re.IGNORECASE)
LINK_RE = re.compile(r"https?://[^\s\"'\x60)]+")
LEVEL = {"none": 0, "read": 1, "write": 2}


def _more_permissions(old: Any, new: Any) -> bool:
    """Compare effective job grants too. Restoring unspecified repository defaults needs review."""
    if old == new or new == {} or (old == "write-all" and new == "read-all"):
        return False
    if not isinstance(new, dict):
        return True
    default = "write" if old == "write-all" else "read" if old == "read-all" else "none"
    previous = old if isinstance(old, dict) else {}
    return any(
        LEVEL.get(str(access), 3) > LEVEL.get(str(previous.get(scope, default)), 0) for scope, access in new.items()
    )


def _controls(old: dict, new: dict, where: str) -> list[str]:
    changes = []
    if old.get("if") != new.get("if"):
        changes.append(f"changes the if condition for {where}")
    if old.get("continue-on-error", False) != new.get("continue-on-error", False) and new.get("continue-on-error"):
        changes.append(f"changes continue-on-error for {where}")
    if new.get("uses") and new["uses"] != old.get("uses"):
        changes.append(f"adds action {new['uses']} in {where}")
    return changes


def _steps(job: dict) -> list[dict]:
    steps = job.get("steps")
    return [s for s in steps if isinstance(s, dict)] if isinstance(steps, list) else []


def _step_changes(old: dict, new: dict, where: str) -> list[str]:
    changes = _controls(old, new, where)
    for key in ("id", "name", "shell", "working-directory"):
        if old.get(key) != new.get(key):
            changes.append(f"changes {key} for {where}")
    # Do not try to interpret shell syntax. Allow only the known fix of invoking a single script with bash.
    before, after = str(old.get("run", "")).strip(), str(new.get("run", "")).strip()
    explicit_bash = re.fullmatch(r"\./[\w./-]+\.sh", before) and after == f"bash {before}"
    if before != after and not explicit_bash:
        changes.append(f"changes the command for {where}")
    if old.get("uses") and not new.get("uses"):
        changes.append(f"removes the action in {where}")
    return changes


def _jobs(workflow: dict) -> dict:
    jobs = workflow.get("jobs")
    return {k: v for k, v in jobs.items() if isinstance(v, dict)} if isinstance(jobs, dict) else {}


_MISSING = object()


def _changed_paths(before: dict, after: dict, *, automatic: bool) -> list[str]:
    """Compare every node. Only grant exceptions at their exact schema locations."""
    warnings = []
    active: set[tuple[int, int]] = set()

    def visit(old: Any, new: Any, path: tuple, label: str) -> None:
        match path:
            case ("permissions",):
                if not _more_permissions(old, new):
                    return
            case ("jobs", _, "permissions"):
                prior = before.get("permissions") if old is _MISSING else old
                current = after.get("permissions") if new is _MISSING else new
                if not _more_permissions(prior, current):
                    return
            case ("jobs", _, "steps", int(), "run"):
                if isinstance(old, str) and re.fullmatch(r"\./[\w./-]+\.sh", old) and new == f"bash {old}":
                    return
            case ("jobs", job, "steps", int(index), "with", "retention-days"):
                # Only the local WorkflowTrim S8 repair can supply this default.
                if automatic and old is _MISSING and type(new) is int and new == 7:
                    step = after["jobs"][job]["steps"][index]
                    if str(step.get("uses", "")).startswith("actions/upload-artifact@"):
                        return

        pair = id(old), id(new)
        if pair in active:
            warnings.append(f"changes {label} (recursive YAML alias)")
            return
        active.add(pair)
        if isinstance(new, dict) and new and (old is _MISSING or old is None):
            # Expand newly configured mappings so warnings identify the actual settings.
            old = {}
        if isinstance(old, dict) and isinstance(new, dict):
            for key in old | new:
                visit(
                    old.get(key, _MISSING), new.get(key, _MISSING), (*path, key), f"{label}.{key}" if path else str(key)
                )
        elif isinstance(old, list) and isinstance(new, list):
            if len(old) != len(new):
                warnings.append(f"changes {label}")
            for i, (left, right) in enumerate(zip(old, new, strict=False)):
                visit(left, right, (*path, i), f"{label}[{i}]")
        elif type(old) is not type(new) or old != new:
            warnings.append(f"changes {label}")
        active.remove(pair)

    visit(before, after, (), "")
    return warnings


def _workflow_changes(before: dict, after: dict) -> list[str]:
    """Keep the existing human-readable explanations alongside structural paths."""
    old_jobs, new_jobs = _jobs(before), _jobs(after)
    warnings = [f"removes job {job}" for job in old_jobs if job not in new_jobs]
    old_grants, new_grants = before.get("permissions"), after.get("permissions")
    if _more_permissions(old_grants, new_grants):
        warnings.append(f"increases or resets workflow permissions ({new_grants})")
    for name, job in new_jobs.items():
        prior = old_jobs.get(name, {})
        if name not in old_jobs:
            warnings.append(f"adds job {name}")
        warnings.extend(_controls(prior, job, f"job {name}"))
        if prior.get("needs") != job.get("needs"):
            warnings.append(f"changes needs for job {name}")
        if job.get("secrets") != prior.get("secrets"):
            warnings.append(f"changes secret forwarding for job {name}")
        if ("permissions" in prior or "permissions" in job) and _more_permissions(
            prior.get("permissions", old_grants), job.get("permissions", new_grants)
        ):
            warnings.append(f"increases or resets permissions for job {name}")
        old_steps, new_steps = _steps(prior), _steps(job)
        if len(new_steps) < len(old_steps):
            warnings.append(f"removes steps from job {name}")
        for index, step in enumerate(new_steps):
            previous = old_steps[index] if index < len(old_steps) else {}
            warnings.extend(_step_changes(previous, step, f"job {name}, step {index + 1}"))
    return warnings


def verify_workflow_change(
    original: str,
    patched: str,
    *,
    lint: Callable[[str], dict],
    original_findings: dict | None = None,
    automatic: bool = False,
) -> dict:
    """A comparison needs both tool runs. Unknown does not count as a successful check."""
    checks: dict[str, Any] = {"yaml": False, "actionlint": None, "zizmor": None, "workflowtrim": None, "new_issues": []}
    warnings: list[str] = []
    result: dict[str, Any] = {
        "checks": checks,
        "warnings": warnings,
        "verified": False,
        "verification_status": "failed",
    }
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
        before = parse_yaml(original)
    except ValueError:
        warnings.append("cannot compare the structure of the invalid original workflow")
    else:
        warnings.extend(_changed_paths(before, after, automatic=automatic))
        warnings.extend(_workflow_changes(before, after))
        # Scan parsed content so comments cannot introduce or conceal a reference.
        original, patched = yaml.safe_dump(before), yaml.safe_dump(after)
    for pattern, what in ((SECRET_RE, "secret"), (LINK_RE, "link")):
        new = sorted(set(pattern.findall(patched)) - set(pattern.findall(original)))
        warnings.extend(f"adds {what} {item}" for item in new)

    # A review flag does not clear the lint results: both are shown to the user.
    if checks["actionlint"] is None or checks["zizmor"] is None:
        return result
    if warnings:
        result["verification_status"] = "manual_review"
    elif checks["actionlint"] and checks["zizmor"]:
        result.update(verified=True, verification_status="checked")
    return result
