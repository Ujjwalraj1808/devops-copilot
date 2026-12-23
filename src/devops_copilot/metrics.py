"""Prometheus metrics. Labels come from fixed lists in our own code, never from user input, logs or addresses."""

import hmac
import os

from prometheus_client import CONTENT_TYPE_LATEST, CollectorRegistry, Counter, Gauge, Histogram, generate_latest

REGISTRY = CollectorRegistry()
REQUESTS = Counter("copilot_requests", "Requests by route and status.", ["route", "status"], registry=REGISTRY)
SECONDS = Histogram(
    "copilot_request_seconds",
    "Time until the answer was complete.",
    ["route"],
    buckets=(0.1, 0.5, 1, 2, 5, 10, 20, 40, 80, 160, 320),
    registry=REGISTRY,
)
ANSWERS = Counter("copilot_llm_answers", "Answers by the provider that gave them.", ["provider"], registry=REGISTRY)
FAILOVERS = Counter("copilot_llm_failovers", "Answers that the first provider could not give.", registry=REGISTRY)
TOKENS = Counter("copilot_llm_tokens", "Tokens reported by the providers.", ["kind"], registry=REGISTRY)
DIAGNOSES = Counter(
    "copilot_diagnoses", "Diagnoses by known failure (none: no rule matched).", ["rule"], registry=REGISTRY
)
REDACTIONS = Counter("copilot_redacted_secrets", "Secrets removed from user input.", registry=REGISTRY)
CHUNKS = Gauge("copilot_docs_index_chunks", "Chunks in the docs index.", registry=REGISTRY)


def observe(route: str, status: int, seconds: float, stats: dict) -> None:
    REQUESTS.labels(route, status).inc()
    if status == 200:
        SECONDS.labels(route).observe(seconds)
    if stats.get("provider"):
        ANSWERS.labels(stats["provider"]).inc()
        FAILOVERS.inc(1 if stats.get("provider_notice") else 0)
    for kind in ("prompt_tokens", "output_tokens"):
        TOKENS.labels(kind.removesuffix("_tokens")).inc(stats.get(kind) or 0)
    if "known_failure" in stats:
        DIAGNOSES.labels(stats["known_failure"] or "none").inc()
    REDACTIONS.inc(stats.get("redacted") or 0)


def allowed(authorization: str) -> bool:
    """The endpoint exists only when METRICS_TOKEN is set, and only for callers that send it as a bearer token."""
    token = os.environ.get("METRICS_TOKEN") or ""
    return bool(token) and hmac.compare_digest(authorization.encode(), f"Bearer {token}".encode())


def render(chunks: int) -> tuple[bytes, str]:
    CHUNKS.set(chunks)
    return generate_latest(REGISTRY), CONTENT_TYPE_LATEST
