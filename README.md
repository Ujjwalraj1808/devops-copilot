# DevOps Copilot

[![CI](https://github.com/Ujjwalraj1808/devops-copilot/actions/workflows/ci.yml/badge.svg)](https://github.com/Ujjwalraj1808/devops-copilot/actions/workflows/ci.yml)

A chatbot that answers GitHub Actions and Docker questions **only from the official documentation**, with
verified citations, and analyzes a pasted GitHub Actions workflow with [actionlint](https://github.com/rhysd/actionlint)
and WorkflowTrim (detect + deterministic repair with a diff). It also works as a general assistant (web search, code
help, questions about attached files), and keeps answering when one LLM provider is busy or out of quota by falling
back Gemini → Groq → a local Ollama model.

## Features

- **Docs answers with verified citations.** Hybrid retrieval: Gemini embeddings (ChromaDB) + BM25, merged with
  Reciprocal Rank Fusion. Every factual sentence carries a `[n]` citation; answers whose citations do not match the
  retrieved sources are flagged. Questions the docs cannot answer get exactly:
  *"I couldn't find this in the documentation I have."*
- **Workflow analysis.** Paste a workflow: errors (actionlint), security findings (zizmor, offline), waste (WorkflowTrim), a safe automatic repair as a diff,
  and a plain-language explanation.
- **Chat modes:** Auto (heuristic routing, no extra LLM call), DevOps docs only, Web search (Gemini + Google Search
  grounding, cited), Code & debugging, General chat, Analyze workflow.
- **LLM provider chain:** Gemini → Groq → Ollama. A provider that fails before answering (429 quota, 503 overload,
  timeout, bad key, not running) hands over to the next one, and the UI says which one answered.
- **Attachments:** PDF, DOCX, text and code (up to 3 per message, 10 per chat), parsed with size/page/zip-bomb limits.
- **Saved conversations** in SQLite (purged after 30 days), streaming UI over Server-Sent Events, dark mode, mobile layout.
- **Private chats without accounts:** each browser gets a random HttpOnly cookie and sees only its own conversations.
- **Operations:** per-IP rate limit (also behind a trusted proxy), body-size limits, security headers (CSP), one JSON log line per request (never the
  message text or keys), `/health` and `/ready` endpoints, Docker healthcheck.

## Architecture

```mermaid
flowchart LR
    subgraph Ingest["Ingest (offline)"]
        FD[fetch_docs.sh<br/>sparse clone github/docs, docker/docs] --> IN[ingest.py<br/>render templates, chunk by heading]
        IN --> CH[(ChromaDB<br/>gemini-embedding-2)]
        IN --> BM[(BM25 index)]
    end
    UI[Web UI<br/>SSE stream] -->|POST /chat| API[FastAPI app.py]
    API --> RO{router.py<br/>heuristics}
    RO -->|workflow YAML| AN[analyze.py<br/>actionlint + zizmor + WorkflowTrim + diff]
    RO -->|docs| RT[retrieval.py<br/>vector top10 + BM25 top10 → RRF top 6]
    RO -->|web| WS[web.py<br/>Gemini + Google Search grounding]
    RO -->|code / files / general| PR
    CH --> RT
    BM --> RT
    RT -->|numbered context| PR[providers.py<br/>LLM chain]
    AN -->|tool output| PR
    PR --> G[Gemini<br/>3 models, own fallback]
    PR -.->|busy / quota| GQ[Groq<br/>free key]
    PR -.->|busy / quota| OL[Ollama<br/>local, no key]
    PR --> CC[citation check] --> UI
    API --> DB[(SQLite<br/>conversations, files)]
```

Search always uses Gemini embeddings, because the index was built with them; Groq and Ollama only write answers. Without
a Gemini key (or when the embedding call fails), docs questions in Auto mode fall back to general chat.

## Quick start

### Step 1: set up your keys (one command)

```bash
python scripts/configure.py        # Windows: py scripts\configure.py
```

It asks for a free [Gemini key](https://aistudio.google.com/apikey) and, optionally, a free
[Groq key](https://console.groq.com). Keys are hidden while you type, checked live, and saved only to `.env` on your
computer (git-ignored). It also checks Ollama and picks a free port if 8000 is taken. Re-run it any time to change a
key. Standard library only: no install needed first.

### Option A: Docker (one command)

```bash
docker compose up --build     # then open the URL printed by configure.py (http://127.0.0.1:8000 by default)
```

The container starts even without a docs index; the page then says so, and DevOps questions are answered from web search
or general knowledge. Get the index with `docker compose run --rm copilot python -m devops_copilot.index_bundle download`
(see [Docs index](#docs-index)), then restart.

### Option B: local with uv

Requires Python 3.12 and [uv](https://docs.astral.sh/uv/) (`pip install uv`).

```bash
uv sync                                                   # creates .venv from uv.lock (exact versions)
uv run uvicorn devops_copilot.app:app --env-file .env     # http://127.0.0.1:8000 (keys from step 1)
```

Check it is up:
`curl http://127.0.0.1:8000/health` → `{"status":"ok"}`. `/ready` also reports the database and the docs index
(`missing`, `partial` or `ready`); its status is `degraded` while the index is not complete.

### Free fallbacks for when Gemini is busy or out of quota

- **Ollama (local, no key, no quota):** install from <https://ollama.com>, then `ollama pull llama3.2:3b`. The app finds
  it at `http://localhost:11434/v1` automatically. On a CPU-only laptop answers are slower than the cloud providers.
- **Groq (free key, fast):** create a key at <https://console.groq.com> and set `GROQ_API_KEY` in `.env`.

## Configuration

All settings are environment variables (see [.env.example](.env.example)); keys are read only from the environment
and never logged.

| Variable | Default | Purpose |
|---|---|---|
| `GEMINI_API_KEY` | – | Gemini key (AI Studio). Needed for docs search (embeddings) and web search. |
| `GROQ_API_KEY` | – | Optional. Enables Groq in the chain. |
| `LLM_PROVIDERS` | `gemini,groq,ollama` | Order of the chat chain; unconfigured providers are skipped. |
| `CHAT_MODEL` | `gemini-3.8-flash` | Primary Gemini chat model. |
| `CHAT_FALLBACK_MODELS` | `gemini-3.6-flash,gemini-3.5-flash-lite,gemini-3.1-flash-lite` | Gemini models tried on 429/5xx/timeouts before leaving Gemini. Free tier: Flash 20 requests/day per model, Flash-Lite 500. |
| `REWRITE_MODEL` | `gemini-3.5-flash-lite` | Tried first for the follow-up rewrite, so that small call does not spend the main model's quota. |
| `QUOTA_COOLDOWN_SECONDS` | `3600` | After a 429 a model is tried last for the API's `retryDelay` (or this many seconds when the error has none). |
| `GEMINI_TIMEOUT_SECONDS` | `25` | Per-request timeout for Gemini calls; a timeout hands over to the next model/provider. |
| `GEMINI_RETRY_ATTEMPTS` | `1` | SDK retries per Gemini call. Keep 1 with fallbacks; raise to 3 when using Gemini alone. |
| `GROQ_MODEL` | `qwen/qwen3.8-27b` | Groq model (list yours at `GET https://api.groq.com/openai/v1/models`). |
| `OLLAMA_MODEL` | `llama3.2:3b` | Local model; must be pulled first. |
| `OLLAMA_BASE_URL` | `http://localhost:11434/v1` | Compose sets `http://host.docker.internal:11434/v1`. |
| `OLLAMA_TIMEOUT_SECONDS` | `300` | Local models on CPU are slow. |
| `TRUSTED_PROXIES` | – | Addresses or CIDR ranges of your reverse proxy. Only their `X-Forwarded-For` / `-Proto` headers are believed; without it all users behind the proxy share one rate limit. |
| `DATA_DIR` / `ASSISTANT_DB` | `data` / `data/assistant.db` | Index and SQLite locations. |

Embeddings always use `gemini-embedding-2` (`config.EMBEDDING_MODEL`); changing it requires re-indexing.

### Troubleshooting

- **503 "high demand"**: temporary overload at Google. The app retries each Gemini model, then the other Gemini
  models, then Groq and Ollama. If every provider fails, the UI shows the last error with a Retry button.
- **429 RESOURCE_EXHAUSTED**: the key's per-minute or daily quota is used up (web search grounding has its own, smaller
  quota). Add `GROQ_API_KEY` or run Ollama so chat keeps working.
- **401/403**: the key is wrong or revoked; fix `.env` and restart.
- **"ollama: not reachable"**: Ollama is not running (start the Ollama app) or the model is not pulled.

## Docs index

The quick way is to download a prebuilt index (27 MB) from this repository's GitHub Releases:

```bash
uv run python -m devops_copilot.index_bundle download    # add --replace to overwrite an existing index
```

The file is checked against the SHA-256 in `src/devops_copilot/docs_index.json` before it is used. It holds plain data
(text and vectors), no pickle files. The licences of the documentation are in
[DOCS_LICENSES.md](src/devops_copilot/DOCS_LICENSES.md). You still need a Gemini key, because each question is embedded.

To build it yourself:

```bash
./fetch_docs.sh                          # GitHub Actions + Docker docs into docs_source/ (Git Bash on Windows)
uv run python -m devops_copilot.ingest   # embeds new chunks only; re-running adds no duplicates
```

AWS is not covered: the repository only has two short AWS notes (S3 buckets, EC2 instance types) as an example of adding
your own pages. To add more, put Markdown files under `docs_source/aws/`, map each file to its public URL in
`docs_source/aws/urls.json` and run ingest again. These files are never part of the published index.

Ingest sends one embedding request per chunk (~2,200 for all docs). On the Gemini free tier (100 embed requests per
minute, 1,000 per day) per-minute 429s are retried automatically; when the daily quota runs out, ingest stops cleanly,
keeps what was embedded and rebuilds BM25 to match, so the app works on a partial index. Re-run later to continue.

## Development

```bash
uv sync                          # runtime + dev tools
uv run pytest --cov              # tests (LLM, embedding and HTTP calls are faked) + coverage (floor 85%)
uv run ruff check . && uv run ruff format --check .
uv run mypy                      # type check src/ and eval/
uv run actionlint                # lint the GitHub workflows
uv run zizmor --offline .github action.yml # security checks for the workflows
```

Project layout:

```
src/devops_copilot/
  app.py          FastAPI app: routes, SSE, rate limit, security headers, JSON logs
  router.py       heuristic routing (docs / web / diagnose / code / files / general)
  assistant.py    runs a routed turn and saves it
  chat.py         docs RAG turn: rewrite, retrieve, stream, citation check
  retrieval.py    hybrid search (Chroma + BM25 + RRF)
  providers.py    LLM chain: Gemini -> Groq -> Ollama (OpenAI-compatible client)
  gemini.py       Gemini SDK calls: embeddings, chat, Google Search grounding
  prompts.py      every system prompt
  index_bundle.py download / restore / pack a prebuilt docs index
  netguard.py     client address behind a proxy, body limit
  logtext.py      shortens long logs around their errors
  web.py analyze.py files.py store.py ingest.py keyword_index.py clean.py config.py errors.py
  workflowtrim/   vendored WorkflowTrim detector + repair (MIT)
  static/         single-page UI
tests/            pytest suite;  eval/  retrieval/answer evaluation
```

### CI/CD (`.github/workflows/`)

- `ci.yml` (PRs and pushes to `main`): ruff, mypy, actionlint, zizmor; pytest with an 85% coverage floor; `pip-audit` of the
  locked dependencies; Docker build, container smoke test against `/health`, Trivy image scan (fixable HIGH/CRITICAL).
  Third-party actions are pinned to commit SHAs.
- `eval.yml`: runs the evaluation, manually only (Actions tab → Eval → Run workflow); needs the `GEMINI_API_KEY`
  secret and more embedding quota than the free tier's daily limit.
- `refresh-docs.yml`: weekly docs refresh (skipped on forks' schedules). It restores the previous index, embeds only new
  and changed chunks, and fails when the index is incomplete; the next run continues from the saved part.

## WorkflowTrim

`workflowtrim_adapter.py` converts findings from the vendored, MIT-licensed WorkflowTrim detector into the app's API
shape. The repair path applies WorkflowTrim's YAML, smell-removal, job/step-preservation, and actionlint safety checks
before it returns a diff. Since the UI has no run-history input for S1, it uses a conservative 10-minute timeout. S4
(path filters) and S7 (full clone) remain detect-only, as in WorkflowTrim.

## Evaluation

`eval/questions.jsonl` holds 30 in-docs questions (expected keywords + expected source page) and 5 out-of-docs
questions. `uv run python eval/run_eval.py` answers them through the real pipeline and writes `eval/results.md`
(retrieval hit rate, keyword match, citation correctness, refusal rate, latency). The full run needs a Gemini key.

Latest full run (2026-12-15, all 2,221 chunks indexed): retrieval hit rate 100% (30/30), keyword match 100% (30/30),
correct citations 100% (30/30), out-of-docs refusal 100% (5/5), average latency 2.0 s (P95 2.8 s).

The first run that day scored 87% hit rate and 93% keyword match: 121 chunks, including the whole Dockerfile
reference, had never been embedded because of the free-tier quota. Embedding them fixed the misses. Treat 100% as a
result on this small question set, which is also the set that exposed the gap. Keyword match is a proxy, not a human
accuracy check. The one earlier citation failure was a bug in the checker (a YAML list in a code block was read as
a citation), now fixed with tests. Latency depends on provider load: the first run averaged 11.5 s with read timeouts on the primary
model; the latest had 4 HTTP 429 fallbacks and no timeouts. Earlier BM25-only and threshold-tuning notes are in
[PROJECT_FACTS.md](PROJECT_FACTS.md).

## Screenshots

| Chat with citations | Workflow analysis with diff |
|---|---|
| ![chat](docs/screenshots/chat.png) | ![analyze](docs/screenshots/analyze.png) |

| Mobile | Citation warning |
|---|---|
| ![mobile](docs/screenshots/mobile.png) | ![warning](docs/screenshots/citation-warning.png) |

(Screenshots predate the UI redesign and the provider chain; placeholders for fresh ones: `docs/screenshots/`.)

## Deployment

EC2 + Docker Compose + Caddy (HTTPS): see [DEPLOY.md](DEPLOY.md).

## Limitations

- Only the fetched folders are indexed: `content/actions` of github/docs; Docker Build, Engine, Compose manuals and the
  Dockerfile reference. AWS is not covered. The full index is 2,221 chunks from 497 pages; the free
  embedding quota can need more than one day to build it.
- No accounts. Chats belong to a random cookie in the browser: clearing cookies loses access to them, and there is no
  way to open them on another device. Anyone who can use the server can spend your LLM quota.
- Rate limits and docs-chat sessions are in memory: one process, lost on restart.
- The "not found" decision uses one similarity threshold (`SIMILARITY_THRESHOLD = 0.70`), tuned on a partial index.
- Answer latency is dominated by the LLM provider; a small local model is slower and follows the citation format less
  reliably (the citation warning then shows).

## License

MIT, see [LICENSE](LICENSE).
