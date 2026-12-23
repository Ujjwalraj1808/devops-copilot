# CLAUDE.md: DevOps Copilot

Memory for future sessions. Keep it short and true; update it when something here changes.

## Purpose
CI failure doctor and docs-grounded DevOps assistant. Diagnoses failed GitHub Actions logs (`diagnose.py`: redact ->
failing step -> known failures -> docs -> LLM -> checks; rules-only without a key), answers GitHub Actions / Docker questions only from the official docs with
`[n]` citations (hybrid RAG), analyzes pasted GitHub Actions workflows (actionlint + vendored WorkflowTrim,
with a repair diff), and doubles as a general assistant (web search, code help, file Q&A). FastAPI backend + a
single-page SSE UI.

## Stack
Python 3.12 · FastAPI 0.165 / Uvicorn 0.56 · google-genai 3.8 (chat, `gemini-embedding-2`, Google Search grounding) ·
Groq + Ollama via one OpenAI-compatible httpx client · ChromaDB 1.5.9 (embedded PersistentClient) + rank-bm25 ·
SQLite (stdlib) · pypdf, PyYAML, ruamel.yaml · actionlint 1.7.12 (built from source with Go 1.27 in the image, `actionlint-py` for dev).
Tooling: uv (pyproject.toml + uv.lock), ruff (lint + isort + format), mypy, pytest + pytest-cov, pip-audit,
Docker multi-stage, GitHub Actions, Trivy.

## Layout
`src/devops_copilot/` is the package (flat modules); `tests/` (pytest, imports `devops_copilot.*`, helpers imported
across test files, e.g. `from test_chat import FakeGemini`); `eval/` (run_eval.py + questions.jsonl);
`docs_source/` (fetched docs, mostly git-ignored; `aws/` is committed); `data/` (Chroma index, `bm25.json`,
`assistant.db`; git-ignored, bind-mounted in Docker). `tmp/` is old local scratch: git-ignored, never commit it.

Request flow: `app.py` (`/chat` SSE) → workflow YAML? `analyze.py` : `assistant.run_turn` → `router.route`
(regex heuristics) → docs: `chat.chat_turn` (rewrite with history → `retrieval.search` → stream → citation check) |
web: `web.search_answer` (Gemini grounding) | code/files/general: `assistant._llm_events`. All chat text comes from
`providers.stream/generate` (chain); embeddings and grounding call `gemini.py` directly.

## Commands
```bash
python scripts/configure.py                           # keys -> .env (hidden input, live checks, free port)
uv sync                                               # install (uv: pip install uv; on this PC it is at %APPDATA%\Python\Python312\Scripts\uv.exe)
uv run uvicorn devops_copilot.app:app --env-file .env # run locally on :8000
docker compose up --build                             # one-command run (reads .env)
uv run pytest --cov                                   # tests + coverage (floor 85% in pyproject)
uv run ruff check . && uv run ruff format --check . && uv run mypy && uv run actionlint && uv run zizmor --offline .github action.yml
./fetch_docs.sh && uv run python -m devops_copilot.ingest   # (re)build the index; incremental
uv run python -m devops_copilot.index_bundle download|pack   # prebuilt index: get it / write release files to dist/
uv run devops-copilot diagnose LOG|RUN_URL|- [--no-llm] [--json]   # CLI (cli.py); also: analyze FOLDER|FILE|-
uv run devops-copilot-mcp                             # read-only MCP server, stdio (mcp_server.py)
uv run python eval/run_failures.py [--check|--llm]    # failure doctor eval; rules only needs no key
uv run python eval/run_docs.py [--answers]            # vector / BM25 / hybrid, answers; needs GEMINI_API_KEY + index
uv run python eval/run_eval.py                        # first docs eval; needs GEMINI_API_KEY, costs quota
```

## Conventions
- Config only via env vars in `config.py`; secrets only from env/.env (`.env.example` lists all). Never log message
  text, file contents or keys; logs are one JSON line per request (`app.log_request`).
- All system prompts live in `prompts.py` (old names like `chat.SYSTEM_PROMPT` are aliases). `tests/test_prompts.py`
  pins the citation rule, the exact not-found sentence and the injection guard.
- SSE event contract: `{"event": "delta", "text"}`… then `{"event": "done", "sources", "citation_ok", route, notice?}`
  or `{"event": "error", "message"}`. The UI shows `done.notice`.
- Provider chain: fail over only on `providers.FAILOVER_ERRORS` and only before any text was streamed; bugs
  (TypeError etc.) must surface. `usage["provider"]` / `usage["provider_notice"]` flow into stats and the done notice.
- Tests never hit the network: `conftest.py` pins the chain to Gemini only and fakes `gemini.*` / `providers.*`;
  Groq/Ollama are tested with `httpx.MockTransport`. Tests also use a temp `ASSISTANT_DB`.
- `scripts/configure.py` is stdlib-only on purpose (runs before any install). Its HTTP checks must send a
  User-Agent: Groq's Cloudflare blocks urllib's default one with 403 / error 1010 (seen 2026-12-08).
- Behind a proxy set `TRUSTED_PROXIES`; `netguard.client_address` reads X-Forwarded-For from the right.
- Never unpickle: the keyword index is JSON, and the published bundle holds plain data only (Chroma's own files include a
  pickle). A new release needs its URL and SHA-256 in `src/devops_copilot/docs_index.json`.
- `analyze.lint` runs actionlint (errors), zizmor (security) and WorkflowTrim (waste); a missing tool is reported in
  `tools`, never raised. LLM patches are labelled "AI suggestion" and count as verified only without new findings.
- Every user text goes through `redact.redact` before it is routed, saved or sent: chat in `assistant.clean_message`, files in
  `files.extract`, workflows in `analyze.analyze` (`yaml=True` keeps the YAML valid), logs in `diagnose.diagnose`. New
  patterns must be linear; add hostile input to `SPEED` in `tests/test_redact.py`.
- `action.yml` + `scripts/action.sh` run the CLI from this repo. Log text never goes to stdout there (a quoted line could
  act as a workflow command). `actionlint-py` and `mcp` are extras (`cli`, `mcp`), so the Docker image does not have them.
- Say "citations" or "cited sources exist", not "verified citations": code only checks the numbers. Support is estimated by
  an LLM judge in `eval/run_docs.py --answers`.
- The `holdout` logs in `eval/failures/` must stay unseen by the rules. If you write a rule because of one, move that log
  to `dev` and add a new holdout log. CI runs `eval/run_failures.py --check`.
- Metric labels (`metrics.py`) come from fixed lists only.
- Actions are pinned to commit SHAs; Dependabot updates them.
- Commit after each step; never commit `.env`, `tmp/`, `data/`, PDFs.

## Decisions (2026-12-08 modernization, branch `upgrade/modernize`)
- Kept flat modules but moved them into a `src/` package (git mv, history kept); pyproject + uv.lock replace
  requirements*.txt.
- Gemini stays the embedding provider (index built with `gemini-embedding-2`; switching means re-indexing). Groq and
  Ollama are chat-only fallbacks because the user's free Gemini quota/availability was unreliable and they do not want
  paid keys. Ollama default `llama3.2:3b` fits a 16 GB RAM, CPU-only laptop.
- google-genai 3.x uses **httpx2**, whose exceptions are not httpx subclasses: `gemini.TRANSPORT_ERRORS` covers both.
- Docker image drops chromadb's unused `kubernetes`, `onnxruntime`, `tokenizers` (never imported with a
  PersistentClient + own embeddings) and the base image's pip: 880 MB → 624 MB, Python CVEs 10 → 4.
- The first GitHub CI run (2026-12-08) failed Trivy: 7 fixable HIGH in Debian (openssl, zstd) and 24 in the actionlint
  release binary (built with Go 1.26.1). Fix: `apt-get upgrade` in the runtime stage and a `golang:1.27-trixie` stage
  that `go install`s actionlint 1.7.12 → 0 fixable HIGH/CRITICAL; image 638 MB. Rebuild with `--pull` when Trivy flags
  new OS fixes.
- Compose binds `127.0.0.1:${PORT:-8000}` (reverse proxy in front, see DEPLOY.md) and mounts `docs_source`
  read-only. On this PC port 8000 is used by another project's container (ai-weather-forecast-app), so run
  `PORT=8010 docker compose up --build`.
- Gemini fails fast (`GEMINI_TIMEOUT_SECONDS=25`, `GEMINI_RETRY_ATTEMPTS=1`) and a failed provider is tried last for
  `PROVIDER_COOLDOWN_SECONDS=120`. Measured: 176 s per answer before; 33–78 s while Gemini failed; 4 s with cool-down.
- Gemini free quota is per model per day (AI Studio rate-limit page, project "Devops Copilot", 2026-12-08): Flash models
  20 requests/day, Flash-Lite 500, `gemini-embedding-2` 1,000/day and 30K tokens/min. It resets daily (midnight Pacific);
  it only looked like it "never came back" because 20/day goes fast (rewrite + answer per question, and the old 3 SDK
  retries). So the fallback list ends with `gemini-3.5-flash-lite,gemini-3.1-flash-lite`, and a 429 parks that model
  (tried last) for the API's `retryDelay` (`gemini._quota_until`). Verified live: Flash 429 → Lite answered; next
  call 0.9 s. Further quota savers: the follow-up rewrite runs only when the message is short (<= 6 words) or
  refers back (`chat.needs_rewrite`) and tries `REWRITE_MODEL` (Flash-Lite) first (`providers.generate(light=True)`);
  query embeddings are cached in memory (last 256, `gemini._embed_cache`). The user's other key (project "ujjwalraj-portfolio") has its own separate quota.
- Groq default `qwen/qwen3.8-27b`: same citation result as `openai/gpt-oss-120b` with ~2.4x fewer output tokens
  (gpt-oss spends hidden reasoning tokens), so the free quota lasts longer.

## Known issues / pending
- chromadb 1.5.9 has 4 advisories (PYSEC-2026-311, -3813, -3814, -3815) with no fixed release. They concern the Chroma
  HTTP server/auth, which this app never runs; CI ignores exactly these IDs. Re-check on each chromadb release.
- orjson 3.13.0 has 4 advisories (PYSEC-2026-4403, -4404, -4405, -4406) with no fixed release (2026-12-14). orjson is
  pulled in only by chromadb, which imports it only in its HTTP client/server modules; CI ignores exactly these IDs.
  Re-check on each orjson release.
- Local index is complete: 2,221 chunks from 497 pages (2026-12-15). Until then 121 chunks, including the whole
  Dockerfile reference, were missing and 3 eval questions missed because of it. After `fetch_docs.sh`, re-run
  `python -m devops_copilot.ingest` and check that every chunk got embedded before trusting an eval run.
- `eval/run_eval.py` was run on 2026-12-15 (results in `eval/results.md`); `SIMILARITY_THRESHOLD = 0.70` was tuned on
  the partial index and has not been re-tuned.
- On 2026-12-08 Gemini returned 503/timeouts all afternoon and then 429 (free daily quota used up). `LLM_BUDGET_SECONDS`
  (`timelimit.py`) now limits the search for a provider; it applies per LLM call, so a rewrite plus an answer has two.
- Groq free tier returns 429 after a few quick docs questions (each sends ~4,100 prompt tokens); Ollama then answers.
- Ollama `llama3.2:3b` on this CPU-only laptop: 53–166 s per docs answer and it ignores the `[n]` citation format
  (UI shows the citation warning). A larger local model would cite better but be slower.
- A freshly started process has no cool-down state, so its first request still waits for Gemini's timeout.
- Groq default `qwen/qwen3.8-27b` verified live on 2026-12-08 (`llama-3.3-70b-versatile` was not offered to the key). Groq's catalogue changes; check `GET /openai/v1/models` if Groq calls fail with 404.
- No accounts: chats belong to the `dc_owner` cookie (only its SHA-256 is stored, `store.OwnerStore`); chats from before
  that have an empty owner and stay hidden. In-memory rate limiter and docs sessions (single process).
- Repo: https://github.com/Ujjwalraj1808/devops-copilot (public, `main`). CI green since `93da6ba`: 132 s total, one
  run (lint 23 s, test 30 s, audit 13 s, docker 129 s; jobs run in parallel).
