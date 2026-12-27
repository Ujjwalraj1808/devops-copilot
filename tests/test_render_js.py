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


def test_numbered_sections_with_bullets():
    html = render("1. Diagnose\n\n- logs\n\n1. Compare\n\n- files\n\n1. Fix")
    assert html.count("<ol>") == 1 and html.count("<ul>") == 2
    assert "logs</li></ul></li><li>Compare" in html


def test_text_after_a_code_block_is_kept() -> None:
    html = render("before\n```bash\necho hi\n```\nafter")
    assert "<p>before</p>" in html and "<p>after</p>" in html
    assert '<span class="lang">bash</span>' in html


def test_unclosed_block_while_streaming_is_code() -> None:
    html = render("intro\n```yaml\non: push")
    assert html.count("<pre") == 1 and "on: push" in html


def render_card(diagnosis: dict) -> str:
    page = INDEX.read_text(encoding="utf-8")
    parts = page[page.index("function escapeHtml") : page.index("// ---------- Rendering helpers")]
    parts += page[page.index("const mark =") : page.index("function finalHtml")]
    script = parts + f"\nprocess.stdout.write(renderDiagnosis({json.dumps(diagnosis)}));"
    assert NODE is not None
    return subprocess.run([NODE, "-e", script], capture_output=True, text=True, check=True, encoding="utf-8").stdout


def test_diagnosis_card_escapes_the_log_and_shows_the_checks() -> None:
    evil = "<img src=x onerror=alert(1)>"
    checks = {"yaml": True, "actionlint": None, "zizmor": True, "workflowtrim": False, "new_issues": []}
    html = render_card(
        {
            "title": evil, "root_cause": evil, "confidence": "high", "method": "llm", "status": "diagnosed",
            "failing_step": evil, "exit_code": 1, "source": {"kind": "url", "url": "javascript:alert(1)", "repo": evil},
            "evidence": [{"line": 4, "text": evil}], "excerpt": [{"line": 3, "text": "x"}, {"line": 4, "text": evil}],
            "checks": {"evidence": True, "citations": False}, "fix": evil, "verify": evil, "sources": [],
            "redacted": {"jwt": 2}, "patch": {"diff": f"+{evil}", "content": evil, "checks": checks, "warnings": [evil]},
        }
    )  # fmt: skip
    assert "<img" not in html and "javascript:" not in html
    assert 'data-line="4"' in html and '<div data-n="4" class="hit">' in html
    assert "✓ Evidence is in the log" in html and "✗ Cites a source" in html and "actionlint did not run" in html
    assert "2 secrets were removed" in html and "Copy as GitHub comment" in html


@pytest.mark.parametrize(
    ("status", "label"),
    [("manual_review", "Manual review required"), ("checked", "Static checks passed"), ("failed", "Not verified")],
)
def test_patch_status_in_diagnosis_card(status, label):
    patch = {
        "verification_status": status,
        "warnings": [],
        "diff": "+ example",
        "content": "example",
        "checks": {"yaml": True, "actionlint": True, "zizmor": status != "failed", "new_issues": []},
    }
    html = render_card({"title": "Test", "method": "llm", "root_cause": "example", "checks": {}, "patch": patch})
    assert label in html


def test_github_chat_controls():
    page = INDEX.read_text(encoding="utf-8")
    start = page.index("async function githubPanel")
    end = page.index("// ---------- Start", start)
    script = (
        """
const assert=require('node:assert/strict');
const nodes={}, $=id=>nodes[id]??={hidden:false,options:[],add(o){this.options.push(o)},replaceChildren(){this.options=[]}};
const location={hostname:"127.0.0.1"}, conversationId="test", busy=false;
class Option {constructor(text,value){this.value=value}}
const chat={contains:()=>true,querySelector:()=>null}, addUser=()=>{},scrollDown=()=>{};
let status=401, sent;
const fetch=async()=>({status,ok:status===200,json:async()=>["org/repo"]});
const run=async(body,label,path)=>{sent={body,path}};
"""
        + page[start:end]
        + """
(async()=>{
 await githubPanel();
 assert.equal($("githubLogin").hidden,false);
 assert.equal($("githubRepo").hidden,true);
 status=200;
 await githubPanel();
 assert.equal($("githubLogin").hidden,true);
 const select=$("githubRepo");
 assert.equal(select.hidden,false);
 assert.equal(select.options[1].value,"org/repo");
 select.value="org/repo"; await select.onchange();
 assert.deepEqual(sent,{body:{session_id:"test",repo:"org/repo"},path:"/github/latest"});
 status=401; await githubPanel();
 assert.equal(select.options.length,0);
 assert.equal($("githubLogin").hidden,false);
 status=403; await githubPanel();
 assert.equal($("githubLogin").hidden,true);
 assert.equal(select.hidden,true);
})()
"""
    )
    assert NODE
    subprocess.run([NODE, "-e", script], check=True)
