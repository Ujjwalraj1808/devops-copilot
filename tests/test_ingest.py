import itertools
import json
import pickle
from types import SimpleNamespace

import pytest

from devops_copilot import config, ingest

SAMPLE = {
    "github_actions/index.md": "---\ntitle: GitHub Actions documentation\n---\nAutomate your workflows.\n",
    "github_actions/writing-workflows/syntax.md": (
        "---\ntitle: Workflow syntax\n---\n"
        "Intro text.\n\n"
        "## jobs.<job_id>.timeout-minutes\n\n"
        "The maximum number of minutes to let a job run before GitHub automatically cancels it.\n\n"
        "```yaml\n# not a heading\ntimeout-minutes: 30\n```\n\n"
        "## jobs.<job_id>.runs-on\n\nSelect the runner.\n"
    ),
    "docker/manuals/build/_index.md": "---\ntitle: Docker Build\n---\nBuild images.\n",
    "docker/reference/dockerfile.md": "---\ntitle: Dockerfile reference\n---\n## FROM\n\nSets the base image.\n",
    "aws/ec2/instances.md": "# EC2 instances\n\nAn instance is a virtual server.\n",
}
AWS_URLS = {"ec2/instances.md": "https://docs.aws.amazon.com/ec2/instances.html"}


def write_sample(root):
    for rel, text in SAMPLE.items():
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
    (root / "aws" / "urls.json").write_text(json.dumps(AWS_URLS))


class FakeEmbed:
    def __init__(self):
        self.embedded = []

    def __call__(self, chunks):
        self.embedded.extend(chunks)
        return [[float(len(c["text"]) % 7 + 1), 1.0, 0.5] for c in chunks]


@pytest.fixture
def paths(tmp_path):
    docs = tmp_path / "docs_source"
    write_sample(docs)
    return docs, tmp_path / "chroma", tmp_path / "bm25.pkl"


def test_ingest_twice_gives_same_count(paths):
    docs, chroma, bm25 = paths
    embed = FakeEmbed()
    first = ingest.ingest(docs, chroma, bm25, embed)
    embedded_first = len(embed.embedded)
    second = ingest.ingest(docs, chroma, bm25, embed)

    print("\nchunks per source:", first["per_source"])
    assert first["total"] == second["total"] == embedded_first
    assert second["added"] == 0 and second["removed"] == 0
    assert len(embed.embedded) == embedded_first  # nothing re-embedded
    assert first["per_source"] == {"github_actions": 2, "docker": 2, "aws": 1}


def test_deleted_file_removes_its_chunks(paths):
    docs, chroma, bm25 = paths
    ingest.ingest(docs, chroma, bm25, FakeEmbed())
    (docs / "docker/reference/dockerfile.md").unlink()
    stats = ingest.ingest(docs, chroma, bm25, FakeEmbed())

    collection = ingest.open_collection(chroma)
    titles = {m["title"] for m in collection.get(include=["metadatas"])["metadatas"]}
    assert stats["removed"] == 1
    assert "Dockerfile reference" not in titles
    assert len(pickle.loads(bm25.read_bytes())["ids"]) == stats["total"]


def test_edited_file_replaces_old_chunk(paths):
    docs, chroma, bm25 = paths
    ingest.ingest(docs, chroma, bm25, FakeEmbed())
    (docs / "docker/manuals/build/_index.md").write_text("---\ntitle: Docker Build\n---\nBuild images fast.\n")
    stats = ingest.ingest(docs, chroma, bm25, FakeEmbed())

    texts = ingest.open_collection(chroma).get(include=["documents"])["documents"]
    assert stats["added"] == 1 and stats["removed"] == 1
    assert "Build images fast." in texts and "Build images." not in texts


def test_metadata_and_bm25_index_saved(paths):
    docs, chroma, bm25 = paths
    ingest.ingest(docs, chroma, bm25, FakeEmbed())
    got = ingest.open_collection(chroma).get(include=["metadatas", "documents"])
    by_title = {m["title"]: (m, d) for m, d in zip(got["metadatas"], got["documents"])}

    meta, text = by_title["Workflow syntax"]  # three small sections merged into one chunk
    assert meta == {
        "source": "github_actions",
        "title": "Workflow syntax",
        "heading": "Workflow syntax",
        "url": "https://docs.github.com/en/actions/writing-workflows/syntax",
    }
    assert "## jobs.<job_id>.timeout-minutes" in text and "## jobs.<job_id>.runs-on" in text
    assert "# not a heading" in text

    saved = pickle.loads(bm25.read_bytes())
    assert sorted(saved["ids"]) == sorted(got["ids"])
    scores = saved["bm25"].get_scores(ingest.tokenize("timeout-minutes"))
    best = saved["ids"][max(range(len(scores)), key=scores.__getitem__)]
    assert got["metadatas"][got["ids"].index(best)]["title"] == "Workflow syntax"


def test_same_text_in_two_files_gives_two_chunks(tmp_path):
    docs = tmp_path / "docs_source"
    for rel in ("docker/manuals/a.md", "docker/manuals/b.md"):
        (docs / rel).parent.mkdir(parents=True, exist_ok=True)
        (docs / rel).write_text("Shared paragraph.\n")
    assert len(ingest.load_chunks(docs)) == 2


def test_aws_files_require_urls_json(tmp_path):
    docs = tmp_path / "docs_source"
    (docs / "aws").mkdir(parents=True)
    (docs / "aws/s3.md").write_text("S3 text.\n")
    with pytest.raises(FileNotFoundError):
        ingest.load_chunks(docs)
    (docs / "aws/urls.json").write_text("{}")
    with pytest.raises(KeyError, match="aws/s3.md"):
        ingest.load_chunks(docs)


def test_split_sections_ignores_headings_in_code_and_drops_empty_sections():
    body = "Intro.\n## A\n```\n# comment\n```\n## Empty\n### B\nText b.\n"
    sections = ingest.split_sections(body, "Page")
    assert [h for h, _ in sections] == ["Page", "A", "B"]
    assert "# comment" in sections[1][1]


def test_split_windows_respects_size_and_overlap():
    words = [f"w{i}" for i in range(2000)]
    text = " ".join(words)
    pieces = ingest.split_windows(text, size=400, overlap=50)

    assert len(pieces) > 1
    assert all(len(p) <= 400 for p in pieces)
    for a, b in itertools.pairwise(pieces):
        assert a.split()[-1] in b.split()[:15]  # consecutive pieces overlap
    seen = set(" ".join(pieces).split())
    assert seen == set(words)  # nothing lost, no word cut in half
    assert ingest.split_windows("short", 400, 50) == ["short"]


def test_merge_sections_joins_small_sections_up_to_size():
    sections = [("A", "a" * 300), ("B", "b" * 300), ("C", "c" * 300), ("D", "d" * 50)]
    merged = ingest.merge_sections(sections, size=700)
    assert [h for h, _ in merged] == ["A", "C"]
    assert merged[0][1] == "a" * 300 + "\n\n" + "b" * 300
    assert merged[1][1] == "c" * 300 + "\n\n" + "d" * 50
    assert ingest.merge_sections([], 700) == []


def test_chunk_file_applies_render():
    text = "---\ntitle: '{% x %} docs'\n---\nBody {% x %}.\n"
    chunks = ingest.chunk_file("docker", "manuals/a.md", text, {}, render=lambda t: t.replace("{% x %}", "Docker"))
    assert chunks[0]["title"] == "Docker docs" and chunks[0]["text"] == "Body Docker."


def test_chunk_size_follows_config():
    section = "## Big\n\n" + " ".join(["word"] * 3000)
    chunks = ingest.chunk_file("docker", "manuals/big.md", section, {})
    limit = config.CHUNK_TOKENS * config.CHARS_PER_TOKEN
    assert len(chunks) > 1 and all(len(c["text"]) <= limit for c in chunks)


@pytest.mark.parametrize(
    ("source", "rel", "meta", "url"),
    [
        ("github_actions", "index.md", {}, "https://docs.github.com/en/actions"),
        ("github_actions", "get-started/index.md", {}, "https://docs.github.com/en/actions/get-started"),
        (
            "github_actions",
            "get-started/quickstart.md",
            {},
            "https://docs.github.com/en/actions/get-started/quickstart",
        ),
        ("docker", "manuals/build/_index.md", {}, "https://docs.docker.com/build/"),
        ("docker", "manuals/engine/containers/run.md", {}, "https://docs.docker.com/engine/containers/run/"),
        ("docker", "reference/dockerfile.md", {}, "https://docs.docker.com/reference/dockerfile/"),
        ("docker", "manuals/compose/x.md", {"url": "/ai/compose/x/"}, "https://docs.docker.com/ai/compose/x/"),
        ("aws", "ec2/instances.md", {}, "https://docs.aws.amazon.com/ec2/instances.html"),
    ],
)
def test_doc_url(source, rel, meta, url):
    assert ingest.doc_url(source, rel, meta, AWS_URLS) == url


def test_title_falls_back_to_h1_then_filename():
    assert ingest.chunk_file("docker", "manuals/a.md", "# From H1\n\nBody.\n", {})[0]["title"] == "From H1"
    assert ingest.chunk_file("docker", "manuals/plain.md", "Body.\n", {})[0]["title"] == "plain"


def test_tokenize_keeps_hyphenated_terms():
    assert ingest.tokenize("Set timeout-minutes: 30.") == ["set", "timeout-minutes", "30"]


def test_gemini_embed_wraps_each_text_and_uses_document_format(monkeypatch):
    calls = {}

    class FakeModels:
        def embed_content(self, model, contents):
            calls["model"], calls["contents"] = model, contents
            return SimpleNamespace(embeddings=[SimpleNamespace(values=[0.1]) for _ in contents])

    class FakeClient:
        def __init__(self, api_key):
            calls["api_key"] = api_key
            self.models = FakeModels()

    monkeypatch.setenv("GEMINI_API_KEY", "test-key")
    monkeypatch.setattr("google.genai.Client", FakeClient)
    chunks = [{"title": "T1", "text": "a"}, {"title": "T2", "text": "b"}]

    assert ingest.gemini_embed(chunks) == [[0.1], [0.1]]
    assert calls["api_key"] == "test-key"
    assert calls["model"] == config.EMBEDDING_MODEL
    assert [c.parts[0].text for c in calls["contents"]] == ["title: T1 | text: a", "title: T2 | text: b"]


def test_gemini_embed_rejects_count_mismatch(monkeypatch):
    class FakeClient:
        def __init__(self, api_key):
            self.models = SimpleNamespace(embed_content=lambda model, contents: SimpleNamespace(embeddings=[]))

    monkeypatch.setenv("GEMINI_API_KEY", "k")
    monkeypatch.setattr("google.genai.Client", FakeClient)
    with pytest.raises(RuntimeError):
        ingest.gemini_embed([{"title": "t", "text": "x"}])


def api_error(code, message):
    from google.genai import errors

    return errors.APIError(code, {"error": {"code": code, "message": message}})


def test_retry_delay_seconds_parses_seconds_and_hours():
    assert ingest.retry_delay_seconds("Please retry in 20.385887637s.") == pytest.approx(20.385887637)
    assert ingest.retry_delay_seconds("Please retry in 7h26m50.4s.") == pytest.approx(7 * 3600 + 26 * 60 + 50.4)
    assert ingest.retry_delay_seconds("no hint here") is None


def test_embed_with_retry_waits_on_rate_limit_then_succeeds():
    calls, sleeps = [], []

    def call():
        calls.append(1)
        if len(calls) < 3:
            raise api_error(429, "Please retry in 20s.")
        return "ok"

    assert ingest.embed_with_retry(call, sleep=sleeps.append, attempts=5) == "ok"
    assert sleeps == [21.0, 21.0]


def test_embed_with_retry_fails_fast_on_daily_quota():
    sleeps = []

    def call():
        raise api_error(429, "Embed content requests per day limit exceeded. Please retry in 7h26m50s.")

    with pytest.raises(ingest.EmbedQuotaError, match="quota exhausted"):
        ingest.embed_with_retry(call, sleep=sleeps.append, attempts=5)
    assert sleeps == []


def test_embed_with_retry_does_not_retry_client_errors():
    def call():
        raise api_error(400, "bad request")

    from google.genai import errors

    with pytest.raises(errors.APIError):
        ingest.embed_with_retry(call, sleep=lambda s: pytest.fail("must not sleep"), attempts=5)


def test_interrupted_ingest_keeps_bm25_consistent_with_chroma_and_resumes(paths, monkeypatch):
    docs, chroma, bm25 = paths
    monkeypatch.setattr(config, "EMBED_BATCH_SIZE", 2)
    good = FakeEmbed()
    calls = itertools.count()

    def flaky(chunks):
        if next(calls) >= 1:  # second batch fails, like an exhausted quota
            raise ingest.EmbedQuotaError("quota")
        return good(chunks)

    with pytest.raises(ingest.EmbedQuotaError):
        ingest.ingest(docs, chroma, bm25, flaky)

    collection = ingest.open_collection(chroma)
    stored = set(collection.get(include=[])["ids"])
    assert len(stored) == 2
    assert set(pickle.loads(bm25.read_bytes())["ids"]) == stored  # no BM25 ids missing from Chroma

    resumed = FakeEmbed()
    stats = ingest.ingest(docs, chroma, bm25, resumed)
    assert stats["total"] == 5 and stats["added"] == 3
    assert len(pickle.loads(bm25.read_bytes())["ids"]) == 5
