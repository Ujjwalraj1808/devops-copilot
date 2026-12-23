"""Fetching a job log: strict URLs, api.github.com only, and the token never leaves it."""

import httpx
import pytest

from devops_copilot import config, ghlogs

RUN = "https://github.com/acme/app/actions/runs/123"
SHA = "a" * 40
STORAGE = "https://productionresultssa1.blob.core.windows.net/log?sig=x"
TOKEN = "test-token-value"


class GitHub:
    """A fake api.github.com that records every request."""

    def __init__(self, **changes):
        self.requests: list[httpx.Request] = []
        self.run = {
            "repository": {"private": False},
            "path": ".github/workflows/ci.yml@refs/heads/main",
            "head_sha": SHA,
        }
        failed_step = {"name": "Build", "conclusion": "failure", "started_at": "2026-12-01T10:00:05Z", "completed_at": "2026-12-01T10:00:09Z"}  # fmt: skip
        self.jobs = [
            {"id": 7, "name": "lint", "status": "completed", "conclusion": "success"},
            {"id": 8, "name": "build", "status": "completed", "conclusion": "failure", "steps": [failed_step]},
        ]
        self.log = httpx.Response(302, headers={"location": STORAGE})
        self.stored = httpx.Response(200, text="line 1\n##[error]boom\n")
        self.workflow = httpx.Response(200, text="on: push\n")
        self.__dict__.update(changes)

    def __call__(self, request):
        self.requests.append(request)
        if request.url.host != "api.github.com":
            return self.stored
        path = request.url.path
        if path.endswith("/logs"):
            return self.log
        if path.endswith("/jobs"):
            return httpx.Response(200, json={"jobs": self.jobs})
        if "/contents/" in path:
            return self.workflow
        return self.run if isinstance(self.run, httpx.Response) else httpx.Response(200, json=self.run)

    def fetch(self, url=RUN):
        return ghlogs.fetch(ghlogs.parse_url(url), httpx.MockTransport(self))


@pytest.fixture(autouse=True)
def token(monkeypatch):
    monkeypatch.setenv("GITHUB_TOKEN", TOKEN)


@pytest.mark.parametrize(
    ("url", "job", "attempt"),
    [
        (RUN, None, None),
        (RUN + "/", None, None),
        (RUN + "/job/456", 456, None),
        (RUN + "/job/456?pr=1#step:3:9", 456, None),
        (RUN + "/attempts/2", None, 2),
    ],
)
def test_valid_urls(url, job, attempt):
    assert ghlogs.parse_url(url) == ghlogs.RunRef("acme", "app", 123, job, attempt)


@pytest.mark.parametrize(
    "url",
    [
        "http://github.com/acme/app/actions/runs/1",
        "https://github.com.evil.example/acme/app/actions/runs/1",
        "https://evil.example/https://github.com/acme/app/actions/runs/1",
        "https://user@github.com/acme/app/actions/runs/1",
        "https://github.com/acme/../actions/runs/1",
        "https://github.com/acme/app/actions/runs/1/../../../../user",
        "https://github.com/acme/app%2f..%2fx/actions/runs/1",
        "https://github.com/acme/app/actions/runs/abc",
        "https://github.com/acme/app/actions/runs/1\nHost: x",
        "https://github.com/acme/app/pull/1",
        "file:///etc/passwd",
        "http://169.254.169.254/latest/meta-data",
        "",
    ],
)
def test_other_urls_are_refused(url):
    try:
        ref = ghlogs.parse_url(url)
    except ghlogs.LogFetchError as e:
        assert e.status == 400
    else:  # the "/.." suffix is ignored: only the ids are used, never the rest of the URL
        assert ref == ghlogs.RunRef("acme", "app", 1)


def test_the_failed_job_is_fetched_and_the_token_stays_at_github():
    github = GitHub()
    got = github.fetch()
    assert got.text == "line 1\n##[error]boom\n" and (got.job, got.step) == ("build", "Build")
    assert got.run_url == RUN + "/job/8" and got.workflow == "on: push\n"
    hosts = {r.url.host: r.headers.get("authorization") for r in github.requests}
    assert hosts == {"api.github.com": f"Bearer {TOKEN}", "productionresultssa1.blob.core.windows.net": None}
    assert not any(TOKEN in str(r.url) for r in github.requests)


@pytest.mark.parametrize(
    "location",
    [
        "https://evil.example/log",
        "http://x.blob.core.windows.net/log",
        "https://blob.core.windows.net.evil.example/",
        "https://evilblob.core.windows.net/",
        "https://x.blob.core.windows.net:8443/",
        "http://169.254.169.254/",
        "",
    ],
)
def test_redirects_to_other_hosts_are_not_followed(location):
    github = GitHub(log=httpx.Response(302, headers={"location": location}))
    with pytest.raises(ghlogs.LogFetchError, match="unexpected host"):
        github.fetch()
    assert {r.url.host for r in github.requests} == {"api.github.com"}


def test_the_storage_host_may_not_redirect_again():
    github = GitHub(stored=httpx.Response(302, headers={"location": "https://evil.example/"}))
    with pytest.raises(ghlogs.LogFetchError, match="log storage answered HTTP 302"):
        github.fetch()


def test_private_repositories_are_off_by_default(monkeypatch):
    for repository in ({"private": True}, {}):
        with pytest.raises(ghlogs.LogFetchError, match="Private repositories"):
            GitHub(run={"repository": repository}).fetch()
    monkeypatch.setattr(config, "ALLOW_PRIVATE_REPOS", True)
    assert GitHub(run={"repository": {"private": True}}).fetch().workflow is None


@pytest.mark.parametrize(
    ("changes", "message", "status"),
    [
        ({"run": httpx.Response(404)}, "no such run", 404),
        ({"run": httpx.Response(401)}, "rejected GITHUB_TOKEN", 502),
        ({"run": httpx.Response(403, headers={"x-ratelimit-remaining": "0"})}, "rate limit", 429),
        ({"run": httpx.Response(200, text="<html>")}, "unexpected answer", 502),
        ({"log": httpx.Response(403)}, "signed-in users", 403),
        ({"log": httpx.Response(410)}, "deleted this log", 410),
        ({"jobs": [{"id": 1, "status": "completed", "conclusion": "success"}]}, "No job failed", 400),
        ({"jobs": [{"id": 1, "status": "in_progress", "conclusion": None}]}, "not finished", 400),
    ],
)
def test_errors_are_explained(changes, message, status):
    with pytest.raises(ghlogs.LogFetchError, match=message) as e:
        GitHub(**changes).fetch()
    assert e.value.status == status and TOKEN not in str(e.value)


def test_a_job_from_another_run_is_refused():
    with pytest.raises(ghlogs.LogFetchError, match="does not belong"):
        GitHub().fetch(RUN + "/job/999")


def test_size_time_and_network_limits(monkeypatch):
    monkeypatch.setattr(config, "MAX_REMOTE_LOG_BYTES", 5)
    with pytest.raises(ghlogs.LogFetchError, match="larger than") as e:
        GitHub().fetch()
    assert e.value.status == 413
    monkeypatch.setattr(config, "GITHUB_FETCH_SECONDS", -1)
    with pytest.raises(ghlogs.LogFetchError, match="too long"):
        GitHub().fetch()

    def offline(request):
        raise httpx.ConnectError("no route")

    with pytest.raises(ghlogs.LogFetchError, match="Could not reach GitHub"):
        ghlogs.fetch(ghlogs.parse_url(RUN), httpx.MockTransport(offline))


def test_a_missing_workflow_file_is_not_an_error():
    assert GitHub(workflow=httpx.Response(404)).fetch().workflow is None
    bad_path = GitHub(run={"repository": {"private": False}, "path": "../../secrets", "head_sha": SHA})
    assert bad_path.fetch().workflow_path is None
    assert not any("contents" in r.url.path for r in bad_path.requests)
