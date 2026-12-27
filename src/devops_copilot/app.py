"""FastAPI app: the DevOps Copilot assistant API and web UI.

    POST /chat                      SSE stream: routed answer (docs RAG / web search / code / files / general)
    POST /upload                    attach a PDF, DOCX, text or code file to a conversation
    GET  /conversations[/{id}]      saved conversations;  DELETE /conversations/{id}
    POST /diagnose                  SSE stream: root cause of a failed CI log, file or Actions run
    POST /analyze                   GitHub Actions workflow analysis (actionlint + zizmor + WorkflowTrim + diff)
    GET  /health, GET /ready        process is up; database and docs index status
    GET  /                          static frontend

Conversations belong to a random anonymous owner cookie (no accounts): another browser gets 404 for them.

Every /chat, /upload, /diagnose and /analyze request ends with one JSON log line (route, latency, status, chunks retrieved,
citation_ok, tokens when the API reported them). User messages, file contents and the API key are never logged.
"""

import asyncio
import base64
import binascii
import json
import logging
import re
import secrets
import sqlite3
import time
from collections import deque
from collections.abc import Iterator
from contextlib import asynccontextmanager
from typing import Literal

from fastapi import FastAPI, HTTPException, Path, Request, Response
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from google.genai import errors as genai_errors
from pydantic import BaseModel, Field, field_validator, model_validator

from devops_copilot import (
    analyze,
    assistant,
    chat,
    config,
    connect,
    diagnose,
    files,
    gemini,
    ghlogs,
    metrics,
    netguard,
    retrieval,
    router,
    store,
)
from devops_copilot.errors import ProviderError

log = logging.getLogger("devops_copilot")
RATE_LIMITED_ROUTES = ("/chat", "/analyze", "/upload", "/diagnose")
ID_PATTERN = r"^[A-Za-z0-9_-]{1,64}$"
MAX_BODY_BYTES = 1024 * 1024  # JSON bodies other than uploads
MAX_UPLOAD_BODY_BYTES = config.MAX_UPLOAD_BYTES * 4 // 3 + 4096  # base64 overhead
MAX_DIAGNOSE_BODY_BYTES = config.MAX_LOG_CHARS * 4 + 512 * 1024  # UTF-8 plus the workflow and JSON escapes
MAX_FILES_PER_CONVERSATION = 10
OWNER_COOKIE = "dc_owner"
OWNER_COOKIE_RE = re.compile(r"^[A-Za-z0-9_-]{43}$")  # secrets.token_urlsafe(32)
OWNER_COOKIE_MAX_AGE = 365 * 86400
NO_COOKIE_ROUTES = ("/health", "/ready", "/metrics")  # polled by monitors, never by a browser that owns chats
CSP = (
    "default-src 'self'; script-src 'self' 'unsafe-inline'; style-src 'self' 'unsafe-inline'; "
    "img-src 'self' data:; connect-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'"
)


class JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        fields = getattr(record, "fields", None) or {"message": record.getMessage()}
        return json.dumps({"ts": self.formatTime(record), "level": record.levelname, **fields})


def configure_logging() -> None:
    handler = logging.StreamHandler()
    handler.setFormatter(JsonFormatter())
    log.handlers = [handler]
    log.setLevel(logging.INFO)
    log.propagate = False


def log_request(route: str, status: int, started: float, stats: dict) -> None:
    fields = {"route": route, "status": status, "latency_ms": round((time.perf_counter() - started) * 1000), **stats}
    if "route" in stats:  # the assistant route (docs/web/...) must not overwrite the HTTP route
        fields["route"], fields["assistant_route"] = route, stats["route"]
    log.info("request", extra={"fields": fields})
    metrics.observe(route, status, time.perf_counter() - started, stats)


class RateLimiter:
    """Sliding-window limit of RATE_LIMIT_PER_MINUTE requests per client IP. Idle clients are forgotten once a minute."""

    WINDOW_SECONDS = 60

    def __init__(self):
        self._hits: dict[str, deque[float]] = {}
        self._next_sweep = 0.0

    def _sweep(self, now: float) -> None:
        idle = [ip for ip, window in self._hits.items() if not window or now - window[-1] >= self.WINDOW_SECONDS]
        for ip in idle:
            del self._hits[ip]
        self._next_sweep = now + self.WINDOW_SECONDS

    def allow(self, ip: str, now: float) -> bool:
        if now >= self._next_sweep:
            self._sweep(now)
        window = self._hits.setdefault(ip, deque())
        while window and now - window[0] >= self.WINDOW_SECONDS:
            window.popleft()
        if len(window) >= config.RATE_LIMIT_PER_MINUTE:
            return False
        window.append(now)
        return True


PURGE_INTERVAL_SECONDS = 3600


def _purge(database: store.ConversationStore) -> None:
    purged = database.purge_older_than(config.CONVERSATION_RETENTION_DAYS, time.time())
    if purged:
        log.info("purged", extra={"fields": {"conversations_purged": purged}})


async def _retention(database: store.ConversationStore, stop: asyncio.Event) -> None:
    while not stop.is_set():
        try:
            await asyncio.wait_for(stop.wait(), timeout=PURGE_INTERVAL_SECONDS)
        except TimeoutError:
            try:
                await asyncio.to_thread(_purge, database)
            except sqlite3.Error:
                log.warning("Conversation retention failed. Will retry next interval.")


@asynccontextmanager
async def lifespan(app: FastAPI):
    configure_logging()
    app.state.retriever = retrieval.Retriever(config.CHROMA_DIR, config.BM25_PATH)
    app.state.sessions = chat.Sessions()
    app.state.rate_limiter = RateLimiter()
    app.state.store = store.ConversationStore(config.ASSISTANT_DB)
    _purge(app.state.store)
    stop = asyncio.Event()
    task = asyncio.create_task(_retention(app.state.store, stop))
    try:
        yield
    finally:
        stop.set()
        await task


app = FastAPI(title="DevOps Copilot", lifespan=lifespan)


app.include_router(connect.router)


def client_ip(request: Request) -> str:
    """The rate-limit key; forwarded headers count only when they come from a configured proxy."""
    peer = request.client.host if request.client else None
    return netguard.client_address(peer, request.headers.getlist("x-forwarded-for"), config.TRUSTED_PROXIES)


def is_https(request: Request) -> bool:
    peer = request.client.host if request.client else None
    if netguard.from_trusted_proxy(peer, config.TRUSTED_PROXIES):
        forwarded = request.headers.get("x-forwarded-proto", "").rsplit(",", 1)[-1].strip().lower()
        if forwarded:
            return forwarded == "https"
    return request.url.scheme == "https"


def body_limit(path: str) -> int:
    return {"/upload": MAX_UPLOAD_BODY_BYTES, "/diagnose": MAX_DIAGNOSE_BODY_BYTES}.get(path, MAX_BODY_BYTES)


def owner_store(request: Request) -> store.OwnerStore:
    """The conversations of the browser that sent this request."""
    return app.state.store.scoped(store.owner_key(request.state.owner))


def writable_store(request: Request, conversation_id: str) -> store.OwnerStore:
    """The caller's store, or 404 when the conversation id belongs to someone else."""
    owned = owner_store(request)
    if not owned.available(conversation_id):
        raise HTTPException(404, "Conversation not found.")
    return owned


# Added before `guard`, so it runs inside it: an error raised while reading the body must not cross guard's task group,
# which would wrap it and turn the 413 into a 400.
app.add_middleware(netguard.BodyLimit, limit_for=body_limit)


@app.middleware("http")
async def guard(request: Request, call_next):
    """Body-size limit, per-IP rate limit and security headers."""
    path = request.url.path
    declared = request.headers.get("content-length", "")
    if declared.isdigit() and int(declared) > body_limit(path):
        return JSONResponse({"detail": netguard.BODY_TOO_LARGE}, status_code=413)
    if (path in RATE_LIMITED_ROUTES or path.startswith("/github/")) and not app.state.rate_limiter.allow(
        client_ip(request), time.time()
    ):
        log_request(path, 429, time.perf_counter(), {})
        detail = f"Rate limit exceeded: at most {config.RATE_LIMIT_PER_MINUTE} requests per minute per IP. Try again shortly."
        return JSONResponse({"detail": detail}, status_code=429)
    cookie = request.cookies.get(OWNER_COOKIE, "")
    known = bool(OWNER_COOKIE_RE.match(cookie))
    request.state.owner = cookie if known else secrets.token_urlsafe(32)
    response = await call_next(request)
    if not known and path not in NO_COOKIE_ROUTES:
        response.set_cookie(
            OWNER_COOKIE,
            request.state.owner,
            max_age=OWNER_COOKIE_MAX_AGE,
            httponly=True,
            samesite="lax",
            secure=is_https(request),
        )
    if path.startswith("/github/"):
        response.headers["Cache-Control"] = "no-store"
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["X-Frame-Options"] = "DENY"
    response.headers["Referrer-Policy"] = "no-referrer"
    response.headers["Content-Security-Policy"] = CSP
    return response


class ChatRequest(BaseModel):
    session_id: str = Field(pattern=ID_PATTERN)
    message: str = Field(max_length=config.MAX_MESSAGE_CHARS)
    mode: Literal["auto", "docs", "web", "general", "code"] = "auto"
    file_ids: list[str] = Field(default_factory=list, max_length=config.MAX_FILES_PER_MESSAGE)

    @field_validator("message")
    @classmethod
    def not_blank(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("must not be blank")
        return value


class AnalyzeRequest(BaseModel):
    yaml_text: str = Field(max_length=config.MAX_MESSAGE_CHARS)

    @field_validator("yaml_text")
    @classmethod
    def not_blank(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("must not be blank")
        return value


class UploadRequest(BaseModel):
    session_id: str = Field(pattern=ID_PATTERN)
    filename: str = Field(min_length=1, max_length=255)
    content_b64: str = Field(min_length=1, max_length=MAX_UPLOAD_BODY_BYTES)


class DiagnoseRequest(BaseModel):
    """One input: a pasted log, an uploaded file or an Actions run URL. A workflow file is optional and allows a patch."""

    session_id: str = Field(pattern=ID_PATTERN)
    text: str | None = Field(default=None, max_length=config.MAX_LOG_CHARS)
    file_id: str | None = Field(default=None, pattern=ID_PATTERN)
    compare: bool = True
    url: str | None = Field(default=None, max_length=500)
    workflow: str | None = Field(default=None, max_length=diagnose.MAX_WORKFLOW_CHARS)
    note: str = Field(default="", max_length=2000)
    use_llm: bool = True

    @model_validator(mode="after")
    def exactly_one_input(self):
        if sum(bool(v and v.strip()) for v in (self.text, self.file_id, self.url)) != 1:
            raise ValueError("send exactly one of text, file_id or url")
        return self


def describe_failure(exc: Exception) -> str:
    """A safe, actionable message for a failure that happened after the SSE response started."""
    if isinstance(exc, genai_errors.APIError):
        code = exc.code or 0
        if code == 429:
            return "The Gemini API rate limit or daily quota was reached. Wait a minute, or until the quota resets, then retry."
        if code in (401, 403):
            return "Gemini rejected the API key. Replace GEMINI_API_KEY and restart the server."
        if code >= 500:
            return f"Gemini is temporarily unavailable (HTTP {code}). Please retry in a moment."
        return f"Gemini rejected the request (HTTP {code})."
    if isinstance(exc, ghlogs.LogFetchError):
        return str(exc)
    if isinstance(exc, ProviderError):
        if exc.code == 429:
            return f"Every configured AI provider is out of quota or rate-limited (last: {exc}). Retry later, or add GROQ_API_KEY / run Ollama as a fallback."
        return f"No AI provider could answer (last: {exc}). Retry, or check GEMINI_API_KEY / GROQ_API_KEY and that Ollama is running."
    if isinstance(exc, gemini.TIMEOUT_ERRORS):
        return "Gemini did not respond in time (all models timed out). Please retry in a moment."
    if isinstance(exc, gemini.TRANSPORT_ERRORS):
        return "Could not reach the Gemini API (network error). Check the internet connection and retry."
    return "Response generation failed. Check the server console; if Gemini returned 401, replace GEMINI_API_KEY and restart the server."


def sse(events: Iterator[dict], route: str, started: float, stats: dict) -> Iterator[str]:
    try:
        for event in events:
            payload = {k: v for k, v in event.items() if k != "event"}
            if event["event"] == "done" and stats.get("provider_notice"):  # a fallback provider answered
                payload["notice"] = " ".join(filter(None, [payload.get("notice"), stats["provider_notice"]]))
            yield f"event: {event['event']}\ndata: {json.dumps(payload)}\n\n"
    except Exception as e:  # noqa: BLE001 - streaming needs a safe client-visible failure event
        # Headers are already sent for an SSE response; report a safe, actionable event
        # instead of silently closing the stream and leaving the UI stuck on its spinner.
        stats["error"] = f"{type(e).__name__}:{getattr(e, 'code', '')}"
        log_request(route, 502, started, stats)
        yield "event: error\ndata: " + json.dumps({"message": describe_failure(e)}) + "\n\n"
    else:
        log_request(route, 200, started, stats)


def run_analysis(yaml_text: str, started: float) -> dict:
    try:
        return analyze.analyze(yaml_text)
    except ValueError as e:
        log_request("/analyze", 400, started, {})
        raise HTTPException(status_code=400, detail=str(e)) from e
    except NotImplementedError as e:
        log_request("/analyze", 501, started, {})
        raise HTTPException(status_code=501, detail=str(e)) from e


def analysis_events(result: dict, message: str, stats: dict) -> Iterator[dict]:
    """Stream the explanation; the done event also carries the tool output for the diff view."""
    for event in analyze.explain(result, message, app.state.retriever, stats):
        if event["event"] == "done":
            event["analysis"] = result
        yield event


@app.get("/")
def index():
    # no-cache: browsers revalidate (ETag) so a UI update is picked up instead of a heuristically cached copy
    return FileResponse(config.STATIC_DIR / "index.html", headers={"Cache-Control": "no-cache"})


@app.get("/health")
def health():
    return {"status": "ok"}


@app.get("/ready")
def ready():
    """503 only when the app cannot serve chats at all. Without a docs index it still works, so that is "degraded"."""
    index_status = app.state.retriever.status()
    try:
        app.state.store.ping()
    except sqlite3.Error:
        return JSONResponse({"status": "unavailable", "database": "error", "docs_index": index_status}, status_code=503)
    status = "ready" if index_status["state"] == "ready" else "degraded"
    return {"status": status, "database": "ok", "docs_index": index_status}


@app.get("/metrics", include_in_schema=False)
def get_metrics(request: Request):
    """For Prometheus. 404 without the token, so that a scan does not learn that the endpoint exists."""
    if not metrics.allowed(request.headers.get("authorization", "")):
        raise HTTPException(404)
    body, content_type = metrics.render(app.state.retriever.status()["chunks"])
    return Response(body, media_type=content_type)


@app.post("/chat")
def post_chat(req: ChatRequest, request: Request):
    started = time.perf_counter()
    conversations = writable_store(request, req.session_id)
    stats: dict = {}
    message, removed = assistant.clean_message(req.message, stats)
    around, yaml_text = diagnose.split_workflow(message) if req.mode == "auto" else ("", None)
    # A workflow pasted together with its error is a failure to diagnose, not a file to review.
    if yaml_text is not None and not router.is_failure(around):
        stats["route"] = "workflow"
        state = {"route": "workflow", "route_reason": "workflow YAML detected", "redaction_notice": removed}
        events = analysis_events(run_analysis(yaml_text, started), message, stats)
        events = assistant.persist_events(conversations, req.session_id, message, events, state)
    else:
        events = assistant.run_turn(
            conversation_id=req.session_id,
            message=req.message,
            mode=req.mode,
            file_ids=req.file_ids,
            retriever=app.state.retriever,
            store=conversations,
            stats=stats,
        )
    return StreamingResponse(sse(events, "/chat", started, stats), media_type="text/event-stream")


class LatestRequest(BaseModel):
    session_id: str = Field(pattern=ID_PATTERN)
    repo: str = Field(pattern=r"^[a-zA-Z0-9_-]+/[a-zA-Z0-9_.-]+$", max_length=150)


@app.post("/github/latest")
def github_latest(req: LatestRequest, request: Request):
    started = time.perf_counter()
    access = connect.token(request)
    conversations = writable_store(request, req.session_id)
    stats: dict = {}
    try:
        ref = connect.latest(access, req.repo)
        loaded = diagnose.from_url(ref, access=access)
    except ghlogs.LogFetchError as e:
        raise HTTPException(e.status, str(e)) from e
    except (KeyError, ValueError, TypeError, AttributeError):
        raise HTTPException(502, "Unexpected GitHub response.") from None
    events = assistant.diagnose_turn(
        req.session_id, lambda: loaded, "Latest failed GitHub run", False, app.state.retriever, conversations, stats
    )
    return StreamingResponse(sse(events, "/github/latest", started, stats), media_type="text/event-stream")


@app.post("/diagnose")
def post_diagnose(req: DiagnoseRequest, request: Request):
    started = time.perf_counter()
    stats: dict = {}
    conversations = writable_store(request, req.session_id)
    if req.file_id:
        found = conversations.get_files(req.session_id, [req.file_id])
        if not found:
            raise HTTPException(404, "File not found.")
        source = {"kind": "file", "name": found[0]["name"]}
        loaded = diagnose.Request(found[0]["text"], req.workflow, req.note, source)
    elif req.url:
        try:
            loaded = diagnose.from_url(ghlogs.parse_url(req.url), req.note, compare=req.compare)
        except ghlogs.LogFetchError as e:
            log_request("/diagnose", e.status, started, {"error": "LogFetchError"})
            raise HTTPException(e.status, str(e)) from e
        loaded.workflow = req.workflow or loaded.workflow
    else:
        loaded = diagnose.Request(req.text or "", req.workflow, req.note)
    events = assistant.diagnose_turn(
        req.session_id, lambda: loaded, "Diagnose failure mode", req.use_llm, app.state.retriever, conversations, stats
    )
    return StreamingResponse(sse(events, "/diagnose", started, stats), media_type="text/event-stream")


@app.post("/upload")
def post_upload(req: UploadRequest, request: Request):
    started = time.perf_counter()
    conversations = writable_store(request, req.session_id)
    if conversations.count_files(req.session_id) >= MAX_FILES_PER_CONVERSATION:
        log_request("/upload", 400, started, {})
        raise HTTPException(400, f"At most {MAX_FILES_PER_CONVERSATION} files per conversation. Start a new chat.")
    try:
        data = base64.b64decode(req.content_b64, validate=True)
    except (binascii.Error, ValueError) as e:
        log_request("/upload", 400, started, {})
        raise HTTPException(400, "The file content is not valid base64.") from e
    try:
        extracted = files.extract(req.filename, data)
    except files.FileError as e:
        log_request("/upload", 400, started, {})
        raise HTTPException(400, str(e)) from e
    file_id = conversations.add_file(req.session_id, extracted, time.time())
    facts = {"file_kind": extracted.kind, "file_chars": extracted.chars, "redacted": extracted.redacted}
    log_request("/upload", 200, started, facts)
    return {
        "file_id": file_id,
        "name": extracted.name,
        "kind": extracted.kind,
        "chars": extracted.chars,
        "truncated": extracted.truncated,
        "redacted": extracted.redacted,
    }


@app.get("/conversations")
def list_conversations(request: Request):
    return {"conversations": owner_store(request).list_conversations()}


@app.get("/conversations/{conversation_id}")
def get_conversation(request: Request, conversation_id: str = Path(pattern=ID_PATTERN)):
    found = owner_store(request).get_conversation(conversation_id)
    if found is None:
        raise HTTPException(404, "Conversation not found.")
    return found


@app.delete("/conversations/{conversation_id}")
def delete_conversation(request: Request, conversation_id: str = Path(pattern=ID_PATTERN)):
    if not owner_store(request).delete(conversation_id):
        raise HTTPException(404, "Conversation not found.")
    return {"deleted": conversation_id}


@app.post("/analyze")
def post_analyze(req: AnalyzeRequest):
    started = time.perf_counter()
    stats: dict = {}
    result = run_analysis(req.yaml_text, started)
    stats["redacted"] = result["redacted"]
    explanation = []
    done: dict = {"sources": [], "citation_ok": True}
    try:
        for event in analyze.explain(result, "Analyze this workflow.", app.state.retriever, stats):
            if event["event"] == "delta":
                explanation.append(event["text"])
            else:
                done = event
    except Exception as e:  # return a safe message instead of a bare 500
        stats["error"] = f"{type(e).__name__}:{getattr(e, 'code', '')}"
        log_request("/analyze", 502, started, stats)
        raise HTTPException(status_code=502, detail=describe_failure(e)) from e
    log_request("/analyze", 200, started, stats)
    return {
        **result,
        "explanation": "".join(explanation),
        "sources": done["sources"],
        "citation_ok": done["citation_ok"],
    }
