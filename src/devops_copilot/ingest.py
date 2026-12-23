"""Ingest Markdown docs into ChromaDB (vectors) and a BM25 keyword index.

Usage: GEMINI_API_KEY=... python -m devops_copilot.ingest
"""

import hashlib
import json
import os
import re
import time
from collections import Counter
from pathlib import Path, PurePosixPath

import chromadb
import yaml
from chromadb.config import Settings

from devops_copilot import clean, config, keyword_index

FRONT_MATTER_RE = re.compile(r"\A---\n(.*?)\n---[ \t]*\n", re.DOTALL)
HEADING_RE = re.compile(r"^(#{1,6})\s+(.+?)\s*#*\s*$")
FENCE_RE = re.compile(r"^\s*(```|~~~)")
WORD_RE = re.compile(r"\w+(?:[-.]\w+)*")
WHITESPACE_RE = re.compile(r"\s")


def tokenize(text: str) -> list[str]:
    """BM25 tokens: lowercase words, keeping hyphenated terms like 'timeout-minutes'."""
    return WORD_RE.findall(text.lower())


def split_front_matter(text: str) -> tuple[dict, str]:
    m = FRONT_MATTER_RE.match(text)
    if not m:
        return {}, text
    return yaml.safe_load(m.group(1)) or {}, text[m.end() :]


def split_sections(body: str, title: str) -> list[tuple[str, str]]:
    """Split at Markdown headings outside code fences -> [(heading, text)].

    Text before the first heading gets the page title as its heading.
    Sections that hold only a heading line are dropped.
    """
    sections: list[tuple[str, list[str], bool]] = []
    heading, has_body = title, False
    lines: list[str] = []
    in_fence = False
    for line in body.splitlines():
        if FENCE_RE.match(line):
            in_fence = not in_fence
        m = None if in_fence else HEADING_RE.match(line)
        if m:
            sections.append((heading, lines, has_body))
            heading, lines, has_body = m.group(2), [], False
        elif line.strip():
            has_body = True
        lines.append(line)
    sections.append((heading, lines, has_body))
    return [(h, "\n".join(ls).strip()) for h, ls, body_seen in sections if body_seen]


def split_windows(text: str, size: int, overlap: int) -> list[str]:
    """Split text into pieces of at most `size` chars, overlapping by ~`overlap` chars.

    Cuts are moved back to the last whitespace so words are not split.
    """
    if len(text) <= size:
        return [text]
    pieces, start = [], 0
    while start + size < len(text):
        end = start + size
        cut = max(text.rfind(" ", start, end), text.rfind("\n", start, end))
        if cut > start + overlap:
            end = cut
        pieces.append(text[start:end].strip())
        next_start = end - overlap
        ws = WHITESPACE_RE.search(text, next_start, end)
        start = ws.end() if ws else next_start
    pieces.append(text[start:].strip())
    return pieces


def doc_url(source: str, rel_path: str, meta: dict, aws_urls: dict) -> str:
    """Public URL for a file at docs_source/<source>/<rel_path>."""
    parts = list(PurePosixPath(rel_path).with_suffix("").parts)
    if parts[-1] in ("index", "_index"):
        parts = parts[:-1]
    if source == "github_actions":
        return "/".join(["https://docs.github.com/en/actions", *parts])
    if source == "docker":
        if meta.get("url"):  # Hugo front-matter URL override
            return "https://docs.docker.com" + meta["url"]
        if parts and parts[0] == "manuals":  # content/manuals/* is served at the site root
            parts = parts[1:]
        return "https://docs.docker.com/" + "".join(p + "/" for p in parts)
    if source == "aws":
        if rel_path not in aws_urls:
            raise KeyError(f"{config.AWS_URLS_FILE} has no URL for aws/{rel_path}")
        return aws_urls[rel_path]
    raise ValueError(f"unknown source {source!r}")


def merge_sections(sections: list[tuple[str, str]], size: int) -> list[tuple[str, str]]:
    """Join consecutive sections of one page while the result stays within `size` chars.

    A merged chunk keeps the heading of its first section.
    """
    merged: list[tuple[str, str]] = []
    for heading, text in sections:
        if merged and len(merged[-1][1]) + 2 + len(text) <= size:
            merged[-1] = (merged[-1][0], merged[-1][1] + "\n\n" + text)
        else:
            merged.append((heading, text))
    return merged


def chunk_file(source: str, rel_path: str, text: str, aws_urls: dict, render=lambda t: t) -> list[dict]:
    meta, body = split_front_matter(render(text))
    title = meta.get("title")
    if not title:
        h1 = [m.group(2) for line in body.splitlines() if (m := HEADING_RE.match(line)) and m.group(1) == "#"]
        title = h1[0] if h1 else PurePosixPath(rel_path).stem
    url = doc_url(source, rel_path, meta, aws_urls)
    size = config.CHUNK_TOKENS * config.CHARS_PER_TOKEN
    overlap = config.CHUNK_OVERLAP_TOKENS * config.CHARS_PER_TOKEN
    chunks = []
    for heading, section in merge_sections(split_sections(body, title), size):
        for piece in split_windows(section, size, overlap):
            chunk_id = hashlib.sha256(f"{source}/{rel_path}\n{piece}".encode()).hexdigest()
            chunks.append(
                {"id": chunk_id, "text": piece, "source": source, "title": title, "heading": heading, "url": url}
            )
    return chunks


def load_chunks(docs_dir: Path) -> dict[str, dict]:
    """All chunks under docs_dir, keyed by chunk id."""
    chunks: dict[str, dict] = {}
    github_data = clean.GitHubData(docs_dir / "_github_data")
    renderers = {
        "github_actions": lambda t: clean.render_github(t, github_data),
        "docker": lambda t: clean.render_hugo(t, docs_dir / "_docker_includes"),
    }
    for source in config.SOURCES:
        root = docs_dir / source
        files = sorted(root.rglob("*.md")) if root.is_dir() else []
        render = renderers.get(source, lambda t: t)
        aws_urls = {}
        if source == "aws" and files:
            urls_file = root / config.AWS_URLS_FILE
            if not urls_file.is_file():
                raise FileNotFoundError(f"{urls_file} is required when aws/ contains Markdown files")
            aws_urls = json.loads(urls_file.read_text())
        for path in files:
            rel_path = path.relative_to(root).as_posix()
            for chunk in chunk_file(source, rel_path, path.read_text(encoding="utf-8"), aws_urls, render):
                chunks[chunk["id"]] = chunk
    return chunks


def source_commits(docs_dir: Path) -> dict:
    """Which commit of each documentation repository was fetched (written by fetch_docs.sh)."""
    path = docs_dir / "_sources.json"
    return json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}


RETRY_DELAY_RE = re.compile(r"retry in (?:(\d+)h)?(?:(\d+)m)?([\d.]+)s", re.IGNORECASE)
MAX_RETRY_WAIT_SECONDS = 120  # per-minute limits clear within this; a daily quota does not


class EmbedQuotaError(RuntimeError):
    """The embedding API quota is exhausted for longer than is sensible to wait."""


class MissingKeyError(RuntimeError):
    """Chunks need embeddings, but there is no key."""


def retry_delay_seconds(message: str) -> float | None:
    """Parse the API's "Please retry in 20.3s" / "7h26m50.4s" hint."""
    m = RETRY_DELAY_RE.search(message)
    if not m:
        return None
    hours, minutes, seconds = m.groups()
    return int(hours or 0) * 3600 + int(minutes or 0) * 60 + float(seconds)


def embed_with_retry(call, sleep=time.sleep, attempts: int = config.EMBED_MAX_ATTEMPTS):
    """Run `call()`; on a 429/5xx API error wait (honouring the server's "retry in Ns" hint) and retry.

    The Gemini free tier allows 100 embed requests per minute, so a full ingest hits 429 and must wait.
    Other errors (bad key, bad request) are raised immediately.
    """
    from google.genai import errors

    for attempt in range(1, attempts + 1):
        try:
            return call()
        except errors.APIError as e:
            retryable = e.code == 429 or (e.code or 0) >= 500
            if not retryable or attempt == attempts:
                raise
            hint = retry_delay_seconds(str(e))
            delay = hint + 1 if hint is not None else min(60.0, 5.0 * attempt)
            if delay > MAX_RETRY_WAIT_SECONDS:
                raise EmbedQuotaError(
                    f"Gemini embedding quota exhausted (API asks to retry in ~{delay / 3600:.1f} h). The Gemini free "
                    "tier allows 1000 embed requests per day; enable billing in AI Studio or re-run `python -m devops_copilot.ingest` "
                    "later - chunks that are already embedded are kept and will not be embedded again."
                ) from e
            print(f"  embed API returned {e.code}; waiting {delay:.0f}s (attempt {attempt}/{attempts})", flush=True)
            sleep(delay)
    raise AssertionError("unreachable")


def gemini_embed(chunks: list[dict]) -> list[list[float]]:
    """Embed chunks with Gemini, using the documented document format for gemini-embedding-2."""
    from google import genai
    from google.genai import types

    key = os.environ.get("GEMINI_API_KEY")
    if not key:
        raise MissingKeyError(f"GEMINI_API_KEY is not set, but {len(chunks)} or more chunks need an embedding.")
    client = genai.Client(api_key=key)
    # One Content per text: a plain list of strings would be merged into a single embedding.
    contents = [types.Content(parts=[types.Part(text=f"title: {c['title']} | text: {c['text']}")]) for c in chunks]
    response = embed_with_retry(lambda: client.models.embed_content(model=config.EMBEDDING_MODEL, contents=contents))
    vectors = [e.values for e in response.embeddings]
    if len(vectors) != len(chunks):
        raise RuntimeError(f"expected {len(chunks)} embeddings, got {len(vectors)}")
    return vectors


def open_collection(chroma_dir: Path):
    client = chromadb.PersistentClient(path=str(chroma_dir), settings=Settings(anonymized_telemetry=False))
    return client.get_or_create_collection(config.COLLECTION, configuration={"hnsw": {"space": "cosine"}})


def ingest(docs_dir: Path, chroma_dir: Path, bm25_path: Path, embed) -> dict:
    """Sync the indexes with docs_dir: embed new chunks, delete chunks that no longer exist."""
    chunks = load_chunks(docs_dir)
    if not chunks:
        raise ValueError(f"no Markdown content found under {docs_dir}")

    collection = open_collection(chroma_dir)
    existing = set(collection.get(include=[])["ids"])
    stale = sorted(existing - chunks.keys())
    for i in range(0, len(stale), 1000):
        collection.delete(ids=stale[i : i + 1000])

    new = [c for cid, c in chunks.items() if cid not in existing]
    embedded = existing & chunks.keys()  # chunks that are in Chroma and still wanted
    failure: Exception | None = None
    try:
        for i in range(0, len(new), config.EMBED_BATCH_SIZE):
            batch = new[i : i + config.EMBED_BATCH_SIZE]
            collection.add(
                ids=[c["id"] for c in batch],
                embeddings=embed(batch),
                documents=[c["text"] for c in batch],
                metadatas=[{k: c[k] for k in ("source", "title", "heading", "url")} for c in batch],
            )
            embedded.update(c["id"] for c in batch)
            print(f"  embedded {len(embedded)}/{len(chunks)} chunks", flush=True)
    except Exception as e:  # noqa: BLE001 - keep the index consistent, then re-raise below
        failure = e

    # BM25 must cover exactly the chunks stored in Chroma, even after an interrupted run, so a partial index
    # stays usable and a re-run resumes where this one stopped.
    ids = sorted(embedded)
    if ids:
        info = {"expected": len(chunks), "docs": source_commits(docs_dir)}
        keyword_index.save(bm25_path, keyword_index.build({i: tokenize(chunks[i]["text"]) for i in ids}, info))
    if failure is not None:
        raise failure

    return {
        "per_source": dict(Counter(c["source"] for c in chunks.values())),
        "total": collection.count(),
        "added": len(new),
        "removed": len(stale),
    }


def main() -> int:
    """Exit code 1 when any chunk is missing, so a scheduled refresh cannot pass off a partial index as complete."""
    try:
        stats = ingest(config.DOCS_DIR, config.CHROMA_DIR, config.BM25_PATH, gemini_embed)
    except (EmbedQuotaError, MissingKeyError) as e:
        done = expected = 0
        if config.BM25_PATH.exists():
            index = keyword_index.load(config.BM25_PATH)
            done, expected = len(index.ids), index.info.get("expected", 0)
        print(f"ERROR: the index is INCOMPLETE ({done} of {expected or 'all'} chunks). {e}")
        return 1
    for source, n in sorted(stats["per_source"].items()):
        print(f"{source}: {n} chunks")
    print(f"total: {stats['total']}  added: {stats['added']}  removed: {stats['removed']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
