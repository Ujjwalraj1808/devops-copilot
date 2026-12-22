"""Query routing: decide which pipeline answers a message. Heuristics only - no extra LLM call, no extra latency.

Routes
  docs     DevOps documentation RAG (GitHub Actions / Docker) with verified [n] citations.
  web      Gemini with Google Search grounding, cited sources, for fresh or external facts.
  diagnose A pasted build / deploy failure: root cause and fix from the error text itself.
  code     Programming and debugging help (no documentation citations required).
  files    Answer about the attached PDF / DOCX / text / code files.
  general  Ordinary conversation, writing, explanations, maths.

`fallback` tells the orchestrator where to go when the docs route finds nothing relevant in the index.
"""

import re
from dataclasses import dataclass

from devops_copilot import ghlogs, logtext

MODES = ("auto", "docs", "web", "general", "code")

DEVOPS_RE = re.compile(
    r"\b(github actions?|workflows?|\.github|actions/\w+|gha|runners?|self-hosted|docker(?:file|hub)?|compose|"
    r"buildx|containers?|dockerignore|multi-stage|aws|ec2|s3|iam|lambda|cloudformation|cloudwatch|vpc|ecs|eks|"
    r"ci/cd|cicd|ci pipeline|kubernetes|k8s|helm|terraform|ansible|jenkins|gitlab ci|nginx|devops|kubectl|ghcr|dependabot|actionlint)\b",
    re.IGNORECASE,
)
DOCS_PHRASE_RE = re.compile(
    r"\b(?:according to|per|based on|in|from) the (?:official )?(?:docs|documentation)\b|\bofficial (?:docs|documentation)\b",
    re.IGNORECASE,
)
# Asks for something outside the docs, whatever the topic ("ubuntu-latest" and "image:latest" are not requests for news).
WEB_STRONG_RE = re.compile(
    r"(?<![-:\w])latest(?! tag\b)\b|\b(newest|most recent(?! call)|news|headlines?|weather|mausam|khabar|forecast|stock price|"
    r"share price|exchange rate|score of|who won|release notes?|changelog|trending|"
    r"search (?:the )?(?:web|internet|online)|google it|look (?:it )?up|on the (?:web|internet))\b",
    re.IGNORECASE,
)
# Words about time, and links. They ask for fresh facts only when the topic is not DevOps: "I am currently using
# GitHub Actions" and "reusable workflows in 2026" are documentation questions.
WEB_TIME_RE = re.compile(
    r"\b(recent(?:ly)?(?! call)|today|tonight|yesterday|this (?:week|month|year)|right now|currently|as of|breaking|aaj|"
    r"20(?:2[5-9]|3\d))\b|https?://",
    re.IGNORECASE,
)
WEB_WEAK_RE = re.compile(
    r"\b(price of|how much (?:does|is)|who is the (?:current|president|ceo|prime minister))\b", re.IGNORECASE
)
# Text that only appears when a build, container or script has failed.
FAILURE_RE = re.compile(
    r"##\[error\]|\bERESOLVE\b|\bnpm (?:ERR!|error (?:code|E[A-Z]+))|\bfailed to solve\b|\b(?:Err)?ImagePull(?:BackOff)?\b|"
    r"\bCrashLoopBackOff\b|\bOOMKilled\b|\bpermission(?: to \S+)? denied\b|\bprocess completed with exit code\b|"
    r"\bdid not complete successfully\b|\bexit(?:ed)?(?: with)?(?: exit)? (?:code|status):? [1-9]\d*\b|"
    r"\bno space left on device\b|\bpull access denied\b|\bmanifest unknown\b|\berror response from daemon\b|"
    r"\bresource not accessible by integration\b|\bunable to resolve action\b|^fatal: ",
    re.IGNORECASE | re.MULTILINE,
)
# "What does ImagePullBackOff mean?" is a question about a term, not a failure to diagnose.
DEFINITION_RE = re.compile(
    r"^\s*(?:what (?:is|are|does)|explain|define|meaning of)\b(?!.*\b(?:my|mera|meri|mere|fix|getting)\b)|\bkya (?:hai|hota hai)\s*\??\s*$",
    re.IGNORECASE,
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
    r"^\s*(hi|hello|hey|hola|namaste|thanks?|thank you|good (?:morning|evening|night)|kaise ho|shukriya|dhanyavaad|how are you|who are you|"
    r"what can you do|tell me a (?:joke|story)|translate|summari[sz]e|rewrite|proofread|write (?:an? )?(?:email|poem|"
    r"story|essay|letter|cover letter)|explain like)\b",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class Route:
    name: str  # docs | web | diagnose | code | files | general
    reason: str  # short human-readable explanation shown in the UI
    fallback: str | None = None  # where "docs" goes when the index has nothing relevant: "web" | "general" | None


def is_failure(message: str) -> bool:
    """A pasted error or log, or a link to an Actions run, as opposed to a question about an error term."""
    if logtext.looks_like_log(message) or ghlogs.find_url(message):
        return True
    if not FAILURE_RE.search(message):
        return False
    return "\n" in message.strip() or not DEFINITION_RE.search(message)


def route(message: str, mode: str = "auto", has_files: bool = False) -> Route:
    """Pick a pipeline. An explicit mode always wins; attachments come next; then content signals."""
    if mode not in MODES:
        raise ValueError(f"unknown mode {mode!r}")
    if mode != "auto":
        return Route(mode, f"{mode} mode selected")
    if has_files:
        return Route("files", "attached files")

    devops = len(DEVOPS_RE.findall(message))
    if is_failure(message):
        return Route("diagnose", "pasted failure")
    web = 2 * len(WEB_STRONG_RE.findall(message)) + len(WEB_WEAK_RE.findall(message))
    if not devops:
        web += 2 * len(WEB_TIME_RE.findall(message))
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
