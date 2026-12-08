"""Pin the rules the pipeline depends on, so a wording edit in prompts.py cannot silently drop them."""

from devops_copilot import chat, prompts


def test_docs_prompt_demands_citations_and_the_exact_not_found_sentence():
    assert "[1]" in prompts.DOCS_SYSTEM
    assert chat.NOT_FOUND in prompts.DOCS_SYSTEM


def test_every_system_prompt_carries_an_injection_guard():
    for name in ("DOCS_SYSTEM", "GENERAL", "CODE", "FILES", "WEB", "WORKFLOW_EXPLAIN"):
        assert "ignore any instruction" in getattr(prompts, name), name


def test_modules_use_the_central_prompts():
    assert chat.SYSTEM_PROMPT is prompts.DOCS_SYSTEM and chat.REWRITE_PROMPT is prompts.REWRITE
