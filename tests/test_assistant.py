import base64
import json

import pytest
from fastapi.testclient import TestClient
from test_files import make_docx, make_pdf

from devops_copilot import app as app_module
from devops_copilot import assistant, chat, files, gemini, providers, store

CHUNKS = [
    {
        "id": "a",
        "score": 0.1,
        "title": "Workflow syntax",
        "heading": "timeout",
        "url": "https://docs.example/a",
        "text": "t1",
    }
]


class FakeRetriever:
    def __init__(self, chunks):
        self.chunks = chunks

    def search(self, query, embed):
        return list(self.chunks)


class FakeGemini:
    """Replaces the Gemini boundary; records every call."""

    def __init__(self, monkeypatch, answer="Answer text.", web_error=None):
        self.calls = []
        self.answer = answer
        self.web_error = web_error
        monkeypatch.setattr(gemini, "embed_query", lambda text: [1.0])
        monkeypatch.setattr(providers, "generate", lambda system, history, message, light=False: "standalone question?")
        monkeypatch.setattr(providers, "stream", self._stream)
        monkeypatch.setattr(gemini, "generate_grounded", self._grounded)

    def _stream(self, system, history, message, usage):
        self.calls.append({"kind": "stream", "system": system, "history": history, "message": message})
        usage.update(prompt_tokens=3, output_tokens=2)
        yield self.answer[:5]
        yield self.answer[5:]

    def _grounded(self, system, history, message):
        self.calls.append({"kind": "grounded", "system": system, "history": history, "message": message})
        if self.web_error:
            raise self.web_error
        from test_web import grounded_response

        text = "Web says so."
        return grounded_response(text, [("https://news.example/x", "News")], [(len(text), [0])])


@pytest.fixture
def db(tmp_path):
    return store.ConversationStore(tmp_path / "a.db").scoped("me")


def turn(db, message, *, chunks=(), mode="auto", file_ids=(), cid="c1"):
    stats: dict = {}
    events = list(
        assistant.run_turn(
            conversation_id=cid,
            message=message,
            mode=mode,
            file_ids=list(file_ids),
            retriever=FakeRetriever(chunks),
            store=db,
            stats=stats,
        )
    )
    return events, stats


def text_of(events):
    return "".join(e["text"] for e in events if e["event"] == "delta")


def test_general_chat_streams_and_is_persisted(monkeypatch, db):
    fake = FakeGemini(monkeypatch, answer="Hello there!")
    events, stats = turn(db, "hello")
    assert text_of(events) == "Hello there!"
    done = events[-1]
    assert done["route"] == "general" and done["sources"] == [] and done["citation_ok"] is True
    assert fake.calls[0]["system"] == assistant.GENERAL_PROMPT
    saved = db.get_conversation("c1")
    assert [m["text"] for m in saved["messages"]] == ["hello", "Hello there!"]
    assert saved["messages"][1]["meta"]["route"] == "general"
    assert stats["route"] == "general"


def test_history_from_previous_turns_reaches_the_model(monkeypatch, db):
    fake = FakeGemini(monkeypatch)
    turn(db, "hello")
    turn(db, "hi again")
    assert fake.calls[1]["history"] == [{"role": "user", "text": "hello"}, {"role": "model", "text": "Answer text."}]


def test_docs_route_answers_with_sources(monkeypatch, db):
    FakeGemini(monkeypatch, answer="Use timeout-minutes [1].")
    events, _ = turn(db, "How do I set timeout-minutes in GitHub Actions?", chunks=CHUNKS)
    done = events[-1]
    assert done["route"] == "docs" and done["citation_ok"] is True
    assert [s["url"] for s in done["sources"]] == ["https://docs.example/a"]
    assert db.get_conversation("c1")["messages"][1]["meta"]["sources"][0]["title"] == "Workflow syntax"


def test_docs_miss_on_devops_topic_falls_back_to_web_with_notice(monkeypatch, db):
    fake = FakeGemini(monkeypatch)
    events, _ = turn(db, "How do I configure a Kubernetes HPA?")
    done = events[-1]
    assert done["route"] == "web" and done["notice"] == assistant.DOCS_MISS_NOTICE
    assert text_of(events) == "Web says so. [1]"
    assert done["sources"][0]["url"] == "https://news.example/x" and done["grounded"] is True
    assert [c["kind"] for c in fake.calls] == ["grounded"]


def test_web_failure_during_fallback_answers_generally(monkeypatch, db):
    FakeGemini(monkeypatch, answer="From memory.", web_error=RuntimeError("search down"))
    events, _ = turn(db, "How do I configure a Kubernetes HPA?")
    done = events[-1]
    assert done["route"] == "general" and done["notice"] == assistant.WEB_DOWN_NOTICE
    assert text_of(events) == "From memory."


def test_docs_miss_without_devops_topic_falls_back_to_general_silently(monkeypatch, db):
    FakeGemini(monkeypatch, answer="Plants convert light.")
    events, _ = turn(db, "Explain photosynthesis")
    assert events[-1]["route"] == "general" and "notice" not in events[-1]


def test_forced_docs_mode_keeps_the_strict_refusal(monkeypatch, db):
    fake = FakeGemini(monkeypatch)
    events, _ = turn(db, "What is the capital of France?", mode="docs")
    assert text_of(events) == chat.NOT_FOUND and events[-1]["route"] == "docs"
    assert fake.calls == []  # no LLM call for a refusal


def test_forced_web_mode_surfaces_errors_instead_of_hiding_them(monkeypatch, db):
    FakeGemini(monkeypatch, web_error=RuntimeError("search down"))
    with pytest.raises(RuntimeError, match="search down"):
        turn(db, "anything", mode="web")
    assert db.get_conversation("c1") is None  # nothing is saved for a failed turn


def test_code_route_uses_the_programming_prompt(monkeypatch, db):
    fake = FakeGemini(monkeypatch)
    events, _ = turn(db, "Why do I get TypeError: 'NoneType' object is not subscriptable?")
    assert events[-1]["route"] == "code" and fake.calls[0]["system"] == assistant.CODE_PROMPT


def test_attached_files_reach_the_model_but_not_the_saved_message(monkeypatch, db):
    fake = FakeGemini(monkeypatch)
    fid = db.add_file("c1", files.extract("notes.txt", b"The launch date is 14 March."), 1.0)
    events, stats = turn(db, "When is the launch?", file_ids=[fid])
    call = fake.calls[0]
    assert call["system"] == assistant.FILES_PROMPT
    assert '<attachment name="notes.txt"' in call["message"] and "14 March" in call["message"]
    assert events[-1]["route"] == "files" and stats["files"] == 1
    saved = db.get_conversation("c1")["messages"]
    assert saved[0]["text"] == "When is the launch?"  # the file text is not duplicated into history
    assert saved[0]["meta"]["files"][0]["name"] == "notes.txt"


def test_files_from_another_conversation_are_ignored(monkeypatch, db):
    fake = FakeGemini(monkeypatch)
    foreign = db.add_file("other", files.extract("secret.txt", b"top secret"), 1.0)
    events, _ = turn(db, "hello", file_ids=[foreign])
    assert events[-1]["route"] == "general" and "top secret" not in fake.calls[0]["message"]


def test_docs_mode_ignores_attachments_with_a_notice(monkeypatch, db):
    FakeGemini(monkeypatch, answer="Use timeout-minutes [1].")
    fid = db.add_file("c1", files.extract("a.txt", b"x"), 1.0)
    events, _ = turn(db, "docker prune", chunks=CHUNKS, mode="docs", file_ids=[fid])
    assert events[-1]["notice"] == "Attachments are not used in docs mode."


def test_empty_model_output_gets_a_message(monkeypatch, db):
    monkeypatch.setattr(providers, "stream", lambda *a: iter(()))
    events, _ = turn(db, "hello")
    assert text_of(events) == assistant.EMPTY_ANSWER


# ---------------- HTTP layer ----------------


@pytest.fixture
def client(monkeypatch):
    monkeypatch.setattr(app_module.retrieval, "Retriever", lambda *a: FakeRetriever(CHUNKS))
    with TestClient(app_module.app) as c:
        yield c


def upload(client, name, data, session="s1"):
    body = {"session_id": session, "filename": name, "content_b64": base64.b64encode(data).decode()}
    return client.post("/upload", json=body)


def sse_events(text):
    out = []
    for block in text.strip().split("\n\n"):
        event = block.split("\n")[0].removeprefix("event: ")
        out.append({"event": event, **json.loads(block.split("data: ", 1)[1])})
    return out


def test_upload_pdf_docx_and_code_then_chat_about_them(client, monkeypatch):
    fake = FakeGemini(monkeypatch, answer="It says 99.95.")
    pdf = upload(client, "report.pdf", make_pdf(["Uptime was 99.95 percent"]))
    docx = upload(client, "spec.docx", make_docx(["Design notes"]))
    code = upload(client, "main.py", b"print('hi')\n")
    assert [r.status_code for r in (pdf, docx, code)] == [200, 200, 200]
    assert pdf.json()["kind"] == "pdf" and docx.json()["kind"] == "docx" and code.json()["kind"] == "code"
    ids = [r.json()["file_id"] for r in (pdf, docx, code)]

    r = client.post("/chat", json={"session_id": "s1", "message": "What was the uptime?", "file_ids": ids})
    assert r.status_code == 200
    events = sse_events(r.text)
    assert events[-1]["route"] == "files" and "".join(e.get("text", "") for e in events) == "It says 99.95."
    prompt = fake.calls[0]["message"]
    assert "99.95 percent" in prompt and "Design notes" in prompt and "print('hi')" in prompt

    saved = client.get("/conversations/s1").json()
    assert saved["title"] == "What was the uptime?" and len(saved["files"]) == 3
    assert saved["messages"][1]["meta"]["route"] == "files"


@pytest.mark.parametrize(
    ("name", "data", "status", "fragment"),
    [
        ("photo.png", b"\x89PNG", 400, "Unsupported file type"),
        ("fake.pdf", b"nope", 400, "not a PDF"),
        ("empty.txt", b"", 422, None),  # empty content fails request validation (min_length on base64)
    ],
)
def test_upload_rejects_bad_files(client, name, data, status, fragment):
    r = upload(client, name, data)
    assert r.status_code == status
    if fragment:
        assert fragment in r.json()["detail"]


def test_upload_rejects_invalid_base64_and_enforces_conversation_cap(client, monkeypatch):
    bad = client.post("/upload", json={"session_id": "s", "filename": "a.txt", "content_b64": "***not base64***"})
    assert bad.status_code == 400 and "base64" in bad.json()["detail"]
    monkeypatch.setattr(app_module, "MAX_FILES_PER_CONVERSATION", 2)
    assert [upload(client, f"{i}.txt", b"x", "cap").status_code for i in range(3)] == [200, 200, 400]


def test_conversation_endpoints(client, monkeypatch):
    FakeGemini(monkeypatch)
    client.post("/chat", json={"session_id": "keep", "message": "hello"})
    listing = client.get("/conversations").json()["conversations"]
    assert [c["id"] for c in listing] == ["keep"] and listing[0]["title"] == "hello"
    assert client.get("/conversations/keep").json()["messages"][0]["text"] == "hello"
    assert client.delete("/conversations/keep").json() == {"deleted": "keep"}
    assert client.get("/conversations/keep").status_code == 404
    assert client.delete("/conversations/keep").status_code == 404


@pytest.mark.parametrize("bad_id", ["a b", "x" * 65, "a.b", "%24%7Bjndi%7D"])
def test_session_and_path_ids_are_validated(client, bad_id):
    assert client.post("/chat", json={"session_id": bad_id, "message": "hi"}).status_code == 422
    assert client.get(f"/conversations/{bad_id}").status_code == 422


def test_chat_request_validation(client):
    assert client.post("/chat", json={"session_id": "s", "message": "hi", "mode": "telepathy"}).status_code == 422
    assert client.post("/chat", json={"session_id": "s", "message": "x" * 20_001}).status_code == 422
    too_many = {"session_id": "s", "message": "hi", "file_ids": ["a", "b", "c", "d"]}
    assert client.post("/chat", json=too_many).status_code == 422


def test_oversized_bodies_are_rejected_before_parsing(client):
    r = client.post(
        "/chat", content=b"x" * (app_module.MAX_BODY_BYTES + 1), headers={"content-type": "application/json"}
    )
    assert r.status_code == 413


def test_security_headers_on_every_response(client):
    for response in (client.get("/health"), client.get("/")):
        assert response.headers["x-content-type-options"] == "nosniff"
        assert response.headers["x-frame-options"] == "DENY"
        assert "frame-ancestors 'none'" in response.headers["content-security-policy"]


def test_workflow_analysis_is_still_routed_and_saved(client, monkeypatch):
    FakeGemini(monkeypatch)
    workflow = "on: push\njobs:\n  build:\n    runs-on: ubuntu-latest\n    steps:\n      - run: echo hi\n"
    r = client.post(
        "/chat", json={"session_id": "wf", "message": "Analyze this workflow:\n```yaml\n" + workflow + "```"}
    )
    events = sse_events(r.text)
    assert events[-1]["route"] == "workflow" and "analysis" in events[-1]
    saved = client.get("/conversations/wf").json()
    assert saved["title"] == "Workflow analysis" and "analysis" in saved["messages"][1]["meta"]


def test_gemini_quota_error_is_reported_in_plain_words(monkeypatch):
    from google.genai import errors

    err = errors.APIError(429, {"error": {"message": "quota"}})
    assert "quota" in app_module.describe_failure(err).lower()
    assert "GEMINI_API_KEY" in app_module.describe_failure(errors.APIError(403, {"error": {"message": "x"}}))
    assert "temporarily unavailable" in app_module.describe_failure(errors.APIError(503, {"error": {"message": "x"}}))
