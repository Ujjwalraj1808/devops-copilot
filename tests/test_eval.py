import json
import sys
from pathlib import Path

from test_chat import CHUNKS, FakeGemini, FakeRetriever

from devops_copilot import chat

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "eval"))
import run_eval

SOURCE_URL = CHUNKS[0]["url"]


def test_questions_file_has_30_in_docs_and_5_out_of_docs():
    questions = [json.loads(line) for line in run_eval.QUESTIONS.read_text().splitlines() if line.strip()]
    in_docs = [q for q in questions if not q.get("out_of_docs")]
    assert len(in_docs) == 30 and len(questions) - len(in_docs) == 5
    assert all(q["expected_keywords"] and q["expected_source"].startswith("https://") for q in in_docs)


def test_metrics_and_markdown(monkeypatch):
    FakeGemini(monkeypatch, answer="Use timeout-minutes. [1]")
    questions = [
        {"question": "q hit", "expected_keywords": ["timeout-minutes"], "expected_source": SOURCE_URL},
        {"question": "q miss", "expected_keywords": ["nowhere"], "expected_source": "https://example.com/x"},
        {"question": "q out", "out_of_docs": True},
    ]

    class Switching(FakeRetriever):
        def search(self, query, embed):  # the out-of-docs question gets no chunks
            return [] if query == "q out" else super().search(query, embed)

    metrics, rows = run_eval.run(questions, Switching(CHUNKS))
    assert metrics["retrieval_hit_rate"] == 0.5 and metrics["keyword_match"] == 0.5
    assert metrics["citation_ok"] == 1.0 and metrics["out_of_docs_refusal"] == 1.0
    assert metrics["latency_avg_s"] > 0 and metrics["latency_p95_s"] >= metrics["latency_avg_s"] * 0.5
    assert rows[2]["answer"] == chat.NOT_FOUND and rows[2]["refused"] is True

    md = run_eval.results_markdown(metrics, rows)
    assert "| Retrieval hit rate (expected source in top 6) | 50% |" in md
    assert "| q out | - | - | - | yes |" in md


def test_percentile():
    assert run_eval.percentile([1, 2, 3, 4, 5, 6, 7, 8, 9, 10], 0.95) == 10
    assert run_eval.percentile([3.0], 0.95) == 3.0
