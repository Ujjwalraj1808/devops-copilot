"""Project configuration."""

import os
from pathlib import Path

# Model IDs checked against ai.google.dev docs on 2026-10-18 (both listed there).
CHAT_MODEL = os.environ.get("CHAT_MODEL") or "gemini-3.8-flash"
# Tried in order when CHAT_MODEL answers 429/5xx (e.g. "high demand" 503). Comma-separated override: CHAT_FALLBACK_MODELS.
CHAT_FALLBACK_MODELS = tuple(
    m.strip()
    for m in (os.environ.get("CHAT_FALLBACK_MODELS") or "gemini-3.6-flash,gemini-3.5-flash").split(",")
    if m.strip()
)
EMBEDDING_MODEL = "gemini-embedding-2"
# Per-request timeout for Gemini calls; a timeout counts like a 503 and moves on to the next fallback model.
GEMINI_TIMEOUT_SECONDS = int(os.environ.get("GEMINI_TIMEOUT_SECONDS") or 60)
# Texts per embed_content request. The docs state no per-request cap; confirm on the
# first real ingest and lower this if the API rejects the request size.
EMBED_BATCH_SIZE = 100
EMBED_MAX_ATTEMPTS = 8  # per batch, on 429 / 5xx (the free tier allows 100 embed requests per minute)

DOCS_DIR = Path("docs_source")
SOURCES = ("github_actions", "docker", "aws")
AWS_URLS_FILE = "urls.json"  # inside DOCS_DIR/aws: {"relative/path.md": "https://..."}

STATIC_DIR = Path(__file__).parent / "static"
RATE_LIMIT_PER_MINUTE = 20  # per client IP, on /chat and /analyze
DATA_DIR = Path("data")
CHROMA_DIR = DATA_DIR / "chroma"
BM25_PATH = DATA_DIR / "bm25.pkl"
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
CONVERSATION_RETENTION_DAYS = 30  # older conversations are purged at startup
HISTORY_MESSAGES = 12  # most recent messages sent to the model as context
HISTORY_CHAR_BUDGET = 24_000  # oldest messages are dropped first when the context exceeds this
MAX_UPLOAD_BYTES = 10 * 1024 * 1024  # per attached file
MAX_FILE_CHARS = 60_000  # extracted text kept per file (longer files are truncated, and the user is told)
MAX_FILES_PER_MESSAGE = 3
MAX_PDF_PAGES = 200
MAX_MESSAGE_CHARS = 20_000
