"""Rate limiting behind a proxy, and body limits that do not depend on Content-Length."""

import pytest
from fastapi.testclient import TestClient
from test_chat import CHUNKS, FakeGemini, FakeRetriever

from devops_copilot import app as app_module
from devops_copilot import config, netguard

PROXY = "172.18.0.1"


@pytest.fixture
def make_client(monkeypatch):
    FakeGemini(monkeypatch)
    monkeypatch.setattr(app_module.retrieval, "Retriever", lambda *a: FakeRetriever(CHUNKS))
    opened = []

    def make(peer, trusted=(), base_url="http://testserver"):
        monkeypatch.setattr(config, "TRUSTED_PROXIES", netguard.parse_networks(",".join(trusted)))
        client = TestClient(app_module.app, client=(peer, 50000), base_url=base_url)
        client.__enter__()
        opened.append(client)
        return client

    yield make
    for client in opened:
        client.__exit__(None, None, None)


def hit(client, forwarded=None):
    headers = {"x-forwarded-for": forwarded} if forwarded else {}
    return client.post("/chat", json={"session_id": "s", "message": "hello"}, headers=headers).status_code


def test_users_behind_the_trusted_proxy_have_separate_buckets(make_client, monkeypatch):
    monkeypatch.setattr(config, "RATE_LIMIT_PER_MINUTE", 2)
    client = make_client(PROXY, trusted=["172.16.0.0/12"])
    assert [hit(client, "203.0.113.1") for _ in range(3)] == [200, 200, 429]
    assert hit(client, "203.0.113.2") == 200


def test_untrusted_peer_cannot_spoof_forwarded_for(make_client, monkeypatch):
    monkeypatch.setattr(config, "RATE_LIMIT_PER_MINUTE", 2)
    client = make_client("198.51.100.7", trusted=["172.16.0.0/12"])
    assert [hit(client, f"203.0.113.{i}") for i in range(3)] == [200, 200, 429]


def test_client_supplied_prefix_is_ignored_behind_the_proxy(make_client, monkeypatch):
    """The proxy appends the real address; everything left of it was sent by the client."""
    monkeypatch.setattr(config, "RATE_LIMIT_PER_MINUTE", 2)
    client = make_client(PROXY, trusted=["172.16.0.0/12"])
    assert [hit(client, f"10.9.9.{i}, 203.0.113.1") for i in range(3)] == [200, 200, 429]


@pytest.mark.parametrize(
    ("peer", "forwarded", "expected"),
    [
        ("172.18.0.1", ["203.0.113.5"], "203.0.113.5"),
        ("172.18.0.1", ["203.0.113.5, 172.18.0.9"], "203.0.113.5"),  # two trusted hops
        ("172.18.0.1", ["1.1.1.1", "203.0.113.5"], "203.0.113.5"),  # repeated header lines
        ("172.18.0.1", ["not-an-ip"], "172.18.0.1"),
        ("172.18.0.1", ["1.1.1.1, garbage"], "172.18.0.1"),
        ("172.18.0.1", [], "172.18.0.1"),
        ("8.8.8.8", ["203.0.113.5"], "8.8.8.8"),
        ("::ffff:172.18.0.1", ["203.0.113.5"], "203.0.113.5"),  # IPv4-mapped peer
        ("2001:db8:1:2:aaaa::1", [], "2001:db8:1:2::/64"),  # one bucket per IPv6 /64
        ("testclient", ["203.0.113.5"], "testclient"),
        (None, [], "unknown"),
    ],
)
def test_client_address(peer, forwarded, expected):
    assert netguard.client_address(peer, forwarded, netguard.parse_networks("172.16.0.0/12")) == expected


def test_bad_trusted_proxy_setting_fails_loudly():
    with pytest.raises(ValueError, match="TRUSTED_PROXIES"):
        netguard.parse_networks("172.16.0.0/12,caddy")


def test_secure_cookie_uses_forwarded_proto_only_from_the_proxy(make_client):
    https = {"x-forwarded-proto": "https"}
    assert "secure" in make_client(PROXY, ["172.16.0.0/12"]).get("/", headers=https).headers["set-cookie"].lower()
    assert (
        "secure" not in make_client("8.8.8.8", ["172.16.0.0/12"]).get("/", headers=https).headers["set-cookie"].lower()
    )


def test_idle_entries_are_removed():
    limiter = app_module.RateLimiter()
    for i in range(500):
        limiter.allow(f"ip-{i}", now=1000.0)
    limiter.allow("new", now=1061.0)
    assert set(limiter._hits) == {"new"}


@pytest.mark.parametrize(("path", "limit"), [("/chat", "MAX_BODY_BYTES"), ("/upload", "MAX_UPLOAD_BODY_BYTES")])
def test_body_limit_without_content_length(make_client, monkeypatch, path, limit):
    monkeypatch.setattr(app_module, limit, 5000)
    client = make_client("8.8.8.8")
    sent = []

    def chunks():
        for i in range(100):
            sent.append(i)
            yield b"x" * 1000

    response = client.post(path, content=chunks(), headers={"content-type": "application/json"})
    assert "content-length" not in response.request.headers
    assert response.status_code == 413 and response.json() == {"detail": "Request body is too large."}


def test_small_chunked_body_still_works(make_client):
    client = make_client("8.8.8.8")
    body = iter([b'{"session_id": "s", ', b'"message": "hello"}'])
    assert client.post("/chat", content=body, headers={"content-type": "application/json"}).status_code == 200
