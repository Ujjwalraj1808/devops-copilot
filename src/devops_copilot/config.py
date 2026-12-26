"""Project configuration."""

import os
from pathlib import Path

from devops_copilot import netguard

# Model IDs checked against ai.google.dev docs on 2026-10-18 (both listed there).
CHAT_MODEL = os.environ.get("CHAT_MODEL") or "gemini-3.8-flash"
# Tried in order when CHAT_MODEL answers 429/5xx (e.g. "high demand" 503). Comma-separated override: CHAT_FALLBACK_MODELS.
# Free-tier quota is per model per day: the Flash models allow 20 requests, the Flash-Lite ones 500 (AI Studio rate-limit
# page, 2026-12-08), so the Lite models keep Gemini answering after the Flash quota is used up.
CHAT_FALLBACK_MODELS = tuple(
    m.strip()
    for m in (
        os.environ.get("CHAT_FALLBACK_MODELS") or "gemini-3.6-flash,gemini-3.5-flash-lite,gemini-3.1-flash-lite"
    ).split(",")
    if m.strip()
)
# Small model for the follow-up rewrite (turning "and the max?" into a standalone question): it is tried first for that
# call so the rewrite does not spend the main model's 20-a-day free quota.
REWRITE_MODEL = os.environ.get("REWRITE_MODEL") or "gemini-3.5-flash-lite"
# A model that answered 429 is tried last until the API's retryDelay has passed (this value when the error has none).
QUOTA_COOLDOWN_SECONDS = int(os.environ.get("QUOTA_COOLDOWN_SECONDS") or 3600)
EMBEDDING_MODEL = "gemini-embedding-2"

# --- LLM provider chain (see providers.py). Tried in order; unconfigured ones (no key) are skipped. ---
LLM_PROVIDERS = tuple(
    p.strip().lower() for p in (os.environ.get("LLM_PROVIDERS") or "gemini,groq,ollama").split(",") if p.strip()
)
# Groq: free API key from console.groq.com, OpenAI-compatible endpoint. The model is configurable because Groq's
# catalogue changes; list yours with GET https://api.groq.com/openai/v1/models.
GROQ_BASE_URL = os.environ.get("GROQ_BASE_URL") or "https://api.groq.com/openai/v1"
GROQ_MODEL = os.environ.get("GROQ_MODEL") or "qwen/qwen3.8-27b"
GROQ_TIMEOUT_SECONDS = int(os.environ.get("GROQ_TIMEOUT_SECONDS") or 60)
# Ollama: local models, no key, no quota. In Docker use http://host.docker.internal:11434/v1 (set in compose).
OLLAMA_BASE_URL = os.environ.get("OLLAMA_BASE_URL") or "http://localhost:11434/v1"
OLLAMA_MODEL = os.environ.get("OLLAMA_MODEL") or "llama3.2:3b"
OLLAMA_TIMEOUT_SECONDS = int(os.environ.get("OLLAMA_TIMEOUT_SECONDS") or 300)  # CPU-only laptops are slow
# After a provider fails, try it last for this long (it is still tried if everything else fails too).
PROVIDER_COOLDOWN_SECONDS = int(os.environ.get("PROVIDER_COOLDOWN_SECONDS") or 120)
# All models and providers of one call together, until its first text arrives. Long enough for the slowest measured local
# answer (Ollama on a CPU-only laptop: 166 s) after a failed Gemini attempt; without it the timeouts add up to 460 s.
LLM_BUDGET_SECONDS = int(os.environ.get("LLM_BUDGET_SECONDS") or 240)
# Per-request timeout for Gemini calls; a timeout counts like a 503 and moves on to the next fallback model.
GEMINI_TIMEOUT_SECONDS = int(os.environ.get("GEMINI_TIMEOUT_SECONDS") or 25)
# SDK-level attempts per call. 1 = no hidden retries: an overloaded model hands over at once to the next Gemini model
# and then to Groq / Ollama (measured 2026-12-08: 3 attempts x 60 s made one answer take 176 s).
GEMINI_RETRY_ATTEMPTS = int(os.environ.get("GEMINI_RETRY_ATTEMPTS") or 1)
# Texts per embed_content request. The docs state no per-request cap; confirm on the
# first real ingest and lower this if the API rejects the request size.
EMBED_BATCH_SIZE = 100
EMBED_MAX_ATTEMPTS = 8  # per batch, on 429 / 5xx (the free tier allows 100 embed requests per minute)

DOCS_DIR = Path("docs_source")
SOURCES = ("github_actions", "docker", "aws")
AWS_URLS_FILE = "urls.json"  # inside DOCS_DIR/aws: {"relative/path.md": "https://..."}

STATIC_DIR = Path(__file__).parent / "static"
RATE_LIMIT_PER_MINUTE = 20  # per client IP, on /chat, /analyze and /upload
# Reverse proxies (addresses or CIDR ranges) whose X-Forwarded-For / X-Forwarded-Proto headers are believed. Empty: none.
TRUSTED_PROXIES = netguard.parse_networks(os.environ.get("TRUSTED_PROXIES") or "")
DATA_DIR = Path(os.environ.get("DATA_DIR") or "data")
CHROMA_DIR = DATA_DIR / "chroma"
BM25_PATH = DATA_DIR / "bm25.json"
COLLECTION = "docs"

# Below this best cosine similarity a query counts as "not found". Tuned on the eval questions against the real
# index (2026-12-05): the 5 out-of-docs questions score <= 0.668, in-docs questions with indexed pages >= 0.73.
# Re-check with `python eval/run_eval.py` after a full ingest.
SIMILARITY_THRESHOLD = 0.70

CHUNK_TOKENS = 800
CHUNK_OVERLAP_TOKENS = 100
CHARS_PER_TOKEN = 4  # token count is approximated as len(text) / 4

# --- General assistant: conversations, attachments ---
ASSISTANT_DB = Path(os.environ.get("ASSISTANT_DB") or DATA_DIR / "assistant.db")  # SQLite: conversations, files
CONVERSATION_RETENTION_DAYS = 30  # older conversations are purged at startup and hourly
HISTORY_MESSAGES = 12  # most recent messages sent to the model as context
HISTORY_CHAR_BUDGET = 24_000  # oldest messages are dropped first when the context exceeds this
MAX_UPLOAD_BYTES = 10 * 1024 * 1024  # per attached file
MAX_FILE_CHARS = 60_000  # extracted text kept per file (longer files are truncated, and the user is told)
MAX_FILES_PER_MESSAGE = 3
MAX_PDF_PAGES = 200
MAX_MESSAGE_CHARS = 20_000

# --- CI failure doctor ---
MAX_LOG_CHARS = 1_000_000  # pasted log; larger ones can be uploaded as a file
MAX_REMOTE_LOG_BYTES = 20 * 1024 * 1024  # log fetched from a GitHub Actions run
GITHUB_FETCH_SECONDS = 30  # for all requests of one run together
# A GITHUB_TOKEN may see private repositories, but whoever can open this app would then see their logs. Off by default.
ALLOW_PRIVATE_REPOS = (os.environ.get("ALLOW_PRIVATE_REPOS") or "").lower() in ("1", "true", "yes")
