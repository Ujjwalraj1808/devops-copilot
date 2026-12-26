"""Optional bounded run comparison. Only the failed repository is queried."""

from urllib.parse import urlencode

from devops_copilot import ghlogs

BUDGET = 10


def _previous(session: ghlogs._Session, base: str, ref: ghlogs.RunRef, run: dict) -> tuple[dict, bool]:
    attempt = ref.attempt or int(run.get("run_attempt", 1))
    if attempt > 1:
        prior = session.json(f"{base}/actions/runs/{ref.run_id}/attempts/{attempt - 1}")
        if prior.get("conclusion") == "success":
            return prior, False
    workflow = int(run["workflow_id"])
    repo = run["repository"]
    origin = (run.get("head_repository") or {}).get("id")
    branch = run.get("head_branch")
    default = repo.get("default_branch")
    for fallback in (False, True):
        if fallback and not default:
            default = session.json(base)["default_branch"]
        name = default if fallback else branch
        identity = repo.get("id") if fallback else origin
        if not name or not identity or (fallback and name == branch and identity == origin):
            continue
        query = urlencode(
            {
                "event": run["event"],
                "branch": name,
                "status": "success",
                "created": "<" + run["created_at"],
                "per_page": 100,
            }
        )
        rows = session.json(f"{base}/actions/workflows/{workflow}/runs?{query}")["workflow_runs"]
        matches = [
            r
            for r in rows
            if r.get("workflow_id") == workflow
            and r.get("event") == run["event"]
            and r.get("conclusion") == "success"
            and r.get("head_branch") == name
            and (r.get("head_repository") or {}).get("id") == identity
            and r["created_at"] < run["created_at"]
            and r["id"] != ref.run_id
            and (r.get("updated_at") or r["created_at"]) <= run["created_at"]
        ]
        if matches:
            return max(matches, key=lambda r: (r["created_at"], r["id"])), fallback
    return {}, False


def compare(
    session: ghlogs._Session, base: str, ref: ghlogs.RunRef, run: dict, job: dict, workflow: str | None, text: str
) -> dict:
    previous, fallback = _previous(session, base, ref, run)
    if not previous:
        return {"notice": "No earlier successful run found for this workflow and event."}
    root = f"https://github.com/{ref.owner}/{ref.repo}"
    rid = int(previous["id"])
    attempt = int(previous.get("run_attempt", 1))
    return {
        "run_id": rid,
        "run_url": f"{root}/actions/runs/{rid}/attempts/{attempt}",
        "branch": previous["head_branch"],
        "fallback": fallback,
    }
