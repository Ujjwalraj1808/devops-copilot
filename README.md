# DevOps Copilot

A chatbot that answers GitHub Actions, Docker and AWS questions **only from the official documentation**, with
verified citations, and analyzes a pasted GitHub Actions workflow with [actionlint](https://github.com/rhysd/actionlint)
and WorkflowTrim (detect + deterministic repair with a diff).

- Hybrid retrieval: Gemini embeddings (ChromaDB) + BM25, merged with Reciprocal Rank Fusion.
- Every factual sentence carries a `[n]` citation; answers whose citations do not match the retrieved sources are flagged.
- Questions outside the indexed docs get exactly: *"I couldn't find this in the documentation I have."*
- Streaming chat UI (Server-Sent Events) with Ask-docs / Analyze-workflow tabs, suggestion chips, loading and error states
  with retry, Markdown rendering, copy buttons, cited-sources list, dark mode, mobile-friendly.
- Questions the docs cannot answer get exactly: *"I couldn't find this in the documentation I have."*

## Chat modes and the general assistant

The mode selector in the UI (and `mode` in `POST /chat`) supports: **Auto** (smart routing), **DevOps docs only**
(RAG over the indexed docs with verified citations), **Web search** (Gemini + Google Search grounding, cited sources),
**Code & debugging**, **General chat**, and **Analyze workflow** (actionlint + WorkflowTrim; pasting a workflow in Auto
mode also routes there). Conversations are saved in SQLite (`data/assistant.db`, override with `ASSISTANT_DB=<path>`;
purged after 30 days) and listed in the sidebar. Files (PDF, DOCX, text, code; up to 3 per message, 10 per chat) are
attached with the paperclip or by drag and drop. Below 760 px width the sidebar becomes a drawer (menu button).
If Gemini fails (quota, 503, bad key) the chat shows a clear message with a Retry button.

## Launch (quick, Windows PowerShell)

The project folder already contains a built index in `data/` (ChromaDB + BM25), so you do **not** need to re-run ingest to
start the app.

```powershell
cd devops-copilot
.venv\Scripts\activate                     # or: python -m venv .venv; .venv\Scripts\activate; pip install -r requirements-dev.txt
$env:GEMINI_API_KEY = "<your key>"         # current terminal only; never commit the key
uvicorn app:app --host 127.0.0.1 --port 8000
# open http://127.0.0.1:8000   (if port 8000 is taken, use another, e.g. --port 8080)
```

Check that it is up: `Invoke-RestMethod http://127.0.0.1:8000/health` returns `status: ok`.

## Configuration (environment variables)

| Variable | Default | Purpose |
|---|---|---|
| `GEMINI_API_KEY` | (required) | Gemini API key from AI Studio. Read only from the environment; never logged. |
| `CHAT_MODEL` | `gemini-3.8-flash` | Primary chat model. |
| `CHAT_FALLBACK_MODELS` | `gemini-3.6-flash,gemini-3.5-flash` | Comma-separated models tried in order when the primary returns 429 or 5xx (for example "503 high demand"). Auth errors (401/403) and other 4xx are not retried. A streamed answer only falls back if no text has been sent yet. |
| `ASSISTANT_DB` | `data/assistant.db` | SQLite file for conversations and attachments. |

Embeddings always use `gemini-embedding-2` (`config.EMBEDDING_MODEL`); changing it would require re-indexing.

### Troubleshooting Gemini errors

- **503 "This model is currently experiencing high demand"**: a temporary overload on Google's side for that model. The
  app retries each call 3 times and then switches to `CHAT_FALLBACK_MODELS`. If every model is overloaded, the UI shows
  a 503 message with Retry.
- **429 RESOURCE_EXHAUSTED**: your key's per-minute or daily quota is used up. Web search mode uses Google Search
  grounding, which has its own, smaller free-tier quota. It can be exhausted while plain chat still works. Wait for the
  reset or enable billing in AI Studio.
- **401/403**: the key is wrong or revoked; set a new `GEMINI_API_KEY` and restart Uvicorn.
- To list the models your key can use:
  `python -c "import os; from google import genai; print([m.name for m in genai.Client(api_key=os.environ['GEMINI_API_KEY']).models.list()])"`

## Architecture

```mermaid
flowchart LR
    subgraph Ingest
        FD[fetch_docs.sh<br/>sparse clone github/docs, docker/docs] --> IN[ingest.py<br/>render templates, chunk by heading]
        IN --> CH[(ChromaDB<br/>gemini-embedding-2)]
        IN --> BM[(BM25 index)]
    end
    UI[index.html<br/>SSE stream] -->|POST /chat| API[FastAPI app.py]
    API -->|workflow pasted| AN[analyze.py<br/>actionlint + WorkflowTrim + diff]
    API -->|question| RW[rewrite as standalone<br/>question if history]
    RW --> RT[retrieval.py<br/>vector top10 + BM25 top10 then RRF, top 6]
    CH --> RT
    BM --> RT
    RT -->|context| LLM[gemini-3.8-flash + fallbacks<br/>answer with citations]
    AN -->|tool output| LLM
    LLM --> CC[citation check] --> UI
```

## Setup

Requires Python 3.12, Git and a Gemini API key (`GEMINI_API_KEY`).

```bash
python -m venv .venv && source .venv/bin/activate   # Windows: .venv\Scripts\activate
pip install -r requirements-dev.txt                 # includes actionlint for local runs
export GEMINI_API_KEY=...                           # Windows: setx GEMINI_API_KEY "..."

./fetch_docs.sh          # GitHub Actions + Docker docs into docs_source/ (run in Git Bash on Windows)
python ingest.py         # embeds new chunks only; re-running adds no duplicates
uvicorn app:app --reload # http://127.0.0.1:8000
```

On Windows Command Prompt, `setx` applies to new terminals. To use the key in the current terminal too, run
`set GEMINI_API_KEY=...` there before running `python ingest.py` or Uvicorn.

AWS docs: put Markdown files under `docs_source/aws/` and map each file to its public URL in
`docs_source/aws/urls.json` (`{"relative/path.md": "https://docs.aws.amazon.com/..."}`), then run `python ingest.py` again.

Docker: `docker compose up --build` (needs `GEMINI_API_KEY` in the environment or a `.env` file; the index lives in `./data`).

Tests and lint: `pytest -v` and `ruff check .` and `ruff format --check .` (LLM and embedding calls are mocked in tests; CI runs all three).

### Gemini quota during ingest

Ingest sends one embedding request per chunk (~2,200 for all docs). The Gemini **free tier** allows 100 embed requests per
minute and 1,000 per day:

- Per-minute 429s are handled automatically: `ingest.py` waits for the delay the API reports and retries.
- When the **daily** quota is exhausted, ingest stops with a clear message instead of waiting hours. Everything embedded so
  far is kept and the BM25 index is rebuilt to match, so the app works on a partial index. Re-run `python ingest.py` later
  (or after enabling billing in AI Studio) and only the missing chunks are embedded.

## WorkflowTrim

`workflowtrim_adapter.py` converts findings from the vendored, MIT-licensed WorkflowTrim detector into the app's API shape.
The repair path applies WorkflowTrim's YAML, smell-removal, job/step-preservation, and actionlint safety checks before it
returns a diff. Since the UI has no run-history input for S1, it uses a conservative 10-minute timeout. S4 (path filters)
and S7 (full clone) remain detect-only, as in WorkflowTrim. Its runtime dependency is pinned in `requirements.txt`.

## Evaluation

`eval/questions.jsonl` holds 30 in-docs questions (expected keywords + expected source page) and 5 out-of-docs questions.
`python eval/run_eval.py` answers them through the real pipeline and writes `eval/results.md`.

| Metric | Value |
|---|---|
| Retrieval hit rate (expected source in top 6) | run `eval/run_eval.py` |
| Answer keyword match | run `eval/run_eval.py` |
| Correct citations | run `eval/run_eval.py` |
| Out-of-docs refusal | run `eval/run_eval.py` |
| Average / P95 latency | run `eval/run_eval.py` |

Measured without the LLM (BM25 half of the retriever only, on the real index): the expected page is in the BM25 top 6 for
25 of the 30 in-docs questions (83%). The full hybrid numbers need a Gemini key and are produced by the Eval workflow.

Threshold tuning (2026-12-05, real `gemini-embedding-2` query embeddings, index at 1,200 of ~2,200 chunks because of the
free-tier daily quota): the best-match similarity of the 5 out-of-docs questions was 0.552-0.668, while in-docs questions
whose pages are indexed scored 0.73-0.87. `SIMILARITY_THRESHOLD` is therefore `0.70`. With the original `0.5`, an
out-of-docs question ("What is the capital of France?") still reached the LLM. The full `eval/run_eval.py` run (chat answers
for all 35 questions) has **not** been run yet; re-check the threshold after a complete ingest.

## Screenshots

| Chat with citations | Workflow analysis with diff |
|---|---|
| ![chat](docs/screenshots/chat.png) | ![analyze](docs/screenshots/analyze.png) |

| Mobile | Citation warning |
|---|---|
| ![mobile](docs/screenshots/mobile.png) | ![warning](docs/screenshots/citation-warning.png) |

(Screenshots were taken against the real index with the Gemini calls replaced by canned text, before the UI redesign, so
the layout differs slightly from the current interface.)

## Operations

- Per-IP rate limit on `/chat` and `/analyze`: `RATE_LIMIT_PER_MINUTE` in `config.py` (default 20), clear `429` message.
- One JSON log line per request: route, status, latency, chunks retrieved, citation_ok, token counts when reported.
  User messages and the API key are never logged.
- `.github/workflows/ci.yml`: ruff, pytest, docker build on PRs and pushes to `main`.
- `.github/workflows/eval.yml`: runs the evaluation on pushes to `main` / manually, uploads `eval/results.md` (7 days).
- `.github/workflows/refresh-docs.yml`: weekly docs refresh + ingest (skipped on forks' schedules).
- Deployment on EC2: see [DEPLOY.md](DEPLOY.md).

## Limitations

- Only the fetched folders are indexed: `content/actions` of github/docs; Docker Build, Engine, Compose manuals and the
  Dockerfile reference. AWS docs must be added by hand.
- GitHub docs are rendered for the free/pro/team version; Docker docs lose Hugo-only elements (tabs, buttons).
- The "not found" decision uses one cosine-similarity threshold (`SIMILARITY_THRESHOLD`) that must be tuned with eval results.
- Sessions and rate limits are in memory: one process, lost on restart.
- Token counts are approximated as characters / 4 when chunking.
- Answer latency is dominated by the Gemini API (observed 10-55 s per answer on 2026-12-05, even for tiny prompts).
- Web search mode depends on the Google Search grounding quota of the API key. On 2026-12-07 that quota was exhausted
  (429 on every model) while plain chat worked, so live web answers were not re-verified that day.
