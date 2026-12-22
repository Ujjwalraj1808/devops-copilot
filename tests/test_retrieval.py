import pytest
from test_ingest import write_sample

from devops_copilot import config, ingest, retrieval

KEYWORDS = ["timeout", "docker", "aws", "workflow"]


def keyword_embed(text: str) -> list[float]:
    """Toy embedding: keyword counts, a constant bias, and one dimension no document ever uses."""
    words = text.lower()
    return [float(words.count(k)) for k in KEYWORDS] + [1.0, 0.0]


def embed_chunks(chunks):
    return [keyword_embed(c["title"] + " " + c["text"]) for c in chunks]


@pytest.fixture
def retriever(tmp_path):
    docs = tmp_path / "docs_source"
    write_sample(docs)
    ingest.ingest(docs, tmp_path / "chroma", tmp_path / "bm25.json", embed_chunks)
    return retrieval.Retriever(tmp_path / "chroma", tmp_path / "bm25.json")


def test_rrf_merge_hand_made_example():
    merged = retrieval.rrf_merge([["a", "b", "c"], ["b", "d"]], k=60)
    expected = {"a": 1 / 61, "b": 1 / 61 + 1 / 62, "c": 1 / 63, "d": 1 / 62}
    assert [cid for cid, _ in merged] == ["b", "a", "d", "c"]
    for cid, score in merged:
        assert score == pytest.approx(expected[cid])
    assert retrieval.rrf_merge([]) == []


def test_bm25_ranks_exact_term_in_top_3(retriever):
    top = retriever.bm25_top("timeout-minutes", 3)
    got = retriever.collection.get(ids=top, include=["metadatas"])
    assert any(m["title"] == "Workflow syntax" for m in got["metadatas"])
    assert retriever.bm25_top("zzzz-not-in-corpus", 3) == []


def test_search_merges_and_returns_metadata(retriever):
    results = retriever.search("timeout-minutes", keyword_embed)
    assert 0 < len(results) <= retrieval.TOP_K
    assert results[0]["title"] == "Workflow syntax"
    assert set(results[0]) == {"id", "score", "text", "source", "title", "heading", "url"}
    assert results[0]["url"] == "https://docs.github.com/en/actions/writing-workflows/syntax"


def test_search_not_found_below_threshold(retriever, monkeypatch):
    monkeypatch.setattr(config, "SIMILARITY_THRESHOLD", 0.5)
    assert retriever.search("docker", lambda q: [0.0, 0.0, 0.0, 0.0, 0.0, 1.0]) == []  # orthogonal to every chunk


def test_search_handles_odd_queries(retriever):
    assert retriever.search("docker " * 5000, keyword_embed)[0]["source"] == "docker"
    assert isinstance(retriever.search("docker!! ${{ }} \\ \"'; --", keyword_embed), list)
    assert retriever.bm25_top("   ", 3) == []


def test_vector_top_handles_small_index(retriever):
    ids, best = retriever.vector_top(keyword_embed("docker"), 50)
    assert len(ids) == retriever.collection.count()
    assert 0.0 < best <= 1.0


def test_missing_index_starts_empty_and_finds_nothing(tmp_path):
    empty = retrieval.Retriever(tmp_path / "chroma", tmp_path / "missing-bm25.json")
    assert not empty.ready
    assert empty.bm25_top("timeout", 3) == []
    assert empty.search("timeout", keyword_embed) == []
