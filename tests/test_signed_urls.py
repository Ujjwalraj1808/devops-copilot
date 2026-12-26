import pytest

from devops_copilot import redact


@pytest.mark.parametrize(
    "name", ["X-Amz-Signature", "X-Amz-Credential", "X-Amz-Security-Token", "hmac", "x-amz-signature", "HMAC"]
)
@pytest.mark.parametrize("yaml", [True, False])
def test_signed_url(name, yaml):
    value = "fake%2Fscope+test%3D"
    url = f"https://cdn.example/a?part=2&{name}={value}&keep=yes"
    safe, counts = redact.redact(url, yaml=yaml)
    assert value not in safe and "scope" not in safe and counts
    assert "?part=2&" in safe and "&keep=yes" in safe
    assert redact.redact(safe, yaml=yaml)[0] == safe


def test_multiple_signed_params():
    safe, _ = redact.redact("https://host/?hmac=abc&X-Amz-Credential=user%2Fregion&x=3")
    assert "abc" not in safe and "user" not in safe and "&x=3" in safe


def test_ordinary_hmac():
    text = "Use HMAC with SHA256 or check https://example/?hmac_version=2"
    assert redact.redact(text) == (text, {})
