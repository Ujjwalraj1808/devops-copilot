from google.genai import types

from devops_copilot import gemini, web


def grounded_response(text, pages, supports, usage=None):
    """A real SDK response object carrying grounding metadata (no network)."""
    metadata = types.GroundingMetadata(
        grounding_chunks=[types.GroundingChunk(web=types.GroundingChunkWeb(uri=u, title=t)) for u, t in pages],
        grounding_supports=[
            types.GroundingSupport(
                segment=types.Segment(start_index=0, end_index=end, text=text[:end]), grounding_chunk_indices=idx
            )
            for end, idx in supports
        ],
    )
    candidate = types.Candidate(
        content=types.Content(role="model", parts=[types.Part(text=text)]), grounding_metadata=metadata
    )
    return types.GenerateContentResponse(candidates=[candidate], usage_metadata=usage)


def run(monkeypatch, response):
    monkeypatch.setattr(gemini, "generate_grounded", lambda system, history, message: response)
    stats: dict = {}
    return list(web.search_answer([], "q", stats)), stats


def test_citation_markers_follow_supported_spans_and_sources_are_deduplicated(monkeypatch):
    text = "Python 3.14 is current. It adds new features."
    first = len("Python 3.14 is current.")
    pages = [
        ("https://python.org/a", "Python"),
        ("https://news.example/b", "News"),
        ("https://python.org/a", "Python again"),
    ]
    events, stats = run(monkeypatch, grounded_response(text, pages, [(first, [0, 1]), (len(text), [2])]))
    assert events[0]["text"] == "Python 3.14 is current. [1][2] It adds new features. [1]"
    done = events[-1]
    assert done["grounded"] is True and done["citation_ok"] is True
    assert [(s["n"], s["url"]) for s in done["sources"]] == [(1, "https://python.org/a"), (2, "https://news.example/b")]
    assert stats["chunks_retrieved"] == 2 and stats["citation_ok"] is True


def test_offsets_are_utf8_bytes_not_characters(monkeypatch):
    text = "Café ouvert. Fermé le soir."
    first = len("Café ouvert.".encode())  # é is 2 bytes
    events, _ = run(monkeypatch, grounded_response(text, [("https://x.example/", "X")], [(first, [0])]))
    assert events[0]["text"] == "Café ouvert. [1] Fermé le soir."


def test_answer_without_search_results_is_marked_ungrounded(monkeypatch):
    events, stats = run(monkeypatch, grounded_response("From memory.", [], []))
    assert events[0]["text"] == "From memory."
    assert events[-1]["grounded"] is False and events[-1]["citation_ok"] is False and events[-1]["sources"] == []
    assert stats["citation_ok"] is False


def test_unusable_support_entries_are_ignored(monkeypatch):
    text = "Short."
    events, _ = run(monkeypatch, grounded_response(text, [("https://x.example/", "X")], [(999, [0]), (3, [7])]))
    assert events[0]["text"] == "Short."  # out-of-range end and unknown chunk index add no markers


def test_empty_model_text_gives_a_message_not_a_blank(monkeypatch):
    events, _ = run(monkeypatch, grounded_response("", [("https://x.example/", "X")], []))
    assert "couldn't get an answer" in events[0]["text"]


def test_token_usage_is_recorded(monkeypatch):
    usage = types.GenerateContentResponseUsageMetadata(prompt_token_count=11, candidates_token_count=7)
    _, stats = run(monkeypatch, grounded_response("Hi.", [("https://x.example/", "X")], [], usage))
    assert (stats["prompt_tokens"], stats["output_tokens"]) == (11, 7)


def test_title_falls_back_to_domain():
    response = grounded_response("a", [("https://www.example.org/page", None)], [])
    sources, _ = web.extract_sources(response)
    assert sources[0]["title"] == "example.org"
