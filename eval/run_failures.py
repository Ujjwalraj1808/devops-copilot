"""Score the CI failure doctor on eval/failures/cases.jsonl: rules only, and optionally rules + LLM.

    python eval/run_failures.py                    rules only, no network, no keys (runs in CI with --check)
    python eval/run_failures.py --llm              also with the provider chain; needs a key and costs one call per log
    python eval/run_failures.py --llm --set holdout --pause 5

Both sets are synthetic. The original `holdout` has been seen and is retained for regression only.
Public dev logs have draft labels. Use --set real-dev to isolate them for optional model runs.

Scorer v1 uses substrings. Scorer v2 requires a whole word or phrase from each group.
Some groups matched means partial. No groups matched means incorrect. Neither is semantic validation.
"""

import argparse
import gzip
import json
import re
import sys
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, cast

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

from devops_copilot import cli, config, diagnose, retrieval

CASES = ROOT / "eval" / "failures" / "cases.jsonl"
RESULTS = ROOT / "eval" / "failures" / "results-v2.md"
REAL_CASES = CASES.parent / "real/dev/cases.jsonl"
REAL_RESULTS = REAL_CASES.parent / "results-v2.md"
# --check fails below these: the rules-only result when this evaluation was written.
FLOOR = {
    "dev": {"step": 32, "evidence": 34, "correct": 34},
    "holdout": {"step": 23, "evidence": 11, "correct": 5, "wrong": 1, "quiet": 2},
}
V2_FLOOR = {
    "dev": {"correct": 31, "incorrect": 1},
    "holdout": {"correct": 4, "incorrect": 1},
}
METRICS = (
    ("step", "Failing step found"),
    ("evidence", "Expected line is in the evidence"),
    ("correct", "Cause correct"),
    ("partial", "Cause partial"),
    ("incorrect", "Cause incorrect"),
    ("abstained", "No cause given although there is one"),
    ("quiet", "No cause given when the log has none"),
)


def score(case: dict, result: dict, *, version: int = 2, recognition: bool = False) -> dict[str, bool | None]:
    """One value per metric; None when the metric does not apply to this log."""
    diagnosed = result["status"] == "diagnosed"
    # The historical recognition gate also tests symptom titles against the original keywords.
    # Reported scores always use the real diagnosis status.
    if recognition and "test_failure" in result:
        diagnosed = True
    step = result["failing_step"] == case["step"] if case["step"] else None
    if case["cause"] is None:
        return {
            "step": step,
            "evidence": None,
            "correct": None,
            "wrong": None,
            "partial": None,
            "incorrect": None,
            "abstained": None,
            "quiet": not diagnosed,
        }
    text = f"{result['title']} {result['root_cause']}".lower()

    def matches(word: str) -> bool:
        if version == 1:
            return word in text
        phrase = r"\s+".join(map(re.escape, word.lower().split()))
        return bool(phrase and re.search(rf"(?<!\w){phrase}(?!\w)", text))

    hits = sum(any(matches(word) for word in group) for group in case["cause"])
    match = hits == len(case["cause"])
    partial = version == 2 and 0 < hits < len(case["cause"])
    return {
        "step": step,
        "evidence": any(case["evidence"] in e["text"] for e in result["evidence"]),
        "correct": diagnosed and match,
        "wrong": diagnosed and not match,  # legacy aggregate includes partial
        "partial": diagnosed and partial,
        "incorrect": diagnosed and not match and not partial,
        "abstained": not diagnosed,
        "quiet": None,
    }


def public_text(case: dict) -> str:
    """Never let a label file select arbitrary local files for the model."""
    root = REAL_CASES.parent
    path = root / f"{case['id']}.log.gz"
    if (
        not re.fullmatch(r"[\w.-]+", case["id"])
        or path.is_symlink()
        or path.resolve().parent != root.resolve()
        or path.relative_to(ROOT).as_posix() != case["log"]
    ):
        raise ValueError("Invalid real dev log path")
    with gzip.open(path, "rb") as source:
        data = source.read(10 * 1024 * 1024 + 1)
    if len(data) > 10 * 1024 * 1024:
        raise ValueError("Oversized real dev log")
    return data.decode("utf-8")


def run(cases: list[dict], use_llm: bool, pause: float = 0) -> list[dict]:
    rows, docs = [], cast(retrieval.Retriever, cli.NoDocs())
    for case in cases:
        text = public_text(case) if case["set"] == "real dev" else (ROOT / case["log"]).read_text(encoding="utf-8")
        stats: dict[str, Any] = {}
        started = time.perf_counter()
        result = diagnose.diagnose(diagnose.Request(text), docs, use_llm, stats)
        rows.append(
            {
                "id": case["id"],
                "set": case["set"],
                "method": result["method"],
                "title": result["title"],
                "seconds": time.perf_counter() - started,
                "llm_error": stats.get("llm_error") or ("rejected" if stats.get("llm_rejected") else ""),
                "provider": stats.get("provider", ""),
                **score(case, result),
                "v1": score(case, result, version=1),
                "legacy": score(case, result, version=1, recognition=True),
            }
        )
        if use_llm:
            print(f"{rows[-1]['seconds']:5.1f}s {case['id']}: {result['title']} {rows[-1]['llm_error']}", flush=True)
            time.sleep(pause)
    return rows


def rate(rows: list[dict], metric: str) -> tuple[int, int]:
    values = [r[metric] for r in rows if r[metric] is not None]
    return sum(values), len(values)


def table(runs: dict[str, list[dict]]) -> str:
    columns = [
        (name, s) for name in runs for s in ("dev", "holdout", "real dev") if any(r["set"] == s for r in runs[name])
    ]
    lines = [
        "| Metric | " + " | ".join(f"{name}, {s}" for name, s in columns) + " |",
        "|---" * (len(columns) + 1) + "|",
    ]
    for key, label in METRICS:
        cells = []
        for name, s in columns:
            hits, total = rate([r for r in runs[name] if r["set"] == s], key)
            cells.append(f"{hits}/{total} ({hits / total:.0%})" if total else "-")
        lines.append(f"| {label} | " + " | ".join(cells) + " |")
    return "\n".join(lines)


def report(runs: dict[str, list[dict]]) -> str:
    lines = [f"# CI failure doctor: eval results ({datetime.now(UTC):%Y-%m-%d} UTC)", "", table(runs), ""]
    if "Rules + LLM, scorer v2" in runs:
        failed = [r for r in runs["Rules + LLM, scorer v2"] if r["llm_error"]]
        lines += [
            (
                f"Chat model: `{config.CHAT_MODEL}` first. LLM answer missing or rejected by the evidence check: "
                f"{len(failed)} of {len(runs['Rules + LLM, scorer v2'])} (these rows show the rules result)."
            ),
            "",
        ]
    lines += [
        "Public real dev labels are AI drafts pending human review. The synthetic `holdout` set is for regression only. See `eval/run_failures.py`.",
        "",
    ]
    for name, rows in runs.items():
        lines += [f"## {name}: every log that is not fully right", ""]
        for r in rows:
            bad = [k for k in ("step", "evidence", "correct", "quiet") if r[k] is False]
            if bad:
                lines.append(f"- {r['set']} `{r['id']}`: {', '.join(bad)} missed. Said: {r['title']}")
        lines.append("")
    return "\n".join(lines).rstrip("\n") + "\n"


def below_floor(rows: list[dict], thresholds: dict | None = None) -> list[str]:
    problems = []
    for s, floors in (thresholds or FLOOR).items():
        if thresholds is not None and not any(r["set"] == s for r in rows):
            continue
        for metric, floor in floors.items():
            hits, total = rate([r for r in rows if r["set"] == s], metric)
            bad = hits > floor if metric in ("wrong", "incorrect") else hits < floor
            if bad:
                problems.append(f"{s} {metric}: {hits}/{total}, was {floor:g}")
    return problems


def main() -> int:
    parser = argparse.ArgumentParser(description="Evaluate the CI failure doctor.")
    parser.add_argument("--llm", action="store_true", help="also run with the LLM")
    parser.add_argument("--set", choices=("dev", "holdout", "real-dev"), help="only this set")
    parser.add_argument("--pause", type=float, default=0, help="seconds between LLM calls (free tiers limit the rate)")
    parser.add_argument("--check", action="store_true", help="exit 1 when the rules got worse; writes nothing")
    args = parser.parse_args()
    cases = []
    if args.set != "real-dev":
        cases = [json.loads(line) for line in CASES.read_text(encoding="utf-8").splitlines()]
        cases = [c for c in cases if args.set in (None, c["set"])]
    if args.set == "real-dev" or (args.set is None and not args.llm):
        for line in REAL_CASES.read_text(encoding="utf-8").splitlines():
            case = json.loads(line)
            if (case["kind"] == "symptom") != (case["cause"] is None):
                raise ValueError("Inconsistent real dev label")
            cases.append({**case, "set": "real dev"})
    runs = {"Rules only": run(cases, False)}
    if args.llm:
        runs["Rules + LLM"] = run(cases, True, args.pause)
    comparisons = {}
    for name, rows in runs.items():
        comparisons[f"{name}, scorer v1"] = [{**row, **row["v1"]} for row in rows]
        comparisons[f"{name}, scorer v2"] = rows
    print(table(comparisons))
    if args.check:
        floors = {k: v for k, v in FLOOR.items() if args.set in (None, k)}
        changes = below_floor(comparisons["Rules only, scorer v1"], floors)
        for change in changes:
            print(f"Current v1 vs historical v1: {change}")
        print("Checking historical v1 recognition (including symptoms) and current v2 causes")
        problems = below_floor([{**row, **row["legacy"]} for row in runs["Rules only"]], floors)
        problems.extend("v2 " + msg for msg in below_floor(runs["Rules only"], V2_FLOOR))
        public = [row for row in runs["Rules only"] if row["set"] == "real dev"]
        if any(row["incorrect"] or row["quiet"] is False for row in public):
            problems.append("real dev incorrect cause or diagnosis on a symptom")
        print("\n".join(["worse than before:", *problems]) if problems else "no regression")
        return 1 if problems else 0
    destination = REAL_RESULTS if args.set == "real-dev" else RESULTS
    destination.write_text(report(comparisons), encoding="utf-8")
    print(f"saved {destination}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
