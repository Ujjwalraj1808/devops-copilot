"""Fetch the log of a failed GitHub Actions job from a run or job URL.

The user's URL is only parsed, never requested: owner, repository and ids are taken out with a strict pattern and used
to build api.github.com addresses. The log endpoint answers with a redirect to GitHub's log storage; that one redirect is
followed without the token, and only to GitHub's own storage hosts.
"""

import os
import re
import time
from dataclasses import dataclass
from urllib.parse import urlsplit

import httpx

from devops_copilot import config

API = "https://api.github.com"
RUN_URL_RE = re.compile(
    r"https://github\.com/(?P<owner>[A-Za-z0-9](?:[A-Za-z0-9-]{0,38}))/(?P<repo>[A-Za-z0-9._-]{1,100})/actions/runs/"
    r"(?P<run>[0-9]{1,19})(?:/attempts/(?P<attempt>[0-9]{1,4}))?(?:/job/(?P<job>[0-9]{1,19}))?(?=$|[/?#\s)>\"'`,.])"
)
STORAGE_SUFFIXES = (".actions.githubusercontent.com", ".blob.core.windows.net")
WORKFLOW_PATH_RE = re.compile(r"^\.github/workflows/[A-Za-z0-9._-]{1,100}\.ya?ml$")
MAX_WORKFLOW_BYTES = 256 * 1024
FAILED = ("failure", "timed_out", "startup_failure")
NEEDS_TOKEN = (
    "GitHub gives job logs only to signed-in users. Set a read-only GITHUB_TOKEN on the server, or download the log from "
    "the run page and paste or upload it here."
)


class LogFetchError(RuntimeError):
    """The log could not be fetched. The message is safe to show; `status` is the HTTP status for our own API."""

    def __init__(self, message: str, status: int = 502):
        super().__init__(message)
        self.status = status


@dataclass(frozen=True)
class RunRef:
    owner: str
    repo: str
    run_id: int
    job_id: int | None = None
    attempt: int | None = None


@dataclass
class FetchedLog:
    text: str
    repo: str
    run_url: str
    job: str
    step: str | None  # the failed step, from the API
    step_started: str | None
    step_completed: str | None
    workflow_path: str | None = None
    workflow: str | None = None
    comparison: dict | None = None


def find_url(text: str) -> RunRef | None:
    """The first Actions run or job URL in the text."""
    m = RUN_URL_RE.search(text)
    if not m or m["repo"] in (".", ".."):
        return None
    return RunRef(
        m["owner"],
        m["repo"],
        int(m["run"]),
        int(m["job"]) if m["job"] else None,
        int(m["attempt"]) if m["attempt"] else None,
    )


def parse_url(url: str) -> RunRef:
    """For input that must be a run URL and nothing else."""
    url = url.strip()
    ref = find_url(url) if RUN_URL_RE.match(url) and not re.search(r"\s", url) else None
    if ref is None:
        raise LogFetchError(
            "That is not a GitHub Actions run URL. Expected https://github.com/OWNER/REPO/actions/runs/ID", 400
        )
    return ref


class _Session:
    """One fetch: shared deadline, and a client that never follows redirects by itself."""

    def __init__(self, token: str | None, transport: httpx.BaseTransport | None):
        self.remaining: int | None = None
        self.token = token
        self.deadline = time.monotonic() + config.GITHUB_FETCH_SECONDS
        self.client = httpx.Client(
            timeout=httpx.Timeout(10, connect=5), follow_redirects=False, transport=transport, trust_env=False
        )

    def read(self, url: str, limit: int, headers: dict[str, str]) -> tuple[httpx.Response, bytes]:
        if self.remaining is not None:
            if self.remaining <= 0 or time.monotonic() >= self.deadline:
                raise LogFetchError("Comparison request budget exhausted.", 504)
            self.remaining -= 1
        body = bytearray()
        try:
            with self.client.stream("GET", url, headers=headers) as response:
                for block in response.iter_bytes():
                    body += block
                    if len(body) > limit:
                        raise LogFetchError(
                            f"The log is larger than {limit // (1024 * 1024)} MB. Download it and upload the failing part.", 413
                        )  # fmt: skip
                    if time.monotonic() > self.deadline:
                        raise LogFetchError("GitHub took too long to send the log. Try again or upload it.", 504)
        except httpx.TimeoutException as e:
            raise LogFetchError("GitHub did not respond in time. Try again or upload the log.", 504) from e
        except httpx.HTTPError as e:
            raise LogFetchError(f"Could not reach GitHub ({type(e).__name__}).") from e
        return response, bytes(body)

    def api(self, path: str, limit: int = 4 * 1024 * 1024, accept: str = "application/vnd.github+json"):
        headers = {"Accept": accept, "X-GitHub-Api-Version": "2022-11-28", "User-Agent": "devops-copilot"}
        if self.token:
            headers["Authorization"] = f"Bearer {self.token}"
        return self.read(API + path, limit, headers)

    def json(self, path: str) -> dict:
        response, body = self.api(path)
        _check(response)
        try:
            data = httpx.Response(200, content=body).json()
        except ValueError as e:
            raise LogFetchError("GitHub sent an unexpected answer.") from e
        if not isinstance(data, dict):
            raise LogFetchError("GitHub sent an unexpected answer.")
        return data


class AuthorizationRejected(LogFetchError):
    """GitHub rejected the credential supplied for this request."""


def _check(response: httpx.Response) -> None:
    code = response.status_code
    if code == 200:
        return
    if code in (403, 429) and response.headers.get("x-ratelimit-remaining") == "0":
        raise LogFetchError("The GitHub API rate limit is used up. Wait, or set GITHUB_TOKEN on the server.", 429)
    if code == 404:
        raise LogFetchError("GitHub has no such run, or it is private.", 404)
    if code == 401:
        raise AuthorizationRejected("GitHub rejected GITHUB_TOKEN. It may have expired.")
    raise LogFetchError(f"GitHub answered HTTP {code}.")


def _pick_job(jobs: list[dict], ref: RunRef) -> dict:
    if ref.job_id is not None:
        job = next((j for j in jobs if j.get("id") == ref.job_id), None)
        if job is None:
            raise LogFetchError("That job does not belong to this run.", 404)
        return job
    job = next((j for j in jobs if j.get("conclusion") in FAILED), None)
    if job is None:
        if any(j.get("status") != "completed" for j in jobs):
            raise LogFetchError("The run has not finished yet and no job has failed so far.", 400)
        raise LogFetchError("No job failed in this run.", 400)
    return job


def _job_log(session: _Session, base: str, job_id: int) -> str:
    response, _ = session.api(f"{base}/actions/jobs/{job_id}/logs")
    if response.status_code == 403 and response.headers.get("x-ratelimit-remaining") != "0":
        raise LogFetchError(NEEDS_TOKEN, 403)
    if response.status_code == 410:
        raise LogFetchError("GitHub has already deleted this log (logs expire). Re-run the job to get a new one.", 410)
    if response.status_code not in (301, 302, 307):
        _check(response)
        raise LogFetchError("GitHub sent an unexpected answer.")
    location = response.headers.get("location", "")
    target = urlsplit(location)
    if (
        target.scheme != "https"
        or target.port not in (None, 443)
        or not (target.hostname or "").endswith(STORAGE_SUFFIXES)
    ):
        raise LogFetchError("GitHub redirected the log to an unexpected host; it was not fetched.")
    # A signed link: no Authorization header may be sent to the storage host.
    stored, body = session.read(location, config.MAX_REMOTE_LOG_BYTES, {"User-Agent": "devops-copilot"})
    if stored.status_code != 200:
        raise LogFetchError(f"GitHub's log storage answered HTTP {stored.status_code}.")
    return body.decode("utf-8-sig", errors="replace")


def _workflow(session: _Session, base: str, run: dict) -> tuple[str | None, str | None]:
    """The workflow file at the commit that failed. Optional: without it there is only no patch."""
    path = str(run.get("path") or "").split("@")[0]
    sha = str(run.get("head_sha") or "")
    if not WORKFLOW_PATH_RE.match(path) or not re.fullmatch(r"[0-9a-f]{40}", sha):
        return None, None
    try:
        response, body = session.api(
            f"{base}/contents/{path}?ref={sha}", MAX_WORKFLOW_BYTES, "application/vnd.github.raw+json"
        )
    except LogFetchError:
        return path, None
    return path, body.decode("utf-8", errors="replace") if response.status_code == 200 else None


def fetch(
    ref: RunRef, transport: httpx.BaseTransport | None = None, *, compare: bool = True, access: str | None = None
) -> FetchedLog:
    from devops_copilot import changes

    session = _Session(access if access is not None else os.environ.get("GITHUB_TOKEN") or None, transport)
    base = f"/repos/{ref.owner}/{ref.repo}"
    with session.client:
        run = session.json(f"{base}/actions/runs/{ref.run_id}")
        repository = run.get("repository") or {}
        if repository.get("private") is not False and not config.ALLOW_PRIVATE_REPOS:
            raise LogFetchError("Private repositories are turned off on this server (ALLOW_PRIVATE_REPOS).", 403)
        attempt = f"/attempts/{ref.attempt}" if ref.attempt else ""
        jobs = session.json(f"{base}/actions/runs/{ref.run_id}{attempt}/jobs?per_page=100").get("jobs") or []
        job = _pick_job(jobs, ref)
        step: dict = next((s for s in job.get("steps") or [] if s.get("conclusion") in FAILED), {})
        text = _job_log(session, base, int(job["id"]))
        path, workflow = _workflow(session, base, run)
        comparison = None
        if compare:
            session.remaining = changes.BUDGET
            try:
                comparison = changes.compare(session, base, ref, run, job, workflow, text)
            except LogFetchError as exc:
                comparison = {"notice": changes.failure(exc)}
            except (ValueError, TypeError, KeyError, AttributeError, RecursionError, IndexError, OverflowError):
                comparison = {"notice": "Comparison unavailable. GitHub metadata could not be read."}
    return FetchedLog(
        text=text,
        repo=f"{ref.owner}/{ref.repo}",
        run_url=f"https://github.com/{ref.owner}/{ref.repo}/actions/runs/{ref.run_id}/job/{int(job['id'])}",
        job=str(job.get("name") or ""),
        step=step.get("name"),
        step_started=step.get("started_at"),
        step_completed=step.get("completed_at"),
        workflow_path=path,
        workflow=workflow,
        comparison=comparison,
    )
