"""scripts/configure.py: .env editing, port choice and the live checks (network faked)."""

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
import configure

EXAMPLE = """# header comment
GEMINI_API_KEY=
GROQ_API_KEY=
# GROQ_MODEL=qwen/qwen3.8-27b            # inline note
# PORT=8000                    # host port
"""


def test_parse_env_reads_values_and_ignores_comments():
    values = configure.parse_env('A=1\n# B=2\nC="three"  # note\nD=\n')
    assert values == {"A": "1", "C": "three", "D": ""}


def test_set_env_values_fills_existing_lines_and_placeholders_and_keeps_comments():
    out = configure.set_env_values(EXAMPLE, {"GEMINI_API_KEY": "g", "PORT": "8010", "NEW": "x"})
    assert out.splitlines() == [
        "# header comment",
        "GEMINI_API_KEY=g",
        "GROQ_API_KEY=",
        "# GROQ_MODEL=qwen/qwen3.8-27b            # inline note",
        "PORT=8010",
        "NEW=x",
    ]


def test_set_env_values_prefers_the_real_line_over_a_placeholder():
    out = configure.set_env_values("# PORT=8000\nPORT=8010\n", {"PORT": "8020"})
    assert out == "# PORT=8000\nPORT=8020\n"


def test_pick_port_uses_8000_when_free_else_the_first_free_candidate():
    assert configure.pick_port(is_free=lambda p: True) == 8000
    assert configure.pick_port(is_free=lambda p: p == 8012) == 8012


@pytest.mark.parametrize(
    ("status", "expected"),
    [(200, "ok"), (400, "invalid key"), (403, "invalid key"), (429, "valid, but rate-limited right now"),
     (0, "could not check (no internet?)"), (500, "unexpected HTTP 500")],
)  # fmt: skip
def test_check_gemini_sends_the_key_in_a_header_not_the_url(monkeypatch, status, expected):
    seen = {}

    def fake_get(url, headers, timeout=15):
        seen.update(url=url, headers=headers)
        return status, None

    monkeypatch.setattr(configure, "http_get", fake_get)
    assert configure.check_gemini("secret") == expected
    assert "secret" not in seen["url"] and seen["headers"] == {"x-goog-api-key": "secret"}


def test_check_groq_reports_a_missing_model(monkeypatch):
    body = {"data": [{"id": "qwen/qwen3.8-27b"}, {"id": "openai/gpt-oss-20b"}]}
    monkeypatch.setattr(configure, "http_get", lambda url, headers, timeout=15: (200, body))
    assert configure.check_groq("k", "qwen/qwen3.8-27b") == "ok"
    assert "is not offered" in configure.check_groq("k", "llama-3.3-70b-versatile")
    monkeypatch.setattr(configure, "http_get", lambda url, headers, timeout=15: (401, None))
    assert configure.check_groq("k", "m") == "invalid key"


def test_check_ollama(monkeypatch):
    monkeypatch.setattr(configure, "http_get", lambda url, headers, timeout=3: (0, None))
    assert configure.check_ollama("llama3.2:3b").startswith("not running")
    monkeypatch.setattr(configure, "http_get", lambda url, headers, timeout=3: (200, {"models": [{"name": "x"}]}))
    assert "ollama pull llama3.2:3b" in configure.check_ollama("llama3.2:3b")


def test_main_writes_env_without_printing_keys(monkeypatch, tmp_path, capsys):
    env = tmp_path / ".env"
    example = tmp_path / ".env.example"
    example.write_text(EXAMPLE, encoding="utf-8")
    monkeypatch.setattr(configure, "ENV_FILE", env)
    monkeypatch.setattr(configure, "EXAMPLE_FILE", example)
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.delenv("GROQ_API_KEY", raising=False)
    typed = iter(["gem-secret-123", ""])  # Gemini typed, Groq skipped
    monkeypatch.setattr(configure.getpass, "getpass", lambda prompt="": next(typed))
    monkeypatch.setattr(configure, "check_gemini", lambda key: "ok")
    monkeypatch.setattr(configure, "check_ollama", lambda model: "ok")
    monkeypatch.setattr(configure, "pick_port", lambda: 8010)

    assert configure.main() == 0
    values = configure.parse_env(env.read_text(encoding="utf-8"))
    assert values["GEMINI_API_KEY"] == "gem-secret-123" and values["GROQ_API_KEY"] == "" and values["PORT"] == "8010"
    assert "gem-secret-123" not in capsys.readouterr().out


def test_requests_carry_a_user_agent(monkeypatch):
    seen = {}

    class Resp:
        status = 200

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def read(self):
            return b"{}"

    def fake_urlopen(request, timeout):
        seen["ua"] = request.get_header("User-agent")
        return Resp()

    monkeypatch.setattr(configure.urllib.request, "urlopen", fake_urlopen)
    assert configure.http_get("https://example.test", {"Authorization": "Bearer k"}) == (200, {})
    assert seen["ua"] == configure.USER_AGENT


def test_groq_403_is_not_reported_as_a_bad_key(monkeypatch):
    monkeypatch.setattr(configure, "http_get", lambda url, headers, timeout=15: (403, None))
    assert "blocked" in configure.check_groq("k", "m")
