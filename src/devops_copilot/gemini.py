"""All Gemini API calls. The key comes from GEMINI_API_KEY and is never logged."""

import logging
import os
import time
from collections import OrderedDict
from collections.abc import Iterator

import httpx
from google import genai
from google.genai import errors, types

from devops_copilot import config, timelimit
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


_embed_cache: OrderedDict[str, list[float]] = OrderedDict()
EMBED_CACHE_SIZE = 256


def embed_query(text: str) -> list[float]:
    """Embed a search query, remembering the last EMBED_CACHE_SIZE queries: asking the same question again (or
    retrying it) does not spend embedding quota a second time."""
    if text in _embed_cache:
        _embed_cache.move_to_end(text)
        return _embed_cache[text]
    vector = _embed(text)
    _embed_cache[text] = vector
    if len(_embed_cache) > EMBED_CACHE_SIZE:
        _embed_cache.popitem(last=False)
    return vector


def _embed(text: str) -> list[float]:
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


_quota_until: dict[str, float] = {}  # model -> monotonic time its 429 (quota used up) is expected to clear
MAX_QUOTA_COOLDOWN = 24 * 3600


def retry_delay(exc: Exception) -> float | None:
    """Seconds from a 429's google.rpc.RetryInfo ("retryDelay": "60640s"), if the error carries one."""
    details = getattr(exc, "details", None)
    error = details.get("error", {}) if isinstance(details, dict) else {}
    items = error.get("details", []) if isinstance(error, dict) else []
    for item in items if isinstance(items, list) else []:
        if isinstance(item, dict) and str(item.get("@type", "")).endswith("RetryInfo"):
            try:
                return float(str(item.get("retryDelay", "")).rstrip("s"))
            except ValueError:
                return None
    return None


def _note_quota(model: str, exc: Exception) -> None:
    """After a 429, try this model last until its quota is expected back, so later requests do not waste a call."""
    if getattr(exc, "code", None) == 429:
        delay = min(retry_delay(exc) or config.QUOTA_COOLDOWN_SECONDS, MAX_QUOTA_COOLDOWN)
        _quota_until[model] = time.monotonic() + delay
        log.warning("model %s is out of quota; trying it last for %d s", model, delay)


def chat_models(light: bool = False) -> list[str]:
    """The configured model first (REWRITE_MODEL first when `light`), then the fallbacks, without duplicates; models
    out of quota go last."""
    first = [config.REWRITE_MODEL] if light else []
    models = list(dict.fromkeys([*first, config.CHAT_MODEL, *config.CHAT_FALLBACK_MODELS]))
    now = time.monotonic()
    return sorted(models, key=lambda m: _quota_until.get(m, 0) > now)  # stable sort keeps the configured order


def with_fallback(call, light: bool = False):
    """Run call(model) on each model in turn; move on only for overload/quota/server errors (429/5xx)."""
    models = chat_models(light)
    for i, model in enumerate(models):
        try:
            return call(model)
        except FALLBACK_ERRORS as e:
            _note_quota(model, e)
            if not is_retryable(e) or i == len(models) - 1 or timelimit.expired():
                raise
            log.warning("model %s failed (%s); falling back to %s", model, _describe(e), models[i + 1])


def _http_options() -> types.HttpOptions | None:
    """A shorter timeout when little of the time budget is left; otherwise the client's own options apply."""
    seconds = timelimit.cap(config.GEMINI_TIMEOUT_SECONDS)
    return types.HttpOptions(timeout=int(seconds * 1000)) if seconds < config.GEMINI_TIMEOUT_SECONDS else None


def generate(system: str, history: list[dict], message: str, light: bool = False) -> str:
    """One non-streaming answer. `light` (small tasks like the follow-up rewrite) tries REWRITE_MODEL first."""
    response = with_fallback(
        lambda model: client().models.generate_content(
            model=model,
            contents=to_contents(history, message),
            config=types.GenerateContentConfig(system_instruction=system, http_options=_http_options()),
        ),
        light,
    )
    return response.text or ""


def generate_grounded(system: str, history: list[dict], message: str):
    """One non-streaming call with Google Search grounding; returns the full SDK response."""
    with timelimit.until(time.monotonic() + config.LLM_BUDGET_SECONDS):
        return with_fallback(
            lambda model: client().models.generate_content(
                model=model,
                contents=to_contents(history, message),
                config=types.GenerateContentConfig(
                    system_instruction=system,
                    http_options=_http_options(),
                    tools=[types.Tool(google_search=types.GoogleSearch())],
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
                config=types.GenerateContentConfig(system_instruction=system, http_options=_http_options()),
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
            _note_quota(model, e)
            if started or not is_retryable(e) or i == len(models) - 1 or timelimit.expired():
                raise
            log.warning("model %s failed (%s); falling back to %s", model, _describe(e), models[i + 1])
