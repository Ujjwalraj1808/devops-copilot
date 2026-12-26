"""Command line: the same diagnosis and workflow analysis as the web app.

    devops-copilot diagnose build.log                    a log file, a GitHub Actions run URL, or - for stdin
    devops-copilot analyze .                             every workflow of a repository, one file, or - for stdin

Exit codes  diagnose: 0 cause found, 1 not enough evidence, 2 the input could not be read
            analyze:  0 no errors or security findings, 1 there are some, 2 a file or a tool could not be used
"""

import argparse
import json
import sys
from pathlib import Path
from typing import Any

from devops_copilot import analyze, config, diagnose, files, ghlogs, providers, retrieval, source_context

OK, FOUND, FAILED = 0, 1, 2
MAX_WORKFLOW_BYTES = 256 * 1024
GROUPS = (("Errors", "issues"), ("Security", "security"), ("Waste", "smells"))


class InputError(Exception):
    """The message is shown to the user."""


class NoDocs:
    """Stands in for the retriever when no index is installed. Opening Chroma would create a data folder here."""

    ready = False

    def search(self, query: str, embed: Any) -> list[dict]:
        return []

    def keyword_search(self, query: str, n: int) -> list[dict]:
        return []


def open_docs() -> Any:
    if config.CHROMA_DIR.is_dir():
        return retrieval.Retriever(config.CHROMA_DIR, config.BM25_PATH)
    return NoDocs()


def read(path: str, limit: int) -> str:
    """A text file or stdin (-), at most `limit` bytes. Also reads the UTF-16 files that PowerShell's > writes."""
    try:
        if path == "-":
            data = sys.stdin.buffer.read(limit + 1)
        else:
            with open(path, "rb") as f:
                data = f.read(limit + 1)
    except OSError as e:
        raise InputError(f"cannot read {path}: {e.strerror}") from e
    if len(data) > limit:
        raise InputError(f"{path} is larger than {limit // 1024:,} KB")
    try:
        text = files._decode(data)
    except files.FileError as e:
        raise InputError(f"{path}: {e}") from e
    if not text.strip():
        raise InputError(f"{path} is empty")
    return text


def _print_json(value: Any) -> None:
    print(json.dumps(value, indent=2, ensure_ascii=False))


# --- diagnose ---


def run_diagnose(args: argparse.Namespace) -> int:
    if args.log.lower().startswith(("https://", "http://")):
        request = diagnose.from_url(ghlogs.parse_url(args.log), compare=not args.no_compare)
    else:
        name = "stdin" if args.log == "-" else Path(args.log).name
        request = diagnose.Request(
            read(args.log, config.MAX_REMOTE_LOG_BYTES), source={"kind": "file", "name": name}
        )  # fmt: skip
    if args.workflow:
        request.workflow = read(args.workflow, MAX_WORKFLOW_BYTES)
    result = diagnose.diagnose(request, open_docs(), not args.no_llm, {})
    context = None if args.no_source else source_context.preview(result)
    if context:
        result["source_context"] = context
    if args.json:
        _print_json(result)
    else:
        print(diagnose.to_markdown(result))
        if context:
            print(f"Local source {context['file']}:{context['line']}")
            for row in context["lines"]:
                print(f"    {row['line']:>5} | {row['text']}")
        if result["notice"]:
            print(f"note: {result['notice']}", file=sys.stderr)
    return OK if result["status"] == "diagnosed" else FOUND


# --- analyze ---


def find_workflows(target: str) -> list[Path]:
    """The workflows of a repository, or the YAML files directly inside another folder."""
    path = Path(target)
    if path.is_file():
        return [path]
    if not path.is_dir():
        raise InputError(f"{target} does not exist")
    folder = path / ".github" / "workflows"
    folder = folder if folder.is_dir() else path
    found = sorted(p for p in folder.iterdir() if p.suffix in (".yml", ".yaml") and p.is_file())
    if not found:
        raise InputError(f"no workflow files (.yml, .yaml) in {folder}")
    return found


def analyze_text(name: str, text: str) -> dict:
    try:
        return {"file": name, **analyze.analyze(text)}
    except ValueError as e:  # invalid YAML is a finding about this file, the other files are still checked
        issue = {"tool": "yaml", "line": 1, "message": str(e)}
        return {"file": name, "issues": [issue], "security": [], "smells": [], "tools": {}, "diff": ""}


def explain(result: dict, docs: Any) -> str | None:
    """The AI explanation, or None when there is nothing to explain or no provider answers."""
    if not any(result[key] for _, key in GROUPS) or not result["tools"]:
        return None
    facts = {k: v for k, v in result.items() if k != "file"}
    try:
        return "".join(e.get("text", "") for e in analyze.explain(facts, "Explain these findings.", docs, {}))
    except providers.FAILOVER_ERRORS as e:
        print(f"note: no AI explanation ({type(e).__name__})", file=sys.stderr)
        return None


def format_analysis(result: dict) -> str:
    out = [f"== {result['file']}"]
    for title, key in GROUPS:
        for i, f in enumerate(result[key]):
            tags = " ".join(str(f[k]) for k in ("tool", "severity", "rule", "smell_id") if f.get(k))
            out += [f"{title}:"] if i == 0 else []
            out.append(f"  line {f['line']}: {f['message']} [{tags}]")
    if len(out) == 1:
        out.append("no findings")
    if result["diff"]:
        out += ["Proposed repair (static checks passed):", result["diff"].rstrip("\n")]
    elif result.get("repair_note") and result["repair_note"] != analyze.NO_SAFE_FIX:
        out.append(result["repair_note"])
    if result.get("explanation"):
        out += ["AI explanation:", result["explanation"]]
    return diagnose.CONTROL_RE.sub("", "\n".join(out)) + "\n"


def run_analyze(args: argparse.Namespace) -> int:
    if args.path == "-":
        inputs = [("stdin", read("-", MAX_WORKFLOW_BYTES))]
    else:
        inputs = [(p.as_posix(), read(str(p), MAX_WORKFLOW_BYTES)) for p in find_workflows(args.path)]
    docs = None if args.no_llm else open_docs()
    results = []
    for name, text in inputs:
        result = analyze_text(name, text)
        if docs is not None:
            result["explanation"] = explain(result, docs)
        results.append(result)
        if not args.json:
            print(format_analysis(result))
    if args.json:
        _print_json(results)
    missing = sorted({tool for r in results for tool, state in r["tools"].items() if state != "ok"})
    if missing:
        print(f"error: not checked, tool not available: {', '.join(missing)}", file=sys.stderr)
        return FAILED
    return FOUND if any(r["issues"] or r["security"] for r in results) else OK


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="devops-copilot", description="Diagnose failed CI runs and check workflows.")
    commands = parser.add_subparsers(dest="command", required=True)
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--json", action="store_true", help="print the full result as JSON")
    common.add_argument(
        "--no-llm", action="store_true", help="rules and linters only; nothing is sent to an AI provider"
    )
    d = commands.add_parser("diagnose", parents=[common], help="find the cause of a failed run")
    d.add_argument("log", help="log file, GitHub Actions run URL (needs GITHUB_TOKEN), or - for stdin")
    d.add_argument("--workflow", metavar="FILE", help="the workflow file, so that a fix can be proposed and checked")
    d.add_argument("--no-compare", action="store_true", help="skip comparison with a previous success")
    d.add_argument("--no-source", action="store_true", help="omit the redacted local source preview")
    d.set_defaults(run=run_diagnose)
    a = commands.add_parser("analyze", parents=[common], help="check workflow files")
    a.add_argument("path", help="repository folder, workflow file, or - for stdin")
    a.set_defaults(run=run_analyze)
    args = parser.parse_args(argv)
    for stream in (sys.stdout, sys.stderr):  # a Windows console may not be UTF-8
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")
    try:
        return args.run(args)
    except (InputError, ghlogs.LogFetchError) as e:
        print(f"error: {e}", file=sys.stderr)
        return FAILED


if __name__ == "__main__":
    sys.exit(main())
