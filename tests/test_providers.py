"""The provider chain (Gemini -> Groq -> Ollama) and the OpenAI-compatible client, offline via httpx.MockTransport."""

import json

import httpx
import pytest
from test_chat import CHUNKS, FakeRetriever

from devops_copilot import app as app_module
from devops_copilot import chat, config, gemini, providers
from devops_copilot.errors import ProviderError


def sse_body(*deltas, usage=None):
    lines = [f"data: {json.dumps({'choices': [{'delta': {'content': d}}]})}" for d in deltas]
    if usage:
        lines.append(f"data: {json.dumps({'choices': [], 'usage': usage})}")
    return "\n\n".join([*lines, "data: [DONE]"]) + "\n\n"


def compat(handler, name="ollama"):
    return providers.OpenAICompatProvider(
        name, f"{name.title()} (m)", "http://llm.test/v1", "m", api_key="k" if name == "groq" else None,
        transport=httpx.MockTransport(handler),
    )  # fmt: skip


class Scripted:
    """A provider that yields the given deltas, raising `error` after `fail_after` deltas (or never)."""

    def __init__(self, name, deltas=(), error=None, fail_after=0):
        self.name, self.label, self.deltas, self.error, self.fail_after = name, name.title(), deltas, error, fail_after
        self.calls = 0

    def stream(self, system, history, message, usage):
        self.calls += 1
        for i, d in enumerate(self.deltas):
            if self.error and i == self.fail_after:
                raise self.error
            yield d
        if self.error and self.fail_after >= len(self.deltas):
            raise self.error

    def generate(self, system, history, message, light=False):
        self.calls += 1
        if self.error:
            raise self.error
        return "".join(self.deltas)


# --- OpenAI-compatible client (Groq / Ollama) ---


def test_stream_sends_openai_messages_and_parses_sse_with_usage():
    seen = {}

    def handler(request):
        seen["auth"] = request.headers.get("authorization")
        seen["body"] = json.loads(request.content)
        return httpx.Response(200, text=sse_body("Hel", "lo", usage={"prompt_tokens": 7, "completion_tokens": 2}))

    usage: dict = {}
    history = [{"role": "user", "text": "q1"}, {"role": "model", "text": "a1"}]
    assert list(compat(handler, "groq").stream("SYS", history, "q2", usage)) == ["Hel", "lo"]
    assert seen["auth"] == "Bearer k"
    assert seen["body"]["model"] == "m" and seen["body"]["stream"] is True
    assert seen["body"]["messages"] == [
        {"role": "system", "content": "SYS"},
        {"role": "user", "content": "q1"},
        {"role": "assistant", "content": "a1"},
        {"role": "user", "content": "q2"},
    ]
    assert usage == {"prompt_tokens": 7, "output_tokens": 2}


def test_ollama_sends_no_authorization_header():
    seen = {}

    def handler(request):
        seen["auth"] = request.headers.get("authorization")
        return httpx.Response(200, json={"choices": [{"message": {"content": "ok"}}]})

    assert compat(handler).generate("s", [], "m") == "ok"
    assert seen["auth"] is None


@pytest.mark.parametrize(
    ("handler", "code", "text"),
    [
        (lambda r: httpx.Response(429, json={"error": "rate"}), 429, "HTTP 429"),
        (lambda r: httpx.Response(401), 401, "HTTP 401"),
        (lambda r: (_ for _ in ()).throw(httpx.ConnectError("refused")), None, "not reachable at http://llm.test/v1"),
        (lambda r: (_ for _ in ()).throw(httpx.ReadTimeout("slow")), None, "timed out"),
    ],
    ids=["429", "401", "connect", "timeout"],
)
def test_failures_become_provider_errors_without_secrets(handler, code, text):
    for call in (lambda p: list(p.stream("s", [], "m", {})), lambda p: p.generate("s", [], "m")):
        with pytest.raises(ProviderError) as info:
            call(compat(handler, "groq"))
        assert info.value.code == code and text in str(info.value) and "Bearer" not in str(info.value)


# --- the chain ---


def test_chain_falls_over_before_any_text_and_reports_who_answered(monkeypatch):
    first = Scripted("gemini", error=ProviderError("gemini", "HTTP 503", 503))
    second = Scripted("ollama", deltas=("a", "b"))
    monkeypatch.setattr(providers, "_chain", [first, second])
    usage: dict = {}
    assert list(providers.stream("s", [], "m", usage)) == ["a", "b"]
    assert usage["provider"] == "ollama"
    assert usage["provider_notice"] == "Gemini was unavailable, so Ollama answered this one."


def test_first_provider_answering_sets_no_notice(monkeypatch):
    monkeypatch.setattr(providers, "_chain", [Scripted("gemini", deltas=("x",)), Scripted("ollama")])
    usage: dict = {}
    assert list(providers.stream("s", [], "m", usage)) == ["x"]
    assert usage == {"provider": "gemini"}


def test_failure_after_text_is_raised_not_retried(monkeypatch):
    second = Scripted("ollama", deltas=("never",))
    monkeypatch.setattr(providers, "_chain", [Scripted("gemini", ("par",), ProviderError("gemini", "x"), 1), second])
    with pytest.raises(ProviderError):
        list(providers.stream("s", [], "m", {}))
    assert second.calls == 0


def test_last_error_is_raised_when_every_provider_fails(monkeypatch):
    errors = [ProviderError("gemini", "HTTP 429", 429), ProviderError("ollama", "not reachable")]
    monkeypatch.setattr(providers, "_chain", [Scripted("gemini", error=errors[0]), Scripted("ollama", error=errors[1])])
    with pytest.raises(ProviderError) as info:
        list(providers.stream("s", [], "m", {}))
    assert info.value is errors[1]
    with pytest.raises(ProviderError):
        providers.generate("s", [], "m")


def test_bugs_are_not_hidden_by_failover(monkeypatch):
    second = Scripted("ollama", deltas=("x",))
    monkeypatch.setattr(providers, "_chain", [Scripted("gemini", error=TypeError("bug")), second])
    with pytest.raises(TypeError):
        list(providers.stream("s", [], "m", {}))
    assert second.calls == 0


def test_generate_falls_over(monkeypatch):
    monkeypatch.setattr(
        providers,
        "_chain",
        [Scripted("groq", error=ProviderError("groq", "HTTP 401", 401)), Scripted("ollama", ("ok",))],
    )
    assert providers.generate("s", [], "m") == "ok"


def test_empty_chain_explains_what_to_configure(monkeypatch):
    monkeypatch.setattr(providers, "_chain", [])
    with pytest.raises(ProviderError, match="GEMINI_API_KEY or GROQ_API_KEY, or run Ollama"):
        list(providers.stream("s", [], "m", {}))
    with pytest.raises(ProviderError):
        providers.generate("s", [], "m")


@pytest.mark.parametrize(
    ("env", "order", "expected"),
    [
        ({}, ("gemini", "groq", "ollama"), ["ollama"]),
        ({"GEMINI_API_KEY": "g"}, ("gemini", "groq", "ollama"), ["gemini", "ollama"]),
        ({"GEMINI_API_KEY": "g", "GROQ_API_KEY": "q"}, ("gemini", "groq", "ollama"), ["gemini", "groq", "ollama"]),
        ({"GROQ_API_KEY": "q"}, ("ollama", "groq", "bogus"), ["ollama", "groq"]),
    ],
)
def test_build_chain_skips_unconfigured_providers(monkeypatch, env, order, expected):
    for key in ("GEMINI_API_KEY", "GROQ_API_KEY"):
        monkeypatch.delenv(key, raising=False)
    for key, value in env.items():
        monkeypatch.setenv(key, value)
    monkeypatch.setattr(config, "LLM_PROVIDERS", order)
    assert [p.name for p in providers.build_chain()] == expected


def test_gemini_without_a_key_raises_a_provider_error(monkeypatch):
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.setattr(gemini, "_client", None)
    with pytest.raises(ProviderError, match="GEMINI_API_KEY is not set"):
        gemini.client()


# --- integration with the pipeline ---


def failing_embed(text):
    raise ProviderError("gemini", "GEMINI_API_KEY is not set")


def test_docs_turn_without_embeddings_uses_the_fallback_route(monkeypatch):
    monkeypatch.setattr(gemini, "embed_query", failing_embed)
    fallback = [{"event": "delta", "text": "general"}, {"event": "done", "sources": [], "citation_ok": True}]
    stats: dict = {}
    events = list(chat.chat_turn("s", "q", FakeRetriever(CHUNKS), chat.Sessions(), stats, lambda: iter(fallback)))
    assert events == fallback and stats["docs_search_error"] == "ProviderError"


def test_strict_docs_turn_without_embeddings_raises(monkeypatch):
    monkeypatch.setattr(gemini, "embed_query", failing_embed)
    with pytest.raises(ProviderError):
        list(chat.chat_turn("s", "q", FakeRetriever(CHUNKS), chat.Sessions(), {}, None))


def test_sse_done_event_carries_the_fallback_notice():
    events = iter([{"event": "done", "sources": [], "notice": "Attachments are not used in docs mode."}])
    stats = {"provider_notice": "Gemini was unavailable, so Ollama answered this one."}
    out = "".join(app_module.sse(events, "/chat", 0.0, stats))
    payload = json.loads(out.split("data: ", 1)[1])
    assert (
        payload["notice"]
        == "Attachments are not used in docs mode. Gemini was unavailable, so Ollama answered this one."
    )


def test_describe_failure_for_provider_errors():
    quota = app_module.describe_failure(ProviderError("groq", "HTTP 429", 429))
    other = app_module.describe_failure(ProviderError("ollama", "not reachable at http://x"))
    assert "out of quota" in quota and "groq: HTTP 429" in quota
    assert "No AI provider could answer" in other and "Ollama is running" in other


# --- cool-down ---


class Clock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now


def test_a_failed_provider_is_tried_last_until_its_cooldown_ends(monkeypatch):
    clock = Clock()
    monkeypatch.setattr(providers.time, "monotonic", clock)
    monkeypatch.setattr(config, "PROVIDER_COOLDOWN_SECONDS", 120)
    gem = Scripted("gemini", error=ProviderError("gemini", "HTTP 503", 503))
    groq = Scripted("groq", deltas=("ok",))
    monkeypatch.setattr(providers, "_chain", [gem, groq])

    assert list(providers.stream("s", [], "m", {})) == ["ok"] and (gem.calls, groq.calls) == (1, 1)
    usage: dict = {}
    assert list(providers.stream("s", [], "m", usage)) == ["ok"]
    assert (gem.calls, groq.calls) == (1, 2)  # gemini skipped while cooling down
    assert usage["provider_notice"] == "Gemini was unavailable, so Groq answered this one."

    clock.now += 121
    gem.error, gem.deltas = None, ("back",)
    assert list(providers.stream("s", [], "m", {})) == ["back"] and gem.calls == 2


def test_cooling_providers_are_still_tried_when_the_rest_fail(monkeypatch):
    gem = Scripted("gemini", error=ProviderError("gemini", "HTTP 503", 503))
    groq = Scripted("groq", error=ProviderError("groq", "HTTP 429", 429))
    monkeypatch.setattr(providers, "_chain", [gem, groq])
    with pytest.raises(ProviderError):
        list(providers.stream("s", [], "m", {}))
    gem.error, gem.deltas = None, ("recovered",)
    assert list(providers.stream("s", [], "m", {})) == ["recovered"]  # both cooling; gemini still tried
    assert providers._cooldown_until.get("gemini") is None  # success clears its cool-down
