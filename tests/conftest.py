import pytest


@pytest.fixture(autouse=True)
def isolated_env(monkeypatch, tmp_path):
    """Keep tests away from the real home dir and any real Strava credentials."""
    for key in ("STRAVA_CLIENT_ID", "STRAVA_CLIENT_SECRET", "GROUNDCOVERED_PORT"):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("GROUNDCOVERED_HOME", str(tmp_path / "home"))
    yield
