import pytest
from test_assistant import FakeGemini, text_of, turn

from devops_copilot import store


@pytest.mark.parametrize(
    "message",
    [
        "ye batao tum mere liye kya kr sakte ho",
        "mere github ko dekh sakte ho",
        "mai agr login kr du to tum kroge",
        "What can you do?",
    ],
)
def test_product_answers(message, tmp_path, monkeypatch):
    db = store.ConversationStore(tmp_path / "chat.db").scoped("me")
    fake = FakeGemini(monkeypatch)
    events, _ = turn(db, message)
    assert "GitHub Actions" in text_of(events)
    assert "password" in text_of(events)
    assert not fake.calls
