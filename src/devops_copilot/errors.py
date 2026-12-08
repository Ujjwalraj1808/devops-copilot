"""Exceptions shared across the LLM provider modules (kept separate to avoid import cycles)."""


class ProviderError(RuntimeError):
    """An LLM provider could not answer. The message is safe to log and show: it never contains a key.

    code: HTTP status when the provider returned one, else None (missing key, unreachable, timeout).
    """

    def __init__(self, provider: str, message: str, code: int | None = None):
        super().__init__(f"{provider}: {message}")
        self.provider = provider
        self.code = code
