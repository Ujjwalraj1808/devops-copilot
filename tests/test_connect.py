from urllib.parse import parse_qs, urlsplit

import httpx
from fastapi.testclient import TestClient

from devops_copilot import app, config


def test_connect(monkeypatch):
    monkeypatch.setenv("GH_APP_CLIENT_ID", "fake-id")
    monkeypatch.setenv("GH_APP_CLIENT_SECRET", "fake-secret")
    monkeypatch.setenv("PORT", "8000")
    monkeypatch.setattr(config, "ALLOW_PRIVATE_REPOS", False)
    base = "http://127.0.0.1:8000"
    client = TestClient(app.app, base_url=base, follow_redirects=False)
    other = TestClient(app.app, base_url=base)

    def fake(request):
        if request.url.host == "github.com":
            assert b"code_verifier=" in request.content
            return httpx.Response(200, json={"access_token": "fake-access"})
        assert request.headers["Authorization"] == "Bearer fake-access"
        if request.url.path == "/user/installations":
            return httpx.Response(200, json={"installations": [{"id": 4}]})
        if request.url.path == "/user/installations/4/repositories":
            return httpx.Response(
                200,
                json={
                    "repositories": [
                        {"full_name": "org/demo", "private": False},
                        {"full_name": "org/hidden", "private": True},
                    ]
                },
            )
        assert request.url.path == "/repos/org/demo/actions/runs"
        assert request.url.params["status"] == "failure"
        return httpx.Response(200, json={"workflow_runs": [{"id": 123, "conclusion": "failure"}]})

    monkeypatch.setattr(app.app.state, "rate_limiter", app.RateLimiter(), raising=False)
    login = client.get("/github/login")
    assert login.status_code == 303
    from devops_copilot import connect

    monkeypatch.setattr(connect, "transport", httpx.MockTransport(fake))
    query = parse_qs(urlsplit(login.headers["location"]).query)
    assert query["code_challenge_method"] == ["S256"]
    cb = "/github/callback?code=fake&state=" + query["state"][0]
    assert other.get(cb).status_code == 400
    assert client.get(cb).status_code == 303
    assert client.get(cb).status_code == 400
    assert client.get("/github/repos").json() == ["org/demo"]
    assert other.get("/github/repos").status_code == 401
    assert client.post("/github/logout", headers={"Origin": "https://evil.example"}).status_code == 403
    from devops_copilot import ghlogs, store

    class FakeRetriever:
        def keyword_search(self, *args):
            return []

    monkeypatch.setattr(app.app.state, "store", store.ConversationStore(config.ASSISTANT_DB), raising=False)
    monkeypatch.setattr(app.app.state, "retriever", FakeRetriever(), raising=False)

    def fetch(ref, *, access, compare):
        assert access == "fake-access" and ref.run_id == 123
        return ghlogs.FetchedLog(
            "npm ERR! code ERESOLVE", "org/demo", "https://github.com/org/demo/actions/runs/123", "ci", None, None, None
        )

    monkeypatch.setattr(ghlogs, "fetch", fetch)

    def select(repo):
        return client.post("/github/latest", headers={"Origin": base}, json={"repo": repo, "session_id": "abc"})

    assert select("org/hidden").status_code == 403
    response = select("org/demo")
    assert response.status_code == 200 and "ERESOLVE" in response.text and "fake-access" not in response.text
    assert "/github/latest" in client.get("/").text
    assert client.post("/github/logout", headers={"Origin": base}).status_code == 200
    assert client.get("/github/repos").status_code == 401
    login = client.get("/github/login")
    state = parse_qs(urlsplit(login.headers["location"]).query)["state"][0]
    assert client.get("/github/callback?code=fake&state=" + state).status_code == 303
    monkeypatch.setattr(connect, "transport", httpx.MockTransport(lambda req: httpx.Response(401)))
    assert client.get("/github/repos").status_code == 401
    monkeypatch.setattr(connect, "transport", httpx.MockTransport(fake))
    assert client.get("/github/repos").status_code == 401
    assert client.post("/github/logout", headers={"Origin": base}).status_code == 200
    assert client.get("/github/repos").status_code == 401
