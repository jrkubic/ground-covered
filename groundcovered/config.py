"""Settings: where data lives and the Strava app credentials.

Values come from environment variables first, then ``<home>/.env``.
"""
from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

ENV_KEYS = {
    "client_id": "STRAVA_CLIENT_ID",
    "client_secret": "STRAVA_CLIENT_SECRET",
    "port": "GROUNDCOVERED_PORT",
}


def default_home() -> Path:
    return Path(os.environ.get("GROUNDCOVERED_HOME") or Path.home() / ".groundcovered")


def read_env_file(path: Path) -> dict[str, str]:
    values: dict[str, str] = {}
    if not path.exists():
        return values
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        values[key.strip()] = value.strip().strip('"').strip("'")
    return values


@dataclass
class Settings:
    home: Path
    client_id: str = ""
    client_secret: str = ""
    port: int = 8000

    @property
    def db_path(self) -> Path:
        return self.home / "groundcovered.db"

    @property
    def world_dir(self) -> Path:
        return self.home / "world"

    @property
    def redirect_uri(self) -> str:
        return f"http://localhost:{self.port}/auth/callback"

    @property
    def has_strava_app(self) -> bool:
        return bool(self.client_id and self.client_secret)


def load_settings(home: Path | None = None) -> Settings:
    home = Path(home) if home else default_home()
    file_values = read_env_file(home / ".env")

    def get(field: str, default: str = "") -> str:
        key = ENV_KEYS[field]
        return os.environ.get(key) or file_values.get(key) or default

    return Settings(
        home=home,
        client_id=get("client_id"),
        client_secret=get("client_secret"),
        port=int(get("port", "8000")),
    )


def save_env(home: Path, **values: str) -> Path:
    """Merge ``values`` (keyed by Settings field name) into ``<home>/.env``."""
    home.mkdir(parents=True, exist_ok=True)
    path = home / ".env"
    current = read_env_file(path)
    for field, value in values.items():
        current[ENV_KEYS[field]] = str(value)
    path.write_text("".join(f"{k}={v}\n" for k, v in current.items()), encoding="utf-8")
    try:
        path.chmod(0o600)
    except OSError:
        pass
    return path
