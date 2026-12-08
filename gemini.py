"""All Gemini API calls. The key comes from GEMINI_API_KEY and is never logged."""

import logging
import os
from collections.abc import Iterator

from google import genai
from google.genai import errors, types

import config

log = logging.getLogger("devops_copilot.gemini")
_client = None


def client() -> genai.Client:
    global _client
    if _client is None:
        _client = genai.Client(
            api_key=os.environ["GEMINI_API_KEY"],
            http_options=types.HttpOptions(
                timeout=60_000,
                retry_options=types.HttpRetryOptions(attempts=3),
            ),
        )
    return _client


def embed_query(text: str) -> list[float]:
    """Embed a search query in the documented gemini-embedding-2 query format."""
    contents = [types.Content(parts=[types.Part(text=f"task: search result | query: {text}")])]
    response = client().models.embed_content(model=config.EMBEDDING_MODEL, contents=contents)
    return response.embeddings[0].values


def to_contents(history: list[dict], message: str) -> list[types.Content]:
    """history items are {"role": "user"|"model", "text": ...}; the new user message goes last."""
    turns = [types.Content(role=h["role"], parts=[types.Part(text=h["text"])]) for h in history]
    return [*turns, types.Content(role="user", parts=[types.Part(text=message)])]


RETRYABLE_CODES = (429, 500, 502, 503, 504)


def chat_models() -> list[str]:
    """The configured model first, then the fallbacks (without duplicates)."""
    return list(dict.fromkeys([config.CHAT_MODEL, *config.CHAT_FALLBACK_MODELS]))


def with_fallback(call):
    """Run call(model) on each model in turn; move on only for overload/quota/server errors (429/5xx)."""
    models = chat_models()
    for i, model in enumerate(models):
        try:
            return call(model)
        except errors.APIError as e:
            if (e.code or 0) not in RETRYABLE_CODES or i == len(models) - 1:
                raise
            log.warning("model %s failed with HTTP %s; falling back to %s", model, e.code, models[i + 1])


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
        except errors.APIError as e:
            if started or (e.code or 0) not in RETRYABLE_CODES or i == len(models) - 1:
                raise
            log.warning("model %s failed with HTTP %s; falling back to %s", model, e.code, models[i + 1])
