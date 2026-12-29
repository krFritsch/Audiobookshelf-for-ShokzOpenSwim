"""Server-side settings: environment first, then a file under the data dir."""

from __future__ import annotations

import json
import os
from dataclasses import asdict, dataclass
from pathlib import Path


def data_dir() -> Path:
    path = Path(os.environ.get("ABS_SHOKZ_DATA", "/data"))
    try:
        path.mkdir(parents=True, exist_ok=True)
    except OSError:
        path = Path.home() / ".abs-shokz"
        path.mkdir(parents=True, exist_ok=True)
    return path


def jobs_dir() -> Path:
    path = data_dir() / "jobs"
    path.mkdir(parents=True, exist_ok=True)
    return path


def _env_bool(name: str, default: bool) -> bool:
    raw = os.environ.get(name)
    if raw is None:
        return default
    return raw.strip().lower() in ("1", "true", "yes", "on")


@dataclass
class Settings:
    server_url: str = ""
    api_key: str = ""
    username: str = ""
    token: str = ""
    refresh_token: str = ""
    ca_bundle: str = ""
    hours: float = 2.0
    bitrate: int = 64
    mono: bool = True
    normalize_loudness: bool = True
    loudness_target: float = -16.0

    @classmethod
    def load(cls) -> "Settings":
        s = cls()
        path = data_dir() / "settings.json"
        if path.exists():
            try:
                raw = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                raw = {}
            for key, value in raw.items():
                if key in cls.__dataclass_fields__:
                    setattr(s, key, value)
        # The environment wins, so a compose file can hold the whole config
        # and no credential ever has to be typed into the page.
        s.server_url = os.environ.get("ABS_URL", s.server_url)
        s.api_key = os.environ.get("ABS_API_KEY", s.api_key)
        s.hours = float(os.environ.get("ABS_HOURS", s.hours))
        s.bitrate = int(os.environ.get("ABS_BITRATE", s.bitrate))
        s.mono = _env_bool("ABS_MONO", s.mono)
        s.normalize_loudness = _env_bool("ABS_NORMALIZE", s.normalize_loudness)
        s.loudness_target = float(os.environ.get("ABS_LOUDNESS_TARGET", s.loudness_target))
        return s

    @property
    def configured_by_env(self) -> bool:
        return bool(os.environ.get("ABS_URL"))

    def save(self) -> None:
        path = data_dir() / "settings.json"
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(json.dumps(asdict(self), indent=2))
        try:
            os.chmod(path, 0o600)
        except OSError:
            pass

    def public(self) -> dict:
        """Everything the page may see - never the credentials."""
        return {
            "server_url": self.server_url,
            "username": self.username,
            "configured": bool(self.server_url and (self.api_key or self.token)),
            "env_configured": self.configured_by_env,
            "hours": self.hours,
            "bitrate": self.bitrate,
            "mono": self.mono,
            "normalize_loudness": self.normalize_loudness,
            "loudness_target": self.loudness_target,
        }
