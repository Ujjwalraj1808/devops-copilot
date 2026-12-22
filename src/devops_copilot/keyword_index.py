"""The BM25 keyword index as a JSON file.

JSON instead of pickle, because an index can be downloaded and unpickling runs whatever code the file contains. Only
word counts are stored: BM25 ignores word order, so the counts are enough to rebuild exactly the same scores.
"""

import json
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path

from rank_bm25 import BM25Okapi

FORMAT = 1


class IndexFileError(ValueError):
    """The index file is damaged or has an unknown format."""


@dataclass
class KeywordIndex:
    ids: list[str]
    bm25: BM25Okapi
    # expected: chunks the documentation has (more than len(ids) when embedding stopped early); docs: source commits
    info: dict = field(default_factory=dict)


def build(tokens: dict[str, list[str]], info: dict | None = None) -> KeywordIndex:
    ids = sorted(tokens)
    return KeywordIndex(ids, BM25Okapi([tokens[i] for i in ids]), info or {})


def save(path: Path, index: KeywordIndex) -> None:
    """Write through a temporary file, so a crash cannot leave a half-written index."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    data = {"format": FORMAT, "info": index.info, "ids": index.ids, "counts": index.bm25.doc_freqs}
    tmp.write_text(json.dumps(data, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    tmp.replace(path)


def load(path: Path) -> KeywordIndex:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if data["format"] != FORMAT:
            raise IndexFileError(f"{path} has format {data['format']!r}, expected {FORMAT}")
        ids, counts = data["ids"], data["counts"]
        if not ids or len(ids) != len(counts):
            raise IndexFileError(f"{path} is damaged: {len(ids)} ids for {len(counts)} chunks")
        words = [list(Counter({str(w): int(n) for w, n in doc.items()}).elements()) for doc in counts]
        return KeywordIndex([str(i) for i in ids], BM25Okapi(words), dict(data.get("info") or {}))
    except (KeyError, TypeError, AttributeError, UnicodeDecodeError, json.JSONDecodeError) as e:
        raise IndexFileError(f"{path} is damaged ({type(e).__name__}); build or download the index again") from e
