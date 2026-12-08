import pytest

import config


@pytest.fixture(autouse=True)
def isolated_assistant_db(tmp_path, monkeypatch):
    """Tests must never touch the real data/assistant.db."""
    monkeypatch.setattr(config, "ASSISTANT_DB", tmp_path / "assistant.db")
