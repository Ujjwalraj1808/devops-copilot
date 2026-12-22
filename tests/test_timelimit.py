import time

import httpx
import pytest

from devops_copilot import config, gemini, providers, timelimit
from devops_copilot.errors import ProviderError


class Slow:
    """Fails after `seconds` on a fake clock."""

    def __init__(self, name, clock, seconds, answer=None):
        self.name = self.label = name
        self.clock, self.seconds, self.answer, self.calls = clock, seconds, answer, 0

    def _run(self):
        self.calls += 1
        self.clock[0] += self.seconds
        if self.answer is None:
            raise ProviderError(self.name, "HTTP 503", 503)
        return self.answer

    def stream(self, system, history, message, usage):
        yield self._run()
        self.clock[0] += 10_000  # a long answer is not cut off once it has started
        yield " end"

    def generate(self, system, history, message, light=False):
        return self._run()


@pytest.fixture
def clock(monkeypatch):
    now = [1000.0]
    monkeypatch.setattr(time, "monotonic", lambda: now[0])
    monkeypatch.setattr(config, "LLM_BUDGET_SECONDS", 100)
    return now


def use(monkeypatch, *chain):
    monkeypatch.setattr(providers, "_chain", list(chain))
    monkeypatch.setattr(providers, "_cooldown_until", {})


def ask_stream():
    return "".join(providers.stream("s", [], "m", {}))


def ask_generate():
    return providers.generate("s", [], "m")


@pytest.mark.parametrize("ask", [ask_stream, ask_generate])
def test_no_further_provider_is_tried_after_the_budget(monkeypatch, clock, ask):
    first, second, third = Slow("a", clock, 60), Slow("b", clock, 60), Slow("c", clock, 1, "hi")
    use(monkeypatch, first, second, third)
    with pytest.raises(ProviderError, match="no answer within 100 s"):
        ask()
    assert (first.calls, second.calls, third.calls) == (1, 1, 0)


def test_an_answer_that_has_started_is_finished(monkeypatch, clock):
    use(monkeypatch, Slow("a", clock, 60), Slow("b", clock, 30, "hi"))
    assert ask_stream() == "hi end"


def test_gemini_models_share_the_budget(monkeypatch, clock):
    tried = []

    def call(model):
        tried.append(model)
        clock[0] += 60
        raise httpx.ReadTimeout("slow")

    with timelimit.until(clock[0] + 100), pytest.raises(httpx.ReadTimeout):
        gemini.with_fallback(call)
    assert len(tried) == 2


def test_timeouts_shrink_with_the_budget(clock):
    assert timelimit.cap(60) == 60 and gemini._http_options() is None
    with timelimit.until(clock[0] + 12):
        assert timelimit.cap(60) == 12 and gemini._http_options().timeout == 12_000
        clock[0] += 11
        assert timelimit.cap(60) == timelimit.MIN_TIMEOUT_SECONDS and not timelimit.expired()
        clock[0] += 1
        assert timelimit.expired()
    assert not timelimit.expired()
