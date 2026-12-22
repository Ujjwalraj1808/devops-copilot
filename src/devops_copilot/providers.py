"""LLM providers behind one interface, tried in order: Gemini -> Groq -> Ollama (configurable).

    stream(system, history, message, usage)  yields text deltas from the first provider that answers
    generate(system, history, message)        one full reply, same fallback rules

A provider is skipped when it is not configured (no key). The chain moves on when a provider fails *before* it has
produced any text (quota, overload, bad key, timeout, not running); a failure mid-answer is raised, because the user
already saw part of the reply. `usage["provider"]` records who answered, and `usage["provider_notice"]` is set when
that was not the first provider in the chain, so the UI can say so.

Embeddings and Google Search grounding stay on Gemini (see gemini.py): the docs index was built with Gemini
embeddings, and Groq/Ollama have no search grounding.
"""

import json
import logging
import os
import time
from collections.abc import Iterator
from dataclasses import dataclass
from typing import Protocol

import httpx

from devops_copilot import config, gemini, timelimit
from devops_copilot.errors import ProviderError

log = logging.getLogger("devops_copilot.providers")


class LLMProvider(Protocol):
    name: str  # "gemini" | "groq" | "ollama"
    label: str  # human-readable, e.g. "Ollama (llama3.2:3b, local)"

    def stream(self, system: str, history: list[dict], message: str, usage: dict) -> Iterator[str]: ...

    def generate(self, system: str, history: list[dict], message: str, light: bool = False) -> str: ...


class GeminiProvider:
    """Gemini chat models (with their own model-level fallback inside gemini.py)."""

    name = "gemini"
    label = "Gemini"

    def stream(self, system: str, history: list[dict], message: str, usage: dict) -> Iterator[str]:
        return gemini.stream(system, history, message, usage)

    def generate(self, system: str, history: list[dict], message: str, light: bool = False) -> str:
        return gemini.generate(system, history, message, light=light)


def to_openai_messages(system: str, history: list[dict], message: str) -> list[dict]:
    """history items are {"role": "user"|"model", "text": ...}, as everywhere else in the app."""
    turns = [{"role": "assistant" if h["role"] == "model" else "user", "content": h["text"]} for h in history]
    return [{"role": "system", "content": system}, *turns, {"role": "user", "content": message}]


@dataclass
class OpenAICompatProvider:
    """Any server that speaks the OpenAI chat-completions API: Groq's cloud API and a local Ollama both do."""

    name: str
    label: str
    base_url: str
    model: str
    api_key: str | None = None
    timeout_seconds: float = 60
    transport: httpx.BaseTransport | None = None  # tests inject an httpx.MockTransport

    def _client(self) -> httpx.Client:
        headers = {"Authorization": f"Bearer {self.api_key}"} if self.api_key else {}
        timeout = httpx.Timeout(timelimit.cap(self.timeout_seconds), connect=5.0)
        return httpx.Client(
            base_url=self.base_url.rstrip("/"), headers=headers, timeout=timeout, transport=self.transport
        )

    def _body(self, system: str, history: list[dict], message: str, stream: bool) -> dict:
        body: dict = {"model": self.model, "messages": to_openai_messages(system, history, message), "stream": stream}
        if stream:
            body["stream_options"] = {"include_usage": True}
        return body

    def _fail(self, exc: Exception) -> ProviderError:
        if isinstance(exc, httpx.HTTPStatusError):
            return ProviderError(self.name, f"HTTP {exc.response.status_code}", exc.response.status_code)
        if isinstance(exc, httpx.TimeoutException):
            return ProviderError(self.name, "timed out")
        if isinstance(exc, httpx.ConnectError):
            return ProviderError(self.name, f"not reachable at {self.base_url}")
        return ProviderError(self.name, type(exc).__name__)

    def stream(self, system: str, history: list[dict], message: str, usage: dict) -> Iterator[str]:
        try:
            with (
                self._client() as client,
                client.stream("POST", "/chat/completions", json=self._body(system, history, message, True)) as resp,
            ):
                resp.raise_for_status()
                for line in resp.iter_lines():
                    if not line.startswith("data:"):
                        continue
                    data = line[5:].strip()
                    if data == "[DONE]":
                        break
                    chunk = json.loads(data)
                    if chunk.get("usage"):
                        usage["prompt_tokens"] = chunk["usage"].get("prompt_tokens")
                        usage["output_tokens"] = chunk["usage"].get("completion_tokens")
                    for choice in chunk.get("choices") or []:
                        text = (choice.get("delta") or {}).get("content")
                        if text:
                            yield text
        except httpx.HTTPError as e:
            raise self._fail(e) from e

    def generate(self, system: str, history: list[dict], message: str, light: bool = False) -> str:
        """`light` only matters for Gemini (which has a smaller model); here the configured model answers."""
        try:
            with self._client() as client:
                resp = client.post("/chat/completions", json=self._body(system, history, message, False))
                resp.raise_for_status()
                return resp.json()["choices"][0]["message"]["content"] or ""
        except httpx.HTTPError as e:
            raise self._fail(e) from e


def build_chain() -> list[LLMProvider]:
    """Providers from config.LLM_PROVIDERS, in order, leaving out the ones without credentials."""
    chain: list[LLMProvider] = []
    for name in config.LLM_PROVIDERS:
        if name == "gemini" and os.environ.get("GEMINI_API_KEY"):
            chain.append(GeminiProvider())
        elif name == "groq" and os.environ.get("GROQ_API_KEY"):
            chain.append(
                OpenAICompatProvider(
                    "groq",
                    f"Groq ({config.GROQ_MODEL})",
                    config.GROQ_BASE_URL,
                    config.GROQ_MODEL,
                    os.environ["GROQ_API_KEY"],
                    config.GROQ_TIMEOUT_SECONDS,
                )
            )
        elif name == "ollama":  # local, no key; if it is not running the chain fails over in milliseconds
            chain.append(
                OpenAICompatProvider(
                    "ollama",
                    f"Ollama ({config.OLLAMA_MODEL}, local)",
                    config.OLLAMA_BASE_URL,
                    config.OLLAMA_MODEL,
                    None,
                    config.OLLAMA_TIMEOUT_SECONDS,
                )
            )
        elif name not in ("gemini", "groq", "ollama"):
            log.warning("unknown provider %r in LLM_PROVIDERS; ignored", name)
    return chain


_chain: list[LLMProvider] | None = None


def chain() -> list[LLMProvider]:
    global _chain
    if _chain is None:
        _chain = build_chain()
        log.info("llm providers", extra={"fields": {"llm_providers": [p.name for p in _chain]}})
    return _chain


# Errors that mean "this provider cannot answer right now", as opposed to a bug in our code.
FAILOVER_ERRORS: tuple[type[Exception], ...] = (ProviderError, *gemini.FALLBACK_ERRORS)


def _no_provider() -> ProviderError:
    return ProviderError("llm", "no LLM provider is configured: set GEMINI_API_KEY or GROQ_API_KEY, or run Ollama")


def _notice(provider: LLMProvider, first: LLMProvider) -> str:
    return f"{first.label} was unavailable, so {provider.label} answered this one."


# Cool-down ("circuit breaker"): a provider that just failed is tried last for PROVIDER_COOLDOWN_SECONDS, so while
# Gemini is overloaded or out of quota each request goes straight to the next provider instead of waiting for
# Gemini's timeouts again. Cooling providers are still tried, last, so nothing is ever skipped outright.
_cooldown_until: dict[str, float] = {}


def _attempt_order() -> list[LLMProvider]:
    providers = chain()
    if not providers:
        raise _no_provider()
    now = time.monotonic()
    ready = [p for p in providers if _cooldown_until.get(p.name, 0.0) <= now]
    return ready + [p for p in providers if p not in ready]


def _failed(provider: LLMProvider, error: Exception, next_provider: LLMProvider | None) -> None:
    _cooldown_until[provider.name] = time.monotonic() + config.PROVIDER_COOLDOWN_SECONDS
    if next_provider is not None:
        log.warning("provider %s failed (%s); trying %s", provider.name, error, next_provider.name)


def _answered(provider: LLMProvider, usage: dict) -> None:
    _cooldown_until.pop(provider.name, None)
    usage["provider"] = provider.name
    first = chain()[0]
    if provider is not first:
        usage["provider_notice"] = _notice(provider, first)


def _out_of_time() -> ProviderError:
    return ProviderError("llm", f"no answer within {config.LLM_BUDGET_SECONDS} s")


def stream(system: str, history: list[dict], message: str, usage: dict) -> Iterator[str]:
    order = _attempt_order()
    deadline = time.monotonic() + config.LLM_BUDGET_SECONDS
    for i, provider in enumerate(order):
        last = i == len(order) - 1
        try:
            with timelimit.until(deadline):  # ends with the first text, see timelimit.py
                deltas = iter(provider.stream(system, history, message, usage))
                first = next(deltas, None)
        except FAILOVER_ERRORS as e:
            _failed(provider, e, None if last else order[i + 1])
            if last:
                raise
            if time.monotonic() >= deadline:
                raise _out_of_time() from e
            continue
        try:
            if first is not None:
                yield first
                yield from deltas
        except FAILOVER_ERRORS as e:
            _failed(provider, e, None)
            raise
        _answered(provider, usage)
        return


def generate(system: str, history: list[dict], message: str, light: bool = False) -> str:
    """Non-streaming answer from the chain. `light=True` marks a small task that a smaller model can do."""
    order = _attempt_order()
    deadline = time.monotonic() + config.LLM_BUDGET_SECONDS
    for i, provider in enumerate(order):
        last = i == len(order) - 1
        try:
            with timelimit.until(deadline):
                text = provider.generate(system, history, message, light=light)
        except FAILOVER_ERRORS as e:
            _failed(provider, e, None if last else order[i + 1])
            if last:
                raise
            if time.monotonic() >= deadline:
                raise _out_of_time() from e
            continue
        _answered(provider, {})
        return text
    raise _no_provider()  # unreachable: the loop returns or raises
