import pytest
import uvicorn


@pytest.mark.parametrize(
    ("port", "expected"), [(None, 8000), ("8012", 8012), ("0", None), ("65536", None), ("hello", None)]
)
def test_native_server_port(port, expected, monkeypatch):
    from devops_copilot import serve

    calls = []
    monkeypatch.delenv("PORT", raising=False)
    if port:
        monkeypatch.setenv("PORT", port)
    monkeypatch.setattr(uvicorn, "run", lambda app, **kwargs: calls.append((app, kwargs)))
    if expected is None:
        with pytest.raises(SystemExit, match="PORT"):
            serve.main()
        assert not calls
    else:
        serve.main()
        assert calls[0][0] == "devops_copilot.app:app"
        assert calls[0][1]["port"] == expected
        assert calls[0][1]["host"] == "127.0.0.1"
