"""Chat logic: sessions, question rewriting, retrieval, streamed answer, citation check."""

import logging
import re
import time
from collections.abc import Callable, Iterator

from devops_copilot import gemini, prompts, providers, retrieval

log = logging.getLogger("devops_copilot")

SYSTEM_PROMPT = prompts.DOCS_SYSTEM
REWRITE_PROMPT = prompts.REWRITE
NOT_FOUND = "I couldn't find this in the documentation I have."
HISTORY_LIMIT = 6
# A follow-up needs rewriting into a standalone search query only if it is short or points back at the conversation.
# A long, self-contained question is searched as it is, which saves one LLM call per message.
REFERS_BACK_RE = re.compile(
    r"\b(it|its|it's|that|this|these|those|they|them|their|there|same|above|previous|earlier|also|else|instead|"
    r"another|other|more|then|what about|how about)\b",
    re.IGNORECASE,
)
REWRITE_MAX_WORDS = 6
SESSION_TTL_SECONDS = 30 * 60
CITATION_RE = re.compile(r"\[(\d+(?:\s*,\s*\d+)*)\]")  # [1] and grouped forms like [1, 2, 5]
FENCE_RE = re.compile(r"^\s*```\s*(.*)$")
INLINE_CODE_RE = re.compile(r"`[^`\n]+`")
# Models paraphrase the exact NOT_FOUND sentence ("I couldn't find...", "The documentation does not contain...").
REFUSAL_MAX_CHARS = 300
REFUSAL_RE = re.compile(
    r"\b(?:couldn'?t|could not|can'?t|cannot|unable to) find\b"
    r"|\b(?:does not|doesn'?t|do not|don'?t) (?:contain|include|cover|mention)\b",
    re.IGNORECASE,
)


class Sessions:
    """Last HISTORY_LIMIT messages per session, dropped after SESSION_TTL_SECONDS idle."""

    def __init__(self):
        self._sessions: dict[str, dict] = {}

    def history(self, session_id: str, now: float) -> list[dict]:
        expired = [sid for sid, s in self._sessions.items() if now - s["last"] > SESSION_TTL_SECONDS]
        for sid in expired:
            del self._sessions[sid]
        return list(self._sessions.get(session_id, {"messages": []})["messages"])

    def add(self, session_id: str, role: str, text: str, now: float) -> None:
        session = self._sessions.setdefault(session_id, {"messages": [], "last": now})
        session["messages"] = (session["messages"] + [{"role": role, "text": text}])[-HISTORY_LIMIT:]
        session["last"] = now


def build_context(chunks: list[dict]) -> str:
    return "\n\n".join(
        f"[{n}] {c['title']} — {c['heading']} ({c['url']})\n{c['text']}" for n, c in enumerate(chunks, 1)
    )


def strip_code(answer: str) -> str:
    """The answer without fenced blocks and `inline code`, so a YAML list like `[10, 12]` is not read as a citation.

    Fences follow the UI's line-based rule: text after a closing fence (often a citation) is kept.
    """
    prose, in_code = [], False
    for line in answer.split("\n"):
        fence = FENCE_RE.match(line)
        if fence:
            if in_code:
                prose.append(fence.group(1))
            in_code = not in_code
        elif not in_code:
            prose.append(line)
    return INLINE_CODE_RE.sub("", "\n".join(prose))


def check_citations(answer: str, source_count: int) -> bool:
    """True when the answer cites at least one source and every [n] refers to an existing source."""
    numbers = [int(n) for group in CITATION_RE.findall(strip_code(answer)) for n in group.split(",")]
    return bool(numbers) and all(1 <= n <= source_count for n in numbers)


def is_refusal(answer: str) -> bool:
    """A short answer without citations that says the docs do not contain the answer."""
    return may_be_refusal(answer) and bool(REFUSAL_RE.search(answer))


def may_be_refusal(partial: str) -> bool:
    """False once an answer is too long, or has a citation, and so cannot turn out to be a refusal."""
    return len(partial) < REFUSAL_MAX_CHARS and not CITATION_RE.search(strip_code(partial))


def needs_rewrite(message: str) -> bool:
    return len(message.split()) <= REWRITE_MAX_WORDS or bool(REFERS_BACK_RE.search(message))


def chat_turn(
    session_id: str,
    message: str,
    retriever: retrieval.Retriever,
    sessions: Sessions,
    stats: dict,
    no_docs: Callable[[], Iterator[dict]] | None = None,
) -> Iterator[dict]:
    """Yield SSE events: {"event": "delta", "text": ...} then {"event": "done", "sources": [...], "citation_ok": ...}.

    When the index has nothing relevant, the answer is the exact NOT_FOUND sentence - unless `no_docs` is given, in
    which case its events are yielded instead (the assistant uses this to fall back to web search or general chat).
    The same happens when chunks were found but the model says they do not contain the answer.
    """
    now = time.time()
    history = sessions.history(session_id, now)
    if history and needs_rewrite(message):
        question = providers.generate(REWRITE_PROMPT, history, message, light=True)
    else:
        question = message
    try:
        chunks = retriever.search(question, gemini.embed_query)
    except providers.FAILOVER_ERRORS as e:
        # Search needs a Gemini embedding (the index was built with one). Without it, answer via the fallback
        # (web / general chat on the provider chain) when there is one; strict docs mode reports the failure.
        if no_docs is None:
            raise
        log.warning("docs search unavailable (%s); using the fallback route", e)
        stats["docs_search_error"] = type(e).__name__
        chunks = []
    stats["chunks_retrieved"] = len(chunks)

    if not chunks and no_docs is not None:
        yield from no_docs()
        return
    if not chunks:
        answer, citation_ok = NOT_FOUND, True
        yield {"event": "delta", "text": answer}
    else:
        usage: dict = {}
        prompt = f"CONTEXT:\n{build_context(chunks)}\n\nQUESTION: {message}"
        parts: list[str] = []
        # With a fallback, the start of the answer is held back until it cannot be a refusal any more, so the user
        # does not see "I couldn't find this" followed by a different answer.
        held = no_docs is not None
        for delta in providers.stream(SYSTEM_PROMPT, history, prompt, usage):
            parts.append(delta)
            if not held:
                yield {"event": "delta", "text": delta}
            elif not may_be_refusal(text := "".join(parts)):
                held = False
                yield {"event": "delta", "text": text}
        answer = "".join(parts)
        refused = is_refusal(answer)
        if held and no_docs is not None:
            if refused or not answer.strip():
                stats["docs_refused"] = True
                yield from no_docs()
                return
            yield {"event": "delta", "text": answer}
        citation_ok = True if refused else check_citations(answer, len(chunks))
        if refused:
            chunks = []  # a refusal has no sources to list
        stats.update(usage)

    sessions.add(session_id, "user", message, now)
    sessions.add(session_id, "model", answer, now)
    stats["citation_ok"] = citation_ok
    sources = [{"n": n, "title": c["title"], "url": c["url"]} for n, c in enumerate(chunks, 1)]
    yield {"event": "done", "sources": sources, "citation_ok": citation_ok}
