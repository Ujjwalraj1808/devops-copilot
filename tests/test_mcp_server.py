import asyncio
from pathlib import Path

import pytest
from mcp import Client
from test_analyze import INVALID, WITH_ARTIFACT
from test_chat import CHUNKS, FakeGemini, FakeRetriever

from devops_copilot import cli, mcp_server

LOG = (Path(__file__).parent / "fixtures/logs/actions-token-permission.log").read_text(encoding="utf-8")


@pytest.fixture(autouse=True)
def no_index(monkeypatch):
    monkeypatch.setattr(mcp_server, "docs", cli.NoDocs)
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)


def call(tool, **arguments):
    async def run():
        async with Client(mcp_server.server) as client:
            return await client.call_tool(tool, arguments)

    return asyncio.run(run())


def error(tool, **arguments):
    result = call(tool, **arguments)
    assert result.is_error
    return result.content[0].text


def test_only_read_only_tools_are_offered():
    async def run():
        async with Client(mcp_server.server) as client:
            return (await client.list_tools()).tools

    tools = asyncio.run(run())
    assert {t.name for t in tools} == {"diagnose_log", "analyze_workflow", "search_docs"}
    assert all(t.annotations.read_only_hint and not t.annotations.destructive_hint for t in tools)


def test_diagnose_log_uses_rules_only_and_redacts(monkeypatch):
    fake = FakeGemini(monkeypatch)
    token = "ghp_" + "a1B2" * 9
    result = call("diagnose_log", log=LOG + f"\ntoken {token}\n")
    assert result.structured_content["status"] == "diagnosed" and result.structured_content["method"] == "rules"
    assert token not in str(result) and fake.calls == []


def test_diagnose_log_input_errors():
    assert "exactly one" in error("diagnose_log")
    assert "exactly one" in error("diagnose_log", log="x", run_url="y")
    assert "not a GitHub Actions run URL" in error("diagnose_log", run_url="https://evil.example/")
    assert "too large" in error("diagnose_log", log="x" * 1_000_001)


def test_analyze_workflow():
    found = call("analyze_workflow", workflow=WITH_ARTIFACT).structured_content
    assert found["security"] and "+          retention-days: 7" in found["diff"]
    assert any(f["smell_id"] == "S1" for f in found["smells"]) and "timeout-minutes:" not in found["diff"]
    assert "Invalid YAML" in error("analyze_workflow", workflow=INVALID)


def test_search_docs(monkeypatch):
    assert "index_bundle download" in error("search_docs", query="cache")
    fake = FakeRetriever(CHUNKS)
    fake.ready = True
    monkeypatch.setattr(mcp_server, "docs", lambda: fake)
    monkeypatch.setenv("GEMINI_API_KEY", "test")
    FakeGemini(monkeypatch)
    (hit,) = call("search_docs", query="timeout", limit=1).structured_content["result"]
    assert set(hit) == {"title", "url", "text"}
    fake.keyword_search = lambda query, n: []
    monkeypatch.delenv("GEMINI_API_KEY")
    assert call("search_docs", query="timeout").structured_content["result"] == []
    assert "1 to 1000" in error("search_docs", query=" ")
