"""Adapter exposing the vendored WorkflowTrim detector and safe repair API."""

import re

from devops_copilot.workflowtrim import repair as workflowtrim_repair
from devops_copilot.workflowtrim.rules import detect as workflowtrim_detect


def _line_for_location(text: str, location: str) -> int:
    if location == "workflow":
        return 1
    if location.startswith("on."):
        return next((n for n, line in enumerate(text.splitlines(), 1) if re.match(r"^on\s*:", line)), 1)
    escaped = re.escape(location)
    pattern = re.compile(rf"^\s*{escaped}\s*:")
    return next((n for n, line in enumerate(text.splitlines(), 1) if pattern.match(line)), 1)


def detect(yaml_text: str) -> list[dict]:
    """Return WorkflowTrim findings in the shape consumed by the API and frontend."""
    return [
        {
            "tool": "workflowtrim",
            "smell_id": smell_id,
            "line": _line_for_location(yaml_text, location),
            "message": (
                message + ". Review recent successful run durations before setting a timeout."
                if smell_id == "S1"
                else message
            ),
        }
        for smell_id, location, message in workflowtrim_detect(yaml_text)
    ]


def repair(yaml_text: str) -> str | None:
    """Propose a structurally checked candidate. The caller lints both versions before publication."""
    repaired, applied = workflowtrim_repair.repair(yaml_text, timeout=None)
    if not applied or repaired == yaml_text:
        return None
    checks = workflowtrim_repair.check_structure(yaml_text, repaired, applied)
    return repaired if all(checks.values()) else None
