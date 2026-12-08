"""All Gemini API calls. The key comes from GEMINI_API_KEY and is never logged."""

import logging
import os
from collections.abc import Iterator

import httpx
from google import genai
from google.genai import errors, types

from devops_copilot import config
from devops_copilot.errors import ProviderError

log = logging.getLogger("devops_copilot.gemini")

# google-genai 2.x sends requests with httpx, 3.x with httpx2 (a fork with its own exception classes). Catch both so a
# timeout or connection failure moves on to the next model whichever SDK version is installed.
try:
    import httpx2

    TRANSPORT_ERRORS: tuple[type[Exception], ...] = (httpx.TransportError, httpx2.TransportError)
    TIMEOUT_ERRORS: tuple[type[Exception], ...] = (httpx.TimeoutException, httpx2.TimeoutException)
except ImportError:  # pragma: no cover - only with google-genai 2.x and no httpx2 installed
    TRANSPORT_ERRORS = (httpx.TransportError,)
    TIMEOUT_ERRORS = (httpx.TimeoutException,)
_client = None


def client() -> genai.Client:
    global _client
    if _client is None:
        key = os.environ.get("GEMINI_API_KEY")
        if not key:
            raise ProviderError("gemini", "GEMINI_API_KEY is not set")
        _client = genai.Client(
            api_key=key,
            http_options=types.HttpOptions(
                timeout=config.GEMINI_TIMEOUT_SECONDS * 1000,
                retry_options=types.HttpRetryOptions(attempts=config.GEMINI_RETRY_ATTEMPTS),
            ),
        )
    return _client


def embed_query(text: str) -> list[float]:
    """Embed a search query in the documented gemini-embedding-2 query format."""
    contents = [types.Content(parts=[types.Part(text=f"task: search result | query: {text}")])]
    response = client().models.embed_content(model=config.EMBEDDING_MODEL, contents=contents)
    if not response.embeddings or response.embeddings[0].values is None:
        raise RuntimeError("Gemini returned no embedding for the query")
    return list(response.embeddings[0].values)


def to_contents(history: list[dict], message: str) -> list[types.Content]:
    """history items are {"role": "user"|"model", "text": ...}; the new user message goes last."""
    turns = [types.Content(role=h["role"], parts=[types.Part(text=h["text"])]) for h in history]
    return [*turns, types.Content(role="user", parts=[types.Part(text=message)])]


RETRYABLE_CODES = (429, 500, 502, 503, 504)
FALLBACK_ERRORS: tuple[type[Exception], ...] = (errors.APIError, *TRANSPORT_ERRORS)


def is_retryable(exc: Exception) -> bool:
    """Overload, quota and server errors, plus timeouts and network failures, move on to the next model."""
    if isinstance(exc, errors.APIError):
        return (exc.code or 0) in RETRYABLE_CODES
    return isinstance(exc, TRANSPORT_ERRORS)  # timeouts are transport errors too


def _describe(exc: Exception) -> str:
    code = getattr(exc, "code", None)
    return f"HTTP {code}" if code else type(exc).__name__


def chat_models() -> list[str]:
    """The configured model first, then the fallbacks (without duplicates)."""
    return list(dict.fromkeys([config.CHAT_MODEL, *config.CHAT_FALLBACK_MODELS]))


def with_fallback(call):
    """Run call(model) on each model in turn; move on only for overload/quota/server errors (429/5xx)."""
    models = chat_models()
    for i, model in enumerate(models):
        try:
            return call(model)
        except FALLBACK_ERRORS as e:
            if not is_retryable(e) or i == len(models) - 1:
                raise
            log.warning("model %s failed (%s); falling back to %s", model, _describe(e), models[i + 1])


def generate(system: str, history: list[dict], message: str) -> str:
    response = with_fallback(
        lambda model: client().models.generate_content(
            model=model,
            contents=to_contents(history, message),
            config=types.GenerateContentConfig(system_instruction=system),
        )
    )
    return response.text or ""


def generate_grounded(system: str, history: list[dict], message: str):
    """One non-streaming call with Google Search grounding; returns the full SDK response."""
    return with_fallback(
        lambda model: client().models.generate_content(
            model=model,
            contents=to_contents(history, message),
            config=types.GenerateContentConfig(
                system_instruction=system, tools=[types.Tool(google_search=types.GoogleSearch())]
            ),
        )
    )


def stream(system: str, history: list[dict], message: str, usage: dict) -> Iterator[str]:
    """Yield text deltas; when the stream ends, `usage` holds the token counts if the API sent them.

    Falls back to the next model only if the failure happens before any text was yielded."""
    models = chat_models()
    for i, model in enumerate(models):
        started = False
        try:
            chunks = client().models.generate_content_stream(
                model=model,
                contents=to_contents(history, message),
                config=types.GenerateContentConfig(system_instruction=system),
            )
            for chunk in chunks:
                if chunk.text:
                    started = True
                    yield chunk.text
                if chunk.usage_metadata:
                    usage["prompt_tokens"] = chunk.usage_metadata.prompt_token_count
                    usage["output_tokens"] = chunk.usage_metadata.candidates_token_count
            return
        except FALLBACK_ERRORS as e:
            if started or not is_retryable(e) or i == len(models) - 1:
                raise
            log.warning("model %s failed (%s); falling back to %s", model, _describe(e), models[i + 1])
