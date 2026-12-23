import pytest

from devops_copilot import config, files, store


@pytest.fixture
def db(tmp_path):
    return store.ConversationStore(tmp_path / "t.db").scoped("me")


def turn(db, cid, user, model, now, **meta):
    db.add_turn(cid, user, model, {"route": "general", **meta}, now)


def test_conversation_roundtrip_and_title(db):
    turn(db, "c1", "How do I cache pip in Actions?\nmore", "Use actions/cache [1]", 100.0, sources=[{"n": 1}])
    turn(db, "c1", "thanks", "welcome", 101.0)
    conv = db.get_conversation("c1")
    assert conv["title"] == "How do I cache pip in Actions?"
    assert [m["role"] for m in conv["messages"]] == ["user", "model", "user", "model"]
    assert conv["messages"][1]["meta"]["sources"] == [{"n": 1}]
    assert conv["updated"] == 101.0


def test_list_is_newest_first_and_delete_cascades(db):
    turn(db, "old", "a", "b", 1.0)
    turn(db, "new", "c", "d", 2.0)
    db.add_file("new", files.extract("a.txt", b"hello"), 2.0)
    assert [c["id"] for c in db.list_conversations()] == ["new", "old"]
    assert db.delete("new") is True and db.delete("new") is False
    assert db.get_conversation("new") is None
    assert db.count_files("new") == 0


def test_history_is_limited_by_count_and_chars_and_starts_with_user(db, monkeypatch):
    for i in range(10):
        turn(db, "c", f"q{i}", f"a{i}", float(i))
    monkeypatch.setattr(config, "HISTORY_MESSAGES", 5)
    history = db.history("c")
    assert history[0]["role"] == "user"
    assert history[-1] == {"role": "model", "text": "a9"}
    assert len(history) == 4  # 5 newest = a7.. then the leading model turn is dropped

    monkeypatch.setattr(config, "HISTORY_MESSAGES", 100)
    monkeypatch.setattr(config, "HISTORY_CHAR_BUDGET", 6)
    assert [h["text"] for h in db.history("c")] == ["q9", "a9"]  # budget keeps at least the newest messages
    assert db.history("missing") == []


def test_files_are_scoped_to_their_conversation_and_ordered(db):
    a = db.add_file("c1", files.extract("a.py", b"print(1)"), 1.0)
    b = db.add_file("c1", files.extract("b.txt", b"text"), 2.0)
    other = db.add_file("c2", files.extract("c.txt", b"secret"), 3.0)
    got = db.get_files("c1", [b, a, other, "nope"])
    assert [f["name"] for f in got] == ["b.txt", "a.py"]  # requested order; other conversation's file excluded
    assert got[1]["language"] == "python" and got[0]["truncated"] is False
    assert db.get_files("c1", []) == []


def test_purge_removes_only_old_conversations(db, tmp_path):
    turn(db, "old", "a", "b", 0.0)
    turn(db, "fresh", "a", "b", 10 * 86400.0)
    assert store.ConversationStore(tmp_path / "t.db").purge_older_than(5, now=10 * 86400.0 + 1) == 1
    assert [c["id"] for c in db.list_conversations()] == ["fresh"]


def test_store_survives_reopen(tmp_path):
    path = tmp_path / "persist.db"
    store.ConversationStore(path).scoped("me").add_turn("c", "hello", "hi", {"route": "general"}, 1.0)
    assert store.ConversationStore(path).scoped("me").get_conversation("c")["messages"][0]["text"] == "hello"


@pytest.mark.parametrize(
    ("message", "title"),
    [
        ("Analyze this workflow:\n```yaml\non: push\n```", "Workflow analysis"),
        ("   \n\n  ", "New chat"),
        ("x" * 100, "x" * 59 + "…"),
        ("```python\nprint(1)", "python"),
    ],
)
def test_make_title(message, title):
    assert store.make_title(message) == title
