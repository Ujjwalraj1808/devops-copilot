"""The published index: plain data, pinned hash, no pickle, nothing half-installed."""

import json
import pickle
import zipfile

import httpx
import pytest
from test_ingest import FakeEmbed, write_sample

from devops_copilot import config, index_bundle, ingest, keyword_index, retrieval


@pytest.fixture
def built(tmp_path):
    docs = tmp_path / "docs"
    write_sample(docs)
    (docs / "_sources.json").write_text('{"github/docs": "abc123"}')
    ingest.ingest(docs, tmp_path / "chroma", tmp_path / "bm25.json", FakeEmbed())
    return tmp_path


@pytest.fixture
def packed(built):
    return built, index_bundle.pack(built / "chroma", built / "bm25.json", built / "dist")


def install(root, result, name="new", **kwargs):
    bundle = root / "dist" / index_bundle.BUNDLE_NAME
    return index_bundle.restore(bundle, result["sha256"], root / name, root / f"{name}.json", **kwargs)


def rewrite(root, **changes):
    """A bundle with some members replaced, and its hash."""
    source = root / "dist" / index_bundle.BUNDLE_NAME
    with zipfile.ZipFile(source) as archive:
        members = {n: archive.read(n) for n in archive.namelist()}
    members.update({k.replace("__", "."): v for k, v in changes.items()})
    with zipfile.ZipFile(source, "w") as archive:
        for name, data in members.items():
            archive.writestr(name, data)
    return {"sha256": index_bundle.sha256_of(source)}


def test_a_restored_index_answers_like_the_original(packed):
    root, result = packed
    install(root, result)
    old = retrieval.Retriever(root / "chroma", root / "bm25.json")
    new = retrieval.Retriever(root / "new", root / "new.json")
    assert new.status()["state"] == "ready"
    shared = [i for i in old.bm25_top("timeout-minutes", 10) if i in new.ids]
    assert shared and new.bm25_top("timeout-minutes", 10)[0] == shared[0]
    assert keyword_index.load(root / "new.json").info["docs"] == {"github/docs": "abc123"}


def test_bundle_has_plain_data_and_licences_but_no_aws_notes(packed):
    root, result = packed
    with zipfile.ZipFile(root / "dist" / index_bundle.BUNDLE_NAME) as archive:
        assert sorted(archive.namelist()) == ["DOCS_LICENSES.md", "chunks.jsonl", "embeddings.f32", "manifest.json"]
        assert "CC BY 4.0" in archive.read("DOCS_LICENSES.md").decode()
        sources = {json.loads(line)["source"] for line in archive.read("chunks.jsonl").decode().splitlines()}
    assert "aws" not in sources and result["chunks"] == result["expected"]
    again = index_bundle.pack(root / "chroma", root / "bm25.json", root / "dist2")
    assert again["sha256"] == result["sha256"]  # reproducible


def test_wrong_hash_installs_nothing(packed):
    root, _ = packed
    with pytest.raises(index_bundle.BundleError, match="SHA-256 mismatch"):
        install(root, {"sha256": "0" * 64})
    assert not (root / "new").exists()


def test_existing_index_needs_replace(packed):
    root, result = packed
    install(root, result)
    with pytest.raises(index_bundle.BundleError, match="--replace"):
        install(root, result)
    collection = ingest.open_collection(root / "new")
    collection.add(ids=["stale"], embeddings=[[0.0] * result["dimensions"]], documents=["x"], metadatas=[{"a": "b"}])
    install(root, result, replace=True)
    assert "stale" not in collection.get(include=[])["ids"]


@pytest.mark.parametrize(
    "changes",
    [
        {"manifest__json": b"{}"},
        {"manifest__json": b"not json"},
        {"chunks__jsonl": b'{"id": "a"}'},
        {"embeddings__f32": b"\x00" * 8},
        {"manifest__json": json.dumps({"format": 1, "embedding_model": "other"}).encode()},
        {"manifest__json": json.dumps({"format": 99}).encode()},
    ],
)
def test_damaged_bundles_are_rejected(packed, changes):
    root, _ = packed
    result = rewrite(root, **changes)
    with pytest.raises(index_bundle.BundleError):
        install(root, result)


def test_links_must_be_https(packed):
    root, _ = packed
    with zipfile.ZipFile(root / "dist" / index_bundle.BUNDLE_NAME) as archive:
        rows = archive.read("chunks.jsonl").replace(b"https://", b"javascript:")
    with pytest.raises(index_bundle.BundleError, match="links"):
        install(root, rewrite(root, chunks__jsonl=rows))


def serve(handler):
    return httpx.MockTransport(handler)


def test_download_follows_https_redirects_and_checks_errors(tmp_path):
    def handler(request):
        if request.url.path == "/start":
            return httpx.Response(302, headers={"location": "https://cdn.example/file"})
        return httpx.Response(200, content=b"data") if request.url.path == "/file" else httpx.Response(404)

    index_bundle.download("https://x.example/start", tmp_path / "f", serve(handler))
    assert (tmp_path / "f").read_bytes() == b"data"
    with pytest.raises(index_bundle.BundleError, match="no published index"):
        index_bundle.download("https://x.example/none", tmp_path / "f", serve(handler))
    with pytest.raises(index_bundle.BundleError, match="https"):
        index_bundle.download("http://x.example/start", tmp_path / "f")
    to_http = serve(lambda r: httpx.Response(302, headers={"location": "http://evil.example/"}) if r.url.scheme == "https" else httpx.Response(200))  # fmt: skip
    with pytest.raises(index_bundle.BundleError, match="without https"):
        index_bundle.download("https://x.example/start", tmp_path / "f", to_http)


def test_download_size_is_capped(tmp_path, monkeypatch):
    monkeypatch.setattr(index_bundle, "MAX_BUNDLE_BYTES", 10)
    with pytest.raises(index_bundle.BundleError, match="larger than expected"):
        index_bundle.download(
            "https://x.example/", tmp_path / "f", serve(lambda r: httpx.Response(200, content=b"x" * 50))
        )


def test_command_line(packed, monkeypatch, capsys):
    root, result = packed
    monkeypatch.setattr(config, "DATA_DIR", root / "data")
    monkeypatch.setattr(config, "CHROMA_DIR", root / "data" / "chroma")
    monkeypatch.setattr(config, "BM25_PATH", root / "data" / "bm25.json")
    bundle = root / "dist" / index_bundle.BUNDLE_NAME
    monkeypatch.setattr(index_bundle, "download", lambda url, target: target.write_bytes(b"tampered"))
    (root / "data").mkdir()
    assert index_bundle.main(["download"]) == 1 and "SHA-256 mismatch" in capsys.readouterr().out
    assert not list((root / "data").glob("*.part"))
    assert index_bundle.main(["restore", str(bundle), "--sha256", result["sha256"]]) == 0
    assert "index ready" in capsys.readouterr().out
    assert index_bundle.main(["pack", "--out", str(root / "out")]) == 0
    assert json.loads(capsys.readouterr().out)["chunks"] == result["chunks"]


def test_pinned_release_is_well_formed():
    pinned = index_bundle.pinned()
    assert pinned["url"].startswith("https://github.com/Ujjwalraj1808/devops-copilot/releases/download/")
    assert len(bytes.fromhex(pinned["sha256"])) == 32


# --- the keyword index file ---


def test_an_old_pickle_is_never_read_and_the_index_is_rebuilt(built):
    (built / "bm25.json").unlink()

    class Bomb:
        def __reduce__(self):
            return (pytest.fail, ("the pickle was executed",))

    (built / "bm25.pkl").write_bytes(pickle.dumps(Bomb()))
    retriever = retrieval.Retriever(built / "chroma", built / "bm25.json")
    assert retriever.status()["state"] == "ready" and retriever.bm25_top("timeout-minutes", 3)


@pytest.mark.parametrize("content", ["", "[]", "{}", '{"format": 2}', '{"format": 1, "ids": ["a"], "counts": []}'])
def test_a_damaged_keyword_file_is_rebuilt(built, content):
    (built / "bm25.json").write_text(content)
    with pytest.raises(keyword_index.IndexFileError):
        keyword_index.load(built / "bm25.json")
    assert retrieval.Retriever(built / "chroma", built / "bm25.json").ready


def test_interrupted_ingest_is_reported_as_partial_and_fails(built, monkeypatch, capsys):
    monkeypatch.setattr(config, "DOCS_DIR", built / "docs")
    monkeypatch.setattr(config, "CHROMA_DIR", built / "c2")
    monkeypatch.setattr(config, "BM25_PATH", built / "c2.json")
    monkeypatch.setattr(config, "EMBED_BATCH_SIZE", 1)
    embed, calls = FakeEmbed(), []

    def quota_after_two(chunks):
        calls.append(1)
        if len(calls) > 2:
            raise ingest.EmbedQuotaError("quota exhausted")
        return embed(chunks)

    monkeypatch.setattr(ingest, "gemini_embed", quota_after_two)
    assert ingest.main() == 1
    assert "INCOMPLETE (2 of" in capsys.readouterr().out
    assert retrieval.Retriever(built / "c2", built / "c2.json").status()["state"] == "partial"
    monkeypatch.setattr(ingest, "gemini_embed", embed)
    assert ingest.main() == 0
    assert retrieval.Retriever(built / "c2", built / "c2.json").status()["state"] == "ready"


def test_missing_key_is_explained(built, monkeypatch):
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    with pytest.raises(ingest.MissingKeyError, match="GEMINI_API_KEY is not set"):
        ingest.gemini_embed([{"title": "t", "text": "x"}])
