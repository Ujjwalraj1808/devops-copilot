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
    if error.type in {"AssertionError", "AssertionException"}:
        return error
    if error.type == "RangeError" and re.search(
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


def find(lines: list["Line"], region: range) -> tuple[int, Diagnostic] | None:
    def body(i: int) -> str:
        return lines[i].text[:400].strip()

    symptom = None
    header = False
    for i in region:
        text = body(i)
        if text.startswith("##[group]"):
            header = True
        elif text.startswith("##[endgroup]"):
            header = False
        elif not header and (error := _parse(text)):
            if error.classification == "cause":
                break
            if symptom is None:
                symptom = (i, error)
    else:
        if symptom is None:
            return None
        i, error = symptom
    _location(
        error,
        [body(j) for j in range(max(region.start, i - 12), i)],
        [body(j) for j in range(i + 1, min(region.stop, i + 13))],
    )
    return i, error
