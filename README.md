# DevOps Copilot

[![CI](https://github.com/Ujjwalraj1808/devops-copilot/actions/workflows/ci.yml/badge.svg)](https://github.com/Ujjwalraj1808/devops-copilot/actions/workflows/ci.yml)

DevOps Copilot helps you investigate a failed GitHub Actions job. Give it a log or a run URL to see the
failing step, numbered evidence and a suggested fix when the log supports one. If it only finds a symptom,
it can say **not enough evidence**. Run URLs can also show what changed since a successful run.

Use the [CLI](#command-line), web app, [GitHub Action](#github-action) or [MCP server](#mcp-server).
The local example below needs no token, AI provider or docs index. Static checks cannot guarantee a green rerun.

![Job summary with the failing step, the missing Python module, the log line and the file that changed](docs/screenshots/failure-doctor.png)

The report above is from a [real run](https://github.com/Ujjwalraj1808/devops-copilot/actions/runs/51993971875) that was
broken on purpose. It used the built-in rules, without an AI key.

## Quick start

Install [uv](https://docs.astral.sh/uv/) and Git. The project uses Python 3.12.
From a terminal, try the included npm failure. The first sync downloads the locked dependencies.

```bash
git clone https://github.com/Ujjwalraj1808/devops-copilot
cd devops-copilot
uv sync --locked
uv run --locked devops-copilot diagnose tests/fixtures/logs/npm-eresolve.log --no-llm
```

You should see `Run npm ci`, exit code 1 and `ERESOLVE` on line 22. Line 31 shows why
the installed React version conflicts with the date picker's peer dependency.

### Local web app

```bash
uv run --locked python -m devops_copilot.serve
```

Open <http://127.0.0.1:8000> or use the port printed at startup if you set `PORT`.
In **Diagnose**, disable AI for a local rules-only run. Stop the server with Ctrl+C.
The app stores chat history and uploads in local SQLite. Review logs before sharing them.

For optional model settings, see [Configuration](#configuration). The interactive
[setup script](scripts/configure.py) checks supplied keys live and writes a local `.env` file.
To load those settings, insert `--env-file .env` after `uv run` in the server command.
Compose uses the configured host port and keeps container port 8000. See [deployment](DEPLOY.md).

### Connect GitHub on localhost (optional)

Use this on a trusted computer with one server process. A Student Pack subscription is not required.
The operator registers a [GitHub App](https://github.com/settings/apps/new) once.

1. Set the homepage to `http://127.0.0.1:8000` and callback URL to
   `http://127.0.0.1:8000/github/callback`. Match both ports to PORT if changed. Disable webhooks.
2. Grant **Actions** and **Contents** read-only access plus the required read-only metadata.
   Install on selected repositories. No write permissions, personal token or private signing key is needed.
3. Set `GH_APP_CLIENT_ID` and `GH_APP_CLIENT_SECRET` in the server environment using the app's client ID and
   client secret. Keep secrets out of chat, commits and frontend code. Start the local server as above.
4. Open the numeric loopback address, select **Connect GitHub**, authorize on GitHub and choose a repository.
   Selection immediately diagnoses its latest failed run using local rules, including comparison when available.
   This does not subscribe to future failures. The picker checks up to ten installations and the first page
   of repositories per installation. Private repositories stay disabled unless ALLOW_PRIVATE_REPOS is enabled.

Disconnect ends the local connection. Sign-in lasts up to one hour and is lost on restart.
Revoke the app in GitHub settings to withdraw GitHub authorization. Saved diagnoses remain in this browser's
chat history until deleted or expired. Later AI chat may include that history. Connecting GitHub does not
sign you into a shared chat account or change the credentials used for manually pasted URLs.

## What it does

### Diagnose a failure

The CLI can show up to 30 redacted lines from a repository-relative source location in the log.
It reads the current Git checkout after diagnosis, so the model never gets this preview.
The checkout may differ from the failed revision. Use `--no-source` for untrusted logs or shared output.
Only ordinary UTF-8 source files up to 512 KiB are eligible. Absolute paths, hidden files, links
and sensitive filenames are excluded. Review output before sharing because redaction is heuristic.

Paste a log, upload a `.log` file or give the URL of an Actions run. The steps are:

1. The app masks recognized secret patterns before saving the log or sending it to a model. The same happens to every chat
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

With an index and Gemini embeddings, docs mode retrieves GitHub Actions and Docker pages for answers with `[n]` citations. The app
checks that each number points to a retrieved source and warns when one does not. When the docs have no answer it says:
*"I couldn't find this in the documentation I have."* There are also modes for web search, code help, general chat and
attached files (PDF, DOCX, text).

## Command line

```bash
uv run --locked devops-copilot diagnose tests/fixtures/logs/npm-eresolve.log --no-llm --json
uv run --locked devops-copilot analyze . --no-llm
```

Replace the fixture path with your log, `-` for stdin, or a GitHub Actions run URL.
Run URLs need a read-only `GITHUB_TOKEN` and contact GitHub even with `--no-llm`.
Add `--workflow PATH` to supply a workflow file. `--no-llm` disables AI calls.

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

Without a model key the Action uses local rules and parsers on the runner. It must be a separate job, because GitHub offers the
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

These are regression checks for rules and parsers without an LLM. “Correct” means that the title and cause
match the expected whole words or phrases under scorer v2. This does not measure accuracy on unseen runs.

| Set | Correct | Partial | Incorrect | Abstained |
|---|---:|---:|---:|---:|
| Synthetic development | 33 | 0 | 0 | 1 |
| Former synthetic holdout, now regression only | 7 | 0 | 0 | 15 |
| Public development | 16 | 0 | 0 | 0 |

The table counts logs with a labeled cause. The tool also abstained on both synthetic symptom-only logs
and all three public symptom-only logs. The [public labels](eval/failures/real/README.md) are AI drafts
awaiting human review. The parser was developed with these examples.

Older experiments used different scoring or model settings. See the historical [failure results](eval/failures/results.md),
[retrieval results](eval/results_retrieval.md) and [answer review](eval/results_answers.md).
A citation can point to an existing page without supporting the answer.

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

The app reads environment variables. See the [example settings](.env.example). Keep credentials out of logs and Git.

| Variable | Default | Purpose |
|---|---|---|
| `PORT` | `8000` | Local server and Compose host port. The container listens on 8000. |
| `GEMINI_API_KEY` | – | Gemini key (AI Studio). Needed for docs search (embeddings) and web search. |
| `GROQ_API_KEY` | – | Optional. Enables Groq in the chain. |
| `LLM_PROVIDERS` | `gemini,groq,ollama` | Order of the chat chain; unconfigured providers are skipped. |
| `CHAT_MODEL` | `gemini-3.8-flash` | Primary Gemini chat model. |
| `CHAT_FALLBACK_MODELS` | `gemini-3.6-flash,gemini-3.5-flash-lite,gemini-3.1-flash-lite` | Gemini models tried on 429/5xx/timeouts before leaving Gemini. |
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
uv run --locked python -m devops_copilot.index_bundle download
```

The file is checked against the SHA-256 in `src/devops_copilot/docs_index.json` before it is used. It holds plain data
(text and vectors), no pickle files. The licences of the documentation are in
[DOCS_LICENSES.md](src/devops_copilot/DOCS_LICENSES.md). You still need a Gemini key, because each question is embedded.

For a custom index, [fetch the source docs](fetch_docs.sh) and use the [ingestion module](src/devops_copilot/ingest.py).
This sends document chunks to Gemini for embedding and can consume quota. The published bundle covers GitHub
Actions and Docker. The two AWS sample notes are outside that bundle.

## Operations

- `/health` says that the process runs. `/ready` also reports the database and the docs index (`missing`, `partial` or
  `ready`).
- Each request writes one JSON log line without message text, file contents or keys.
- `/metrics` returns 404 until you set `METRICS_TOKEN`. The optional [Compose monitoring profile](docker-compose.yml)
  includes Prometheus and Grafana.
- The server checks at startup and hourly for conversations inactive for over 30 days. Their messages and
  attachments are deleted together. Each browser has an anonymous HttpOnly owner cookie.

- For a server with HTTPS (EC2, Docker Compose, Caddy) see [DEPLOY.md](DEPLOY.md).

## Development

```bash
uv sync --locked
uv run --locked pytest -m speed tests/test_redact.py tests/test_speed_policy.py   # growth checks without coverage
uv run --locked pytest --cov                           # LLM, embedding and HTTP calls are faked; coverage floor 85%
uv run --locked ruff check . && uv run --locked ruff format --check . && uv run --locked mypy
uv run --locked actionlint && uv run --locked zizmor --offline .github action.yml
uv run --locked python eval/run_failures.py --check    # the rules must not get worse
```

The code is in `src/devops_copilot/` as flat modules; each file starts with a short description. CI runs the checks above, `pip-audit`, the action on a sample log, a Docker
build with a smoke test, and a Trivy scan. The weekly docs workflow uploads an artifact. Publishing a release is separate.

## WorkflowTrim

`workflowtrim_adapter.py` converts findings from the vendored, MIT-licensed WorkflowTrim detector into the app's API
shape. The repair path checks YAML, smell removal and job/step preservation, then compares actionlint and zizmor results
before it returns a diff. S1 (missing timeout), S4 (path filters) and S7 (full clone) are detect-only.
Choose a job timeout using recent successful runs. The analyzer has no timing history.

## Limitations

- The 37 rules and language parsers cover common failures. New or ambiguous errors may have no diagnosis.
- A comparison suggests possible links, and the changed files alone cannot establish a cause.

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
