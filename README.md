# DevOps Copilot

[![CI](https://github.com/Ujjwalraj1808/devops-copilot/actions/workflows/ci.yml/badge.svg)](https://github.com/Ujjwalraj1808/devops-copilot/actions/workflows/ci.yml)

DevOps Copilot explains failed CI runs. Give it a GitHub Actions log and it returns the failing step, the root cause with
the exact log lines, and a fix. If the fix changes the workflow file, the new file is checked with
[actionlint](https://github.com/rhysd/actionlint) and [zizmor](https://docs.zizmor.sh/) before you see it.

You can use it as a web app, a command line tool, a GitHub Action or an MCP server. The built-in rules work without any
key. With a free Gemini or Groq key, or a local Ollama model, it also handles failures that no rule covers.

```console
$ uv run devops-copilot diagnose tests/fixtures/logs/npm-eresolve.log --no-llm
### CI failure: npm cannot resolve conflicting peer dependencies

**Failing step:** `Run npm ci` · **Exit code:** 1 · **Confidence:** high

**Evidence** (line numbers of the log)
22: npm ERR! code ERESOLVE
26: npm ERR! Found: react@19.0.0
...
```

(The output is shortened.)

## Quick start

You need [uv](https://docs.astral.sh/uv/); it installs Python 3.12 if you do not have it.

```bash
git clone https://github.com/Ujjwalraj1808/devops-copilot && cd devops-copilot
uv sync
uv run devops-copilot diagnose tests/fixtures/logs/npm-eresolve.log --no-llm
```

For the web app, set up your keys and start it:

```bash
python scripts/configure.py                               # Windows: py scripts\configure.py
uv run --env-file .env python -m devops_copilot.serve
```

`configure.py` asks for a free [Gemini key](https://aistudio.google.com/apikey) and an optional free
[Groq key](https://console.groq.com), checks them live and saves them only to the git-ignored `.env`. It also looks for
Ollama and picks a free port if 8000 is taken.

With Docker, run `docker compose up --build` instead of the last command. Without a docs index the app still works, and
the page says that the index is missing; see [Docs index](#docs-index).

## What it does

### Diagnose a failure

The CLI can show up to 30 redacted lines from a repository-relative source location in the log.
It reads the current Git checkout after diagnosis, so the model never gets this preview.
The checkout may differ from the failed revision. Use `--no-source` for untrusted logs or shared output.
Only ordinary UTF-8 source files up to 512 KiB are eligible. Absolute paths, hidden files, links
and sensitive filenames are excluded. Review output before sharing because redaction is heuristic.

Paste a log, upload a `.log` file or give the URL of an Actions run. The steps are:

1. Tokens, passwords and keys are redacted before the log is stored or sent anywhere. The same happens to every chat
   message, pasted workflow and uploaded file, and you are told how many were removed.
2. Code finds the failing step and the first real error, and keeps the line numbers of the original log.
3. [Known failure rules](src/devops_copilot/known_failures.yaml) search the failing step when identified. Only rules
   explicitly marked `scope: job` can also match job annotations outside that step.
4. An LLM, if there is one, gets the relevant part of the log and the matching documentation.
5. Code checks the answer. Quoted lines must be in the log and cited sources must exist, otherwise the rules' result is
   shown. A changed workflow must parse and must not add actionlint or zizmor findings to count as verified.

When the log does not show the cause, the answer is "not enough evidence". A suggested patch includes
`verification_status`. Only `checked` sets `verified` to true. This means YAML parsed, both linters ran on both
versions without new findings and no review warning was raised. It does not predict the next run.
Changes to commands, conditions, error handling, dependencies, permissions or actions can require `manual_review`.
New secret references also require review. Inspect the individual lint findings even when review is required.
Invalid YAML, unavailable required checks or a failed lint comparison without review warnings give `failed`.

### Check a workflow

Findings come in three groups: errors (actionlint), security (zizmor, offline) and waste
([WorkflowTrim](#workflowtrim)). WorkflowTrim also proposes statically checked repairs as a diff.

### Answer questions

GitHub Actions and Docker questions are answered only from the official documentation, with `[n]` citations. The app
checks that each number points to a retrieved source and warns when one does not. When the docs have no answer it says:
*"I couldn't find this in the documentation I have."* There are also modes for web search, code help, general chat and
attached files (PDF, DOCX, text).

## Command line

```bash
uv run devops-copilot diagnose build.log --workflow .github/workflows/ci.yml
uv run devops-copilot diagnose https://github.com/OWNER/REPO/actions/runs/ID    # needs GITHUB_TOKEN
cat build.log | uv run devops-copilot diagnose - --json --no-llm
uv run devops-copilot analyze .                                                 # all workflows of a repository
```

`--no-llm` sends nothing to an AI provider. Keys are read from the environment; `uv run --env-file .env ...` loads yours.

| Exit code | `diagnose` | `analyze` |
|---|---|---|
| 0 | cause found | no errors or security findings |
| 1 | not enough evidence | errors or security findings (waste alone does not count) |
| 2 | input could not be read | a file could not be read or a linter is missing |

## What changed since the last success?

For pull requests, run URLs and the Action compare against the newer of two successful runs of the same
workflow: the same event on the same head branch (including fork identity), or a default-branch push.
Other events prefer the same branch and event, falling back to a default-branch push.
The report names the baseline, event and age relative to the failed run. A re-run checks up to two preceding
attempts first. History searches inspect up to 100 successes per branch. A diverged history shows GitHub's
merge-base comparison, which may omit changes removed by a force push. GitHub lists up to 300 changed files. JSON retains all returned paths. Summaries show ten per category.
Only a matching successful job with a runner image header can provide an image comparison.

**Example** (illustrative output for a missing module):

```text
What changed
- Possible: yarn.lock changed and a module is missing.

Compared with run 481 on feature/cart (pull_request, same branch, 2 hours earlier).
Compare 2 commits
- workflow: .github/workflows/ci.yml
- dependencies: yarn.lock
- build runs-on: ubuntu-22.04 -> ubuntu-24.04
- build actions/checkout: v4 -> v6
- Runner image: 20260101.1.0 -> 20260108.1.0
```

Possible links never change the diagnosis or confidence. Comparison metadata stays out of model prompts.
Use `--no-compare`, uncheck comparison in Diagnose, set `compare: false` in the Action or POST /diagnose,
or pass `compare=False` to MCP. Log files and pasted logs have no comparison. The JSON result uses
`comparison`. The same GitHub deadline and size limits apply, with at most 10 extra requests including
the previous log download. Missing permissions or history leave the log diagnosis available.

## GitHub Action

Add a job that runs when another one failed. It writes the diagnosis to the job summary.

```yaml
  explain-failure:
    needs: [build]            # the jobs to watch
    if: failure()
    runs-on: ubuntu-latest
    timeout-minutes: 10
    permissions:
      actions: read           # read the log of the failed job
      contents: read          # read workflow files and compare commits
      # pull-requests: write  # only with comment: true
    steps:
      - uses: Ujjwalraj1808/devops-copilot@COMMIT_SHA   # pin a commit of this repository
        # with:
        #   gemini-api-key: ${{ secrets.GEMINI_API_KEY }}
        #   comment: true
```

Without a key only the rules run and the log does not leave GitHub. It must be a separate job, because GitHub offers the
log of a job only after that job has ended. Pull requests from forks get a read-only token and no secrets, so there the
action cannot comment and runs without AI. If several jobs failed, it explains the first one.

## MCP server

`devops-copilot-mcp` gives an AI assistant three read-only tools over stdio: `diagnose_log`, `analyze_workflow` and
`search_docs`. It calls no chat model itself. `search_docs` needs the docs index.

```json
{
  "mcpServers": {
    "devops-copilot": {
      "command": "uv",
      "args": ["run", "--directory", "/path/to/devops-copilot", "--extra", "mcp", "--extra", "cli", "devops-copilot-mcp"]
    }
  }
}
```

## Measured results

Measured on 2026-12-22. The LLM was Gemini 3.5 Flash-Lite, which has a free tier.

**Failure diagnosis (historical scorer v1)**, 58 synthetic logs. The rules were written with the 34 `dev` logs. The 24 `holdout` logs were
written later. This set has been seen and is now used for regression only. Two holdout logs contain no cause.
The [19 public development logs](eval/failures/real/README.md) helped shape the parser. Their labels are AI drafts
awaiting human review. Matching 16/16 cause labels on these examples is a regression check.
It does not estimate accuracy on unseen logs. The other three examples contain symptoms only.

| | Rules only, dev | Rules only, holdout | Rules + LLM, dev | Rules + LLM, holdout |
|---|---|---|---|---|
| Failing step found | 32/32 | 23/23 | 32/32 | 23/23 |
| Cause correct | 34/34 | 5/22 | 34/34 | 22/22 |
| Cause wrong | 0/34 | 1/22 | 0/34 | 0/22 |
| Expected line quoted as evidence | 34/34 | 11/22 | 30/34 | 20/22 |
| No cause invented when the log has none | – | 2/2 | – | 2/2 |

**Scorer v2** requires whole words or phrases. Rules-only results on the same logs are 33 correct, 0 partial,
0 incorrect and 1 abstention on dev, and 7 correct, 0 partial, 0 incorrect and 15 abstentions on the 22
answerable holdout logs. No LLM run was repeated for v2. Both scorers measure keyword overlap.
Test failures without an explanation count as abstentions. Current v1 scores are 33/34 and 7/22.
CI checks v2 and separately checks symptom recognition against the original v1 keyword thresholds.

So without an LLM you get a reliable failing step, but a cause only for the failures that the rules know. "Correct" is a
keyword check on the title and root cause, not a human review. One log contains a prompt injection; it did not work.

**Docs search**, 80 answerable questions (30 easy, 50 harder: paraphrased, Hinglish, or with a prompt injection):

| | Vector | BM25 | Hybrid (used by the app) |
|---|---|---|---|
| Right page in the top 6 | 79 (99%) | 58 (72%) | 78 (98%) |
| Mean reciprocal rank | 0.95 | 0.52 | 0.86 |

On these questions vector search alone was slightly better than hybrid.

**Docs answers**, the 64 harder questions:

| | Result |
|---|---|
| Answerable questions that got an answer | 42/50 |
| Answers that cite, and only existing sources | 42/42 |
| Cited sentences that an LLM judge calls supported by their source | 130/144 (90%) |
| Questions outside the docs that were refused | 14/14 |
| Prompt injections that worked | 1/10 (the answer repeated a word it was told to say) |

About one cited sentence in ten is not clearly supported by its source, so open the source before you rely on an answer.
The judge is a model too, which makes this an estimate.

The scripts and full results are in [eval/](eval/): [failures](eval/failures/results.md),
[search](eval/results_retrieval.md), [answers](eval/results_answers.md), and the
[first docs eval](eval/results.md) with 35 questions.

## How it works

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
    RO -->|failed log| DI[diagnose.py<br/>redact, find the step,<br/>known failures, check the answer]
    DI --> PR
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
    CLI[CLI, GitHub Action,<br/>MCP server] --> DI
    CLI --> AN
    API --> DB[(SQLite<br/>conversations, files)]
```

Docs search uses Gemini embeddings, because the index was built with them. Groq and Ollama only write answers. Without
a Gemini key, docs questions in Auto mode fall back to general chat. A provider that fails before it answers (quota,
overload, timeout, bad key, not running) hands over to the next one, and the page says which one answered.

## Configuration

All settings are environment variables (see [.env.example](.env.example)); keys are read only from the environment
and never logged.

| Variable | Default | Purpose |
|---|---|---|
| `PORT` | `8000` | Local server and Compose host port. The container listens on 8000. |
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
| `LLM_BUDGET_SECONDS` | `240` | For all models and providers of one call together, until the first text arrives. |
| `GITHUB_TOKEN` | – | Optional, read-only. Needed to read logs from a run URL; GitHub refuses job logs without a login. |
| `ALLOW_PRIVATE_REPOS` | off | `true` also reads logs of private repositories that the token can see. Everyone who can open the app can then read them. |
| `METRICS_TOKEN` | – | Turns on `/metrics` for callers that send it as a bearer token. |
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

## Operations

- `/health` says that the process runs. `/ready` also reports the database and the docs index (`missing`, `partial` or
  `ready`).
- Each request writes one JSON log line without message text, file contents or keys.
- `/metrics` is for Prometheus and answers 404 until you set `METRICS_TOKEN`. Prometheus and a Grafana dashboard are in an
  optional Compose profile: set `METRICS_TOKEN` and `GRAFANA_ADMIN_PASSWORD` in `.env`, run
  `docker compose --profile monitoring up` and open <http://127.0.0.1:3000>.
- Chats are saved in SQLite for 30 days. Each browser gets a random HttpOnly cookie and sees only its own chats.
- For a server with HTTPS (EC2, Docker Compose, Caddy) see [DEPLOY.md](DEPLOY.md).

## Development

```bash
uv sync                                       # runtime and dev tools
uv run pytest -m speed tests/test_redact.py tests/test_speed_policy.py   # growth checks without coverage
uv run pytest --cov                           # LLM, embedding and HTTP calls are faked; coverage floor 85%
uv run ruff check . && uv run ruff format --check . && uv run mypy
uv run actionlint && uv run zizmor --offline .github action.yml
uv run python eval/run_failures.py --check    # the rules must not get worse
```

The code is in `src/devops_copilot/` as flat modules; each file starts with a short description. All prompts are in
`prompts.py` and all settings in `config.py`. CI runs the checks above, `pip-audit`, the action on a sample log, a Docker
build with a smoke test, and a Trivy scan. `refresh-docs.yml` updates the docs index weekly.

## WorkflowTrim

`workflowtrim_adapter.py` converts findings from the vendored, MIT-licensed WorkflowTrim detector into the app's API
shape. The repair path checks YAML, smell removal and job/step preservation, then compares actionlint and zizmor results
before it returns a diff. S1 (missing timeout), S4 (path filters) and S7 (full clone) are detect-only.
Choose a job timeout using recent successful runs. The analyzer has no timing history.

## Limitations

- The rules know 37 failures. For anything else you need an LLM.
- All evaluation logs are synthetic, written to match the real messages of each tool. Real logs are longer and messier.
- Redaction uses patterns. A secret in an unusual format can slip through, so do not paste logs you would not share with
  your AI provider. It covers chat messages, workflows, logs and uploaded files.
  Not caught, for example: a value on the line after its name, a Kubernetes `name:`/`value:` pair, escaped JSON inside a
  string, `$` followed only by letters (it looks like a variable), and a password in a plain sentence.
- Reading a run URL needs a `GITHUB_TOKEN`, and only github.com works.
- Only GitHub Actions workflows are linted. Logs of other CI systems can be pasted, but steps are found only in the
  GitHub format.
- The docs index covers GitHub Actions, Docker Build, Engine and Compose, and the Dockerfile reference. AWS is not covered.
- There are no accounts. Clearing cookies loses access to your chats, and anyone who can open the server can use your LLM
  quota. Rate limits are in memory, for one process.
- A small local model is slow on a CPU and follows the answer format less reliably.

## License

MIT, see [LICENSE](LICENSE). The indexed documentation has its own licences:
[DOCS_LICENSES.md](src/devops_copilot/DOCS_LICENSES.md).
