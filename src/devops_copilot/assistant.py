"""The assistant pipeline: route a message, answer it, persist the exchange.

    message -> router.route -> docs (RAG, citations) | web (Google Search grounding)
                              | code | files | diagnose | general
    A docs miss falls back to web search (DevOps topics) or general chat (everything else) unless the user forced
    "docs" mode, which keeps the strict "I couldn't find this in the documentation I have." behaviour.

Every pipeline yields the same SSE events as chat.chat_turn: {"event": "delta", "text"} ... {"event": "done", ...}.
The done event also carries `route`, `route_reason` and an optional `notice`, and the finished exchange is saved
to the ConversationStore so conversations can be reopened.
"""

import logging
import re
import time
from collections.abc import Callable, Iterator
from typing import Any

from devops_copilot import analyze, chat, diagnose, prompts, providers, redact, retrieval, router, web
from devops_copilot import files as files_module
from devops_copilot import store as store_module

log = logging.getLogger("devops_copilot")

GENERAL_PROMPT = prompts.GENERAL
CODE_PROMPT = prompts.CODE
FILES_PROMPT = prompts.FILES
EMPTY_ANSWER = "The model returned an empty response. Please try again or rephrase the question."
DOCS_MISS_NOTICE = "Not found in the indexed documentation, so this answer comes from a web search."
WEB_DOWN_NOTICE = "Web search was unavailable, so this answer comes from the model's general knowledge."


def _llm_events(system: str, history: list[dict], prompt: str, stats: dict) -> Iterator[dict]:
    usage: dict = {}
    produced = False
    for delta in providers.stream(system, history, prompt, usage):
        produced = True
        yield {"event": "delta", "text": delta}
    if not produced:
        yield {"event": "delta", "text": EMPTY_ANSWER}
    stats.update(usage)
    stats["chunks_retrieved"] = 0
    yield {"event": "done", "sources": [], "citation_ok": True}


def clean_message(message: str, stats: dict) -> tuple[str, str]:
    """The message without secrets, and the notice for the user ("" when nothing was removed).

    Called before a message is routed, saved or sent anywhere."""
    message, removed = redact.redact(message, yaml=analyze.extract_yaml(message) is not None)
    count = sum(removed.values())
    if not count:
        return message, ""
    stats["redacted"] = count
    return message, redact.notice(count, "your message")


def persist_events(
    store: store_module.OwnerStore, conversation_id: str, message: str, events: Iterator[dict], state: dict
) -> Iterator[dict]:
    """Pass events through; on `done`, stamp route info on it and save the exchange."""
    parts: list[str] = []
    for event in events:
        if event["event"] == "delta":
            parts.append(event["text"])
        elif event["event"] == "done":
            event["route"] = state["route"]
            event["route_reason"] = state.get("route_reason", "")
            notices = [state.get("notice"), state.get("redaction_notice")]
            if any(notices):
                event["notice"] = " ".join(filter(None, notices))
            meta = {k: v for k, v in event.items() if k != "event"}
            meta["files"] = state.get("files", [])
            store.add_turn(conversation_id, message, "".join(parts), meta, time.time())
        yield event


def diagnose_turn(
    conversation_id: str,
    load: Callable[[], diagnose.Request],
    reason: str,
    use_llm: bool,
    retriever: retrieval.Retriever,
    store: store_module.OwnerStore,
    stats: dict,
    redaction_notice: str = "",
) -> Iterator[dict]:
    """Run the failure doctor and save the exchange. Only redacted text reaches the database."""
    stats["route"] = "diagnose"
    request = load()
    events = diagnose.events(diagnose.diagnose(request, retriever, use_llm, stats))
    state = {"route": "diagnose", "route_reason": reason, "redaction_notice": redaction_notice}
    yield from persist_events(store, conversation_id, diagnose.saved_message(request), events, state)


def product_help(message: str) -> str:
    query = " ".join(message.lower().strip(" ?!.").split())
    english = re.fullmatch(
        r"(?:is (?:my )?github connected|(?:connect|disconnect) github|github (?:login|status|repos?|repositories)"
        r"|(?:show|list) (?:my )?github (?:repos|repositories)|diagnose (?:my |the )?latest failed (?:github )?run"
        r"|can you automate (?:my )?github|what can you do(?: for me)?|how can you help(?: me)?"
        r"|can you (?:see|access|browse|connect to) my github(?: account)?|can i (?:login|log in) with github)",
        query,
    )
    if english:
        return (
            "In **Diagnose failure**, paste a failed **GitHub Actions** run URL or log. I can show the failing step, numbered evidence, a suggested fix and changes since a successful run. I can also review workflow YAML. "
            "Check the GitHub status below. Choose a repository to diagnose its latest failed run once, read-only. If the logs are inconclusive, I’ll say so. I cannot browse your entire account or push changes. Never paste a password or token here."
        )
    if re.fullmatch(
        r"(?:(?:ye |ab )?batao )?(?:(?:tum|aap|tu) )?"
        r"(?:(?:mera )?github (?:connect(?:ed)? hai(?: kya)?|connect karo|(?:ka )?latest failed run diagnose karo"
        r"|login k(?:a)?r (?:du|dun|doon) to(?:h)? (?:usko )?automate k(?:a)?r sakte ho)"
        r"|(?:mere liye )?kya (?:kya )?k(?:a)?r sakt[aeiy]+ (?:ho|hai|hain)"
        r"|(?:mere|mera|meri) github(?: account)?(?: ko)? (?:dekh|access kar) sakte ho"
        r"|(?:mai[n]? )?ag(?:a)?r login k(?:a)?r (?:du|dun|doon) to(?:h)?(?: tum)? (?:kroge|karoge))",
        query,
    ):
        return (
            "**Diagnose failure** mein failed **GitHub Actions** run URL ya log do. Main failing step, exact log lines, possible fix aur pichhle successful run se changes dikha sakta hoon. Workflow YAML bhi check kar sakta hoon. "
            "Neeche GitHub status dekho. Repo chunte hi uska latest failed run ek baar read-only mode mein check hoga. Evidence kam ho toh main wajah guess nahi karunga. Poora account browse ya code push nahi kar sakta. Chat mein password ya token mat bhejna."
        )
    return ""


def run_turn(
    *,
    conversation_id: str,
    message: str,
    mode: str,
    file_ids: list[str],
    retriever: retrieval.Retriever,
    store: store_module.OwnerStore,
    stats: dict,
) -> Iterator[dict]:
    message, redaction_notice = clean_message(message, stats)
    history = store.history(conversation_id)
    attached = store.get_files(conversation_id, file_ids)
    decision = router.route(message, mode, bool(attached))
    state: dict[str, Any] = {
        "route": decision.name,
        "route_reason": decision.reason,
        "redaction_notice": redaction_notice,
        "files": [{"id": f["id"], "name": f["name"], "kind": f["kind"]} for f in attached],
    }
    stats["route"] = decision.name
    if attached:
        stats["files"] = len(attached)
    # Attachments reach the model in every route except docs (which answers only from the indexed documentation).
    prompt = f"{files_module.render_for_prompt(attached)}\n\nUSER REQUEST: {message}" if attached else message

    def general() -> Iterator[dict]:
        return _llm_events(GENERAL_PROMPT, history, prompt, stats)

    def web_or_general(notice_on_miss: str | None, allow_fallback: bool) -> Iterator[dict]:
        """Web search; if it fails before answering, optionally answer from general knowledge instead."""
        state["route"] = "web"
        state["notice"] = notice_on_miss
        answer = web.search_answer(history, prompt, stats)
        try:
            first = next(answer)
        except Exception as e:
            if not allow_fallback:
                raise
            log.warning("web search failed (%s); answering without it", type(e).__name__)
            state["route"], state["notice"] = "general", WEB_DOWN_NOTICE
            yield from general()
            return
        yield first
        yield from answer

    if mode in ("auto", "general") and not attached and (help_text := product_help(message)):
        stats["route"] = state["route"] = "general"
        state["route_reason"] = "Product help"
        replies: Iterator[dict] = iter(
            [{"event": "delta", "text": help_text}, {"event": "done", "sources": [], "citation_ok": True}]
        )
        return persist_events(store, conversation_id, message, replies, state)
    if decision.name == "docs":
        if attached:
            state["notice"] = "Attachments are not used in docs mode."
        sessions = chat.Sessions()
        now = time.time()
        for item in history:
            sessions.add(conversation_id, item["role"], item["text"], now)
        no_docs: Callable[[], Iterator[dict]] | None = None
        if decision.fallback == "web":
            no_docs = lambda: web_or_general(DOCS_MISS_NOTICE, allow_fallback=True)
        elif decision.fallback == "general":
            no_docs = lambda: state.update(route="general") or general()
        events = chat.chat_turn(conversation_id, message, retriever, sessions, stats, no_docs)
    elif decision.name == "web":
        events = web_or_general(None, allow_fallback=(mode == "auto"))
    elif decision.name == "code":
        events = _llm_events(CODE_PROMPT, history, prompt, stats)
    elif decision.name == "diagnose":
        return diagnose_turn(
            conversation_id,
            lambda: diagnose.from_message(message),
            decision.reason,
            True,
            retriever,
            store,
            stats,
            redaction_notice,
        )
    elif decision.name == "files":
        events = _llm_events(FILES_PROMPT, history, prompt, stats)
    else:
        events = general()
    return persist_events(store, conversation_id, message, events, state)
