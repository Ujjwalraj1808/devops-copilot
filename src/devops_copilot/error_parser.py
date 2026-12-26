"""Extract bounded diagnostics from a single redacted failed step."""

import re
from dataclasses import dataclass
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from devops_copilot.diagnose import Line


@dataclass
class Diagnostic:
    type: str
    message: str
    file: str | None = None
    line: int | None = None
    symbol: str | None = None
    classification: str = "symptom"
    related: tuple[int, ...] = ()


# Each search is anchored to compiler or exception output, never arbitrary prose.
COMPILER = re.compile(
    r"(?P<file>.+?\.(?:[cm]?[jt]sx?|go|java|kt))"
    r"(?::\[?|\()(?P<line>\d{1,8})(?:[:,]\d+)?[\])]?[:]?\s*"
    r"(?:(?:error[: ]+)?(?P<code>TS\d+): )?(?P<message>.+)"
)
EXCEPTION = re.compile(
    r'(?:Exception in thread "[^"]+" |Caused by: )?(?:[\w$]+\.)*'
    r"(?P<kind>\w*(?:Error|Exception)|panic)(?: \[\w+\])?: (?P<message>.+)"
)
LINK = re.compile(
    r"(?:cannot find -l\s*|library not found for -l|undefined (?:reference to|symbol:?)\s+)[\x60'\"]?([\w.+:@/-]+)",
    re.IGNORECASE,
)
SYMBOL = re.compile(
    r"(?:No module named|Cannot find (?:module|package|value|name|function|type)|name|undefined:|"
    r"symbol:\s+(?:variable|class|method)|package)\s+['\"\x60]?([\w@./$-]+)",
    re.IGNORECASE,
)
DIRECT = re.compile(
    r"^(?:No module named |Cannot find (?:module|package|name|symbol)\b|Cannot import name |"
    r"name .+ is not defined|[\w$]+ is not defined|undefined: |incompatible types: |"
    r"package \S+ does not exist|cannot use .+ as .+|cannot assign |mismatched types\b|"
    r"runtime error: (?:index out of range|invalid memory address|integer divide by zero|slice bounds out of range)|"
    r"division by zero$|invalid syntax\b|No such file or directory\b|\[Errno 2\] No such file or directory)",
    re.IGNORECASE,
)


def _parse(text: str) -> Diagnostic | None:
    body = text.removeprefix("##[error]").removeprefix("[ERROR]").strip()
    body = re.sub(r"^E\s{2,}(?=\w+Error:)", "", body)
    if body.startswith("at ") or re.search(r"\.go:\d+ \+0x[\da-f]+$", body):
        return None
    if m := COMPILER.fullmatch(body):
        file = m["file"]
        message = m["message"].removeprefix("error: ")
        if m["code"]:
            kind = m["code"]
        elif file.endswith(".go"):
            kind = "Go compile"
        elif file.endswith((".java", ".kt")):
            kind = "javac"
        else:
            return None
        error = Diagnostic(kind, message, file, int(m["line"]))
    elif m := EXCEPTION.fullmatch(body):
        error = Diagnostic(m["kind"], m["message"])
    elif m := re.fullmatch(r"error\[(E\d+)\]: (.+)", body):
        error = Diagnostic(m[1], m[2])
    elif body == "WARNING: DATA RACE":
        return Diagnostic("data race", body, classification="cause")
    elif m := re.match(r"(?:> )?(Could not (?:find|resolve) ([\w.-]+:[\w.-]+:[\w.+-]+))", body):
        return Diagnostic(
            "Gradle", m[1], symbol=m[2].rstrip("."), classification="cause" if "find" in m[1] else "symptom"
        )
    elif m := re.search(r"Could not find artifact ([\w.-]+:[\w.-]+:[\w.:-]+)", body):
        return Diagnostic("Maven", body, symbol=m[1], classification="cause")
    elif re.search(
        r"(?:^|[/\s])(?:ld(?:\.lld)?|rust-lld|lld-link|link\.exe):|\.o:|^undefined (?:reference|symbol)", body
    ) and (m := LINK.search(body)):
        return Diagnostic("linker", body, symbol=m[1].rstrip(":"), classification="cause")
    else:
        return None

    if symbol := SYMBOL.search(error.message):
        error.symbol = symbol[1]
    if error.type == "Go compile" and re.search(
        r"imported and not used|\((?:typecheck|revive|staticcheck|govet|unused|errcheck)\)$", error.message
    ):
        error.classification = "cause"
    if error.type == "SyntaxError":
        error.classification = "cause"
    if error.type in {"AssertionError", "AssertionException"}:
        return error
    if error.type == "ModuleNotFoundError" and re.fullmatch(r"[\w.]+", error.message):
        error.symbol = error.message
        error.classification = "cause"
    elif error.type == "RangeError" and re.search(
        r"\b(?:bad port -?\d+|port\b.{0,60}(?:out of range|must be|outside))", error.message, re.IGNORECASE
    ):
        error.symbol = "port"
        error.classification = "cause"
    elif error.type in {"ClassNotFoundException", "NoClassDefFoundError"}:
        error.symbol = error.message.split()[0]
        error.classification = "cause"
    elif DIRECT.search(error.message) or error.type.startswith(("TS", "E0")):
        error.classification = "cause"
    return error


def independent_error(text: str) -> bool:
    """A new compiler/runtime diagnostic, not a wrapper repeating a network failure."""
    diagnostic = _parse(text[:400])
    if not diagnostic or re.search(r"curl|ENOTFOUND|resolve host|DNS|network|EAI_AGAIN", text, re.IGNORECASE):
        return False
    return diagnostic.classification == "cause" or diagnostic.type in {
        "TypeError",
        "RangeError",
        "SyntaxError",
        "ReferenceError",
    }


def _location(error: Diagnostic, before: list[str], after: list[str]) -> None:
    if error.type == "javac":
        for text in after[:3]:
            if m := re.search(r"symbol:\s+(?:variable|class|method)\s+(\w+)", text):
                error.symbol = m[1]
                break
    if error.file:
        return
    for text in reversed(before):
        if m := re.match(r'File "([^"]+)", line (\d{1,8})(?:, in (.+))?', text):
            error.file, error.line = m[1], int(m[2])
            error.symbol = error.symbol or m[3]
            return
        if EXCEPTION.fullmatch(text):
            break
    previous = ""
    for text in after:
        if EXCEPTION.fullmatch(text) or text.startswith("error["):
            break
        if m := re.fullmatch(
            r"(?:at |--> )?(?:([^()]+?) ?\()?(.+?\.(?:go|rs|java|kt|[cm]?[jt]sx?)):(\d{1,8})(?::\d+)?\)?(?: \+0x[\da-f]+)?",
            text,
        ):
            error.file, error.line = m[2].removeprefix("file://"), int(m[3])
            error.symbol = error.symbol or m[1]
            if error.file.endswith(".go") and "(" in previous:
                error.symbol = previous.partition("(")[0]
            return
        previous = text


def mask_retries(lines: list["Line"], region: range) -> None:
    """Clear the last diagnostic on explicit retry success, not unrelated earlier failures."""
    from dataclasses import replace

    start = region.start
    for i in region:
        if re.fullmatch(
            r"(?:retry(?: #?\d+)? (?:succeeded|successful|ok)|recovered successfully)[.!]?",
            lines[i].text.strip(),
            re.IGNORECASE,
        ):
            for j in range(i - 1, max(start - 1, i - 13), -1):
                text = lines[j].text.strip()
                if text.startswith(("curl:", "##[group]", "npm ")):
                    break
                if _parse(text[:400]):
                    lines[j] = replace(lines[j], text="")
                    break
            start = i + 1


def _tool_error(text: str, previous: str, following: str, exit_one: bool) -> Diagnostic | None:
    """Use paired tool markers where a single line would also match healthy output."""
    if text.startswith("error: ") and "previous error" not in text and re.match(r"--> .+\.rs:\d+:\d+", following):
        return Diagnostic("rustc", text[7:], classification="cause")
    if re.fullmatch(r"[\w-]+(?:@[\w.+-]+)? requires rustc \d+\.\d+(?:\.\d+)?", text):
        return Diagnostic("Cargo", text, classification="cause")
    if text.startswith("AssertionError") and "Parsing error: " in text:
        return Diagnostic("Parsing error", text.split("Parsing error: ", 1)[1], classification="cause")
    if re.match(r"(?:E\s+)?Failed: Timeout .+ from pytest-timeout", text):
        return Diagnostic("pytest-timeout", text, classification="cause")
    if re.match(r"[1-9]\d* files? would be reformatted\b", text):
        return Diagnostic("Black", text, classification="cause")
    if re.match(r"- hook id: \S+", text) and re.search(r"\.{3,}Failed$", previous):
        return Diagnostic("Failed hook", text, symbol=text.split()[-1], classification="cause")
    if re.match(r"curl: \((?:5|7|18|28|35|52|55|56|60)\) .+", text):
        return Diagnostic("curl network failure", text, classification="cause")
    if text.startswith("failed to copy: httpReadSeeker:") and re.search(
        r"docker image|pulling from", previous + " " + following, re.IGNORECASE
    ):
        return Diagnostic("Docker image pull", text, classification="cause")
    if exit_one and re.match(
        r"(?:Please (?:add|update|provide|set|remove) |(?i:(?:error|fatal): (?:missing required |invalid configuration|no such file|expected .+ but got )))\S",
        text,
    ):
        return Diagnostic("Script error", text, classification="cause")
    return None


class Build:
    """State confined to one step. A warning requires an explicit fatal compiler flag."""

    def __init__(self) -> None:
        self.warning: tuple[int, str] | None = None
        self.gradle = False
        self.depth = -1
        self.parents: list[tuple[int, int, str]] = []

    def observe(self, i: int, line: str) -> tuple[int, Diagnostic] | None:
        text = line.strip()
        if re.match(r"\[WARNING\] .+\.java:\[\d+,\d+\] \[\w+\]", text):
            self.warning = self.warning or (i, text)
        elif self.warning and re.search(r"warnings found and -Werror specified", text):
            n, warning = self.warning
            self.warning = None
            return i, Diagnostic(
                "Maven -Werror", warning + " (warnings treated as errors)", classification="cause", related=(n,)
            )
        if text == "* What went wrong:":
            self.parents.clear()
            self.gradle = True
            self.depth = -1
        elif text.startswith(("* ", "BUILD ")):
            self.gradle = False
        elif self.gradle and text.startswith("Execution failed for task"):
            self.parents = [(-1, i, text)]
        elif self.gradle and text.startswith("> "):
            depth = len(line) - len(line.lstrip())
            while self.parents and self.parents[-1][0] >= depth:
                self.parents.pop()
            parents = self.parents[-4:]
            self.parents.append((depth, i, text[2:]))
            if (
                parents
                and depth >= self.depth
                and re.search(
                    r"(?i)\b(?:received status code [45]\d\d|connection refused|(?:read|connect|connection) timed out|"
                    r"out of memory|permission denied|unknown host: \S+|UnknownHostException: \S+|"
                    r"no space left on device|PKIX path building failed|unsupported class file major version \d+)\b",
                    text,
                )
                and not re.match(r"> (?:Execution failed|Could not (?:resolve|determine|download)|Run with)", text)
            ):
                self.depth = depth
                operation = " / ".join(p[2] for p in parents)
                reason = text[2:] + (f" ({operation})" if operation else "")
                return i, Diagnostic("Gradle", reason, classification="cause", related=tuple(p[1] for p in parents))
        return None


# Match a terminal diagnostic, or one connected to a failure summary from the same tool.
RECOVERY = re.compile(
    r"^(?:--- PASS:|PASS\b|ok\b|test .+ \.\.\. ok\b)|\b(?:continuing without|falling back to|retry succeeded)\b",
    re.IGNORECASE,
)
OTHER_FAILURE = re.compile(
    r"^(?:--- FAIL:|FAILED |FAIL |test .+ \.\.\. FAILED|\d+ problems?\b|ERROR: (?!could not compile)|Fatal: )"
)


def _family(error: Diagnostic) -> str:
    if error.type in {"Go compile", "panic", "data race"}:
        return "go"
    if error.type.startswith("E0") or error.type in {"linker", "rustc"}:
        return "rust"
    if error.type in {"javac", "Maven", "Gradle", "Maven -Werror"}:
        return "java"
    if error.type.startswith("TS"):
        return "ts"
    return error.type


def find(lines: list["Line"], region: range) -> tuple[int, Diagnostic] | None:
    """Mask stale diagnostics in the working copy before YAML rules and first-error selection."""
    from dataclasses import replace

    def body(i: int) -> str:
        return lines[i].text[:400].strip()

    pending: list[tuple[int, Diagnostic]] = []
    header = False
    build = Build()
    summary = ""

    def discard() -> None:
        for index, _ in pending:
            lines[index] = replace(lines[index], text="")
        pending.clear()

    jest_header = -10
    for i in region:
        text = body(i)
        if text.startswith("##[group]Run "):
            header = True
            continue
        if text.startswith("##[endgroup]"):
            header = False
            continue
        if header:
            continue
        if re.fullmatch(r"(?:●\s*)?Test suite failed to run", text):
            jest_header = i
            discard()
            continue
        if i - jest_header <= 3 and re.fullmatch(r"""Cannot find module ['"][^'"]+['"] from ['"][^'"]+['"]""", text):
            text = "Error: " + text
            jest_header = -10
        if RECOVERY.search(text) or text.startswith(("✓ ", "✔ ")):
            jest_header = -10
            build = Build()
            discard()
            summary = ""
            continue
        if observation := build.observe(i, lines[i].text[:400]):
            discard()
            pending.append(observation)
            summary = ""
            continue
        if (
            pending
            and text.startswith("FAILED ")
            and pending[-1][1].type == "pytest-timeout"
            and "from pytest-timeout" in text
        ):
            summary = "pytest-timeout"
        elif text.startswith("##[error]prek exited"):
            summary = "Failed hook"
        elif text.startswith("Error: exec:") and pending and pending[-1][1].type == "Parsing error":
            summary = "Parsing error"
        elif re.match(r"error: (?:could not compile|aborting due to)", text):
            summary = "rust"
        elif re.match(r"(?:\[(?:ERROR|INFO)\] )?(?:BUILD FAIL|Compilation failure)", text):
            summary = "java"
        elif text.startswith(("--- FAIL:", "FAIL\t")) and pending and pending[-1][1].type == "data race":
            summary = "go"
        elif re.match(r"Found \d+ errors?", text):
            summary = "ts"
        elif OTHER_FAILURE.match(text) and not text.startswith("ERROR:"):
            # A generic exception inside the failed test can carry an exact rule code.
            if text.startswith(("FAILED ", "--- FAIL:")) and all(e.classification == "symptom" for _, e in pending):
                pending.clear()
            else:
                discard()
            summary = ""
            continue
        elif error := _tool_error(
            text,
            body(i - 1) if i > region.start else "",
            body(i + 1) if i + 1 < region.stop else "",
            i == region.stop - 2
            and bool(re.fullmatch(r"(?:##\[error\])?Process completed with exit code 1\.?", body(i + 1))),
        ) or _parse(text):
            if (
                pending
                and error.classification == "symptom"
                and pending[-1][1].type in {"Maven -Werror", "Parsing error", "Gradle", "pytest-timeout"}
                and error.type in {"Error", "javac", "Gradle"}
            ):
                continue
            if pending and _family(pending[-1][1]) != _family(error):
                discard()
            if error.type == "Failed hook":
                error.related = (i - 1,)
                if error.symbol == "codespell":
                    for j in range(i + 1, min(i + 16, region.stop)):
                        detail = body(j)
                        if re.search(r"\.{3,}(?:Passed|Skipped|Failed)", detail):
                            break
                        if re.fullmatch(r".+:\d+:\s+\S+\s+==>\s+.+", detail):
                            error.message += f" - {detail}"
                            error.related += (j,)
                            break
            pending.append((i, error))
            summary = ""
        elif text.startswith("ERROR:"):
            discard()
            summary = ""
        if summary and pending and _family(pending[-1][1]) != summary:
            discard()

    if not pending:
        return None
    if not summary and region.stop - pending[-1][0] > 32:
        discard()
        return None
    i, error = next((item for item in pending if item[1].classification == "cause"), pending[-1])
    _location(
        error,
        [body(j) for j in range(max(region.start, i - 12), i)],
        [body(j) for j in range(i + 1, min(region.stop, i + 13))],
    )
    return i, error
