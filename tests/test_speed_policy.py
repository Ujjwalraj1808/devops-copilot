"""The growth check must reject quadratic work regardless of absolute speed."""

from pathlib import Path

import pytest
import yaml


def test_growth_rejects_quadratic():
    from test_redact import check_growth

    def quadratic(text):
        return sum(text.count(char) for char in text)

    with pytest.raises(AssertionError, match="Doubling"):
        check_growth("a" * 6000, quadratic)


def test_speed_runs_separately_from_coverage():
    jobs = yaml.safe_load(Path(".github/workflows/ci.yml").read_text(encoding="utf-8"))["jobs"]
    commands = [step.get("run", "") for step in jobs["speed"]["steps"]]
    assert any("-m speed" in cmd and "--cov" not in cmd for cmd in commands)
    assert all("--cov" not in cmd for cmd in commands)
    assert any("pytest --cov" in step.get("run", "") for step in jobs["test"]["steps"])
