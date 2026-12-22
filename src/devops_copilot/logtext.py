"""Shorten long logs without losing the failure.

A build log usually ends with the error, and the cause is often far above it. So a shortened log keeps the first lines,
the last lines and a window around each distinct error, and says how many lines were left out in between.
"""

import re
from collections.abc import Iterator

HEAD_SHARE = 0.10
TAIL_SHARE = 0.35
LINES_BEFORE, LINES_AFTER = 12, 8  # around each error
MAX_LINE_CHARS = 2000
MARKER_CHARS = 60  # room for one "[... N lines omitted ...]" line
MAX_WINDOWS = 400

# Lines that name a failure for certain, then lines that probably do.
STRONG_ERROR_RE = re.compile(
    r"##\[error\]|::error|\bnpm ERR!|\bnpm error\b|\bfatal:|\bpanic:|traceback \(most recent|\bERROR: |"
    r"exit(?:ed)?(?: with)?(?: exit)? (?:code|status):? [1-9]|\*\*\* (?:\[|.*\bError \d)|segmentation fault|ImagePullBackOff|ErrImagePull|"
    r"CrashLoopBackOff|OOMKilled|permission denied|no space left on device|failed to solve",
    re.IGNORECASE,
)
ERROR_RE = re.compile(
    r"\b(?:error|errors|failed|failure|fatal|exception|denied|unauthorized|forbidden|cannot|could not|not found|"
    r"timed? ?out|killed|refused|unable to)\b|\b\w+(?:Error|Exception)\b",
    re.IGNORECASE,
)
NOT_AN_ERROR_RE = re.compile(
    r"\b(?:0|no) (?:errors?|failures?|failed)\b|\bfailed[:=] ?0\b|\berrors?[:=] ?0\b", re.IGNORECASE
)
OMITTED_RE = re.compile(r"^\[\.\.\. (\d+) lines? omitted \.\.\.\]$")
LOG_LINE_RE = re.compile(r"^\W{0,3}(?:\d{4}-\d\d-\d\d[T ]\d\d:\d\d|\[?\d\d:\d\d:\d\d|##\[|::(?:error|group))")
DIGITS_RE = re.compile(r"\d+")


def looks_like_log(text: str) -> bool:
    """Most of the first lines start with a timestamp or a GitHub Actions marker."""
    sample = [line for line in text[:20_000].split("\n")[:60] if line.strip()]
    return len(sample) >= 5 and sum(bool(LOG_LINE_RE.match(line)) for line in sample) * 2 > len(sample)


def is_error(line: str) -> bool:
    line = line[:MAX_LINE_CHARS]
    if STRONG_ERROR_RE.search(line):
        return True
    return bool(ERROR_RE.search(line)) and not NOT_AN_ERROR_RE.search(line)


def _clip(line: str, limit: int) -> str:
    """Keep both ends of one very long line."""
    if len(line) <= limit:
        return line
    note = f" [... {len(line) - limit} characters omitted ...] "
    room = max(limit - len(note), 0)
    return line[: room - room // 4] + note + (line[-(room // 4) :] if room // 4 else "")


def _from_both_ends(items: list[int]) -> Iterator[int]:
    """First, last, second, second to last, ...: the cause is often the first error and the result the last."""
    low, high = 0, len(items) - 1
    while low <= high:
        yield items[low]
        if low != high:
            yield items[high]
        low, high = low + 1, high - 1


def _error_lines(lines: list[str]) -> Iterator[int]:
    """Indexes of distinct error lines, the certain ones first. Lines that differ only in numbers count once."""
    strong: list[int] = []
    weak: list[int] = []
    seen: set[str] = set()
    for i, line in enumerate(lines):
        if not is_error(line):
            continue
        key = DIGITS_RE.sub("0", line)
        if key in seen:
            continue
        seen.add(key)
        (strong if STRONG_ERROR_RE.search(line) else weak).append(i)
    yield from _from_both_ends(strong)
    yield from _from_both_ends(weak)


def condense(text: str, limit: int) -> str:
    """`text` in at most `limit` characters: head, tail, windows around errors, with every omission marked."""
    if len(text) <= limit:
        return text
    lines = [_clip(line, min(MAX_LINE_CHARS, max(limit // 4, 80))) for line in text.split("\n")]
    keep = [False] * len(lines)
    budget = limit - 2 * MARKER_CHARS

    def cost(indexes) -> int:
        return sum(len(lines[i]) + 1 for i in indexes if not keep[i])

    def take(indexes, share: int) -> None:
        nonlocal budget
        for i in indexes:
            price = cost((i,))
            if price > share or price > budget:
                return
            keep[i] = True
            share, budget = share - price, budget - price

    take(range(len(lines)), int(limit * HEAD_SHARE))
    take(range(len(lines) - 1, -1, -1), int(limit * TAIL_SHARE))
    for count, i in enumerate(_error_lines(lines)):
        if count >= MAX_WINDOWS or budget <= MARKER_CHARS:
            break
        for window in (range(max(i - LINES_BEFORE, 0), min(i + LINES_AFTER + 1, len(lines))), (i,)):
            price = cost(window)
            if price and price + MARKER_CHARS <= budget:
                budget -= price + MARKER_CHARS
                for j in window:
                    keep[j] = True
                break
    take((i for i in range(len(lines) - 1, -1, -1) if not keep[i]), budget)  # spend what is left on the tail

    out: list[str] = []
    skipped = 0
    for i, line in enumerate(lines):
        if keep[i]:
            if skipped:
                out.append(_marker(skipped))
                skipped = 0
            out.append(line)
        else:
            skipped += 1
    if skipped:
        out.append(_marker(skipped))
    return "\n".join(out)


def _marker(count: int) -> str:
    return f"[... {count} line{'' if count == 1 else 's'} omitted ...]"
