"""Routing table: what a real user might type, in English and Hinglish, and which pipeline must answer it."""

import pytest

from devops_copilot import router

DIAGNOSE = [
    "npm ERR! code ERESOLVE\nnpm ERR! ERESOLVE unable to resolve dependency tree",
    "ERESOLVE could not resolve",
    'ERROR: failed to solve: process "/bin/sh -c npm ci" did not complete successfully: exit code: 1',
    'failed to solve: failed to compute cache key: "/requirements.txt": not found',
    "Warning  Failed  kubelet  Error: ImagePullBackOff",
    "my pod is stuck in ImagePullBackOff, how do I fix it?",
    "./deploy.sh: Permission denied",
    "bash: ./fetch_docs.sh: Permission denied\n##[error]Process completed with exit code 126.",
    "##[error]Process completed with exit code 1.",
    "Error: Process completed with exit code 137.",
    "Error: Resource not accessible by integration",
    "remote: Permission to acme/app.git denied to github-actions[bot].\nfatal: unable to access",
    "write /var/lib/docker/tmp: no space left on device",
    "Error response from daemon: pull access denied for myapp, repository does not exist",
    "manifest for node:99 not found: manifest unknown",
    "back-off restarting failed container CrashLoopBackOff",
    "Unable to resolve action `actions/chekout@v4`, repository not found",
    "container was OOMKilled during the test job",
    "\n".join(f"2026-12-21T04:19:0{i}.1Z step output {i}" for i in range(5)),  # a log without any error text
    # Hinglish
    "npm install pe ERESOLVE aa raha hai, kaise theek karu?",
    "docker build me failed to solve aa raha hai bhai",
    "script chalane par Permission denied aata hai GitHub Actions me",
    "pod ImagePullBackOff me atka hua hai",
    "ye error kyu aa raha hai: ##[error]Process completed with exit code 2",
]
DOCS_WEB = [  # DevOps topic: docs first, web when the index has nothing
    "How do I set timeout-minutes in GitHub Actions?",
    "I am currently using GitHub Actions, how do I cache npm?",
    "How do I use reusable workflows in 2026?",
    "What runners are currently supported by GitHub Actions?",
    "In 2026, how should I write a multi-stage Dockerfile?",
    "My workflow runs on ubuntu-latest, how do I add a matrix?",
    "Should I avoid the image:latest tag in docker compose?",
    "How do I run a docker container right now in the background?",
    "How to stop breaking the docker build cache?",
    "As of today my workflow has 3 jobs, how do I make them depend on each other?",
    "I recently moved to docker compose, how do I set env vars?",
    "How do I use https://github.com/actions/cache in a workflow?",
    "What does ImagePullBackOff mean in Kubernetes?",
    "Explain docker exec permissions",
    "How do I create a workflow for a python project?",
    # Hinglish
    "GitHub Actions me cache kaise lagate hain?",
    "docker compose me healthcheck kaise likhe?",
    "abhi mera workflow har push pe chalta hai, sirf main branch pe kaise chalau?",
    "Dockerfile me COPY aur ADD me kya farak hai?",
    "2026 me GitHub Actions me secrets kaise use karu?",
    "workflow ko manually kaise trigger kare?",
]
WEB = [
    "What is the latest version of Docker?",
    "What is the weather in Delhi today?",
    "latest GitHub Actions runner release notes",
    "Search the web for docker desktop pricing",
    "docker news this week",
    "Who won the match yesterday?",
    "What happened in tech in 2026?",
    "summary of https://example.com/post",
    "bitcoin exchange rate",
    # Hinglish
    "aaj ka mausam kaisa hai?",
    "docker ka latest version kya hai?",
    "aaj ki news batao",
]
CODE = [
    "Why do I get TypeError: unsupported operand type(s)?",
    "Write a Python function to reverse a linked list",
    "Here is my code:\n```js\nconsole.log(x)\n```\nwhy is x undefined?",
    "refactor this function to be faster",
    "Traceback (most recent call last):\n  File \"a.py\", line 1\nKeyError: 'x'",
    # Hinglish
    "python me list ko sort karne ka function likho",
    "ye TypeError kyu aa raha hai: 'NoneType' object is not iterable",
]
GENERAL = ["hello", "Translate this sentence into French", "thanks a lot", "namaste", "kaise ho?", "shukriya bhai"]
DOCS_GENERAL = ["Explain photosynthesis", "timeout-minutes", "let me know what you think about my plan"]
DOCS_STRICT = [
    "What does the official documentation say about docker build secrets?",
    "According to the docs, what is currently the max matrix size in GitHub Actions?",
]

CASES = [
    *[(m, "diagnose", None) for m in DIAGNOSE],
    *[(m, "docs", "web") for m in DOCS_WEB],
    *[(m, "web", None) for m in WEB],
    *[(m, "code", None) for m in CODE],
    *[(m, "general", None) for m in GENERAL],
    *[(m, "docs", "general") for m in DOCS_GENERAL],
    *[(m, "docs", None) for m in DOCS_STRICT],
]


def test_the_table_is_large_enough():
    assert len({m for m, _, _ in CASES}) >= 60


@pytest.mark.parametrize(("message", "name", "fallback"), CASES)
def test_routing(message, name, fallback):
    decision = router.route(message)
    assert (decision.name, decision.fallback) == (name, fallback), decision.reason
