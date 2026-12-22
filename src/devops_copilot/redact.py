"""Remove secrets from logs before they are stored, logged or sent to an LLM.

Known token formats are matched anywhere; other values are removed when their name says they are secret
(`DB_PASSWORD=...`, `Authorization: ...`). Line breaks are kept, so line numbers still match the original log. This is a
safety net, not a guarantee: a secret with an unknown format and no telling name can stay in the text.
"""

import re
from collections import Counter

_NAME = r"(?:pass(?:word|wd|phrase)|pwd|secret|token|api[_-]?key|access[_-]?key|account[_-]?key|private[_-]?key|credentials?)"
# Values that are not secrets: masks, references, booleans, permission levels and words from error messages.
_HARMLESS = (
    r"(?!(?:\*{3,}|\[REDACTED|\$|%\w+%|<|\{\{|(?:true|false|null|none|nil|undefined|read|write|admin|required|missing|"
    r"invalid|expired|empty|unset|not|is|was|inherit|yes|no|error|failed|denied|unknown|must|cannot|could)\b))"
)
TOKENS: tuple[tuple[str, re.Pattern[str]], ...] = tuple(
    (kind, re.compile(pattern))
    for kind, pattern in (
        ("github-token", r"\b(?:gh[pousr]_[A-Za-z0-9]{30,255}|github_pat_[A-Za-z0-9_]{50,255})"),
        ("gitlab-token", r"\bgl(?:pat|ptt|cbt|rt)-[\w-]{20,}"),
        ("aws-access-key", r"\b(?:AKIA|ASIA|AROA|AIDA)[A-Z0-9]{16}\b"),
        ("google-key", r"\bAIza[\w-]{35}|\bya29\.[\w-]{20,}"),
        ("slack-token", r"\bxox[abeoprs]-[\w-]{10,}|https://hooks\.slack\.com/services/[\w/]+"),
        ("stripe-key", r"\b[srp]k_(?:live|test)_[A-Za-z0-9]{16,}"),
        ("npm-token", r"\bnpm_[A-Za-z0-9]{36}"),
        ("pypi-token", r"\bpypi-[\w-]{50,}"),
        ("docker-token", r"\bdckr_[a-z]{2,4}_[\w-]{20,}"),
        ("groq-key", r"\bgsk_[A-Za-z0-9]{20,}"),
        ("huggingface-token", r"\bhf_[A-Za-z0-9]{30,}"),
        ("sendgrid-key", r"\bSG\.[\w-]{16,}\.[\w-]{16,}"),
        ("ai-key", r"\bsk-[A-Za-z0-9_-]{20,}"),
        ("telegram-token", r"\b\d{8,10}:AA[\w-]{33}"),
        ("jwt", r"\beyJ[\w-]{8,}\.eyJ[\w-]{8,}\.[\w-]*"),
    )
)
PRIVATE_KEY_RE = re.compile(
    r"(-----BEGIN [A-Z0-9 ]{0,40}PRIVATE KEY(?: BLOCK)?-----)(.{0,20000}?)(-----END [A-Z0-9 ]{0,40}PRIVATE KEY(?: BLOCK)?-----|\Z)",
    re.DOTALL,
)
URL_LOGIN_RE = re.compile(r"\b([a-zA-Z][a-zA-Z0-9+.-]{1,20}://)([^\s/:@]{0,100}):([^\s/@]{1,300})@")
AUTH_HEADER_RE = re.compile(
    r"\b((?:proxy-)?authorization|x-api-key|cookie|set-cookie)([\"']?\s{0,3}[:=]\s{0,3}[\"']?)" + _HARMLESS +
    r"((?:(?:basic|bearer|token|digest)\s+)?)(?!\*{3})[^\r\n\"']{4,}",
    re.IGNORECASE,
)  # fmt: skip
BEARER_RE = re.compile(r"\b(bearer\s+)(?!\*{3}|\[REDACTED|token\b)[A-Za-z0-9._~+/-]{16,}=*", re.IGNORECASE)
NAMED_VALUE_RE = re.compile(
    r"(?<![\w.-])([\w.-]{0,60}?" + _NAME + r"[\w-]{0,40})([\"']?\s{0,3}(?:=>|[:=])\s{0,3})" + _HARMLESS +
    r"(\"[^\"\r\n]{3,}\"|'[^'\r\n]{3,}'|[^\s\"',;&]{4,})",
    re.IGNORECASE,
)  # fmt: skip
QUOTED_HARMLESS_RE = re.compile(r"^[\"']" + _HARMLESS)
FLAG_RE = re.compile(r"(--?" + _NAME + r"[\w-]{0,20}\s+)" + _HARMLESS + r"(?!-)([^\s]{4,})", re.IGNORECASE)
HINT_RE = re.compile(_NAME + r"|authorization|bearer|cookie|x-api-key", re.IGNORECASE)


def _mark(kind: str) -> str:
    return f"[REDACTED:{kind}]"


def redact(text: str) -> tuple[str, dict[str, int]]:
    """The text without secrets, and how many of each kind were removed (never the values)."""
    found: Counter[str] = Counter()

    def private_key(m: re.Match[str]) -> str:
        found["private-key"] += 1
        return m[1] + _mark("private-key") + "\n" * m[2].count("\n") + m[3]

    def url_login(m: re.Match[str]) -> str:
        if m[3].startswith(("***", "[REDACTED", "$")):
            return m[0]
        found["url-password"] += 1
        return f"{m[1]}{m[2]}:{_mark('url-password')}@"

    def header(m: re.Match[str]) -> str:
        found["auth-header"] += 1
        return m[1] + m[2] + m[3] + _mark("auth-header")

    def bearer(m: re.Match[str]) -> str:
        found["auth-header"] += 1
        return m[1] + _mark("auth-header")

    def named(m: re.Match[str]) -> str:
        value = m[3]
        quote = value[0] if value[0] in "\"'" else ""
        if quote and not QUOTED_HARMLESS_RE.match(value):
            return m[0]
        found["named-secret"] += 1
        return f"{m[1]}{m[2]}{quote}{_mark('named-secret')}{quote}"

    def flag(m: re.Match[str]) -> str:
        found["named-secret"] += 1
        return m[1] + _mark("named-secret")

    if "PRIVATE KEY" in text:
        text = PRIVATE_KEY_RE.sub(private_key, text)
    for kind, pattern in TOKENS:
        text, count = pattern.subn(_mark(kind), text)
        if count:
            found[kind] += count
    if "://" in text:
        text = URL_LOGIN_RE.sub(url_login, text)
    lines = text.split("\n")
    for i, line in enumerate(lines):
        if HINT_RE.search(line):  # most log lines have no secret name: skip the slower patterns for them
            line = AUTH_HEADER_RE.sub(header, line)
            line = BEARER_RE.sub(bearer, line)
            line = NAMED_VALUE_RE.sub(named, line)
            lines[i] = FLAG_RE.sub(flag, line)
    return "\n".join(lines), dict(found)
