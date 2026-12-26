import json
import logging
import sqlite3

import pytest
from fastapi.testclient import TestClient
from test_chat import CHUNKS, FakeGemini, FakeRetriever

from devops_copilot import app as app_module
from devops_copilot import config


@pytest.fixture
def client(monkeypatch):
    monkeypatch.setattr(app_module.retrieval, "Retriever", lambda *a: FakeRetriever(CHUNKS))
    with TestClient(app_module.app) as c:
        yield c


def test_rate_limiter_sliding_window():
    rl = app_module.RateLimiter()
    assert all(rl.allow("1.1.1.1", now=100 + i) for i in range(config.RATE_LIMIT_PER_MINUTE))
    assert rl.allow("1.1.1.1", now=130) is False
    assert rl.allow("2.2.2.2", now=130) is True  # other IPs are independent
    assert rl.allow("1.1.1.1", now=160) is True  # the first hit (t=100) has left the window


def test_rate_limit_returns_clear_429(client, monkeypatch):
    FakeGemini(monkeypatch)
    for _ in range(config.RATE_LIMIT_PER_MINUTE):
        assert client.post("/chat", json={"session_id": "s", "message": "q"}).status_code == 200
    r = client.post("/chat", json={"session_id": "s", "message": "q"})
    assert r.status_code == 429
    assert r.json()["detail"] == (
        f"Rate limit exceeded: at most {config.RATE_LIMIT_PER_MINUTE} requests per minute per IP. Try again shortly."
    )
    assert client.get("/health").status_code == 200  # not rate limited


def test_json_log_line_per_request(client, monkeypatch, caplog):
    FakeGemini(monkeypatch)
    records = []
    handler = logging.Handler()
    handler.emit = records.append
    app_module.log.addHandler(handler)
    try:
        client.post("/chat", json={"session_id": "s", "message": "secret question text"})
        client.post("/analyze", json={"yaml_text": "on: push\njobs:\n  a:\n    runs-on: [x\n"})
    finally:
        app_module.log.removeHandler(handler)

    lines = [json.loads(app_module.JsonFormatter().format(r)) for r in records]
    assert lines[0]["route"] == "/chat" and lines[0]["status"] == 200
    assert lines[0]["chunks_retrieved"] == 2 and lines[0]["citation_ok"] is True
    assert lines[0]["prompt_tokens"] == 10 and lines[0]["output_tokens"] == 5
    assert isinstance(lines[0]["latency_ms"], int) and "ts" in lines[0]
    assert lines[1] == {**lines[1], "route": "/analyze", "status": 400}
    assert "secret question text" not in json.dumps(lines)


def test_sse_stream_failure_returns_actionable_error_and_logs_502():
    def broken_events():
        raise RuntimeError("private provider details")
        yield  # make this a generator

    response = list(app_module.sse(broken_events(), "/chat", 1.0, {}))
    assert len(response) == 1
    assert "event: error" in response[0]
    assert "GEMINI_API_KEY" in response[0]
    assert "private provider details" not in response[0]


def test_analyze_gemini_failure_returns_502_not_500(client, monkeypatch):
    def boom(*a, **k):
        raise RuntimeError("private provider details")

    monkeypatch.setattr(app_module.analyze, "explain", boom)
    r = client.post(
        "/analyze",
        json={"yaml_text": "on: push\njobs:\n  a:\n    runs-on: ubuntu-latest\n    steps:\n      - run: echo hi\n"},
    )
    assert r.status_code == 502
    assert "private provider details" not in r.text


def test_index_is_revalidated_and_persists_new_conversation_id(client):
    r = client.get("/")
    assert r.status_code == 200
    assert r.headers["cache-control"] == "no-cache"
    # a brand-new chat id must be saved immediately so a reload reopens the same conversation
    assert 'localStorage.setItem("dc_conversation", conversationId);' in r.text


@pytest.mark.parametrize("lib", ["httpx", "httpx2"])
def test_describe_failure_explains_timeouts_and_network_errors(lib):
    import importlib

    from devops_copilot import app

    mod = importlib.import_module(lib)
    assert "did not respond in time" in app.describe_failure(mod.ReadTimeout("t"))
    assert "network error" in app.describe_failure(mod.ConnectError("c"))


@pytest.mark.parametrize(
    ("index", "status"),
    [
        ({"state": "ready", "chunks": 5, "expected": 5}, "ready"),
        ({"state": "partial", "chunks": 3, "expected": 5}, "degraded"),
        ({"state": "missing", "chunks": 0, "expected": 0}, "degraded"),
    ],
)
def test_ready_reports_the_docs_index(client, monkeypatch, index, status):
    monkeypatch.setattr(FakeRetriever, "status", lambda self: index, raising=False)
    r = client.get("/ready")
    assert r.status_code == 200
    assert r.json() == {"status": status, "database": "ok", "docs_index": index}


def test_ready_is_503_when_the_database_is_broken(client, monkeypatch):
    def broken():
        raise sqlite3.OperationalError("disk I/O error")

    monkeypatch.setattr(FakeRetriever, "status", lambda self: {"state": "ready"}, raising=False)
    monkeypatch.setattr(app_module.app.state.store, "ping", broken)
    r = client.get("/ready")
    assert r.status_code == 503 and r.json()["database"] == "error" and "disk" not in r.text


def test_page_tells_the_user_when_the_index_is_missing(client):
    page = client.get("/").text
    assert "Docs index not built" in page and 'fetch("/ready")' in page


def test_retention_while_running(monkeypatch):
    import time
    from threading import Event

    from devops_copilot import files

    monkeypatch.setattr(app_module.retrieval, "Retriever", lambda *a: FakeRetriever(CHUNKS))
    monkeypatch.setattr(app_module, "PURGE_INTERVAL_SECONDS", 0.05, raising=False)
    with TestClient(app_module.app) as running:
        owner = app_module.app.state.store.scoped("owner")
        owner.add_turn("recent", "q", "a", {}, time.time())
        owner.add_turn("old", "q", "a", {}, 1.0)
        owner.add_file("old", files.extract("x.txt", b"test"), 1.0)
        deadline = time.monotonic() + 3
        while owner.get_conversation("old") and time.monotonic() < deadline:
            Event().wait(0.02)
        assert owner.get_conversation("old") is None
        assert owner.count_files("old") == 0
        assert owner.get_conversation("recent")
        assert running.get("/health").status_code == 200
