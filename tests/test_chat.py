import json

import pytest
from fastapi.testclient import TestClient

from devops_copilot import app as app_module
from devops_copilot import chat, gemini, providers

CHUNKS = [
    {"id": "c1", "score": 1.0, "text": "Set timeout-minutes to limit a job.", "source": "github_actions",
     "title": "Workflow syntax", "heading": "timeout-minutes", "url": "https://docs.github.com/x"},
    {"id": "c2", "score": 0.9, "text": "Use services for containers.", "source": "github_actions",
     "title": "Service containers", "heading": "About", "url": "https://docs.github.com/y"},
]  # fmt: skip


class FakeRetriever:
    def __init__(self, chunks):
        self.chunks, self.queries = chunks, []

    def search(self, query, embed):
        self.queries.append(query)
        embed(query)
        return self.chunks


class FakeGemini:
    """Records calls to the three gemini functions and returns canned output."""

    def __init__(self, monkeypatch, answer="Use timeout-minutes. [1]", rewrite="standalone?"):
        self.calls = []
        self.answer, self.rewrite = answer, rewrite
        monkeypatch.setattr(gemini, "embed_query", lambda text: self.calls.append(("embed", text)) or [1.0])
        monkeypatch.setattr(providers, "generate", self._generate)
        monkeypatch.setattr(providers, "stream", self._stream)

    def _generate(self, system, history, message, light=False):
        self.calls.append(("generate", system, history, message))
        return self.rewrite

    def _stream(self, system, history, message, usage):
        self.calls.append(("stream", system, history, message))
        usage.update({"prompt_tokens": 10, "output_tokens": 5})
        yield from (self.answer[:5], self.answer[5:])

    def names(self):
        return [c[0] for c in self.calls]


def run_turn(retriever, message="how long can a job run?", session="s1", sessions=None):
    sessions = sessions or chat.Sessions()
    stats = {}
    events = list(chat.chat_turn(session, message, retriever, sessions, stats))
    return events, stats, sessions


def test_not_found_path_does_not_call_answer_llm(monkeypatch):
    fake = FakeGemini(monkeypatch)
    events, stats, _ = run_turn(FakeRetriever([]))
    assert fake.names() == ["embed"]
    assert events == [
        {"event": "delta", "text": chat.NOT_FOUND},
        {"event": "done", "sources": [], "citation_ok": True},
    ]
    assert stats == {"chunks_retrieved": 0, "citation_ok": True}


def test_answer_streams_with_context_and_sources(monkeypatch):
    fake = FakeGemini(monkeypatch)
    events, stats, _ = run_turn(FakeRetriever(CHUNKS))
    assert fake.names() == ["embed", "stream"]
    _, system, history, prompt = fake.calls[1]
    assert system == chat.SYSTEM_PROMPT and history == []
    assert "[1] Workflow syntax — timeout-minutes (https://docs.github.com/x)" in prompt
    assert prompt.endswith("QUESTION: how long can a job run?")
    assert "".join(e["text"] for e in events[:-1]) == "Use timeout-minutes. [1]"
    assert events[-1] == {
        "event": "done",
        "sources": [{"n": 1, "title": "Workflow syntax", "url": "https://docs.github.com/x"},
                    {"n": 2, "title": "Service containers", "url": "https://docs.github.com/y"}],
        "citation_ok": True,
    }  # fmt: skip
    assert stats == {"chunks_retrieved": 2, "citation_ok": True, "prompt_tokens": 10, "output_tokens": 5}


def test_rewrite_only_when_history_exists(monkeypatch):
    fake = FakeGemini(monkeypatch)
    retriever = FakeRetriever(CHUNKS)
    _, _, sessions = run_turn(retriever, "first question")
    assert "generate" not in fake.names()
    assert retriever.queries == ["first question"]

    run_turn(retriever, "and the max?", sessions=sessions)
    assert fake.names().count("generate") == 1
    _, system, history, message = next(c for c in fake.calls if c[0] == "generate")
    assert system == chat.REWRITE_PROMPT and message == "and the max?"
    assert [h["role"] for h in history] == ["user", "model"]
    assert retriever.queries[-1] == "standalone?"  # retrieval uses the rewritten question


@pytest.mark.parametrize(
    ("answer", "ok"),
    [
        ("Valid [1] and [2].", True),
        ("Bad number [3].", False),
        ("No citations at all.", False),
        ("[0] zero", False),
        ("Grouped [1, 2].", True),
        ("Grouped with a bad number [1, 3].", False),
        ("Use a matrix [1].\n```yaml\nversion: [10, 12, 14]\n```", True),  # a YAML list is not a citation
        ("Set `node: [20, 22]` in the matrix [2].", True),
        ("```yaml\nversion: [1]\n```\nNo citation in the prose.", False),
        ("```sh\ndocker build .\n``` [2]", True),  # models put a citation right after the closing fence
    ],
)
def test_check_citations(answer, ok):
    assert chat.check_citations(answer, 2) is ok


def test_invalid_citation_is_flagged_in_done_event(monkeypatch):
    FakeGemini(monkeypatch, answer="See [9].")
    events, stats, _ = run_turn(FakeRetriever(CHUNKS))
    assert events[-1]["citation_ok"] is False and stats["citation_ok"] is False


def test_sessions_keep_last_6_and_expire_after_30_min():
    s = chat.Sessions()
    for i in range(8):
        s.add("a", "user", f"m{i}", now=1000)
    assert [m["text"] for m in s.history("a", now=1000)] == ["m2", "m3", "m4", "m5", "m6", "m7"]
    assert s.history("a", now=1000 + 30 * 60) != []
    assert s.history("a", now=1000 + 30 * 60 + 1) == []
    assert s.history("other", now=1000) == []


def test_history_is_separate_per_session(monkeypatch):
    fake = FakeGemini(monkeypatch)
    _, _, sessions = run_turn(FakeRetriever(CHUNKS), session="a")
    run_turn(FakeRetriever(CHUNKS), session="b", sessions=sessions)
    assert "generate" not in fake.names()


@pytest.fixture
def client(monkeypatch):
    monkeypatch.setattr(app_module.retrieval, "Retriever", lambda *a: FakeRetriever(CHUNKS))
    with TestClient(app_module.app) as c:
        yield c


def parse_sse(body: str) -> list[dict]:
    events = []
    for block in body.strip().split("\n\n"):
        lines = dict(line.split(": ", 1) for line in block.split("\n"))
        events.append({"event": lines["event"], **json.loads(lines["data"])})
    return events


def test_post_chat_streams_sse(client, monkeypatch):
    FakeGemini(monkeypatch)
    r = client.post("/chat", json={"session_id": "s", "message": "q", "mode": "docs"})
    assert r.status_code == 200 and r.headers["content-type"].startswith("text/event-stream")
    events = parse_sse(r.text)
    assert [e["event"] for e in events] == ["delta", "delta", "done"]
    assert events[-1]["citation_ok"] is True and len(events[-1]["sources"]) == 2


def test_post_chat_rejects_blank_message(client):
    assert client.post("/chat", json={"session_id": "s", "message": "   "}).status_code == 422
    assert client.post("/chat", json={"session_id": "", "message": "q"}).status_code == 422
    assert client.post("/chat", json={"message": "q"}).status_code == 422


def test_post_chat_accepts_long_and_special_messages(client, monkeypatch):
    FakeGemini(monkeypatch)
    msg = 'what about ${{ secrets.X }} and `"quotes"` and 日本語? ' * 200
    r = client.post("/chat", json={"session_id": "s", "message": msg})
    assert r.status_code == 200 and parse_sse(r.text)[-1]["event"] == "done"


def test_health(client):
    assert client.get("/health").json() == {"status": "ok"}


def test_index_serves_frontend(client):
    r = client.get("/")
    assert r.status_code == 200 and "<title>DevOps Copilot</title>" in r.text


def test_model_refusal_is_not_flagged_and_lists_no_sources(monkeypatch):
    FakeGemini(monkeypatch, answer="I couldn't find this in the documentation I have.")
    events, stats, _ = run_turn(FakeRetriever(CHUNKS))
    assert events[-1]["citation_ok"] is True
    assert events[-1]["sources"] == []
    assert stats["citation_ok"] is True


@pytest.mark.parametrize(
    ("answer", "expected"),
    [
        ("I couldn't find the answer to that in the documentation.", True),
        ("I could not find this in the documentation I have.", True),
        ("Use timeout-minutes [1]. I couldn't find the default.", False),  # cites a source: not a refusal
        ("Use timeout-minutes.", False),
        ("The provided documentation does not contain the answer.", True),  # seen from Groq on 2026-12-08
        ("The docs don't cover that.", True),
        ("Use cache: pip [1]. It does not include poetry.", False),
        ("x" * 400 + " couldn't find it", False),  # long answers are never treated as refusals
    ],
)
def test_is_refusal(answer, expected):
    assert chat.is_refusal(answer) is expected


@pytest.mark.parametrize(
    ("message", "rewrite"),
    [
        ("and the max?", True),  # short follow-up
        ("can I use it in a reusable workflow as well please?", True),  # points back with "it"
        ("how do I cache npm dependencies in a GitHub Actions workflow?", False),  # self-contained
    ],
)
def test_rewrite_is_skipped_for_self_contained_questions(monkeypatch, message, rewrite):
    fake = FakeGemini(monkeypatch)
    retriever = FakeRetriever(CHUNKS)
    _, _, sessions = run_turn(retriever, "first question")
    run_turn(retriever, message, sessions=sessions)
    assert ("generate" in fake.names()) is rewrite
    assert retriever.queries[-1] == ("standalone?" if rewrite else message)


def test_rewrite_asks_for_the_light_model(monkeypatch):
    seen = {}
    FakeGemini(monkeypatch)
    monkeypatch.setattr(providers, "generate", lambda s, h, m, light=False: seen.setdefault("light", light) and "q")
    retriever = FakeRetriever(CHUNKS)
    _, _, sessions = run_turn(retriever, "first question")
    run_turn(retriever, "and the max?", sessions=sessions)
    assert seen == {"light": True}


class PiecewiseGemini(FakeGemini):
    """Streams the answer in small pieces, like a real model."""

    def _stream(self, system, history, message, usage):
        for i in range(0, len(self.answer), 7):
            yield self.answer[i : i + 7]


@pytest.mark.parametrize(
    "refusal", [chat.NOT_FOUND, "The documentation does not mention this.", "I could not find that in the docs.", ""]
)
def test_model_refusal_uses_the_fallback_without_showing_the_refusal(monkeypatch, refusal):
    PiecewiseGemini(monkeypatch, answer=refusal)
    fallback = [{"event": "delta", "text": "From the web."}, {"event": "done", "sources": [], "citation_ok": True}]
    stats = {}
    events = list(chat.chat_turn("s", "q?", FakeRetriever(CHUNKS), chat.Sessions(), stats, lambda: iter(fallback)))
    assert events == fallback and stats["docs_refused"] is True


@pytest.mark.parametrize("answer", ["Use timeout-minutes. [1] More text follows here.", "word " * 100, "Short answer."])
def test_real_answers_are_streamed_completely_when_a_fallback_exists(monkeypatch, answer):
    PiecewiseGemini(monkeypatch, answer=answer)
    events = list(chat.chat_turn("s", "q?", FakeRetriever(CHUNKS), chat.Sessions(), {}, lambda: iter(())))
    assert "".join(e["text"] for e in events[:-1]) == answer and events[-1]["event"] == "done"


def test_strict_docs_mode_still_shows_the_refusal(monkeypatch):
    PiecewiseGemini(monkeypatch, answer=chat.NOT_FOUND)
    events, _, _ = run_turn(FakeRetriever(CHUNKS))
    assert "".join(e["text"] for e in events[:-1]) == chat.NOT_FOUND
