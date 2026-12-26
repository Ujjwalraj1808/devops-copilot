"""The growth check must reject quadratic work regardless of absolute speed."""

from pathlib import Path

import pytest
import yaml


@pytest.mark.speed
def test_growth_rejects_quadratic():
    from test_redact import check_growth

    def quadratic(text):
        return sum(text.count(char) for char in text)

    with pytest.raises(AssertionError, match="Doubling"):
        check_growth("a" * 6000, quadratic)


def test_speed_runs_separately_from_coverage():
    jobs = yaml.safe_load(Path(".github/workflows/ci.yml").read_text(encoding="utf-8"))["jobs"]
    assert jobs["speed"]["timeout-minutes"] == 5
    commands = [step.get("run", "") for step in jobs["speed"]["steps"]]
    assert any("-m speed" in cmd and "--cov" not in cmd for cmd in commands)
    assert all("--cov" not in cmd for cmd in commands)
    assert any("pytest --cov" in step.get("run", "") for step in jobs["test"]["steps"])


def test_growth_samples_multiple_doublings(monkeypatch):
    import test_redact

    sizes = []
    ticks = 0

    def linear(value):
        nonlocal ticks
        sizes.append(len(value))
        ticks += len(value)

    monkeypatch.setattr(test_redact, "clock_ns", lambda: ticks)
    test_redact.check_growth("a" * 200_000, linear)
    assert set(sizes) == {25_000, 50_000, 100_000, 200_000}


def test_quadratic_with_coarse_cpu_clock(monkeypatch):
    import test_redact

    monkeypatch.setattr(test_redact, "MIN_SAMPLE_NS", 78_125_000)
    ticks = 0

    def quadratic(value):
        nonlocal ticks
        ticks += len(value) ** 2

    monkeypatch.setattr(test_redact, "clock_ns", lambda: (ticks // 15625000) * 15625000)
    with pytest.raises(AssertionError, match="Doubling"):
        test_redact.check_growth("a" * 6000, quadratic)
