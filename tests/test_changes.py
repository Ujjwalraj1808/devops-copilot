import httpx
from test_ghlogs import RUN, GitHub

OLD = "b" * 40


class History(GitHub):
    def __init__(self):
        super().__init__()
        self.run.update(
            id=123,
            workflow_id=7,
            head_branch="topic",
            event="push",
            created_at="2026-01-03T00:00:00Z",
            head_repository={"id": 1},
        )
        self.run["repository"].update(default_branch="main", id=1)
        self.good = dict(self.run, id=99, conclusion="success", head_sha=OLD, created_at="2026-01-01T00:00:00Z")
        self.runs = [self.good]
        self.diff = {"status": "ahead", "total_commits": 2, "files": []}
        self.problem = None
        self.prior = None
        self.old_log = ""
        self.old_yaml = "on: push"

    def __call__(self, request):
        path = request.url.path
        if "/workflows/7/runs" in path:
            self.requests.append(request)
            if self.problem:
                return self.problem(request)
            return httpx.Response(200, json={"workflow_runs": self.runs})
        if "/compare/" in path:
            self.requests.append(request)
            return httpx.Response(200, json=self.diff)
        if path.endswith("/attempts/1"):
            self.requests.append(request)
            return httpx.Response(200, json=self.prior)
        if path.endswith("/99/jobs"):
            self.requests.append(request)
            return httpx.Response(200, json={"jobs": [{"id": 44, "name": "build", "conclusion": "success"}]})
        if path.endswith("/44/logs"):
            self.requests.append(request)
            return httpx.Response(302, headers={"location": "https://logs.blob.core.windows.net/previous"})
        if path.endswith("/previous"):
            self.requests.append(request)
            return httpx.Response(200, text=self.old_log)
        if request.url.params.get("ref") == OLD:
            self.requests.append(request)
            return httpx.Response(200, text=self.old_yaml)
        return super().__call__(request)


def test_newest_before_failure_same_identity():
    h = History()
    h.runs.extend(
        [
            dict(h.good, **change)
            for change in (
                {"id": 100, "created_at": "2026-01-02T00:00:00Z"},
                {"event": "schedule"},
                {"workflow_id": 2},
                {"created_at": "2026-01-04T00:00:00Z"},
                {"conclusion": "failure"},
            )
        ]
    )
    assert h.fetch().comparison["run_id"] == 100
    assert "status=success" in str(h.requests[5].url)


def test_fork_same_branch_name_and_deleted_branch_fallback():
    h = History()
    h.run.update(event="pull_request", head_repository={"id": 9})
    h.runs = [dict(h.good, event="pull_request"), dict(h.good, event="pull_request", head_branch="main", id=88)]
    for branch in ("topic", None):
        h.run["head_branch"] = branch
        result = h.fetch().comparison
        assert result["fallback"] and result["branch"] == "main" and result["run_id"] == 88


def test_rerun_prior_attempt():
    h = History()
    h.run["run_attempt"] = 2
    h.prior = dict(h.run, run_attempt=1, conclusion="success")
    assert h.fetch(RUN + "/attempts/2").comparison["run_url"].endswith("/123/attempts/1")


def test_first_run():
    h = History()
    h.runs = []
    assert "No earlier" in h.fetch().comparison["notice"]
