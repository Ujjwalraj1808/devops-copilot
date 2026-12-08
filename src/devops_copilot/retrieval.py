"""Hybrid retrieval: vector search + BM25, merged with Reciprocal Rank Fusion."""

import logging
import pickle
from pathlib import Path

from devops_copilot import config, ingest

TOP_PER_METHOD = 10
RRF_K = 60
TOP_K = 6
log = logging.getLogger("devops_copilot")


def rrf_merge(rankings: list[list[str]], k: int = RRF_K) -> list[tuple[str, float]]:
    """Reciprocal Rank Fusion: score(id) = sum over rankings of 1 / (k + rank), rank starting at 1."""
    scores: dict[str, float] = {}
    for ranking in rankings:
        for rank, cid in enumerate(ranking, start=1):
            scores[cid] = scores.get(cid, 0.0) + 1 / (k + rank)
    return sorted(scores.items(), key=lambda item: (-item[1], item[0]))


class Retriever:
    def __init__(self, chroma_dir: Path, bm25_path: Path):
        self.collection = ingest.open_collection(chroma_dir)
        self.ids: list[str] = []
        self.bm25 = None
        if bm25_path.exists():
            saved = pickle.loads(bm25_path.read_bytes())  # written by ingest.py, never user-supplied
            self.ids, self.bm25 = saved["ids"], saved["bm25"]
        else:
            # No index yet (fresh clone or new container): start anyway; docs questions fall back to web/general.
            log.warning("no BM25 index at %s; run `python -m devops_copilot.ingest` to enable docs answers", bm25_path)

    @property
    def ready(self) -> bool:
        return self.bm25 is not None and self.collection.count() > 0

    def bm25_top(self, query: str, n: int) -> list[str]:
        if self.bm25 is None:
            return []
        scores = self.bm25.get_scores(ingest.tokenize(query))
        order = sorted(range(len(scores)), key=lambda i: (-scores[i], self.ids[i]))
        return [self.ids[i] for i in order[:n] if scores[i] > 0]

    def vector_top(self, embedding: list[float], n: int) -> tuple[list[str], float]:
        """Top-n chunk ids by cosine similarity, plus the best similarity (1 - cosine distance)."""
        n = min(n, self.collection.count())
        result = self.collection.query(query_embeddings=[embedding], n_results=n, include=["distances"])
        ids, distances = result["ids"][0], result["distances"][0]
        return ids, (1 - distances[0]) if distances else 0.0

    def search(self, query: str, embed) -> list[dict]:
        """Top chunks for the query, or [] when the best vector match is below the threshold (or there is no index)."""
        if not self.ready:
            return []
        vector_ids, best = self.vector_top(embed(query), TOP_PER_METHOD)
        if best < config.SIMILARITY_THRESHOLD:
            return []
        merged = rrf_merge([vector_ids, self.bm25_top(query, TOP_PER_METHOD)])[:TOP_K]
        got = self.collection.get(ids=[cid for cid, _ in merged], include=["documents", "metadatas"])
        by_id = {cid: (doc, meta) for cid, doc, meta in zip(got["ids"], got["documents"], got["metadatas"])}
        return [{"id": cid, "score": score, "text": by_id[cid][0], **by_id[cid][1]} for cid, score in merged]
