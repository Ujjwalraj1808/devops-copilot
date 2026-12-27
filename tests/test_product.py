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
        "ab batao tum mere liye kya kr sakte ho",
        "github login kr du to usko automate kr sakte ho",
        "Is my GitHub connected?",
        "github connect hai kya?",
        "GitHub login",
        "mera github connected hai?",
        "show my github repos",
        "github ka latest failed run diagnose karo",
    ],
)
def test_product_answers(message, tmp_path, monkeypatch):
    db = store.ConversationStore(tmp_path / "chat.db").scoped("me")
    fake = FakeGemini(monkeypatch)
    events, _ = turn(db, message)
    assert "GitHub Actions" in text_of(events)
    assert "password" in text_of(events)
    assert events[-1]["route_reason"] == "Product help"
    assert not fake.calls
