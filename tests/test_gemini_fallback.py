import pytest
from google.genai import errors

import config
import gemini


class Boom(errors.ServerError):
    def __init__(self, code):
        self.code = code


def test_chat_models_order_and_dedupe(monkeypatch):
    monkeypatch.setattr(config, "CHAT_MODEL", "a")
    monkeypatch.setattr(config, "CHAT_FALLBACK_MODELS", ("b", "a", "c"))
    assert gemini.chat_models() == ["a", "b", "c"]


def test_with_fallback_moves_to_next_model_on_503(monkeypatch):
    monkeypatch.setattr(config, "CHAT_MODEL", "a")
    monkeypatch.setattr(config, "CHAT_FALLBACK_MODELS", ("b",))
    tried = []

    def call(model):
        tried.append(model)
        if model == "a":
            raise Boom(503)
        return "ok"

    assert gemini.with_fallback(call) == "ok"
    assert tried == ["a", "b"]


def test_with_fallback_does_not_hide_auth_errors_and_raises_last(monkeypatch):
    monkeypatch.setattr(config, "CHAT_MODEL", "a")
    monkeypatch.setattr(config, "CHAT_FALLBACK_MODELS", ("b",))
    tried = []

    def auth(model):
        tried.append(model)
        raise Boom(401)

    with pytest.raises(errors.APIError):
        gemini.with_fallback(auth)
    assert tried == ["a"]

    tried.clear()
    with pytest.raises(errors.APIError):
        gemini.with_fallback(lambda m: (tried.append(m), (_ for _ in ()).throw(Boom(503)))[1])
    assert tried == ["a", "b"]


def test_stream_falls_back_only_before_first_text(monkeypatch):
    monkeypatch.setattr(config, "CHAT_MODEL", "a")
    monkeypatch.setattr(config, "CHAT_FALLBACK_MODELS", ("b",))

    class Chunk:
        def __init__(self, text):
            self.text, self.usage_metadata = text, None

    class Models:
        def generate_content_stream(self, model, **kw):
            if model == "a":
                raise Boom(503)
            return iter([Chunk("hi")])

    class Client:
        models = Models()

    monkeypatch.setattr(gemini, "client", lambda: Client())
    assert list(gemini.stream("s", [], "m", {})) == ["hi"]


def test_with_fallback_moves_on_after_a_timeout(monkeypatch):
    import httpx

    monkeypatch.setattr(config, "CHAT_MODEL", "a")
    monkeypatch.setattr(config, "CHAT_FALLBACK_MODELS", ("b",))
    tried = []

    def call(model):
        tried.append(model)
        if model == "a":
            raise httpx.ReadTimeout("slow")
        return "ok"

    assert gemini.with_fallback(call) == "ok"
    assert tried == ["a", "b"]


def test_stream_falls_back_after_a_timeout_before_any_text(monkeypatch):
    import httpx

    monkeypatch.setattr(config, "CHAT_MODEL", "a")
    monkeypatch.setattr(config, "CHAT_FALLBACK_MODELS", ("b",))

    class Chunk:
        text = "hi"
        usage_metadata = None

    class Models:
        def generate_content_stream(self, model, **_):
            if model == "a":
                raise httpx.ConnectTimeout("no route")
            return iter([Chunk()])

    class Client:
        models = Models()

    monkeypatch.setattr(gemini, "client", lambda: Client())
    assert list(gemini.stream("sys", [], "q", {})) == ["hi"]


def test_is_retryable_rejects_auth_errors():
    import httpx

    assert gemini.is_retryable(httpx.ReadTimeout("t"))
    assert gemini.is_retryable(Boom(503))
    assert not gemini.is_retryable(Boom(401))
    assert not gemini.is_retryable(ValueError("x"))
