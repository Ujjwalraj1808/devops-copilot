import pytest

from devops_copilot import config, gemini, providers


@pytest.fixture(autouse=True)
def isolated_assistant_db(tmp_path, monkeypatch):
    """Tests must never touch the real data/assistant.db."""
    monkeypatch.setattr(config, "ASSISTANT_DB", tmp_path / "assistant.db")


@pytest.fixture(autouse=True)
def hermetic_provider_chain(monkeypatch):
    """Tests never depend on real keys in the environment or on a local Ollama: the chain is Gemini only
    (whose functions the tests fake). Provider-chain tests set their own chain."""
    monkeypatch.setattr(providers, "_chain", [providers.GeminiProvider()])
    monkeypatch.setattr(providers, "_cooldown_until", {})
    monkeypatch.setattr(gemini, "_quota_until", {})
    monkeypatch.setattr(gemini, "_embed_cache", gemini.OrderedDict())
