# PROJECT_FACTS: DevOps Copilot

Factual record for GitHub, LinkedIn and the resume. Every number below was measured on 2026-12-08 on the dev laptop
(Windows 11, i5-1135G7 4 cores, 16 GB RAM, no GPU, Docker Desktop 29.8.2) unless stated otherwise, with the method
next to it. "Before" = the project as found (git commit `a5df2b7`); "after" = branch `upgrade/modernize`.
Anything not measured says **not measured**. Test counts and coverage below are from that date; current ones are in
UPGRADE_PROGRESS.md.

## What it is

**One line:** A docs-grounded DevOps assistant that answers GitHub Actions and Docker questions from the
official documentation with numbered citations, analyzes GitHub Actions workflows, and keeps answering by failing
over between Gemini, Groq and a local Ollama model.

**One paragraph:** DevOps Copilot is a FastAPI web app with a streaming chat UI. For DevOps questions it runs hybrid
retrieval (Gemini embeddings in ChromaDB + BM25, merged with Reciprocal Rank Fusion) over the official GitHub Actions
and Docker docs and answers only from the retrieved text, with every claim cited `[n]` and the citations checked
against the sources. A pasted workflow is analyzed with actionlint and a vendored WorkflowTrim detector that proposes
a safe automatic repair as a diff. It also routes web, code, file and general questions with heuristics, stores
conversations in SQLite, and sends chat through a provider chain (Gemini → Groq → Ollama) with a cool-down, so the
app keeps answering when a free-tier provider is overloaded or out of quota.

## Tech stack and tools

- **Language/runtime:** Python 3.12
- **Backend:** FastAPI 0.165.2, Uvicorn 0.56.0, Pydantic (request validation), Server-Sent Events
- **LLM / AI:** google-genai 3.8.0 (Gemini chat, `gemini-embedding-2` embeddings, Google Search grounding); Groq and
  Ollama via an OpenAI-compatible client written on httpx 0.29.0 (models used: `qwen/qwen3.8-27b` on Groq,
  `llama3.2:3b` on Ollama)
- **Retrieval:** ChromaDB 1.5.9 (embedded), rank-bm25 0.2.2, Reciprocal Rank Fusion
- **Storage:** SQLite (standard library)
- **Parsing / analysis:** pypdf 7.3.1, PyYAML 6.0.4, ruamel.yaml 0.19.1, actionlint 1.7.12, WorkflowTrim (vendored, MIT)
- **Frontend:** single HTML/JS page (no framework), Markdown rendering, dark mode, mobile layout
- **Tooling:** uv 0.13 (pyproject.toml + uv.lock), ruff 0.17.6 (lint + import sort + format), mypy 2.4.1, pytest 9.2.0,
  pytest-cov 7.0.0, pip-audit 2.10.1
- **Containers / CI / Ops:** Docker multi-stage build, Docker Compose (healthcheck), GitHub Actions (CI, eval,
  weekly docs refresh), Trivy image scan, SHA-pinned third-party actions; deployment guide for AWS EC2 + Caddy (HTTPS)

## Features

### Implemented (exists in the code and has tests)
- Docs Q&A with hybrid retrieval (vector top 10 + BM25 top 10 → RRF → top 6) and a similarity threshold for "not found"
- Mandatory `[n]` citations, citation verification, exact "I couldn't find this in the documentation I have." refusal
- Question rewriting from conversation history before retrieval
- Workflow analysis: actionlint + WorkflowTrim smells + safe repair diff + LLM explanation
- Heuristic router: docs / web / code / files / general (no extra LLM call)
- Web search answers with Google Search grounding and inserted citations
- File attachments: PDF, DOCX, text, code (size, page, character and zip-bomb limits)
- Saved conversations in SQLite with 30-day retention
- LLM provider chain Gemini → Groq → Ollama, fail-over before the first token, 120 s cool-down per failed provider,
  UI notice saying which provider answered
- Gemini model-level fallback (3 models) on 429/5xx/timeouts/network errors
- All prompts centralized in `prompts.py` with tests pinning their key rules
- Per-IP rate limit, body-size limits, security headers (CSP), JSON request logs without user text or keys
- `/health` and `/ready` endpoints; app starts without a built index and the UI says so
- Incremental ingest (only new/changed chunks embedded) with free-tier quota handling
- One-command key setup (`scripts/configure.py`): hidden input, live key checks, writes `.env`, picks a free port
- Docker image + Compose one-command run; CI with lint, type check, tests + coverage floor, dependency audit, image
  smoke test, Trivy scan

- CI failure doctor: log or run URL in, failing step, cause, log lines and checked fix out; 34 known failures as data
- Security findings with zizmor next to actionlint and WorkflowTrim
- Command line tool, GitHub Action and read-only MCP server on the same core
- Token-protected Prometheus metrics, optional Grafana profile, time budget across LLM providers

### NOT implemented (or not verified)
- User accounts / authentication (chats belong to an anonymous browser cookie)
- Persistent or multi-process rate limiting and docs sessions (in memory, single process)
- A deployment on AWS: DEPLOY.md is a guide, no deployment was measured
- AWS documentation: only two short example notes are indexed
- Kubernetes / Terraform / Helm — none in this project
- Fresh UI screenshots (existing ones predate the redesign)

## Measured numbers

| Metric | Value | How it was measured |
|---|---|---|
| Application code | 2,998 lines in 21 Python files (661 of them vendored WorkflowTrim) | `wc -l` over `git ls-files 'src/*.py'` |
| Application code before | 2,519 lines in 17 Python files | same, on commit `a5df2b7` |
| Test code | 2,378 lines in 18 test files (before: 1,750 lines, 13 files) | `wc -l` over `tests/*.py` |
| Frontend | 681 lines (`static/index.html`) | `wc -l` |
| Tests | **263 passing** (before: 193) | `uv run pytest` |
| Test suite runtime | 11–32 s (varies run to run; 32 s with coverage) | pytest summary line |
| Line coverage | **87.9%** (before: 86.5%, same scope) | `pytest --cov`, package code incl. vendored WorkflowTrim, tests and eval excluded; before = 1,366/1,579 statements from the baseline report with eval removed |
| Lint / type errors | 0 ruff, 0 mypy (mypy not used before; first run found 7 errors, all fixed) | `ruff check`, `ruff format --check`, `mypy` |
| Docker image size | **880 MB → 638 MB (−27%)** (879,933,011 → 637,814,581 bytes; 624 MB before the Debian upgrade and source-built actionlint) | `docker image inspect --format {{.Size}}` |
| Docker build time (no cache) | 90 s before, 79 s after | `date` around `docker build --no-cache`, **one run each**; network-dependent, not a reliable improvement claim |
| Container startup to healthy `/health` | median 3.76 s before, 3.95 s after (no meaningful change) | 5 runs each, `docker run` until `curl /health` succeeds, same index mounted |
| `/health` latency | ~2.3–4.2 ms | 10 `curl` requests on localhost |
| Known vulnerabilities in the image's Python packages | **10 → 4** (pip removed; the 4 left are in chromadb with no fixed release) | `pip-audit --no-deps` over every installed distribution in each image |
| Fixable HIGH/CRITICAL in the image (Debian packages + actionlint Go binary) | **31 → 0** (7 openssl/zstd, 24 Go stdlib) | Trivy 0.75 `--severity HIGH,CRITICAL --ignore-unfixed`, as in CI; the first GitHub CI run failed on these 31 |
| Known vulnerabilities, local dev environment | 46 in 6 packages → 4 in 1 package (chromadb) | `pip-audit` on the old `.venv` vs. the full `uv.lock` export (runtime + dev) |
| Direct dependencies upgraded | 8 (FastAPI, google-genai 2.31→3.8, Uvicorn, httpx, pypdf, PyYAML, pytest, ruff) | diff of the pinned versions |
| Locked packages | 131 entries in `uv.lock` (incl. the project) | `grep -c '[[package]]' uv.lock` |
| Docs answer latency, Gemini path, before the fail-fast change | 176 s (primary model timed out after SDK retries) | one live request, server JSON log `latency_ms` |
| Docs answer latency after fail-fast + Groq fallback | 78 s, 33 s, 53 s (3 runs, Gemini overloaded/out of quota each time) | live requests, `curl` `time_total` |
| Docs answer latency with cool-down active | 4.1 s (Groq) | one live request right after Gemini failed |
| Groq docs answer (direct) | 3.2 s, citations valid, 4,100 prompt / 187 output tokens (`qwen/qwen3.8-27b`) | one live run through `chat.chat_turn` |
| Ollama `llama3.2:3b` on this laptop (CPU) | 53 s and 166 s per docs answer; did not follow the citation format | two live requests (server log) |
| Workflow analysis in Docker | HTTP 200 in 94 s: 2 actionlint issues, 3 WorkflowTrim smells, 16-line repair diff (explained by Ollama) | one live `/analyze` request |
| Index size | **2,221 of 2,221 chunks** in ChromaDB (docker 1,311, github_actions 908, aws 2) from 497 pages (counted 2026-12-15) | `collection.get()` |
| BM25-only retrieval hit rate | 25 of 30 (83%) | **from the original README, not re-measured** |
| CI pipeline duration | 132 s, all 4 jobs green (lint 23 s, test 30 s, audit 13 s, docker + Trivy 129 s; parallel) | **one run** (`93da6ba`), GitHub Actions API timestamps |
| Full eval, 35 questions (30 in-docs, 5 out-of-docs) | retrieval hit rate 100% (30/30), keyword match 100% (30/30), correct citations 100% (30/30), out-of-docs refusal 100% (5/5) | `eval/run_eval.py`, latest of 3 runs, 2026-12-15. Run 1 (121 chunks missing): 87% / 93% / 97% / 100%. Run 2 (full index, before the citation-checker fix): 100% / 100% / 97% / 100%. Keyword match is a proxy, not a human accuracy check |
| Eval latency | average 2.0 s, P95 2.8 s | latest run, 4 HTTP 429 fallbacks; run 1 averaged 11.5 s with 9 read timeouts, so this depends on provider load |

### Measured on 2026-12-22 (branch `upgrade/failure-doctor`)

| Metric | Value | How it was measured |
|---|---|---|
| Failure diagnosis, rules only | cause correct 34/34 on dev logs, 5/22 on holdout logs (1 wrong, 16 without a cause) | `eval/run_failures.py`, 58 synthetic logs, keyword check |
| Failure diagnosis, rules + LLM | cause correct 34/34 (dev), 22/22 (holdout) | same with `--llm`, `gemini-3.5-flash-lite`, one run |
| Right page in the top 6, 80 questions | vector 99%, BM25 72%, hybrid 98% (MRR 0.95 / 0.52 / 0.86) | `eval/run_docs.py`, index of 2,219 chunks |
| Docs answers, 64 harder questions | 42/50 answered, 130/144 cited sentences supported (LLM judge), 14/14 near-misses refused, 1/10 injections worked | `eval/run_docs.py --answers`, one run |

## Before vs. after

| Area | Before | After |
|---|---|---|
| Version control | not a git repo | git; baseline on `main`, one commit per upgrade step on `upgrade/modernize` |
| Layout | 14 flat modules in the repo root | `src/devops_copilot/` package |
| Dependencies | `requirements*.txt`, top level pinned only | `pyproject.toml` + `uv.lock` (all 131 pinned) |
| LLM providers | Gemini only | Gemini → Groq → Ollama chain with cool-down |
| Gemini timeouts | not retried and shown as "if Gemini returned 401…" | fail over to the next model/provider, clear message |
| google-genai 3.x transport (httpx2) | n/a | handled (timeouts would otherwise bypass the fallback) |
| Prompts | spread over 4 modules | one `prompts.py`, rules pinned by tests |
| Missing index | crash at startup | starts, docs fall back to general chat |
| Tests / coverage | 193 / 86.5% | 263 / 87.9% |
| Type checking | none | mypy, 0 errors |
| Image size | 880 MB | 638 MB |
| Image CVEs (known) | 10 Python + 31 fixable OS/Go HIGH | 4 Python (unfixed upstream) + 0 fixable HIGH/CRITICAL |
| CI | ruff + pytest + docker build | + mypy, actionlint, coverage floor 85%, pip-audit, container smoke test, Trivy, SHA-pinned actions, uv |
| Config | env vars, set by hand | `scripts/configure.py` (keys checked live, `.env` written), `.env.example`, compose binds 127.0.0.1, configurable port |

## Drafts (based only on the facts above)

### Resume bullets
- Built a docs-grounded DevOps assistant (FastAPI, Gemini, ChromaDB + BM25 hybrid retrieval with Reciprocal Rank
  Fusion) that answers only from official GitHub Actions and Docker docs, with a check that every citation points to a retrieved source.
- Designed a multi-provider LLM failover chain (Gemini → Groq → local Ollama) with a provider cool-down; when Gemini
  was overloaded or out of quota, measured answer time fell from 176 s to 33–78 s, and to 4 s once the cool-down
  routed requests straight to the fallback.
- Cut the Docker image by 27% (880 → 638 MB) and fixable HIGH/CRITICAL image vulnerabilities from 31 to 0 (Trivy) by
  removing unused dependencies and pip, applying Debian security updates and building actionlint with a current Go.
- Raised the test suite from 193 to 263 tests (87.9% coverage) and added CI with mypy, actionlint, pip-audit,
  container smoke tests and Trivy scanning on SHA-pinned GitHub Actions.

### LinkedIn post (draft)
> I modernized my DevOps Copilot: a chatbot that answers GitHub Actions and Docker questions only from the
> official docs, with every claim cited and checked.
>
> The problem I kept hitting: free-tier Gemini was often overloaded (503) or out of quota (429), and one answer took
> 176 seconds. So I added a provider chain (Gemini → Groq → a local Ollama model) that fails over before the first
> token and briefly benches a provider that just failed. Measured on my laptop: answers came back in 33–78 seconds
> while Gemini was failing, and in 4 seconds once the failed provider was benched.
>
> Also in this round: a 27% smaller Docker image (880 → 638 MB), 0 fixable HIGH/CRITICAL image CVEs in Trivy, a src/ package with a
> uv lockfile, 263 tests at 87.9% coverage, and CI with mypy, pip-audit and Trivy.
>
> Stack: Python, FastAPI, Gemini, Groq, Ollama, ChromaDB, BM25, Docker, GitHub Actions.
> #DevOps #RAG #LLM #Python #Docker #GitHubActions

### GitHub
- **Description:** Docs-grounded DevOps assistant: hybrid RAG over GitHub Actions & Docker docs with
  citations, workflow analysis (actionlint + WorkflowTrim), and a Gemini → Groq → Ollama failover chain.
- **Topics:** `rag`, `llm`, `fastapi`, `gemini`, `groq`, `ollama`, `chromadb`, `bm25`, `devops`, `github-actions`,
  `docker`, `actionlint`, `python`, `uv`
