"""Query routing: decide which pipeline answers a message. Heuristics only - no extra LLM call, no extra latency.

Routes
  docs     DevOps documentation RAG (GitHub Actions / Docker / AWS) with verified [n] citations.
  web      Gemini with Google Search grounding, cited sources, for fresh or external facts.
  code     Programming and debugging help (no documentation citations required).
  files    Answer about the attached PDF / DOCX / text / code files.
  general  Ordinary conversation, writing, explanations, maths.

`fallback` tells the orchestrator where to go when the docs route finds nothing relevant in the index.
"""

import re
from dataclasses import dataclass

MODES = ("auto", "docs", "web", "general", "code")

DEVOPS_RE = re.compile(
    r"\b(github actions?|workflows?|\.github|actions/\w+|gha|runners?|self-hosted|docker(?:file|hub)?|compose|"
    r"buildx|containers?|dockerignore|multi-stage|aws|ec2|s3|iam|lambda|cloudformation|cloudwatch|vpc|ecs|eks|"
    r"ci/cd|cicd|ci pipeline|kubernetes|k8s|helm|terraform|ansible|jenkins|gitlab ci|nginx|devops)\b",
    re.IGNORECASE,
)
DOCS_PHRASE_RE = re.compile(
    r"\b(?:according to|per|based on|in|from) the (?:official )?(?:docs|documentation)\b|\bofficial (?:docs|documentation)\b",
    re.IGNORECASE,
)
WEB_STRONG_RE = re.compile(
    r"\b(latest|newest|most recent|recent(?:ly)?|today|tonight|yesterday|this (?:week|month|year)|right now|"
    r"currently|as of|news|headlines?|weather|forecast|stock price|share price|exchange rate|score of|who won|"
    r"release notes?|changelog|breaking|trending|search (?:the )?(?:web|internet|online)|google it|look (?:it )?up|"
    r"on the (?:web|internet)|20(?:2[5-9]|3\d))\b|https?://",
    re.IGNORECASE,
)
WEB_WEAK_RE = re.compile(
    r"\b(price of|how much (?:does|is)|who is the (?:current|president|ceo|prime minister))\b", re.IGNORECASE
)
CODE_STRONG_RE = re.compile(
    r"```|traceback \(most recent|\b\w+(?:Error|Exception)\b|stack ?trace|segmentation fault|"
    r"\b(?:debug|refactor|code review|unit tests?|regex|regular expression|big-?o|time complexity)\b",
    re.IGNORECASE,
)
# Case-sensitive on purpose ("let me know" must not look like code).
CODE_SYNTAX_RE = re.compile(
    r"^\s*(?:def \w+\(|class \w+\s*[:({]|function \w+\(|import [\w.{]+|from [\w.]+ import |const \w+ =|"
    r"#include\s*<|public (?:static )?\w+ \w+\()|=>|\bSELECT\b.+\bFROM\b",
    re.MULTILINE,
)
CODE_WEAK_RE = re.compile(
    r"\b(python|javascript|typescript|java|golang|rust|c\+\+|c#|kotlin|swift|php|ruby|bash|powershell|sql|"
    r"react|node(?:\.js)?|django|flask|fastapi|pandas|numpy|algorithm|function|script|program|snippet|"
    r"compile[rd]?|syntax|variable|api endpoint|bug|exception|crash(?:es|ed)?|not working|doesn'?t work)\b",
    re.IGNORECASE,
)
CODE_ACTION_RE = re.compile(r"\b(write|implement|create|build|fix|optimi[sz]e|convert|explain|port)\b", re.IGNORECASE)
CHITCHAT_RE = re.compile(
    r"^\s*(hi|hello|hey|hola|namaste|thanks?|thank you|good (?:morning|evening|night)|how are you|who are you|"
    r"what can you do|tell me a (?:joke|story)|translate|summari[sz]e|rewrite|proofread|write (?:an? )?(?:email|poem|"
    r"story|essay|letter|cover letter)|explain like)\b",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class Route:
    name: str  # docs | web | code | files | general
    reason: str  # short human-readable explanation shown in the UI
    fallback: str | None = None  # where "docs" goes when the index has nothing relevant: "web" | "general" | None


def route(message: str, mode: str = "auto", has_files: bool = False) -> Route:
    """Pick a pipeline. An explicit mode always wins; attachments come next; then content signals."""
    if mode not in MODES:
        raise ValueError(f"unknown mode {mode!r}")
    if mode != "auto":
        return Route(mode, f"{mode} mode selected")
    if has_files:
        return Route("files", "attached files")

    devops = len(DEVOPS_RE.findall(message))
    web = 2 * len(WEB_STRONG_RE.findall(message)) + len(WEB_WEAK_RE.findall(message))
    code = 3 * len(CODE_STRONG_RE.findall(message)) + 3 * len(CODE_SYNTAX_RE.findall(message))
    code += len(CODE_WEAK_RE.findall(message))
    if CODE_ACTION_RE.search(message) and CODE_WEAK_RE.search(message):
        code += 1

    if DOCS_PHRASE_RE.search(message) and devops:
        return Route("docs", "asks about the documentation", fallback=None)
    if web >= 2:
        return Route("web", "needs current or external information")
    if code >= 3 and code > devops * 2:
        return Route("code", "programming or debugging request")
    if devops:
        return Route("docs", "DevOps topic", fallback="web")
    if code >= 2:
        return Route("code", "programming or debugging request")
    if CHITCHAT_RE.search(message):
        return Route("general", "conversation")
    # No clear signal: let the documentation index decide (a low similarity score sends it on to general).
    return Route("docs", "checking the documentation first", fallback="general")
