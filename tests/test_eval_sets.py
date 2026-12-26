import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).parent.parent
sys.path.insert(0, str(ROOT / "eval"))

import run_docs
import run_failures

from devops_copilot import providers

CASES = [json.loads(line) for line in run_failures.CASES.read_text(encoding="utf-8").splitlines()]


def test_failure_cases_are_consistent():
    assert len(CASES) >= 40 and len({c["id"] for c in CASES}) == len(CASES)
    assert sum(c["set"] == "holdout" for c in CASES) >= 15
    for case in CASES:
        text = (ROOT / case["log"]).read_text(encoding="utf-8")
        assert case["evidence"] is None or case["evidence"] in text
        assert (case["evidence"] is None) == (case["cause"] is None)


def test_seen_holdout_is_labelled_as_regression():
    assert "regression only" in run_failures.report({}).lower()


def test_failure_score():
    case = {"step": "Run x", "evidence": "boom", "cause": [["lock"], ["old", "stale"]]}
    result = {"status": "diagnosed", "failing_step": "Run x", "evidence": [{"text": "a boom"}], "title": "Stale lock"}
    good = run_failures.score(case, {**result, "root_cause": ""})
    assert good["step"] and good["evidence"] and good["correct"] and not good["wrong"]
    assert run_failures.score(case, {**result, "title": "Lock", "root_cause": "?"})["wrong"]
    silent = {**result, "status": "not_enough_evidence", "root_cause": ""}
    assert run_failures.score(case, silent)["abstained"] and not run_failures.score(case, silent)["wrong"]
    assert run_failures.score({**case, "cause": None}, silent)["quiet"]


def test_failure_floor_reports_regressions(capsys, monkeypatch):
    monkeypatch.setattr(sys, "argv", ["run_failures.py", "--set", "dev", "--check"])
    rows = [{"set": "dev", "step": False, "evidence": False, "correct": False, "wrong": True}]
    assert len(run_failures.below_floor(rows)) >= 3
    monkeypatch.setattr(run_failures, "FLOOR", {"dev": {"correct": 34, "wrong": 0}})
    assert run_failures.main() == 0
    assert "no regression" in capsys.readouterr().out


def test_docs_questions():
    items = run_docs.questions()
    hard = [q for q in items if not q["kind"].startswith("easy")]
    assert len(hard) >= 60 and {q["kind"] for q in hard} == {"hinglish", "paraphrase", "near_miss", "injection"}
    assert all(bool(q.get("expected_sources")) != bool(q.get("out_of_docs")) for q in items)
    assert run_docs.rank(["a", "b"], ["b", "c"]) == 2 and run_docs.rank(["a"], ["b"]) is None


def test_cited_sentences():
    answer = "Use `timeout-minutes` [1]. It is 360 by default [1, 2].\n- No citation here.\n```yaml\na: [3]\n```"
    assert [n for _, n in run_docs.cited_sentences(answer)] == [[1], [1, 2]]


@pytest.mark.parametrize(
    ("reply", "expected"),
    [
        ('```json\n[{"sentence": 1, "supported": true}, {"sentence": 2, "supported": false}]\n```', (1, 2)),
        ('[{"sentence": 1, "supported": true}]', None),
        ("I think so", None),
    ],
)
def test_judge(monkeypatch, reply, expected):
    monkeypatch.setattr(providers, "generate", lambda *a: reply)
    assert run_docs.judge("One [1]. Two [2].", [{"text": "a"}, {"text": "b"}]) == expected
    assert run_docs.judge("Nothing cited.", [{"text": "a"}]) == (0, 0)


@pytest.mark.parametrize(
    ("title", "cause", "category"),
    [
        ("Trace", "A missing file", "incorrect"),
        ("DATA RACE", "in tests", "correct"),
        ("Race", "in tests", "partial"),
        ("DATA RACER", "missing", "partial"),
    ],
)
def test_v2_boundaries(title, cause, category):
    case = {"step": None, "evidence": "x", "cause": [["data"], ["race"]]}
    result = {"status": "diagnosed", "title": title, "root_cause": cause, "evidence": []}
    metrics = run_failures.score(case, result)
    assert metrics[category]
    assert sum(metrics[k] for k in ("correct", "partial", "incorrect", "abstained")) == 1
    phrase = {**case, "cause": [["data race"]]}
    assert run_failures.score(phrase, result)["correct"] == (category == "correct")


def test_v2_trace_has_no_race_or_go_match():
    case = {"step": None, "evidence": "x", "cause": [["race"]]}
    result = {"status": "diagnosed", "title": "Trace", "root_cause": "A missing file", "evidence": []}
    assert run_failures.score(case, result)["incorrect"]
    assert run_failures.score(case, result, version=1)["correct"]


@pytest.mark.parametrize("case_id", ["script-permission-denied", "k8s-crash-loop"])
def test_v2_dev_diagnoses_use_complete_words(case_id):
    case = next(c for c in CASES if c["set"] == "dev" and c["id"] == case_id)
    row = run_failures.run([case], use_llm=False)[0]
    assert row["correct"], (row["title"], row["partial"], row["incorrect"])


@pytest.mark.parametrize("verb", ["exited", "restarts"])
def test_v2_crash_loop_verbs(verb):
    case = next(c for c in CASES if c["set"] == "dev" and c["id"] == "k8s-crash-loop")
    result = {
        "status": "diagnosed",
        "title": f"Container {verb}",
        "root_cause": "",
        "failing_step": None,
        "evidence": [],
    }
    assert run_failures.score(case, result)["correct"]


def test_real_dev_eval(monkeypatch, capsys):
    monkeypatch.setattr(sys, "argv", ["run_failures.py", "--set", "real-dev", "--check"])
    assert run_failures.main() == 0
    text = capsys.readouterr().out
    assert "real dev" in text and "16/16" in text and "3/3" in text and "holdout" not in text


def test_real_dev_fake_llm_only(monkeypatch, tmp_path):
    calls = []

    def fake(*args):
        calls.append(1)
        return iter(['{"enough_evidence": false}'])

    monkeypatch.setattr(providers, "stream", fake)
    dest = tmp_path / "scores.md"
    monkeypatch.setattr(run_failures, "REAL_RESULTS", dest, raising=False)
    monkeypatch.setattr(sys, "argv", ["run_failures.py", "--set", "real-dev", "--llm"])
    assert run_failures.main() == 0
    assert len(calls) == 19 and "Rules + LLM, scorer v2, real dev" in dest.read_text(encoding="utf8")


def test_reject_external_case_path(tmp_path):
    with pytest.raises(ValueError, match="real dev"):
        run_failures.public_text({"id": "example", "log": "../other.log.gz"})


def test_real_dev_wrong_or_invented_cause_fails(monkeypatch):
    monkeypatch.setattr(sys, "argv", ["run_failures.py", "--set", "real-dev", "--check"])
    original = run_failures.run

    def broken(*args):
        rows = original(*args)
        for row in rows:
            if row["quiet"] is True:
                row["quiet"] = False
        return rows

    monkeypatch.setattr(run_failures, "run", broken)
    assert run_failures.main() == 1
