from groundcovered.config import load_settings, save_env


def test_home_comes_from_env(tmp_path, monkeypatch):
    monkeypatch.setenv("GROUNDCOVERED_HOME", str(tmp_path / "x"))
    s = load_settings()
    assert s.home == tmp_path / "x"
    assert s.db_path == tmp_path / "x" / "groundcovered.db"
    assert not s.has_strava_app


def test_env_file_values_load(tmp_path):
    save_env(tmp_path, client_id="123", client_secret="abc")
    s = load_settings(tmp_path)
    assert (s.client_id, s.client_secret) == ("123", "abc")
    assert s.has_strava_app
    assert s.redirect_uri == "http://localhost:8000/auth/callback"


def test_environment_overrides_file(tmp_path, monkeypatch):
    save_env(tmp_path, client_id="from-file", port="9000")
    monkeypatch.setenv("STRAVA_CLIENT_ID", "from-env")
    s = load_settings(tmp_path)
    assert s.client_id == "from-env"
    assert s.port == 9000


def test_save_env_merges(tmp_path):
    save_env(tmp_path, client_id="1")
    save_env(tmp_path, client_secret="2")
    s = load_settings(tmp_path)
    assert (s.client_id, s.client_secret) == ("1", "2")
