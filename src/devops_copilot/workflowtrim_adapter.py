"""Adapter exposing the vendored WorkflowTrim detector and safe repair API."""

import re

from devops_copilot.workflowtrim import repair as workflowtrim_repair
from devops_copilot.workflowtrim.rules import detect as workflowtrim_detect

REPAIR_TIMEOUT_MINUTES = 10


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
            "message": message,
        }
        for smell_id, location, message in workflowtrim_detect(yaml_text)
    ]


def repair(yaml_text: str) -> str | None:
    """Return a conservative repair only when WorkflowTrim's safety checks all pass.

    S1 has no run-history data in this single-workflow UI, so use the guide's
    conservative 10-minute default. Detect-only findings remain in the result.
    """
    repaired, applied = workflowtrim_repair.repair(yaml_text, timeout=REPAIR_TIMEOUT_MINUTES)
    if not applied or repaired == yaml_text:
        return None
    checks = workflowtrim_repair.check(yaml_text, repaired, applied)
    return repaired if all(checks.values()) else None
