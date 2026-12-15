"""Run eval/questions.jsonl through the chat pipeline and write eval/results.md.

Usage: GEMINI_API_KEY=... python eval/run_eval.py
"""

import json
import statistics
import sys
import time
from datetime import UTC, datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from devops_copilot import chat, config, retrieval

EVAL_DIR = Path(__file__).resolve().parent
QUESTIONS = EVAL_DIR / "questions.jsonl"
RESULTS = EVAL_DIR / "results.md"


def ask(retriever: retrieval.Retriever, question: str) -> tuple[str, list[dict], bool, float]:
    """Answer one question in a fresh session -> (answer, sources, citation_ok, seconds)."""
    start = time.perf_counter()
    parts, done = [], {}
    for event in chat.chat_turn(f"eval-{start}", question, retriever, chat.Sessions(), {}):
        if event["event"] == "delta":
            parts.append(event["text"])
        else:
            done = event
    return "".join(parts), done["sources"], done["citation_ok"], time.perf_counter() - start


def percentile(values: list[float], p: float) -> float:
    ordered = sorted(values)
    return ordered[min(len(ordered) - 1, round(p * (len(ordered) - 1)))]


def run(questions: list[dict], retriever: retrieval.Retriever) -> tuple[dict, list[dict]]:
    rows = []
    for q in questions:
        answer, sources, citation_ok, seconds = ask(retriever, q["question"])
        row = {"question": q["question"], "seconds": seconds, "answer": answer}
        if q.get("out_of_docs"):
            row["refused"] = answer == chat.NOT_FOUND
        else:
            row["hit"] = any(s["url"] == q["expected_source"] for s in sources)
            row["keywords"] = all(k.lower() in answer.lower() for k in q["expected_keywords"])
            row["citation_ok"] = citation_ok
        rows.append(row)
        print(f"{seconds:5.1f}s  {q['question'][:70]}")

    in_docs = [r for r in rows if "hit" in r]
    out_docs = [r for r in rows if "refused" in r]
    latencies = [r["seconds"] for r in rows]
    metrics = {
        "retrieval_hit_rate": sum(r["hit"] for r in in_docs) / len(in_docs),
        "keyword_match": sum(r["keywords"] for r in in_docs) / len(in_docs),
        "citation_ok": sum(r["citation_ok"] for r in in_docs) / len(in_docs),
        "out_of_docs_refusal": sum(r["refused"] for r in out_docs) / len(out_docs),
        "latency_avg_s": statistics.mean(latencies),
        "latency_p95_s": percentile(latencies, 0.95),
    }
    return metrics, rows


def results_markdown(metrics: dict, rows: list[dict]) -> str:
    lines = [
        f"# Eval results ({datetime.now(UTC):%Y-%m-%d %H:%M} UTC)",
        "",
        f"Chat model: `{config.CHAT_MODEL}` · Embedding model: `{config.EMBEDDING_MODEL}` · "
        + f"Similarity threshold: {config.SIMILARITY_THRESHOLD}",
        "",
        "| Metric | Value |",
        "|---|---|",
        f"| Retrieval hit rate (expected source in top {retrieval.TOP_K}) | {metrics['retrieval_hit_rate']:.0%} |",
        f"| Answer keyword match | {metrics['keyword_match']:.0%} |",
        f"| Correct citations | {metrics['citation_ok']:.0%} |",
        f"| Out-of-docs refusal | {metrics['out_of_docs_refusal']:.0%} |",
        f"| Average latency | {metrics['latency_avg_s']:.1f} s |",
        f"| P95 latency | {metrics['latency_p95_s']:.1f} s |",
        "",
        "## Per question",
        "",
        "| Question | Hit | Keywords | Citations | Refused | Seconds |",
        "|---|---|---|---|---|---|",
    ]
    for r in rows:
        cells = [
            {True: "yes", False: "no"}.get(r[key], "-") if isinstance(r.get(key), bool) else "-"
            for key in ("hit", "keywords", "citation_ok", "refused")
        ]
        lines.append(f"| {r['question']} | {' | '.join(cells)} | {r['seconds']:.1f} |")
    return "\n".join(lines) + "\n"


def main():
    questions = [json.loads(line) for line in QUESTIONS.read_text().splitlines() if line.strip()]
    retriever = retrieval.Retriever(config.CHROMA_DIR, config.BM25_PATH)
    metrics, rows = run(questions, retriever)
    RESULTS.write_text(results_markdown(metrics, rows), encoding="utf-8")
    print()
    print(results_markdown(metrics, rows).split("## Per question")[0])
    print(f"saved {RESULTS}")


if __name__ == "__main__":
    main()
