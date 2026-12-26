import pytest

from devops_copilot import cli, diagnose


@pytest.mark.parametrize("ending", ["", "Test Suites: 1 failed, 1 total", "Tests: 1 failed, 0 passed"])
def test_jest_module(ending):
    log = (
        "FAIL src/a.test.js\n  ● Test suite failed to run\n\n    Cannot find module 'lodash' from 'src/a.js'\n" + ending
    )
    result = diagnose.diagnose(diagnose.Request(log), cli.NoDocs(), False, {})
    assert result["status"] == "diagnosed" and "lodash" in result["root_cause"]
    assert result["evidence"][0]["line"] == 4


@pytest.mark.parametrize("end", ["PASS src/a.js", "✓ handles missing modules"])
def test_jest_pass(end):
    log = "Test suite failed to run\nCannot find module 'lodash' from 'src/a.js'\n" + end + "\n✕ adds"
    assert "lodash" not in diagnose.diagnose(diagnose.Request(log), cli.NoDocs(), False, {})["root_cause"]
