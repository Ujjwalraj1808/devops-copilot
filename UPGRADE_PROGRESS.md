# Upgrade progress: CI failure doctor

Branch `upgrade/failure-doctor`. Read this first in a new session.

## Done
### Phase 1: fix what is broken
1. Privacy: anonymous owner cookie, all conversation and file access scoped, 404 for others. Old databases are backed up
   to `assistant.db.bak-<time>` on first start; their chats have no owner and stay hidden.
2. Rate limit: `TRUSTED_PROXIES`, spoofed headers ignored, idle entries removed, chunked bodies limited.
3. Long logs: head, tail and error windows, omissions marked (`logtext.py`).
4. Routing: `diagnose` route, time words no longer mean web, refusal fallback, `extract_yaml` fixes, 76 routing cases.
5. `refresh-docs.yml`: both failed runs ended with exit code 126, because `fetch_docs.sh` was not executable (already
   fixed on main in `961a5a1`). It now restores the previous index, embeds only changes and fails when incomplete.
6. `index_bundle` (download / restore / pack), JSON keyword index, licence notices, release files in `dist/`.
7. `<you>`, stale facts and AWS claims fixed; `/ready`; index note in the UI.

### Phase 2: CI failure doctor
`redact.py`, `ghlogs.py`, `known_failures.yaml` (34 entries, each with a fixture log), `diagnose.py`, `POST /diagnose`, the
"Diagnose failure" UI mode. Checked live with Gemini and Groq on synthetic logs.

### Phase 3: workflow security
- zizmor 1.33.1 beside actionlint; findings grouped as errors, security and waste; duplicates removed; missing tools shown.
- WorkflowTrim S3 false positive for `astral-sh/setup-uv` with `enable-cache` fixed; upstream patch in
  `dist/workflowtrim-setup-uv-cache.patch` (against upstream commit `6bfac19`).
- LLM patches are labelled "AI suggestion" and checked by all tools. This repo: actions pinned, Dependabot, zizmor in CI.

### Phase 4: CLI, GitHub Action, MCP server
- `cli.py` (`devops-copilot diagnose|analyze`, stdin, `--json`, `--no-llm`, exit codes 0/1/2).
- `action.yml` + `scripts/action.sh`: job summary, optional PR comment, rules only without a key. CI runs it on a fixture.
- `mcp_server.py`: `diagnose_log`, `analyze_workflow`, `search_docs`; read-only, no chat model. Checked over stdio.
- UTF-16 text files (PowerShell's `>`) were rejected as binary; fixed in `files.py`.

### Phase 5: evaluation and operations
- `eval/run_failures.py`: 34 dev + 24 holdout logs, rules only and rules + LLM. The rules check runs in CI.
- `eval/run_docs.py`: 64 harder questions; vector, BM25 and hybrid compared; answers checked by an LLM judge.
- The word "verified" is gone for citations: 130 of 144 cited sentences were judged supported.
- `/metrics` behind `METRICS_TOKEN`, Compose profile `monitoring`, `LLM_BUDGET_SECONDS`.
- README rewritten; its quick start was run in a fresh clone (without Docker).

## Next
- Nothing open in the plan. Ideas from the results: hybrid search ranks slightly worse than vector search alone, and 8 of 50
  answerable docs questions were refused by Flash-Lite.

## Not verified
- The monitoring profile (Prometheus, Grafana) was never started; `docker compose config` accepts it. The Docker image itself
  passed its build, `/health` smoke test and Trivy scan in CI (PR 3), but zizmor was not run inside it.
- PR comments of the GitHub Action. The rest of it was tested on 2026-12-23 on a job that failed on purpose (rules only,
  temporary branch, since deleted): https://github.com/Ujjwalraj1808/devops-copilot/actions/runs/51225260367
- Fetching logs from a run URL with a personal `GITHUB_TOKEN`. The same code worked with the token of an Actions job.
- The new `refresh-docs.yml` has not run on GitHub, and it is unknown whether the `GEMINI_API_KEY` secret exists there.
- `index_bundle download` against the real release: the release is not published yet (restoring the same file works).
- The full step logs of the two failed runs need a GitHub login; only their exit code was read.

## For the maintainer
- Apply the WorkflowTrim patch upstream: `git apply workflowtrim-setup-uv-cache.patch`.
- Publish the index: create a release with tag `docs-index-2026-12-15` and upload `dist/docs-index.zip` and
  `dist/docs-index.zip.sha256`. The tag and hash are already pinned in `src/devops_copilot/docs_index.json`.
