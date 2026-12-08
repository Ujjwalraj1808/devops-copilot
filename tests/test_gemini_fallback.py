import httpx
import httpx2
import pytest
from google.genai import errors

from devops_copilot import config, gemini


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


@pytest.mark.parametrize("lib", [httpx, httpx2], ids=["httpx", "httpx2"])
def test_with_fallback_moves_on_after_a_timeout(monkeypatch, lib):
    monkeypatch.setattr(config, "CHAT_MODEL", "a")
    monkeypatch.setattr(config, "CHAT_FALLBACK_MODELS", ("b",))
    tried = []

    def call(model):
        tried.append(model)
        if model == "a":
            raise lib.ReadTimeout("slow")
        return "ok"

    assert gemini.with_fallback(call) == "ok"
    assert tried == ["a", "b"]


@pytest.mark.parametrize("lib", [httpx, httpx2], ids=["httpx", "httpx2"])
def test_stream_falls_back_after_a_timeout_before_any_text(monkeypatch, lib):
    monkeypatch.setattr(config, "CHAT_MODEL", "a")
    monkeypatch.setattr(config, "CHAT_FALLBACK_MODELS", ("b",))

    class Chunk:
        text = "hi"
        usage_metadata = None

    class Models:
        def generate_content_stream(self, model, **_):
            if model == "a":
                raise lib.ConnectTimeout("no route")
            return iter([Chunk()])

    class Client:
        models = Models()

    monkeypatch.setattr(gemini, "client", lambda: Client())
    assert list(gemini.stream("sys", [], "q", {})) == ["hi"]


def test_is_retryable_rejects_auth_errors():
    assert gemini.is_retryable(httpx.ReadTimeout("t"))
    assert gemini.is_retryable(httpx2.ConnectError("c"))
    assert gemini.is_retryable(Boom(503))
    assert not gemini.is_retryable(Boom(401))
    assert not gemini.is_retryable(ValueError("x"))


class Quota(errors.ClientError):
    def __init__(self, delay=None):
        self.code = 429
        info = [{"@type": "type.googleapis.com/google.rpc.RetryInfo", "retryDelay": f"{delay}s"}] if delay else []
        self.details = {"error": {"code": 429, "details": [{"@type": "x.QuotaFailure"}, *info]}}


def test_retry_delay_reads_retry_info():
    assert gemini.retry_delay(Quota(60640)) == 60640
    assert gemini.retry_delay(Quota()) is None
    assert gemini.retry_delay(Boom(503)) is None


def test_a_model_out_of_quota_is_tried_last_until_its_quota_returns(monkeypatch):
    monkeypatch.setattr(config, "CHAT_MODEL", "a")
    monkeypatch.setattr(config, "CHAT_FALLBACK_MODELS", ("b", "c"))
    clock = [1000.0]
    monkeypatch.setattr(gemini.time, "monotonic", lambda: clock[0])
    tried = []

    def call(model):
        tried.append(model)
        if model == "a":
            raise Quota(600)
        return model

    assert gemini.with_fallback(call) == "b"
    assert gemini.chat_models() == ["b", "c", "a"]
    assert gemini.with_fallback(call) == "b" and tried == ["a", "b", "b"]  # no wasted call on "a"
    clock[0] += 601
    assert gemini.chat_models() == ["a", "b", "c"]


def test_overload_errors_do_not_park_a_model(monkeypatch):
    monkeypatch.setattr(config, "CHAT_MODEL", "a")
    monkeypatch.setattr(config, "CHAT_FALLBACK_MODELS", ("b",))

    def call(model):
        if model == "a":
            raise Boom(503)
        return model

    assert gemini.with_fallback(call) == "b"
    assert gemini.chat_models() == ["a", "b"]


def test_quota_cooldown_defaults_and_is_capped(monkeypatch):
    monkeypatch.setattr(gemini.time, "monotonic", lambda: 0.0)
    gemini._note_quota("a", Quota())
    gemini._note_quota("b", Quota(10**9))
    assert gemini._quota_until == {"a": config.QUOTA_COOLDOWN_SECONDS, "b": gemini.MAX_QUOTA_COOLDOWN}


def test_light_calls_try_the_rewrite_model_first(monkeypatch):
    monkeypatch.setattr(config, "CHAT_MODEL", "a")
    monkeypatch.setattr(config, "CHAT_FALLBACK_MODELS", ("lite",))
    monkeypatch.setattr(config, "REWRITE_MODEL", "lite")
    assert gemini.chat_models() == ["a", "lite"]
    assert gemini.chat_models(light=True) == ["lite", "a"]


def test_embed_query_is_cached(monkeypatch):
    calls = []
    monkeypatch.setattr(gemini, "_embed", lambda text: calls.append(text) or [float(len(text))])
    monkeypatch.setattr(gemini, "EMBED_CACHE_SIZE", 2)
    assert gemini.embed_query("ab") == [2.0] and gemini.embed_query("ab") == [2.0]
    assert calls == ["ab"]  # second identical query used no quota
    gemini.embed_query("c")
    gemini.embed_query("d")  # evicts "ab" (least recently used)
    gemini.embed_query("ab")
    assert calls == ["ab", "c", "d", "ab"]
