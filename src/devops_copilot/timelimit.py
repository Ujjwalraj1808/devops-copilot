"""One time budget for all models and providers that are tried for an answer.

Every provider has its own timeout, and up to four Gemini models, Groq and Ollama can fail one after the other. The
budget covers that whole search for an answer. It ends when the first text arrives: a slow local model that is writing is
not cut off. The deadline is a context variable, so it must be set and used within one step of a generator (Starlette
runs each step in its own copy of the context).
"""

import time
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar

MIN_TIMEOUT_SECONDS = 5.0  # a call that is started gets at least this long
_deadline: ContextVar[float | None] = ContextVar("deadline", default=None)


@contextmanager
def until(deadline: float) -> Iterator[None]:
    token = _deadline.set(deadline)
    try:
        yield
    finally:
        _deadline.reset(token)


def expired() -> bool:
    deadline = _deadline.get()
    return deadline is not None and time.monotonic() >= deadline


def cap(timeout: float) -> float:
    """The timeout of one call: its own, or what is left of the budget."""
    deadline = _deadline.get()
    if deadline is None:
        return timeout
    return min(timeout, max(deadline - time.monotonic(), MIN_TIMEOUT_SECONDS))
