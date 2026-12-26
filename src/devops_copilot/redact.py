"""Remove secrets from text before it is stored, logged or sent to an LLM or a web search.

Known token formats are matched anywhere. Other values are removed because of where they stand: after a name that says
they are secret (`DB_PASSWORD=...`, `Authorization: ...`), in the password option of a known command, in the login part
of a URL, or in a private key block. Line breaks are kept, so line numbers still match the original text. This is a
safety net, not a guarantee: a secret with an unknown format and no telling context stays in the text.

Every pattern must take linear time on hostile input: a scan either has a length limit or cannot start again inside the
text it has just covered. `tests/test_redact.py` checks this with 1 MB and 10 MB inputs.
"""

import re
from collections import Counter
from collections.abc import Callable

_NAME = r"(?:pass(?:word|wd|phrase)|pwd|secret|token|api[_-]?key|access[_-]?key|account[_-]?key|private[_-]?key|credentials?)"
_EXPRESSION = r"\$\{\{(?:(?!\}\}|\$\{\{)[^\r\n])*\}\}"  # ${{ secrets.X }}
_MARK = r"\[REDACTED:[a-z-]+\]|REDACTED-[a-z-]+"
# References that stay when they are only a part of a value. ${VAR:-text} is not one: the text can be a secret.
_REFERENCE = (
    _EXPRESSION + r"|\$\{(?:env:)?[A-Za-z_][\w.]*(?::?[-=]?\}|:?[?+][^{}\r\n]*\})|\$\([^()\r\n]*\)|" + _MARK
)  # fmt: skip
REFERENCE_RE = re.compile(f"({_REFERENCE})")
# A value is left alone only when all of it is one of these: a mask, a reference, a word that is no secret, or code.
HARMLESS_RE = re.compile(
    r"\*{3,}|" + _REFERENCE + r"|\{\{[^{}\r\n]*\}\}|%\w+%|<[^<>\r\n]*>|\{[A-Za-z_.]*\}"
    r"|\$(?:[A-Z_][A-Z0-9_]*|[A-Za-z_]+|(?i:env):\w+|[\d@*?#!$])"  # $VAR, $var; $ecretP4ss99 is not a variable name
    r"|(?i:true|false|null|none|nil|undefined|read|write|admin|required|missing|invalid|expired|empty|unset|not|is|was|"
    r"inherit|yes|no|error|failed|denied|unknown|must|cannot|could|basic|bearer|string|bytes|boolean|optional|await|"
    r"function|lambda)"
    r"|(?:os|process|self|this|config|settings|secrets|env|vars|inputs|github|steps|needs|matrix|args|request|req|var|"
    r"local|module)\.[A-Za-z_][\w.\[\]()]*"
    r"|[A-Za-z_][A-Za-z_.]*\([^\d]*"  # a function call
)
NUMBER_NAME_RE = re.compile(
    r"(?:tokens|count|limit|budget|length|size|ttl|timeout|expiry|expires(?:_in)?)$", re.IGNORECASE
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
        ("jwt", r"(?<![\w-])eyJ[\w-]{8,}\.eyJ[\w-]{8,}\.[\w-]*"),
    )
)
KEY_MARK_RE = re.compile(r"-----(BEGIN|END) [A-Z0-9 ]{0,40}PRIVATE KEY(?: BLOCK)?-----")
KEY_LINE_START_RE = re.compile(
    r"\s*(?:\d{4}-\d\d-\d\dT[\d:.]{8,18}Z?\s*)?(?:[>|\"'+-]\s*)?"
)  # timestamp, indent, diff sign
KEY_LINE_RE = re.compile(r"[A-Za-z0-9+/=]+|(?:Proc-Type|DEK-Info|Version|Comment|Hash): .*")
KEY_TEXT_RE = re.compile(r"[A-Za-z0-9+/=]{20,}")
KEY_PART_RE = re.compile(
    r"^(?:\\+[nr]|[A-Za-z0-9+/=]){20,}|^(?:\\+[nr])(?:\\+[nr]|[A-Za-z0-9+/=])+|[A-Za-z0-9+/=]{40,}"
)

URL_LOGIN_RE = re.compile(
    r"\b([a-zA-Z][a-zA-Z0-9+.-]{1,20}://)([^\s/:@?#\"'<>]*)(?::([^\s/\"'<>]*))?@",
)
URL_USERS = {"git", "user", "username", "oauth2", "x-access-token", "x-token-auth", "gitlab-ci-token"}
PORT_RE = re.compile(r"\d{1,5}[?#]")
_ATOM = _REFERENCE + r"|\{\{[^{}\r\n]*\}\}|<[^<>\r\n]{0,80}>"  # may contain spaces
AUTH_HEADER_RE = re.compile(
    r"\b((?:proxy-)?authorization|x-api-key|cookie|set-cookie)([\"']?\s{0,3}[:=]\s{0,3}[\"']?)"
    r"((?:(?:basic|bearer|token|digest)\s+)?)((?:" + _ATOM + r"|[^\r\n\"'])+)",
    re.IGNORECASE,
)  # fmt: skip
BEARER_RE = re.compile(r"\b(bearer\s+)(?!\*{3}|\[REDACTED|REDACTED-|token\b)[A-Za-z0-9._~+/-]{16,}=*", re.IGNORECASE)
NAMED_VALUE_RE = re.compile(
    r"(?<!://)(?<![\w.-])([\w.-]{0,60}?" + _NAME + r"[\w-]{0,40})([\"']?\s{0,3}(?:=>|:=|={1,3}|:)\s{0,3})"
    r"(\"[^\"\r\n]{3,}\"|'[^'\r\n]{3,}'|[\"']?(?:" + _ATOM + r"|[^\s\"',;&])+)",
    re.IGNORECASE,
)  # fmt: skip
_ARGUMENT = r"((?:" + _ATOM + r"|\"[^\"\r\n]*\"|'[^'\r\n]*'|[^\s\"'`])+)"
FLAG_RE = re.compile(
    r"(?<![\w-])(--?[\w-]{0,30}?" + _NAME + r"(?!-(?:stdin|file))[\w-]{0,20}[ \t]+)(?!-|id=)" + _ARGUMENT, re.IGNORECASE
)
HINT_RE = re.compile(_NAME + r"|authorization|bearer|cookie|x-api-key", re.IGNORECASE)

# The rest of a shell command: up to a pipe, `;`, `&` or the end of the line (a backslash continues the line).
_REST = r"(?=\s)((?:" + _EXPRESSION + r"|\\\r?\n|\"[^\"\r\n]*\"|'[^'\r\n]*'|[^\r\n|;&])*)"
PORTS_RE = re.compile(r"(?:[\d.]+:)?\d{1,5}(?:-\d{1,5})?:\d{1,5}(?:-\d{1,5})?(?:/\w+)?")
COMMANDS: tuple[tuple[re.Pattern[str], re.Pattern[str]], ...] = tuple(
    (re.compile(r"(?<![\w-])(?:" + command + ")" + _REST), re.compile(r"(?<!\S)(" + option + ")" + _ARGUMENT))
    for command, option in (
        (
            r"(?:docker|podman|nerdctl|buildah|skopeo|oras|az|oc|helm\s+registry)\s+login",
            r"-p(?!assw)(?:[ \t]+(?!-)|=)?",
        ),
        (
            r"(?:mysql(?:dump|admin|import|check|show|sh)?|mariadb(?:-dump|-admin)?)",
            r"-p(?!assw)",
        ),  # `-p NAME`: a database
        (r"sshpass", r"-p[ \t]*"),
        (r"redis-cli", r"-a[ \t]+"),
    )
)
CURL_RE = re.compile(r"(?<![\w-])curl(?:\.exe)?" + _REST)
CURL_USER_RE = re.compile(r"(?<!\S)(-[A-Za-z#]{0,8}[uU][ \t]*|--(?:proxy-)?user(?:[ \t]+|=))" + _ARGUMENT)
USER_PASSWORD_RE = re.compile(r"((?:" + _REFERENCE + r"|[^:])*):(.*)", re.DOTALL)
COMMAND_HINT_RE = re.compile(r"\slogin\s|mysql|mariadb|sshpass|redis-cli|curl")


def _is_harmless(value: str, name: str = "") -> bool:
    bare = value.strip().rstrip(".,:;!?)]}`")
    if HARMLESS_RE.fullmatch(value.strip()) or HARMLESS_RE.fullmatch(bare):
        return True
    if name and bare.lower() == name.lower():  # password=password passes a variable on
        return True
    return bare.isdigit() and len(bare) < 8 and bool(NUMBER_NAME_RE.search(name))


def _hide(value: str, mark: str, name: str = "") -> str | None:
    """The value with its secret parts replaced, or None when there is nothing to hide."""
    if len(value) > 1 and value[0] == value[-1] and value[0] in "\"'":
        inner = _hide(value[1:-1], mark, name)
        return None if inner is None else value[0] + inner + value[-1]
    if not value or _is_harmless(value, name):
        return None
    tail = ""  # brackets that belong to the text around the value, as in {token: abc}
    if value[-1] == "`" and value.count("`") % 2:  # `token: abc` in Markdown
        value, tail = value[:-1], "`"
    for _ in range(4):
        if value[-1:] not in tuple(")]}") or value.count(value[-1]) <= value.count("([{"[")]}".index(value[-1])]):
            break
        value, tail = value[:-1], value[-1] + tail
    parts = REFERENCE_RE.split(value)  # text, reference, text, ...
    secret = [part.strip(" \t.,:;/@_-") for part in parts[::2]]
    if len(parts) > 1 and sum(map(len, secret)) < 4:
        return None
    parts[::2] = [mark if s or len(parts) == 1 else part for s, part in zip(secret, parts[::2], strict=True)]
    return "".join(parts) + tail


def _hide_key_body(body: str, closed: bool, mark: str) -> str:
    """The text after a BEGIN line without the key. Without an END line only lines that look like key text go."""
    lines = body.split("\n")
    starts = ["", *[m[0] if (m := KEY_LINE_START_RE.match(line)) else "" for line in lines[1:]]]
    contents = [line[len(start) :].strip() for line, start in zip(lines, starts, strict=True)]
    if not any(content.replace(mark, "") for content in contents):
        return body
    if closed:
        return mark + "\n".join(starts)
    out = [KEY_PART_RE.sub(mark, lines[0])]
    removed = False
    in_key = not contents[0].replace(mark, "")
    for line, start, content in zip(lines[1:], starts[1:], contents[1:], strict=True):
        if not content:
            out.append(line)
        elif (in_key and KEY_LINE_RE.fullmatch(content)) or KEY_TEXT_RE.fullmatch(content):
            out.append(start)
            removed = True
        else:
            in_key = False
            out.append(KEY_PART_RE.sub(mark, line))
    if removed and mark not in out[0]:
        out[0] = mark + out[0]
    return "\n".join(out)


def _hide_private_keys(text: str, mark: str) -> tuple[str, int]:
    marks = list(KEY_MARK_RE.finditer(text))
    out, position, count = [], 0, 0
    for i, m in enumerate(marks):
        if m[1] == "END":
            continue
        following = marks[i + 1] if i + 1 < len(marks) else None
        end = following.start() if following else len(text)
        body = text[m.end() : end]
        hidden = _hide_key_body(body, bool(following and following[1] == "END"), mark) if body else body
        count += hidden != body
        out += [text[position : m.end()], hidden]
        position = end
    return "".join(out) + text[position:], count


SIGNED_QUERY = re.compile(
    r"""([?&](?:X-Amz-(?:Signature|Credential|Security-Token)|hmac)=)([^&#\s"'<>]+)""", re.IGNORECASE
)


def redact(text: str, yaml: bool = False) -> tuple[str, dict[str, int]]:
    """The text without secrets, and how many of each kind were removed (never the values).

    `yaml` uses a mark that is a plain YAML string: `[REDACTED:...]` would turn a value into a list."""
    found: Counter[str] = Counter()

    def mark(kind: str) -> str:
        return f"REDACTED-{kind}" if yaml else f"[REDACTED:{kind}]"

    def hide(value: str, kind: str, name: str = "") -> str:
        hidden = _hide(value, mark(kind), name)
        if hidden is None or hidden == value:
            return value
        found[kind] += 1
        return hidden

    def url_login(m: re.Match[str]) -> str:
        scheme, user, password = m.groups()
        if user.startswith("[REDACTED"):
            return m[0]
        if password is None:
            if not user or not scheme.lower().startswith("http") or user.lower() in URL_USERS:
                return m[0]
            return f"{scheme}{hide(user, 'url-token')}@"
        if PORT_RE.match(password):  # https://host:443?mail=a@b
            return m[0]
        return f"{scheme}{user}:{hide(password, 'url-password')}@"

    def header(m: re.Match[str]) -> str:
        if m[1].lower() == "cookie" and m[2].strip() == ":" and not m[3] and m[4].strip().lower() == "disabled":
            return m[0]
        first, *more = m[4].split() or [""]
        words = _is_harmless(first) and not any(c.isdigit() or c == "=" for word in more for c in word)
        if len(m[4]) < 4 or words:  # "authorization: required for this call" is a message
            return m[0]
        return m[1] + m[2] + m[3] + hide(m[4], "auth-header")

    def bearer(m: re.Match[str]) -> str:
        found["auth-header"] += 1
        return m[1] + mark("auth-header")

    def named(m: re.Match[str]) -> str:
        name, separator, value = m.groups()
        quoted = value[0] in "\"'"
        if separator.strip() == ":":
            if (
                name.lower() == "token"
                and re.search(r"\bunexpected\s+$", m.string[max(0, m.start() - 24) : m.start()], re.IGNORECASE)
                and re.fullmatch(r"[A-Za-z]|punc|identifier|operator|keyword", value)
            ):
                return m[0]
            if name.lower() == "tokenizer" and re.fullmatch(
                r"(?:bert|roberta|distilbert)-(?:base|large)(?:-(?:un)?cased)?", value
            ):
                return m[0]
        if value.lstrip("\"'").startswith("-----BEGIN") or (len(value) < 4 and not quoted and name.lower() != "token"):
            return m[0]
        if quoted and value[-1] != value[0]:  # no closing quote: a cut-off line
            return m[0] if len(value) < 5 else name + separator + value[0] + hide(value[1:], "named-secret", name)
        return name + separator + hide(value, "named-secret", name)

    def flag(m: re.Match[str]) -> str:
        return m[0] if len(m[2]) < 4 else m[1] + hide(m[2], "named-secret")

    def command_password(m: re.Match[str]) -> str:
        return m[0] if PORTS_RE.fullmatch(m[2]) else m[1] + hide(m[2], "command-password")

    def curl_login(m: re.Match[str]) -> str:
        quote = m[2][0] if m[2][0] in "\"'" and m[2][-1] == m[2][0] and len(m[2]) > 1 else ""
        login = USER_PASSWORD_RE.fullmatch(m[2][1:-1] if quote else m[2])
        if not login or login[2].startswith("//"):
            return m[0]
        user, password = login[1], login[2]
        if not password and len(user) >= 16 and any(c.isdigit() for c in user):  # -u API_KEY: with an empty password
            user = hide(user, "command-password")
        return f"{m[1]}{quote}{user}:{hide(password, 'command-password')}{quote}"

    def options(pattern: re.Pattern[str], replace: Callable[[re.Match[str]], str]) -> Callable[[re.Match[str]], str]:
        return lambda m: m[0][: m.start(1) - m.start()] + pattern.sub(replace, m[1])

    def signed(m: re.Match[str]) -> str:
        if m[2] in {"[REDACTED:signed-url]", "REDACTED-signed-url"}:
            return m[0]
        found["signed-url"] += 1
        return m[1] + mark("signed-url")

    if "?" in text or "&" in text:
        text = SIGNED_QUERY.sub(signed, text)
    if "PRIVATE KEY" in text:
        text, count = _hide_private_keys(text, mark("private-key"))
        if count:
            found["private-key"] = count
    for kind, pattern in TOKENS:
        text, count = pattern.subn(mark(kind), text)
        if count:
            found[kind] += count
    if "://" in text:
        text = URL_LOGIN_RE.sub(url_login, text)
    if COMMAND_HINT_RE.search(text):
        for command, option in COMMANDS:
            text = command.sub(options(option, command_password), text)
        text = CURL_RE.sub(options(CURL_USER_RE, curl_login), text)
    lines = text.split("\n")
    for i, line in enumerate(lines):
        if HINT_RE.search(line):  # most lines have no secret name: skip the slower patterns for them
            line = AUTH_HEADER_RE.sub(header, line)
            line = BEARER_RE.sub(bearer, line)
            line = NAMED_VALUE_RE.sub(named, line)
            lines[i] = FLAG_RE.sub(flag, line)
    return "\n".join(lines), dict(found)


def notice(count: int, where: str) -> str:
    """What the user is told about removed secrets."""
    return (
        f"{count} secret{' was' if count == 1 else 's were'} removed from {where} before it was saved or sent to an AI."
    )
