"""Share a finished docs index, so a new user does not have to embed ~2,200 chunks (over two days of free quota).

    python -m devops_copilot.index_bundle download            fetch the published index and check its SHA-256
    python -m devops_copilot.index_bundle restore FILE --sha256 HASH
    python -m devops_copilot.index_bundle pack                write the release files to dist/

A bundle is a zip with plain data only: chunk text as JSON lines, vectors as raw float32, a manifest and the licence
notices of the documentation. ChromaDB's own files are not shared, because they include a pickle; the index is rebuilt
from the plain data instead. The expected hash comes from docs_index.json in this repository, not from the download.
"""

import argparse
import hashlib
import io
import json
import zipfile
from collections.abc import Sequence
from datetime import UTC, datetime
from pathlib import Path

import httpx
import numpy as np

from devops_copilot import config, ingest, keyword_index

FORMAT = 1
BUNDLE_NAME = "docs-index.zip"
PINNED_FILE = Path(__file__).parent / "docs_index.json"  # url + sha256 of the published bundle
LICENCES_FILE = Path(__file__).parent / "DOCS_LICENSES.md"
SHARED_SOURCES = ("github_actions", "docker")  # sources whose licence allows redistribution with attribution
MAX_BUNDLE_BYTES = 200 * 1024 * 1024
MAX_UNPACKED_BYTES = 400 * 1024 * 1024
METADATA_KEYS = ("source", "title", "heading", "url")
BATCH = 500
ZIP_DATE = (2026, 1, 1, 0, 0, 0)  # fixed, so the same index always gives the same hash


class BundleError(RuntimeError):
    """The bundle cannot be used. The message is safe to show."""


def sha256_of(path: Path) -> str:
    with path.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


# --- pack ---


def pack(chroma_dir: Path, bm25_path: Path, out_dir: Path) -> dict:
    """Write docs-index.zip and docs-index.zip.sha256. Returns the manifest plus sha256 and size."""
    info = keyword_index.load(bm25_path).info if bm25_path.exists() else {}
    got = ingest.open_collection(chroma_dir).get(include=["documents", "metadatas", "embeddings"])
    rows = [
        (cid, text, {k: str(meta[k]) for k in METADATA_KEYS}, vector)
        for cid, text, meta, vector in zip(got["ids"], got["documents"], got["metadatas"], got["embeddings"])
        if meta["source"] in SHARED_SOURCES
    ]
    if not rows:
        raise BundleError(f"there is no index in {chroma_dir} to pack")
    rows.sort(key=lambda row: row[0])
    vectors = np.asarray([row[3] for row in rows], dtype="<f4")
    left_out = len(got["ids"]) - len(rows)  # e.g. AWS notes, which are not part of the published index
    manifest = {
        "format": FORMAT,
        "embedding_model": config.EMBEDDING_MODEL,
        "chunks": len(rows),
        "expected": max(int(info.get("expected") or 0) - left_out, len(rows)),
        "dimensions": int(vectors.shape[1]),
        "docs": info.get("docs") or {},
    }
    out_dir.mkdir(parents=True, exist_ok=True)
    target = out_dir / BUNDLE_NAME
    lines = "\n".join(json.dumps({"id": c, "text": t, **m}, ensure_ascii=False) for c, t, m, _ in rows)
    with zipfile.ZipFile(target, "w") as archive:
        for name, data in (
            ("manifest.json", json.dumps(manifest, indent=1).encode()),
            ("chunks.jsonl", lines.encode()),
            ("embeddings.f32", vectors.tobytes()),
            ("DOCS_LICENSES.md", LICENCES_FILE.read_bytes()),
        ):
            archive.writestr(zipfile.ZipInfo(name, ZIP_DATE), data, zipfile.ZIP_DEFLATED)
    digest = sha256_of(target)
    target.with_name(BUNDLE_NAME + ".sha256").write_text(f"{digest}  {BUNDLE_NAME}\n", encoding="utf-8", newline="\n")
    return {**manifest, "sha256": digest, "bytes": target.stat().st_size}


# --- restore ---


def _read(bundle: Path) -> tuple[dict, list[dict], np.ndarray]:
    """Parse and check a bundle. Nothing is extracted to disk and nothing in it is executed."""
    try:
        with zipfile.ZipFile(bundle) as archive:
            if sum(entry.file_size for entry in archive.infolist()) > MAX_UNPACKED_BYTES:
                raise BundleError("the bundle is larger than expected")
            manifest = json.loads(archive.read("manifest.json"))
            rows = [json.loads(line) for line in io.TextIOWrapper(archive.open("chunks.jsonl"), encoding="utf-8")]
            raw = archive.read("embeddings.f32")
        if manifest["format"] != FORMAT:
            raise BundleError(f"unknown bundle format {manifest['format']!r}")
        if manifest["embedding_model"] != config.EMBEDDING_MODEL:
            raise BundleError(f"the bundle uses {manifest['embedding_model']}, this app uses {config.EMBEDDING_MODEL}")
        vectors = np.frombuffer(raw, dtype="<f4").reshape(int(manifest["chunks"]), int(manifest["dimensions"]))
        clean = [{k: str(row[k]) for k in ("id", "text", *METADATA_KEYS)} for row in rows]
    except (zipfile.BadZipFile, KeyError, TypeError, ValueError) as e:
        raise BundleError(f"the bundle is damaged ({type(e).__name__})") from e
    if len(clean) != len(vectors) or len({row["id"] for row in clean}) != len(clean):
        raise BundleError("the bundle is damaged: chunks and vectors do not match")
    if not np.isfinite(vectors).all() or not all(row["url"].startswith("https://") for row in clean):
        raise BundleError("the bundle contains invalid vectors or links")
    return manifest, clean, vectors


def restore(bundle: Path, sha256: str, chroma_dir: Path, bm25_path: Path, replace: bool = False) -> dict:
    """Load a bundle into the index. An existing index is only touched with `replace`."""
    actual = sha256_of(bundle)
    if actual != sha256.lower():
        raise BundleError(f"SHA-256 mismatch: expected {sha256}, got {actual}. The file was not used.")
    manifest, rows, vectors = _read(bundle)
    collection = ingest.open_collection(chroma_dir)
    existing = set(collection.get(include=[])["ids"])
    if existing and not replace:
        raise BundleError(f"an index with {len(existing)} chunks already exists; add --replace to overwrite it")
    for i in range(0, len(rows), BATCH):
        batch = rows[i : i + BATCH]
        collection.upsert(
            ids=[row["id"] for row in batch],
            embeddings=vectors[i : i + BATCH],
            documents=[row["text"] for row in batch],
            metadatas=[{k: row[k] for k in METADATA_KEYS} for row in batch],
        )
    stale = sorted(existing - {row["id"] for row in rows})
    for i in range(0, len(stale), BATCH):
        collection.delete(ids=stale[i : i + BATCH])
    info = {"expected": manifest.get("expected", len(rows)), "docs": manifest.get("docs") or {}}
    tokens = {row["id"]: ingest.tokenize(row["text"]) for row in rows}
    keyword_index.save(bm25_path, keyword_index.build(tokens, info))
    return manifest


# --- download ---


def pinned() -> dict:
    data = json.loads(PINNED_FILE.read_text(encoding="utf-8"))
    return {"url": data["url"], "sha256": data["sha256"]}


def download(url: str, target: Path, transport: httpx.BaseTransport | None = None) -> None:
    """Stream the bundle to `target`. HTTPS only, also after redirects; the size is capped while reading."""
    if not url.startswith("https://"):
        raise BundleError("the bundle URL must use https")
    target.parent.mkdir(parents=True, exist_ok=True)
    size = 0
    try:
        with (
            httpx.Client(follow_redirects=True, timeout=httpx.Timeout(60, connect=10), transport=transport) as client,
            client.stream("GET", url) as response,
            target.open("wb") as out,
        ):
            if response.url.scheme != "https":
                raise BundleError("the download was redirected to a page without https")
            if response.status_code == 404:
                raise BundleError(f"no published index at {url} yet; build one with `python -m devops_copilot.ingest`")
            response.raise_for_status()
            for block in response.iter_bytes():
                size += len(block)
                if size > MAX_BUNDLE_BYTES:
                    raise BundleError("the download is larger than expected")
                out.write(block)
    except httpx.HTTPError as e:
        raise BundleError(f"download failed: {type(e).__name__}") from e


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m devops_copilot.index_bundle", description=__doc__.split("\n")[0])
    commands = parser.add_subparsers(dest="command", required=True)
    get = commands.add_parser("download", help="download the published index and check its SHA-256")
    get.add_argument("--url", help="another bundle (needs --sha256)")
    get.add_argument("--sha256")
    load = commands.add_parser("restore", help="load a bundle that is already on disk")
    load.add_argument("file", type=Path)
    load.add_argument("--sha256", required=True)
    for command in (get, load):
        command.add_argument("--replace", action="store_true", help="overwrite an existing index")
    write = commands.add_parser("pack", help="write the release files")
    write.add_argument("--out", type=Path, default=Path("dist"))
    args = parser.parse_args(argv)
    try:
        if args.command == "pack":
            result = pack(config.CHROMA_DIR, config.BM25_PATH, args.out)
            print(json.dumps({**result, "created": datetime.now(UTC).date().isoformat()}, indent=1))
            return 0
        if args.command == "restore":
            manifest = restore(args.file, args.sha256, config.CHROMA_DIR, config.BM25_PATH, args.replace)
        else:
            if bool(args.url) != bool(args.sha256):
                parser.error("--url and --sha256 belong together")
            source = {"url": args.url, "sha256": args.sha256} if args.url else pinned()
            partial = config.DATA_DIR / (BUNDLE_NAME + ".part")
            try:
                print(f"downloading {source['url']}", flush=True)
                download(source["url"], partial)
                manifest = restore(partial, source["sha256"], config.CHROMA_DIR, config.BM25_PATH, args.replace)
            finally:
                partial.unlink(missing_ok=True)
    except BundleError as e:
        print(f"ERROR: {e}")
        return 1
    print(f"index ready: {manifest['chunks']} of {manifest['expected']} chunks. Restart the app to use it.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
