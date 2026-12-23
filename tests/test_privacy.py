"""Conversations belong to an anonymous owner cookie: two browsers must never see each other's data."""

import base64
import sqlite3

import pytest
from fastapi.testclient import TestClient
from test_chat import CHUNKS, FakeGemini, FakeRetriever

from devops_copilot import app as app_module
from devops_copilot import config, store


@pytest.fixture
def two_clients(monkeypatch):
    FakeGemini(monkeypatch)
    monkeypatch.setattr(app_module.retrieval, "Retriever", lambda *a: FakeRetriever(CHUNKS))
    with TestClient(app_module.app) as alice, TestClient(app_module.app) as bob:
        alice.get("/")
        bob.get("/")
        yield alice, bob


def say(client, cid, message="hello", **extra):
    return client.post("/chat", json={"session_id": cid, "message": message, **extra})


def upload(client, cid, text=b"top secret"):
    body = {"session_id": cid, "filename": "a.txt", "content_b64": base64.b64encode(text).decode()}
    return client.post("/upload", json=body)


def test_another_client_cannot_list_read_or_delete(two_clients):
    alice, bob = two_clients
    assert say(alice, "a1", "alice private question").status_code == 200
    assert [c["id"] for c in alice.get("/conversations").json()["conversations"]] == ["a1"]
    assert bob.get("/conversations").json() == {"conversations": []}
    assert bob.get("/conversations/a1").status_code == 404
    assert bob.delete("/conversations/a1").status_code == 404
    assert alice.get("/conversations/a1").status_code == 200  # bob's delete changed nothing


def test_another_client_cannot_append_or_upload(two_clients):
    alice, bob = two_clients
    say(alice, "a1")
    assert say(bob, "a1", "intruder").status_code == 404
    workflow = "on: push\njobs:\n  a:\n    runs-on: ubuntu-latest\n    steps:\n      - run: echo hi\n"
    assert say(bob, "a1", workflow).status_code == 404
    assert upload(bob, "a1").status_code == 404
    saved = alice.get("/conversations/a1").json()
    assert len(saved["messages"]) == 2 and saved["files"] == []


def test_another_clients_file_id_is_ignored(two_clients, monkeypatch):
    alice, bob = two_clients
    file_id = upload(alice, "a1").json()["file_id"]
    fake = FakeGemini(monkeypatch)
    assert say(bob, "b1", "hello", file_ids=[file_id]).status_code == 200
    assert "top secret" not in str(fake.calls)


@pytest.mark.usefixtures("two_clients")
def test_owner_cookie_attributes_and_reuse():
    with TestClient(app_module.app) as fresh:
        header = fresh.get("/").headers["set-cookie"].lower()
        assert "httponly" in header and "samesite=lax" in header and "secure" not in header
        assert "set-cookie" not in fresh.get("/conversations").headers  # a valid cookie is kept
        assert "set-cookie" not in fresh.get("/health").headers
    with TestClient(app_module.app, base_url="https://testserver") as secure:
        assert "secure" in secure.get("/").headers["set-cookie"].lower()
        assert "set-cookie" in secure.get("/", headers={"cookie": "dc_owner=short"}).headers  # malformed: replaced


def test_the_raw_cookie_is_not_stored(two_clients):
    alice, _ = two_clients
    say(alice, "a1")
    raw = alice.cookies["dc_owner"]
    with sqlite3.connect(config.ASSISTANT_DB) as db:
        owner = db.execute("SELECT owner FROM conversations").fetchone()[0]
    assert owner and raw not in owner


def test_old_database_is_backed_up_and_its_chats_stay_hidden(tmp_path):
    path = tmp_path / "old.db"
    with sqlite3.connect(path) as db:
        db.execute("CREATE TABLE conversations (id TEXT PRIMARY KEY, title TEXT NOT NULL, created REAL, updated REAL)")
        db.execute("INSERT INTO conversations VALUES ('legacy', 'old chat', 1, 1)")
    migrated = store.ConversationStore(path)
    assert migrated.scoped("x").list_conversations() == []
    assert migrated.scoped("x").get_conversation("legacy") is None
    backups = list(tmp_path.glob("old.db.bak-*[0-9]"))
    assert len(backups) == 1
    with sqlite3.connect(backups[0]) as db:
        assert db.execute("SELECT id FROM conversations").fetchall() == [("legacy",)]
    store.ConversationStore(path)  # already migrated: no second backup
    assert len(list(tmp_path.glob("old.db.bak-*[0-9]"))) == 1


def test_scoped_store_requires_an_owner(tmp_path):
    with pytest.raises(ValueError, match="owner"):
        store.ConversationStore(tmp_path / "x.db").scoped("")
