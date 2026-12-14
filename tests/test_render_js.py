"""Markdown rendering in the web UI (static/index.html), run with Node. Skipped when Node is not installed."""

import json
import shutil
import subprocess
from pathlib import Path

import pytest

INDEX = Path(__file__).resolve().parents[1] / "src" / "devops_copilot" / "static" / "index.html"
NODE = shutil.which("node")
pytestmark = pytest.mark.skipif(NODE is None, reason="node not installed")


def render(text: str, sources: list[dict] | None = None) -> str:
    page = INDEX.read_text(encoding="utf-8")
    start = page.index("function escapeHtml")
    end = page.index("// ---------- Rendering helpers")
    script = page[start:end] + f"\nprocess.stdout.write(render({json.dumps(text)}, {json.dumps(sources or [])}));"
    assert NODE is not None
    return subprocess.run([NODE, "-e", script], capture_output=True, text=True, check=True, encoding="utf-8").stdout


def test_citation_after_closing_fence_stays_outside_the_block() -> None:
    # Shape of a real answer: every code block is followed by "``` [n]" on the closing line.
    text = (
        "Use a cache [3].\n\n### With actions/cache\n\n```yaml\n- uses: actions/cache@v4\n``` [6]\n\n"
        "### With setup-ruby\n\n```yaml\n- uses: ruby/setup-ruby@v1\n``` [4]"
    )
    sources = [{"n": n, "url": f"https://docs.github.com/{n}", "title": f"doc {n}"} for n in (3, 4, 6)]
    html = render(text, sources)
    assert html.count("<pre") == 2
    codes = [part.split("</code>")[0] for part in html.split("<code>")[1:]]
    assert codes == ["- uses: actions/cache@v4", "- uses: ruby/setup-ruby@v1"]
    assert "[6]" not in "".join(codes) and "###" not in "".join(codes)
    assert html.count('class="cite"') == 3  # [3], [6] and [4] are all links
    assert "<h5>With setup-ruby</h5>" in html


def test_text_after_a_code_block_is_kept() -> None:
    html = render("before\n```bash\necho hi\n```\nafter")
    assert "<p>before</p>" in html and "<p>after</p>" in html
    assert '<span class="lang">bash</span>' in html


def test_unclosed_block_while_streaming_is_code() -> None:
    html = render("intro\n```yaml\non: push")
    assert html.count("<pre") == 1 and "on: push" in html
