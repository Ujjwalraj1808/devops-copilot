"""Known CI failures, loaded from known_failures.yaml. Adding one means adding data and a fixture log, not code."""

import re
from collections.abc import Sequence
from dataclasses import dataclass
from functools import cache
from pathlib import Path

import yaml

DATA_FILE = Path(__file__).parent / "known_failures.yaml"
MAX_LINE_CHARS = 2000  # patterns only see the start of very long lines, which bounds their running time
RELATED_WITHIN = 30
MAX_RELATED = 4
PLACEHOLDER_RE = re.compile(r"(?<!\$)(?<!\{)\{([a-z_]+)\}")


@dataclass(frozen=True)
class KnownFailure:
    id: str
    title: str
    category: str
    priority: int
    match: tuple[re.Pattern[str], ...]
    also: tuple[re.Pattern[str], ...]
    requires: tuple[re.Pattern[str], ...]
    cause: str
    fix: str
    verify: str
    docs: str
    scope: str = "step"


@dataclass(frozen=True)
class Match:
    failure: KnownFailure
    line: int  # index into the searched lines
    related: tuple[int, ...]
    values: dict[str, str]

    def fill(self, template: str) -> str:
        """Put values from the log into the text. A value the log did not show stays as <name>."""
        return PLACEHOLDER_RE.sub(lambda m: self.values.get(m[1]) or f"<{m[1]}>", template)


def _patterns(entry: dict, key: str) -> tuple[re.Pattern[str], ...]:
    return tuple(re.compile(p, re.IGNORECASE) for p in entry.get(key) or [])


@cache
def load() -> tuple[KnownFailure, ...]:
    entries = yaml.safe_load(DATA_FILE.read_text(encoding="utf-8"))
    for entry in entries:
        if entry.get("scope", "step") not in ("step", "job"):
            raise ValueError(f"Unknown scope for {entry['id']}")
    return tuple(
        KnownFailure(
            **{k: str(e[k]).strip() for k in ("id", "title", "category", "cause", "fix", "verify", "docs")},
            priority=int(e["priority"]),
            scope=e.get("scope", "step"),
            match=_patterns(e, "match"),
            also=_patterns(e, "also"),
            requires=_patterns(e, "requires"),
        )
        for e in entries
    )


def _clean_value(value: str) -> str:
    """Log text that goes into a sentence or a command: one short line without quoting characters."""
    return re.sub(r"[`\"'$;|&<>\\\r\n]", "", value)[:120].strip()


def find(lines: Sequence[str], preferred: range | None = None, *, job: range | None = None) -> Match | None:
    """Search the failed step first. Only explicit job annotations may explain a failure outside it."""
    texts = [line[:MAX_LINE_CHARS] for line in lines]
    whole = job if job is not None else range(len(texts))
    regions = [(whole, False)] if preferred is None else [(preferred, False), (whole, True)]
    for region, job_only in regions:
        best: tuple[int, int, KnownFailure, re.Match[str]] | None = None
        for failure in load():
            if job_only and failure.scope != "job":
                continue
            if best and failure.priority < best[0]:
                continue
            if any(not any(p.search(texts[i]) for i in region) for p in failure.requires):
                continue
            hit = next(((i, m) for i in region for p in failure.match if (m := p.search(texts[i]))), None)
            if hit and (best is None or (failure.priority, -hit[0]) > (best[0], -best[1])):
                best = (failure.priority, hit[0], failure, hit[1])
        if best:
            _, index, failure, m = best
            near = range(max(index - 5, region.start), min(index + RELATED_WITHIN, region.stop))
            related = [i for i in near if i != index and any(p.search(texts[i]) for p in failure.also)]
            values = {k: _clean_value(v) for k, v in m.groupdict().items() if v}
            return Match(failure, index, tuple(related[:MAX_RELATED]), values)
    return None
