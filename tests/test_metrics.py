import json
import re
from pathlib import Path

import pytest
import yaml
from fastapi.testclient import TestClient
from test_chat import CHUNKS, FakeRetriever

from devops_copilot import app as app_module
from devops_copilot import metrics

ROOT = Path(__file__).parent.parent


@pytest.fixture
def client(monkeypatch):
    fake = FakeRetriever(CHUNKS)
    fake.status = lambda: {"state": "ready", "chunks": 7, "expected": 7}
    fake.keyword_search = lambda query, n: []
    monkeypatch.setattr(app_module.retrieval, "Retriever", lambda *a: fake)
    with TestClient(app_module.app) as c:
        yield c


def test_metrics_are_hidden_without_the_token(client, monkeypatch):
    monkeypatch.delenv("METRICS_TOKEN", raising=False)
    assert client.get("/metrics").status_code == 404
    assert client.get("/metrics", headers={"Authorization": "Bearer "}).status_code == 404
    monkeypatch.setenv("METRICS_TOKEN", "secret")
    assert client.get("/metrics").status_code == 404
    assert client.get("/metrics", headers={"Authorization": "Bearer wrong"}).status_code == 404


def test_metrics_count_diagnoses_without_user_text(client, monkeypatch):
    monkeypatch.setenv("METRICS_TOKEN", "secret")
    log = "npm error code ERESOLVE private-name\ntoken ghp_" + "a1B2" * 9
    body = {"session_id": "m1", "text": log, "use_llm": False}
    assert client.post("/diagnose", json=body).status_code == 200
    r = client.get("/metrics", headers={"Authorization": "Bearer secret"})
    assert r.status_code == 200 and "set-cookie" not in r.headers
    assert re.search(r'copilot_diagnoses_total\{rule="npm-eresolve"\} [1-9]', r.text)
    assert re.search(r'copilot_requests_total\{route="/diagnose",status="200"\} [1-9]', r.text)
    assert re.search(r"copilot_redacted_secrets_total [1-9]", r.text)
    assert "copilot_docs_index_chunks 7.0" in r.text
    assert "private-name" not in r.text and "ghp_" not in r.text


def test_the_dashboard_uses_existing_metrics():
    text = metrics.render(0)[0].decode()
    names = set(re.findall(r"^# TYPE (\w+)", text, re.MULTILINE))
    dashboard = json.loads((ROOT / "monitoring/dashboard.json").read_text())
    for panel in dashboard["panels"]:
        for name in re.findall(r"copilot_\w+", panel["targets"][0]["expr"]):
            assert name in names or name.removesuffix("_bucket") in names
    compose = yaml.safe_load((ROOT / "docker-compose.yml").read_text(encoding="utf-8"))
    assert all(compose["services"][s]["profiles"] == ["monitoring"] for s in ("prometheus", "grafana"))
