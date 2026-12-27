"""CI failure doctor: from a failed log to the failing step, the root cause with exact lines, and a checked fix.

    (a) redact secrets            before anything is stored, logged or sent
    (b) find the failing step     and the first real error, in code, with line numbers
    (c) match known failures      known_failures.yaml
    (d) retrieve documentation    hybrid search, or keyword search when no embedding is available
    (e) ask the LLM               root cause, confidence, evidence, fix, optional patched workflow
    (f) check its answer          evidence lines and citations must exist; a patch must parse and pass the linters

The log is untrusted text: it can contain instructions for the model. The model has no tools, its answer is only shown,
and code verifies every line it quotes. Steps (a) to (c) work without any LLM.
"""

import json
import logging
import re
from collections.abc import Iterator
from dataclasses import asdict, dataclass, field, replace
from typing import Any

from devops_copilot import (
    analyze,
    chat,
    error_parser,
    gemini,
    ghlogs,
    known_failures,
    logtext,
    prompts,
    providers,
    redact,
    retrieval,
)
from devops_copilot.workflow_verification import verify_workflow_change

log = logging.getLogger("devops_copilot")

NOT_ENOUGH = "There is not enough evidence in this log to name the cause."
NO_LLM_NOTICE = "No AI provider was available, so this diagnosis comes from the built-in rules only."
BAD_LLM_NOTICE = (
    "The AI answer could not be verified against the log, so this diagnosis comes from the built-in rules only."
)
PASTE_TITLE = "Diagnose this failure:"

ANSI_RE = re.compile(r"\x1b(?:\[[0-?]*[ -/]*[@-~]|\][^\x07\x1b]*(?:\x07|\x1b\\)|[@-Z\\-_])")
CONTROL_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")
CLI_LINE_RE = re.compile(
    r"^([^\t\n]{1,200})\t([^\t\n]{1,200})\t\ufeff?(\d{4}-\d\d-\d\dT[\d:.]+Z) ?(.*)$"
)  # gh run view --log
TIME_RE = re.compile(r"^\ufeff?(\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d)[\d.]*Z ?")
GROUP_RE = re.compile(r"^##\[group\](.*)$")
STEP_ERROR_RE = re.compile(r"^(?:##\[error\]|::error[^:]*::|Error: Process completed with exit code)")
EXIT_CODE_RE = re.compile(r"\bexit(?:ed)?(?: with)?(?: exit)? (?:code|status):? (\d{1,3})\b", re.IGNORECASE)
RESULT_ONLY_RE = re.compile(
    r"^(?:##\[error\]|Error: )?(?:Process completed with exit code \d+|The operation was canceled)\.?$"
)
WARNING_RE = re.compile(
    r"^\W*(?:npm )?(?:warn|warning|notice|debug|info|deprecated)\b|##\[(?:warning|notice|debug)\]", re.IGNORECASE
)

# Headings such as "==== ERRORS ====" and pip's note about skipped versions contain the word error but state none.
HEADING_RE = re.compile(r"^\s*(?:[=_*#-]{4,}.*[=_*#-]{4,}\s*$|ERROR: Ignored the following)")

EXCERPT_BEFORE, EXCERPT_AFTER = 25, 15
MAX_EXCERPT_LINES = 160
MAX_EXCERPT_CHARS = 12_000  # about 3,000 tokens, which fits the free tiers
MAX_EXCERPT_LINE = 400
MAX_EVIDENCE = 6
MAX_WORKFLOW_CHARS = 40_000


@dataclass
class Line:
    n: int  # line number in the original log
    text: str  # without timestamp and colour codes
    step: str | None = None
    time: str = ""
    job: str = ""


@dataclass
class Request:
    text: str
    workflow: str | None = None
    note: str = ""  # what the user wrote next to the log
    source: dict[str, Any] = field(default_factory=lambda: {"kind": "paste"})
    step: str | None = None  # known from the GitHub API
    step_started: str | None = None
    step_completed: str | None = None
    comparison: dict | None = None


# --- (b) structure of the log ---


def normalize(text: str) -> str:
    """Plain text with the same number of lines: no colour codes, and progress bars reduced to their last state."""
    text = ANSI_RE.sub("", text.replace("\r\n", "\n"))
    lines = (line.rstrip("\r").rsplit("\r", 1)[-1] for line in text.split("\n"))
    return CONTROL_RE.sub("", "\n".join(lines))


def parse(text: str) -> list[Line]:
    """Lines with their original number (a shortened log says how many lines are missing) and their step."""
    lines: list[Line] = []
    number, step = 0, None
    for raw in text.split("\n"):
        omitted = logtext.OMITTED_RE.match(raw)
        if omitted:
            number += int(omitted[1])
            continue
        number += 1
        if m := CLI_LINE_RE.match(raw):
            lines.append(Line(number, m[4], m[2] if m[2] != "UNKNOWN STEP" else step, m[3][:19], m[1]))
            continue
        time, body = "", raw
        if m := TIME_RE.match(raw):
            time, body = m[1], raw[m.end() :]
        if (g := GROUP_RE.match(body)) and g[1].startswith("Run "):
            step = g[1].strip()
        elif body.startswith("Post job cleanup"):
            step = "Post job cleanup"
        lines.append(Line(number, body, step, time))
    return lines


def _step_range(lines: list[Line], request: Request) -> range | None:
    """Lines of the failing step: known from the API, else the step of the first error marker."""
    marker = None
    if request.step:
        named = [i for i, line in enumerate(lines) if line.step == request.step]
        if request.step_started and request.step_completed:
            since, until = request.step_started[:19], request.step_completed[:19]
            timed = [i for i, line in enumerate(lines) if line.time and since <= line.time <= until]
            if timed and not named:  # the API knows a custom step name
                return range(timed[0], timed[-1] + 1)
            named = [i for i in named if since <= lines[i].time <= until] or named
        if named:
            marker = named[-1]
    if marker is None:
        marker = next((i for i, line in enumerate(lines) if STEP_ERROR_RE.match(line.text)), None)
    if marker is None:
        return None
    start = marker
    while start > 0 and lines[start - 1].step == lines[marker].step and lines[start - 1].job == lines[marker].job:
        if lines[start].text.startswith("##[group]Run "):
            break
        start -= 1
    # Annotation batches can put the compiler detail after the first error marker.
    while (
        marker + 1 < len(lines)
        and lines[marker + 1].text.startswith("##[error]")
        and (lines[marker + 1].job, lines[marker + 1].step) == (lines[marker].job, lines[marker].step)
    ):
        marker += 1
    return range(start, marker + 1)


def _job_range(lines: list[Line], step: range | None) -> range:
    """A gh run view log can contain multiple contiguous job blocks."""
    if step is None or not lines[step.start].job:
        return range(len(lines))
    job = lines[step.start].job
    start, stop = step.start, step.stop
    while start and lines[start - 1].job == job:
        start -= 1
    while stop < len(lines) and lines[stop].job == job:
        stop += 1
    return range(start, stop)


def _without_recovered_dns(lines: list[Line], region: range, exit_code: int | None) -> list[Line]:
    """Mask recovered attempts for matching. Preserve original excerpts and line numbers."""
    candidates = lines.copy()
    npm_warnings: list[int] = []
    pending: list[int] = []
    retrying = False
    for i in region:
        text = lines[i].text.strip()
        boundary = text.startswith("##[group]") or (
            i > region.start and (lines[i].step, lines[i].job) != (lines[i - 1].step, lines[i - 1].job)
        )
        if boundary or text.startswith("##[error]") or re.match(r"npm (?:ERR!|error)(?:\s|$)", text, re.IGNORECASE):
            npm_warnings.clear()
        if re.match(r"npm warn network\b.*\bENOTFOUND\b", text, re.IGNORECASE):
            npm_warnings.append(i)
        elif npm_warnings and re.match(r"added \d+ packages?\b", text):
            for index in npm_warnings:
                candidates[index] = replace(lines[index], text="")
            npm_warnings.clear()

        if boundary or (pending and i - pending[-1] > 10):
            pending.clear()
            retrying = False
        if text.startswith("curl: (6) Could not resolve host"):
            if pending and lines[pending[-1]].text.strip() != text:
                pending.clear()
            pending.append(i)
            retrying = False
        elif pending:
            # A shell trace may just be cleanup when curl's DNS exit code survives.
            next_command = exit_code != 6 and re.match(
                r"(?:\+ |\$ |> |\[command\]|Run )(?!curl\b)\S|(?:node|npm|python3?|bash|pytest)\s+\S", text
            )
            http_ok = re.match(r"HTTP(?:/[\d.]+)?\s+2\d\d\b", text)
            if re.search(
                r"\bretry(?:ing)?(?:\s+#?\d+)?\s+(?:succeeded|successful|success|succeeds|ok)\b", text, re.IGNORECASE
            ) or (retrying and (http_ok or next_command or (exit_code != 6 and error_parser.independent_error(text)))):
                for index in pending:
                    candidates[index] = replace(lines[index], text="")
                pending.clear()
            elif re.search(r"\b(?:will retry|retrying|retry attempt)\b", text, re.IGNORECASE):
                retrying = True
            elif text.startswith(("##[error]", "curl:", "Retries exhausted")):
                pending.clear()
    return candidates


TEST_END = re.compile(
    r"^(?:Tests:\s+[1-9]\d* failed|(?:=+\s*)?[1-9]\d* failed\b|FAILED \S+::|--- FAIL:|test .+ \.\.\. FAILED)"
)
LINT_END = re.compile(r"^(?:\u2716\s*)?\d+ problems?\s+\([1-9]\d* errors?\b|^Found [1-9]\d* errors?\.$")
TEST_DETAIL = re.compile(r"^(?:FAIL\s+\S|[\u2715\u2717\u00d7\u25cf]\s|E\s{2,}|WARNING: DATA RACE)")
TEST_PASS = re.compile(r"^(?:--- PASS:|[\u2713\u2714]\s|test .+ \.\.\. ok\b)")


def _scope_summary(lines: list[Line], region: range) -> range:
    """Limit matching to the final tool's output, leaving the original excerpt intact."""
    start = region.start
    detail: int | None = None
    lint: int | None = None
    ts: int | None = None
    go_test: tuple[str, int] | None = None
    captured = False
    for i in region:
        text = lines[i].text[:400].strip()
        if TEST_END.match(text):
            if go_test and text.startswith("--- FAIL: ") and text.split()[2:3] == [go_test[0]]:
                detail = go_test[1]
            start = detail if detail is not None else i
            detail = start
            captured = False
        elif LINT_END.match(text):
            # TypeScript also prints "Found N errors." after compiler diagnostics.
            evidence = ts if text.startswith("Found ") and lint is None else lint
            start = evidence if evidence is not None else i
            detail = lint = ts = None
        elif re.match(r"^-*\s*Captured (?:log|stdout|stderr)\b", text):
            captured = True
        elif text.startswith(("___", "===")):
            captured = False
            if text.startswith("=== RUN "):
                go_test = (text.split()[-1], i)
        elif captured:
            lines[i] = replace(lines[i], text="")
        elif TEST_PASS.match(text):
            detail = go_test = None
            lint = ts = None
        elif TEST_DETAIL.match(text) and detail is None:
            detail = i
        elif re.search(r"\berror TS\d+:", text):
            if ts is None:
                ts = i
        elif re.search(r"(?:^|:)\d+:\d+:?\s+(?:error\b|[A-Z]+\d+\b)", text) and lint is None:
            lint = i
    return range(start, region.stop)


def _first_error(lines: list[Line], region: range) -> int | None:
    """The first line that states an error. The echoed command and warnings are skipped, and the bare "exit code 1"
    line only counts when nothing else explains the failure."""
    in_header = False
    weak = result = None
    for i in region:
        text = lines[i].text
        if text.startswith("##[group]"):
            in_header = True
        elif text.startswith("##[endgroup]"):
            in_header = False
        elif (
            in_header
            or re.match(
                r"^\s*(?:DeprecationWarning|Deprecated:|Compiling |plugins:|\[WARNING\]|warning:)", text, re.IGNORECASE
            )
            or HEADING_RE.match(text)
            or not logtext.is_error(text)
            or WARNING_RE.search(text)
            and not logtext.STRONG_ERROR_RE.search(text)
        ):
            continue
        elif RESULT_ONLY_RE.match(text.strip()):
            result = i if result is None else result
        elif logtext.STRONG_ERROR_RE.search(text):
            return i if weak is None or i - weak > EXCERPT_BEFORE else weak
        elif weak is None:
            weak = i
    return weak if weak is not None else result


def _exit_code(lines: list[Line], region: range) -> int | None:
    for i in reversed(region):
        if m := EXIT_CODE_RE.search(lines[i].text):
            return int(m[1])
    return None


def _clip(text: str) -> str:
    return text if len(text) <= MAX_EXCERPT_LINE else text[: MAX_EXCERPT_LINE - 1] + "…"


def _excerpt(lines: list[Line], centers: list[int], region: range) -> list[int]:
    """Indexes of the lines shown to the user and the LLM: around each center, then the end of the failing step."""
    wanted: dict[int, None] = {}
    for c in centers:
        wanted.update(
            dict.fromkeys(range(max(c - EXCERPT_BEFORE, region.start), min(c + EXCERPT_AFTER + 1, region.stop)))
        )
    wanted.update(dict.fromkeys(range(max(region.stop - EXCERPT_BEFORE, region.start), region.stop)))
    kept: list[int] = []
    chars = 0
    for i in [*centers, *wanted]:  # the centers first, so they survive the limits
        if i in kept:
            continue
        chars += min(len(lines[i].text), MAX_EXCERPT_LINE) + 8
        if len(kept) >= MAX_EXCERPT_LINES or chars > MAX_EXCERPT_CHARS:
            break
        kept.append(i)
    return sorted(kept)


# --- (d) documentation ---


def _documentation(query: str, retriever: retrieval.Retriever, embed: bool, stats: dict) -> list[dict]:
    if not query:
        return []
    if embed:
        try:
            return retriever.search(query, gemini.embed_query)[:4]
        except providers.FAILOVER_ERRORS:
            stats["docs_search_error"] = "unavailable"
    return retriever.keyword_search(query, 3)


# --- (e) the LLM ---


def _prompt(
    request: Request, shown: list[Line], facts: dict, match: known_failures.Match | None, chunks: list[dict]
) -> str:
    def data(tag: str, text: str) -> str:
        return f"<{tag}>\n{text.replace(f'</{tag}', f'<_/{tag}')}\n</{tag}>"

    parts = [
        f"CONTEXT:\n{chat.build_context(chunks) or '(no documentation found)'}",
        f"FACTS FROM CODE:\n{json.dumps(facts)}",
    ]
    if match:
        hint = {
            "title": match.failure.title,
            "cause": match.fill(match.failure.cause),
            "fix": match.fill(match.failure.fix),
        }
        parts.append(f"KNOWN FAILURE THAT MATCHES (check it against the log):\n{json.dumps(hint)}")
    if request.workflow:
        parts.append(data("workflow", request.workflow[:MAX_WORKFLOW_CHARS]))
    parts.append(data("log", "\n".join(f"{line.n}: {_clip(line.text)}" for line in shown)))
    if request.note:
        parts.append(f"USER NOTE: {request.note[:2000]}")
    return "\n\n".join(parts)


def parse_reply(text: str) -> dict | None:
    """The JSON object in the reply. Models like to wrap it in a code fence or a sentence."""
    start, end = text.find("{"), text.rfind("}")
    if start < 0 or end <= start:
        return None
    try:
        reply = json.loads(text[start : end + 1], strict=False)
    except json.JSONDecodeError:
        return None
    return reply if isinstance(reply, dict) else None


# --- (f) checks ---


def _squash(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip().rstrip("…")


def verify_evidence(quotes: Any, shown: list[Line]) -> list[dict]:
    """Only quotes that are really in the log. A right quote with a wrong number gets the right number."""
    by_number = {line.n: line for line in shown}
    found: dict[int, dict] = {}
    for quote in quotes if isinstance(quotes, list) else []:
        if not isinstance(quote, dict):
            continue
        text = _squash(str(quote.get("text") or ""))
        try:
            number = int(quote.get("line") or 0)
        except (TypeError, ValueError):
            number = 0
        if len(text) < 4:
            continue
        candidates = [by_number[number]] if number in by_number else []
        line = next((item for item in [*candidates, *shown] if text in _squash(item.text)), None)
        if line:
            found.setdefault(line.n, {"line": line.n, "text": _clip(line.text)})
    return list(found.values())[:MAX_EVIDENCE]


def check_patch(original: str, patched: str) -> dict:
    """Keep the CLI and web patch fields common across all verification outcomes."""
    patched = patched.replace("\r\n", "\n").strip("\n") + "\n"
    return {
        "label": "AI suggestion",
        "content": patched,
        "diff": analyze.unified_diff(original, patched, "AI suggestion"),
        **verify_workflow_change(original, patched, lint=analyze.lint),
    }


# --- the pipeline ---


def _test_failure(lines: list[Line], region: range, index: int) -> tuple[dict[str, str], list[int]]:
    """Extract one assertion in the failed step. Avoid joining fields from different tests."""
    summary = lines[index].text
    node, _, reason = summary.partition(" - ")
    if match := re.fullmatch(r"FAILED (.+?\.py)::(.+)", node):
        details = {"file": match[1], "name": match[2]}
        # pytest prints the evaluated operands in the summary or above the traceback.
        candidates = [(index, reason)]
        for i in range(index - 1, region.start - 1, -1):
            text = lines[i].text.strip()
            if text.startswith("FAILED "):
                break
            if text.startswith("___") and text.strip("_ ").split(".")[-1] == match[2].split("::")[-1]:
                for j in range(i + 1, index):
                    part = lines[j].text.strip()
                    if part.startswith("___"):
                        break
                    if part.startswith("E "):
                        candidates.append((j, part))
                break
        for i, operand in candidates:
            if assertion := re.fullmatch(r"(?:E\s+)?assert (.+?) == (.+)", operand):
                details.update(actual=_clip(assertion[1]), expected=_clip(assertion[2]))
                return details, [i]
        return details, []
    if not summary.startswith("Tests:"):
        return {}, []

    details = {}
    evidence = []
    for i in range(region.start, index):
        text = lines[i].text.strip()
        if suite := re.match(r"FAIL\s+(.+?\.[cm]?[jt]sx?)(?:\s|$)", text):
            if "name" in details:
                break
            details, evidence = {"file": suite[1]}, [i]
        elif text.startswith("● "):
            if "name" in details:
                break
            details["name"] = _clip(text[2:].strip())
            evidence.append(i)
        elif "name" in details and (value := re.match(r"(Expected|Received):\s+(.+)", text)):
            details["expected" if value[1] == "Expected" else "actual"] = _clip(value[2])
            evidence.append(i)
    return details, evidence


def diagnose(request: Request, retriever: retrieval.Retriever, use_llm: bool, stats: dict) -> dict:
    """The whole pipeline. Returns the result that the API, the UI and the CLI show."""
    from devops_copilot import changes

    nearby: list[dict] | None = [] if request.comparison is not None else None
    result = _diagnose_log(request, retriever, use_llm, stats, nearby)
    if request.comparison is not None:
        result["comparison"] = {**request.comparison, "suspects": changes.suspects(request.comparison, result, nearby)}
        result["comparison"]["markdown"] = changes.markdown(result["comparison"])
    return result


_BLOCK_EDGE = re.compile(
    r"^(?:##\[group\]|--- (?:PASS|FAIL):|PASS(?:ED)?\b|FAIL(?:ED)?\b|[✓✔✕✗]|___|===|[- ]*Captured |test .* \.\.\. ok\b)|\bPASSED$"
)


def _runner_paths(lines: list[Line], region: range) -> dict[int, dict]:
    """Recognize tool-specific locations even when the final summary has no path."""
    found: dict[int, dict] = {}
    pending: dict[int, dict] = {}
    go = ""
    jest = False
    for i in region:
        row = lines[i]
        text = row.text[:MAX_EXCERPT_LINE].strip()
        if TEST_PASS.match(text) or text.startswith(("PASS ", "PASSED ", "Captured ", "---- Captured", "##[group]")):
            pending.clear()
            jest = False
            go = ""
        elif text.startswith("=== RUN "):
            go = text.split()[-1]
            pending.clear()
        elif text.startswith("--- FAIL:"):
            if go and text.split()[2:3] == [go]:
                found.update(pending)
            pending.clear()
            go = ""
        elif go and re.match(r"[\w./\\-]+\.go:\d+:", text):
            pending[row.n] = {"text": text, "line": row.n}
        elif text.startswith(("FAIL ", "✕ ", "✗ ", "● ")):
            jest = True
        elif jest and re.match(r"at .+ \(.+:\d+:\d+\)$", text):
            found[row.n] = {"text": text, "line": row.n}
        elif text.startswith("would reformat "):
            found[row.n] = {"path": text.removeprefix("would reformat "), "text": text, "line": row.n}
        if len(found) >= MAX_EVIDENCE:
            break
    return found


def _nearby(lines: list[Line], bounds: range, centers: list[int]) -> list[dict]:
    """Check at most four adjacent lines on either side for source frames."""
    found = {}
    for i in centers[:MAX_EVIDENCE]:
        if i not in bounds:
            continue
        anchor = lines[i]
        if _BLOCK_EDGE.match(anchor.text.strip()) or TEST_PASS.match(anchor.text.strip()):
            continue
        for j in range(i + 1, min(i + 5, bounds.stop)):
            row = lines[j]
            text = row.text[:MAX_EXCERPT_LINE].strip()
            if (row.job, row.step) != (anchor.job, anchor.step) or row.n - anchor.n != j - i:
                break
            if text.startswith("--> "):
                found[row.n] = {"text": text, "line": row.n}
            if text:
                break
        for j in range(i, max(bounds.start - 1, i - 5), -1):
            row = lines[j]
            text = row.text[:MAX_EXCERPT_LINE].strip()
            if row.step != anchor.step or row.job != anchor.job or anchor.n - row.n != i - j:
                break
            if _BLOCK_EDGE.match(text) or TEST_PASS.match(text):
                break
            if j == i or re.search(r"""File\s+["']""", text):
                found[row.n] = {"text": text, "line": row.n}
            elif j == i - 1 and re.match(r"^\s*\d+:\d+\s+error\b", anchor.text) and re.fullmatch(r"\S+\.\w+", text):
                found[row.n] = {"path": text, "text": text, "line": row.n}
    return list(found.values())


def _diagnose_log(
    request: Request, retriever: retrieval.Retriever, use_llm: bool, stats: dict, nearby: list[dict] | None
) -> dict:
    text, removed = redact.redact(normalize(request.text))
    note, more = redact.redact(request.note)
    workflow = None
    if request.workflow:
        workflow, third = redact.redact(request.workflow.replace("\r\n", "\n"), yaml=True)
        more = {k: more.get(k, 0) + third.get(k, 0) for k in {**more, **third}}
    request = Request(text, workflow, note, request.source, request.step, request.step_started, request.step_completed)
    lines = parse(text)
    step = _step_range(lines, request)
    region = step or range(len(lines))
    exit_code = _exit_code(lines, region)
    candidates = _without_recovered_dns(lines, region, exit_code)
    if step is None and any(line.step for line in lines):
        # With no runner marker, only consider the final run block for generic errors.
        start = next((i for i in reversed(region) if lines[i].text.startswith("##[group]Run ")), region.start)
        region = range(start, region.stop)
    bounds = region
    region = _scope_summary(candidates, region)
    error_parser.mask_retries(candidates, region)
    parsed = error_parser.find(candidates, region)
    first = _first_error(candidates, region)
    match = known_failures.find(
        [line.text for line in candidates], region if region.start else step, job=_job_range(lines, step)
    )
    centers = [
        i
        for i in dict.fromkeys([match.line if match else None, first, *(match.related if match else ())])
        if i is not None
    ]
    stats["redacted"] = stats.get("redacted", 0) + sum(removed.values()) + sum(more.values())
    stats["known_failure"] = match.failure.id if match else None

    def shown_line(i: int) -> dict:
        return {"line": lines[i].n, "text": _clip(lines[i].text)}

    result: dict[str, Any] = {
        "source": request.source,
        "status": "not_enough_evidence",
        "method": "rules",
        "failing_step": request.step or (lines[step[-1]].step if step else None),
        "exit_code": exit_code,
        "first_error": shown_line(first) if first is not None else None,
        "known_failure": match.failure.id if match else None,
        "title": "Not enough evidence",
        "root_cause": NOT_ENOUGH,
        "confidence": "low",
        "evidence": [],
        "fix": "",
        "verify": "",
        "patch": None,
        "redacted": {k: removed.get(k, 0) + more.get(k, 0) for k in {**removed, **more}},
        "checks": {"evidence": False, "citations": None},
        "sources": [],
        "excerpt": [],
        "notice": None,
    }
    if match:
        rule = match.failure
        result.update(
            status="diagnosed",
            title=rule.title,
            root_cause=match.fill(rule.cause),
            confidence="high" if rule.priority >= 80 and step is not None and match.line in step else "medium",
            # A generic rule ("a build step failed") only names the symptom, so show the first error next to it.
            evidence=[
                shown_line(i)
                for i in sorted(
                    {match.line, *match.related, *([first] if first is not None and rule.priority < 50 else [])}
                )
            ],
            fix=match.fill(rule.fix),
            verify=match.fill(rule.verify),
        )
        if rule.id == "tests-failed":
            details, extra = _test_failure(lines, region, match.line)
            result.update(status="not_enough_evidence", confidence="low", root_cause=NOT_ENOUGH, test_failure=details)
            result["evidence"] = [shown_line(i) for i in sorted({match.line, *extra})]
            centers.extend(extra)
        result["checks"]["evidence"] = True
    elif first is not None:
        result["evidence"] = [shown_line(first)]
        result["fix"] = (
            "Look at the lines around the first error below. Paste more of the log or the workflow file for a better answer."
        )
        result["checks"]["evidence"] = True
    if parsed:
        index, error = parsed
        centers.append(index)
        result["error"] = asdict(error)
        result["error"].pop("related")
        if not match or match.failure.id in {"typescript-errors", "tests-failed", "docker-build-step-failed"}:
            if error.classification == "cause":
                result.update(
                    status="diagnosed",
                    title=error.type,
                    root_cause=f"{error.type}: {error.message}",
                    confidence="medium",
                    fix="Check the reported diagnostic and its source location.",
                    verify="Rerun the failing step.",
                )
            if not match or error.classification == "cause":
                result["evidence"] = [shown_line(index)]
                result["evidence"].extend(shown_line(j) for j in error.related)
                centers.extend(error.related)
                result["checks"]["evidence"] = True
                result["first_error"] = shown_line(index)
    if nearby is not None:
        nearby.extend(_nearby(candidates, bounds, centers or ([bounds.start] if len(bounds) == 1 else [])))
        nearby.extend(_runner_paths(candidates, region).values())
    if not centers:  # nothing that looks like an error: do not spend an LLM call on guessing
        result["fix"] = "Paste the whole log of the failed step, including the lines before the final error."
        result["excerpt"] = [shown_line(i) for i in _excerpt(lines, [], region)][-40:]
        return result

    shown = [lines[i] for i in _excerpt(lines, centers, region)]
    result["excerpt"] = [{"line": line.n, "text": _clip(line.text)} for line in shown]
    query = match.failure.docs if match else lines[centers[0]].text[:300]
    chunks = _documentation(query, retriever, use_llm, stats)
    stats["chunks_retrieved"] = len(chunks)
    result["sources"] = [{"n": n, "title": c["title"], "url": c["url"]} for n, c in enumerate(chunks, 1)]
    if use_llm:
        _ask_llm(request, result, shown, match, chunks, stats)
    return result


def _ask_llm(
    request: Request,
    result: dict,
    shown: list[Line],
    match: known_failures.Match | None,
    chunks: list[dict],
    stats: dict,
) -> None:
    """Improve `result` with the LLM's answer, but only with the parts that pass the checks."""
    facts = {k: result[k] for k in ("failing_step", "exit_code", "first_error")}
    usage: dict = {}
    try:
        reply = parse_reply(
            "".join(providers.stream(prompts.DIAGNOSE_JSON, [], _prompt(request, shown, facts, match, chunks), usage))
        )
    except providers.FAILOVER_ERRORS as e:
        log.warning("diagnosis without LLM (%s)", type(e).__name__)
        stats["llm_error"] = type(e).__name__
        result["notice"] = NO_LLM_NOTICE
        return
    stats.update(usage)
    evidence = verify_evidence(reply.get("evidence"), shown) if reply else []
    cause = str((reply or {}).get("root_cause") or "").strip()
    if reply is None or (reply.get("enough_evidence") is not False and (not evidence or not cause)):
        stats["llm_rejected"] = True
        result["notice"] = BAD_LLM_NOTICE
        return

    # Workflow YAML and Markdown code can contain numeric arrays. Only validate prose references.
    def prose(field: str) -> str:
        text = chat.strip_code(str(reply.get(field) or ""))
        # A plain Node matrix can occur outside Markdown. Keep subsequent source numbers.
        return re.sub(r"\bnode:[ \t]*\[\s*\d+(?:\s*,\s*\d+)+\s*\]", "", text, flags=re.IGNORECASE)

    references = [
        n.strip()
        for field in ("title", "root_cause", "fix", "verify", "missing")
        for group in re.findall(r"(?<!\w)\[\s*(\d+(?:\s*,\s*\d+)*)\s*\]", prose(field))
        for n in group.split(",")
    ]
    allowed = {str(source["n"]) for source in result["sources"]}
    if any(n not in allowed for n in references):
        stats["llm_rejected"] = True
        result["notice"] = BAD_LLM_NOTICE
        result["checks"]["citations"] = False
        return
    if reply.get("enough_evidence") is False:
        if result["status"] != "diagnosed" and reply.get("missing"):
            result["fix"] = str(reply["missing"])[:2000]
            result["method"] = "rules+llm"
        return
    confidence = str(reply.get("confidence")).lower()
    result.update(
        status="diagnosed",
        method="rules+llm" if match else "llm",
        title=str(reply.get("title") or result["title"])[:160],
        root_cause=cause[:3000],
        confidence=confidence if confidence in ("high", "medium", "low") else "low",
        evidence=evidence,
        fix=str(reply.get("fix") or result["fix"])[:6000],
        verify=str(reply.get("verify") or result["verify"])[:3000],
    )
    result["checks"] = {
        "evidence": True,
        "citations": True if references else None,
    }
    patched = reply.get("patched_workflow")
    if (
        request.workflow
        and isinstance(patched, str)
        and patched.strip()
        and patched.strip() != request.workflow.strip()
    ):
        result["patch"] = check_patch(request.workflow, patched)


# --- output ---


def _fence(text: str) -> str:
    """A code fence that the text cannot close."""
    longest = max((len(m) for m in re.findall(r"`+", text)), default=0)
    return "`" * max(3, longest + 1)


def _no_mentions(text: str) -> str:
    """A pasted comment must not notify people named in a log."""
    return re.sub(r"(?<![\w`/.])@(?=[A-Za-z0-9])", "@\u200b", text)


def to_markdown(result: dict) -> str:
    """The diagnosis as a GitHub comment. Also the text that is saved in the conversation."""
    out = [f"### CI failure: {_no_mentions(result['title'])}", ""]
    where = [f"**Failing step:** `{result['failing_step'].replace('`', '')}`"] if result["failing_step"] else []
    if result["exit_code"] is not None:
        where.append(f"**Exit code:** {result['exit_code']}")
    where.append(f"**Confidence:** {result['confidence']}")
    out += [" · ".join(where), "", f"**Root cause:** {_no_mentions(result['root_cause'])}", ""]
    for key, value in result.get("test_failure", {}).items():
        out.append(f"- {key.capitalize()}: `{_no_mentions(value.replace('`', ''))}`")
    if result["evidence"]:
        quoted = "\n".join(f"{e['line']}: {e['text']}" for e in result["evidence"])
        fence = _fence(quoted)
        out += ["**Evidence** (line numbers of the log)", f"{fence}text", quoted, fence, ""]
    if result["fix"]:
        out += [f"**Fix**\n\n{_no_mentions(result['fix'])}", ""]
    patch = result["patch"]
    if patch:
        fence = _fence(patch["diff"])
        state = {
            "checked": "Static checks passed (YAML, actionlint and zizmor). Execution has not been tested.",
            "manual_review": "**Manual review required**",
            "failed": "**Not verified**",
        }[patch["verification_status"]]
        out += [
            f"**Suggested workflow change** (AI suggestion, {state})",
            f"{fence}diff",
            patch["diff"].rstrip("\n"),
            fence,
            "",
        ]
        if patch["verification_status"] == "manual_review":
            labels = {True: "pass (no new findings)", False: "new findings", None: "unavailable"}
            out += [" · ".join(f"{tool}: {labels[patch['checks'][tool]]}" for tool in ("actionlint", "zizmor")), ""]
        out += [f"- Check this: {_no_mentions(w)}" for w in patch["warnings"]] + ([""] if patch["warnings"] else [])
        for issue in patch["checks"]["new_issues"]:
            out.append(f"- {issue['tool']} line {issue['line']}: {_no_mentions(issue['message'])}")
    if result["verify"]:
        out += [f"**How to verify:** {_no_mentions(result['verify'])}", ""]
    if result["sources"]:
        out += ["**Documentation:** " + ", ".join(f"[{s['title']}]({s['url']})" for s in result["sources"]), ""]
    if result.get("comparison"):
        out += [result["comparison"]["markdown"], ""]
    made_by = {"rules": "built-in rules", "llm": "an AI model", "rules+llm": "built-in rules and an AI model"}[
        result["method"]
    ]
    out.append(f"<sub>DevOps Copilot, by {made_by}. Check it before you apply it.</sub>")
    return "\n".join(out)


def events(result: dict) -> Iterator[dict]:
    """The same SSE events as every other answer; the done event carries the result card."""
    text = to_markdown(result)
    # The delta becomes chat history. Keep comparison metadata in the card only.
    history = to_markdown({k: v for k, v in result.items() if k != "comparison"}) if "comparison" in result else text
    yield {"event": "delta", "text": history}
    yield {
        "event": "done",
        "sources": result["sources"],
        "citation_ok": result["checks"]["citations"] is not False,
        "diagnosis": {**result, "comment": text},
        **({"notice": result["notice"]} if result["notice"] else {}),
    }


def from_message(message: str) -> Request:
    """A chat message: an Actions URL, or a pasted log that may come with its workflow file."""
    ref = ghlogs.find_url(message)
    if ref:
        return from_url(ref, note=message)
    body, workflow = split_workflow(message)
    return Request(body, workflow)


def split_workflow(message: str) -> tuple[str, str | None]:
    """The message without its fenced workflow file, and that file."""
    workflow = analyze.extract_yaml(message)
    if workflow is None or "```" not in message:
        return ("" if workflow else message), workflow
    for block in analyze.FENCE_RE.finditer(message := message.replace("\r\n", "\n")):
        if analyze.extract_yaml(block[0]) == workflow:
            message = message.replace(block[0], "")
            break
    return re.sub(r"^[ \t]*```[^\n`]*$", "", message, flags=re.MULTILINE), workflow


def from_url(ref: ghlogs.RunRef, note: str = "", *, compare: bool = True, access: str | None = None) -> Request:
    if access is not None:
        fetched = ghlogs.fetch(ref, compare=compare, access=access)
    else:
        fetched = ghlogs.fetch(ref) if compare else ghlogs.fetch(ref, compare=False)
    source = {
        "kind": "url",
        "url": fetched.run_url,
        "repo": fetched.repo,
        "job": fetched.job,
        "workflow": fetched.workflow_path,
    }
    return Request(
        fetched.text,
        fetched.workflow,
        note,
        source,
        fetched.step,
        fetched.step_started,
        fetched.step_completed,
        fetched.comparison,
    )


def saved_message(request: Request) -> str:
    """What the conversation keeps of the user's input: redacted and short."""
    if request.source["kind"] == "url":
        return f"{PASTE_TITLE} {request.source['url']}"
    if request.source["kind"] == "file":
        return f"{PASTE_TITLE} {request.source['name']}"
    text = logtext.condense(redact.redact(normalize(request.text).strip())[0], 4000)
    fence = _fence(text)
    return f"{PASTE_TITLE}\n{fence}log\n{text}\n{fence}"
