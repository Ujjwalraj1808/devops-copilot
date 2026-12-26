#!/usr/bin/env bash
# Body of action.yml: writes the diagnosis to the job summary and, if asked, to one pull request comment.
# It never fails the job: the run has failed already, and a second error would only hide the first one.
set -uo pipefail

report="$RUNNER_TEMP/devops-copilot.md"
args=()
[[ "${COMPARE:-true}" == "false" ]] && args+=(--no-compare)
[[ -z "${GEMINI_API_KEY}${GROQ_API_KEY}" ]] && args+=(--no-llm)
[[ -n "$WORKFLOW_FILE" ]] && args+=(--workflow "$WORKFLOW_FILE")
target="${LOG_FILE:-$GITHUB_SERVER_URL/$GITHUB_REPOSITORY/actions/runs/$GITHUB_RUN_ID/attempts/$GITHUB_RUN_ATTEMPT}"

echo '<!-- devops-copilot -->' >"$report"
# The report quotes the log, so it goes to a file: on stdout a quoted line could act as a workflow command.
uv run --quiet --project "$GITHUB_ACTION_PATH" --locked --no-dev --extra cli \
  devops-copilot diagnose "${args[@]}" -- "$target" >>"$report"
code=$?
if ((code > 1)); then
  echo "::warning::DevOps Copilot could not read the log. See the message above."
  exit 0
fi
cat "$report" >>"$GITHUB_STEP_SUMMARY"
echo "The diagnosis is in the job summary."

[[ "$COMMENT" == "true" && -n "$PR_NUMBER" ]] || exit 0
export GH_TOKEN="$GITHUB_TOKEN"
comments="repos/$GITHUB_REPOSITORY/issues/$PR_NUMBER/comments"
# Update our earlier comment instead of adding one per push.
own="$(gh api --paginate "$comments" --jq \
  '.[] | select(.user.type == "Bot" and (.body | startswith("<!-- devops-copilot -->"))) | .id' | head -n 1)"
if [[ "$own" =~ ^[0-9]+$ ]]; then
  gh api --silent -X PATCH "repos/$GITHUB_REPOSITORY/issues/comments/$own" -F "body=@$report"
else
  gh api --silent "$comments" -F "body=@$report"
fi || echo "::warning::DevOps Copilot could not comment (it needs pull-requests: write; forks only get a read token)."
exit 0
