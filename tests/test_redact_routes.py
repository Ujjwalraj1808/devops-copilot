"""Every way into the app removes secrets before the text is saved or leaves for an LLM or a web search."""

import base64
import json
import sqlite3
from contextlib import closing

import pytest
from fastapi.testclient import TestClient
from test_assistant import CHUNKS, FakeGemini, FakeRetriever
from test_files import make_docx, make_pdf

from devops_copilot import app as app_module
from devops_copilot import config

SECRET = "hunter2secret"
WORKFLOW = f"""on: push
jobs:
  a:
    runs-on: ubuntu-latest
    env:
      DB_PASSWORD: {SECRET}
    steps:
      - run: echo hi
        env:
          TOKEN: ${{{{ secrets.TOKEN }}}}
      - uses: actions/upload-artifact@cf430e030ddbb5b0abf93d22962f4752f3646cd9
        with:
          path: dist/
"""


@pytest.fixture
def fake(monkeypatch):
    return FakeGemini(monkeypatch)


@pytest.fixture
def client(monkeypatch, fake):
    with TestClient(app_module.app) as c:
        monkeypatch.setattr(app_module.app.state, "retriever", FakeRetriever(CHUNKS))
        yield c


def stored() -> str:
    with closing(sqlite3.connect(config.ASSISTANT_DB)) as db:
        return "\n".join(db.iterdump())


def done_event(response) -> dict:
    assert response.status_code == 200 and "event: error" not in response.text
    return json.loads(response.text.split("event: done\ndata: ")[1].split("\n")[0])


@pytest.mark.parametrize("mode", ["auto", "docs", "web", "general", "code"])
def test_chat_message_in_every_mode(client, fake, mode):
    message = f"Why does this fail? DB_PASSWORD={SECRET} docker login -u bob -p {SECRET}"
    response = client.post("/chat", json={"session_id": f"redact-{mode}", "message": message, "mode": mode})
    done = done_event(response)
    assert fake.calls and SECRET not in str(fake.calls) and SECRET not in stored() and SECRET not in response.text
    assert "2 secrets were removed" in done["notice"]


def test_chat_without_secrets_has_no_notice(client):
    done = done_event(client.post("/chat", json={"session_id": "redact-none", "message": "hello", "mode": "general"}))
    assert "notice" not in done


def test_pasted_failure_in_chat(client, fake):
    message = f"npm error code ERESOLVE\nDB_PASSWORD={SECRET}\n##[error]Process completed with exit code 1."
    done = done_event(client.post("/chat", json={"session_id": "redact-log", "message": message}))
    assert done["route"] == "diagnose" and "1 secret was removed" in done["notice"]
    assert SECRET not in str(fake.calls) and SECRET not in stored()


def test_pasted_workflow_in_chat(client, fake):
    message = f"Analyze this workflow:\n```yaml\n{WORKFLOW}\n```"
    response = client.post("/chat", json={"session_id": "redact-yaml", "message": message})
    done = done_event(response)
    assert done["route"] == "workflow" and "1 secret was removed" in done["notice"]
    assert fake.calls and SECRET not in str(fake.calls) and SECRET not in stored() and SECRET not in response.text
    assert "${{ secrets.TOKEN }}" in done["analysis"]["repaired_yaml"] and done["analysis"]["diff"]


def test_analyze_endpoint(client, fake):
    response = client.post("/analyze", json={"yaml_text": WORKFLOW})
    assert fake.calls and SECRET not in str(fake.calls) and SECRET not in response.text
    assert response.json()["redacted"] == 1 and "${{ secrets.TOKEN }}" in response.json()["repaired_yaml"]


FILES = {
    "notes.txt": f"DB_PASSWORD={SECRET}".encode(),
    "app.py": f'DB_PASSWORD = "{SECRET}"'.encode(),
    "ci.yml": WORKFLOW.encode(),
    "config.json": json.dumps({"password": SECRET}).encode(),
    "report.pdf": make_pdf([f"password: {SECRET}"]),
    "report.docx": make_docx([f"password: {SECRET}"]),
    "build.log": f"DB_PASSWORD={SECRET}".encode(),
}


@pytest.mark.parametrize("name", FILES)
def test_uploads_of_every_kind(client, fake, name):
    session = "redact-" + name.replace(".", "-")
    body = {"session_id": session, "filename": name, "content_b64": base64.b64encode(FILES[name]).decode()}
    uploaded = client.post("/upload", json=body).json()
    assert uploaded["redacted"] == 1 and SECRET not in stored()
    message = {"session_id": session, "message": "Explain it", "mode": "general", "file_ids": [uploaded["file_id"]]}
    done_event(client.post("/chat", json=message))
    assert fake.calls and "REDACTED" in fake.calls[-1]["message"] and SECRET not in str(fake.calls)
